"""The real console scripts as subprocesses: startup, refusal, readiness, shutdown, crash recovery, concurrency."""

from __future__ import annotations

import json
import signal
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest

from tests.support import procs
from tests.support.factories import create_user
from tests.support.testdb import Cluster, TestDatabase, free_port, fresh_database
from yapbet.db.pool import open_pool
from yapbet.db.schema_version import EXPECTED_HEAD
from yapbet.db.tx import transaction
from yapbet.logging import key_digest
from yapbet.notifications import outbox
from yapbet.platform import jobs

pytestmark = [pytest.mark.db, pytest.mark.slow]

FAST_WORKER = {
    "YAPBET_WORKER_POLL_SECONDS": "0.1",
    "YAPBET_WORKER_HEARTBEAT_SECONDS": "0.2",
    "YAPBET_OUTBOX_POLL_SECONDS": "0.1",
    "YAPBET_JOB_LEASE_SECONDS": "2",
    "YAPBET_OUTBOX_LEASE_SECONDS": "2",
}


def _query(db: TestDatabase, sql: str, *params: Any) -> list[tuple[Any, ...]]:
    with db.owner() as conn:
        return [tuple(r) for r in conn.execute(sql, params).fetchall()]  # type: ignore[arg-type]


def _wait(predicate: Any, timeout: float = 20.0, what: str = "condition") -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.05)
    raise AssertionError(f"timed out waiting for {what}")


def _enqueue_jobs(db: TestDatabase, n: int, payload: dict[str, Any] | None = None) -> list[Any]:
    pool = open_pool(db.target("app"), max_size=1, wait=True)
    try:
        with transaction(pool, strict_lock_order=True) as tx:
            return [
                jobs.enqueue(tx, kind="test_effect", dedupe_key=f"p:{i}", payload=payload or {"label": f"p{i}"})
                for i in range(n)
            ]
    finally:
        pool.close()


@pytest.fixture
def started() -> Iterator[list[procs.Proc]]:
    running: list[procs.Proc] = []
    yield running
    for p in running:
        procs.stop(p)


# ---------------------------------------------------------------------------------------------------------------
# start-up and refusal


def test_api_and_worker_start_and_stop_gracefully(db: TestDatabase, logdir: Path, started: list[procs.Proc]) -> None:
    api = procs.start_api(db.env(), logdir / "api.log", free_port())
    started.append(api)
    worker = procs.spawn("yapbet-worker", db.env(**FAST_WORKER, YAPBET_WORKER_ID="w-graceful"), logdir / "w.log")
    started.append(worker)
    worker.wait_for_event("worker.started")
    _wait(
        lambda: _query(db, "SELECT 1 FROM yapbet.worker_heartbeat WHERE worker_id = 'w-graceful'"),
        what="heartbeat",
    )
    resp = httpx.get(f"{api.base_url}/readyz")
    assert resp.status_code == 200, resp.text
    assert resp.json()["info"]["worker_heartbeat_age_seconds"] is not None
    assert worker.terminate() == 0
    worker.wait_for_event("worker.stopped")
    assert api.terminate() == 0


@pytest.mark.parametrize(
    ("script", "change", "message"),
    [
        ("yapbet-api", {"YAPBET_APP_DATABASE_PASSWORD_FILE": ""}, "PASSWORD_FILE is required in production"),
        (
            "yapbet-api",
            {"YAPBET_APP_DATABASE_URL": "", "YAPBET_APP_DATABASE_PASSWORD_FILE": ""},
            "missing configuration: YAPBET_APP_DATABASE_URL",
        ),
        (
            "yapbet-api",
            {"YAPBET_APP_DATABASE_URL": "postgresql://u:inline-secret-pw@127.0.0.1/db"},
            "must not contain a password",
        ),
        ("yapbet-api", {"YAPBET_APP_DATABASE_PASSWORD_FILE": "/nonexistent/pw"}, "missing or unreadable"),
        ("yapbet-api", {"YAPBET_FAILPOINTS": "x=kill"}, "only allowed with YAPBET_ENVIRONMENT=test"),
        (
            "yapbet-worker",
            {"YAPBET_MAINTENANCE_DATABASE_URL": "", "YAPBET_MAINTENANCE_DATABASE_PASSWORD_FILE": ""},
            "YAPBET_MAINTENANCE_DATABASE_URL",
        ),
        (
            "yapbet-worker",
            {"YAPBET_OUTBOX_SINK": "file", "YAPBET_OUTBOX_SINK_DIR": "/tmp/x"},
            "not allowed in production",
        ),
        (
            "yapbet-migrate",
            {"YAPBET_MIGRATE_DATABASE_URL": "", "YAPBET_MIGRATE_DATABASE_PASSWORD_FILE": ""},
            "YAPBET_MIGRATE_DATABASE_URL",
        ),
    ],
)
def test_production_refuses_incomplete_configuration(
    db: TestDatabase, script: str, change: dict[str, str], message: str
) -> None:
    env = db.env(YAPBET_ENVIRONMENT="production", **change)
    result = procs.run(script, env, timeout=30)
    assert result.returncode == 2, result.stdout + result.stderr
    line = json.loads(result.stderr.strip().splitlines()[-1])
    assert line["event"] == "startup.refused"
    assert message in line["message"]
    assert "inline-secret-pw" not in result.stderr + result.stdout


def test_world_readable_secret_file_is_refused(db: TestDatabase, tmp_path: Path) -> None:
    pw = tmp_path / "app.password"
    pw.write_text(db.cluster.passwords["yapbet_app_login"])
    pw.chmod(0o644)
    env = db.env(YAPBET_ENVIRONMENT="production", YAPBET_APP_DATABASE_PASSWORD_FILE=str(pw))
    result = procs.run("yapbet-api", env, timeout=30)
    assert result.returncode == 2
    assert "accessible by group or others" in result.stderr


# ---------------------------------------------------------------------------------------------------------------
# readiness


def _readyz(env: dict[str, str], logdir: Path, started: list[procs.Proc]) -> httpx.Response:
    api = procs.start_api(env, logdir / f"api-{uuid4().hex[:6]}.log", free_port())
    started.append(api)
    return httpx.get(f"{api.base_url}/readyz", timeout=10)


def test_readiness_fails_when_the_database_is_down(db: TestDatabase, logdir: Path, started: list[procs.Proc]) -> None:
    dead = f"postgresql://yapbet_app_login@127.0.0.1:{free_port()}/{db.name}"
    resp = _readyz(db.env(YAPBET_APP_DATABASE_URL=dead), logdir, started)
    assert resp.status_code == 503
    assert resp.json()["failed"] == ["database", "migrations"]
    assert httpx.get(f"{started[-1].base_url}/healthz").status_code == 200  # liveness is independent


def test_readiness_fails_when_migrations_are_behind(cluster: Cluster, logdir: Path, started: list[procs.Proc]) -> None:
    with fresh_database(cluster, template=None) as behind:
        cluster.bootstrap(behind.name)
        cluster.migrate(behind.name, "0001")
        resp = _readyz(behind.env(), logdir, started)
        assert resp.status_code == 503
        body = resp.json()
        assert body["failed"] == ["migrations"]
        assert body["checks"]["migrations"]["detail"] == f"database at 0001, image expects {EXPECTED_HEAD}"
        procs.stop(started.pop())


def _production_smtp(db: TestDatabase) -> dict[str, str]:
    """M1.9 A1: production delivers through the smtp sink only (the relay is never contacted by readiness)."""
    creds = str(db.cluster.password_file("yapbet_app_login"))
    return {
        "YAPBET_ENVIRONMENT": "production", "YAPBET_OUTBOX_SINK": "smtp", "YAPBET_SMTP_HOST": "smtp.invalid",
        "YAPBET_SMTP_FROM": "no-reply@yapbet.test", "YAPBET_SMTP_USERNAME_FILE": creds,
        "YAPBET_SMTP_PASSWORD_FILE": creds, "YAPBET_AUDIT_HEAD_DIR": str(db.cluster.secrets_dir / "audit-heads"),
    }  # fmt: skip


def test_production_readiness_rejects_a_test_clock(db: TestDatabase, logdir: Path, started: list[procs.Proc]) -> None:
    resp = _readyz(db.env(**_production_smtp(db), YAPBET_DEPLOYMENT_MODE="YAPCHAIN_BACKED"), logdir, started)
    assert resp.status_code == 503
    body = resp.json()
    assert body["failed"] == ["clock"]
    assert "a test_clock relation exists" in body["checks"]["clock"]["detail"]
    assert "yb_now body differs" in body["checks"]["clock"]["detail"]


def test_production_readiness_passes_on_a_production_database(
    cluster: Cluster, logdir: Path, started: list[procs.Proc]
) -> None:
    with fresh_database(cluster, template=None) as prod:
        cluster.bootstrap(prod.name)
        cluster.migrate(prod.name)
        cluster.init_mode(prod.name, "YAPCHAIN_BACKED")  # Stream B: a deployment without a mode is not ready
        resp = _readyz(prod.env(**_production_smtp(prod), YAPBET_DEPLOYMENT_MODE="YAPCHAIN_BACKED"), logdir, started)
        assert resp.status_code == 200, resp.text
        assert set(resp.json()["checks"]) == {"database", "migrations", "mode", "clock", "secrets"}
        # the test-only endpoint does not exist in production
        api = started[-1]
        r = httpx.post(
            f"{api.base_url}/api/v1/test/effects",
            json={"label": "a"},
            headers={"Idempotency-Key": str(uuid4())},
        )
        assert r.status_code == 404
        procs.stop(started.pop())


# ---------------------------------------------------------------------------------------------------------------
# idempotency under concurrency (T-CONC-03) and API crash (T-CRASH-03)


def _concurrent_posts(url: str, n: int, body: dict[str, Any], key: str) -> list[httpx.Response]:
    barrier = threading.Barrier(n)
    results: list[httpx.Response | None] = [None] * n

    def go(i: int) -> None:
        with httpx.Client(timeout=30) as client:
            barrier.wait()
            results[i] = client.post(url, json=body, headers={"Idempotency-Key": key})

    threads = [threading.Thread(target=go, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert all(r is not None for r in results)
    return [r for r in results if r is not None]


def test_concurrent_duplicates_apply_once_with_identical_responses(
    db: TestDatabase, logdir: Path, started: list[procs.Proc]
) -> None:
    api = procs.start_api(db.env(YAPBET_DB_POOL_MAX="20"), logdir / "api.log", free_port())
    started.append(api)
    key = str(uuid4())
    responses = _concurrent_posts(f"{api.base_url}/api/v1/test/effects", 12, {"label": "c", "delay_ms": 300}, key)
    assert {r.status_code for r in responses} == {201}
    assert len({r.content for r in responses}) == 1
    assert sorted(r.headers.get("idempotent-replayed", "false") for r in responses) == ["false"] + ["true"] * 11
    assert _query(db, "SELECT count(*) FROM yapbet.test_effect") == [(1,)]
    assert _query(db, "SELECT count(*) FROM yapbet.outbox_message") == [(1,)]


def test_duplicate_waits_at_most_five_seconds_then_in_progress(
    db: TestDatabase, logdir: Path, started: list[procs.Proc]
) -> None:
    api = procs.start_api(db.env(), logdir / "api.log", free_port())
    started.append(api)
    key = str(uuid4())
    url = f"{api.base_url}/api/v1/test/effects"
    body = {"label": "slow", "delay_ms": 7000}
    first: dict[str, httpx.Response] = {}
    t = threading.Thread(
        target=lambda: first.setdefault("r", httpx.post(url, json=body, headers={"Idempotency-Key": key}, timeout=30))
    )
    t.start()
    time.sleep(0.5)
    began = time.monotonic()
    waiting = httpx.post(url, json=body, headers={"Idempotency-Key": key}, timeout=30)
    waited = time.monotonic() - began
    assert waiting.status_code == 409
    assert waiting.json()["code"] == "IDEMPOTENCY_IN_PROGRESS"
    assert waiting.headers["retry-after"] == "1"
    assert 4.5 <= waited <= 6.5
    t.join()
    assert first["r"].status_code == 201
    replay = httpx.post(url, json=body, headers={"Idempotency-Key": key}, timeout=30)
    assert replay.status_code == 201 and replay.headers["idempotent-replayed"] == "true"
    assert replay.content == first["r"].content
    assert _query(db, "SELECT count(*) FROM yapbet.test_effect") == [(1,)]


def test_api_killed_before_commit_then_retry_applies_once(
    db: TestDatabase, logdir: Path, started: list[procs.Proc]
) -> None:
    key = str(uuid4())
    api = procs.start_api(db.env(YAPBET_FAILPOINTS="api.effect.before_commit=kill"), logdir / "a1.log", free_port())
    started.append(api)
    with pytest.raises(httpx.HTTPError):
        httpx.post(f"{api.base_url}/api/v1/test/effects", json={"label": "k"}, headers={"Idempotency-Key": key})
    assert api.popen.wait(timeout=10) == -signal.SIGKILL
    assert _query(db, "SELECT count(*) FROM yapbet.test_effect") == [(0,)]
    api2 = procs.start_api(db.env(), logdir / "a2.log", free_port())
    started.append(api2)
    for _ in range(2):
        r = httpx.post(f"{api2.base_url}/api/v1/test/effects", json={"label": "k"}, headers={"Idempotency-Key": key})
        assert r.status_code == 201
    assert _query(db, "SELECT count(*) FROM yapbet.test_effect") == [(1,)]


# ---------------------------------------------------------------------------------------------------------------
# worker crash recovery (T-CRASH-05) and outbox at-least-once


def test_worker_killed_mid_job_recovers_after_lease_expiry(
    db: TestDatabase, logdir: Path, started: list[procs.Proc]
) -> None:
    [job_id] = _enqueue_jobs(db, 1)
    w1 = procs.spawn(
        "yapbet-worker",
        db.env(**FAST_WORKER, YAPBET_WORKER_ID="w-killed", YAPBET_FAILPOINTS="job.after_effect=kill"),
        logdir / "w1.log",
    )
    started.append(w1)
    assert w1.popen.wait(timeout=20) == -signal.SIGKILL
    assert _query(db, "SELECT count(*) FROM yapbet.test_effect") == [(0,)]  # the effect rolled back
    leased = _query(db, "SELECT lease_owner, done_at FROM yapbet.job WHERE id = %s", job_id)
    assert leased == [("w-killed", None)]
    w2 = procs.spawn("yapbet-worker", db.env(**FAST_WORKER, YAPBET_WORKER_ID="w-restarted"), logdir / "w2.log")
    started.append(w2)
    _wait(
        lambda: _query(db, "SELECT done_at IS NOT NULL FROM yapbet.job WHERE id = %s", job_id) == [(True,)],
        what="job done after lease expiry",
    )
    assert _query(db, "SELECT source, count(*) FROM yapbet.test_effect GROUP BY source") == [(f"job:{job_id}", 1)]
    assert _query(db, "SELECT attempts FROM yapbet.job WHERE id = %s", job_id) == [(2,)]


def test_worker_killed_after_commit_does_not_repeat(db: TestDatabase, logdir: Path, started: list[procs.Proc]) -> None:
    [job_id] = _enqueue_jobs(db, 1)
    w1 = procs.spawn(
        "yapbet-worker",
        db.env(**FAST_WORKER, YAPBET_WORKER_ID="w-a", YAPBET_FAILPOINTS="job.after_commit=kill"),
        logdir / "w1.log",
    )
    started.append(w1)
    assert w1.popen.wait(timeout=20) == -signal.SIGKILL
    w2 = procs.spawn("yapbet-worker", db.env(**FAST_WORKER, YAPBET_WORKER_ID="w-b"), logdir / "w2.log")
    started.append(w2)
    time.sleep(3)  # longer than the lease
    assert _query(db, "SELECT count(*) FROM yapbet.test_effect") == [(1,)]
    assert _query(db, "SELECT attempts, done_at IS NOT NULL FROM yapbet.job WHERE id = %s", job_id) == [(1, True)]


def test_two_workers_one_killed_mid_batch(db: TestDatabase, logdir: Path, started: list[procs.Proc]) -> None:
    ids = _enqueue_jobs(db, 40, payload={"label": "b", "sleep_seconds": "0.05"})
    a = procs.spawn("yapbet-worker", db.env(**FAST_WORKER, YAPBET_WORKER_ID="w-a"), logdir / "a.log")
    b = procs.spawn("yapbet-worker", db.env(**FAST_WORKER, YAPBET_WORKER_ID="w-b"), logdir / "b.log")
    started.extend([a, b])
    _wait(lambda: _query(db, "SELECT count(*) FROM yapbet.test_effect")[0][0] >= 5, what="some progress")
    a.kill()
    _wait(
        lambda: _query(db, "SELECT count(*) FROM yapbet.job WHERE done_at IS NULL") == [(0,)],
        timeout=40,
        what="all jobs done",
    )
    rows = _query(db, "SELECT source, count(*) FROM yapbet.test_effect GROUP BY source")
    assert {r[0] for r in rows} == {f"job:{i}" for i in ids}
    assert {r[1] for r in rows} == {1}


def test_outbox_redelivers_after_a_crash_between_send_and_mark(
    db: TestDatabase, logdir: Path, tmp_path: Path, started: list[procs.Proc]
) -> None:
    pool = open_pool(db.target("app"), max_size=1, wait=True)
    try:
        with transaction(pool, strict_lock_order=True) as tx:
            outbox.enqueue(
                tx, channel="EMAIL", user_id=create_user(tx), template="t", payload={"n": "1"}, dedupe_key="m:1"
            )
    finally:
        pool.close()
    sink = tmp_path / "sink"
    env = db.env(**FAST_WORKER, YAPBET_OUTBOX_SINK="file", YAPBET_OUTBOX_SINK_DIR=str(sink))
    w1 = procs.spawn("yapbet-worker", {**env, "YAPBET_FAILPOINTS": "outbox.after_send=kill"}, logdir / "w1.log")
    started.append(w1)
    assert w1.popen.wait(timeout=20) == -signal.SIGKILL
    assert _query(db, "SELECT sent_at FROM yapbet.outbox_message") == [(None,)]
    w2 = procs.spawn("yapbet-worker", env, logdir / "w2.log")
    started.append(w2)
    _wait(lambda: _query(db, "SELECT sent_at IS NOT NULL FROM yapbet.outbox_message") == [(True,)], what="sent")
    deliveries = [json.loads(x)["dedupe_key"] for x in (sink / "outbox.jsonl").read_text().splitlines()]
    assert deliveries == ["m:1", "m:1"]  # at-least-once: delivered twice with the same key, never lost


# ---------------------------------------------------------------------------------------------------------------
# logging


def test_logs_never_contain_secrets_keys_bodies_or_addresses(
    db: TestDatabase, logdir: Path, started: list[procs.Proc]
) -> None:
    api = procs.start_api(db.env(), logdir / "api.log", free_port())
    worker = procs.spawn("yapbet-worker", db.env(**FAST_WORKER), logdir / "worker.log")
    started.extend([api, worker])
    key = str(uuid4())
    marker = "BODY-MARKER-7f3a"
    headers = {
        "Idempotency-Key": key,
        "X-Forwarded-For": "203.0.113.77",
        "Authorization": "Bearer token-value-9c1d",
        "Cookie": "__Host-yb_session=cookie-value-55aa",
    }
    url = f"{api.base_url}/api/v1/test/effects"
    assert httpx.post(url, json={"label": marker}, headers=headers).status_code == 201
    assert httpx.post(url, json={"label": marker}, headers=headers).status_code == 201
    assert httpx.post(url, json={"label": marker + "x"}, headers=headers).status_code == 422
    _wait(
        lambda: _query(db, "SELECT sent_at IS NOT NULL FROM yapbet.outbox_message") == [(True,)],
        what="dispatch",
    )
    procs.stop(api)
    procs.stop(worker)
    logs = api.logs() + worker.logs()
    forbidden = [
        *db.cluster.passwords.values(),
        key,
        marker,
        "203.0.113.77",
        "token-value-9c1d",
        "cookie-value-55aa",
    ]
    leaked = [value for value in forbidden if value in logs]
    assert leaked == []
    events = api.events()
    assert any(e.get("event") == "idempotency.replayed" and e.get("key_hash") == key_digest(key) for e in events)
    requests = [e for e in events if e.get("event") == "request" and e.get("route") == "/api/v1/test/effects"]
    assert [e["status"] for e in requests] == [201, 201, 422]
    assert all(e["request_id"] and e["service"] == "api" for e in requests)
    assert all(line.startswith("{") for line in api.logs().splitlines() if line.strip())


# ---------------------------------------------------------------------------------------------------------------
# M1.2 wiring: yapbet-admin bootstrap steps, chain ingestion, withdrawals and the invariant check in the worker


def _last(stdout: str) -> dict[str, Any]:
    """The command's result: its last stdout line (log lines come first)."""
    out: dict[str, Any] = json.loads(stdout.strip().splitlines()[-1])
    return out


def test_admin_bootstrap_then_worker_ingests_and_checks_invariants(
    db: TestDatabase, logdir: Path, started: list[procs.Proc]
) -> None:
    """``yapbet-admin`` creates the singleton accounts, the network and R; the worker then (at start) records a
    SCHEDULED invariant run under its advisory lock and ingests an executed deposit (credited once, the address that
    sent it verified), and a MANUAL run is recorded by ``yapbet-admin invariant-check``."""
    from tests.support import factories as f  # noqa: PLC0415

    env = db.env()
    assert procs.run("yapbet-admin", env, "bootstrap-ledger").returncode == 0
    again = procs.run("yapbet-admin", env, "bootstrap-ledger")  # idempotent
    assert again.returncode == 0 and len(_last(again.stdout)["singleton_accounts"]) == 7
    net = procs.run("yapbet-admin", env, "register-network", "--chain-id", "yapbet-localnet-1", "--genesis-hash",
                    "ab" * 32, "--min-fee", "1000", "--account-creation-fee", "1000000", "--max-memo-bytes", "128",
                    "--max-tx-ttl-ms", "3600000", "--second-node-threshold", str(10**15), "--start-height", "0")  # fmt: skip
    assert net.returncode == 0, net.stderr
    hot = f.tyap_address()
    for addr, role in ((hot, "HOT"), (f.tyap_address(), "COLD"), (f.tyap_address(), "ANCHOR")):
        r = procs.run("yapbet-admin", env, "register-reserve", "--address", addr, "--role", role)
        assert r.returncode == 0 and _last(r.stdout)["inserted"] is True, r.stderr
    bad = procs.run("yapbet-admin", env, "register-reserve", "--address", "tyap1qnotanaddress", "--role", "HOT")
    assert bad.returncode == 3
    pool = open_pool(db.target("app"), max_size=1, wait=True)
    try:
        with transaction(pool, strict_lock_order=True) as tx:
            user = f.create_user(tx)
            code = tx.execute(
                "INSERT INTO deposit_code (id, user_id, code) VALUES (gen_random_uuid(), %s, %s) RETURNING code",
                (user, "WORKERWIRINGCODE"),
            ).fetchone()
        sender = f.tyap_address()
        from yapbet.transfers.withdrawals import service as withdrawals  # noqa: PLC0415

        aid = withdrawals.register_address(pool, user_id=user, address=sender)
    finally:
        pool.close()
    assert code is not None
    with db.owner() as owner:
        txid = f.record_chain_tx(owner, sender=sender, recipient=hot, amount=5_000_000, memo=code[0].encode())
    worker = procs.spawn("yapbet-worker", db.env(**FAST_WORKER, YAPBET_CHAIN_POLL_SECONDS="0.2",
                                                 YAPBET_WORKER_ID="w-chain"), logdir / "w.log")  # fmt: skip
    started.append(worker)
    _wait(lambda: _query(db, "SELECT status FROM yapbet.deposit WHERE yap_tx_id = %s", txid) == [("CREDITED",)],
          what="deposit credited by the worker")  # fmt: skip
    _wait(lambda: _query(db, "SELECT run_trigger, ok FROM yapbet.invariant_check_run WHERE kind = 'INVARIANT'")
          == [("SCHEDULED", True)], what="scheduled invariant run at start")  # fmt: skip
    assert _query(db, "SELECT status FROM yapbet.withdrawal_address WHERE id = %s", aid) == [("VERIFIED",)]
    assert worker.terminate() == 0
    manual = procs.run("yapbet-admin", env, "invariant-check")
    assert manual.returncode == 0 and _last(manual.stdout)["ok"] is True, manual.stdout + manual.stderr
    assert _query(db, "SELECT count(*) FROM yapbet.posting WHERE yap_tx_id = %s", txid) == [(1,)]
    assert _query(db, "SELECT run_trigger FROM yapbet.invariant_check_run ORDER BY finished_at") == [
        ("SCHEDULED",), ("MANUAL",)]  # fmt: skip


def test_admin_generates_and_registers_the_log_signing_key(db: TestDatabase, tmp_path: Path) -> None:
    """M1.3 contracts §5: a fresh application key file (0600, never overwritten, only the key id printed) and its
    owner-role ``signing_key`` row (idempotent)."""
    env = db.env()
    key = tmp_path / "log-signing.key"
    gen = procs.run("yapbet-admin", env, "generate-log-key", "--out", str(key))
    assert gen.returncode == 0, gen.stderr
    key_id = _last(gen.stdout)["key_id"]
    assert key.stat().st_mode & 0o777 == 0o600 and key.read_text().split(":")[1].strip() not in gen.stdout
    assert procs.run("yapbet-admin", env, "generate-log-key", "--out", str(key)).returncode != 0
    first = procs.run("yapbet-admin", env, "register-log-key", "--key-file", str(key))
    again = procs.run("yapbet-admin", env, "register-log-key", "--key-file", str(key))
    assert (_last(first.stdout), _last(again.stdout)) == (
        {"key_id": key_id, "inserted": True},
        {"key_id": key_id, "inserted": False},
    ), first.stderr
    with db.app() as conn:
        row = conn.execute("SELECT purpose, algorithm FROM yapbet.signing_key WHERE key_id = %s", (key_id,)).fetchone()
    assert row == ("LOG_SIGNING", "ED25519")
