"""Small checks shared by the ledger services: staff role, freezes (read only), input rules, account lookup."""

from __future__ import annotations

from uuid import UUID

from yapbet.errors import Forbidden, InternalError, ValidationFailed
from yapbet.freeze import flags as freeze
from yapbet.ledger.contracts import AccountKind
from yapbet.ledger.posting import BIGINT_MAX, Executor, find_account

REASON_MIN, REASON_MAX = 20, 2000  # posting.reason CHECK (ACC-13)


def require_operator(db: Executor, user_id: UUID) -> None:
    """Operator-initiated ledger actions need an active ``OPERATOR`` staff grant (ACC-13, Q13; SEC-ST5)."""
    row = db.execute(
        "SELECT 1 FROM staff_grant WHERE user_id = %s AND role = 'OPERATOR' AND revoked_at IS NULL", (user_id,)
    ).fetchone()
    if row is None:
        raise Forbidden("only an active OPERATOR staff member may do this", params={"actor": str(user_id)})


def require_reason(reason: str) -> str:
    if not REASON_MIN <= len(reason) <= REASON_MAX:
        raise ValidationFailed(f"a reason is {REASON_MIN}–{REASON_MAX} characters (ACC-13)")
    return reason


def require_amount(amount: int) -> int:
    if not isinstance(amount, int) or isinstance(amount, bool) or not 1 <= amount <= BIGINT_MAX:
        raise ValidationFailed("an amount is a positive integer number of yip that fits BIGINT (accounting §3.5)")
    return amount


def refuse_if_frozen(db: Executor, operation: freeze.Operation) -> None:
    """Accounting §9.5 through stream C's single check (``yapbet.freeze.flags.check``): raises ``ExposureFrozen``,
    ``SettlementFrozen`` or ``WithdrawalsPaused`` when a freeze that blocks ``operation`` is active. No lock (best
    effort, accounting §7); the database re-checks exposure postings at commit (``posting_check``)."""
    freeze.check(db, operation)


def account(db: Executor, kind: AccountKind, owner_id: UUID | None = None) -> UUID:
    """An account that must exist (singletons after the bootstrap, members after sign-up)."""
    found = find_account(db, kind, owner_id)
    if found is None:
        raise InternalError(f"ledger account {kind} {owner_id or ''} does not exist (bootstrap or sign-up missing)")
    return found
