"""``staffListAuditEvents`` (SEC-AL6; M1.5 contracts §3 stream A): the audit log for staff, newest first.

``OPERATOR`` sees every listed event, ``MODERATOR`` only moderation entries (:data:`MODERATION_ACTIONS`). Since the
M1.5 integration (CR-A5) the OpenAPI ``AuditEvent`` admits ``MEMBER`` actors (database ``USER``) and ``ItemRef`` names
sessions, passkeys, invitations and memberships, so member security events are listed for operators too. An event is
listed when its target type has an ``ItemRef`` type (:data:`TARGET_TYPES`) and a target id (the schema requires a
target): events about the system as a whole (freezes, invariant runs, grant policy, postings, login requests) stay in
the database only. ``details``, ``ip_hash`` and the request context stay in the database (reachable by the operator
directly).
"""

from __future__ import annotations

from typing import Any

from yapbet.identity.suspension import audit_event_id
from yapbet.identity.users import ts

# audit target_type -> OpenAPI ItemRef.type
TARGET_TYPES: dict[str, str] = {
    "app_user": "USER",
    "community": "COMMUNITY",
    "market": "MARKET",
    "challenge": "CHALLENGE",
    "market_comment": "COMMENT",
    "evidence_item": "EVIDENCE",
    "correction": "CORRECTION",
    "report": "REPORT",
    "deposit": "DEPOSIT",
    "withdrawal": "WITHDRAWAL",
    "withdrawal_address": "WITHDRAWAL_ADDRESS",
    "welcome_grant": "WELCOME_GRANT",
    # M1.5 integration (CR-A5): ItemRef types added to the OpenAPI document
    "user_session": "SESSION",
    "passkey_credential": "PASSKEY",
    "invitation": "INVITATION",
    "membership": "MEMBERSHIP",
    # M1.6 integration (CR-A1): review-request decisions (D67, D79: audit-only, never in the community log)
    "review_request": "REVIEW_REQUEST",
    # M1.5 carry-over 3: a staff wallet freeze or unfreeze is one audited action with its own id (the ItemRef type
    # WALLET_FREEZE already exists): the operator, and for a freeze also a moderator, find it in the staff audit view
    "wallet_freeze": "WALLET_FREEZE",
}
# audit_event.actor_kind -> OpenAPI AuditEvent.actor.kind
ACTOR_KINDS: dict[str, str] = {"USER": "MEMBER", "STAFF": "STAFF", "SYSTEM": "SYSTEM"}
# SEC-AL6: what a MODERATOR may read — suspensions (A), staff community moderation (B: member removal, invitation
# revocation), the protective wallet freeze a moderator may raise (C, SEC-W10) and review-request decisions (M1.6).
# The OPERATOR-only financial staff
# actions (deposit attribution/return, withdrawal approval/rejection, unfreeze) are not moderation entries.
MODERATION_ACTIONS = (
    "USER_SUSPENDED",
    "USER_REINSTATED",
    "MODERATION_ACTION",
    "STAFF_MEMBER_REMOVED",
    "STAFF_INVITATION_REVOKED",
    "STAFF_WALLET_FROZEN",
    # M1.6 (D79, SEC-ST5/MO6 as aligned): approving or rejecting a held submission is a moderation decision (c22)
    "STAFF_REVIEW_REQUEST_APPROVED",
    "STAFF_REVIEW_REQUEST_REJECTED",
    "STAFF_REVIEW_REQUEST_APPROVAL_FAILED",
    # M1.8 integration (stream B): removing a market or a challenge is a moderation decision (D108)
    "STAFF_MARKET_REMOVED",
    "STAFF_CHALLENGE_REMOVED",
    # M1.8 (D117): a staff closure of a community is a moderation decision
    "STAFF_COMMUNITY_CLOSED",
)


def list_page(
    db: Any, *, role: str, limit: int, after: list[str] | None
) -> tuple[list[dict[str, Any]], list[str] | None]:
    """One page, keyset on ``seq`` descending."""
    before = None if after is None else int(after[0])
    rows = db.execute(
        """SELECT seq, at, actor_kind, actor_id, action, target_type, target_id, reason, entry_hash
             FROM audit_event
            WHERE target_id IS NOT NULL AND target_type = ANY(%s)
              AND (%s::bigint IS NULL OR seq < %s::bigint)
              AND (%s OR action = ANY(%s))
            ORDER BY seq DESC LIMIT %s""",
        (list(TARGET_TYPES), before, before, role == "OPERATOR", list(MODERATION_ACTIONS), limit + 1),
    ).fetchall()
    page = rows[:limit]
    out = []
    for seq, at, kind, actor, action, ttype, tid, reason, digest in page:
        _ = seq
        item: dict[str, Any] = {
            "audit_event_id": str(audit_event_id(bytes(digest))),
            "at": ts(at),
            "actor": {"kind": ACTOR_KINDS[str(kind)], "id": None if actor is None else str(actor)},
            "action": action,
            "target": {"type": TARGET_TYPES[ttype], "id": str(tid)},
        }
        if reason is not None:
            item["reason"] = reason
        out.append(item)
    nxt = [str(page[-1][0])] if len(rows) > limit else None
    return out, nxt
