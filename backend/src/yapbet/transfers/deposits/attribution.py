"""Deposit attribution (accounting §4.4, state machines §11.1, §11.4): a pure decision per executed inbound transfer.

Rules, first match:

1. sender = a configured operator funding address (the testnet faucet) and memo = the grant-funding memo
   → ``GRANT_BUDGET_FUNDING``;
2. sender = a funding address and memo = the fee-float or equity memo → ``OPERATOR_FUNDING``;
3. anything else from a funding address → suspense (never an automatic member credit);
4. recipient is the hot reserve and the memo is an active deposit code, or one revoked less than 30 days ago
   (DEP-5) → that member (amount as received, even below ``min_deposit``);
5. no valid code, but the sender is exactly one member's ``VERIFIED`` withdrawal address → that member;
6. otherwise, and every deposit to the cold or anchor address → suspense.

A member whose account deletion was **executed** (``app_user.status = DELETED``) is never credited: the deposit goes
to suspense, returnable to its sender (DEP-6; the database refuses the credit anyway). A ``CLOSING`` member
(``DELETION_PENDING``) is still credited.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID

from yapbet.config import Settings
from yapbet.errors import ValidationFailed


class Arrival(StrEnum):
    MEMBER_BY_CODE = "MEMBER_BY_CODE"
    MEMBER_BY_ADDRESS = "MEMBER_BY_ADDRESS"
    SUSPENSE = "SUSPENSE"
    GRANT_BUDGET = "GRANT_BUDGET"
    OPERATOR_FEES = "OPERATOR_FEES"
    OPERATOR_EQUITY = "OPERATOR_EQUITY"


class SuspenseReason(StrEnum):
    NO_ATTRIBUTION = "NO_ATTRIBUTION"
    FUNDING_MEMO_UNKNOWN = "FUNDING_MEMO_UNKNOWN"
    NOT_HOT_RESERVE = "NOT_HOT_RESERVE"
    ACCOUNT_DELETED = "ACCOUNT_DELETED"


@dataclass(frozen=True, slots=True)
class FundingConfig:
    """Deployment configuration (accounting §4.4): funding addresses and memos (memo bytes = UTF-8 of the text)."""

    funding_addresses: frozenset[str] = frozenset()
    grant_memo: bytes | None = None
    fee_float_memo: bytes | None = None
    equity_memo: bytes | None = None

    def __post_init__(self) -> None:
        memos = [m for m in (self.grant_memo, self.fee_float_memo, self.equity_memo) if m is not None]
        if any(not 1 <= len(m) <= 128 for m in memos):
            raise ValidationFailed("funding memos are 1–128 bytes")
        if len(set(memos)) != len(memos):
            raise ValidationFailed("funding memos must differ from each other")

    @classmethod
    def from_settings(cls, settings: Settings) -> FundingConfig:
        """From the process configuration (``yapbet.config``: ``YAPBET_FUNDING_ADDRESSES`` and the three memo
        variables); memo bytes are the UTF-8 of the configured text."""

        def memo(value: str) -> bytes | None:
            return value.encode("utf-8") if value else None

        return cls(
            frozenset(settings.funding_addresses),
            memo(settings.grant_funding_memo),
            memo(settings.fee_float_funding_memo),
            memo(settings.equity_funding_memo),
        )


@dataclass(frozen=True, slots=True)
class Candidate:
    """A member the memo (code) or the sender (verified address) points to."""

    user_id: UUID
    user_status: str  # app_user.status
    deposit_code_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class Decision:
    arrival: Arrival
    user_id: UUID | None = None
    deposit_code_id: UUID | None = None
    suspense_reason: SuspenseReason | None = None

    @property
    def purpose(self) -> str:
        """``deposit.purpose``."""
        if self.arrival in (Arrival.GRANT_BUDGET, Arrival.OPERATOR_FEES, Arrival.OPERATOR_EQUITY):
            return self.arrival.value
        return "MEMBER"

    @property
    def is_member_credit(self) -> bool:
        return self.arrival in (Arrival.MEMBER_BY_CODE, Arrival.MEMBER_BY_ADDRESS)


def decide(  # noqa: PLR0911 - one return per rule of accounting §4.4
    *,
    sender: str,
    recipient_role: str,
    memo: bytes,
    funding: FundingConfig,
    by_code: Candidate | None,
    by_address: Candidate | None,
) -> Decision:
    """Accounting §4.4, first match. ``by_code``: the member whose valid code the memo carries (DEP-5 already
    applied); ``by_address``: the member whose ``VERIFIED`` withdrawal address is the sender (unique by index)."""
    if sender in funding.funding_addresses:
        if funding.grant_memo is not None and memo == funding.grant_memo:
            return Decision(Arrival.GRANT_BUDGET)
        if funding.fee_float_memo is not None and memo == funding.fee_float_memo:
            return Decision(Arrival.OPERATOR_FEES)
        if funding.equity_memo is not None and memo == funding.equity_memo:
            return Decision(Arrival.OPERATOR_EQUITY)
        return Decision(Arrival.SUSPENSE, suspense_reason=SuspenseReason.FUNDING_MEMO_UNKNOWN)
    if recipient_role != "HOT":
        return Decision(Arrival.SUSPENSE, suspense_reason=SuspenseReason.NOT_HOT_RESERVE)
    for candidate, arrival in ((by_code, Arrival.MEMBER_BY_CODE), (by_address, Arrival.MEMBER_BY_ADDRESS)):
        if candidate is None:
            continue
        if candidate.user_status == "DELETED":
            return Decision(Arrival.SUSPENSE, suspense_reason=SuspenseReason.ACCOUNT_DELETED)
        return Decision(
            arrival,
            user_id=candidate.user_id,
            deposit_code_id=candidate.deposit_code_id if arrival is Arrival.MEMBER_BY_CODE else None,
        )
    return Decision(Arrival.SUSPENSE, suspense_reason=SuspenseReason.NO_ATTRIBUTION)
