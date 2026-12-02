"""The caller's account and session views (``getMe``, ``getSession``; OpenAPI ``Me``, ``SessionSummary``).

Reads only; every value is the caller's own data. ``pending_email_change`` and ``deletion`` are omitted: email
change and account deletion are not in the M1.3 slice (contracts §3.1).
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from yapbet.errors import InternalError
from yapbet.identity.sessions import MEMBER_RECENT_AUTH, STAFF_RECENT_AUTH, Executor, Principal


def ts(value: datetime) -> str:
    """API timestamp (api.md §7, TM-2): RFC 3339 UTC, six fractional digits, ``Z``."""
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def me(db: Executor, user_id: UUID) -> dict[str, Any]:
    row = db.execute(
        """SELECT u.id, u.email, u.display_name, u.locale, u.status, u.created_at, g.role
             FROM app_user u LEFT JOIN staff_grant g ON g.user_id = u.id AND g.revoked_at IS NULL
            WHERE u.id = %s""",
        (user_id,),
    ).fetchone()
    if row is None:
        raise InternalError("the session's user does not exist")
    out: dict[str, Any] = {
        "user_id": str(row[0]),
        "email": row[1],
        "display_name": row[2],
        "locale": row[3],
        "status": row[4],
        "created_at": ts(row[5]),
    }
    if row[6] is not None:
        out["staff_role"] = str(row[6])
    return out


def session_summary(db: Executor, principal: Principal, now: datetime) -> dict[str, Any]:
    row = db.execute(
        """SELECT created_at, last_seen_at, least(idle_expires_at, absolute_expires_at), auth_method, authenticated_at
             FROM user_session WHERE id = %s""",
        (principal.session_id,),
    ).fetchone()
    if row is None:
        raise InternalError("the session row disappeared")
    window = STAFF_RECENT_AUTH if principal.is_staff else MEMBER_RECENT_AUTH
    step_up_until = row[4] + window
    return {
        "session_id": str(principal.session_id),
        "created_at": ts(row[0]),
        "last_seen_at": ts(row[1]),
        "expires_at": ts(row[2]),
        "auth_method": str(row[3]),
        "step_up_until": ts(step_up_until) if step_up_until > now else None,
        "current": True,
    }


def session_info(db: Executor, principal: Principal, csrf_token: str, now: datetime) -> dict[str, Any]:
    """OpenAPI ``SessionInfo``."""
    return {
        "user": me(db, principal.user_id),
        "session": session_summary(db, principal, now),
        "csrf_token": csrf_token,
    }
