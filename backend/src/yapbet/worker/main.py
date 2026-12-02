"""Worker loop (database-design.md §8.1): due jobs, outbox dispatch, heartbeat, retention.

* due jobs: every ``worker_poll_seconds`` (and at start) claim up to 50 due jobs and process each in its own
  transaction (``yapbet.platform.jobs``); a full batch is followed immediately by the next one;
* ``outbox_dispatch``: continuously, every ``outbox_poll_seconds`` when idle;
* heartbeat: at start and every ``worker_heartbeat_seconds``;
* retention (idempotency records past ``expires_at``): every ``retention_interval_seconds`` as the maintenance role,
  under the session advisory lock ``yapbet:job:retention`` so only one worker runs it.

SIGTERM/SIGINT stop the loop after the current item; the process then closes its pools and exits 0. A killed worker
leaves leases behind that expire (``job_lease_seconds``, ``outbox_lease_seconds``).
"""

from __future__ import annotations

import logging
import signal
import threading
import time
from collections.abc import Callable
from types import FrameType

import psycopg
from psycopg_pool import ConnectionPool, PoolTimeout

from yapbet.config import Settings
from yapbet.db.pool import open_pool
from yapbet.logging import log_event
from yapbet.notifications import outbox
from yapbet.notifications.sinks import make_sink
from yapbet.platform import heartbeat, idempotency, jobs

logger = logging.getLogger("yapbet.worker")

JOB_BATCH = 50


def job_handlers(settings: Settings) -> dict[str, jobs.JobHandler]:
    handlers: dict[str, jobs.JobHandler] = {}
    if settings.is_test:
        from yapbet.worker.testing import TEST_HANDLERS  # noqa: PLC0415

        handlers.update(TEST_HANDLERS)
    return handlers


class Worker:
    def __init__(
        self,
        settings: Settings,
        app_pool: ConnectionPool,
        maintenance_pool: ConnectionPool | None,
        *,
        stop: threading.Event | None = None,
    ) -> None:
        self.settings = settings
        self.pool = app_pool
        self.maintenance_pool = maintenance_pool
        self.stop = stop or threading.Event()
        self.sink = make_sink(settings.outbox_sink, settings.outbox_sink_dir)
        self.handlers = job_handlers(settings)
        self.policy = jobs.RetryPolicy(
            base_seconds=float(settings.job_backoff_base_seconds), max_attempts=settings.job_max_attempts
        )

    def run_due_jobs(self) -> int:
        claimed = jobs.claim(
            self.pool,
            worker_id=self.settings.worker_id,
            lease_seconds=self.settings.job_lease_seconds,
            limit=JOB_BATCH,
        )
        for job in claimed:
            if self.stop.is_set():
                break  # remaining leases expire and the jobs are picked up again
            jobs.process(
                self.pool,
                job,
                handlers=self.handlers,
                worker_id=self.settings.worker_id,
                policy=self.policy,
                strict_lock_order=not self.settings.is_production,
            )
        return len(claimed)

    def run_retention(self) -> None:
        if self.maintenance_pool is None:
            return
        with self.maintenance_pool.connection() as conn:
            conn.autocommit = True
            got = conn.execute("SELECT pg_try_advisory_lock(hashtext('yapbet:job:retention'))").fetchone()
            if not got or not got[0]:
                return
            try:
                deleted = idempotency.purge_expired(conn)
                log_event(logger, logging.INFO, "retention.idempotency", count=deleted)
            finally:
                conn.execute("SELECT pg_advisory_unlock(hashtext('yapbet:job:retention'))")
                conn.autocommit = False

    def dispatch_outbox(self) -> int:
        return outbox.dispatch_once(self.pool, self.sink, lease_seconds=self.settings.outbox_lease_seconds)

    def _guard[T](self, name: str, step: Callable[[], T]) -> T | None:
        """Run one loop step; a database outage or a bug in one step never stops the loop."""
        try:
            return step()
        except (psycopg.Error, PoolTimeout) as exc:
            log_event(logger, logging.WARNING, f"{name}.unavailable", error_class=type(exc).__name__)
        except Exception:
            logger.exception("", extra={"event": f"{name}.error"})
        return None

    def run(self) -> None:
        s = self.settings
        log_event(logger, logging.INFO, "worker.started", worker_id=s.worker_id, environment=s.environment.value)
        self._guard("heartbeat", lambda: heartbeat.start(self.pool, s.worker_id))
        now = time.monotonic()
        next_heartbeat = now + s.worker_heartbeat_seconds
        next_jobs = now
        next_outbox = now
        next_retention = now
        while not self.stop.is_set():
            now = time.monotonic()
            if now >= next_heartbeat:
                self._guard("heartbeat", lambda: heartbeat.beat(self.pool, s.worker_id))
                next_heartbeat = now + s.worker_heartbeat_seconds
            if now >= next_jobs:
                claimed = self._guard("jobs", self.run_due_jobs) or 0
                next_jobs = now if claimed >= JOB_BATCH else now + s.worker_poll_seconds
            if now >= next_outbox and not self.stop.is_set():
                sent = self._guard("outbox", self.dispatch_outbox) or 0
                next_outbox = now if sent >= outbox.CLAIM_LIMIT else now + s.outbox_poll_seconds
            if now >= next_retention:
                self._guard("retention", self.run_retention)
                next_retention = now + s.retention_interval_seconds
            wake = min(next_heartbeat, next_jobs, next_outbox, next_retention)
            self.stop.wait(max(0.0, wake - time.monotonic()))
        log_event(logger, logging.INFO, "worker.stopped", worker_id=s.worker_id)


def run_worker(settings: Settings) -> None:
    assert settings.app_db is not None
    stop = threading.Event()

    def on_signal(signum: int, _frame: FrameType | None) -> None:
        log_event(logger, logging.INFO, "worker.stopping", signal=signal.Signals(signum).name)
        stop.set()

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    app_pool = open_pool(settings.app_db, max_size=2, statement_timeout="60s")
    maintenance_pool = (
        open_pool(settings.maintenance_db, max_size=1, statement_timeout="60s")
        if settings.maintenance_db is not None
        else None
    )
    try:
        Worker(settings, app_pool, maintenance_pool, stop=stop).run()
    finally:
        app_pool.close()
        if maintenance_pool is not None:
            maintenance_pool.close()
