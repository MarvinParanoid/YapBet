"""Enumerations of the ledger, wallet and chain schema, mirroring ddl.sql (M1.2 integration contract §3–§7).

Every enum's values equal a DDL domain or an inline ``CHECK`` list exactly; ``tests/test_ledger_contracts.py``
compares them with the live catalog, so a DDL change without a matching change here fails the build. Values are
strings (``StrEnum``) because the DDL stores text domains (database-design.md §3.2): pass members straight to
psycopg. Shared file (contract §12): extend only by change request.
"""

from __future__ import annotations

from enum import StrEnum


class AccountKind(StrEnum):  # domain account_kind (accounting §2)
    MEMBER = "MEMBER"
    MARKET_ESCROW = "MARKET_ESCROW"
    CHALLENGE_ESCROW = "CHALLENGE_ESCROW"
    PENDING_WITHDRAWAL = "PENDING_WITHDRAWAL"
    SUSPENSE_DEPOSIT = "SUSPENSE_DEPOSIT"
    OPERATOR_EQUITY = "OPERATOR_EQUITY"
    GRANT_BUDGET = "GRANT_BUDGET"
    UNCLAIMED = "UNCLAIMED"
    OPERATOR_FEES = "OPERATOR_FEES"
    NETWORK_FEES = "NETWORK_FEES"
    CHAIN_RESERVE = "CHAIN_RESERVE"
    ISSUANCE = "ISSUANCE"  # revision 0012: the STANDALONE contra account (balance <= 0); never in BACKED


# The singleton accounts of a YAPCHAIN_BACKED deployment (and of every deployment before revision 0012): seven kinds.
BACKED_SINGLETON_KINDS = frozenset(
    {
        AccountKind.SUSPENSE_DEPOSIT,
        AccountKind.OPERATOR_EQUITY,
        AccountKind.GRANT_BUDGET,
        AccountKind.UNCLAIMED,
        AccountKind.OPERATOR_FEES,
        AccountKind.NETWORK_FEES,
        AccountKind.CHAIN_RESERVE,
    }
)
# The singleton accounts of a STANDALONE deployment: no reserve, no network fees and no suspense (all chain-only).
STANDALONE_SINGLETON_KINDS = frozenset(
    {
        AccountKind.OPERATOR_EQUITY,
        AccountKind.GRANT_BUDGET,
        AccountKind.UNCLAIMED,
        AccountKind.OPERATOR_FEES,
        AccountKind.ISSUANCE,
    }
)
# One row per kind (partial unique index ledger_account_singleton_uq): every kind of either mode.
SINGLETON_ACCOUNT_KINDS = BACKED_SINGLETON_KINDS | STANDALONE_SINGLETON_KINDS
# The owner column that identifies a non-singleton account (ledger_account CHECKs and partial unique indexes).
ACCOUNT_OWNER_COLUMN: dict[AccountKind, str] = {
    AccountKind.MEMBER: "user_id",
    AccountKind.MARKET_ESCROW: "market_id",
    AccountKind.CHALLENGE_ESCROW: "challenge_id",
    AccountKind.PENDING_WITHDRAWAL: "withdrawal_id",
}


class PostingKind(StrEnum):  # domain posting_kind (accounting §4.2)
    DEPOSIT_CREDIT = "DEPOSIT_CREDIT"
    DEPOSIT_SUSPENSE = "DEPOSIT_SUSPENSE"
    DEPOSIT_RETURN = "DEPOSIT_RETURN"
    GRANT = "GRANT"
    GRANT_BUDGET_FUNDING = "GRANT_BUDGET_FUNDING"
    OPERATOR_FUNDING = "OPERATOR_FUNDING"
    OPERATOR_TRANSFER = "OPERATOR_TRANSFER"
    STAKE = "STAKE"
    CHALLENGE_LOCK = "CHALLENGE_LOCK"
    CHALLENGE_ACCEPT = "CHALLENGE_ACCEPT"
    CHALLENGE_RELEASE = "CHALLENGE_RELEASE"
    SETTLEMENT = "SETTLEMENT"
    REFUND = "REFUND"
    WITHDRAWAL_REQUEST = "WITHDRAWAL_REQUEST"
    WITHDRAWAL_FINAL = "WITHDRAWAL_FINAL"
    WITHDRAWAL_REJECT = "WITHDRAWAL_REJECT"
    ANCHOR_FEE = "ANCHOR_FEE"
    RESERVE_TRANSFER_FEE = "RESERVE_TRANSFER_FEE"
    RESERVE_LOSS = "RESERVE_LOSS"
    CORRECTION = "CORRECTION"
    UNCLAIMED_SWEEP = "UNCLAIMED_SWEEP"
    UNCLAIMED_CLAIM = "UNCLAIMED_CLAIM"
    FEE_WAIVER = "FEE_WAIVER"
    ISSUANCE_FUNDING = "ISSUANCE_FUNDING"  # revision 0012: STANDALONE only, ISSUANCE -> GRANT_BUDGET, within the cap


# Kinds that may debit a member account (accounting §4.2, ACC-22 / Q22).
MEMBER_DEBIT_KINDS = frozenset(
    {
        PostingKind.STAKE,
        PostingKind.CHALLENGE_LOCK,
        PostingKind.CHALLENGE_ACCEPT,
        PostingKind.WITHDRAWAL_REQUEST,
        PostingKind.UNCLAIMED_SWEEP,
    }
)
# Kinds that must name an executed chain transaction (posting CHECK; ACC-15). DEPOSIT_CREDIT names one on arrival
# and none on a suspense attribution.
CHAIN_TX_KINDS = frozenset(
    {
        PostingKind.DEPOSIT_SUSPENSE,
        PostingKind.DEPOSIT_RETURN,
        PostingKind.GRANT_BUDGET_FUNDING,
        PostingKind.OPERATOR_FUNDING,
        PostingKind.WITHDRAWAL_FINAL,
        PostingKind.ANCHOR_FEE,
        PostingKind.RESERVE_TRANSFER_FEE,
        PostingKind.RESERVE_LOSS,
    }
)
# Kinds refused while exposure_frozen is active (posting_check backstop; accounting §9.5).
EXPOSURE_KINDS = frozenset(
    {PostingKind.STAKE, PostingKind.CHALLENGE_LOCK, PostingKind.CHALLENGE_ACCEPT, PostingKind.GRANT}
)


class DepositStatus(StrEnum):  # domain deposit_status (state machines §11.1)
    SEEN = "SEEN"
    CREDITED = "CREDITED"
    SUSPENSE = "SUSPENSE"
    RETURNED = "RETURNED"


class DepositPurpose(StrEnum):  # deposit.purpose
    MEMBER = "MEMBER"
    GRANT_BUDGET = "GRANT_BUDGET"
    OPERATOR_FEES = "OPERATOR_FEES"
    OPERATOR_EQUITY = "OPERATOR_EQUITY"


class WithdrawalStatus(StrEnum):  # domain withdrawal_status (state machines §11.2)
    REQUESTED = "REQUESTED"
    COOLING_OFF = "COOLING_OFF"
    APPROVED = "APPROVED"
    SENT = "SENT"
    CANCEL_PENDING_PROOF = "CANCEL_PENDING_PROOF"
    FINAL = "FINAL"
    REJECTED = "REJECTED"


class CancelReason(
    StrEnum
):  # withdrawal.reject_reason / cancel_reason; chain_obligation.cancel_reason adds STAFF_CANCELLED
    MEMBER_CANCELLED = "MEMBER_CANCELLED"
    STAFF_REJECTED = "STAFF_REJECTED"
    ADDRESS_REVOKED = "ADDRESS_REVOKED"
    FEE_INCREASED = "FEE_INCREASED"
    STAFF_CANCELLED = "STAFF_CANCELLED"  # obligations only (returns, reserve transfers, anchors)


WITHDRAWAL_CANCEL_REASONS = frozenset(r for r in CancelReason if r is not CancelReason.STAFF_CANCELLED)


class ReviewDecision(StrEnum):  # withdrawal.review_decision (staff review, SEC-W7; revision 0004)
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"


class AddressStatus(StrEnum):  # domain address_status
    UNVERIFIED = "UNVERIFIED"
    VERIFIED = "VERIFIED"
    REVOKED = "REVOKED"


class GrantStatus(StrEnum):  # domain grant_status (state machines §11.4)
    CREDITED = "CREDITED"
    REFUSED = "REFUSED"


class GrantRefusalReason(StrEnum):  # welcome_grant.refusal_reason
    BUDGET_EXHAUSTED = "BUDGET_EXHAUSTED"
    INVITER_CAP = "INVITER_CAP"
    DAILY_CAP = "DAILY_CAP"
    PAUSED = "PAUSED"


class ObligationKind(StrEnum):  # chain_obligation.kind (state machines §11.3)
    WITHDRAWAL = "WITHDRAWAL"
    DEPOSIT_RETURN = "DEPOSIT_RETURN"
    ANCHOR = "ANCHOR"
    RESERVE_TRANSFER = "RESERVE_TRANSFER"


class TransferPurpose(StrEnum):  # chain_obligation.transfer_purpose
    SWEEP_TO_COLD = "SWEEP_TO_COLD"
    TOP_UP_HOT = "TOP_UP_HOT"
    TOP_UP_ANCHOR = "TOP_UP_ANCHOR"
    KEY_MIGRATION = "KEY_MIGRATION"


class ChainOp(StrEnum):  # chain_tx.op, chain_obligation.op, chain_intent_attempt.tx_op
    TRANSFER = "TRANSFER"
    BURN = "BURN"


class ObligationCancelState(StrEnum):  # domain obligation_cancel_state (stored)
    NONE = "NONE"
    CANCEL_REQUESTED = "CANCEL_REQUESTED"
    CANCELLED = "CANCELLED"


class ObligationExecState(StrEnum):  # domain obligation_exec_state (derived by obligation_exec_state_of())
    NEVER_SIGNED = "NEVER_SIGNED"
    SIGNED = "SIGNED"
    PROVEN_NOT_EXECUTED = "PROVEN_NOT_EXECUTED"
    EXECUTED = "EXECUTED"
    HALTED = "HALTED"


RELEASABLE_EXEC_STATES = frozenset({ObligationExecState.NEVER_SIGNED, ObligationExecState.PROVEN_NOT_EXECUTED})


class IntentStatus(StrEnum):  # domain intent_status (gateway-written; read-only for the application)
    PLANNED = "PLANNED"
    SIGNED = "SIGNED"
    BROADCAST = "BROADCAST"
    UNKNOWN = "UNKNOWN"
    FINAL = "FINAL"
    NOT_EXECUTED = "NOT_EXECUTED"
    HALTED = "HALTED"
    CANCELLED = "CANCELLED"


class ReserveRole(StrEnum):  # reserve_address.role
    HOT = "HOT"
    COLD = "COLD"
    ANCHOR = "ANCHOR"


class ReconcileResult(StrEnum):  # domain reconcile_result (accounting §9.4)
    PASS = "PASS"  # noqa: S105 - a reconciliation result, not a secret
    INCONCLUSIVE = "INCONCLUSIVE"
    SHORTFALL = "SHORTFALL"
    SURPLUS = "SURPLUS"


class CheckRunKind(StrEnum):  # invariant_check_run.kind: INVARIANT by the app, RESERVE by the gateway
    INVARIANT = "INVARIANT"
    RESERVE = "RESERVE"


class FreezeFlag(StrEnum):  # system_flag.name (accounting §7, §9.5)
    SETTLEMENT_FROZEN = "settlement_frozen"
    WITHDRAWALS_FROZEN = "withdrawals_frozen"
    EXPOSURE_FROZEN = "exposure_frozen"


class FreezeCause(StrEnum):  # system_flag.cause
    INVARIANT = "INVARIANT"
    RESERVE_SHORTFALL = "RESERVE_SHORTFALL"
    RECONCILE_STALLED = "RECONCILE_STALLED"
    MANUAL = "MANUAL"
