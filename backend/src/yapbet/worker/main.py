"""Worker loop (database-design.md §8.1): due jobs, outbox dispatch, chain steps, invariant check, heartbeat,
retention.

* due jobs: every ``worker_poll_seconds`` (and at start) claim up to 50 due jobs and process each in its own
  transaction (``yapbet.platform.jobs``); a full batch is followed immediately by the next one;
* ``outbox_dispatch``: continuously, every ``outbox_poll_seconds`` when idle;
* heartbeat: at start and every ``worker_heartbeat_seconds``;
* retention (idempotency records past ``expires_at``): every ``retention_interval_seconds`` as the maintenance role,
  under the session advisory lock ``yapbet:job:retention`` so only one worker runs it;
* ``chain_ingest`` (stream C: inbound ``chain_tx`` → deposits and arrival postings, return finalisation, return
  cancellations) and then the withdrawal steps (stream B: approve due, ``SENT``, ``WITHDRAWAL_FINAL``, cancellation
  completion, reserve-transfer fees): at start and every ``chain_poll_seconds``; both are idempotent scans, one
  transaction per item, safe with several workers (unique keys and item locks);
* ``advance_due`` (M1.3, stream F's ``markets.jobs.run_once`` then ``challenges.jobs.run_once``): time transitions
  of markets and challenges whose ``next_due_at ≤ yb_now()`` (closure, window end and settlement, challenge expiry,
  closure and settlement on silence), at start and every ``worker_poll_seconds``. They write signed community-log
  entries, so the worker loads the **application** log-signing key (``YAPBET_LOG_SIGNING_KEY_FILE``; never a YapChain
  key) and ``k_member`` (``YAPBET_MEMBER_ID_KEY_FILE``); without them (development only — production refuses to start,
  ``require_app_secrets``) the step is skipped with a warning;
* ``invariant_check`` (stream A, accounting §7): at start and every ``invariant_interval_seconds`` (hourly), under the
  session advisory lock ``yapbet:job:invariant_check`` so only one worker runs it (``run_trigger = SCHEDULED``).

Every step is guarded (a database outage or a bug in one step never stops the loop) and followed by a heartbeat
when one is due, so a long step does not make the worker look dead.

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

from yapbet.challenges import jobs as challenge_jobs
from yapbet.config import Settings
from yapbet.db.pool import open_pool
from yapbet.evidence.log_signing import load_signer
from yapbet.ledger import invariants
from yapbet.logging import log_event
from yapbet.markets import jobs as market_jobs
from yapbet.notifications import outbox
from yapbet.notifications.sinks import make_sink
from yapbet.platform import heartbeat, idempotency, jobs
from yapbet.resolution.common import Ctx
from yapbet.transfers.deposits import ingest
from yapbet.transfers.deposits.attribution import FundingConfig
from yapbet.transfers.withdrawals import worker as withdrawals

logger = logging.getLogger("yapbet.worker")

JOB_BATCH = 50
INVARIANT_LOCK = "yapbet:job:invariant_check"


def job_handlers(settings: Settings) -> dict[str, jobs.JobHandler]:
    handlers: dict[str, jobs.JobHandler] = {}
    if settings.is_test:
        from yapbet.worker.testing import TEST_HANDLERS  # noqa: PLC0415

        handlers.update(TEST_HANDLERS)
    return handlers


def advance_context(settings: Settings) -> Ctx | None:
    """The application log-signing key and ``k_member`` for ``advance_due`` (``None``: not configured, skip)."""
    if settings.log_signing_key_file is None or settings.member_id_key is None:
        log_event(logger, logging.WARNING, "advance_due.disabled", reason="log-signing key or k_member not configured")
        return None
    signer = load_signer(settings.log_signing_key_file, strict=settings.is_production)
    return Ctx(signer=signer, k_member=settings.member_id_key)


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
        self.sink = make_sink(settings.outbox_sink, settings.outbox_sink_dir, production=settings.is_production)
        self.handlers = job_handlers(settings)
        self.policy = jobs.RetryPolicy(
            base_seconds=float(settings.job_backoff_base_seconds), max_attempts=settings.job_max_attempts
        )
        self.funding = FundingConfig.from_settings(settings)
        self.ctx = advance_context(settings)
        self.next_heartbeat = 0.0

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

    def run_chain_ingest(self) -> ingest.IngestReport:
        report = ingest.run_once(self.pool, self.funding, strict_lock_order=not self.settings.is_production)
        if report.outcomes or report.returns_finalised or report.cancellations_completed:
            log_event(logger, logging.INFO, "chain_ingest.pass", count=sum(report.outcomes.values()))
        return report

    def run_withdrawals(self) -> withdrawals.RunReport:
        return withdrawals.run_once(
            self.pool, strict=not self.settings.is_production, auto_approve=self.settings.withdrawal_auto_approve
        )

    def run_advance_due(self) -> int:
        """Markets, then challenges (independent items; each in its own transactions)."""
        if self.ctx is None:
            return 0
        strict = not self.settings.is_production
        changed = market_jobs.run_once(self.pool, self.ctx, strict_lock_order=strict)
        changed += challenge_jobs.run_once(self.pool, self.ctx, strict_lock_order=strict)
        if changed:
            log_event(logger, logging.INFO, "advance_due.pass", count=changed)
        return changed

    def run_invariant_check(self) -> invariants.RunReport | None:
        """One ``invariant_check`` run unless another worker holds the session advisory lock (it runs it then)."""
        with self.pool.connection() as conn:
            conn.autocommit = True
            got = conn.execute("SELECT pg_try_advisory_lock(hashtext(%s))", (INVARIANT_LOCK,)).fetchone()
            if not got or not got[0]:
                return None
            try:
                return invariants.run_invariant_check(
                    self.pool, strict_lock_order=not self.settings.is_production, run_trigger="SCHEDULED"
                )
            finally:
                conn.execute("SELECT pg_advisory_unlock(hashtext(%s))", (INVARIANT_LOCK,))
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

    def _beat_if_due(self) -> None:
        now = time.monotonic()
        if now >= self.next_heartbeat:
            self._guard("heartbeat", lambda: heartbeat.beat(self.pool, self.settings.worker_id))
            self.next_heartbeat = now + self.settings.worker_heartbeat_seconds

    def _step[T](self, name: str, step: Callable[[], T]) -> T | None:
        """A guarded loop step followed by a heartbeat when one is due."""
        out = self._guard(name, step)
        self._beat_if_due()
        return out

    def run(self) -> None:
        s = self.settings
        log_event(logger, logging.INFO, "worker.started", worker_id=s.worker_id, environment=s.environment.value)
        self._guard("heartbeat", lambda: heartbeat.start(self.pool, s.worker_id))
        now = time.monotonic()
        self.next_heartbeat = now + s.worker_heartbeat_seconds
        next_jobs = now
        next_outbox = now
        next_retention = now
        next_chain = now
        next_invariant = now
        while not self.stop.is_set():
            now = time.monotonic()
            self._beat_if_due()
            if now >= next_invariant and not self.stop.is_set():
                self._step("invariant_check", self.run_invariant_check)
                next_invariant = now + s.invariant_interval_seconds
            if now >= next_chain and not self.stop.is_set():
                self._step("chain_ingest", self.run_chain_ingest)
                self._step("withdrawals", self.run_withdrawals)
                next_chain = time.monotonic() + s.chain_poll_seconds
            if now >= next_jobs:
                self._step("advance_due", self.run_advance_due)
                claimed = self._guard("jobs", self.run_due_jobs) or 0
                next_jobs = now if claimed >= JOB_BATCH else now + s.worker_poll_seconds
            if now >= next_outbox and not self.stop.is_set():
                sent = self._guard("outbox", self.dispatch_outbox) or 0
                next_outbox = now if sent >= outbox.CLAIM_LIMIT else now + s.outbox_poll_seconds
            if now >= next_retention:
                self._guard("retention", self.run_retention)
                next_retention = now + s.retention_interval_seconds
            wake = min(self.next_heartbeat, next_jobs, next_outbox, next_retention, next_chain, next_invariant)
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
