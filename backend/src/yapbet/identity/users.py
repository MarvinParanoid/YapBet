"""The caller's account and session views (``getMe``, ``updateMe``, ``getSession``, ``listSessions``; OpenAPI ``Me``,
``SessionSummary``).

Every value is the caller's own data. ``Me.pending_email_change`` (M1.5) is the newest live email change of the
account — a self-service change (SEC-E1–E5) or an operator reassignment (SEC-R3, shown with its earliest application
time once confirmed). ``deletion`` is omitted: account deletion is M1.9 (DEC-6). ``SessionSummary.device_label`` is
the coarse ``user_agent_summary`` (defect D-4), with "signed in by email link on another device" for a cross-device
link login (SEC-L10).
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from yapbet.errors import InternalError
from yapbet.identity.emails import mask
from yapbet.identity.sessions import MEMBER_RECENT_AUTH, STAFF_RECENT_AUTH, Executor, Principal, SessionRow

OTHER_DEVICE_LABEL = "signed in by email link on another device"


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
    pending = pending_email_change(db, user_id)
    if pending is not None:
        out["pending_email_change"] = pending
    return out


def pending_email_change(db: Executor, user_id: UUID) -> dict[str, Any] | None:
    """OpenAPI ``EmailChangeStatus`` of the newest live change (``old_address_code_required`` when two codes of one
    request are outstanding)."""
    row = db.execute(
        """SELECT email_change_to, coalesce(reassignment_effective_at, expires_at),
                  count(*) OVER (PARTITION BY handle_hash, email_change_to) > 1, reassignment_effective_at
             FROM login_request
            WHERE user_id = %s AND purpose = 'EMAIL_CHANGE' AND consumed_at IS NULL
              AND (expires_at > yb_now() OR reassignment_confirmed_at IS NOT NULL)
            ORDER BY created_at DESC, id DESC LIMIT 1""",
        (user_id,),
    ).fetchone()
    if row is None:
        return None
    out: dict[str, Any] = {
        "status": "CODES_SENT" if row[3] is None else "REASSIGNMENT_PENDING",
        "old_address_code_required": bool(row[2]),
        "new_email_hint": mask(str(row[0])),
        "expires_at": ts(row[1]),
    }
    if row[3] is not None:  # a confirmed operator reassignment (SEC-R3): applies then unless cancelled
        out["effective_at"] = ts(row[3])
    return out


def device_label(summary: str | None, link_other_device: bool) -> str | None:
    if link_other_device:
        return f"{summary} · {OTHER_DEVICE_LABEL}"[:100] if summary else OTHER_DEVICE_LABEL
    return summary


def session_row_json(s: SessionRow, *, current: UUID, now: datetime) -> dict[str, Any]:
    """OpenAPI ``SessionSummary`` of a listed session."""
    window = STAFF_RECENT_AUTH if s.is_staff else MEMBER_RECENT_AUTH
    out: dict[str, Any] = {
        "session_id": str(s.session_id),
        "created_at": ts(s.created_at),
        "last_seen_at": ts(s.last_seen_at),
        "expires_at": ts(s.expires_at),
        "auth_method": s.auth_method,
        "step_up_until": ts(s.authenticated_at + window) if s.authenticated_at + window > now else None,
        "current": s.session_id == current,
    }
    label = device_label(s.user_agent_summary, s.link_other_device)
    if label is not None:
        out["device_label"] = label
    return out


def update_me(db: Executor, user_id: UUID, *, display_name: str | None, locale: str | None) -> dict[str, Any]:
    """``updateMe``: display name and/or language (validated by the API, SEC-X4)."""
    db.execute(
        """UPDATE app_user SET display_name = coalesce(%s, display_name), locale = coalesce(%s, locale)
            WHERE id = %s""",
        (display_name, locale, user_id),
    )
    return me(db, user_id)


def session_summary(db: Executor, principal: Principal, now: datetime) -> dict[str, Any]:
    row = db.execute(
        """SELECT created_at, last_seen_at, least(idle_expires_at, absolute_expires_at), auth_method, authenticated_at,
                  user_agent_summary, link_other_device
             FROM user_session WHERE id = %s""",
        (principal.session_id,),
    ).fetchone()
    if row is None:
        raise InternalError("the session row disappeared")
    window = STAFF_RECENT_AUTH if principal.is_staff else MEMBER_RECENT_AUTH
    step_up_until = row[4] + window
    label = device_label(row[5], bool(row[6]))
    out: dict[str, Any] = {
        "session_id": str(principal.session_id),
        "created_at": ts(row[0]),
        "last_seen_at": ts(row[1]),
        "expires_at": ts(row[2]),
        "auth_method": str(row[3]),
        "step_up_until": ts(step_up_until) if step_up_until > now else None,
        "current": True,
    }
    if label is not None:
        out["device_label"] = label
    return out


def session_info(db: Executor, principal: Principal, csrf_token: str, now: datetime) -> dict[str, Any]:
    """OpenAPI ``SessionInfo``."""
    return {
        "user": me(db, principal.user_id),
        "session": session_summary(db, principal, now),
        "csrf_token": csrf_token,
    }
