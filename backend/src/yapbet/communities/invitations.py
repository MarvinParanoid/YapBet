"""Invitation administration: ``listInvitations``, ``revokeInvitation`` and ``staffRevokeInvitation`` (M1.5 contracts
§3; auth SEC-I2, SEC-I7, §7.2 row 6 with c3; canonical formats §6.3 ``INVITATION_REVOKED`` and ``MODERATION_ACTION``).

Codes are never returned after creation (only their SHA-256 is stored, SEC-I1). Owners and admins see and revoke every
invitation of their community; a member sees and revokes only the ones they created (c3). Revocation takes the
community row ``FOR UPDATE`` — the lock every join holds — so a join either committed before the revocation (and
stays, SEC-I7) or sees ``revoked_at`` and is refused (``INVITATION_UNAVAILABLE``/``REVOKED``, T-CONC-38). Revoking an
already revoked invitation changes nothing (the operation is naturally idempotent).

A member's revocation is logged ``INVITATION_REVOKED`` with the member's ``cmid``; a staff revocation is logged as
``MODERATION_ACTION`` (target ``INVITATION``, action ``REMOVE``; M1.5 publication corrections), so the community log
tells staff and member actions apart without naming the staff account. Both entries end the invitation the same way.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID, uuid7

from yapbet_canonical import build_payload

from yapbet.audit import events as audit
from yapbet.communities.service import (
    LogContext,
    _invitation_status,
    active_role,
    cmid_of,
    lock_community,
    member_ref,
    member_row,
    ts,
)
from yapbet.db.tx import Tx
from yapbet.errors import Forbidden, NotFound
from yapbet.evidence import log

STAFF_REVOCATION_REASON_CODE = "STAFF_REVOCATION"  # MODERATION_ACTION reason_code of a staff invitation revocation


def list_for(db: Any, k_member: bytes | None, community_id: UUID, user_id: UUID, *, status: str, limit: int,
             after: list[str] | None) -> tuple[list[dict[str, Any]], list[str] | None]:  # fmt: skip
    """``listInvitations``: newest first; ``status = ACTIVE`` (usable now) or ``ALL``; owners and admins see all,
    members their own (OpenAPI). Keyset ``(created_at, id)`` descending."""
    role = active_role(db, community_id, user_id)
    everyone = role in ("OWNER", "ADMIN")
    a_time, a_id = (after[0], after[1]) if after else ("infinity", "ffffffff-ffff-ffff-ffff-ffffffffffff")
    rows = db.execute(
        """SELECT id, created_by_user_id, created_at, expires_at, max_uses, uses, revoked_at, yb_now()
             FROM invitation
            WHERE community_id = %s AND (%s OR created_by_user_id = %s)
              AND (%s OR (revoked_at IS NULL AND uses < max_uses AND expires_at > yb_now()))
              AND (created_at, id) < (%s::timestamptz, %s::uuid)
            ORDER BY created_at DESC, id DESC LIMIT %s""",
        (community_id, everyone, user_id, status == "ALL", a_time, a_id, limit + 1),
    ).fetchall()
    out = []
    for r in rows[:limit]:
        creator = member_row(db, k_member, community_id, UUID(str(r[1])))
        assert creator is not None  # invitation → membership foreign key
        out.append(
            {
                "invitation_id": str(r[0]),
                "created_at": ts(r[2]),
                "created_by": member_ref(db, creator, user_id),
                "expires_at": ts(r[3]),
                "max_uses": int(r[4]),
                "uses": int(r[5]),
                "status": _invitation_status(r[3], int(r[4]), int(r[5]), r[6], r[7]),
            }
        )
    nxt = [rows[limit - 1][2].isoformat(), str(rows[limit - 1][0])] if len(rows) > limit else None
    return out, nxt


def _invitation(tx: Tx, community_id: UUID, invitation_id: UUID) -> tuple[UUID, datetime | None]:
    row = tx.execute(
        "SELECT created_by_user_id, revoked_at FROM invitation WHERE id = %s AND community_id = %s",
        (invitation_id, community_id),
    ).fetchone()
    if row is None:
        raise NotFound("no such invitation")  # also an invitation of another community (T-SEC-21)
    return UUID(str(row[0])), row[1]


def _mark_revoked(tx: Tx, invitation_id: UUID) -> bool:
    """``revoked_at`` set now; ``False`` if it was already revoked (nothing to log or audit)."""
    row = tx.execute(
        "UPDATE invitation SET revoked_at = yb_now() WHERE id = %s AND revoked_at IS NULL RETURNING id",
        (invitation_id,),
    ).fetchone()
    return row is not None


def revoke(tx: Tx, ctx: LogContext, *, community_id: UUID, user_id: UUID, invitation_id: UUID) -> None:
    """``revokeInvitation`` (row 6): owners and admins any invitation, members their own (c3); immediate (SEC-I7)."""
    lock_community(tx, community_id)
    role = active_role(tx, community_id, user_id)
    creator, _ = _invitation(tx, community_id, invitation_id)
    if role == "MEMBER" and creator != user_id:
        raise Forbidden("members revoke only their own invitations")
    if _mark_revoked(tx, invitation_id):
        log.append(tx, ctx.signer, community_id=community_id, entry_type="INVITATION_REVOKED", source_id=invitation_id,
                   payload=build_payload("INVITATION_REVOKED", invitation_id=str(invitation_id),
                                         revoked_by=cmid_of(tx, ctx.k_member, community_id, user_id)))  # fmt: skip
        audit.append(tx, actor_kind="USER", actor_id=user_id, action="INVITATION_REVOKED", target_type="invitation",
                     target_id=invitation_id, community_id=community_id)  # fmt: skip


def belongs(db: Any, community_id: UUID, invitation_id: UUID) -> bool:
    """The invitation exists in this community (an id of another community names nothing here, T-SEC-21)."""
    row = db.execute(
        "SELECT 1 FROM invitation WHERE id = %s AND community_id = %s", (invitation_id, community_id)
    ).fetchone()
    return row is not None


def staff_revoke(tx: Tx, ctx: LogContext, *, community_id: UUID, staff_user_id: UUID, invitation_id: UUID,
                 reason: str, case_id: str | None = None) -> int | None:  # fmt: skip
    """``staffRevokeInvitation`` (row 6, OPR; SEC-ST5): as :func:`revoke`, but logged as a staff action —
    ``MODERATION_ACTION`` with ``target_type = INVITATION``, ``target_id`` = the invitation id, ``action = REMOVE``,
    ``reason_code = STAFF_REVOCATION`` and a new moderation ``case_id`` (a uuid: the staff case reference is free text
    and never enters the log, canonical formats §6.2) — never an ``INVITATION_REVOKED`` with a staff ``cmid``. No staff
    identity is in the entry. The audit event ``STAFF_INVITATION_REVOKED`` (same transaction) carries the staff actor,
    the mandatory reason, the optional case reference and the entry's ``log_index`` and ``log_case_id``. Returns the
    log index, or ``None`` when the invitation was already revoked (nothing is logged or audited)."""
    lock_community(tx, community_id)
    _invitation(tx, community_id, invitation_id)
    if not _mark_revoked(tx, invitation_id):
        return None
    log_case = uuid7()
    entry = log.append(tx, ctx.signer, community_id=community_id, entry_type="MODERATION_ACTION",
                       source_id=invitation_id,
                       payload=build_payload("MODERATION_ACTION", case_id=str(log_case), target_type="INVITATION",
                                             target_id=str(invitation_id), action="REMOVE",
                                             reason_code=STAFF_REVOCATION_REASON_CODE))  # fmt: skip
    audit.append(tx, actor_kind="STAFF", actor_id=staff_user_id, action="STAFF_INVITATION_REVOKED",
                 target_type="invitation", target_id=invitation_id, community_id=community_id, reason=reason,
                 case_id=case_id, details={"log_index": str(entry.index), "log_case_id": str(log_case)})  # fmt: skip
    return entry.index
