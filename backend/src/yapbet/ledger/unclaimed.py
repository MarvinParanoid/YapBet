"""Unclaimed balances of deleted accounts (accounting §10, PRV-DL10, D26′): the only operator-side member debit.

* :func:`sweep_forfeit` — ``UNCLAIMED_SWEEP`` ``member → operator_equity:unclaimed`` (P23), only for the member's
  explicit, acknowledged ``FORFEIT`` at the start of the grace period (``deletion_request.phase = PENDING``,
  ``remainder_handling = FORFEIT``, ``forfeit_acknowledged_at`` set, not cancelled). Nothing moves by default and
  nothing is swept later. The amount is the member's whole available balance under the lock (the chosen
  remainder: positions have settled and nothing is pending before grace starts). Key ``unclaimed:{user}:forfeit``.
* :func:`grant_unclaimed_claim` — ``UNCLAIMED_CLAIM`` ``operator_equity:unclaimed → member``: a claim granted by
  the owner under D26′, with staff actor and reason. ``OPERATOR_TRANSFER`` can never touch ``unclaimed`` (L17).

Both are frozen while ``exposure_frozen`` is active (accounting §9.5: ``UNCLAIMED_CLAIM`` converts the coverage
margin into member claims; ``UNCLAIMED_SWEEP`` is frozen with grants).
"""

from __future__ import annotations

from uuid import UUID

from yapbet.audit import events
from yapbet.db.tx import Tx
from yapbet.errors import InsufficientBalance, InvalidState
from yapbet.freeze.flags import Operation
from yapbet.ledger import naming
from yapbet.ledger._support import account, refuse_if_frozen, require_amount, require_operator, require_reason
from yapbet.ledger.contracts import AccountKind, PostingKind
from yapbet.ledger.posting import Entry, PostingResult, lock_accounts, post


def sweep_forfeit(tx: Tx, user_id: UUID) -> PostingResult | None:
    """Move the forfeited remainder to ``operator_equity:unclaimed``; ``None`` when the remainder is 0."""
    refuse_if_frozen(tx, Operation.UNCLAIMED_SWEEP)
    request = tx.execute(
        """SELECT 1 FROM deletion_request r JOIN app_user u ON u.id = r.user_id
            WHERE r.user_id = %s AND r.remainder_handling = 'FORFEIT' AND r.forfeit_acknowledged_at IS NOT NULL
              AND r.phase = 'PENDING' AND r.cancelled_at IS NULL AND u.status IN ('DELETION_PENDING','DELETED')""",
        (user_id,),
    ).fetchone()
    if request is None:
        raise InvalidState("only an acknowledged FORFEIT in the grace period moves a balance to unclaimed")
    member, unclaimed = account(tx, AccountKind.MEMBER, user_id), account(tx, AccountKind.UNCLAIMED)
    key = naming.unclaimed_sweep(user_id)
    locked = lock_accounts(tx, (member, unclaimed))
    existing = tx.execute("SELECT id FROM posting WHERE idempotency_key = %s", (key,)).fetchone()
    if existing is not None:
        return PostingResult(UUID(str(existing[0])), created=False)
    amount = locked[member].balance
    if amount == 0:
        return None
    return post(
        tx, PostingKind.UNCLAIMED_SWEEP, key, [Entry(member, -amount), Entry(unclaimed, amount)], user_id=user_id
    )


def grant_unclaimed_claim(
    tx: Tx, *, claim_id: UUID, user_id: UUID, amount: int, actor_user_id: UUID, reason: str
) -> PostingResult:
    """Credit a granted claim from ``operator_equity:unclaimed`` to the member (owner decision under D26′)."""
    require_amount(amount)
    require_reason(reason)
    require_operator(tx, actor_user_id)
    refuse_if_frozen(tx, Operation.UNCLAIMED_CLAIM)
    unclaimed, member = account(tx, AccountKind.UNCLAIMED), account(tx, AccountKind.MEMBER, user_id)
    key = naming.unclaimed_claim(claim_id)
    locked = lock_accounts(tx, (unclaimed, member))
    if (
        locked[unclaimed].balance < amount
        and tx.execute("SELECT 1 FROM posting WHERE idempotency_key = %s", (key,)).fetchone() is None
    ):
        raise InsufficientBalance(f"unclaimed holds {locked[unclaimed].balance} yip, less than {amount}")
    result = post(
        tx,
        PostingKind.UNCLAIMED_CLAIM,
        key,
        [Entry(unclaimed, -amount), Entry(member, amount)],
        user_id=user_id,
        actor_user_id=actor_user_id,
        reason=reason,
    )
    if result.created:
        events.append(
            tx,
            actor_kind="STAFF",
            actor_id=actor_user_id,
            action="LEDGER_UNCLAIMED_CLAIM",
            target_type="posting",
            target_id=result.id,
            reason=reason,
            details={"user_id": str(user_id), "amount": str(amount), "claim_id": str(claim_id)},
        )
    return result
