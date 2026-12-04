"""Operator-funded corrections (accounting §8, REQ-R8): credit only, from ``operator_equity``, with a logged reason.

:func:`create_correction` writes, in the caller's transaction, the ``correction`` row (reason ≥ 20 characters,
incident reference, creating ``OPERATOR``, optional approving second operator ≠ creator), the ``CORRECTION``
posting ``operator_equity → member`` (key ``correction:{id}``) and an audit event (SEC-ST5). By construction it can
never debit a member, never exceed ``operator_equity`` (pre-check → ``INSUFFICIENT_BALANCE``; the balance CHECK is
the backstop) and never create YAP; ``posting_check`` re-checks the shape and that the amount equals the row.

Item corrections (``community_id`` set) also need a community-log entry (ACC-13, Q13); the evidence log does not
exist before M1.x, so in M1.2 a correction that names an item is refused (``VALIDATION_FAILED``) rather than
committed without its log entry. Corrections are not refused by freezes (owner remedy, §9.5); the procedure
(freeze first, §8) is the operator's.
"""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID, uuid7

from yapbet.audit import events
from yapbet.db import deployment
from yapbet.db.tx import Tx
from yapbet.errors import InsufficientBalance, ValidationFailed
from yapbet.ledger import naming
from yapbet.ledger._support import account, require_amount, require_operator
from yapbet.ledger.contracts import AccountKind, PostingKind
from yapbet.ledger.posting import Entry, lock_accounts, post

CORRECTION_REASON_MIN, CORRECTION_REASON_MAX = 20, 4000  # correction.reason CHECK


@dataclass(frozen=True, slots=True)
class CorrectionResult:
    correction_id: UUID
    posting_id: UUID
    created: bool


def create_correction(
    tx: Tx,
    *,
    user_id: UUID,
    amount: int,
    reason: str,
    incident_ref: str,
    created_by_user_id: UUID,
    approved_by_user_id: UUID | None = None,
    correction_id: UUID | None = None,
) -> CorrectionResult:
    """Credit ``amount`` yip from operator equity to the member. ``correction_id`` makes a retry idempotent."""
    require_amount(amount)
    if not CORRECTION_REASON_MIN <= len(reason) <= CORRECTION_REASON_MAX:
        raise ValidationFailed("a correction reason is 20–4000 characters (accounting §8)")
    if not 1 <= len(incident_ref) <= 200:
        raise ValidationFailed("an incident reference is 1–200 characters")
    require_operator(tx, created_by_user_id)
    if approved_by_user_id is not None:
        if approved_by_user_id == created_by_user_id:
            raise ValidationFailed("the approving operator differs from the creator")
        require_operator(tx, approved_by_user_id)
    cid = correction_id or uuid7()
    key = naming.correction(cid)
    equity, member = account(tx, AccountKind.OPERATOR_EQUITY), account(tx, AccountKind.MEMBER, user_id)
    locked = lock_accounts(tx, (equity, member))
    existing = tx.execute("SELECT 1 FROM correction WHERE id = %s", (cid,)).fetchone()
    if existing is None:
        if locked[equity].balance < amount:
            record = deployment.read(tx)
            how = (
                "move it from the grant budget first (OPERATOR_TRANSFER)"
                if record is not None and record.mode is deployment.Mode.STANDALONE
                else "fund it on chain first (OPERATOR_FUNDING)"
            )
            raise InsufficientBalance(
                f"operator equity holds {locked[equity].balance} yip, less than the correction of {amount}; {how}"
            )
        tx.execute(
            """INSERT INTO correction (id, user_id, amount, reason, incident_ref, created_by_user_id,
                                       approved_by_user_id, t)
               VALUES (%s, %s, %s, %s, %s, %s, %s, yb_now())""",
            (cid, user_id, amount, reason, incident_ref, created_by_user_id, approved_by_user_id),
        )
    result = post(
        tx,
        PostingKind.CORRECTION,
        key,
        [Entry(equity, -amount), Entry(member, amount)],
        user_id=user_id,
        correction_id=cid,
    )
    if result.created:
        events.append(
            tx,
            actor_kind="STAFF",
            actor_id=created_by_user_id,
            action="LEDGER_CORRECTION",
            target_type="correction",
            target_id=cid,
            reason=reason[:2000],
            case_id=incident_ref,
            details={"user_id": str(user_id), "amount": str(amount), "posting_id": str(result.id)},
        )
    return CorrectionResult(cid, result.id, result.created)
