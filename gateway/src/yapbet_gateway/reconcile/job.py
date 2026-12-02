"""``reserve_reconcile`` (accounting §9.4–§9.5; state machines §10; M1.2 contract §8.2). The gateway does the whole
procedure and is the only writer of ``RESERVE`` runs (``check_run_writer_guard``):

1. network identity of the own node = ``chain_network`` (else :class:`~yapbet_gateway.errors.NetworkMismatch`, no
   run row);
2. a consistent cut (:mod:`.cut`); none after 5 attempts → ``INCONCLUSIVE`` (``NO_CONSISTENT_CUT``; an unreachable
   node is recorded the same way, cause ``CHAIN_UNAVAILABLE``, so it escalates);
3. wait (≤ ``ingest_wait_s``, default 2 min) until the watcher cursor ``C ≥ H`` and every recorded transaction up to
   ``H`` is posted; then one ``REPEATABLE READ`` ledger snapshot (:mod:`.snapshot`);
4. classify (:mod:`.classify`); a chain whose last block is older than ``stale_after_ms`` (default 15 min,
   T-CHAIN-07) is never a ``PASS``;
5. one write transaction (serialised by an advisory lock; no other domain lock): the run row, then the flags —
   ``SHORTFALL`` raises ``withdrawals_frozen``, ``settlement_frozen``, ``exposure_frozen`` with cause
   ``RESERVE_SHORTFALL``; after ``escalation_runs`` (K = 6) consecutive scheduled runs, or ``escalation_minutes``
   (T = 60) since the last ``PASS``, without a ``PASS`` the same three with cause ``RECONCILE_STALLED``; a
   ``PASS`` lifts (only) ``RECONCILE_STALLED`` freezes set before the run started (``system_flag_guard`` checks it).
   The gateway raises, it never lifts anything else; an active freeze keeps its cause, except that
   ``RECONCILE_STALLED`` is upgraded to ``RESERVE_SHORTFALL``.

Scheduled runs (every 10 min) advance K; event runs (after reserve activity or a foreign transaction) and manual
runs (operator, restore drill) may ``PASS`` and reset it but do not advance it. The trigger is the run row's
``run_trigger`` column (revision 0005).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any
from uuid import uuid4

from psycopg.types.json import Jsonb

from yapbet_gateway.adapter import ChainAdapter
from yapbet_gateway.db import Connection, transaction
from yapbet_gateway.errors import ChainUnavailable, GatewayError
from yapbet_gateway.schema import FreezeCause, FreezeFlag, ReconcileResult
from yapbet_gateway.watcher.core import check_network, read_network

from .classify import Cause, Classification, classify, no_cut
from .cut import take_cut
from .snapshot import LedgerTotals, ingested_up_to, read_snapshot

log = logging.getLogger("yapbet_gateway.reconcile")

SET_BY = "gateway:reserve_reconcile"
ALL_FLAGS = (FreezeFlag.EXPOSURE_FROZEN, FreezeFlag.SETTLEMENT_FROZEN, FreezeFlag.WITHDRAWALS_FROZEN)
ADVISORY_KEY = "yapbet:reserve_reconcile"


class Trigger(StrEnum):  # invariant_check_run.run_trigger
    SCHEDULED = "SCHEDULED"
    EVENT = "EVENT"
    MANUAL = "MANUAL"


@dataclass(frozen=True, slots=True)
class ReconcileSettings:
    max_cut_attempts: int = 5
    ingest_wait_s: float = 120.0
    poll_s: float = 1.0
    escalation_runs: int = 6
    escalation_minutes: float = 60.0
    stale_after_ms: int | None = 15 * 60 * 1000


@dataclass
class RunRecord:
    id: str
    trigger: Trigger
    classification: Classification
    started_at: datetime
    finished_at: datetime
    raised: list[str] = field(default_factory=list)  # "flag:cause" written by this run
    lifted: list[str] = field(default_factory=list)
    escalated: bool = False
    totals: LedgerTotals | None = None

    @property
    def result(self) -> ReconcileResult:
        return self.classification.result


RAISE_SQL = """
INSERT INTO system_flag (name, active, reason, cause, set_at, set_by)
VALUES (%s, true, %s, %s, clock_timestamp(), %s)
ON CONFLICT (name) DO UPDATE
   SET active = true, reason = EXCLUDED.reason, cause = EXCLUDED.cause, set_at = EXCLUDED.set_at,
       set_by = EXCLUDED.set_by
 WHERE NOT system_flag.active
    OR (system_flag.cause = 'RECONCILE_STALLED' AND EXCLUDED.cause = 'RESERVE_SHORTFALL')
RETURNING name"""


class Reconciler:
    def __init__(
        self,
        conn: Connection,
        adapter: ChainAdapter,
        settings: ReconcileSettings | None = None,
        *,
        wall_ms: Callable[[], int] = lambda: int(time.time() * 1000),
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self.conn = conn
        self.adapter = adapter
        self.settings = settings or ReconcileSettings()
        self.wall_ms = wall_ms
        self.sleep = sleep
        self.monotonic = monotonic

    def _db_now(self) -> datetime:
        with transaction(self.conn):
            row = self.conn.execute("SELECT clock_timestamp()").fetchone()
        if row is None:  # pragma: no cover - a singleton / aggregate row always exists
            raise GatewayError("unexpected empty answer from the database")
        value: datetime = row[0]
        return value

    def _addresses(self) -> list[tuple[str, str]]:
        with transaction(self.conn):
            rows = self.conn.execute("SELECT address, role FROM reserve_address ORDER BY address").fetchall()
        return [(str(a), str(r)) for a, r in rows]

    def _wait_ingestion(self, height: int) -> bool:
        deadline = self.monotonic() + self.settings.ingest_wait_s
        while True:
            if ingested_up_to(self.conn, height):
                return True
            if self.monotonic() >= deadline:
                return False
            self.sleep(self.settings.poll_s)

    def classify_now(self) -> tuple[Classification, LedgerTotals | None]:
        """Steps 1–4 (no writes). Raises ``NetworkMismatch`` for a node of another network."""
        network = read_network(self.conn)
        try:
            check_network(self.adapter, network)
            attempt = take_cut(self.adapter, self._addresses(), max_attempts=self.settings.max_cut_attempts)
        except ChainUnavailable as e:
            log.warning("reconciliation: own node unavailable: %s", e)
            return no_cut(Cause.CHAIN_UNAVAILABLE, [{"type": "error", "detail": str(e)[:300]}]), None
        cut = attempt.cut
        if cut is None:
            return no_cut(Cause.NO_CONSISTENT_CUT, attempt.attempts), None
        self._wait_ingestion(cut.height)
        snap, totals = read_snapshot(self.conn, cut.height)
        stale_ms = self.settings.stale_after_ms
        stale = stale_ms is not None and self.wall_ms() - cut.last_block_time_ms > stale_ms
        result = classify(cut, snap, stale=stale)
        if attempt.attempts:
            result.failures.extend(attempt.attempts)
        return result, totals

    def run(self, trigger: Trigger = Trigger.SCHEDULED) -> RunRecord:
        started = self._db_now()
        classification, totals = self.classify_now()
        return self.record(classification, trigger, started, totals)

    # ------------------------------------------------------------------ step 6: run row + flags

    def _raise(self, cause: FreezeCause, reason: str) -> list[str]:
        out = []
        for flag in ALL_FLAGS:
            row = self.conn.execute(RAISE_SQL, (flag, reason, cause, SET_BY)).fetchone()
            if row is not None:
                out.append(f"{flag.value}:{cause.value}")
        return out

    def _escalate(self, now: datetime) -> bool:
        rows = self.conn.execute(
            """SELECT result, run_trigger = 'SCHEDULED', started_at, finished_at
                 FROM invariant_check_run WHERE kind = 'RESERVE' ORDER BY finished_at DESC, id DESC LIMIT 10000"""
        ).fetchall()
        scheduled_without_pass = 0
        last_pass: datetime | None = None
        for result, scheduled, _started, finished in rows:
            if result == ReconcileResult.PASS:
                last_pass = finished
                break
            scheduled_without_pass += bool(scheduled)
        since = last_pass if last_pass is not None else (rows[-1][2] if rows else now)
        too_long = now - since >= timedelta(minutes=self.settings.escalation_minutes)
        return scheduled_without_pass >= self.settings.escalation_runs or too_long

    def record(
        self, c: Classification, trigger: Trigger, started: datetime, totals: LedgerTotals | None = None
    ) -> RunRecord:
        failures: list[dict[str, Any]] = list(c.failures)
        if totals is not None:
            failures.append(
                {
                    "type": "ledger",
                    "mirror_now": totals.mirror_now,
                    "liabilities_and_operator_funds": totals.liabilities_and_operator_funds,
                }
            )
        run_id = str(uuid4())
        rec = RunRecord(run_id, trigger, c, started, started, totals=totals)
        with transaction(self.conn):
            self.conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (ADVISORY_KEY,))
            row = self.conn.execute(
                """INSERT INTO invariant_check_run (id, kind, started_at, finished_at, ok, failures, cut_height,
                          chain_balance, mirror_balance, result, explained_low, explained_high, run_trigger)
                   VALUES (%s, 'RESERVE', %s, clock_timestamp(), %s, %s, %s, %s, %s, %s, %s, %s, %s)
                   RETURNING finished_at""",
                (
                    run_id,
                    started,
                    c.ok,
                    Jsonb(failures),
                    c.cut_height,
                    c.chain_balance,
                    c.mirror_balance,
                    c.result,
                    c.explained_low,
                    c.explained_high,
                    trigger.value,
                ),
            ).fetchone()
            if row is None:  # pragma: no cover - a singleton / aggregate row always exists
                raise GatewayError("unexpected empty answer from the database")
            rec.finished_at = row[0]
            if c.result is ReconcileResult.SHORTFALL:
                rec.raised += self._raise(FreezeCause.RESERVE_SHORTFALL, f"reserve SHORTFALL at height {c.cut_height}")
                log.critical("ReserveShortfall: run %s at height %s: %s", run_id, c.cut_height, c.causes)
            elif c.result is ReconcileResult.PASS:
                lifted = self.conn.execute(
                    """UPDATE system_flag SET active = false, reason = %s, set_at = clock_timestamp(), set_by = %s
                        WHERE active AND cause = 'RECONCILE_STALLED' AND set_at < %s RETURNING name""",
                    (f"lifted by PASS run {run_id}", SET_BY, started),
                ).fetchall()
                rec.lifted = [str(r[0]) for r in lifted]
            else:
                if c.result is ReconcileResult.SURPLUS:
                    log.error("ReserveSurplus: run %s at height %s", run_id, c.cut_height)
                if self._escalate(rec.finished_at):
                    rec.escalated = True
                    rec.raised += self._raise(
                        FreezeCause.RECONCILE_STALLED, f"no reconciliation PASS (last run {c.result})"
                    )
                    if rec.raised:
                        log.critical("ReconcileStalled: run %s raised %s", run_id, rec.raised)
        log.info("reserve_reconcile %s %s: %s at height %s", trigger.value, run_id, c.result.value, c.cut_height)
        return rec
