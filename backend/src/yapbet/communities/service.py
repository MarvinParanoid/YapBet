"""Communities, policies, memberships, invitations and the welcome-grant decision at the first join (M1.3 contracts
§3.1, M1.5 contracts §3; auth SEC-I1–I7, SEC-GR1–GR3, SEC-P2/P3; state machines §8.1, §11.4; D56, D57, D60).

Every function runs in the caller's transaction. Visibility (SEC-P3): a community and everything in it exist only for
its ``ACTIVE`` members; anyone else gets :class:`~yapbet.errors.NotFound`, identical to an unknown id. Writes follow the
lock order of state machines §8.1: community row → memberships → ledger accounts (the grant) → community log →
audit. Log payloads carry only ``cmid``s, ids, enums, integers and times (canonical formats §6.2).

House rules are stored as a JSON array in ``community.house_rules`` (text, ≤ 10 000 characters); their version is
``community.house_rules_version`` (revision 0008 b), incremented by ``updateCommunity`` (``communities.governance``)
and echoed by ``acceptInvitation`` (``TERMS_CHANGED``). ``member_id`` (``MemberRef``, ``MyMembership``) is a
community-scoped opaque UUID derived from the member's ``cmid`` (the DDL has no membership id).

Welcome grants (M1.5; D75 at the M1.6 integration, "first successful issuance wins"): the decision at the first
invitation join and every claim lock the account's grant e-mail identifiers (its provisional ones and its current
address, :func:`lock_grant_identifiers`) and refuse (``NOT_ELIGIBLE``, final, nothing written) when one of them is
GRANTED to another account; a credit records every identifier as GRANTED to the account in the crediting transaction
(:func:`record_credited_identifiers`); an address change stores the old address as PROVISIONAL unless the account was
credited (``identity.address``), so a temporary refusal never excludes another account; and a credited grant
yields its signed ``yapbet.grant-receipt/1`` (``evidence.account_receipts.issue``) and the audit event
``WELCOME_GRANT_CREDITED`` in the crediting transaction; a recorded refusal yields ``WELCOME_GRANT_REFUSED`` (SEC-AL2).
Every creation path takes the community lock and refuses once ``closed_at`` is set (D60).
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid7

from yapbet_canonical import build_payload, build_record

from yapbet.audit import events as audit
from yapbet.db import deployment
from yapbet.db.tx import LockLevel, Tx
from yapbet.errors import DomainError, Forbidden, Frozen, GrantUnavailable, InvalidState, NotFound, TransientError
from yapbet.evidence import account_receipts, grant_email, ids, log
from yapbet.evidence.log_signing import LogSigner
from yapbet.freeze import flags as freeze
from yapbet.ledger import grants
from yapbet.ledger.contracts import GrantRefusalReason, GrantStatus
from yapbet.platform import limits
from yapbet.transfers import notices

MAX_OWNED = 5  # REQ-C1
MAX_UNEXPIRED_INVITATIONS = 50  # SEC-I2
INVITER_MIN_AGE = timedelta(days=7)  # SEC-GR3
COMMUNITY_MIN_AGE = timedelta(hours=24)  # SEC-GR3
DEFAULT_POLICY: dict[str, Any] = {
    "min_stake": 10_000,
    "stake_cap": 25_000_000,
    "dispute_window_s": 48 * 3600,
    "resolver_may_predict": False,
    "subject_may_predict": False,
    "default_visibility": "OPEN",
    "members_may_invite": False,
    "challenges_enabled": True,
    "member_markets_allowed": True,
}
TEMPORARY_REFUSALS = frozenset(
    {GrantRefusalReason.PAUSED, GrantRefusalReason.DAILY_CAP, GrantRefusalReason.BUDGET_EXHAUSTED}
)
_CODE_RE = re.compile(r"^[A-Z2-7]{26}$")


# --- errors (additive, contracts §2.4) ----------------------------------------------------------------------------


class OwnedCommunityLimit(DomainError):  # noqa: N818 - named after its API code
    code = "OWNED_COMMUNITY_LIMIT"
    http_status = 422


class CommunityClosed(DomainError):  # noqa: N818 - named after its API code
    code = "COMMUNITY_CLOSED"


class PolicyDisallows(DomainError):  # noqa: N818 - named after its API code
    code = "POLICY_DISALLOWS"
    http_status = 422


class InvitationUnavailable(DomainError):  # noqa: N818 - named after its API code
    """params.reason: EXPIRED, REVOKED, USED_UP, COMMUNITY_CLOSED."""

    code = "INVITATION_UNAVAILABLE"
    http_status = 410


class AlreadyMember(DomainError):  # noqa: N818 - named after its API code
    code = "ALREADY_MEMBER"


class RemovedFromCommunity(DomainError):  # noqa: N818 - named after its API code
    code = "REMOVED_FROM_COMMUNITY"
    http_status = 403


class TermsChanged(DomainError):  # noqa: N818 - named after its API code
    code = "TERMS_CHANGED"


class VersionConflict(DomainError):  # noqa: N818 - named after its API code
    """api.md OC-2: a stale ``If-Match`` (``params.current_version``)."""

    code = "VERSION_CONFLICT"
    http_status = 412


class OwnerMustTransfer(DomainError):  # noqa: N818 - named after its API code
    code = "OWNER_MUST_TRANSFER"


class AccountClosing(DomainError):  # noqa: N818 - named after its API code
    """api.md §2: a ``CLOSING`` account may not start new participation (``params.phase = CLOSING``)."""

    code = "ACCOUNT_DELETION_PENDING"
    http_status = 403


# --- helpers ------------------------------------------------------------------------------------------------------


def ts(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


member_id = ids.member_id_of
avatar_hue = ids.avatar_hue_of


def code_hash(code: str) -> bytes:
    """SEC-I1: invitations are stored only as ``SHA-256(code)`` of the canonical upper-case code."""
    return hashlib.sha256(code.upper().encode("ascii")).digest()


def valid_code(code: str) -> bool:
    return bool(_CODE_RE.fullmatch(code.upper()))


def house_rules_list(text: str) -> list[str]:
    if not text:
        return []
    try:
        value = json.loads(text)
    except ValueError:
        return [text[:300]]
    return [str(x) for x in value] if isinstance(value, list) else [str(value)[:300]]


def duration(seconds: int) -> str:
    """Days and hours only (api.md TM-3)."""
    hours = seconds // 3600
    return f"PT{hours}H"


def _cmid_of(tx: Tx, k_member: bytes | None, community_id: UUID, user_id: UUID) -> str:
    row = tx.execute(
        "SELECT cmid FROM membership_cmid WHERE community_id = %s AND user_id = %s AND key_version = %s",
        (community_id, user_id, ids.KEY_VERSION),
    ).fetchone()
    return str(row[0]) if row is not None else ids.cmid(k_member, community_id, user_id)


cmid_of = _cmid_of  # public name for the other communities modules


def _store_cmid(tx: Tx, k_member: bytes | None, community_id: UUID, user_id: UUID) -> str:
    cmid = ids.cmid(k_member, community_id, user_id)
    tx.execute(
        """INSERT INTO membership_cmid (community_id, user_id, key_version, cmid, created_at)
           VALUES (%s, %s, %s, %s, yb_now()) ON CONFLICT DO NOTHING""",
        (community_id, user_id, ids.KEY_VERSION, cmid),
    )
    return cmid


def active_role(db: Any, community_id: UUID, user_id: UUID) -> str:
    """The caller's role in a community they are an ``ACTIVE`` member of; :class:`NotFound` otherwise (SEC-P3)."""
    row = db.execute(
        "SELECT role FROM membership WHERE community_id = %s AND user_id = %s AND status = 'ACTIVE'",
        (community_id, user_id),
    ).fetchone()
    if row is None:
        raise NotFound("no such community")
    return str(row[0])


def require_not_closing(db: Any, user_id: UUID) -> None:
    """api.md §2: an account in deletion ``CLOSING`` may not start new participation (``ACCOUNT_DELETION_PENDING``,
    ``phase = CLOSING``). Account deletion is not in the slice; the check keeps the rule where it applies."""
    row = db.execute(
        "SELECT 1 FROM deletion_request WHERE user_id = %s AND cancelled_at IS NULL", (user_id,)
    ).fetchone()
    if row is not None:
        raise AccountClosing("account deletion is in progress", params={"phase": "CLOSING"})


# --- views --------------------------------------------------------------------------------------------------------


def _policy_view(db: Any, community_id: UUID, version: int) -> dict[str, Any]:
    p = db.execute(
        """SELECT version, min_stake, stake_cap, dispute_window_s, resolver_may_predict, subject_may_predict,
                  default_visibility, members_may_invite, challenges_enabled, member_markets_allowed
             FROM community_policy WHERE community_id = %s AND version = %s""",
        (community_id, version),
    ).fetchone()
    if p is None:
        raise InvalidState("the community has no policy")
    return {
        "version": int(p[0]),
        "min_stake": str(p[1]),
        "stake_cap": str(p[2]),
        "dispute_window": duration(int(p[3])),
        "resolver_may_predict": bool(p[4]),
        "subject_may_predict": bool(p[5]),
        "default_visibility": str(p[6]),
        "members_may_invite": bool(p[7]),
        "challenges_enabled": bool(p[8]),
        "member_markets_allowed": bool(p[9]),
    }


def view(db: Any, k_member: bytes | None, community_id: UUID, user_id: UUID) -> dict[str, Any]:
    """OpenAPI ``Community`` for an ``ACTIVE`` member (:class:`NotFound` for anyone else)."""
    row = db.execute(
        """SELECT c.id, c.name, c.description, c.house_rules, c.language, c.created_at, c.closed_at, c.version,
                  c.current_policy_version, m.role, m.status, m.joined_at,
                  (SELECT count(*) FROM membership a WHERE a.community_id = c.id AND a.status = 'ACTIVE'),
                  c.house_rules_version, c.closed_at + interval '12 months'
             FROM community c JOIN membership m ON m.community_id = c.id AND m.user_id = %s AND m.status = 'ACTIVE'
            WHERE c.id = %s""",
        (user_id, community_id),
    ).fetchone()
    if row is None:
        raise NotFound("no such community")
    cmid = _cmid_of(db, k_member, community_id, user_id)
    return {
        "community_id": str(row[0]),
        "name": row[1],
        "description": row[2],
        "house_rules": house_rules_list(row[3]),
        "house_rules_version": int(row[13]),
        "locale": row[4],
        "status": "ACTIVE" if row[6] is None else "CLOSED",
        "created_at": ts(row[5]),
        "closed_at": None if row[6] is None else ts(row[6]),
        "read_only_until": None if row[14] is None else ts(row[14]),  # PRV-CC2: 12 months read-only (D9)
        "version": int(row[7]),
        "policy": _policy_view(db, community_id, int(row[8])),
        "active_member_count": int(row[12]),
        "my_membership": {
            "member_id": str(member_id(cmid)),
            "role": row[9],
            "status": row[10],
            "joined_at": ts(row[11]),
        },
    }


def list_mine(db: Any, k_member: bytes | None, user_id: UUID, *, include_closed: bool, limit: int,
              after: list[str] | None) -> tuple[list[dict[str, Any]], list[str] | None]:  # fmt: skip
    """``listMyCommunities``: the caller's ``ACTIVE`` memberships, oldest join first; ``(page, next position)``."""
    a_time, a_id = (after[0], after[1]) if after else ("-infinity", "00000000-0000-0000-0000-000000000000")
    rows = db.execute(
        """SELECT c.id, m.joined_at FROM membership m JOIN community c ON c.id = m.community_id
            WHERE m.user_id = %s AND m.status = 'ACTIVE' AND (%s OR c.closed_at IS NULL)
              AND (m.joined_at, c.id) > (%s::timestamptz, %s::uuid)
            ORDER BY m.joined_at, c.id LIMIT %s""",
        (user_id, include_closed, a_time, a_id, limit + 1),
    ).fetchall()
    page = [view(db, k_member, UUID(str(r[0])), user_id) for r in rows[:limit]]
    nxt = [rows[limit - 1][1].isoformat(), str(rows[limit - 1][0])] if len(rows) > limit else None
    return page, nxt


def members(db: Any, k_member: bytes | None, community_id: UUID, user_id: UUID, *, status: str, limit: int,
            after: list[str] | None) -> tuple[list[dict[str, Any]], list[str] | None]:  # fmt: skip
    """``listMembers`` (by join time). ``ALL`` (members who left or were removed) is for owners and admins; others
    get ``ACTIVE`` (OpenAPI)."""
    role = active_role(db, community_id, user_id)
    everyone = status == "ALL" and role in ("OWNER", "ADMIN")
    a_time, a_user = (after[0], after[1]) if after else ("-infinity", "00000000-0000-0000-0000-000000000000")
    rows = db.execute(
        """SELECT m.user_id, m.role, m.status, m.joined_at, m.left_at, u.display_name
             FROM membership m JOIN app_user u ON u.id = m.user_id
            WHERE m.community_id = %s AND (%s OR m.status = 'ACTIVE')
              AND (m.joined_at, m.user_id) > (%s::timestamptz, %s::uuid)
            ORDER BY m.joined_at, m.user_id LIMIT %s""",
        (community_id, everyone, a_time, a_user, limit + 1),
    ).fetchall()
    out = []
    for r in rows[:limit]:
        uid = UUID(str(r[0]))
        cmid = _cmid_of(db, k_member, community_id, uid)
        out.append(
            {
                "member": {
                    "member_id": str(member_id(cmid)),
                    "cmid": cmid,
                    "display_name": r[5] if r[5] is not None else "Deleted member",
                    "avatar_hue": avatar_hue(cmid),
                    "status": r[2],
                    "is_me": uid == user_id,
                },
                "role": r[1],
                "joined_at": ts(r[3]),
                "left_at": None if r[4] is None else ts(r[4]),
            }
        )
    nxt = [rows[limit - 1][3].isoformat(), str(rows[limit - 1][0])] if len(rows) > limit else None
    return out, nxt


# --- create ---------------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class LogContext:
    """What community writes need besides the transaction: the application log-signing key (never a YapChain key),
    ``k_member`` (``cmid``, ``account``, the grant e-mail key), the operator id and the configured rate limits
    (auth §6.2, SEC-RL3; ``app.state.rate_limits`` in the API)."""

    signer: LogSigner
    k_member: bytes | None
    operator_id: str
    rate_limits: limits.RateLimits = limits.DEFAULTS


def policy_record(community_id: UUID, policy: dict[str, Any], effective_at: datetime,
                  version: int = 1) -> dict[str, Any]:  # fmt: skip
    """The ``yapbet.policy/1`` record of a policy version (canonical formats §5.10)."""
    return build_record(
        "yapbet.policy/1",
        community_id=str(community_id),
        policy_version=str(version),
        min_stake=str(policy["min_stake"]),
        stake_cap=str(policy["stake_cap"]),
        dispute_window_seconds=str(policy["dispute_window_s"]),
        resolver_may_predict=bool(policy["resolver_may_predict"]),
        subject_may_predict=bool(policy["subject_may_predict"]),
        default_visibility=str(policy["default_visibility"]),
        members_may_invite=bool(policy["members_may_invite"]),
        challenges_enabled=bool(policy["challenges_enabled"]),
        member_markets_allowed=bool(policy["member_markets_allowed"]),
        effective_at=ts(effective_at),
    )


def create(tx: Tx, ctx: LogContext, *, user_id: UUID, name: str, description: str, house_rules: list[str],
           locale: str, policy: dict[str, Any]) -> dict[str, Any]:  # fmt: skip
    """``createCommunity``: the community, policy v1, the owner's membership and ``cmid``, the log entries
    ``COMMUNITY_CREATED`` (index 0) and ``MEMBER_JOINED`` (owner), the audit event; at most 5 owned (REQ-C1), at most
    3 per day (auth §6.2)."""
    require_not_closing(tx, user_id)
    limits.consume(tx, [ctx.rate_limits.limit("community_create.user_day", f"community_create:user:{user_id}")])
    # serialise the creations of one user so the owned-community count cannot be raced past the limit
    tx.lock(LockLevel.RATE_COUNTER, "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
            (f"yapbet:owned-communities:{user_id}",), key=f"owned:{user_id}")  # fmt: skip
    owned = tx.execute(
        """SELECT count(*) FROM membership m JOIN community c ON c.id = m.community_id
            WHERE m.user_id = %s AND m.role = 'OWNER' AND c.closed_at IS NULL""",
        (user_id,),
    ).fetchone()
    assert owned is not None
    if int(owned[0]) >= MAX_OWNED:
        raise OwnedCommunityLimit("at most 5 owned communities", params={})
    merged = {**DEFAULT_POLICY, **policy}
    cid = uuid7()
    tx.mark(LockLevel.COMMUNITY, f"community:{cid}")
    now: datetime = tx.now()
    tx.execute(
        """INSERT INTO community (id, name, description, house_rules, language, created_by_user_id, created_at)
           VALUES (%s, %s, %s, %s, %s, %s, %s)""",
        (cid, name, description, json.dumps(house_rules, ensure_ascii=False), locale, user_id, now),
    )
    insert_policy(tx, cid, 1, merged, user_id=user_id, now=now)
    tx.mark(LockLevel.MEMBERSHIP, str(user_id))
    tx.execute(
        """INSERT INTO membership (community_id, user_id, role, status, joined_at)
           VALUES (%s, %s, 'OWNER', 'ACTIVE', %s)""",
        (cid, user_id, now),
    )
    cmid = _store_cmid(tx, ctx.k_member, cid, user_id)
    log.append(tx, ctx.signer, community_id=cid, entry_type="COMMUNITY_CREATED", source_id=cid,
               payload=build_payload("COMMUNITY_CREATED", owner=cmid, operator_id=ctx.operator_id,
                                     key_id=ctx.signer.key_id, policy=policy_record(cid, merged, now)))  # fmt: skip
    log.append(tx, ctx.signer, community_id=cid, entry_type="MEMBER_JOINED", source_id=uuid7(),
               payload=build_payload("MEMBER_JOINED", member=cmid, role="OWNER", invitation_id=None))  # fmt: skip
    audit.append(tx, actor_kind="USER", actor_id=user_id, action="COMMUNITY_CREATED", target_type="community",
                 target_id=cid, community_id=cid)  # fmt: skip
    return view(tx, ctx.k_member, cid, user_id)


def insert_policy(tx: Tx, community_id: UUID, version: int, policy: dict[str, Any], *, user_id: UUID | None,
                  now: datetime) -> None:  # fmt: skip
    """One ``community_policy`` row (a fact: a change is a new version, REQ-C7)."""
    tx.execute(
        """INSERT INTO community_policy (community_id, version, min_stake, stake_cap, dispute_window_s,
                  resolver_may_predict, subject_may_predict, default_visibility, members_may_invite, challenges_enabled,
                  member_markets_allowed, created_by_user_id, created_at)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
        (community_id, version, policy["min_stake"], policy["stake_cap"], policy["dispute_window_s"],
         policy["resolver_may_predict"], policy["subject_may_predict"], policy["default_visibility"],
         policy["members_may_invite"], policy["challenges_enabled"], policy["member_markets_allowed"], user_id, now),
    )  # fmt: skip


def policy_values(db: Any, community_id: UUID, version: int) -> dict[str, Any]:
    """The stored values of a policy version (the keys of :data:`DEFAULT_POLICY`)."""
    p = db.execute(
        """SELECT min_stake, stake_cap, dispute_window_s, resolver_may_predict, subject_may_predict, default_visibility,
                  members_may_invite, challenges_enabled, member_markets_allowed
             FROM community_policy WHERE community_id = %s AND version = %s""",
        (community_id, version),
    ).fetchone()
    if p is None:
        raise InvalidState("the community has no policy")
    return {
        "min_stake": int(p[0]),
        "stake_cap": int(p[1]),
        "dispute_window_s": int(p[2]),
        "resolver_may_predict": bool(p[3]),
        "subject_may_predict": bool(p[4]),
        "default_visibility": str(p[5]),
        "members_may_invite": bool(p[6]),
        "challenges_enabled": bool(p[7]),
        "member_markets_allowed": bool(p[8]),
    }


# --- the community lock (state machines §8.1 step 1; D60) ---------------------------------------------------------


@dataclass(frozen=True, slots=True)
class LockedCommunity:
    id: UUID
    name: str
    created_at: datetime
    closed_at: datetime | None
    version: int
    policy_version: int
    house_rules_version: int

    @property
    def closed(self) -> bool:
        return self.closed_at is not None


def lock_community(tx: Tx, community_id: UUID) -> LockedCommunity:
    """Step 1 of the lock order for policy, role, membership and invitation changes and joins: the community row
    ``FOR UPDATE`` (state machines §8.1). Closure takes the same lock, so it serialises with every one of them; market
    and challenge creation take it ``FOR SHARE`` (``resolution.common.lock_community``) — either way a creation that
    waits for a closure sees ``closed_at`` and is refused, and a closure that waits for a creation sees the new item
    (D60)."""
    row = tx.lock(
        LockLevel.COMMUNITY,
        """SELECT id, name, created_at, closed_at, version, current_policy_version, house_rules_version
             FROM community WHERE id = %s FOR UPDATE""",
        (community_id,),
        key=f"community:{community_id}",
    ).fetchone()
    if row is None:
        raise NotFound("no such community")
    return LockedCommunity(UUID(str(row[0])), str(row[1]), row[2], row[3], int(row[4]), int(row[5]), int(row[6]))


def check_version(community: LockedCommunity, expected: int | None) -> None:
    """api.md OC-2: under the community lock, a stale ``If-Match`` → ``412 VERSION_CONFLICT``."""
    if expected is not None and expected != community.version:
        raise VersionConflict("the community changed", params={"current_version": community.version})


def bump_version(tx: Tx, community_id: UUID) -> int:
    """api.md OC-1: one increment per changing request."""
    row = tx.execute(
        "UPDATE community SET version = version + 1 WHERE id = %s RETURNING version", (community_id,)
    ).fetchone()
    assert row is not None
    return int(row[0])


# --- members (MemberRef, Member) ----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class MemberRow:
    user_id: UUID
    cmid: str
    role: str
    status: str
    joined_at: datetime
    left_at: datetime | None


def find_member(db: Any, k_member: bytes | None, community_id: UUID, wanted: UUID) -> MemberRow | None:
    """The membership (any status) whose community-scoped ``member_id`` is ``wanted``; ``None`` if there is none in
    this community (a member id of another community names nothing here, T-SEC-21)."""
    rows = db.execute(
        """SELECT m.user_id, m.role, m.status, m.joined_at, m.left_at, c.cmid
             FROM membership m
             LEFT JOIN membership_cmid c ON c.community_id = m.community_id AND c.user_id = m.user_id
                                        AND c.key_version = %s
            WHERE m.community_id = %s""",
        (ids.KEY_VERSION, community_id),
    ).fetchall()
    for r in rows:
        uid = UUID(str(r[0]))
        cmid = str(r[5]) if r[5] is not None else ids.cmid(k_member, community_id, uid)
        if member_id(cmid) == wanted:
            return MemberRow(uid, cmid, str(r[1]), str(r[2]), r[3], r[4])
    return None


def member_row(db: Any, k_member: bytes | None, community_id: UUID, user_id: UUID) -> MemberRow | None:
    r = db.execute(
        "SELECT role, status, joined_at, left_at FROM membership WHERE community_id = %s AND user_id = %s",
        (community_id, user_id),
    ).fetchone()
    if r is None:
        return None
    return MemberRow(user_id, _cmid_of(db, k_member, community_id, user_id), str(r[0]), str(r[1]), r[2], r[3])


def member_ref(db: Any, row: MemberRow, viewer: UUID | None) -> dict[str, Any]:
    """OpenAPI ``MemberRef`` (no user id, no address)."""
    name = db.execute("SELECT display_name FROM app_user WHERE id = %s", (row.user_id,)).fetchone()
    return {
        "member_id": str(member_id(row.cmid)),
        "cmid": row.cmid,
        "display_name": name[0] if name is not None and name[0] is not None else "Deleted member",
        "avatar_hue": avatar_hue(row.cmid),
        "status": row.status,
        "is_me": row.user_id == viewer,
    }


def member_view(db: Any, k_member: bytes | None, community_id: UUID, user_id: UUID, viewer: UUID | None,
                ) -> dict[str, Any]:  # fmt: skip
    """OpenAPI ``Member`` of ``user_id`` as the database holds it now."""
    row = member_row(db, k_member, community_id, user_id)
    assert row is not None
    return {
        "member": member_ref(db, row, viewer),
        "role": row.role,
        "joined_at": ts(row.joined_at),
        "left_at": None if row.left_at is None else ts(row.left_at),
    }


# --- invitations ----------------------------------------------------------------------------------------------------


def _invitation_status(expires_at: datetime, max_uses: int, uses: int, revoked_at: datetime | None,
                       now: datetime) -> str:  # fmt: skip
    if revoked_at is not None:
        return "REVOKED"
    if uses >= max_uses:
        return "USED_UP"
    return "EXPIRED" if expires_at <= now else "ACTIVE"


def create_invitation(tx: Tx, ctx: LogContext, *, community_id: UUID, user_id: UUID, expires_in_s: int,
                      max_uses: int) -> dict[str, Any]:  # fmt: skip
    """``createInvitation`` (SEC-I1, SEC-I2, SEC-I7; auth §7.2 row 5): owners and admins, members only while the
    policy has ``members_may_invite`` (c2); 20 per creator and community per day (auth §6.2); the code is returned once
    and stored only as its SHA-256."""
    require_not_closing(tx, user_id)
    key = f"invitation_create:user:{user_id}:community:{community_id}"
    limits.consume(tx, [ctx.rate_limits.limit("invitation_create.user_community_day", key)])
    community = lock_community(tx, community_id)
    role = active_role(tx, community_id, user_id)
    if role == "MEMBER" and not policy_values(tx, community_id, community.policy_version)["members_may_invite"]:
        raise Forbidden("members may not invite in this community")
    if community.closed:
        raise CommunityClosed("the community is closed")
    live = tx.execute(
        """SELECT count(*) FROM invitation WHERE community_id = %s AND revoked_at IS NULL AND uses < max_uses
              AND expires_at > yb_now()""",
        (community_id,),
    ).fetchone()
    assert live is not None
    if int(live[0]) >= MAX_UNEXPIRED_INVITATIONS:
        raise PolicyDisallows("at most 50 unexpired invitations per community")
    code = base64.b32encode(secrets.token_bytes(16)).decode("ascii").rstrip("=")
    assert _CODE_RE.fullmatch(code)
    iid = uuid7()
    row = tx.execute(
        """INSERT INTO invitation (id, community_id, code_hash, created_by_user_id, created_at, expires_at, max_uses)
           SELECT %s, %s, %s, %s, n, n + make_interval(secs => %s), %s FROM (SELECT yb_now() AS n) AS now
           RETURNING created_at, expires_at""",
        (iid, community_id, code_hash(code), user_id, expires_in_s, max_uses),
    ).fetchone()
    assert row is not None
    cmid = _cmid_of(tx, ctx.k_member, community_id, user_id)
    log.append(tx, ctx.signer, community_id=community_id, entry_type="INVITATION_CREATED", source_id=iid,
               payload=build_payload("INVITATION_CREATED", invitation_id=str(iid), created_by=cmid,
                                     expires_at=ts(row[1]), max_uses=str(max_uses)))  # fmt: skip
    audit.append(tx, actor_kind="USER", actor_id=user_id, action="INVITATION_CREATED", target_type="invitation",
                 target_id=iid, community_id=community_id)  # fmt: skip
    creator = member_row(tx, ctx.k_member, community_id, user_id)
    assert creator is not None
    return {
        "invitation": {
            "invitation_id": str(iid),
            "created_at": ts(row[0]),
            "created_by": member_ref(tx, creator, user_id),
            "expires_at": ts(row[1]),
            "max_uses": max_uses,
            "uses": 0,
            "status": "ACTIVE",
        },
        "code": code,
    }


def invitation_exists(db: Any, code: str) -> bool:
    return db.execute("SELECT 1 FROM invitation WHERE code_hash = %s", (code_hash(code),)).fetchone() is not None


def _unavailable(reason: str) -> InvitationUnavailable:
    return InvitationUnavailable("the invitation can no longer be used", params={"reason": reason})


def preview(db: Any, code: str, viewer: UUID | None) -> dict[str, Any]:
    """``getInvitationPreview`` (SEC-I3, SEC-I4): only the community name, description, house rules, language, active
    member count, expiry and the inviter's display name — no YAP, grants, markets, members or log."""
    row = db.execute(
        """SELECT i.community_id, i.expires_at, i.max_uses, i.uses, i.revoked_at, c.name, c.description, c.house_rules,
                  c.language, c.closed_at, u.display_name, yb_now(),
                  (SELECT count(*) FROM membership a WHERE a.community_id = c.id AND a.status = 'ACTIVE'),
                  c.house_rules_version
             FROM invitation i JOIN community c ON c.id = i.community_id
             LEFT JOIN app_user u ON u.id = i.created_by_user_id
            WHERE i.code_hash = %s""",
        (code_hash(code),),
    ).fetchone()
    if row is None:
        raise NotFound("no such invitation")
    if row[9] is not None:
        raise _unavailable("COMMUNITY_CLOSED")
    status = _invitation_status(row[1], int(row[2]), int(row[3]), row[4], row[11])
    if status != "ACTIVE":
        raise _unavailable(status)
    out: dict[str, Any] = {
        "community_name": row[5],
        "description": row[6],
        "house_rules": house_rules_list(row[7]),
        "house_rules_version": int(row[13]),
        "active_member_count": int(row[12]),
        "locale": row[8],
        "expires_at": ts(row[1]),
    }
    if row[10] is not None:
        out["invited_by"] = row[10]
    if viewer is not None:
        member = db.execute(
            "SELECT 1 FROM membership WHERE community_id = %s AND user_id = %s AND status = 'ACTIVE'",
            (row[0], viewer),
        ).fetchone()
        out["already_member"] = member is not None
    return out


# --- joining and the welcome grant ----------------------------------------------------------------------------------


def grant_view(db: Any, user_id: UUID) -> dict[str, Any] | None:
    """OpenAPI ``WelcomeGrant`` of the caller's grant row (``None`` without one)."""
    row = db.execute(
        "SELECT status, amount, t, refusal_reason FROM welcome_grant WHERE user_id = %s", (user_id,)
    ).fetchone()
    if row is None:
        return None
    reason = None if row[3] is None else GrantRefusalReason(row[3])
    return {
        "status": row[0],
        "amount": str(row[1]),
        "decided_at": ts(row[2]),
        "refusal_reason": None if reason is None else reason.value,
        "claimable": row[0] == GrantStatus.REFUSED.value and reason in TEMPORARY_REFUSALS,
    }


def gr3_reason(db: Any, *, inviter_user_id: UUID, community_id: UUID, at: datetime) -> str | None:
    """SEC-GR3 grant eligibility of the first invitation join at time ``at`` (owner decision G-3, 2026-12-02): it is
    **temporary** — no terminal decision is made while it is unmet, and the grant stays claimable once it clears.

    Machine-readable reasons (``WelcomeGrant.refusal_reason`` / ``GRANT_UNAVAILABLE params.reason``):

    ========================  ===================================================================================
    ``COMMUNITY_TOO_NEW``     the community of the first join is younger than 24 h (its creation time is visible
                              to every member)
    ``NOT_YET_ELIGIBLE``      the inviter's account is younger than 7 days **or** the inviter is suspended — one
                              neutral reason, so a suspension (a private moderation fact) is never revealed to the
                              invitee
    ========================  ===================================================================================

    ``None`` when the conditions are met."""
    row = db.execute(
        """SELECT c.created_at > %s::timestamptz - %s,
                  u.status = 'SUSPENDED' OR u.created_at > %s::timestamptz - %s
             FROM app_user u, community c WHERE u.id = %s AND c.id = %s""",
        (at, COMMUNITY_MIN_AGE, at, INVITER_MIN_AGE, inviter_user_id, community_id),
    ).fetchone()
    if row is None:
        return "NOT_YET_ELIGIBLE"
    if row[0]:
        return "COMMUNITY_TOO_NEW"
    return "NOT_YET_ELIGIBLE" if row[1] else None


def gr3_blocks(db: Any, *, inviter_user_id: UUID, community_id: UUID, at: datetime) -> bool:
    return gr3_reason(db, inviter_user_id=inviter_user_id, community_id=community_id, at=at) is not None


def _identifiers(db: Any, k_member: bytes | None, user_id: UUID) -> list[bytes]:
    """The account's grant e-mail identifiers (D75): its PROVISIONAL ones (addresses it used before a credit) and the
    hash of its current address (``identity.emails.normalize`` form), ascending and de-duplicated."""
    hashes = set(grant_email.provisional_hashes(db, user_id))
    row = db.execute("SELECT email FROM app_user WHERE id = %s", (user_id,)).fetchone()
    if row is not None and row[0] is not None:
        hashes.add(ids.grant_email_hash(k_member, str(row[0])))
    return sorted(hashes)


def email_excluded(db: Any, k_member: bytes | None, user_id: UUID) -> bool:
    """SEC-GR1 as amended by D75 (first successful issuance wins), **read-only**: one of the account's identifiers
    (provisional or current, :func:`_identifiers`) is GRANTED to **another** account. A provisional identifier never
    excludes anyone (a temporary refusal is never an issuance). Used for display (``grant_status``); a decision locks
    first (:func:`lock_grant_identifiers`)."""
    return bool(grant_email.granted_to_others(db, user_id, _identifiers(db, k_member, user_id)))


def lock_grant_identifiers(tx: Tx, k_member: bytes | None, user_id: UUID) -> tuple[list[bytes], bool]:
    """D75 crediting order, step 1–2 (M1.6 contracts §5.6): lock every identifier of the account
    (``evidence.grant_email.lock``: advisory locks in ascending hash order at ``LockLevel.GRANT_EMAIL``, after the
    memberships, before the ledger accounts), re-read them under the locks and report whether one is GRANTED to
    another account. An address change commits only under the locks of its old and new hashes
    (``identity.address``), so after the locks the re-read set is final — unless a change committed between the first
    read and the locks; then the request is answered ``503`` (``TransientError``: nothing committed, retry) rather
    than taking a lock out of order. Returns ``(identifiers, granted_elsewhere)``."""
    wanted = _identifiers(tx, k_member, user_id)
    locked = grant_email.lock(tx, wanted)
    again = _identifiers(tx, k_member, user_id)
    if not set(again) <= set(locked):
        raise TransientError("the account's address changed during the grant decision; retry")
    return locked, bool(grant_email.granted_to_others(tx, user_id, locked))


def record_credited_identifiers(tx: Tx, user_id: UUID, identifiers: list[bytes]) -> None:
    """D75 step 4: in the crediting transaction, every identifier of the account becomes GRANTED to it (the primary
    key of ``grant_email_exclusion`` is the database uniqueness: a competing credit that slipped past the locks fails
    as a whole, ``GrantedElsewhereError``). Its provisional rows stay (inert) until retention deletes them."""
    for h in identifiers:
        grant_email.record_granted(tx, user_id, h)


def _not_eligible_view(tx: Tx) -> dict[str, Any]:
    policy = grants.current_policy(tx)
    return {
        "status": GrantStatus.REFUSED.value,
        "amount": str(policy.grant_amount if policy is not None else grants.DEFAULT_GRANT_AMOUNT),
        "decided_at": ts(tx.now()),
        "refusal_reason": "NOT_ELIGIBLE",
        "claimable": False,
    }


def _pending_view(tx: Tx, reason: str, *, claimable: bool) -> dict[str, Any]:
    """A first join without a recorded decision (no ``welcome_grant`` row): reported as a temporary refusal."""
    policy = grants.current_policy(tx)
    return {
        "status": GrantStatus.REFUSED.value,
        "amount": str(policy.grant_amount if policy is not None else grants.DEFAULT_GRANT_AMOUNT),
        "decided_at": ts(tx.now()),
        "refusal_reason": reason,
        "claimable": claimable,
    }


@dataclass(frozen=True, slots=True)
class GrantDecision:
    """The grant answer of a join and the audit event to append once the transaction's log entries are written (the
    audit chain is the last domain lock, state machines §8.1 5a)."""

    view: dict[str, Any] | None
    audit: dict[str, Any] | None = None


def _record_outcome(tx: Tx, ctx: LogContext, *, user_id: UUID, outcome: grants.GrantOutcome,
                    via: str) -> dict[str, Any] | None:  # fmt: skip
    """For a decision made now (``changed``): the signed grant receipt of a credit (canonical formats §5.11, inside
    the crediting transaction, M1.5 contracts §5.3) and the audit event of the decision (SEC-AL2, F5)."""
    if not outcome.changed:
        return None
    if outcome.status is GrantStatus.CREDITED:
        amount = tx.execute("SELECT amount FROM welcome_grant WHERE id = %s", (outcome.grant_id,)).fetchone()
        assert amount is not None
        mode = deployment.read(tx)
        if mode is None or mode.mode is not deployment.Mode.STANDALONE:
            # STANDALONE issues no account receipts (the signed grant receipt needs a chain id; D120, contract §2):
            # the grant stays in the ledger, the history, the audit chain and the notice below
            account_receipts.issue(
                tx, ctx.signer, k_member=ctx.k_member, operator_id=ctx.operator_id, user_id=user_id,
                receipt_type="GRANT", source_id=outcome.grant_id,
                fields={"grant_id": str(outcome.grant_id), "kind": "WELCOME", "amount": str(int(amount[0]))},
            )  # fmt: skip
        # the member's notice (stream C's ``grant_credited`` template; M1.5 integration CR-B2), once per grant
        notices.notify(tx, user_id, "grant_credited",
                       {"grant_id": str(outcome.grant_id), "amount": str(int(amount[0])),
                        "amount_display": notices.yap(int(amount[0]))},
                       dedupe_key=f"grant:{outcome.grant_id}:credited")  # fmt: skip
        return {"actor_kind": "USER", "actor_id": user_id, "action": "WELCOME_GRANT_CREDITED",
                "target_type": "welcome_grant", "target_id": outcome.grant_id, "details": {"via": via}}  # fmt: skip
    reason = outcome.refusal_reason.value if outcome.refusal_reason is not None else "NOT_ELIGIBLE"
    return {"actor_kind": "USER", "actor_id": user_id, "action": "WELCOME_GRANT_REFUSED",
            "target_type": "welcome_grant", "target_id": outcome.grant_id,
            "details": {"via": via, "reason": reason}}  # fmt: skip


def decide_grant_at_join(tx: Tx, ctx: LogContext, *, user_id: UUID, invitation_id: UUID, inviter_user_id: UUID,
                         community_id: UUID, at: datetime) -> GrantDecision:  # fmt: skip
    """The welcome-grant decision of the caller's first invitation join (SEC-GR1, state machines §11.4, D56, D57).

    * the caller's address is in ``grant_email_exclusion`` (SEC-GR1) → reported ``REFUSED``/``NOT_ELIGIBLE``
      (final), nothing written;
    * SEC-GR3 unmet (owner decision G-3) → no terminal decision and nothing written: reported ``REFUSED`` with the
      temporary reason of :func:`gr3_reason`, claimable later from the first join's attribution (:func:`first_join`).
    * ``exposure_frozen`` → reported ``REFUSED``/``PAUSED`` (claimable); ``ledger.grants.claim_welcome_grant`` raises
      ``RESERVE_FROZEN`` instead of recording the refusal, so no row is written here (local adapter until the change
      request "record a PAUSED refusal at join while exposure is frozen" is applied); ``claimWelcomeGrant`` decides
      later from the first invitation join (:func:`first_join`).
    * no grant policy published → reported ``REFUSED``/``PAUSED`` the same way.
    * otherwise ``claim_welcome_grant`` decides and records ``CREDITED`` (with the grant receipt) or ``REFUSED`` with
      its reason; the decision's audit event is returned for the caller to append last.
    """
    identifiers, excluded = lock_grant_identifiers(tx, ctx.k_member, user_id)
    if excluded:
        return GrantDecision(_not_eligible_view(tx))
    reason = gr3_reason(tx, inviter_user_id=inviter_user_id, community_id=community_id, at=at)
    if reason is not None:
        return GrantDecision(_pending_view(tx, reason, claimable=False))
    try:
        freeze.check(tx, freeze.Operation.GRANT)
    except Frozen:
        return GrantDecision(_pending_view(tx, "PAUSED", claimable=True))
    try:
        outcome = grants.claim_welcome_grant(tx, user_id=user_id, invitation_id=invitation_id,
                                             inviter_user_id=inviter_user_id)  # fmt: skip
    except GrantUnavailable as exc:  # raised before any write: not eligible, or no policy published
        if exc.params.get("reason") == "PAUSED":
            return GrantDecision(_pending_view(tx, "PAUSED", claimable=True))
        return GrantDecision(_not_eligible_view(tx))
    if outcome.status is GrantStatus.CREDITED and outcome.changed:
        record_credited_identifiers(tx, user_id, identifiers)
    event = _record_outcome(tx, ctx, user_id=user_id, outcome=outcome, via="JOIN")
    return GrantDecision(grant_view(tx, user_id), event)


@dataclass(frozen=True, slots=True)
class FirstJoin:
    invitation_id: UUID
    inviter_user_id: UUID
    community_id: UUID
    used_at: datetime


def first_join(db: Any, user_id: UUID) -> FirstJoin | None:
    """The caller's first invitation join (the one that decides the welcome grant, SEC-GR1). Retention keeps exactly
    this ``invitation_use`` row and its ``invitation`` until the grant is credited or finally refused (DEC-7,
    :mod:`yapbet.communities.retention`)."""
    row = db.execute(
        """SELECT u.invitation_id, i.created_by_user_id, i.community_id, u.used_at
             FROM invitation_use u JOIN invitation i ON i.id = u.invitation_id
            WHERE u.user_id = %s ORDER BY u.used_at, u.invitation_id LIMIT 1""",
        (user_id,),
    ).fetchone()
    if row is None:
        return None
    return FirstJoin(UUID(str(row[0])), UUID(str(row[1])), UUID(str(row[2])), row[3])


def accept(tx: Tx, ctx: LogContext, *, code: str, user_id: UUID, house_rules_version: int) -> dict[str, Any]:
    """``acceptInvitation`` (SEC-I5, SEC-I6): joins are limited per user and per community (auth §6.2; the per-user
    counter row also serialises one user's joins, so "first join" is decided once); under the community lock re-check
    the invitation, the caller's membership, the closure (D60) and the house-rules echo; create (or reactivate) the
    membership and its ``cmid``; count the use; log ``MEMBER_JOINED``; at the caller's **first** invitation join decide
    the welcome grant in the same transaction."""
    require_not_closing(tx, user_id)
    inv = tx.execute(
        "SELECT id, community_id, created_by_user_id FROM invitation WHERE code_hash = %s", (code_hash(code),)
    ).fetchone()
    if inv is None:
        raise NotFound("no such invitation")
    iid, cid, inviter = UUID(str(inv[0])), UUID(str(inv[1])), UUID(str(inv[2]))
    limits.consume(tx, [ctx.rate_limits.limit("join.user_day", f"join:user:{user_id}"),
                        ctx.rate_limits.limit("join.community_day", f"join:community:{cid}")])  # fmt: skip
    community = lock_community(tx, cid)
    now: datetime = tx.now()
    state = tx.execute("SELECT expires_at, max_uses, uses, revoked_at FROM invitation WHERE id = %s", (iid,)).fetchone()
    assert state is not None
    tx.mark(LockLevel.MEMBERSHIP, str(user_id))
    current = tx.execute(
        "SELECT status FROM membership WHERE community_id = %s AND user_id = %s FOR UPDATE", (cid, user_id)
    ).fetchone()
    if current is not None and current[0] == "ACTIVE":
        raise AlreadyMember("already a member")
    if current is not None and current[0] == "REMOVED":
        raise RemovedFromCommunity("removed from this community")
    if community.closed:
        raise _unavailable("COMMUNITY_CLOSED")
    status = _invitation_status(state[0], int(state[1]), int(state[2]), state[3], now)
    if status != "ACTIVE":
        raise _unavailable(status)
    if house_rules_version != community.house_rules_version:
        raise TermsChanged("the house rules changed",
                           params={"current_house_rules_version": community.house_rules_version})  # fmt: skip
    first = tx.execute(
        """SELECT NOT EXISTS (SELECT 1 FROM invitation_use WHERE user_id = %s)
                  AND NOT EXISTS (SELECT 1 FROM welcome_grant WHERE user_id = %s)""",
        (user_id, user_id),
    ).fetchone()
    assert first is not None
    if current is None:
        tx.execute(
            """INSERT INTO membership (community_id, user_id, role, status, joined_at)
               VALUES (%s, %s, 'MEMBER', 'ACTIVE', %s)""",
            (cid, user_id, now),
        )
    else:  # LEFT → rejoin (SEC-I6); no YAP moves
        tx.execute(
            """UPDATE membership SET status = 'ACTIVE', role = 'MEMBER', left_at = NULL, ended_by_user_id = NULL
                WHERE community_id = %s AND user_id = %s""",
            (cid, user_id),
        )
    tx.execute("UPDATE invitation SET uses = uses + 1 WHERE id = %s", (iid,))
    tx.execute(
        "INSERT INTO invitation_use (invitation_id, user_id, used_at) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
        (iid, user_id, now),
    )
    cmid = _store_cmid(tx, ctx.k_member, cid, user_id)
    decision = GrantDecision(None)
    if first[0]:
        decision = decide_grant_at_join(tx, ctx, user_id=user_id, invitation_id=iid, inviter_user_id=inviter,
                                        community_id=cid, at=now)  # fmt: skip
    log.append(tx, ctx.signer, community_id=cid, entry_type="MEMBER_JOINED", source_id=uuid7(),
               payload=build_payload("MEMBER_JOINED", member=cmid, role="MEMBER", invitation_id=str(iid)))  # fmt: skip
    audit.append(tx, actor_kind="USER", actor_id=user_id, action="MEMBER_JOINED", target_type="invitation",
                 target_id=iid, community_id=cid)  # fmt: skip
    if decision.audit is not None:
        audit.append(tx, **decision.audit)
    return {"community": view(tx, ctx.k_member, cid, user_id), "welcome_grant": decision.view}


def grant_status(tx: Tx, user_id: UUID, *, k_member: bytes | None = None) -> dict[str, Any] | None:
    """``WalletOverview.welcome_grant``: the recorded decision, or — for a first join without one (SEC-GR3 unmet,
    exposure frozen or no policy at that time) — the pending state evaluated now; ``None`` without any
    invitation join. With ``k_member``, an excluded address (SEC-GR1) is reported ``NOT_ELIGIBLE``."""
    recorded = grant_view(tx, user_id)
    if recorded is not None:
        return recorded
    fj = first_join(tx, user_id)
    if fj is None:
        return None
    if k_member is not None and email_excluded(tx, k_member, user_id):
        return _not_eligible_view(tx)
    reason = gr3_reason(tx, inviter_user_id=fj.inviter_user_id, community_id=fj.community_id, at=tx.now())
    if reason is not None:
        return _pending_view(tx, reason, claimable=False)
    return _pending_view(tx, "PAUSED", claimable=True)


def claim_grant(tx: Tx, *, user_id: UUID, ctx: LogContext) -> dict[str, Any]:
    """``claimWelcomeGrant`` (D56, owner decision G-3; state machines §11.4).

    Every claim re-evaluates, atomically in one transaction, everything a first decision would: the e-mail exclusion
    (SEC-GR1, final ``NOT_ELIGIBLE``), SEC-GR3 **now** (inviter age and suspension, community age — temporary,
    :func:`gr3_reason`), then eligibility, the freeze, the policy, the inviter cap, the daily cap and the budget under
    the grant-budget lock (``ledger.grants.claim_welcome_grant``). The attribution is always the **original** one: the
    recorded grant row's invitation and inviter, or — without a row — the caller's first invitation join
    (:func:`first_join`); a later join through another community or invitation never changes it, so the per-inviter
    cap cannot be bypassed. A credit issues the grant receipt and the audit event ``WELCOME_GRANT_CREDITED`` in the
    same transaction.

    Outcomes: credited → ``201``; already credited (also a concurrent claim that lost the race) → ``ALREADY_CREDITED``;
    ``INVITER_CAP`` → final; never joined by invitation or an excluded address → ``NOT_ELIGIBLE``; anything temporary →
    ``GRANT_UNAVAILABLE`` with its reason; ``exposure_frozen`` → ``RESERVE_FROZEN``. Nothing is committed unless the
    grant is credited: no posting, reservation or liability exists before that.

    ``ctx`` carries ``k_member`` (the e-mail exclusion) and the signer (the grant receipt); the wallet router passes
    it since the M1.5 integration (CR-B2)."""
    require_not_closing(tx, user_id)
    row = tx.execute(
        "SELECT status, refusal_reason, invitation_id, inviter_user_id FROM welcome_grant WHERE user_id = %s",
        (user_id,),
    ).fetchone()
    fj = first_join(tx, user_id)
    if row is not None:
        if row[0] == GrantStatus.CREDITED.value:
            raise GrantUnavailable("the welcome grant was already credited", params={"reason": "ALREADY_CREDITED"})
        if GrantRefusalReason(row[1]) not in TEMPORARY_REFUSALS:
            raise GrantUnavailable("the refusal is final", params={"reason": str(row[1])})
        invitation_id, inviter = UUID(str(row[2])), UUID(str(row[3]))
    elif fj is None:
        raise GrantUnavailable("no welcome grant applies to this account", params={"reason": "NOT_ELIGIBLE"})
    else:
        invitation_id, inviter = fj.invitation_id, fj.inviter_user_id
    identifiers, excluded = lock_grant_identifiers(tx, ctx.k_member, user_id)
    if excluded:  # D75: an identifier was credited to another account first: final, no second grant
        raise GrantUnavailable("no welcome grant applies to this account", params={"reason": "NOT_ELIGIBLE"})
    community_id = fj.community_id if fj is not None and fj.invitation_id == invitation_id else None
    if community_id is None:
        found = tx.execute("SELECT community_id FROM invitation WHERE id = %s", (invitation_id,)).fetchone()
        community_id = None if found is None else UUID(str(found[0]))
    if community_id is not None:
        reason = gr3_reason(tx, inviter_user_id=inviter, community_id=community_id, at=tx.now())
        if reason is not None:
            raise GrantUnavailable("the welcome grant is not claimable yet", params={"reason": reason})
    outcome = grants.claim_welcome_grant(tx, user_id=user_id, invitation_id=invitation_id, inviter_user_id=inviter)
    if outcome.status is GrantStatus.CREDITED and not outcome.changed:
        raise GrantUnavailable("the welcome grant was already credited", params={"reason": "ALREADY_CREDITED"})
    if outcome.status is not GrantStatus.CREDITED:
        reason = outcome.refusal_reason.value if outcome.refusal_reason is not None else "NOT_ELIGIBLE"
        raise GrantUnavailable("the welcome grant cannot be credited now", params={"reason": reason})
    record_credited_identifiers(tx, user_id, identifiers)
    view_ = grant_view(tx, user_id)
    assert view_ is not None
    event = _record_outcome(tx, ctx, user_id=user_id, outcome=outcome, via="CLAIM")
    assert event is not None
    audit.append(tx, **event)
    return view_
