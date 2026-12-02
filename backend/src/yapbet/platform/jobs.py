"""Generic due-item queue (table ``job``, revision 0002) with leases, retries and poison items.

* ``enqueue`` inserts a job in the caller's transaction (``dedupe_key`` unique: enqueueing twice is a no-op).
* ``claim`` leases due jobs in a short transaction: ``FOR UPDATE SKIP LOCKED`` picks rows nobody else is claiming,
  ``leased_until = yb_now() + lease`` hides them from other workers. A worker killed after claiming leaves the lease
  behind; the job becomes claimable again when the lease expires (crash recovery).
* ``process`` runs one job in its own transaction: it locks the row, re-checks that it is not done and still leased
  by this worker, runs the handler (whose effects share the transaction) and sets ``done_at`` in the same commit.
  A crash before the commit rolls the effects back; after the commit the job is done. Effects are therefore applied
  exactly once for database effects, without relying on the handler being idempotent.
* A handler error is classified (database-design.md §8.3): transient (serialization, deadlock, lock or statement
  timeout, connection loss) → the lease is released and the job runs again next round, not counted; deterministic
  → ``job_item_failure`` is upserted in a new transaction with exponential backoff
  ``min(base · 2^(attempts−1), 1 h)`` ± 20 % jitter; after ``max_attempts`` the job is quarantined (poison) and skipped
  until an operator deletes the failure row.
"""

from __future__ import annotations

import contextlib
import logging
import random
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID, uuid7

import psycopg
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool, PoolTimeout

from yapbet import failpoints
from yapbet.db.tx import LockLevel, Tx, transaction
from yapbet.logging import log_event

logger = logging.getLogger(__name__)

TRANSIENT_SQLSTATES = frozenset({"40001", "40P01", "55P03", "57014"})
MAX_BACKOFF_SECONDS = 3600.0


@dataclass(frozen=True)
class Job:
    id: UUID
    kind: str
    payload: dict[str, Any]
    attempts: int


JobHandler = Callable[[Tx, Job], None]


@dataclass(frozen=True)
class RetryPolicy:
    base_seconds: float = 30.0
    max_attempts: int = 8

    def delay(self, attempts: int, rng: random.Random | None = None) -> float:
        raw = min(self.base_seconds * 2 ** max(attempts - 1, 0), MAX_BACKOFF_SECONDS)
        jitter: float = (rng or random).uniform(0.8, 1.2)
        return float(raw * jitter)


def enqueue(
    tx: Tx,
    *,
    kind: str,
    dedupe_key: str,
    payload: dict[str, Any] | None = None,
    due_at: datetime | None = None,
) -> UUID | None:
    """Insert a job in the caller's transaction; returns its id, or ``None`` if the dedupe key already exists."""
    row = tx.execute(
        """
        INSERT INTO job (id, kind, dedupe_key, payload, due_at)
        VALUES (%s, %s, %s, %s, coalesce(%s, yb_now()))
        ON CONFLICT (dedupe_key) DO NOTHING
        RETURNING id
        """,
        (uuid7(), kind, dedupe_key, Jsonb(payload or {}), due_at),
    ).fetchone()
    return None if row is None else row[0]


def claim(pool: ConnectionPool, *, worker_id: str, lease_seconds: int, limit: int = 50) -> list[Job]:
    with pool.connection() as conn, conn.transaction():
        rows = conn.execute(
            """
            UPDATE job SET lease_owner = %(worker)s,
                           leased_until = yb_now() + make_interval(secs => %(lease)s),
                           attempts = attempts + 1
             WHERE id IN (
               SELECT j.id FROM job j
                WHERE j.done_at IS NULL
                  AND j.due_at <= yb_now()
                  AND (j.leased_until IS NULL OR j.leased_until <= yb_now())
                  AND NOT EXISTS (SELECT 1 FROM job_item_failure f
                                   WHERE f.item_type = 'JOB' AND f.item_id = j.id
                                     AND (f.quarantined_at IS NOT NULL OR f.next_attempt_at > yb_now()))
                ORDER BY j.due_at, j.id
                LIMIT %(limit)s
                FOR UPDATE SKIP LOCKED)
            RETURNING id, kind, payload, attempts
            """,
            {"worker": worker_id, "lease": lease_seconds, "limit": limit},
        ).fetchall()
    return [Job(id=r[0], kind=r[1], payload=r[2], attempts=r[3]) for r in rows]


def _release(pool: ConnectionPool, job_id: UUID, worker_id: str) -> None:
    with pool.connection() as conn, conn.transaction():
        conn.execute(
            """UPDATE job SET lease_owner = NULL, leased_until = NULL
                WHERE id = %s AND lease_owner = %s AND done_at IS NULL""",
            (job_id, worker_id),
        )


def _record_failure(pool: ConnectionPool, job: Job, worker_id: str, error: str, policy: RetryPolicy) -> int:
    with pool.connection() as conn, conn.transaction():
        row = conn.execute(
            """
            INSERT INTO job_item_failure AS f
              (item_type, item_id, attempts, first_failed_at, last_failed_at, last_error, next_attempt_at)
            VALUES ('JOB', %(id)s, 1, yb_now(), yb_now(), %(error)s, yb_now())
            ON CONFLICT (item_type, item_id) DO UPDATE
               SET attempts = f.attempts + 1, last_failed_at = yb_now(), last_error = %(error)s
            RETURNING attempts
            """,
            {"id": job.id, "error": error},
        ).fetchone()
        assert row is not None
        attempts = int(row[0])
        delay = policy.delay(attempts)
        conn.execute(
            """
            UPDATE job_item_failure
               SET next_attempt_at = yb_now() + make_interval(secs => %s),
                   quarantined_at = CASE WHEN %s THEN yb_now() END
             WHERE item_type = 'JOB' AND item_id = %s
            """,
            (delay, attempts >= policy.max_attempts, job.id),
        )
        conn.execute(
            """UPDATE job SET lease_owner = NULL, leased_until = NULL
                WHERE id = %s AND lease_owner = %s AND done_at IS NULL""",
            (job.id, worker_id),
        )
    return attempts


def _handler_for(handlers: dict[str, JobHandler], kind: str) -> JobHandler:
    handler = handlers.get(kind)
    if handler is None:
        raise LookupError(f"no handler for job kind {kind!r}")
    return handler


def process(
    pool: ConnectionPool,
    job: Job,
    *,
    handlers: dict[str, JobHandler],
    worker_id: str,
    policy: RetryPolicy,
    strict_lock_order: bool,
) -> str:
    """Run one claimed job; returns ``done``, ``skipped``, ``retry`` or ``failed``."""
    try:
        with transaction(pool, strict_lock_order=strict_lock_order) as tx:
            row = tx.lock(
                LockLevel.ITEM,
                "SELECT done_at, lease_owner FROM job WHERE id = %s FOR UPDATE",
                (job.id,),
                key=str(job.id),
            ).fetchone()
            if row is None or row[0] is not None or row[1] != worker_id:
                return "skipped"  # done meanwhile, or the lease expired and another worker took it
            handler = _handler_for(handlers, job.kind)
            failpoints.hit("job.before_effect")
            handler(tx, job)
            failpoints.hit("job.after_effect")
            tx.execute(
                "UPDATE job SET done_at = yb_now(), lease_owner = NULL, leased_until = NULL WHERE id = %s",
                (job.id,),
            )
            tx.execute("DELETE FROM job_item_failure WHERE item_type = 'JOB' AND item_id = %s", (job.id,))
        failpoints.hit("job.after_commit")
    except (psycopg.OperationalError, PoolTimeout) as exc:
        sqlstate = getattr(exc, "sqlstate", None)
        if isinstance(exc, PoolTimeout) or sqlstate is None or sqlstate in TRANSIENT_SQLSTATES:
            log_event(
                logger,
                logging.WARNING,
                "job.transient",
                job_id=str(job.id),
                job_kind=job.kind,
                sqlstate=sqlstate,
            )
            with contextlib.suppress(psycopg.Error, PoolTimeout):  # otherwise the lease expires on its own
                _release(pool, job.id, worker_id)
            return "retry"
        return _failed(pool, job, worker_id, exc, policy)
    except failpoints.FailpointError as exc:
        return _failed(pool, job, worker_id, exc, policy)
    except Exception as exc:  # noqa: BLE001 - every other error is deterministic for the queue
        return _failed(pool, job, worker_id, exc, policy)
    log_event(logger, logging.INFO, "job.done", job_id=str(job.id), job_kind=job.kind, attempts=job.attempts)
    return "done"


def _failed(pool: ConnectionPool, job: Job, worker_id: str, exc: BaseException, policy: RetryPolicy) -> str:
    sqlstate = getattr(exc, "sqlstate", None)
    # last_error carries the class and SQLSTATE only: messages may quote data (no personal data, §8.3).
    error = type(exc).__name__ + (f" {sqlstate}" if sqlstate else "")
    attempts = _record_failure(pool, job, worker_id, error, policy)
    quarantined = attempts >= policy.max_attempts
    log_event(
        logger,
        logging.ERROR if quarantined else logging.WARNING,
        "job.quarantined" if quarantined else "job.failed",
        job_id=str(job.id),
        job_kind=job.kind,
        attempts=attempts,
        error_class=type(exc).__name__,
        sqlstate=sqlstate,
    )
    return "failed"
