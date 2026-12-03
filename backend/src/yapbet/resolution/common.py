"""Shared helpers of stream F (markets, challenges, resolution): the service context, community and membership
reads and locks (state machines §8.1 steps 1 and 3), member references (api.md §8.7), times and display values.

``markets`` and ``challenges`` are independent layers, so everything both need lives here (the lowest F package).

Member ids and avatar hues come from ``evidence.ids`` (``member_id_of``, ``avatar_hue_of``; M1.3 integration).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from fractions import Fraction
from typing import Any, LiteralString, Protocol
from uuid import UUID

from psycopg import Cursor
from psycopg.rows import TupleRow

from yapbet.db.tx import LockLevel, Tx
from yapbet.errors import InternalError, NotFound
from yapbet.evidence import ids
from yapbet.evidence.log_signing import LogSigner
from yapbet.ledger.accounts import member_balances
from yapbet.resolution.errors import CommunityClosed


class Executor(Protocol):
    def execute(self, query: LiteralString, params: Any = None) -> Cursor[TupleRow]: ...


@dataclass(frozen=True)
class Ctx:
    """What every F service needs besides the transaction: the application log-signing key (never a YapChain key)
    and ``k_member`` for ``cmid``/``pmid``/``member_id``."""

    signer: LogSigner
    k_member: bytes


# --- times -------------------------------------------------------------------------------------------------------


def fmt(value: datetime) -> str:
    """API timestamps (api.md TM-2) and canonical timestamps (canonical formats §2.1) share one form."""
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def duration(seconds: int) -> str:
    """ISO 8601 hours (api.md TM-3), the form stream E's community policy view uses."""
    return f"PT{seconds // 3600}H"


def rational(num: int, den: int) -> dict[str, int] | None:
    if den <= 0:
        return None
    f = Fraction(num, den)
    return {"num": f.numerator, "den": f.denominator}


# --- member identifiers -----------------------------------------------------------------------------------------


member_id_of = ids.member_id_of
avatar_hue_of = ids.avatar_hue_of
member_id = ids.member_id


def cmid(ctx: Ctx, community_id: UUID, user_id: UUID) -> str:
    return ids.cmid(ctx.k_member, community_id, user_id)


# --- communities and memberships ---------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Community:
    id: UUID
    language: str
    closed: bool
    policy_version: int


@dataclass(frozen=True, slots=True)
class Policy:
    version: int
    min_stake: int
    stake_cap: int
    dispute_window_s: int
    resolver_may_predict: bool
    subject_may_predict: bool
    challenges_enabled: bool


def _community(row: tuple[Any, ...] | None) -> Community:
    if row is None:
        raise NotFound("No such resource.")
    return Community(UUID(str(row[0])), str(row[1]), row[2] is not None, int(row[3]))


def visible_community(db: Executor, community_id: UUID, user_id: UUID) -> Community:
    """The community if ``user_id`` is an active member of it; otherwise ``NotFound`` (api.md §8.2)."""
    row = db.execute(
        """SELECT c.id, c.language, c.closed_at, c.current_policy_version FROM community c
             JOIN membership m ON m.community_id = c.id AND m.user_id = %s AND m.status = 'ACTIVE'
            WHERE c.id = %s""",
        (user_id, community_id),
    ).fetchone()
    return _community(row)


def lock_community(tx: Tx, community_id: UUID, *, open_required: bool = False) -> Community:
    """Step 1 of the lock order: the community row ``FOR SHARE``."""
    row = tx.lock(
        LockLevel.COMMUNITY,
        "SELECT id, language, closed_at, current_policy_version FROM community WHERE id = %s FOR SHARE",
        (community_id,),
        key=str(community_id),
    ).fetchone()
    community = _community(row)
    if open_required and community.closed:
        raise CommunityClosed("The community is closed.")
    return community


def lock_members(tx: Tx, community_id: UUID, user_ids: set[UUID], *, exclusive: bool = False) -> set[UUID]:
    """Step 3: the ``membership`` rows needed for eligibility, ``FOR SHARE`` (``FOR NO KEY UPDATE`` if ``exclusive``:
    challenge creation serialises the pair cap and cooldown on them, M1.7 contracts §5.1), in ascending ``user_id``,
    in one acquisition. Returns the users among them that are active members."""
    wanted = sorted(user_ids, key=str)
    if not wanted:
        return set()
    rows = tx.lock(
        LockLevel.MEMBERSHIP,
        """SELECT user_id, status FROM membership WHERE community_id = %s AND user_id = ANY(%s)
            ORDER BY user_id FOR NO KEY UPDATE"""
        if exclusive
        else """SELECT user_id, status FROM membership WHERE community_id = %s AND user_id = ANY(%s)
            ORDER BY user_id FOR SHARE""",
        (community_id, wanted),
        key=",".join(str(u) for u in wanted),
    ).fetchall()
    return {UUID(str(r[0])) for r in rows if r[1] == "ACTIVE"}


def active_member_ids(db: Executor, community_id: UUID) -> list[UUID]:
    rows = db.execute(
        "SELECT user_id FROM membership WHERE community_id = %s AND status = 'ACTIVE' ORDER BY user_id",
        (community_id,),
    ).fetchall()
    return [UUID(str(r[0])) for r in rows]


def user_for_member_id(db: Executor, k_member: bytes, community_id: UUID, wanted: UUID) -> UUID | None:
    """The active member whose ``member_id`` is ``wanted`` (communities are small: a scan of their members)."""
    for user in active_member_ids(db, community_id):
        if member_id(k_member, community_id, user) == wanted:
            return user
    return None


def policy(db: Executor, community_id: UUID, version: int) -> Policy:
    row = db.execute(
        """SELECT version, min_stake, stake_cap, dispute_window_s, resolver_may_predict, subject_may_predict,
                  challenges_enabled
             FROM community_policy WHERE community_id = %s AND version = %s""",
        (community_id, version),
    ).fetchone()
    if row is None:
        raise InternalError(f"community {community_id} has no policy version {version}")
    return Policy(int(row[0]), int(row[1]), int(row[2]), int(row[3]), bool(row[4]), bool(row[5]), bool(row[6]))


def member_refs(
    db: Executor, k_member: bytes, community_id: UUID, user_ids: set[UUID], me: UUID
) -> dict[UUID, dict[str, Any]]:
    """``MemberRef`` objects (OpenAPI): community-scoped ids, display name, membership status — never a user id."""
    wanted = sorted({u for u in user_ids if u is not None}, key=str)
    rows = db.execute(
        """SELECT m.user_id, u.display_name, m.status FROM membership m JOIN app_user u ON u.id = m.user_id
            WHERE m.community_id = %s AND m.user_id = ANY(%s)""",
        (community_id, wanted),
    ).fetchall()
    out: dict[UUID, dict[str, Any]] = {}
    for user, name, status in rows:
        uid = UUID(str(user))
        c = ids.cmid(k_member, community_id, uid)
        out[uid] = {
            "member_id": str(member_id_of(c)),
            "cmid": c,
            "display_name": str(name)[:40],
            "avatar_hue": avatar_hue_of(c),
            "status": str(status),
            "is_me": uid == me,
        }
    return out


# --- balances (the caller's own data in PredictionAccepted) -------------------------------------------------------


def yap_balance(db: Executor, user_id: UUID) -> dict[str, str]:
    """``YapBalance`` (OpenAPI): figures from ``ledger.accounts.member_balances``; ``pending_deposits`` are the
    member's final deposits not yet credited (``SEEN`` with the member's deposit code)."""
    b = member_balances(db, user_id)
    row = db.execute(
        """SELECT coalesce(sum(t.amount), 0) FROM deposit d
             JOIN deposit_code dc ON dc.id = d.deposit_code_id
             JOIN chain_tx t ON t.yap_tx_id = d.yap_tx_id
            WHERE d.status = 'SEEN' AND dc.user_id = %s""",
        (user_id,),
    ).fetchone()
    pending = int(row[0]) if row is not None else 0
    return {
        "available": str(b.available),
        "locked": str(b.locked),
        "pending_deposits": str(pending),
        "pending_withdrawals": str(b.withdrawals_in_progress),
        "total": str(b.holdings),
    }
