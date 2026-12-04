"""Error taxonomy of the internal services (M1.2 integration contract §10).

Every service function below the API raises a subclass of :class:`YapbetError`. Each class carries the stable API
code (api.md §3.3), its HTTP status and whether a retry with the same ``Idempotency-Key`` may succeed, so the API
layer renders it without knowing the service (``yapbet.platform.errors.problem_from``). Database errors are
translated into this taxonomy by ``yapbet.db.errors`` (``translate_db_errors``), never inspected ad hoc.

Three families:

* :class:`DomainError` — an expected refusal the caller can act on (``INVALID_STATE``, ``INSUFFICIENT_BALANCE``,
  freezes, …). Nothing was committed. Logged at INFO, not alerted.
* :class:`TransientError` — deadlock, lock or statement timeout, serialization failure, lost connection: nothing was
  committed; retried once by the API (then ``503 SERVICE_UNAVAILABLE``) and in the next round by the worker
  (database-design.md §7, §8.3).
* :class:`InternalError` — a bug or a breached integrity guard (a database trigger refused a posting, a posting key
  reused with different content, an unknown state). ``500 INTERNAL_ERROR``; alerted; the worker counts it as a
  deterministic failure (``job_item_failure``). A database guard firing means the service's own checks missed
  something: services check first and raise a ``DomainError``; the guard is the backstop.

This module has no dependencies (base layer); new codes are added here by change request (contract §12).
"""

from __future__ import annotations

from typing import Any, ClassVar


class YapbetError(Exception):
    """Base class: an error with a stable API code."""

    code: ClassVar[str] = "INTERNAL_ERROR"
    http_status: ClassVar[int] = 500
    retryable: ClassVar[bool] = True

    def __init__(self, detail: str, *, params: dict[str, Any] | None = None) -> None:
        super().__init__(detail)
        self.detail = detail
        self.params: dict[str, Any] = params or {}


# --- expected refusals ------------------------------------------------------------------------------------------


class DomainError(YapbetError):
    """An expected refusal; nothing was committed."""

    code = "INVALID_STATE"
    http_status = 409
    retryable = False


class InvalidState(DomainError):
    """The current state does not allow this transition (includes losing a race to another actor)."""


class NotFound(DomainError):
    """Does not exist, or the caller may not know that it exists (api.md §8.2)."""

    code = "NOT_FOUND"
    http_status = 404


class NotAvailableInMode(NotFound):
    """A chain-only operation in a deployment whose mode does not provide it (or the reverse, for Standalone-only
    operations): ``404 NOT_FOUND`` with ``params.reason = NOT_AVAILABLE_IN_MODE``, ``mode`` and ``capability``
    (docs/spec/standalone-contract.md §7)."""

    def __init__(self, mode: str, capability: str) -> None:
        super().__init__(
            f"{capability} is not available in a {mode} deployment",
            params={"reason": "NOT_AVAILABLE_IN_MODE", "mode": mode, "capability": capability},
        )


class Forbidden(DomainError):
    code = "FORBIDDEN"
    http_status = 403


class ValidationFailed(DomainError):
    code = "VALIDATION_FAILED"
    http_status = 400


class InsufficientBalance(DomainError):
    """The account cannot cover the debit (service pre-check, or the balance CHECK as backstop)."""

    code = "INSUFFICIENT_BALANCE"
    http_status = 422


class WithdrawalAlreadyFinal(DomainError):
    code = "WITHDRAWAL_ALREADY_FINAL"


class WithdrawalBelowFee(DomainError):
    code = "WITHDRAWAL_BELOW_FEE"
    http_status = 422


class WithdrawalLimitExceeded(DomainError):
    code = "WITHDRAWAL_LIMIT_EXCEEDED"
    http_status = 422


class FeeChanged(DomainError):
    code = "FEE_CHANGED"


class AddressInvalid(DomainError):
    """params.reason: MALFORMED, BAD_CHECKSUM, WRONG_NETWORK, RESERVE_ADDRESS."""

    code = "ADDRESS_INVALID"
    http_status = 422


class AddressAlreadyRegistered(DomainError):
    code = "ADDRESS_ALREADY_REGISTERED"


class GrantUnavailable(DomainError):
    """params.reason: NOT_ELIGIBLE, ALREADY_CREDITED, BUDGET_EXHAUSTED, DAILY_CAP, INVITER_CAP, PAUSED."""

    code = "GRANT_UNAVAILABLE"


class Frozen(DomainError):
    """A freeze (system_flag) refuses the operation; retryable once lifted (accounting §9.5)."""

    http_status = 503
    retryable = True


class SettlementFrozen(Frozen):
    code = "SETTLEMENT_FROZEN"


class ExposureFrozen(Frozen):
    code = "RESERVE_FROZEN"


class WithdrawalsPaused(Frozen):
    """params.reason: RECONCILIATION_FAILED, OPERATOR_PAUSE, SIGNING_HALTED."""

    code = "WITHDRAWALS_PAUSED"


class ChainUnavailable(DomainError):
    """YapBet's own node did not answer (fee preview needs address existence); nothing committed."""

    code = "CHAIN_UNAVAILABLE"
    http_status = 503
    retryable = True


# --- transient --------------------------------------------------------------------------------------------------


class TransientError(YapbetError):
    """Deadlock, lock/statement timeout, serialization failure or lost connection; nothing was committed."""

    code = "SERVICE_UNAVAILABLE"
    http_status = 503
    retryable = True


# --- bugs and breached guards -----------------------------------------------------------------------------------


class InternalError(YapbetError):
    """A bug or a breached integrity guard; alerted. ``500 INTERNAL_ERROR`` (nothing was committed)."""


class LedgerRejected(InternalError):
    """A ledger guard refused a posting (``posting_check``, entry or account triggers, a ledger CHECK)."""


class GuardRejected(InternalError):
    """A state-machine or wallet/chain guard trigger refused a write (transition, immutability, cancel guard)."""


class PostingKeyConflict(InternalError):
    """A posting key exists with different content (accounting §4.3: an internal error, alerted)."""


class PostingInvalid(InternalError):
    """A posting request is malformed before it reaches the database (no entries, zero amount, duplicate account)."""


class PrivilegeViolation(InternalError):
    """The database role may not do this (a module wrote outside its grants: a wiring bug)."""
