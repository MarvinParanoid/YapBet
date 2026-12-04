"""Freezes on the application side (``system_flag``; accounting §7 and §9.5, M1.2 contract §8): read, check, raise,
operator lift.

Three flags exist (``settlement_frozen``, ``withdrawals_frozen``, ``exposure_frozen``), each with the cause it was
raised for. Who raises what:

* A's invariant job (app, this module): ``settlement_frozen`` + ``withdrawals_frozen``, cause ``INVARIANT``;
* the gateway's ``reserve_reconcile`` (gateway role, not this module): all three, cause ``RESERVE_SHORTFALL`` or
  ``RECONCILE_STALLED``; it lifts only a ``RECONCILE_STALLED`` freeze, in the transaction that records a later
  ``PASS`` (``system_flag_guard``);
* an operator: any flag, cause ``MANUAL``.

**Raise** (:func:`raise_freeze`) is an upsert that never weakens a freeze: an inactive flag becomes active with the
new cause; an active flag keeps its cause, except that an operator-lifted cause replaces ``RECONCILE_STALLED`` (else
the gateway's next ``PASS`` would lift a freeze the invariant job or an operator raised).

**Lift** (:func:`lift`) is an operator action (active ``OPERATOR`` staff grant) and only after a passing run that
*started after the freeze was set*: the latest ``RESERVE`` run is ``PASS``; for cause ``INVARIANT`` also the latest
``INVARIANT`` run is ``ok``; and the latest ``INVARIANT`` run, if any, did not fail. The audit event of the lift is
written by the caller (``freeze`` sits below ``audit`` in the layers; ``yapbet-admin`` later).

**Check** (:func:`check`) is the single function A and B call before an operation of the accounting §9.5 table;
it raises ``WithdrawalsPaused``, ``ExposureFrozen`` or ``SettlementFrozen``. Reads take no lock (best effort,
accounting §7); the database re-checks signing (``obligation_signing_guard``) and exposure postings
(``posting_check``). ``settlement_frozen`` has no database backstop: settlement code must call :func:`check` under
its item lock.

``FreezeFlag``/``FreezeCause`` mirror ``yapbet.ledger.contracts`` (same values, tested): ``freeze`` sits below
``ledger`` in the import layers, so it cannot import the ledger's enumerations.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any, LiteralString, Protocol
from uuid import UUID

from psycopg import Cursor
from psycopg.rows import TupleRow

from yapbet.db import deployment
from yapbet.errors import (
    ExposureFrozen,
    Forbidden,
    Frozen,
    InvalidState,
    SettlementFrozen,
    ValidationFailed,
    WithdrawalsPaused,
)


class Executor(Protocol):
    def execute(self, query: LiteralString, params: Any = None) -> Cursor[TupleRow]: ...


class FreezeFlag(StrEnum):  # system_flag.name (= yapbet.ledger.contracts.FreezeFlag)
    SETTLEMENT_FROZEN = "settlement_frozen"
    WITHDRAWALS_FROZEN = "withdrawals_frozen"
    EXPOSURE_FROZEN = "exposure_frozen"


class FreezeCause(StrEnum):  # system_flag.cause (= yapbet.ledger.contracts.FreezeCause)
    INVARIANT = "INVARIANT"
    RESERVE_SHORTFALL = "RESERVE_SHORTFALL"
    RECONCILE_STALLED = "RECONCILE_STALLED"
    MANUAL = "MANUAL"


ALL_FLAGS = frozenset(FreezeFlag)
# what a genuine reserve mismatch freezes (accounting §9.5); the invariant job raises the first two only (§7)
RESERVE_FLAGS = ALL_FLAGS
INVARIANT_FLAGS = frozenset({FreezeFlag.SETTLEMENT_FROZEN, FreezeFlag.WITHDRAWALS_FROZEN})


class Operation(StrEnum):
    """The operations of accounting §9.5 (and §7 for the invariant freeze)."""

    # refused while withdrawals_frozen
    WITHDRAWAL_REQUEST = "WITHDRAWAL_REQUEST"  # WD-5, API-D17
    WITHDRAWAL_APPROVAL = "WITHDRAWAL_APPROVAL"
    WITHDRAWAL_SIGNING = "WITHDRAWAL_SIGNING"  # nonce allocation, signing, re-signing, broadcasting (gateway)
    DEPOSIT_RETURN = "DEPOSIT_RETURN"  # creating, signing or broadcasting a suspense return
    ANCHOR = "ANCHOR"
    TOP_UP_HOT = "TOP_UP_HOT"
    TOP_UP_ANCHOR = "TOP_UP_ANCHOR"
    FEE_WAIVER = "FEE_WAIVER"  # operator-paid fee leaves R
    # refused while exposure_frozen
    STAKE = "STAKE"
    CHALLENGE_LOCK = "CHALLENGE_LOCK"
    CHALLENGE_ACCEPT = "CHALLENGE_ACCEPT"
    GRANT = "GRANT"
    UNCLAIMED_CLAIM = "UNCLAIMED_CLAIM"
    UNCLAIMED_SWEEP = "UNCLAIMED_SWEEP"
    # refused while settlement_frozen
    SETTLEMENT = "SETTLEMENT"
    REFUND = "REFUND"  # event-void refunds of markets and challenges
    # continue while frozen
    DEPOSIT_INGEST = "DEPOSIT_INGEST"  # DEPOSIT_CREDIT/SUSPENSE, GRANT_BUDGET_FUNDING, OPERATOR_FUNDING
    SUSPENSE_ATTRIBUTION = "SUSPENSE_ATTRIBUTION"  # inside the ledger, adds no exposure, moves nothing out of R
    FINALISATION = "FINALISATION"  # WITHDRAWAL_FINAL, DEPOSIT_RETURN, fee postings of executed transactions
    CANCELLATION_RELEASE = "CANCELLATION_RELEASE"  # WITHDRAWAL_REJECT after NEVER_SIGNED / PROVEN_NOT_EXECUTED
    CHALLENGE_RELEASE = "CHALLENGE_RELEASE"  # unmatched stakes back to their owner
    SWEEP_TO_COLD = "SWEEP_TO_COLD"  # protective
    KEY_MIGRATION = "KEY_MIGRATION"  # protective


BLOCKING_FLAG: dict[Operation, FreezeFlag | None] = {
    Operation.WITHDRAWAL_REQUEST: FreezeFlag.WITHDRAWALS_FROZEN,
    Operation.WITHDRAWAL_APPROVAL: FreezeFlag.WITHDRAWALS_FROZEN,
    Operation.WITHDRAWAL_SIGNING: FreezeFlag.WITHDRAWALS_FROZEN,
    Operation.DEPOSIT_RETURN: FreezeFlag.WITHDRAWALS_FROZEN,
    Operation.ANCHOR: FreezeFlag.WITHDRAWALS_FROZEN,
    Operation.TOP_UP_HOT: FreezeFlag.WITHDRAWALS_FROZEN,
    Operation.TOP_UP_ANCHOR: FreezeFlag.WITHDRAWALS_FROZEN,
    Operation.FEE_WAIVER: FreezeFlag.WITHDRAWALS_FROZEN,
    Operation.STAKE: FreezeFlag.EXPOSURE_FROZEN,
    Operation.CHALLENGE_LOCK: FreezeFlag.EXPOSURE_FROZEN,
    Operation.CHALLENGE_ACCEPT: FreezeFlag.EXPOSURE_FROZEN,
    Operation.GRANT: FreezeFlag.EXPOSURE_FROZEN,
    Operation.UNCLAIMED_CLAIM: FreezeFlag.EXPOSURE_FROZEN,
    Operation.UNCLAIMED_SWEEP: FreezeFlag.EXPOSURE_FROZEN,
    Operation.SETTLEMENT: FreezeFlag.SETTLEMENT_FROZEN,
    Operation.REFUND: FreezeFlag.SETTLEMENT_FROZEN,
    Operation.DEPOSIT_INGEST: None,
    Operation.SUSPENSE_ATTRIBUTION: None,
    Operation.FINALISATION: None,
    Operation.CANCELLATION_RELEASE: None,
    Operation.CHALLENGE_RELEASE: None,
    Operation.SWEEP_TO_COLD: None,
    Operation.KEY_MIGRATION: None,
}
# causes only an operator lifts (the gateway lifts RECONCILE_STALLED itself, with a later PASS)
OPERATOR_CAUSES = frozenset({FreezeCause.INVARIANT, FreezeCause.RESERVE_SHORTFALL, FreezeCause.MANUAL})


@dataclass(frozen=True, slots=True)
class FlagState:
    name: FreezeFlag
    active: bool
    cause: FreezeCause
    reason: str
    set_at: datetime
    set_by: str


def status(db: Executor) -> dict[FreezeFlag, FlagState]:
    """Every ``system_flag`` row (a flag without a row has never been raised)."""
    rows = db.execute("SELECT name, active, cause, reason, set_at, set_by FROM system_flag").fetchall()
    return {
        FreezeFlag(r[0]): FlagState(FreezeFlag(r[0]), bool(r[1]), FreezeCause(r[2]), str(r[3]), r[4], str(r[5]))
        for r in rows
    }


def active(db: Executor) -> frozenset[FreezeFlag]:
    """The active freezes (no lock: best effort, accounting §7)."""
    rows = db.execute("SELECT name FROM system_flag WHERE active").fetchall()
    return frozenset(FreezeFlag(r[0]) for r in rows)


def blocking_flag(operation: Operation) -> FreezeFlag | None:
    return BLOCKING_FLAG[Operation(operation)]


def refusal(operation: Operation, state: FlagState, *, standalone: bool = False) -> Frozen:
    """The taxonomy error for ``operation`` refused by the active flag ``state``.

    ``standalone`` (a STANDALONE deployment, standalone-contract.md §9): there is no reserve, so the refusal of
    new exposure says "paused" and carries ``params.reason`` (``OPERATOR_PAUSE`` for a manual freeze, otherwise
    ``LEDGER_CHECK_FAILED``). The code stays ``RESERVE_FROZEN`` for wire compatibility; BACKED is unchanged."""
    params = {"flag": state.name.value, "cause": state.cause.value, "operation": Operation(operation).value}
    if state.name is FreezeFlag.WITHDRAWALS_FROZEN:
        why = "OPERATOR_PAUSE" if state.cause is FreezeCause.MANUAL else "RECONCILIATION_FAILED"
        return WithdrawalsPaused("withdrawals are paused", params={**params, "reason": why})
    if state.name is FreezeFlag.EXPOSURE_FROZEN:
        if standalone:
            why = "OPERATOR_PAUSE" if state.cause is FreezeCause.MANUAL else "LEDGER_CHECK_FAILED"
            return ExposureFrozen("new exposure is paused", params={**params, "reason": why})
        return ExposureFrozen("new exposure is frozen while the reserve is unresolved", params=params)
    return SettlementFrozen("settlement is frozen", params=params)


def check(db: Executor, operation: Operation) -> None:
    """Refuse ``operation`` if a freeze that blocks it is active (accounting §9.5); otherwise return.

    Call it under the operation's item lock where it has one (B's approval reads it under the withdrawal lock);
    request paths call it without a lock and rely on the database backstops."""
    flag = blocking_flag(operation)
    if flag is None:
        return
    row = db.execute(
        "SELECT name, active, cause, reason, set_at, set_by FROM system_flag WHERE name = %s AND active", (flag,)
    ).fetchone()
    if row is not None:
        record = deployment.read(db)  # only on a refusal: the wording of an exposure freeze depends on the mode
        raise refusal(
            operation,
            FlagState(FreezeFlag(row[0]), True, FreezeCause(row[2]), str(row[3]), row[4], str(row[5])),
            standalone=record is not None and record.mode is deployment.Mode.STANDALONE,
        )


def _reason(text: str) -> str:
    text = text.strip()
    if not 1 <= len(text) <= 2000:
        raise ValidationFailed("a freeze reason is 1–2000 characters")
    return text


def raise_freeze(
    db: Executor, flags: frozenset[FreezeFlag] | set[FreezeFlag], *, cause: FreezeCause, reason: str, set_by: str
) -> dict[FreezeFlag, FlagState]:
    """Raise ``flags`` (upsert; never weakens an active freeze). Returns the resulting state of each flag.

    Run it in a transaction that holds no other domain lock (contract §7); A's invariant job writes its failed run
    row first, then calls this in the same transaction."""
    cause = FreezeCause(cause)
    if cause is FreezeCause.RECONCILE_STALLED or cause is FreezeCause.RESERVE_SHORTFALL:
        raise Forbidden("reserve freezes are raised by the chain gateway's reconciliation, not by the application")
    reason = _reason(reason)
    for flag in sorted(FreezeFlag(f) for f in flags):
        db.execute(
            """INSERT INTO system_flag (name, active, reason, cause, set_at, set_by)
               VALUES (%s, true, %s, %s, clock_timestamp(), %s)
               ON CONFLICT (name) DO UPDATE
                  SET active = true, reason = EXCLUDED.reason, cause = EXCLUDED.cause,
                      set_at = EXCLUDED.set_at, set_by = EXCLUDED.set_by
                WHERE NOT system_flag.active OR system_flag.cause = 'RECONCILE_STALLED'""",
            (flag, reason, cause, set_by),
        )
    current = status(db)
    return {FreezeFlag(f): current[FreezeFlag(f)] for f in flags}


def is_operator(db: Executor, user_id: UUID) -> bool:
    row = db.execute(
        """SELECT 1 FROM staff_grant g JOIN app_user u ON u.id = g.user_id
            WHERE g.user_id = %s AND g.role = 'OPERATOR' AND g.revoked_at IS NULL AND u.status = 'ACTIVE'""",
        (user_id,),
    ).fetchone()
    return row is not None


@dataclass(frozen=True, slots=True)
class RunSummary:
    kind: str
    result: str | None
    ok: bool | None
    started_at: datetime


def latest_run(db: Executor, kind: str) -> RunSummary | None:
    row = db.execute(
        """SELECT kind, result, ok, started_at FROM invariant_check_run WHERE kind = %s
            ORDER BY finished_at DESC, id DESC LIMIT 1""",
        (kind,),
    ).fetchone()
    return None if row is None else RunSummary(str(row[0]), row[1], row[2], row[3])


def lift_blockers(db: Executor, state: FlagState) -> list[str]:
    """Why ``state`` may not be lifted now (empty: it may).

    YAPCHAIN_BACKED (and an uninitialised database): a passing ``RESERVE`` run after the freeze, then the ``INVARIANT``
    conditions, exactly as before revision 0012. STANDALONE has no reserve and no ``RESERVE`` run (nothing writes one):
    the ``RESERVE`` condition is replaced by the ``INVARIANT`` conditions alone (standalone-contract.md §3)."""
    problems: list[str] = []
    record = deployment.read(db)
    if record is None or record.mode is not deployment.Mode.STANDALONE:
        reserve = latest_run(db, "RESERVE")
        if reserve is None or reserve.result != "PASS" or reserve.started_at <= state.set_at:
            problems.append("NO_RESERVE_PASS_AFTER_FREEZE")
    invariant = latest_run(db, "INVARIANT")
    if state.cause is FreezeCause.INVARIANT and (
        invariant is None or invariant.ok is not True or invariant.started_at <= state.set_at
    ):
        problems.append("NO_INVARIANT_PASS_AFTER_FREEZE")
    elif invariant is not None and invariant.ok is False:
        problems.append("LATEST_INVARIANT_RUN_FAILED")
    return problems


def lift(db: Executor, flag: FreezeFlag, *, actor_user_id: UUID, reason: str) -> FlagState:
    """Operator lift of one active flag, only after a passing run that started after the freeze (module doc).

    Raises ``Forbidden`` (not an active operator), ``InvalidState`` (not active, or no passing run since)."""
    flag = FreezeFlag(flag)
    reason = _reason(reason)
    if not is_operator(db, actor_user_id):
        raise Forbidden("only an active operator lifts a freeze")
    row = db.execute(
        "SELECT name, active, cause, reason, set_at, set_by FROM system_flag WHERE name = %s FOR UPDATE", (flag,)
    ).fetchone()
    if row is None or not row[1]:
        raise InvalidState(f"{flag} is not active", params={"flag": flag.value})
    state = FlagState(FreezeFlag(row[0]), True, FreezeCause(row[2]), str(row[3]), row[4], str(row[5]))
    problems = lift_blockers(db, state)
    if problems:
        raise InvalidState(
            f"{flag} cannot be lifted yet", params={"flag": flag.value, "cause": state.cause.value, "why": problems}
        )
    db.execute(
        """UPDATE system_flag SET active = false, reason = %s, set_at = clock_timestamp(), set_by = %s
            WHERE name = %s AND active""",
        (reason, f"operator:{actor_user_id}", flag),
    )
    return status(db)[flag]
