"""Suspension and reinstatement of accounts, and the staff view of a user (auth §7.2 rows 45/c21, SEC-SE8, SEC-ST5,
SEC-ST6; M1.5 contracts §3 stream A: ``staffSuspendUser``, ``staffReinstateUser``, ``staffGetUser``).

* :func:`suspend` — ``OPERATOR``: any duration or open-ended; ``MODERATOR``: at most 7 days and never open-ended
  (``FORBIDDEN``). ``status = 'SUSPENDED'``, ``suspended_until`` (0008 c); every session revoked at once (SEC-SE8);
  the member is told by email; audit ``USER_SUSPENDED`` with the mandatory reason. A suspended account cannot log in
  (``ACCOUNT_SUSPENDED``), its sessions never resolve, its withdrawals stop (stream C reads ``status``) and its
  invitations produce no grant (SEC-GR3, stream B). Staff accounts are not suspended through the API (revoke the
  staff grant on the server).
* :func:`reinstate` — ``OPERATOR`` only; audit ``USER_REINSTATED``.
* :func:`reinstate_due` — the worker step (wired by the integration): automatic reinstatement at ``suspended_until``
  (audit ``USER_REINSTATED`` by ``SYSTEM``).
* :func:`staff_view` — ``staffGetUser``: the minimal ``StaffUser`` (no address, no balance), audited ``STAFF_VIEWED``.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from yapbet.audit import events as audit
from yapbet.db.tx import Tx
from yapbet.errors import Forbidden, InvalidState, NotFound
from yapbet.identity.ip_hashing import NO_CONTEXT, RequestContext
from yapbet.identity.sessions import Principal, revoke_all
from yapbet.identity.users import ts
from yapbet.notifications import outbox
from yapbet.platform.errors import validation_failed

MODERATOR_MAX = timedelta(days=7)


def audit_event_id(entry_hash: bytes) -> UUID:
    """The API ``audit_event_id``: ``audit_event`` is keyed by ``seq`` (no UUID column), so the id is derived from the
    event's ``entry_hash`` — the same derivation as ``api/routes/staff.py`` (stream C), so both agree."""
    return UUID(bytes=hashlib.sha256(b"yapbet/v1/audit-event-id" + entry_hash).digest()[:16], version=8)


def _event_id(tx: Tx, seq: int) -> UUID:
    row = tx.execute("SELECT entry_hash FROM audit_event WHERE seq = %s", (seq,)).fetchone()
    assert row is not None
    return audit_event_id(bytes(row[0]))


@dataclass(frozen=True, slots=True)
class ModerationResult:
    user_id: UUID
    action: str
    audit_event_id: UUID
    at: datetime

    def json(self) -> dict[str, Any]:
        return {
            "target": {"type": "USER", "id": str(self.user_id)},
            "action": self.action,
            "audit_event_id": str(self.audit_event_id),
            "log_index": None,
            "at": ts(self.at),
        }


def _target(tx: Tx, user_id: UUID) -> tuple[str, str, str, bool]:
    row = tx.execute(
        """SELECT u.status, u.email, u.locale,
                  EXISTS (SELECT 1 FROM staff_grant g WHERE g.user_id = u.id AND g.revoked_at IS NULL)
             FROM app_user u WHERE u.id = %s FOR UPDATE OF u""",
        (user_id,),
    ).fetchone()
    if row is None or row[0] == "DELETED":
        raise NotFound("No such resource.")
    return str(row[0]), str(row[1]), str(row[2] or "en"), bool(row[3])


def suspend(
    tx: Tx, staff: Principal, user_id: UUID, *, reason: str, until: datetime | None, ctx: RequestContext = NO_CONTEXT
) -> ModerationResult:
    """``staffSuspendUser``."""
    now: datetime = tx.now()
    if until is not None and until <= now:
        raise validation_failed([{"pointer": "/until", "code": "TOO_EARLY", "message": "must be in the future"}])
    if staff.staff_role == "MODERATOR" and (until is None or until - now > MODERATOR_MAX):
        raise Forbidden("a moderator suspends for at most 7 days")
    status, email, locale, is_staff = _target(tx, user_id)
    if is_staff:
        raise NotFound("No such resource.")  # staff accounts are not users of this console
    if status != "ACTIVE":
        raise InvalidState("the account is not active")
    tx.execute("UPDATE app_user SET status = 'SUSPENDED', suspended_until = %s WHERE id = %s", (until, user_id))
    revoked = revoke_all(tx, user_id, "SUSPENDED")
    outbox.enqueue(tx, channel="EMAIL", user_id=user_id, template="account_suspended",
                   payload={"to": email, "locale": locale, "until": "" if until is None else ts(until)},
                   dedupe_key=f"suspended:{user_id}:{ts(now)}")  # fmt: skip
    seq = audit.append(tx, actor_kind="STAFF", actor_id=staff.user_id, action="USER_SUSPENDED", target_type="app_user",
                       target_id=user_id, reason=reason,
                       details={"until": None if until is None else ts(until), "sessions_revoked": str(revoked)},
                       **ctx.audit(tx))  # fmt: skip
    return ModerationResult(user_id, "SUSPENDED", _event_id(tx, seq), now)


def _reinstate(tx: Tx, user_id: UUID, email: str, locale: str) -> None:
    tx.execute("UPDATE app_user SET status = 'ACTIVE', suspended_until = NULL WHERE id = %s", (user_id,))
    outbox.enqueue(tx, channel="EMAIL", user_id=user_id, template="account_reinstated",
                   payload={"to": email, "locale": locale},
                   dedupe_key=f"reinstated:{user_id}:{ts(tx.now())}")  # fmt: skip


def reinstate(
    tx: Tx, staff: Principal, user_id: UUID, *, reason: str, ctx: RequestContext = NO_CONTEXT
) -> ModerationResult:
    """``staffReinstateUser`` (OPERATOR)."""
    status, email, locale, is_staff = _target(tx, user_id)
    if is_staff:
        raise NotFound("No such resource.")
    if status != "SUSPENDED":
        raise InvalidState("the account is not suspended")
    _reinstate(tx, user_id, email, locale)
    seq = audit.append(tx, actor_kind="STAFF", actor_id=staff.user_id, action="USER_REINSTATED",
                       target_type="app_user", target_id=user_id, reason=reason, **ctx.audit(tx))  # fmt: skip
    return ModerationResult(user_id, "REINSTATED", _event_id(tx, seq), tx.now())


def reinstate_due(tx: Tx, *, limit: int = 100) -> int:
    """Worker step: reinstate suspensions whose ``suspended_until`` has passed; returns the count."""
    rows = tx.execute(
        """SELECT id, email, locale FROM app_user
            WHERE status = 'SUSPENDED' AND suspended_until IS NOT NULL AND suspended_until <= yb_now()
            ORDER BY suspended_until LIMIT %s FOR UPDATE SKIP LOCKED""",
        (limit,),
    ).fetchall()
    for uid, email, locale in rows:
        user_id = UUID(str(uid))
        _reinstate(tx, user_id, str(email), str(locale or "en"))
        audit.append(tx, actor_kind="SYSTEM", action="USER_REINSTATED", target_type="app_user", target_id=user_id,
                     details={"cause": "SUSPENSION_ENDED"})  # fmt: skip
    return len(rows)


def staff_view(tx: Tx, staff: Principal, user_id: UUID, *, case_id: str | None = None,
               ctx: RequestContext = NO_CONTEXT) -> dict[str, Any]:  # fmt: skip
    """``staffGetUser``: OpenAPI ``StaffUser``; each view is audited ``STAFF_VIEWED`` (SEC-ST6) with the support or
    abuse case it belongs to when given (auth §7.2 c26)."""
    row = tx.execute(
        """SELECT id, display_name, status, created_at, suspended_until FROM app_user
            WHERE id = %s AND status <> 'DELETED'""",
        (user_id,),
    ).fetchone()
    if row is None:
        raise NotFound("No such resource.")
    audit.append(tx, actor_kind="STAFF", actor_id=staff.user_id, action="STAFF_VIEWED", target_type="app_user",
                 target_id=user_id, case_id=case_id, details={"view": "USER"}, **ctx.audit(tx))  # fmt: skip
    return {
        "user_id": str(row[0]),
        "display_name": str(row[1]),
        "status": str(row[2]),
        "created_at": ts(row[3]),
        "suspended_until": None if row[4] is None else ts(row[4]),
    }
