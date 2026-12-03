"""The caller's private challenge settings (M1.7 integration contracts §7.6, §8.1; auth SEC-CH3; decision D93).

Blocks are **global** per user pair (``challenge_block``) and "accept challenges" is one switch on the account
(``app_user.accepts_challenges``); the API path is community-scoped because member ids are. ``GET`` returns the switch
and the blocked users **who are active members of this community** (as ``member_id``); ``PUT`` replaces the switch and
the blocked set *of this community's members* — blocks of users who are not members of this community are untouched.
An id that is not an active member of this community (unknown, left, removed, from another community — one uniform
answer, no membership oracle) is ``VALIDATION_FAILED`` ``NOT_A_MEMBER``; the caller's own id is ``MUST_DIFFER``; at
most 200 ids.

Settings are private: never logged, never in another member's response, never in a ``NOT_ELIGIBLE`` body. They stop only
**new** challenges from the blocked member (checked in :mod:`.eligibility` at creation); an existing obligation is
never affected (D93), so nothing here touches a challenge.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from yapbet.db.tx import Tx
from yapbet.errors import NotFound
from yapbet.platform.errors import validation_failed
from yapbet.resolution.common import Ctx, Executor, active_member_ids, lock_community, lock_members, member_id

MAX_BLOCKED = 200


def _blocked_here(db: Executor, ctx: Ctx, community_id: UUID, user_id: UUID) -> list[UUID]:
    rows = db.execute(
        """SELECT b.blocked_user_id FROM challenge_block b
             JOIN membership m ON m.community_id = %s AND m.user_id = b.blocked_user_id AND m.status = 'ACTIVE'
            WHERE b.blocker_user_id = %s""",
        (community_id, user_id),
    ).fetchall()
    return sorted(member_id(ctx.k_member, community_id, UUID(str(r[0]))) for r in rows)


def view(db: Executor, ctx: Ctx, community_id: UUID, user_id: UUID) -> dict[str, Any]:
    """``ChallengePreferences`` of the caller in this community."""
    row = db.execute("SELECT accepts_challenges FROM app_user WHERE id = %s", (user_id,)).fetchone()
    assert row is not None
    return {
        "accepting_challenges": bool(row[0]),
        "blocked_member_ids": [str(m) for m in _blocked_here(db, ctx, community_id, user_id)],
    }


def replace(
    tx: Tx, ctx: Ctx, *, community_id: UUID, user_id: UUID, accepting: bool, blocked_member_ids: list[UUID]
) -> dict[str, Any]:
    """``updateChallengePreferences``: replace the switch and this community's blocked set (naturally idempotent)."""
    lock_community(tx, community_id)
    if user_id not in lock_members(tx, community_id, {user_id}):
        raise NotFound("No such resource.")
    members = {member_id(ctx.k_member, community_id, u): u for u in active_member_ids(tx, community_id)}
    wanted: set[UUID] = set()
    errors = []
    for i, mid in enumerate(blocked_member_ids):
        user = members.get(mid)
        if user is None:
            errors.append({"pointer": f"/blocked_member_ids/{i}", "code": "NOT_A_MEMBER",
                           "message": "not an active member of this community"})  # fmt: skip
        elif user == user_id:
            errors.append({"pointer": f"/blocked_member_ids/{i}", "code": "MUST_DIFFER",
                           "message": "you cannot block yourself"})  # fmt: skip
        else:
            wanted.add(user)
    if errors:
        raise validation_failed(errors[:50])
    tx.execute("UPDATE app_user SET accepts_challenges = %s WHERE id = %s", (accepting, user_id))
    here = sorted(members.values(), key=str)
    tx.execute(
        """DELETE FROM challenge_block WHERE blocker_user_id = %s AND blocked_user_id = ANY(%s)
              AND NOT (blocked_user_id = ANY(%s))""",
        (user_id, here, sorted(wanted, key=str)),
    )
    for blocked in sorted(wanted, key=str):
        tx.execute(
            """INSERT INTO challenge_block (blocker_user_id, blocked_user_id) VALUES (%s, %s)
               ON CONFLICT DO NOTHING""",
            (user_id, blocked),
        )
    return view(tx, ctx, community_id, user_id)
