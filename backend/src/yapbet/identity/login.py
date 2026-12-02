"""Email one-time-code login, sign-up and step-up (auth §3.1, §3.3, §4.3; M1.3 contracts §6.1–§6.3).

Every function runs in the caller's transaction. Codes are 8 digits from ``secrets.randbelow(10**8)``, stored only as
``HMAC(k_session, "yapbet/v1/login-code" ‖ login_request_id ‖ code)`` (SEC-L5), valid 15 minutes by ``yb_now()``
(SEC-L6), single use through one atomic ``UPDATE … WHERE consumed_at IS NULL AND expires_at > yb_now()`` (SEC-L7),
and invalid after 5 wrong attempts (SEC-L8). The link token (SEC-L4) is generated and stored as ``SHA-256(token)``;
its consumption is deferred in M1.3. The code is sent through the transactional outbox (templates ``login_code``,
``signup_code``, ``login_suspended``, ``step_up_code``) and never appears in logs, audit details or responses.

* :func:`request_login` — the same result for known, unknown and suspended addresses (SEC-L1, SEC-L12); only the
  SEC-L8 limits (3 unexpired and 5/h, 10/day per address, 20/h per IP, 300/h overall) produce a refusal, identically
  for every address.
* :func:`verify_login_code` — bound to the ``__Host-yb_login`` handle (SEC-L10). A wrong code is counted
  (per request, per address 10/h, per IP 30/h) and **committed** before the caller answers ``TOKEN_INVALID``; a
  right code consumes every outstanding login request of the address. Known account → a session; unknown → a
  single-use sign-up ticket (revision 0006, contracts §6.3).
* :func:`complete_registration` — the account, its ``MEMBER`` ledger account and the session in one transaction.
* :func:`request_step_up` / :func:`verify_step_up` — an email code bound to the session; success rotates the session
  (SEC-SE5), so ``authenticated_at`` is now.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from uuid import UUID, uuid7

from yapbet.audit import events as audit
from yapbet.db.tx import Tx
from yapbet.identity import limits
from yapbet.identity.emails import email_hash
from yapbet.identity.limits import DAY, HOUR, Limit
from yapbet.identity.refusals import RateLimited, TokenInvalid
from yapbet.identity.sessions import AuthMethod, NewSession, Principal, create_session, revoke, rotate
from yapbet.identity.users import ts
from yapbet.ledger.accounts import open_member_account
from yapbet.notifications import outbox

LOGIN_TTL = timedelta(minutes=15)
SIGNUP_TICKET_TTL = timedelta(minutes=15)
MAX_WRONG_PER_REQUEST = 5
AGE_THRESHOLD = 18  # D14 default; the configured threshold in force is stored with the account (SEC-S2)
LIMITS_PER_ADDRESS_HOUR = 5
LIMITS_PER_ADDRESS_DAY = 10
LIMITS_PER_IP_HOUR = 20
LIMITS_GLOBAL_HOUR = 300
MAX_UNEXPIRED_PER_ADDRESS = 3
WRONG_PER_ADDRESS_HOUR = 10
WRONG_PER_IP_HOUR = 30
STEP_UP_PER_SESSION_HOUR = 5

_CODE_TAG = b"yapbet/v1/login-code"
_HANDLE_TAG = b"yapbet/v1/login-handle"
_STEP_UP_HANDLE_TAG = b"yapbet/v1/step-up-handle"
_TICKET_TAG = b"yapbet/v1/signup-ticket"


def _mac(k_session: bytes, tag: bytes, data: bytes) -> bytes:
    return hmac.new(k_session, tag + data, hashlib.sha256).digest()


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _code_mac(k_session: bytes, request_id: UUID, code: str) -> bytes:
    return _mac(k_session, _CODE_TAG, request_id.bytes + code.encode("ascii"))


def handle_hash(k_session: bytes, handle: str) -> bytes:
    return _mac(k_session, _HANDLE_TAG, handle.encode("utf-8"))


def _new_code() -> str:
    return f"{secrets.randbelow(10**8):08d}"


# --- login request ----------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class LoginStarted:
    handle: str  # the __Host-yb_login cookie value (128 bits)
    expires_at: datetime


def request_login(tx: Tx, k_session: bytes, *, email: str, locale: str | None, ip_digest: str) -> LoginStarted:
    """``requestEmailLogin`` (``email`` already normalised, SEC-L3)."""
    h = email_hash(k_session, email)
    limits.consume(
        tx,
        [
            Limit(f"login:addr-h:{h.hex()}", HOUR, LIMITS_PER_ADDRESS_HOUR),
            Limit(f"login:addr-d:{h.hex()}", DAY, LIMITS_PER_ADDRESS_DAY),
            Limit(f"login:ip-h:{ip_digest}", HOUR, LIMITS_PER_IP_HOUR),
            Limit("login:global-h", HOUR, LIMITS_GLOBAL_HOUR),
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
    rid, handle, code = uuid7(), _b64(secrets.token_bytes(16)), _new_code()
    link_token = secrets.token_bytes(32)  # SEC-L4: stored hashed; the link flow itself is deferred (contracts §6.1)
    row = tx.execute(
        """INSERT INTO login_request (id, email_hash, user_id, purpose, token_hash, code_hmac, handle_hash, created_at,
                                      expires_at, signup_email)
           SELECT %s, %s, %s, %s, %s, %s, %s, n, n + %s, %s FROM (SELECT yb_now() AS n) AS now
           RETURNING expires_at""",
        (rid, h, None if user is None else user[0], "SIGNUP" if user is None else "LOGIN",
         hashlib.sha256(link_token).digest(), _code_mac(k_session, rid, code), handle_hash(k_session, handle),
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
    outbox.enqueue(tx, channel="EMAIL", user_id=uid, template=template, payload=payload,
                   dedupe_key=f"login-request:{rid}")  # fmt: skip
    return LoginStarted(handle, expires_at)


# --- code verification ------------------------------------------------------------------------------------------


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


def _count_wrong(tx: Tx, k_session: bytes, request_id: UUID, email_h: bytes, ip_digest: str | None) -> None:
    keys = [Limit(f"code-wrong:addr-h:{email_h.hex()}", HOUR, WRONG_PER_ADDRESS_HOUR)]
    if ip_digest is not None:
        keys.append(Limit(f"code-wrong:ip-h:{ip_digest}", HOUR, WRONG_PER_IP_HOUR))
    limits.add(tx, keys)
    tx.execute(
        """UPDATE login_request SET wrong_attempts = wrong_attempts + 1
            WHERE id = %s AND consumed_at IS NULL AND wrong_attempts < %s""",
        (request_id, MAX_WRONG_PER_REQUEST),
    )


def _session(tx: Tx, k_session: bytes, user_id: UUID) -> tuple[NewSession, str]:
    created = create_session(tx, k_session, user_id=user_id, auth_method=AuthMethod.EMAIL_CODE)
    return created, created.csrf_token


def verify_login_code(tx: Tx, k_session: bytes, *, handle: str | None, code: str, ip_digest: str) -> Verified:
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
            Limit(f"code-wrong:addr-h:{email_h.hex()}", HOUR, WRONG_PER_ADDRESS_HOUR),
            Limit(f"code-wrong:ip-h:{ip_digest}", HOUR, WRONG_PER_IP_HOUR),
        ],
    )
    if not hmac.compare_digest(_code_mac(k_session, rid, code), bytes(row[4])):
        _count_wrong(tx, k_session, rid, email_h, ip_digest)
        return Verified(Verdict.WRONG)
    consumed = tx.execute(
        """UPDATE login_request SET consumed_at = yb_now()
            WHERE id = %s AND consumed_at IS NULL AND expires_at > yb_now() AND wrong_attempts < %s RETURNING id""",
        (rid, MAX_WRONG_PER_REQUEST),
    ).fetchone()
    if consumed is None:
        raise TokenInvalid("the code is not valid")
    tx.execute(  # SEC-L7: a successful verification consumes every outstanding request of the address
        """UPDATE login_request SET consumed_at = yb_now()
            WHERE email_hash = %s AND purpose IN ('LOGIN','SIGNUP') AND consumed_at IS NULL""",
        (email_h,),
    )
    if row[3] == "SIGNUP":
        ticket = _b64(secrets.token_bytes(32))
        t = tx.execute(
            """UPDATE login_request SET signup_ticket_hash = %s, signup_ticket_expires_at = yb_now() + %s
                WHERE id = %s RETURNING signup_ticket_expires_at""",
            (_mac(k_session, _TICKET_TAG, ticket.encode("ascii")), SIGNUP_TICKET_TTL, rid),
        ).fetchone()
        assert t is not None
        return Verified(Verdict.SIGNUP_REQUIRED, signup_ticket=ticket, ticket_expires_at=t[0], email=str(row[7]))
    user_id = UUID(str(row[2]))
    user = tx.execute(
        """SELECT u.status, (SELECT g.role FROM staff_grant g WHERE g.user_id = u.id AND g.revoked_at IS NULL)
             FROM app_user u WHERE u.id = %s""",
        (user_id,),
    ).fetchone()
    if user is None or user[0] == "DELETED":
        raise TokenInvalid("the code is not valid")
    if user[0] == "SUSPENDED":
        return Verified(Verdict.SUSPENDED)
    session, token = _session(tx, k_session, user_id)
    role = None if user[1] is None else str(user[1])
    audit.append(tx, actor_kind="USER" if role is None else "STAFF", actor_id=user_id, action="LOGIN_SUCCEEDED",
                 target_type="user_session", target_id=session.session_id,
                 details={"method": AuthMethod.EMAIL_CODE.value})  # fmt: skip
    return Verified(Verdict.SIGNED_IN, session=session, csrf_token=token, user_id=user_id, staff_role=role)


# --- sign-up ----------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Registered:
    user_id: UUID
    session: NewSession
    csrf_token: str


def complete_registration(
    tx: Tx, k_session: bytes, *, ticket: str, display_name: str, locale: str, terms_version: str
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
        (uid, email, display_name, locale, AGE_THRESHOLD, terms_version),
    )
    open_member_account(tx, uid)
    session, token = _session(tx, k_session, uid)
    audit.append(tx, actor_kind="USER", actor_id=uid, action="SIGNED_UP", target_type="app_user", target_id=uid,
                 details={"terms_version": terms_version, "age_threshold": str(AGE_THRESHOLD)})  # fmt: skip
    return Registered(uid, session, token)


# --- step-up ----------------------------------------------------------------------------------------------------


def _step_up_handle(k_session: bytes, session_id: UUID) -> bytes:
    return _mac(k_session, _STEP_UP_HANDLE_TAG, session_id.bytes)


def request_step_up(tx: Tx, k_session: bytes, principal: Principal) -> datetime:
    """``requestStepUpCode``: an email code to the account address, bound to this session (SEC-UP2); 5/h per
    session (auth §6.2). Returns the code's expiry."""
    limits.consume(tx, [Limit(f"step-up:session-h:{principal.session_id}", HOUR, STEP_UP_PER_SESSION_HOUR)])
    user = tx.execute("SELECT email, locale FROM app_user WHERE id = %s", (principal.user_id,)).fetchone()
    assert user is not None
    rid, code = uuid7(), _new_code()
    row = tx.execute(
        """INSERT INTO login_request (id, email_hash, user_id, purpose, token_hash, code_hmac, handle_hash, created_at,
                                      expires_at)
           SELECT %s, %s, %s, 'STEP_UP', %s, %s, %s, n, n + %s FROM (SELECT yb_now() AS n) AS now
           RETURNING expires_at""",
        (rid, email_hash(k_session, str(user[0])), principal.user_id, hashlib.sha256(secrets.token_bytes(32)).digest(),
         _code_mac(k_session, rid, code), _step_up_handle(k_session, principal.session_id), LOGIN_TTL),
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


def verify_step_up(tx: Tx, k_session: bytes, principal: Principal, *, code: str) -> SteppedUp:
    """``verifyStepUpCode``: the latest step-up code of this session; success consumes it and rotates the session."""
    handle = _step_up_handle(k_session, principal.session_id)
    row = tx.execute(
        """SELECT id, email_hash, code_hmac, wrong_attempts, consumed_at IS NULL AND expires_at > yb_now()
             FROM login_request WHERE handle_hash = %s AND purpose = 'STEP_UP' AND user_id = %s
            ORDER BY created_at DESC, id DESC LIMIT 1""",
        (handle, principal.user_id),
    ).fetchone()
    if row is None or not row[4] or int(row[3]) >= MAX_WRONG_PER_REQUEST:
        raise TokenInvalid("the code is not valid")
    rid = UUID(str(row[0]))
    if not hmac.compare_digest(_code_mac(k_session, rid, code), bytes(row[2])):
        _count_wrong(tx, k_session, rid, bytes(row[1]), None)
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
    token = new.csrf_token
    audit.append(tx, actor_kind="STAFF" if principal.is_staff else "USER", actor_id=principal.user_id,
                 action="STEP_UP", target_type="user_session", target_id=new.session_id,
                 details={"method": AuthMethod.EMAIL_CODE.value})  # fmt: skip
    return SteppedUp(Verdict.SIGNED_IN, session=new, csrf_token=token)


def logout(tx: Tx, principal: Principal) -> None:
    """SEC-SE7: revoke this session (the API clears the cookie)."""
    revoke(tx, principal.session_id, "LOGOUT")
