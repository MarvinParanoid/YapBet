"""Email one-time login (code and link), sign-up and email step-up (auth §3.1, §3.3, §4.3; M1.3 contracts §6.1–§6.3;
M1.5 contracts §3 stream A).

Every function runs in the caller's transaction. Codes are 8 digits from ``secrets.randbelow(10**8)``, stored only as
``HMAC(k_session, "yapbet/v1/login-code" ‖ login_request_id ‖ code)`` (SEC-L5), valid 15 minutes by ``yb_now()``
(SEC-L6), single use through one atomic ``UPDATE … WHERE consumed_at IS NULL AND expires_at > yb_now()`` (SEC-L7),
and invalid after 5 wrong attempts (SEC-L8). The link token (SEC-L4, 256 bits) is stored as ``SHA-256(token)`` and
mailed as ``<app origin>/auth/verify#t=<token>`` — in the fragment, so it never reaches a server log (SEC-L9). Codes
and links travel only through the transactional outbox (RU/EN templates, ``notifications.templates``) and never
appear in logs, audit details or responses.

* :func:`request_login` — the same result for known, unknown and suspended addresses (SEC-L1, SEC-L12); only the
  SEC-L8 limits produce a refusal, identically for every address.
* :func:`verify_login_code` — bound to the ``__Host-yb_login`` handle (SEC-L10). A wrong code is counted and
  **committed** (verdict ``WRONG``) before the caller answers ``TOKEN_INVALID``.
* :func:`preview_link` / :func:`consume_link` — ``previewLoginLink`` (masked address, nothing consumed) and
  ``consumeLoginLink`` (works in any browser; without the matching handle the session is marked
  ``link_other_device`` and a security notice is mailed, SEC-L10). Both count 30/h per IP (``link.ip_hour``) and
  commit the count also for an unknown token (verdict ``WRONG``).
* Every login (code, link, sign-up, passkey) **revokes the session the browser already presented** (SEC-SE5, defect
  D-5 session fixation) and records the device label and ``ip_hash`` (defect D-4). A login from a device class the
  account has not used before mails a security notice (SEC-L14).
* :func:`complete_registration` — the account, its ``MEMBER`` ledger account and the session in one transaction.
* :func:`request_step_up` / :func:`verify_step_up` — an email code bound to the session; success rotates the session.

Limits come from the SEC-RL3 catalogue (``platform.limits.CATALOG``; ``rate_limits`` is the process's configured
``RateLimits``, defaults when omitted).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid7

from yapbet.audit import events as audit
from yapbet.db.tx import Tx
from yapbet.identity.emails import email_hash, mask
from yapbet.identity.ip_hashing import NO_CONTEXT, RequestContext
from yapbet.identity.refusals import RateLimited, TokenInvalid
from yapbet.identity.sessions import (
    AuthMethod,
    NewSession,
    Principal,
    create_session,
    revoke,
    revoke_presented,
    rotate,
)
from yapbet.identity.users import ts
from yapbet.ledger.accounts import open_member_account
from yapbet.notifications import outbox
from yapbet.platform import limits
from yapbet.platform.limits import DEFAULTS, RateLimits

LOGIN_TTL = timedelta(minutes=15)
SIGNUP_TICKET_TTL = timedelta(minutes=15)
MAX_WRONG_PER_REQUEST = 5
MAX_UNEXPIRED_PER_ADDRESS = 3

_CODE_TAG = b"yapbet/v1/login-code"
_HANDLE_TAG = b"yapbet/v1/login-handle"
_STEP_UP_HANDLE_TAG = b"yapbet/v1/step-up-handle"
_TICKET_TAG = b"yapbet/v1/signup-ticket"


def _mac(k_session: bytes, tag: bytes, data: bytes) -> bytes:
    return hmac.new(k_session, tag + data, hashlib.sha256).digest()


def b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64decode(text: str) -> bytes | None:
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except ValueError:
        return None


def code_mac(k_session: bytes, request_id: UUID, code: str) -> bytes:
    """SEC-L5: the stored form of a one-time code (shared with the email-change and staff-enrolment codes)."""
    return _mac(k_session, _CODE_TAG, request_id.bytes + code.encode("utf-8"))


def handle_hash(k_session: bytes, handle: str) -> bytes:
    return _mac(k_session, _HANDLE_TAG, handle.encode("utf-8"))


def link_token_hash(token: str) -> bytes | None:
    """SEC-L4: ``SHA-256`` of the raw 256-bit token (``None`` if ``token`` is not base64url of 32 bytes)."""
    raw = _b64decode(token)
    return None if raw is None or len(raw) != 32 else hashlib.sha256(raw).digest()


def new_code() -> str:
    return f"{secrets.randbelow(10**8):08d}"


def actor_kind(principal_or_role: Principal | str | None) -> str:
    if isinstance(principal_or_role, Principal):
        return "STAFF" if principal_or_role.is_staff else "USER"
    return "USER" if principal_or_role is None else "STAFF"


# --- login request ----------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class LoginStarted:
    handle: str  # the __Host-yb_login cookie value (128 bits)
    expires_at: datetime


def request_login(
    tx: Tx,
    k_session: bytes,
    *,
    email: str,
    locale: str | None,
    ip_digest: str,
    app_origin: str = "",
    rate_limits: RateLimits = DEFAULTS,
) -> LoginStarted:
    """``requestEmailLogin`` (``email`` already normalised, SEC-L3)."""
    h = email_hash(k_session, email)
    limits.consume(
        tx,
        [
            rate_limits.limit("login.address_hour", f"login:addr-h:{h.hex()}"),
            rate_limits.limit("login.address_day", f"login:addr-d:{h.hex()}"),
            rate_limits.limit("login.ip_hour", f"login:ip-h:{ip_digest}"),
            rate_limits.limit("login.global_hour", "login:global-h"),
        ],
    )
    live = tx.execute(
        """SELECT count(*), min(expires_at) - yb_now() FROM login_request
            WHERE email_hash = %s AND purpose IN ('LOGIN','SIGNUP') AND consumed_at IS NULL
              AND expires_at > yb_now()""",
        (h,),
    ).fetchone()
    assert live is not None
    if int(live[0]) >= MAX_UNEXPIRED_PER_ADDRESS:
        raise RateLimited(int(live[1].total_seconds()) + 1)
    user = tx.execute(
        "SELECT id, status, email, locale FROM app_user WHERE lower(email) = lower(%s) AND status <> 'DELETED'",
        (email,),
    ).fetchone()
    rid, handle, code = uuid7(), b64(secrets.token_bytes(16)), new_code()
    link_token = secrets.token_bytes(32)  # SEC-L4: stored hashed only
    row = tx.execute(
        """INSERT INTO login_request (id, email_hash, user_id, purpose, token_hash, code_hmac, handle_hash, created_at,
                                      expires_at, signup_email)
           SELECT %s, %s, %s, %s, %s, %s, %s, n, n + %s, %s FROM (SELECT yb_now() AS n) AS now
           RETURNING expires_at""",
        (rid, h, None if user is None else user[0], "SIGNUP" if user is None else "LOGIN",
         hashlib.sha256(link_token).digest(), code_mac(k_session, rid, code), handle_hash(k_session, handle),
         LOGIN_TTL, email if user is None else None),
    ).fetchone()  # fmt: skip
    assert row is not None
    expires_at: datetime = row[0]
    if user is None:
        template, to, lang, uid = "signup_code", email, locale or "en", None
    else:
        template = "login_suspended" if user[1] == "SUSPENDED" else "login_code"
        to, lang, uid = str(user[2]), str(user[3] or locale or "en"), UUID(str(user[0]))
    payload: dict[str, str] = {"to": to, "locale": lang, "expires_at": ts(expires_at)}
    if template != "login_suspended":
        payload["code"] = code  # SEC-L2: a suspended account is told so instead of getting a code
        payload["link"] = f"{app_origin}/auth/verify#t={b64(link_token)}"  # SEC-L9: the token is in the fragment
    outbox.enqueue(tx, channel="EMAIL", user_id=uid, template=template, payload=payload,
                   dedupe_key=f"login-request:{rid}")  # fmt: skip
    return LoginStarted(handle, expires_at)


# --- verification (code and link) -------------------------------------------------------------------------------


class Verdict(StrEnum):
    WRONG = "WRONG"  # counted and committed; answer TOKEN_INVALID
    SUSPENDED = "SUSPENDED"  # the request is consumed; answer ACCOUNT_SUSPENDED
    SIGNED_IN = "SIGNED_IN"
    SIGNUP_REQUIRED = "SIGNUP_REQUIRED"


@dataclass(frozen=True, slots=True)
class Verified:
    verdict: Verdict
    session: NewSession | None = None
    csrf_token: str | None = None
    user_id: UUID | None = None
    staff_role: str | None = None
    signup_ticket: str | None = None
    ticket_expires_at: datetime | None = None
    email: str | None = None


def count_wrong(
    tx: Tx, request_id: UUID, email_h: bytes, ip_digest: str | None, rate_limits: RateLimits = DEFAULTS
) -> None:
    """A wrong code: per request (5), per address (10/h) and per IP (30/h); committed by the caller. The first
    failure of an address in an hour is audited (SEC-AL2: code failures aggregated per hour and key)."""
    addr_key = f"code-wrong:addr-h:{email_h.hex()}"
    keys = [rate_limits.limit("code_wrong.address_hour", addr_key)]
    if ip_digest is not None:
        keys.append(rate_limits.limit("code_wrong.ip_hour", f"code-wrong:ip-h:{ip_digest}"))
    limits.add(tx, keys)
    tx.execute(
        """UPDATE login_request SET wrong_attempts = wrong_attempts + 1
            WHERE id = %s AND consumed_at IS NULL AND wrong_attempts < %s""",
        (request_id, MAX_WRONG_PER_REQUEST),
    )
    first = tx.execute(
        "SELECT count FROM rate_counter WHERE key = %s ORDER BY window_start DESC LIMIT 1", (addr_key,)
    ).fetchone()
    if first is not None and int(first[0]) == 1:
        audit.append(tx, actor_kind="SYSTEM", action="LOGIN_CODE_FAILURES", target_type="login_request",
                     target_id=request_id, details={"window": "PT1H"})  # fmt: skip


def _is_new_device_class(tx: Tx, user_id: UUID, summary: str | None) -> bool:
    if summary is None:
        return False
    row = tx.execute(
        """SELECT count(*) > 0, count(*) FILTER (WHERE user_agent_summary = %s) = 0
             FROM user_session WHERE user_id = %s""",
        (summary, user_id),
    ).fetchone()
    return row is not None and bool(row[0]) and bool(row[1])


def sign_in(
    tx: Tx,
    k_session: bytes,
    *,
    user_id: UUID,
    staff_role: str | None,
    method: AuthMethod,
    ctx: RequestContext = NO_CONTEXT,
    presented: str | None = None,
    link_other_device: bool = False,
    details: dict[str, str] | None = None,
) -> Verified:
    """A new session after a successful primary authentication (code, link, passkey): the presented session is
    revoked (D-5), the device label and ``ip_hash`` recorded (D-4), ``LOGIN_SUCCEEDED`` audited, and a security
    notice mailed for a cross-device link (SEC-L10) or a new device class (SEC-L14)."""
    revoke_presented(tx, k_session, presented, "REPLACED_AT_LOGIN")
    new_class = _is_new_device_class(tx, user_id, ctx.user_agent_summary)
    ip_h = ctx.ip_hash(tx)
    session = create_session(tx, k_session, user_id=user_id, auth_method=method,
                             user_agent_summary=ctx.user_agent_summary, ip_hash=ip_h,
                             link_other_device=link_other_device)  # fmt: skip
    audit.append(tx, actor_kind=actor_kind(staff_role), actor_id=user_id, action="LOGIN_SUCCEEDED",
                 target_type="user_session", target_id=session.session_id,
                 details={"method": method.value, **(details or {})}, request_id=ctx.request_id, ip_hash=ip_h,
                 user_agent_summary=ctx.user_agent_summary)  # fmt: skip
    template = "login_other_device" if link_other_device else ("login_new_device" if new_class else None)
    if template is not None:
        user = tx.execute("SELECT email, locale FROM app_user WHERE id = %s", (user_id,)).fetchone()
        assert user is not None
        outbox.enqueue(tx, channel="EMAIL", user_id=user_id, template=template,
                       payload={"to": str(user[0]), "locale": str(user[1] or "en"),
                                "device": ctx.user_agent_summary or "unknown device"},
                       dedupe_key=f"login-notice:{session.session_id}")  # fmt: skip
    return Verified(Verdict.SIGNED_IN, session=session, csrf_token=session.csrf_token, user_id=user_id,
                    staff_role=staff_role)  # fmt: skip


def account_state(tx: Tx, user_id: UUID) -> tuple[str, str | None] | None:
    """``(status, active staff role)`` of an account, or ``None``."""
    row = tx.execute(
        """SELECT u.status, (SELECT g.role FROM staff_grant g WHERE g.user_id = u.id AND g.revoked_at IS NULL)
             FROM app_user u WHERE u.id = %s""",
        (user_id,),
    ).fetchone()
    return None if row is None else (str(row[0]), None if row[1] is None else str(row[1]))


def _after_consume(
    tx: Tx,
    k_session: bytes,
    *,
    request_id: UUID,
    email_h: bytes,
    purpose: str,
    user_id: UUID | None,
    signup_email: str | None,
    method: AuthMethod,
    ctx: RequestContext,
    presented: str | None,
    link_other_device: bool = False,
) -> Verified:
    tx.execute(  # SEC-L7: a successful verification consumes every outstanding request of the address
        """UPDATE login_request SET consumed_at = yb_now()
            WHERE email_hash = %s AND purpose IN ('LOGIN','SIGNUP') AND consumed_at IS NULL""",
        (email_h,),
    )
    if purpose == "SIGNUP":
        ticket = b64(secrets.token_bytes(32))
        t = tx.execute(
            """UPDATE login_request SET signup_ticket_hash = %s, signup_ticket_expires_at = yb_now() + %s
                WHERE id = %s RETURNING signup_ticket_expires_at""",
            (_mac(k_session, _TICKET_TAG, ticket.encode("ascii")), SIGNUP_TICKET_TTL, request_id),
        ).fetchone()
        assert t is not None
        return Verified(Verdict.SIGNUP_REQUIRED, signup_ticket=ticket, ticket_expires_at=t[0], email=signup_email)
    assert user_id is not None
    account = account_state(tx, user_id)
    if account is None or account[0] == "DELETED":
        raise TokenInvalid("the code is not valid")
    if account[0] == "SUSPENDED":
        return Verified(Verdict.SUSPENDED)
    return sign_in(tx, k_session, user_id=user_id, staff_role=account[1], method=method, ctx=ctx, presented=presented,
                   link_other_device=link_other_device,
                   details={"other_device": "true"} if link_other_device else None)  # fmt: skip


def verify_login_code(
    tx: Tx,
    k_session: bytes,
    *,
    handle: str | None,
    code: str,
    ip_digest: str,
    ctx: RequestContext = NO_CONTEXT,
    presented: str | None = None,
    rate_limits: RateLimits = DEFAULTS,
) -> Verified:
    """``verifyLoginCode``; see the module docstring. Raises :class:`TokenInvalid` when nothing was counted."""
    if not handle:
        raise TokenInvalid("no login request for this browser")
    row = tx.execute(
        """SELECT id, email_hash, user_id, purpose, code_hmac, wrong_attempts,
                  consumed_at IS NULL AND expires_at > yb_now(), signup_email
             FROM login_request WHERE handle_hash = %s AND purpose IN ('LOGIN','SIGNUP')""",
        (handle_hash(k_session, handle),),
    ).fetchone()
    if row is None or not row[6] or int(row[5]) >= MAX_WRONG_PER_REQUEST:
        raise TokenInvalid("the code is not valid")
    rid, email_h = UUID(str(row[0])), bytes(row[1])
    limits.exceeded(
        tx,
        [
            rate_limits.limit("code_wrong.address_hour", f"code-wrong:addr-h:{email_h.hex()}"),
            rate_limits.limit("code_wrong.ip_hour", f"code-wrong:ip-h:{ip_digest}"),
        ],
    )
    if not hmac.compare_digest(code_mac(k_session, rid, code), bytes(row[4])):
        count_wrong(tx, rid, email_h, ip_digest, rate_limits)
        return Verified(Verdict.WRONG)
    consumed = tx.execute(
        """UPDATE login_request SET consumed_at = yb_now()
            WHERE id = %s AND consumed_at IS NULL AND expires_at > yb_now() AND wrong_attempts < %s RETURNING id""",
        (rid, MAX_WRONG_PER_REQUEST),
    ).fetchone()
    if consumed is None:
        raise TokenInvalid("the code is not valid")
    return _after_consume(tx, k_session, request_id=rid, email_h=email_h, purpose=str(row[3]),
                          user_id=None if row[2] is None else UUID(str(row[2])),
                          signup_email=None if row[7] is None else str(row[7]), method=AuthMethod.EMAIL_CODE,
                          ctx=ctx, presented=presented)  # fmt: skip


@dataclass(frozen=True, slots=True)
class LinkPreview:
    email_masked: str
    purpose: str
    expires_at: datetime
    this_device: bool = False  # M1.5 carry-over 6: the browser holds the login handle of this request


def _link_row(tx: Tx, token: str) -> Any:
    digest = link_token_hash(token)
    if digest is None:
        return None
    return tx.execute(
        """SELECT r.id, r.email_hash, r.user_id, r.purpose, r.handle_hash, r.expires_at, r.signup_email, u.email
             FROM login_request r LEFT JOIN app_user u ON u.id = r.user_id
            WHERE r.token_hash = %s AND r.purpose IN ('LOGIN','SIGNUP') AND r.consumed_at IS NULL
              AND r.expires_at > yb_now() AND r.wrong_attempts < %s""",
        (digest, MAX_WRONG_PER_REQUEST),
    ).fetchone()


def preview_link(
    tx: Tx,
    *,
    token: str,
    ip_digest: str,
    rate_limits: RateLimits = DEFAULTS,
    k_session: bytes | None = None,
    handle: str | None = None,
) -> LinkPreview | None:
    """``previewLoginLink`` (SEC-L9): the masked address the link signs into; consumes nothing. ``None`` (commit, then
    ``TOKEN_INVALID``) for an unknown, used or expired token. ``this_device`` (M1.5 carry-over 6): whether the
    presented ``__Host-yb_login`` handle (HttpOnly; never echoed) is the one of this login request — the same
    comparison ``consumeLoginLink`` makes for SEC-L10, so the page can warn before a cross-device sign-in."""
    limits.consume(tx, [rate_limits.limit("link.ip_hour", f"link:ip-h:{ip_digest}")])
    row = _link_row(tx, token)
    if row is None:
        return None
    address = str(row[6] if row[3] == "SIGNUP" else row[7])
    same = (
        k_session is not None
        and bool(handle)
        and hmac.compare_digest(handle_hash(k_session, handle or ""), bytes(row[4]))
    )
    return LinkPreview(mask(address), str(row[3]), row[5], same)


def consume_link(
    tx: Tx,
    k_session: bytes,
    *,
    token: str,
    handle: str | None,
    ip_digest: str,
    ctx: RequestContext = NO_CONTEXT,
    presented: str | None = None,
    rate_limits: RateLimits = DEFAULTS,
) -> Verified:
    """``consumeLoginLink`` (SEC-L7, SEC-L10): single use, any browser. Verdict ``WRONG`` (committed count) for an
    unknown, used or expired token."""
    limits.consume(tx, [rate_limits.limit("link.ip_hour", f"link:ip-h:{ip_digest}")])
    row = _link_row(tx, token)
    if row is None:
        return Verified(Verdict.WRONG)
    rid = UUID(str(row[0]))
    consumed = tx.execute(
        """UPDATE login_request SET consumed_at = yb_now()
            WHERE id = %s AND consumed_at IS NULL AND expires_at > yb_now() AND wrong_attempts < %s RETURNING id""",
        (rid, MAX_WRONG_PER_REQUEST),
    ).fetchone()
    if consumed is None:  # a concurrent consume won
        return Verified(Verdict.WRONG)
    same_browser = bool(handle) and hmac.compare_digest(handle_hash(k_session, handle or ""), bytes(row[4]))
    return _after_consume(tx, k_session, request_id=rid, email_h=bytes(row[1]), purpose=str(row[3]),
                          user_id=None if row[2] is None else UUID(str(row[2])),
                          signup_email=None if row[6] is None else str(row[6]), method=AuthMethod.EMAIL_LINK,
                          ctx=ctx, presented=presented, link_other_device=not same_browser)  # fmt: skip


# --- sign-up ----------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Registered:
    user_id: UUID
    session: NewSession
    csrf_token: str


def complete_registration(
    tx: Tx,
    k_session: bytes,
    *,
    ticket: str,
    display_name: str,
    locale: str,
    terms_version: str,
    age_threshold: int,
    ctx: RequestContext = NO_CONTEXT,
    presented: str | None = None,
) -> Registered:
    """``completeSignup`` (SEC-S1, SEC-S2; contracts §6.3): a used, expired or unknown ticket, or an address that got
    an account meanwhile → :class:`TokenInvalid`."""
    row = tx.execute(
        """UPDATE login_request SET signup_completed_at = yb_now()
            WHERE signup_ticket_hash = %s AND signup_completed_at IS NULL AND signup_ticket_expires_at > yb_now()
           RETURNING signup_email""",
        (_mac(k_session, _TICKET_TAG, ticket.encode("ascii")),),
    ).fetchone()
    if row is None:
        raise TokenInvalid("the sign-up ticket is not valid")
    email = str(row[0])
    if tx.execute("SELECT 1 FROM app_user WHERE lower(email) = lower(%s)", (email,)).fetchone() is not None:
        raise TokenInvalid("the sign-up ticket is not valid")
    uid = uuid7()
    tx.execute(
        """INSERT INTO app_user (id, email, display_name, locale, status, age_confirmed_at, age_threshold,
                                 terms_version, terms_accepted_at, created_at)
           SELECT %s, %s, %s, %s, 'ACTIVE', n, %s, %s, n, n FROM (SELECT yb_now() AS n) AS now""",
        (uid, email, display_name, locale, age_threshold, terms_version),
    )
    open_member_account(tx, uid)
    revoke_presented(tx, k_session, presented, "REPLACED_AT_LOGIN")
    ip_h = ctx.ip_hash(tx)
    session = create_session(tx, k_session, user_id=uid, auth_method=AuthMethod.EMAIL_CODE,
                             user_agent_summary=ctx.user_agent_summary, ip_hash=ip_h)  # fmt: skip
    audit.append(tx, actor_kind="USER", actor_id=uid, action="SIGNED_UP", target_type="app_user", target_id=uid,
                 details={"terms_version": terms_version, "age_threshold": str(age_threshold)},
                 request_id=ctx.request_id, ip_hash=ip_h, user_agent_summary=ctx.user_agent_summary)  # fmt: skip
    return Registered(uid, session, session.csrf_token)


# --- step-up ----------------------------------------------------------------------------------------------------


def step_up_handle(k_session: bytes, session_id: UUID) -> bytes:
    """The binding of a session-scoped code (step-up, email change) to the session that asked for it."""
    return _mac(k_session, _STEP_UP_HANDLE_TAG, session_id.bytes)


def request_step_up(tx: Tx, k_session: bytes, principal: Principal, *, rate_limits: RateLimits = DEFAULTS) -> datetime:
    """``requestStepUpCode``: an email code to the account address, bound to this session (SEC-UP2); 5/h per
    session (auth §6.2). Returns the code's expiry."""
    limits.consume(tx, [rate_limits.limit("step_up.session_hour", f"step-up:session-h:{principal.session_id}")])
    user = tx.execute("SELECT email, locale FROM app_user WHERE id = %s", (principal.user_id,)).fetchone()
    assert user is not None
    rid, code = uuid7(), new_code()
    row = tx.execute(
        """INSERT INTO login_request (id, email_hash, user_id, purpose, token_hash, code_hmac, handle_hash, created_at,
                                      expires_at)
           SELECT %s, %s, %s, 'STEP_UP', %s, %s, %s, n, n + %s FROM (SELECT yb_now() AS n) AS now
           RETURNING expires_at""",
        (rid, email_hash(k_session, str(user[0])), principal.user_id, hashlib.sha256(secrets.token_bytes(32)).digest(),
         code_mac(k_session, rid, code), step_up_handle(k_session, principal.session_id), LOGIN_TTL),
    ).fetchone()  # fmt: skip
    assert row is not None
    outbox.enqueue(
        tx, channel="EMAIL", user_id=principal.user_id, template="step_up_code",
        payload={"to": str(user[0]), "code": code, "locale": str(user[1] or "en"), "expires_at": ts(row[0])},
        dedupe_key=f"login-request:{rid}",
    )  # fmt: skip
    expires_at: datetime = row[0]
    return expires_at


@dataclass(frozen=True, slots=True)
class SteppedUp:
    verdict: Verdict  # WRONG or SIGNED_IN
    session: NewSession | None = None
    csrf_token: str | None = None


def verify_step_up(
    tx: Tx, k_session: bytes, principal: Principal, *, code: str, ctx: RequestContext = NO_CONTEXT
) -> SteppedUp:
    """``verifyStepUpCode``: the latest step-up code of this session; success consumes it and rotates the session.
    Only ``STEP_UP`` rows count: a login, email-change or staff-enrolment code never steps a session up."""
    handle = step_up_handle(k_session, principal.session_id)
    row = tx.execute(
        """SELECT id, email_hash, code_hmac, wrong_attempts, consumed_at IS NULL AND expires_at > yb_now()
             FROM login_request WHERE handle_hash = %s AND purpose = 'STEP_UP' AND user_id = %s
            ORDER BY created_at DESC, id DESC LIMIT 1""",
        (handle, principal.user_id),
    ).fetchone()
    if row is None or not row[4] or int(row[3]) >= MAX_WRONG_PER_REQUEST:
        raise TokenInvalid("the code is not valid")
    rid = UUID(str(row[0]))
    if not hmac.compare_digest(code_mac(k_session, rid, code), bytes(row[2])):
        count_wrong(tx, rid, bytes(row[1]), None)
        return SteppedUp(Verdict.WRONG)
    consumed = tx.execute(
        """UPDATE login_request SET consumed_at = yb_now()
            WHERE handle_hash = %s AND purpose = 'STEP_UP' AND consumed_at IS NULL AND expires_at > yb_now()
              AND (id <> %s OR wrong_attempts < %s)
           RETURNING id""",
        (handle, rid, MAX_WRONG_PER_REQUEST),
    ).fetchall()
    if rid not in {UUID(str(r[0])) for r in consumed}:
        raise TokenInvalid("the code is not valid")
    new = rotate(tx, k_session, principal, auth_method=AuthMethod.EMAIL_CODE, reason="STEP_UP")
    audit.append(tx, actor_kind=actor_kind(principal), actor_id=principal.user_id, action="STEP_UP",
                 target_type="user_session", target_id=new.session_id,
                 details={"method": AuthMethod.EMAIL_CODE.value}, **ctx.audit(tx))  # fmt: skip
    return SteppedUp(Verdict.SIGNED_IN, session=new, csrf_token=new.csrf_token)


def logout(tx: Tx, principal: Principal, *, ctx: RequestContext = NO_CONTEXT) -> None:
    """SEC-SE7: revoke this session (the API clears the cookie); audited ``LOGOUT``."""
    if revoke(tx, principal.session_id, "LOGOUT"):
        audit.append(tx, actor_kind=actor_kind(principal), actor_id=principal.user_id, action="LOGOUT",
                     target_type="user_session", target_id=principal.session_id, **ctx.audit(tx))  # fmt: skip
