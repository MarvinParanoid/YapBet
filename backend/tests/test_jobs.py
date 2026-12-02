"""Job queue: leases with SKIP LOCKED, exactly-once effects, retries with backoff, poison items, heartbeat."""

from __future__ import annotations

import threading
from collections import Counter
from uuid import UUID

import pytest
from psycopg_pool import ConnectionPool

from tests.support.testdb import TestDatabase
from yapbet.config import load_settings
from yapbet.db.tx import transaction
from yapbet.platform import heartbeat, jobs
from yapbet.worker.main import Worker

pytestmark = pytest.mark.db


def _enqueue(pool: ConnectionPool, n: int, kind: str = "test_effect", prefix: str = "j") -> list[UUID]:
    ids = []
    with transaction(pool, strict_lock_order=True) as tx:
        for i in range(n):
            job_id = jobs.enqueue(tx, kind=kind, dedupe_key=f"{prefix}:{i}", payload={"label": f"{prefix}{i}"})
            assert job_id is not None
            ids.append(job_id)
    return ids


def _effects(pool: ConnectionPool) -> Counter[str]:
    with pool.connection() as conn:
        return Counter(r[0] for r in conn.execute("SELECT source FROM test_effect").fetchall())


def _worker(db: TestDatabase, pool: ConnectionPool, worker_id: str, **env: str) -> Worker:
    settings = load_settings(db.env(YAPBET_WORKER_ID=worker_id, **env))
    return Worker(settings, pool, None)


def test_enqueue_is_deduplicated(app_pool: ConnectionPool) -> None:
    with transaction(app_pool, strict_lock_order=True) as tx:
        assert jobs.enqueue(tx, kind="test_effect", dedupe_key="same") is not None
        assert jobs.enqueue(tx, kind="test_effect", dedupe_key="same") is None


def test_enqueue_rolls_back_with_the_caller(app_pool: ConnectionPool) -> None:
    with pytest.raises(RuntimeError), transaction(app_pool, strict_lock_order=True) as tx:
        jobs.enqueue(tx, kind="test_effect", dedupe_key="gone")
        raise RuntimeError("caller fails")
    with app_pool.connection() as conn:
        assert conn.execute("SELECT count(*) FROM job").fetchone() == (0,)


def test_jobs_not_yet_due_are_not_claimed(db: TestDatabase, app_pool: ConnectionPool) -> None:
    with transaction(app_pool, strict_lock_order=True) as tx:
        due = tx.execute("SELECT yb_now() + interval '1 hour'").fetchone()
        assert due is not None
        jobs.enqueue(tx, kind="test_effect", dedupe_key="later", due_at=due[0])
    assert jobs.claim(app_pool, worker_id="w", lease_seconds=60) == []
    db.set_clock_offset(3601)  # the test clock moves yb_now() forward
    assert len(jobs.claim(app_pool, worker_id="w", lease_seconds=60)) == 1


def test_two_workers_process_each_job_exactly_once(db: TestDatabase, app_pool: ConnectionPool) -> None:
    ids = _enqueue(app_pool, 120)
    workers = [_worker(db, app_pool, f"w{i}") for i in range(2)]
    barrier = threading.Barrier(2)

    def run(w: Worker) -> None:
        barrier.wait()
        while w.run_due_jobs():
            pass

    threads = [threading.Thread(target=run, args=(w,)) for w in workers]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    effects = _effects(app_pool)
    assert set(effects) == {f"job:{i}" for i in ids}
    assert set(effects.values()) == {1}
    with app_pool.connection() as conn:
        assert conn.execute("SELECT count(*) FROM job WHERE done_at IS NULL").fetchone() == (0,)


def test_expired_lease_is_reclaimed_and_stale_owner_is_ignored(db: TestDatabase, app_pool: ConnectionPool) -> None:
    [job_id] = _enqueue(app_pool, 1)
    [stale] = jobs.claim(app_pool, worker_id="dead-worker", lease_seconds=30)
    assert jobs.claim(app_pool, worker_id="other", lease_seconds=30) == []  # still leased
    db.set_clock_offset(31)
    [fresh] = jobs.claim(app_pool, worker_id="other", lease_seconds=30)
    assert fresh.id == job_id and fresh.attempts == 2
    policy = jobs.RetryPolicy()
    handlers = {"test_effect": lambda tx, job: None}
    # the worker that lost its lease must not run the job
    assert (
        jobs.process(app_pool, stale, handlers=handlers, worker_id="dead-worker", policy=policy, strict_lock_order=True)
        == "skipped"
    )
    w = _worker(db, app_pool, "other")
    assert (
        jobs.process(app_pool, fresh, handlers=w.handlers, worker_id="other", policy=policy, strict_lock_order=True)
        == "done"
    )
    assert _effects(app_pool) == Counter({f"job:{job_id}": 1})


def test_failures_back_off_and_poison_items_are_quarantined(db: TestDatabase, app_pool: ConnectionPool) -> None:
    [job_id] = _enqueue(app_pool, 1, kind="test_fail")
    w = _worker(db, app_pool, "w", YAPBET_JOB_BACKOFF_BASE_SECONDS="10", YAPBET_JOB_MAX_ATTEMPTS="3")
    offset = 0.0
    for attempt in range(1, 4):
        assert w.run_due_jobs() == 1
        with app_pool.connection() as conn:
            row = conn.execute(
                """SELECT attempts, last_error, quarantined_at IS NOT NULL,
                          extract(epoch FROM next_attempt_at - last_failed_at)
                     FROM job_item_failure WHERE item_type = 'JOB' AND item_id = %s""",
                (job_id,),
            ).fetchone()
        assert row is not None
        attempts, last_error, quarantined, delay = row
        assert attempts == attempt
        assert last_error == "RuntimeError"
        assert quarantined == (attempt == 3)
        expected = 10 * 2 ** (attempt - 1)
        assert 0.8 * expected - 0.01 <= float(delay) <= 1.2 * expected + 0.01
        assert w.run_due_jobs() == 0  # backing off
        offset += float(delay) + 1
        db.set_clock_offset(offset)
    assert w.run_due_jobs() == 0  # quarantined: skipped for good
    assert _effects(app_pool) == Counter()  # the failing handler's effect never committed
    with db.owner() as conn:  # operator action: `yapbet-admin jobs retry` deletes the failure row
        conn.execute("DELETE FROM yapbet.job_item_failure WHERE item_id = %s", (job_id,))
    assert w.run_due_jobs() == 1


def test_success_clears_an_earlier_failure(db: TestDatabase, app_pool: ConnectionPool) -> None:
    [job_id] = _enqueue(app_pool, 1)
    w = _worker(db, app_pool, "w", YAPBET_JOB_BACKOFF_BASE_SECONDS="1")
    with app_pool.connection() as conn, conn.transaction():
        conn.execute(
            """INSERT INTO job_item_failure VALUES ('JOB', %s, 1, yb_now(), yb_now(), 'X', yb_now(), NULL)""",
            (job_id,),
        )
    assert w.run_due_jobs() == 1
    with app_pool.connection() as conn:
        assert conn.execute("SELECT count(*) FROM job_item_failure").fetchone() == (0,)


def test_unknown_kind_is_a_deterministic_failure(db: TestDatabase, app_pool: ConnectionPool) -> None:
    _enqueue(app_pool, 1, kind="no_such_kind")
    w = _worker(db, app_pool, "w")
    w.run_due_jobs()
    with app_pool.connection() as conn:
        assert conn.execute("SELECT last_error FROM job_item_failure").fetchone() == ("LookupError",)


def test_heartbeat(app_pool: ConnectionPool) -> None:
    heartbeat.start(app_pool, "hb-1")
    with app_pool.connection() as conn:
        first = conn.execute("SELECT started_at, beat_at FROM worker_heartbeat WHERE worker_id = 'hb-1'").fetchone()
    heartbeat.beat(app_pool, "hb-1")
    with app_pool.connection() as conn:
        second = conn.execute("SELECT started_at, beat_at FROM worker_heartbeat WHERE worker_id = 'hb-1'").fetchone()
    assert first is not None and second is not None
    assert second[0] == first[0] and second[1] > first[1]
