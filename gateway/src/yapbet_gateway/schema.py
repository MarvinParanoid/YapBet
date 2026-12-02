"""Database enumerations the gateway reads and writes, mirroring ddl.sql (M1.2 contract §3, §5–§8).

The gateway never imports the application, so it keeps its own copy of the values it uses; ``tests/test_db.py``
compares each enum with the live catalog of a database migrated by the backend's ``yapbet-migrate``. Shared file
(contract §12): extend only by change request.
"""

from __future__ import annotations

from enum import StrEnum


class IntentStatus(StrEnum):  # domain intent_status (state machines §11.3); PLANNED exists only inside G1–G3
    PLANNED = "PLANNED"
    SIGNED = "SIGNED"
    BROADCAST = "BROADCAST"
    UNKNOWN = "UNKNOWN"
    FINAL = "FINAL"
    NOT_EXECUTED = "NOT_EXECUTED"
    HALTED = "HALTED"
    CANCELLED = "CANCELLED"


class ObligationCancelState(StrEnum):  # domain obligation_cancel_state (written by the application only)
    NONE = "NONE"
    CANCEL_REQUESTED = "CANCEL_REQUESTED"
    CANCELLED = "CANCELLED"


class ObligationExecState(StrEnum):  # domain obligation_exec_state (obligation_exec_state_of())
    NEVER_SIGNED = "NEVER_SIGNED"
    SIGNED = "SIGNED"
    PROVEN_NOT_EXECUTED = "PROVEN_NOT_EXECUTED"
    EXECUTED = "EXECUTED"
    HALTED = "HALTED"


class ObligationKind(StrEnum):  # chain_obligation.kind
    WITHDRAWAL = "WITHDRAWAL"
    DEPOSIT_RETURN = "DEPOSIT_RETURN"
    ANCHOR = "ANCHOR"
    RESERVE_TRANSFER = "RESERVE_TRANSFER"


class TransferPurpose(StrEnum):  # chain_obligation.transfer_purpose
    SWEEP_TO_COLD = "SWEEP_TO_COLD"
    TOP_UP_HOT = "TOP_UP_HOT"
    TOP_UP_ANCHOR = "TOP_UP_ANCHOR"
    KEY_MIGRATION = "KEY_MIGRATION"


# signing allowed while withdrawals_frozen (obligation_signing_guard; accounting §9.5)
PROTECTIVE_TRANSFERS = frozenset({TransferPurpose.SWEEP_TO_COLD, TransferPurpose.KEY_MIGRATION})


class ChainOp(StrEnum):  # chain_tx.op, chain_obligation.op, chain_intent_attempt.tx_op
    TRANSFER = "TRANSFER"
    BURN = "BURN"


class ReserveRole(StrEnum):  # reserve_address.role
    HOT = "HOT"
    COLD = "COLD"
    ANCHOR = "ANCHOR"


class ReconcileResult(StrEnum):  # domain reconcile_result (accounting §9.4)
    PASS = "PASS"  # noqa: S105 - a reconciliation result, not a secret
    INCONCLUSIVE = "INCONCLUSIVE"
    SHORTFALL = "SHORTFALL"
    SURPLUS = "SURPLUS"


class CheckRunKind(StrEnum):  # invariant_check_run.kind: the gateway writes RESERVE only (trigger)
    INVARIANT = "INVARIANT"
    RESERVE = "RESERVE"


class FreezeFlag(StrEnum):  # system_flag.name
    SETTLEMENT_FROZEN = "settlement_frozen"
    WITHDRAWALS_FROZEN = "withdrawals_frozen"
    EXPOSURE_FROZEN = "exposure_frozen"


class FreezeCause(StrEnum):  # system_flag.cause; the gateway raises RESERVE_SHORTFALL / RECONCILE_STALLED
    INVARIANT = "INVARIANT"
    RESERVE_SHORTFALL = "RESERVE_SHORTFALL"
    RECONCILE_STALLED = "RECONCILE_STALLED"
    MANUAL = "MANUAL"
