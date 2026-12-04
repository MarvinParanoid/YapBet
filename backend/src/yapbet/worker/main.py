"""Worker loop (database-design.md §8.1): due jobs, outbox dispatch, chain steps, invariant check, heartbeat,
retention.

* due jobs: every ``worker_poll_seconds`` (and at start) claim up to 50 due jobs and process each in its own
  transaction (``yapbet.platform.jobs``); a full batch is followed immediately by the next one;
* ``outbox_dispatch``: continuously, every ``outbox_poll_seconds`` when idle;
* heartbeat: at start and every ``worker_heartbeat_seconds``;
* retention: every ``retention_interval_seconds`` as the maintenance role, under the session advisory lock
  ``yapbet:job:retention`` so only one worker runs it; each part in its own transaction and guarded on its own:
  idempotency records past ``expires_at``; the authentication tables (M1.5 stream A ``identity.retention``: login
  requests, sessions, WebAuthn challenges, destroyed monthly IP-hash keys); ended invitations with the D57 exception
  (stream B ``communities.retention``, DEC-7); rate counters (``platform.limits.purge_expired``), finished outbox
  messages after 30 days (``notifications.outbox.purge_finished``) and the M1.6 parts (``markets.retention``: consent
  drafts and decisions, decided review requests, promoted provisional grant identifiers);
* account lifecycle (M1.5 stream A, application role, every ``worker_poll_seconds``): confirmed operator email
  reassignments whose 72-hour delay has passed (``identity.reassignment.apply_due``, SEC-R3) and suspensions whose
  ``suspended_until`` has passed (``identity.suspension.reinstate_due``);
* ``signed_heads`` (M1.5 stream B, J4): at start and every ``signed_heads_interval_seconds`` (daily) under the session
  advisory lock ``yapbet:job:signed_heads``: every community-log entry has a valid signed head; a missing head is
  re-signed through ``evidence.log.sign_missing_head`` and alerted, an invalid one only alerted;
* ``audit_head`` (M1.9 A3, SEC-AL4): the daily signed head of the operator audit chain (``evidence.audit_heads``),
  checked at start and every quarter interval (at most hourly) under the session advisory lock
  ``yapbet:job:audit_head``; one head per interval is written to ``YAPBET_AUDIT_HEAD_DIR`` (and the optional
  ``YAPBET_AUDIT_HEAD_EXPORT_DIR``); a primary target without a fresh head is alerted (``audit_head.missing``);
* ``chain_ingest`` (stream C: inbound ``chain_tx`` → deposits and arrival postings, return finalisation, return
  cancellations) and then the withdrawal steps (stream B: approve due, ``SENT``, ``WITHDRAWAL_FINAL``, cancellation
  completion, reserve-transfer fees; M1.5 stream C: SEC-W7 anomaly flags and the SEC-W5 completion of cancellations
  to revoked addresses): at start and every ``chain_poll_seconds``; both are idempotent scans, one transaction per
  item, safe with several workers (unique keys and item locks). Since M1.5 the ingestion resolves deposit codes
  through the sealed lookup (``YAPBET_DEPOSIT_CODE_KEY_FILE``, SEC-DC2) and both steps issue the signed account
  receipts (deposit ``CREDITED``; withdrawal ``FINAL``/``REJECTED``) with the application log-signing key;
* ``advance_due`` (M1.3, stream F's ``markets.jobs.run_once`` then ``challenges.jobs.run_once``): time transitions
  of markets and challenges whose ``next_due_at ≤ yb_now()`` (closure, window end and settlement, challenge expiry,
  closure and settlement on silence; M1.6: consent expiry through ``core.advance``, review-request expiry and the
  names-hidden ``hidden_aggregates`` batch at every ``:00``/``:30`` boundary), at start and every
  ``worker_poll_seconds``. They write signed community-log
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

import functools
import logging
import signal
import threading
import time
from collections.abc import Callable
from datetime import timedelta
from types import FrameType
from typing import Any

import psycopg
from psycopg_pool import ConnectionPool, PoolTimeout

from yapbet.challenges import jobs as challenge_jobs
from yapbet.communities import retention as community_retention
from yapbet.config import Settings
from yapbet.db import deployment
from yapbet.db.pool import open_pool
from yapbet.db.tx import transaction
from yapbet.evidence import audit_heads, heads_job
from yapbet.evidence import log as community_log
from yapbet.evidence.log_signing import load_signer
from yapbet.identity import reassignment, suspension
from yapbet.identity import retention as identity_retention
from yapbet.ledger import invariants
from yapbet.logging import log_event
from yapbet.markets import aggregates
from yapbet.markets import jobs as market_jobs
from yapbet.markets import retention as markets_retention
from yapbet.notifications import outbox
from yapbet.notifications.sinks import make_sink
from yapbet.platform import heartbeat, idempotency, jobs, limits
from yapbet.resolution.common import Ctx
from yapbet.transfers.deposits import ingest, sealing
from yapbet.transfers.deposits.attribution import FundingConfig
from yapbet.transfers.receipts import ReceiptIssuer
from yapbet.transfers.withdrawals import worker as withdrawals

logger = logging.getLogger("yapbet.worker")

JOB_BATCH = 50
INVARIANT_LOCK = "yapbet:job:invariant_check"
HEADS_LOCK = "yapbet:job:signed_heads"
AUDIT_HEADS_LOCK = "yapbet:job:audit_head"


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
        self.sink = make_sink(
            settings.outbox_sink, settings.outbox_sink_dir, production=settings.is_production, smtp=settings.smtp
        )
        self.handlers = job_handlers(settings)
        self.policy = jobs.RetryPolicy(
            base_seconds=float(settings.job_backoff_base_seconds), max_attempts=settings.job_max_attempts
        )
        # Stream B (docs/spec/standalone-contract.md §4): the job set follows the stored mode, read once (a mode never
        # changes while a process runs). A database without a mode row stops the worker (fail closed); a database that
        # cannot be reached yet leaves the mode unknown and the loop retries (no chain job runs meanwhile). A STANDALONE
        # worker schedules no chain job and builds no funding configuration, sealer or receipt issuer.
        self.mode: deployment.Mode | None = None
        self.chain_enabled = False
        self.funding: FundingConfig | None = None
        self.sealer: sealing.DepositCodeSealer | None = None
        self.receipts: ReceiptIssuer | None = None
        self.ctx = advance_context(settings)
        self._resolve_mode(initial=True)
        self.rate_limits = limits.from_settings(settings)
        self.next_heartbeat = 0.0

    def _resolve_mode(self, *, initial: bool = False) -> None:
        """Read the stored mode and build the chain collaborators of a YAPCHAIN_BACKED worker (once)."""
        if self.mode is not None:
            return
        try:
            with self.pool.connection() as conn:
                record = deployment.read(conn)
                conn.rollback()
        except psycopg.Error, PoolTimeout:
            if initial:
                log_event(logger, logging.WARNING, "mode.unavailable")
                return
            raise
        if record is None:
            raise deployment.ModeMissingError("no deployment mode is recorded: run `yapbet-admin init-mode`")
        self.chain_enabled = record.mode is deployment.Mode.YAPCHAIN_BACKED
        if self.chain_enabled:
            self.funding = FundingConfig.from_settings(self.settings)
            # M1.5 (CR-C1): the sealed deposit-code lookup (SEC-DC2) and the account-receipt issuer (the same
            # application log-signing key as advance_due; never a YapChain key)
            self.sealer = sealing.from_settings(self.settings)
            self.receipts = ReceiptIssuer.from_settings(self.settings, None if self.ctx is None else self.ctx.signer)
        self.mode = record.mode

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
                parts: list[tuple[str, Callable[[psycopg.Connection[Any]], int]]] = [
                    ("retention.auth", self._auth_retention),
                    ("retention.invitations", self._invitation_retention),
                    ("retention.rate_counters", lambda c: limits.purge_expired(c, self.rate_limits)),
                    ("retention.outbox", outbox.purge_finished),
                    ("retention.markets", lambda c: markets_retention.run(c).total),
                    ("retention.grant_identifiers", identity_retention.purge_promoted_grant_identifiers),
                ]
                for event, part in parts:
                    self._guard(event, functools.partial(self._retain, conn, event, part))
            finally:
                conn.execute("SELECT pg_advisory_unlock(hashtext('yapbet:job:retention'))")
                conn.autocommit = False

    @staticmethod
    def _retain(conn: psycopg.Connection[Any], event: str, step: Callable[[psycopg.Connection[Any]], int]) -> int:
        """One retention part in its own transaction on the maintenance connection; logs the count only (PRV-D3)."""
        with conn.transaction():
            count = step(conn)
        log_event(logger, logging.INFO, event, count=count)
        return count

    @staticmethod
    def _auth_retention(conn: psycopg.Connection[Any]) -> int:
        r = identity_retention.run(conn)
        return r.login_requests + r.sessions + r.challenges + r.ip_hash_keys_destroyed

    @staticmethod
    def _invitation_retention(conn: psycopg.Connection[Any]) -> int:
        r = community_retention.purge_invitations(conn)
        return r.uses_deleted + r.invitations_deleted

    def run_account_lifecycle(self) -> int:
        """SEC-R3 reassignments due and suspensions that ended (each batch in its own transaction)."""
        strict = not self.settings.is_production
        with transaction(self.pool, strict_lock_order=strict) as tx:
            applied = reassignment.apply_due(tx, self.settings.member_id_key)
        with transaction(self.pool, strict_lock_order=strict) as tx:
            reinstated = suspension.reinstate_due(tx)
        if applied or reinstated:
            log_event(logger, logging.INFO, "account_lifecycle.pass", count=applied + reinstated)
        return applied + reinstated

    def run_signed_heads(self) -> heads_job.HeadsReport | None:
        """The daily J4 job unless another worker holds its session advisory lock; without the application
        log-signing key it only reports gaps."""
        with self.pool.connection() as conn:
            conn.autocommit = True
            got = conn.execute("SELECT pg_try_advisory_lock(hashtext(%s))", (HEADS_LOCK,)).fetchone()
            if not got or not got[0]:
                return None
            try:
                return heads_job.run(
                    self.pool,
                    None if self.ctx is None else self.ctx.signer,
                    sign_missing=community_log.sign_missing_head,
                    strict_lock_order=not self.settings.is_production,
                )
            finally:
                conn.execute("SELECT pg_advisory_unlock(hashtext(%s))", (HEADS_LOCK,))
                conn.autocommit = False

    def run_audit_heads(self) -> audit_heads.RunReport | None:
        """M1.9 A3: the daily signed audit-log head (SEC-AL4) into the configured target(s), under the session
        advisory lock so one worker writes it; without a target the step does nothing."""
        s = self.settings
        if s.audit_head_dir is None:
            return None
        targets = [audit_heads.PathTarget(s.audit_head_dir)]
        if s.audit_head_export_dir is not None:
            targets.append(audit_heads.PathTarget(s.audit_head_export_dir))
        with self.pool.connection() as conn:
            conn.autocommit = True
            got = conn.execute("SELECT pg_try_advisory_lock(hashtext(%s))", (AUDIT_HEADS_LOCK,)).fetchone()
            if not got or not got[0]:
                return None
            try:
                return audit_heads.run(
                    conn,
                    None if self.ctx is None else self.ctx.signer,
                    s.operator_id,
                    targets,
                    interval=timedelta(seconds=s.audit_head_interval_seconds),
                )
            finally:
                conn.execute("SELECT pg_advisory_unlock(hashtext(%s))", (AUDIT_HEADS_LOCK,))
                conn.autocommit = False

    def run_chain_ingest(self) -> ingest.IngestReport:
        assert self.funding is not None  # only scheduled in a YAPCHAIN_BACKED deployment
        report = ingest.run_once(self.pool, self.funding, strict_lock_order=not self.settings.is_production,
                                 sealer=self.sealer, receipts=self.receipts)  # fmt: skip
        if report.outcomes or report.returns_finalised or report.cancellations_completed:
            log_event(logger, logging.INFO, "chain_ingest.pass", count=sum(report.outcomes.values()))
        return report

    def run_withdrawals(self) -> withdrawals.RunReport:
        return withdrawals.run_once(
            self.pool,
            strict=not self.settings.is_production,
            auto_approve=self.settings.withdrawal_auto_approve,
            receipts=self.receipts,
        )

    def run_advance_due(self) -> int:
        """Markets (incl. consent expiry, ``lifecycle.expire_consent`` through ``core.advance``), then challenges, then
        the M1.6 steps: review-request expiry (D67) and the names-hidden ``hidden_aggregates`` batch of the latest
        ``:00``/``:30`` boundary (``aggregates.run_once``: it writes only markets that miss that boundary's batch, so
        calling it every pass publishes each boundary once, right after it, by the database clock)."""
        if self.ctx is None:
            return 0
        strict = not self.settings.is_production
        changed = market_jobs.run_once(self.pool, self.ctx, strict_lock_order=strict)
        changed += challenge_jobs.run_once(self.pool, self.ctx, strict_lock_order=strict)
        changed += market_jobs.expire_review_requests(self.pool, strict_lock_order=strict)
        batches = aggregates.run_once(self.pool, self.ctx, strict_lock_order=strict)
        reminders = market_jobs.write_reminders(self.pool, strict_lock_order=strict)
        if batches:
            log_event(logger, logging.INFO, "hidden_aggregates.pass", count=batches)
        if changed:
            log_event(logger, logging.INFO, "advance_due.pass", count=changed)
        return changed + batches + reminders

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
        except deployment.ModeMissingError:
            raise  # fail closed: a deployment without a mode is not served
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
        next_heads = now
        next_audit_head = now
        while not self.stop.is_set():
            now = time.monotonic()
            self._beat_if_due()
            if now >= next_invariant and not self.stop.is_set():
                self._step("invariant_check", self.run_invariant_check)
                next_invariant = now + s.invariant_interval_seconds
            if self.mode is None:
                self._step("mode", self._resolve_mode)
            if self.chain_enabled and now >= next_chain and not self.stop.is_set():
                self._step("chain_ingest", self.run_chain_ingest)
                self._step("withdrawals", self.run_withdrawals)
                next_chain = time.monotonic() + s.chain_poll_seconds
            if now >= next_heads and not self.stop.is_set():
                self._step("signed_heads", self.run_signed_heads)
                next_heads = now + s.signed_heads_interval_seconds
            if now >= next_audit_head and not self.stop.is_set():
                self._step("audit_head", self.run_audit_heads)
                next_audit_head = now + min(s.audit_head_interval_seconds / 4, 3600.0)
            if now >= next_jobs:
                self._step("advance_due", self.run_advance_due)
                self._step("account_lifecycle", self.run_account_lifecycle)
                claimed = self._guard("jobs", self.run_due_jobs) or 0
                next_jobs = now if claimed >= JOB_BATCH else now + s.worker_poll_seconds
            if now >= next_outbox and not self.stop.is_set():
                sent = self._guard("outbox", self.dispatch_outbox) or 0
                next_outbox = now if sent >= outbox.CLAIM_LIMIT else now + s.outbox_poll_seconds
            if now >= next_retention:
                self._guard("retention", self.run_retention)
                next_retention = now + s.retention_interval_seconds
            wake = min(self.next_heartbeat, next_jobs, next_outbox, next_retention, next_invariant, next_heads,
                       next_audit_head)  # fmt: skip
            if self.chain_enabled:
                wake = min(wake, next_chain)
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
