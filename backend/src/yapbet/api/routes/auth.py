"""Router: auth (requestEmailLogin, verifyLoginCode, completeSignup, logout, getSession, requestStepUpCode,
verifyStepUpCode). Owner: stream E (M1.3 integration contracts §2, §3).

Registered once in ``yapbet.api.routes.ROUTERS``; only stream E edits this module. Endpoints use the shared
dependencies of ``yapbet.api.auth`` and the helpers of ``yapbet.api.common``.

Stream E's former local adapters now live in the shared modules (M1.3 integration): ``api.auth.any_reader`` /
``any_writer`` (member **or** staff session), ``api.common.write`` (non-keyed write transaction), ``RATE_LIMITED``
with ``Retry-After`` inside ``api.common.idempotent`` / ``write``, and the keyset cursors in ``api.common.paged``.
"""

from __future__ import annotations

import unicodedata
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator
from starlette.responses import Response

from yapbet.api import auth
from yapbet.api.client_ip import client_ip
from yapbet.api.common import idempotent, read_json, reject_unknown_query, validate, write
from yapbet.api.responses import envelope, json_response
from yapbet.db.tx import Tx
from yapbet.identity import emails, limits, login, users
from yapbet.identity.refusals import AccountSuspended, TokenInvalid
from yapbet.identity.sessions import MEMBER_RECENT_AUTH, STAFF_RECENT_AUTH, AuthMethod, Principal, csrf_token

router = APIRouter(prefix="/api/v1")

LOGIN_COOKIE_MAX_AGE = 900  # SEC-L1
_BIDI = frozenset(chr(c) for c in (*range(0x202A, 0x202F), *range(0x2066, 0x206A)))


# --- helpers ------------------------------------------------------------------------------------------------------


def k_session(request: Request) -> bytes:
    key: bytes = request.app.state.settings.session_key
    return key


def clean_text(value: str) -> str:
    """SEC-X4: NFC, trimmed; control and bidi-override characters refused."""
    text = unicodedata.normalize("NFC", value).strip()
    if any(unicodedata.category(ch) == "Cc" or ch in _BIDI for ch in text):
        raise ValueError("control or bidi-override characters are not allowed")
    return text


def ip_digest(request: Request) -> str:
    """SEC-RL4 key of the client address resolved behind the trusted proxies (M1.5 foundation fix)."""
    return limits.ip_digest(k_session(request), client_ip(request))


def set_login_cookie(response: Response, handle: str) -> None:
    """SEC-L1: ``__Host-yb_login``, ``Secure; HttpOnly; SameSite=Strict; Path=/; Max-Age=900``."""
    response.set_cookie(auth.LOGIN_COOKIE, handle, max_age=LOGIN_COOKIE_MAX_AGE, path="/", secure=True,
                        httponly=True, samesite="strict")  # fmt: skip


def clear_login_cookie(response: Response) -> None:
    response.set_cookie(auth.LOGIN_COOKIE, "", max_age=0, path="/", secure=True, httponly=True, samesite="strict")


def step_up_window(principal: Principal) -> Any:
    return STAFF_RECENT_AUTH if principal.is_staff else MEMBER_RECENT_AUTH


# --- request bodies -----------------------------------------------------------------------------------------------


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class EmailLoginStartRequest(Body):
    email: str = Field(max_length=254)
    locale: Literal["en", "ru"] | None = None

    @field_validator("email")
    @classmethod
    def _email(cls, value: str) -> str:
        try:
            return emails.normalize(value)
        except emails.InvalidEmail as exc:
            raise ValueError(str(exc)) from None


class OneTimeCodeRequest(Body):
    code: str = Field(pattern=r"^[0-9]{8}$")


class SignupRequest(Body):
    signup_ticket: str = Field(min_length=22, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")
    display_name: str = Field(min_length=1, max_length=40)
    locale: Literal["en", "ru"]
    age_confirmed: Literal[True]
    terms_version: str = Field(min_length=1, max_length=32)

    @field_validator("display_name")
    @classmethod
    def _name(cls, value: str) -> str:
        text = clean_text(value)
        if not 1 <= len(text) <= 40:
            raise ValueError("1–40 characters")
        return text


def _new_principal(user_id: Any, session_id: Any, staff_role: str | None, now: datetime) -> Principal:
    return Principal(user_id, session_id, "ACTIVE", staff_role, AuthMethod.EMAIL_CODE, now, b"")


# --- operations ---------------------------------------------------------------------------------------------------


@router.post("/auth/login-requests", dependencies=[Depends(auth.public_writer)])
async def request_email_login(request: Request) -> Response:
    """requestEmailLogin: always ``202`` with the same body (SEC-L1, SEC-L12); limits SEC-L8 → ``429``."""
    reject_unknown_query(request)
    body = validate(EmailLoginStartRequest, await read_json(request))
    key, ipd = k_session(request), ip_digest(request)

    def run(tx: Tx) -> tuple[login.LoginStarted, datetime]:
        started = login.request_login(tx, key, email=body.email, locale=body.locale, ip_digest=ipd)
        return started, tx.now()

    started, now = await write(request, run)
    response = json_response(202, envelope({"expires_at": users.ts(started.expires_at)}, now))
    set_login_cookie(response, started.handle)
    return response


@router.post("/auth/login-requests/verify", dependencies=[Depends(auth.public_writer)])
async def verify_login_code(request: Request) -> Response:
    """verifyLoginCode: a session (``SIGNED_IN``) or a sign-up ticket (``SIGNUP_REQUIRED``)."""
    reject_unknown_query(request)
    body = validate(OneTimeCodeRequest, await read_json(request))
    key, ipd, handle = k_session(request), ip_digest(request), request.cookies.get(auth.LOGIN_COOKIE)

    def run(tx: Tx) -> tuple[login.Verified, dict[str, Any] | None, datetime]:
        result = login.verify_login_code(tx, key, handle=handle, code=body.code, ip_digest=ipd)
        now = tx.now()
        info = None
        if result.verdict is login.Verdict.SIGNED_IN:
            assert result.session is not None and result.csrf_token is not None
            principal = _new_principal(result.user_id, result.session.session_id, result.staff_role, now)
            info = users.session_info(tx, principal, result.csrf_token, now)
        return result, info, now

    result, info, now = await write(request, run)
    if result.verdict is login.Verdict.WRONG:
        raise TokenInvalid("the code is not valid")
    if result.verdict is login.Verdict.SUSPENDED:
        raise AccountSuspended("the account is suspended")
    if result.verdict is login.Verdict.SIGNUP_REQUIRED:
        assert result.ticket_expires_at is not None
        data: dict[str, Any] = {
            "status": "SIGNUP_REQUIRED",
            "signup_ticket": result.signup_ticket,
            "expires_at": users.ts(result.ticket_expires_at),
            "email": result.email,
        }
        response = json_response(200, envelope(data, now))
        clear_login_cookie(response)
        return response
    assert result.session is not None
    response = json_response(200, envelope({"status": "SIGNED_IN", "session": info}, now))
    auth.set_session_cookie(response, result.session.token, result.session.max_age_seconds)
    clear_login_cookie(response)
    return response


@router.post("/auth/signup", dependencies=[Depends(auth.public_writer)])
async def complete_signup(request: Request) -> Response:
    """completeSignup: account, ``MEMBER`` ledger account and session in one transaction (contracts §3.1)."""
    reject_unknown_query(request)
    body = validate(SignupRequest, await read_json(request))
    key = k_session(request)

    def run(tx: Tx) -> tuple[login.Registered, dict[str, Any], datetime]:
        reg = login.complete_registration(
            tx,
            key,
            ticket=body.signup_ticket,
            display_name=body.display_name,
            locale=body.locale,
            terms_version=body.terms_version,
            age_threshold=request.app.state.settings.min_age,
        )  # D14, configured; fmt: skip
        now = tx.now()
        principal = _new_principal(reg.user_id, reg.session.session_id, None, now)
        return reg, users.session_info(tx, principal, reg.csrf_token, now), now

    reg, info, now = await write(request, run)
    response = json_response(201, envelope(info, now))
    auth.set_session_cookie(response, reg.session.token, reg.session.max_age_seconds)
    return response


@router.get("/auth/session")
async def get_session(request: Request, principal: Principal = Depends(auth.any_reader)) -> Response:  # noqa: B008
    """getSession: the caller, the session and its CSRF token (SEC-CS1)."""
    reject_unknown_query(request)
    key, token = k_session(request), request.cookies.get(auth.SESSION_COOKIE, "")

    def run(tx: Tx) -> dict[str, Any]:
        now = tx.now()
        return envelope(users.session_info(tx, principal, csrf_token(key, token) or "", now), now)

    return json_response(200, await write(request, run))


@router.post("/auth/logout")
async def logout(request: Request, principal: Principal = Depends(auth.any_writer)) -> Response:  # noqa: B008
    """logout: revoke the session and clear the cookie (SEC-SE7)."""
    reject_unknown_query(request)
    await write(request, lambda tx: login.logout(tx, principal))
    response = Response(status_code=204)
    auth.clear_session_cookie(response)
    return response


@router.post("/auth/step-up/email-code")
async def request_step_up_code(request: Request, principal: Principal = Depends(auth.any_writer)) -> Response:  # noqa: B008
    """requestStepUpCode: an email code bound to this session; an ``Idempotency-Key`` is honoured if sent."""
    reject_unknown_query(request)
    key = k_session(request)

    def handler(tx: Tx) -> tuple[int, dict[str, Any]]:
        auth.require_active_account(principal)
        return 202, {"expires_at": users.ts(login.request_step_up(tx, key, principal))}

    if request.headers.get("idempotency-key") is not None:
        return await idempotent(request, principal, handler)

    def run(tx: Tx) -> dict[str, Any]:
        _, data = handler(tx)
        return envelope(data, tx.now())

    return json_response(202, await write(request, run))


@router.post("/auth/step-up/email-code/verify")
async def verify_step_up_code(request: Request, principal: Principal = Depends(auth.any_writer)) -> Response:  # noqa: B008
    """verifyStepUpCode: rotates the session (SEC-SE5); the new CSRF token comes from ``getSession``."""
    reject_unknown_query(request)
    body = validate(OneTimeCodeRequest, await read_json(request))
    auth.require_active_account(principal)
    key = k_session(request)

    def run(tx: Tx) -> tuple[login.SteppedUp, datetime]:
        return login.verify_step_up(tx, key, principal, code=body.code), tx.now()

    result, now = await write(request, run)
    if result.verdict is login.Verdict.WRONG:
        raise TokenInvalid("the code is not valid")
    assert result.session is not None
    response = json_response(200, envelope({"step_up_until": users.ts(now + step_up_window(principal))}, now))
    auth.set_session_cookie(response, result.session.token, result.session.max_age_seconds)
    return response
