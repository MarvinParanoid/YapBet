"""Roles and membership changes: ``changeMemberRole``, ``transferOwnership``, ``removeMember``, ``leaveCommunity`` and
``staffRemoveMember`` (M1.5 contracts §3; REQ-C5, REQ-C6; auth §7.2 rows 7–11, SEC-ST5, SEC-I6; api.md OC-1/OC-2;
canonical formats §6.3 ``ROLE_CHANGED``, ``MEMBER_LEFT``, ``MEMBER_REMOVED``, ``MODERATION_ACTION``).

Every function takes the community row ``FOR UPDATE`` first and then the membership rows it changes ``FOR UPDATE``
in ascending ``user_id`` (state machines §8.1 steps 1 and 3), so a transfer, a role change, a removal and a leave of the
same member serialise on the community lock: exactly one owner always (``membership_one_owner_uq`` as the backstop,
T-CONC-39). The owner's role changes only through a transfer (to an active admin, who becomes ``OWNER`` while the
previous owner becomes ``ADMIN`` — demoted first so the unique index never sees two owners). Removal and leaving never
touch positions, escrows or balances: open items of a departed member settle normally (REQ-C6). A ``REMOVED`` member
cannot rejoin (SEC-I6; lifting is P2); a ``LEFT`` member can. Departed members lose every community read on their next
request, because every read joins an ``ACTIVE`` membership (SEC-P4, T-SEC-23).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID, uuid7

from yapbet_canonical import build_payload

from yapbet.audit import events as audit
from yapbet.communities.service import (
    CommunityClosed,
    LogContext,
    MemberRow,
    OwnerMustTransfer,
    active_role,
    bump_version,
    check_version,
    find_member,
    lock_community,
    member_row,
    member_view,
    require_not_closing,
    ts,
    view,
)
from yapbet.db.tx import LockLevel, Tx
from yapbet.errors import Forbidden, InvalidState, NotFound
from yapbet.evidence import log

STAFF_REMOVAL_REASON_CODE = "STAFF_REMOVAL"  # MODERATION_ACTION reason_code (no member category: a staff case)


def _lock_memberships(tx: Tx, community_id: UUID, users: set[UUID]) -> None:
    wanted = sorted(users, key=str)
    tx.lock(
        LockLevel.MEMBERSHIP,
        """SELECT user_id FROM membership WHERE community_id = %s AND user_id = ANY(%s)
            ORDER BY user_id FOR UPDATE""",
        (community_id, wanted),
        key=",".join(str(u) for u in wanted),
    )


def _target(tx: Tx, ctx: LogContext, community_id: UUID, member_id: UUID) -> MemberRow:
    """The membership named by a path ``member_id`` after its row lock (``404`` if it names nobody here)."""
    found = find_member(tx, ctx.k_member, community_id, member_id)
    if found is None:
        raise NotFound("no such member")
    return found


def change_role(tx: Tx, ctx: LogContext, *, community_id: UUID, user_id: UUID, member_id: UUID, role: str,
                expected_version: int) -> dict[str, Any]:  # fmt: skip
    """``changeMemberRole`` (row 7: owner only): ``MEMBER`` ↔ ``ADMIN`` of an active member; the owner's role and
    departed members → ``INVALID_STATE``; the same role → unchanged (no version, no entry)."""
    require_not_closing(tx, user_id)
    community = lock_community(tx, community_id)
    if active_role(tx, community_id, user_id) != "OWNER":
        raise Forbidden("only the owner changes roles")
    check_version(community, expected_version)
    if community.closed:
        raise CommunityClosed("the community is closed")
    target = _target(tx, ctx, community_id, member_id)
    _lock_memberships(tx, community_id, {target.user_id})
    target = member_row(tx, ctx.k_member, community_id, target.user_id) or target
    if target.status != "ACTIVE":
        raise InvalidState("the member is not active")
    if target.role == "OWNER":
        raise InvalidState("the owner's role changes only by an ownership transfer")
    if target.role != role:
        tx.execute("UPDATE membership SET role = %s WHERE community_id = %s AND user_id = %s",
                   (role, community_id, target.user_id))  # fmt: skip
        bump_version(tx, community_id)
        changed_by = member_row(tx, ctx.k_member, community_id, user_id)
        assert changed_by is not None
        log.append(tx, ctx.signer, community_id=community_id, entry_type="ROLE_CHANGED", source_id=uuid7(),
                   payload=build_payload("ROLE_CHANGED", member=target.cmid, old_role=target.role, new_role=role,
                                         changed_by=changed_by.cmid))  # fmt: skip
        audit.append(tx, actor_kind="USER", actor_id=user_id, action="ROLE_CHANGED", target_type="membership",
                     target_id=target.user_id, community_id=community_id,
                     details={"old_role": target.role, "new_role": role})  # fmt: skip
    return member_view(tx, ctx.k_member, community_id, target.user_id, user_id)


def transfer_ownership(tx: Tx, ctx: LogContext, *, community_id: UUID, user_id: UUID, new_owner_member_id: UUID,
                       expected_version: int) -> dict[str, Any]:  # fmt: skip
    """``transferOwnership`` (row 8: owner only; step-up checked by the router): the new owner must be an active
    ``ADMIN``; the previous owner becomes ``ADMIN``; two ``ROLE_CHANGED`` entries; one version increment."""
    require_not_closing(tx, user_id)
    community = lock_community(tx, community_id)
    if active_role(tx, community_id, user_id) != "OWNER":
        raise Forbidden("only the owner transfers ownership")
    check_version(community, expected_version)
    if community.closed:
        raise CommunityClosed("the community is closed")
    target = _target(tx, ctx, community_id, new_owner_member_id)  # another community's member id: 404 (T-SEC-21)
    if target.user_id == user_id:
        raise InvalidState("already the owner")
    _lock_memberships(tx, community_id, {user_id, target.user_id})
    target = member_row(tx, ctx.k_member, community_id, target.user_id) or target
    if target.status != "ACTIVE" or target.role != "ADMIN":
        raise InvalidState("the new owner must be an active admin")
    owner = member_row(tx, ctx.k_member, community_id, user_id)
    assert owner is not None
    # demote first: membership_one_owner_uq never sees two owners
    tx.execute("UPDATE membership SET role = 'ADMIN' WHERE community_id = %s AND user_id = %s", (community_id, user_id))
    tx.execute("UPDATE membership SET role = 'OWNER' WHERE community_id = %s AND user_id = %s",
               (community_id, target.user_id))  # fmt: skip
    bump_version(tx, community_id)
    for member, old, new in ((owner.cmid, "OWNER", "ADMIN"), (target.cmid, "ADMIN", "OWNER")):
        log.append(tx, ctx.signer, community_id=community_id, entry_type="ROLE_CHANGED", source_id=uuid7(),
                   payload=build_payload("ROLE_CHANGED", member=member, old_role=old, new_role=new,
                                         changed_by=owner.cmid))  # fmt: skip
    audit.append(tx, actor_kind="USER", actor_id=user_id, action="OWNERSHIP_TRANSFERRED", target_type="membership",
                 target_id=target.user_id, community_id=community_id)  # fmt: skip
    return view(tx, ctx.k_member, community_id, user_id)


def remove_member(tx: Tx, ctx: LogContext, *, community_id: UUID, user_id: UUID, member_id: UUID,
                  expected_version: int, reason: str | None = None) -> dict[str, Any]:  # fmt: skip
    """``removeMember`` (row 9): the owner removes admins and members; an admin removes members only (c5). Removing
    oneself is a leave (``INVALID_STATE``). The removed member keeps every position and balance (REQ-C6) and cannot
    rejoin (SEC-I6). The request's free-text reason is kept in the access-controlled audit only (``audit_event.reason``,
    M1.5 carry-over 2): the member-visible log holds ids and enums only (canonical formats §6.2, SEC-AL1). The
    unused invitations the removed member issued here are revoked in the same transaction (carry-over 1)."""
    require_not_closing(tx, user_id)
    community = lock_community(tx, community_id)
    caller = active_role(tx, community_id, user_id)
    if caller == "MEMBER":
        raise Forbidden("members cannot remove members")
    check_version(community, expected_version)
    if community.closed:
        raise CommunityClosed("the community is closed")
    target = _target(tx, ctx, community_id, member_id)
    _lock_memberships(tx, community_id, {target.user_id})
    target = member_row(tx, ctx.k_member, community_id, target.user_id) or target
    if target.user_id == user_id:
        raise InvalidState("leave the community instead")
    if target.role == "OWNER" or (caller == "ADMIN" and target.role == "ADMIN"):
        raise Forbidden("admins remove members only; the owner cannot be removed")
    if target.status != "ACTIVE":
        raise InvalidState("the member is not active")
    now = _end(tx, community_id, target.user_id, "REMOVED", ended_by=user_id)
    revoked = revoke_issued_invitations(tx, community_id, target.user_id, now)
    bump_version(tx, community_id)
    remover = member_row(tx, ctx.k_member, community_id, user_id)
    assert remover is not None
    log.append(tx, ctx.signer, community_id=community_id, entry_type="MEMBER_REMOVED", source_id=uuid7(),
               payload=build_payload("MEMBER_REMOVED", member=target.cmid, removed_by=remover.cmid))  # fmt: skip
    audit.append(tx, actor_kind="USER", actor_id=user_id, action="MEMBER_REMOVED", target_type="membership",
                 target_id=target.user_id, community_id=community_id, reason=reason,
                 details={"revoked_invitations": str(revoked)})  # fmt: skip
    return member_view(tx, ctx.k_member, community_id, target.user_id, user_id)


def leave(tx: Tx, ctx: LogContext, *, community_id: UUID, user_id: UUID) -> dict[str, Any]:
    """``leaveCommunity`` (row 11): any active member; the owner of an open community first transfers ownership
    (c6, ``OWNER_MUST_TRANSFER``); the owner of a closed community may leave (its role becomes ``MEMBER``: only an
    active membership holds ``OWNER``). Not a version change (OC-1). Positions stay and settle (REQ-C6)."""
    community = lock_community(tx, community_id)
    role = active_role(tx, community_id, user_id)
    if role == "OWNER" and not community.closed:
        raise OwnerMustTransfer("transfer ownership or close the community first")
    _lock_memberships(tx, community_id, {user_id})
    me = member_row(tx, ctx.k_member, community_id, user_id)
    if me is None or me.status != "ACTIVE":
        raise InvalidState("not an active member")
    now = _end(tx, community_id, user_id, "LEFT", ended_by=user_id)
    revoked = revoke_issued_invitations(tx, community_id, user_id, now)
    log.append(tx, ctx.signer, community_id=community_id, entry_type="MEMBER_LEFT", source_id=uuid7(),
               payload=build_payload("MEMBER_LEFT", member=me.cmid))  # fmt: skip
    audit.append(tx, actor_kind="USER", actor_id=user_id, action="MEMBER_LEFT", target_type="membership",
                 target_id=user_id, community_id=community_id,
                 details={"revoked_invitations": str(revoked)})  # fmt: skip
    return member_view(tx, ctx.k_member, community_id, user_id, user_id)


def revoke_issued_invitations(tx: Tx, community_id: UUID, user_id: UUID, now: datetime) -> int:
    """M1.5 carry-over 1: the unused invitations ``user_id`` issued in the community are revoked when the member leaves
    or is removed — in the leave/removal transaction, under the community row lock that every join takes too
    (``service.accept`` re-reads the invitation after that lock), so a join either completed before (it stays, with
    its D57 attribution) or sees ``REVOKED``. Completed joins, ``invitation_use`` rows and grant attribution are not
    touched; a later rejoin never clears ``revoked_at``. Returns the number revoked."""
    return int(
        tx.execute(
            """UPDATE invitation SET revoked_at = %s
                WHERE community_id = %s AND created_by_user_id = %s AND revoked_at IS NULL AND uses < max_uses
                  AND expires_at > %s""",
            (now, community_id, user_id, now),
        ).rowcount
    )


def _end(tx: Tx, community_id: UUID, user_id: UUID, status: str, *, ended_by: UUID) -> datetime:
    now: datetime = tx.now()
    tx.execute(
        """UPDATE membership SET status = %s, left_at = %s, ended_by_user_id = %s,
                  role = CASE WHEN role = 'OWNER' THEN 'MEMBER' ELSE role END
            WHERE community_id = %s AND user_id = %s""",
        (status, now, ended_by, community_id, user_id),
    )
    return now


def exists_for_staff(db: Any, k_member: bytes | None, community_id: UUID, member_id: UUID) -> bool:
    """Staff routes (SEC-ST4): the community and the member exist (staff are never members, so no membership join)."""
    if db.execute("SELECT 1 FROM community WHERE id = %s", (community_id,)).fetchone() is None:
        return False
    return find_member(db, k_member, community_id, member_id) is not None


def staff_remove_member(tx: Tx, ctx: LogContext, *, community_id: UUID, staff_user_id: UUID, member_id: UUID,
                        reason: str, report_id: UUID | None) -> dict[str, Any]:  # fmt: skip
    """``staffRemoveMember`` (row 9, OPR and MOD; SEC-ST5): the member becomes ``REMOVED`` (the owner cannot be removed
    before a transfer, P2 ``staffTransferOwnership`` → ``INVALID_STATE``); the same transaction appends
    ``MODERATION_ACTION`` (target ``MEMBER`` by ``cmid``, action ``REMOVE``, case = the report or a new case id —
    never the reporter) and the audit event ``STAFF_MEMBER_REMOVED`` with the staff reason and case id."""
    community = lock_community(tx, community_id)
    target = _target(tx, ctx, community_id, member_id)
    _lock_memberships(tx, community_id, {target.user_id})
    target = member_row(tx, ctx.k_member, community_id, target.user_id) or target
    if target.status != "ACTIVE":
        raise InvalidState("the member is not active")
    if target.role == "OWNER":
        raise InvalidState("the owner cannot be removed before an ownership transfer")
    now = _end(tx, community.id, target.user_id, "REMOVED", ended_by=staff_user_id)
    revoked = revoke_issued_invitations(tx, community_id, target.user_id, now)
    bump_version(tx, community_id)
    case_id = report_id or uuid7()
    entry = log.append(tx, ctx.signer, community_id=community_id, entry_type="MODERATION_ACTION", source_id=uuid7(),
                       payload=build_payload("MODERATION_ACTION", case_id=str(case_id), target_type="MEMBER",
                                             target_id=target.cmid, action="REMOVE",
                                             reason_code=STAFF_REMOVAL_REASON_CODE))  # fmt: skip
    seq = audit.append(tx, actor_kind="STAFF", actor_id=staff_user_id, action="STAFF_MEMBER_REMOVED",
                       target_type="membership", target_id=target.user_id, community_id=community_id, reason=reason,
                       case_id=str(case_id),
                       details={"log_index": str(entry.index), "revoked_invitations": str(revoked)})  # fmt: skip
    return {"user_id": target.user_id, "audit_seq": seq, "log_index": entry.index, "at": ts(now)}
