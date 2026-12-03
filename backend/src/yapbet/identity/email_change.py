"""Email change (auth SEC-E1–E5, REQ-A3; M1.5 contracts §3 stream A) and the SEC-W8 security hold.

* :func:`request_change` (``requestEmailChange``; step-up checked by the API, SEC-E1): 3 per 30 days
  (``email_change.user_30d``). An 8-digit code (SEC-L5–L8 rules) goes to the **new** address; when the step-up was a
  passkey, a second code goes to the **old** address (SEC-E3: an email step-up already proved the old address). If
  the new address belongs to another account, the same rows are written and the response is identical, but that
  address receives a notice instead of a code (SEC-E2, enumeration), so the change can never complete. Earlier
  pending changes of the account are superseded. Both rows are bound to the requesting session.
* :func:`check_codes` — the counting pre-check of ``confirmEmailChange``: a wrong code is counted against the request
  (5 attempts) and the per-address limit and **committed** before ``TOKEN_INVALID`` (the keyed operation itself
  rolls back on an error, which would otherwise lose the count).
* :func:`confirm` — in one transaction: both rows consumed (single use under concurrency), the address changed
  (``app_user_email_uq`` decides a race between two accounts or with a sign-up: the loser gets the same
  ``TOKEN_INVALID`` as a wrong code, T-CONC-40), ``security_hold_until = now + 24 h`` (SEC-W8; stream C's
  withdrawal request forces ``COOLING_OFF`` until then), every other session revoked and this one rotated (SEC-E4),
  the old address of an account with a welcome-grant record written to ``grant_email_exclusion`` (SEC-GR1, read by
  stream B), a notice to the old address, audit ``ACCOUNT_EMAIL_CHANGED``. A confirmation of an operator
  reassignment (SEC-R3, ``identity.reassignment``) goes through the same operation.
* :func:`cancel` — ``cancelEmailChange`` (M1.5 integration): any session cancels every pending change, including an
  operator reassignment during its delay (SEC-R3).
* ``Me.pending_email_change`` is read by ``identity.users.me``.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID, uuid7

from yapbet.audit import events as audit
from yapbet.db.tx import Tx
from yapbet.identity import reassignment
from yapbet.identity.address import exclude_old_address_from_grants, lock_addresses, set_address
from yapbet.identity.emails import email_hash, mask
from yapbet.identity.ip_hashing import NO_CONTEXT, RequestContext
from yapbet.identity.login import (
    LOGIN_TTL,
    MAX_WRONG_PER_REQUEST,
    actor_kind,
    code_mac,
    count_wrong,
    new_code,
    step_up_handle,
)
from yapbet.identity.refusals import TokenInvalid
from yapbet.identity.sessions import AuthMethod, NewSession, Principal, rotate
from yapbet.identity.users import ts
from yapbet.notifications import outbox
from yapbet.platform import limits
from yapbet.platform.limits import DEFAULTS, RateLimits


@dataclass(frozen=True, slots=True)
class Status:
    """OpenAPI ``EmailChangeStatus``."""

    status: str  # CODES_SENT / COMPLETED / REASSIGNMENT_PENDING
    old_address_code_required: bool
    new_email_hint: str | None
    expires_at: datetime
    effective_at: datetime | None = None  # REASSIGNMENT_PENDING only: the earliest application time (SEC-R3)

    def json(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "status": self.status,
            "old_address_code_required": self.old_address_code_required,
            "expires_at": ts(self.expires_at),
        }
        if self.new_email_hint is not None:
            out["new_email_hint"] = self.new_email_hint
        if self.effective_at is not None:
            out["effective_at"] = ts(self.effective_at)
        return out


def _insert_row(tx: Tx, k_session: bytes, *, user_id: UUID, address: str, new_email: str, code: str,
                handle: bytes) -> tuple[UUID, datetime]:  # fmt: skip
    rid = uuid7()
    row = tx.execute(
        """INSERT INTO login_request (id, email_hash, user_id, purpose, token_hash, code_hmac, handle_hash, created_at,
                                      expires_at, email_change_to)
           SELECT %s, %s, %s, 'EMAIL_CHANGE', %s, %s, %s, n, n + %s, %s FROM (SELECT yb_now() AS n) AS now
           RETURNING expires_at""",
        (rid, email_hash(k_session, address), user_id, hashlib.sha256(secrets.token_bytes(32)).digest(),
         code_mac(k_session, rid, code), handle, LOGIN_TTL, new_email),
    ).fetchone()  # fmt: skip
    assert row is not None
    return rid, row[0]


def request_change(
    tx: Tx,
    k_session: bytes,
    principal: Principal,
    *,
    new_email: str,
    ctx: RequestContext = NO_CONTEXT,
    rate_limits: RateLimits = DEFAULTS,
) -> Status:
    """``requestEmailChange`` (``new_email`` normalised, SEC-L3); the caller has checked the step-up."""
    limits.consume(tx, [rate_limits.limit("email_change.user_30d", f"email-change:user:{principal.user_id}")])
    me = tx.execute("SELECT email, locale FROM app_user WHERE id = %s", (principal.user_id,)).fetchone()
    assert me is not None
    old_email, locale = str(me[0]), str(me[1] or "en")
    tx.execute(  # supersede earlier self-service changes (an operator reassignment has its own life cycle)
        """UPDATE login_request SET consumed_at = yb_now()
            WHERE user_id = %s AND purpose = 'EMAIL_CHANGE' AND reassignment_ref IS NULL AND consumed_at IS NULL""",
        (principal.user_id,),
    )
    taken = tx.execute(
        "SELECT id, locale FROM app_user WHERE lower(email) = lower(%s) AND status <> 'DELETED'", (new_email,)
    ).fetchone()
    old_required = principal.auth_method is AuthMethod.PASSKEY
    handle = step_up_handle(k_session, principal.session_id)
    new_c = new_code()
    rid, expires_at = _insert_row(tx, k_session, user_id=principal.user_id, address=new_email, new_email=new_email,
                                  code=new_c, handle=handle)  # fmt: skip
    if taken is None:
        outbox.enqueue(tx, channel="EMAIL", user_id=principal.user_id, template="email_change_code",
                       payload={"to": new_email, "locale": locale, "code": new_c, "expires_at": ts(expires_at)},
                       dedupe_key=f"login-request:{rid}")  # fmt: skip
    else:  # SEC-E2: identical response; the owner of that address is told, no code is ever sent
        outbox.enqueue(tx, channel="EMAIL", user_id=UUID(str(taken[0])), template="email_change_taken",
                       payload={"to": new_email, "locale": str(taken[1] or "en")},
                       dedupe_key=f"login-request:{rid}")  # fmt: skip
    if old_required:
        old_c = new_code()
        oid, _ = _insert_row(tx, k_session, user_id=principal.user_id, address=old_email, new_email=new_email,
                             code=old_c, handle=handle)  # fmt: skip
        outbox.enqueue(tx, channel="EMAIL", user_id=principal.user_id, template="email_change_old_code",
                       payload={"to": old_email, "locale": locale, "code": old_c, "expires_at": ts(expires_at),
                                "new_email_hint": mask(new_email)},
                       dedupe_key=f"login-request:{oid}")  # fmt: skip
    audit.append(tx, actor_kind=actor_kind(principal), actor_id=principal.user_id, action="EMAIL_CHANGE_REQUESTED",
                 target_type="app_user", target_id=principal.user_id,
                 details={"old_address_code_required": old_required}, **ctx.audit(tx))  # fmt: skip
    return Status("CODES_SENT", old_required, mask(new_email), expires_at)


@dataclass(frozen=True, slots=True)
class _Pending:
    new_row: tuple[UUID, bytes, bytes, int]  # id, email_hash, code_hmac, wrong_attempts
    old_row: tuple[UUID, bytes, bytes, int] | None
    new_email: str
    expires_at: datetime
    reassignment_ref: str | None


def _pending_rows(tx: Tx, k_session: bytes, principal: Principal) -> _Pending | None:
    """The live change of this session, else the account's unconfirmed operator reassignment."""
    me = tx.execute("SELECT email FROM app_user WHERE id = %s", (principal.user_id,)).fetchone()
    assert me is not None
    rows = tx.execute(
        """SELECT id, email_hash, code_hmac, wrong_attempts, email_change_to, expires_at, reassignment_ref
             FROM login_request
            WHERE user_id = %s AND purpose = 'EMAIL_CHANGE' AND consumed_at IS NULL AND expires_at > yb_now()
              AND ((reassignment_ref IS NULL AND handle_hash = %s)
                   OR (reassignment_ref IS NOT NULL AND reassignment_confirmed_at IS NULL))
            ORDER BY reassignment_ref NULLS FIRST, created_at DESC""",
        (principal.user_id, step_up_handle(k_session, principal.session_id)),
    ).fetchall()
    if not rows:
        return None
    ref = rows[0][6]
    group = [r for r in rows if r[6] == ref and r[4] == rows[0][4]][:2]
    new_h = email_hash(k_session, str(rows[0][4]))
    new = next((r for r in group if bytes(r[1]) == new_h), None)
    if new is None:
        return None
    old = next((r for r in group if bytes(r[1]) == email_hash(k_session, str(me[0]))), None)

    def t(r: Any) -> tuple[UUID, bytes, bytes, int]:
        return UUID(str(r[0])), bytes(r[1]), bytes(r[2]), int(r[3])

    return _Pending(t(new), None if old is None else t(old), str(new[4]), new[5], None if ref is None else str(ref))


def _matches(k_session: bytes, row: tuple[UUID, bytes, bytes, int], code: str | None) -> bool:
    return (
        code is not None
        and row[3] < MAX_WRONG_PER_REQUEST
        and hmac.compare_digest(code_mac(k_session, row[0], code), row[2])
    )


def check_codes(
    tx: Tx, k_session: bytes, principal: Principal, *, new_code_: str, old_code: str | None,
    rate_limits: RateLimits = DEFAULTS,
) -> bool:  # fmt: skip
    """``False`` when a live change exists and a presented code is wrong (counted; the caller commits and answers
    ``TOKEN_INVALID``); ``True`` otherwise (the keyed confirmation decides)."""
    p = _pending_rows(tx, k_session, principal)
    if p is None:
        return True
    limits.exceeded(tx, [rate_limits.limit("code_wrong.address_hour", f"code-wrong:addr-h:{p.new_row[1].hex()}")])
    ok = True
    if not _matches(k_session, p.new_row, new_code_):
        count_wrong(tx, p.new_row[0], p.new_row[1], None, rate_limits)
        ok = False
    if p.old_row is not None and not _matches(k_session, p.old_row, old_code):
        count_wrong(tx, p.old_row[0], p.old_row[1], None, rate_limits)
        ok = False
    return ok


@dataclass(frozen=True, slots=True)
class Confirmed:
    status: Status
    session: NewSession | None  # the rotated session (a completed self-service change)


def _consume(tx: Tx, ids: list[UUID]) -> bool:
    got = tx.execute(
        """UPDATE login_request SET consumed_at = yb_now()
            WHERE id = ANY(%s) AND consumed_at IS NULL AND expires_at > yb_now() RETURNING id""",
        (ids,),
    ).fetchall()
    return len(got) == len(ids)


def confirm(
    tx: Tx,
    k_session: bytes,
    k_member: bytes | None,
    principal: Principal,
    *,
    new_code_: str,
    old_code: str | None,
    ctx: RequestContext = NO_CONTEXT,
) -> Confirmed:
    """``confirmEmailChange`` (inside the keyed transaction); :class:`TokenInvalid` for anything that does not
    complete (wrong, used, expired, unknown, or the address was taken meanwhile)."""
    p = _pending_rows(tx, k_session, principal)
    if p is None or not _matches(k_session, p.new_row, new_code_):
        raise TokenInvalid("the code is not valid")
    if p.old_row is not None and not _matches(k_session, p.old_row, old_code):
        raise TokenInvalid("the code is not valid")
    if p.reassignment_ref is not None:
        effective = reassignment.confirm(tx, principal, ctx=ctx)
        return Confirmed(Status("REASSIGNMENT_PENDING", False, mask(p.new_email), effective, effective), None)
    if not _consume(tx, [p.new_row[0]] + ([] if p.old_row is None else [p.old_row[0]])):
        raise TokenInvalid("the code is not valid")
    me = tx.execute("SELECT email, locale FROM app_user WHERE id = %s", (principal.user_id,)).fetchone()
    assert me is not None
    old_email, locale = str(me[0]), str(me[1] or "en")
    lock_addresses(tx, k_member, [old_email, p.new_email])  # D75: before the address changes
    if not set_address(tx, principal.user_id, p.new_email):
        raise TokenInvalid("the code is not valid")  # T-CONC-40: the same answer as a wrong code
    exclude_old_address_from_grants(tx, k_member, principal.user_id, old_email)
    tx.execute(
        """UPDATE user_session SET revoked_at = yb_now(), revoked_reason = 'EMAIL_CHANGED'
            WHERE user_id = %s AND id <> %s AND revoked_at IS NULL""",
        (principal.user_id, principal.session_id),
    )
    new = rotate(tx, k_session, principal, auth_method=principal.auth_method, reason="EMAIL_CHANGED")
    outbox.enqueue(tx, channel="EMAIL", user_id=principal.user_id, template="email_changed",
                   payload={"to": old_email, "locale": locale, "new_email_hint": mask(p.new_email)},
                   dedupe_key=f"email-changed:{p.new_row[0]}")  # fmt: skip
    audit.append(tx, actor_kind=actor_kind(principal), actor_id=principal.user_id, action="ACCOUNT_EMAIL_CHANGED",
                 target_type="app_user", target_id=principal.user_id, details={"method": "SELF_SERVICE"},
                 **ctx.audit(tx))  # fmt: skip
    return Confirmed(Status("COMPLETED", p.old_row is not None, mask(p.new_email), p.expires_at), new)


def cancel(tx: Tx, principal: Principal, *, ctx: RequestContext = NO_CONTEXT) -> bool:
    """``cancelEmailChange`` (M1.5 integration CR-A3; SEC-E1, SEC-R3 "cancellation from any session"): every pending
    email change of the account is cancelled — the self-service ones (whichever session requested them) and an
    operator reassignment, confirmed (during its 72-hour delay) or not. Audited ``EMAIL_CHANGE_CANCELLED`` and
    ``EMAIL_REASSIGNMENT_CANCELLED``. ``False`` when nothing was pending (the API answers ``404``)."""
    kind = actor_kind(principal)
    reassigned = reassignment.cancel(tx, principal.user_id, actor_kind=kind, actor_id=principal.user_id, ctx=ctx)
    rows = tx.execute(
        """UPDATE login_request SET consumed_at = yb_now()
            WHERE user_id = %s AND purpose = 'EMAIL_CHANGE' AND reassignment_ref IS NULL AND consumed_at IS NULL
              AND expires_at > yb_now()
           RETURNING id""",
        (principal.user_id,),
    ).fetchall()
    if rows:
        audit.append(tx, actor_kind=kind, actor_id=principal.user_id, action="EMAIL_CHANGE_CANCELLED",
                     target_type="app_user", target_id=principal.user_id, **ctx.audit(tx))  # fmt: skip
    return reassigned or bool(rows)
