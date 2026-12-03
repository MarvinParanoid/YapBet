"""Router: auth — email login (code and link), sign-up, session, logout, session list and revocation, step-up and
passkeys. Owner: stream A (M1.5 integration contracts §2, §3; the M1.3 operations re-owned from stream E).

Operations: requestEmailLogin, verifyLoginCode, previewLoginLink, consumeLoginLink, completeSignup, getSession,
logout, logoutEverywhere, listSessions, revokeSession, requestStepUpCode, verifyStepUpCode, beginPasskeyRegistration,
finishPasskeyRegistration, beginPasskeyAuthentication, finishPasskeyAuthentication, listPasskeys, deletePasskey.

Every login path revokes the session cookie the browser presents (SEC-SE5 / defect D-5) and records the device label
and ``ip_hash`` (defect D-4); every audit event carries the request context (``X-Request-Id``, monthly ``ip_hash``,
device label; SEC-AL1). Wrong codes, unknown link tokens and failed passkey ceremonies are counted (or their
challenge consumed) in a transaction that **commits** before the error is returned.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Callable
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator
from starlette.responses import Response

from yapbet.api import auth
from yapbet.api.client_ip import client_ip
from yapbet.api.common import idempotent, paged, read_json, reject_unknown_query, validate, write
from yapbet.api.responses import envelope, json_response
from yapbet.audit import events as audit
from yapbet.db.tx import Tx
from yapbet.identity import emails, login, passkeys, sessions, staff_passkeys, users
from yapbet.identity.ip_hashing import RequestContext
from yapbet.identity.refusals import AccountSuspended, PasskeyVerificationFailed, StaffEnrolmentRequired, TokenInvalid
from yapbet.identity.sessions import MEMBER_RECENT_AUTH, STAFF_RECENT_AUTH, AuthMethod, Principal, csrf_token
from yapbet.identity.user_agent import summarize
from yapbet.logging import request_id_var
from yapbet.platform import limits
from yapbet.platform.errors import ProblemError
from yapbet.platform.limits import RateLimits

router = APIRouter(prefix="/api/v1")

LOGIN_COOKIE_MAX_AGE = 900  # SEC-L1
_BIDI = frozenset(chr(c) for c in (*range(0x202A, 0x202F), *range(0x2066, 0x206A)))


# --- helpers ------------------------------------------------------------------------------------------------------


def k_session(request: Request) -> bytes:
    key: bytes = request.app.state.settings.session_key
    return key


def rate_limits(request: Request) -> RateLimits:
    rl: RateLimits = request.app.state.rate_limits
    return rl


def context(request: Request) -> RequestContext:
    """SEC-AL1 request context: the request id, the client IP behind the trusted proxies (only ever hashed) and the
    coarse device label."""
    rid = request_id_var.get()
    try:
        request_id = UUID(rid) if rid else None
    except ValueError:
        request_id = None
    return RequestContext(request_id, client_ip(request), summarize(request.headers.get("user-agent")))


def presented_session(request: Request) -> str | None:
    """The session token the browser presents (revoked at login: SEC-SE5, D-5)."""
    return request.cookies.get(auth.SESSION_COOKIE)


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


def new_principal(user_id: Any, session_id: Any, staff_role: str | None, now: datetime,
                  method: AuthMethod = AuthMethod.EMAIL_CODE) -> Principal:  # fmt: skip
    return Principal(user_id, session_id, "ACTIVE", staff_role, method, now, b"")


def audit_action(tx: Tx, principal: Principal, action: str, *, target_type: str, target_id: UUID,
                 ctx: RequestContext, details: dict[str, Any] | None = None) -> None:  # fmt: skip
    audit.append(tx, actor_kind=login.actor_kind(principal), actor_id=principal.user_id, action=action,
                 target_type=target_type, target_id=target_id, details=details, **ctx.audit(tx))  # fmt: skip


async def optional_key(request: Request, principal: Principal, status: int, fn: Callable[[Tx], Any]) -> Response:
    """A write whose ``Idempotency-Key`` is optional (naturally idempotent operations, api.md §5)."""
    if request.headers.get("idempotency-key") is not None:
        return await idempotent(request, principal, lambda tx: (status, fn(tx)))

    def run(tx: Tx) -> dict[str, Any]:
        return envelope(fn(tx), tx.now())

    return json_response(status, await write(request, run))


async def no_content(request: Request, principal: Principal, fn: Callable[[Tx], None]) -> Response:
    """A naturally idempotent ``204`` write (the key is optional)."""
    if request.headers.get("idempotency-key") is None:
        await write(request, fn)
        return Response(status_code=204)

    def handler(tx: Tx) -> tuple[int, None]:
        fn(tx)
        return 204, None

    replayed = (await idempotent(request, principal, handler)).headers.get("Idempotent-Replayed")
    return Response(status_code=204, headers={"Idempotent-Replayed": replayed} if replayed else None)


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


class LoginLinkRequest(Body):
    token: str = Field(min_length=43, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")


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


class PasskeyRegistrationFinishRequest(Body):
    ceremony_id: UUID = Field(strict=False)
    credential: dict[str, Any]
    name: str | None = Field(default=None, max_length=40)

    @field_validator("name")
    @classmethod
    def _label(cls, value: str | None) -> str | None:
        return None if value is None else clean_text(value)


class PasskeyAuthenticationBeginRequest(Body):
    purpose: Literal["LOGIN", "STEP_UP"]


class PasskeyAuthenticationFinishRequest(Body):
    ceremony_id: UUID = Field(strict=False)
    credential: dict[str, Any]


def _rp(request: Request) -> passkeys.RelyingParty:
    settings = request.app.state.settings
    return passkeys.RelyingParty(settings.webauthn_rp_id, settings.webauthn_origin)


# --- email login and sign-up --------------------------------------------------------------------------------------


@router.post("/auth/login-requests", dependencies=[Depends(auth.public_writer)])
async def request_email_login(request: Request) -> Response:
    """requestEmailLogin: always ``202`` with the same body (SEC-L1, SEC-L12); limits SEC-L8 → ``429``."""
    reject_unknown_query(request)
    body = validate(EmailLoginStartRequest, await read_json(request))
    key, ipd, rl = k_session(request), ip_digest(request), rate_limits(request)
    origin = request.app.state.settings.app_origin

    def run(tx: Tx) -> tuple[login.LoginStarted, datetime]:
        started = login.request_login(tx, key, email=body.email, locale=body.locale, ip_digest=ipd,
                                      app_origin=origin, rate_limits=rl)  # fmt: skip
        return started, tx.now()

    started, now = await write(request, run)
    response = json_response(202, envelope({"expires_at": users.ts(started.expires_at)}, now))
    set_login_cookie(response, started.handle)
    return response


def _login_response(result: login.Verified, info: dict[str, Any] | None, now: datetime) -> Response:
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


def _session_info(tx: Tx, result: login.Verified, now: datetime, method: AuthMethod) -> dict[str, Any] | None:
    if result.verdict is not login.Verdict.SIGNED_IN:
        return None
    assert result.session is not None and result.csrf_token is not None
    principal = new_principal(result.user_id, result.session.session_id, result.staff_role, now, method)
    return users.session_info(tx, principal, result.csrf_token, now)


@router.post("/auth/login-requests/verify", dependencies=[Depends(auth.public_writer)])
async def verify_login_code(request: Request) -> Response:
    """verifyLoginCode: a session (``SIGNED_IN``) or a sign-up ticket (``SIGNUP_REQUIRED``)."""
    reject_unknown_query(request)
    body = validate(OneTimeCodeRequest, await read_json(request))
    key, ipd, handle = k_session(request), ip_digest(request), request.cookies.get(auth.LOGIN_COOKIE)
    ctx, presented, rl = context(request), presented_session(request), rate_limits(request)

    def run(tx: Tx) -> tuple[login.Verified, dict[str, Any] | None, datetime]:
        result = login.verify_login_code(tx, key, handle=handle, code=body.code, ip_digest=ipd, ctx=ctx,
                                         presented=presented, rate_limits=rl)  # fmt: skip
        now = tx.now()
        return result, _session_info(tx, result, now, AuthMethod.EMAIL_CODE), now

    return _login_response(*await write(request, run))


@router.post("/auth/login-links/preview", dependencies=[Depends(auth.public_writer)])
async def preview_login_link(request: Request) -> Response:
    """previewLoginLink (SEC-L9): the masked address; nothing consumed; 30/h per IP."""
    reject_unknown_query(request)
    body = validate(LoginLinkRequest, await read_json(request))
    ipd, rl = ip_digest(request), rate_limits(request)
    key, handle = k_session(request), request.cookies.get(auth.LOGIN_COOKIE)

    def run(tx: Tx) -> tuple[login.LinkPreview | None, datetime]:
        found = login.preview_link(tx, token=body.token, ip_digest=ipd, rate_limits=rl, k_session=key, handle=handle)
        return found, tx.now()

    preview, now = await write(request, run)
    if preview is None:
        raise TokenInvalid("the link is not valid")
    data = {"email_masked": preview.email_masked, "purpose": preview.purpose,
            "expires_at": users.ts(preview.expires_at), "this_device": preview.this_device}  # fmt: skip
    return json_response(200, envelope(data, now))


@router.post("/auth/login-links/consume", dependencies=[Depends(auth.public_writer)])
async def consume_login_link(request: Request) -> Response:
    """consumeLoginLink (SEC-L7, SEC-L10): single use, any browser; a browser without the matching login handle gets a
    session labelled as a cross-device link login and the account a security notice."""
    reject_unknown_query(request)
    body = validate(LoginLinkRequest, await read_json(request))
    key, ipd, handle = k_session(request), ip_digest(request), request.cookies.get(auth.LOGIN_COOKIE)
    ctx, presented, rl = context(request), presented_session(request), rate_limits(request)

    def run(tx: Tx) -> tuple[login.Verified, dict[str, Any] | None, datetime]:
        result = login.consume_link(tx, key, token=body.token, handle=handle, ip_digest=ipd, ctx=ctx,
                                    presented=presented, rate_limits=rl)  # fmt: skip
        now = tx.now()
        return result, _session_info(tx, result, now, AuthMethod.EMAIL_LINK), now

    return _login_response(*await write(request, run))


@router.post("/auth/signup", dependencies=[Depends(auth.public_writer)])
async def complete_signup(request: Request) -> Response:
    """completeSignup: account, ``MEMBER`` ledger account and session in one transaction (contracts §3.1); the sign-up
    must accept exactly the configured terms version (``YAPBET_TERMS_VERSION``; unchecked when unset outside
    production, M1.5 contracts §5.5)."""
    reject_unknown_query(request)
    body = validate(SignupRequest, await read_json(request))
    settings = request.app.state.settings
    if settings.terms_version and body.terms_version != settings.terms_version:
        raise ProblemError(400, "VALIDATION_FAILED", "The terms version is not the current one.",
                           errors=[{"pointer": "/terms_version", "code": "NOT_ALLOWED",
                                    "message": "accept the current terms version"}])  # fmt: skip
    key, ctx, presented = k_session(request), context(request), presented_session(request)

    def run(tx: Tx) -> tuple[login.Registered, dict[str, Any], datetime]:
        reg = login.complete_registration(
            tx,
            key,
            ticket=body.signup_ticket,
            display_name=body.display_name,
            locale=body.locale,
            terms_version=body.terms_version,
            age_threshold=settings.min_age,
            ctx=ctx,
            presented=presented,
        )  # D14, configured; fmt: skip
        now = tx.now()
        principal = new_principal(reg.user_id, reg.session.session_id, None, now)
        return reg, users.session_info(tx, principal, reg.csrf_token, now), now

    reg, info, now = await write(request, run)
    response = json_response(201, envelope(info, now))
    auth.set_session_cookie(response, reg.session.token, reg.session.max_age_seconds)
    return response


# --- session ------------------------------------------------------------------------------------------------------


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
    ctx = context(request)
    await write(request, lambda tx: login.logout(tx, principal, ctx=ctx))
    response = Response(status_code=204)
    auth.clear_session_cookie(response)
    return response


@router.post("/auth/sessions/revoke-all")
async def logout_everywhere(request: Request, principal: Principal = Depends(auth.any_writer)) -> Response:  # noqa: B008
    """logoutEverywhere (SEC-SE6): every session of the caller, this one included; the cookie is cleared."""
    reject_unknown_query(request)
    ctx = context(request)

    def run(tx: Tx) -> None:
        count = sessions.revoke_all(tx, principal.user_id, "LOGOUT_EVERYWHERE")
        audit_action(tx, principal, "LOGOUT_EVERYWHERE", target_type="app_user", target_id=principal.user_id, ctx=ctx,
                     details={"sessions_revoked": str(count)})  # fmt: skip

    response = await no_content(request, principal, run)
    auth.clear_session_cookie(response)
    return response


def _session_cursor(after: list[str] | None) -> tuple[datetime, UUID] | None:
    if after is None or len(after) != 2:
        return None
    return datetime.fromisoformat(after[0]), UUID(after[1])


@router.get("/auth/sessions")
async def list_sessions(request: Request, principal: Principal = Depends(auth.any_reader)) -> Response:  # noqa: B008
    """listSessions (SEC-SE6): live sessions, newest first, with the device label and the current mark."""

    def page(tx: Tx, limit: int, after: list[str] | None, now: datetime) -> Any:
        rows = sessions.list_live(tx, principal.user_id, limit=limit + 1, after=_session_cursor(after))
        shown = rows[:limit]
        data = [users.session_row_json(s, current=principal.session_id, now=now) for s in shown]
        nxt = [shown[-1].created_at.isoformat(), str(shown[-1].session_id)] if len(rows) > limit else None
        return data, nxt

    return await paged(request, principal, "listSessions", {}, page,
                       before=lambda _tx: auth.require_active_account(principal))  # fmt: skip


@router.delete("/auth/sessions/{session_id}")
async def revoke_session(request: Request, session_id: UUID,
                         principal: Principal = Depends(auth.any_writer)) -> Response:  # noqa: B008  # fmt: skip
    """revokeSession (SEC-SE6): one of the caller's live sessions (CSRF, no step-up); anything else → ``404``."""
    reject_unknown_query(request)
    ctx = context(request)

    def run(tx: Tx) -> None:
        if not sessions.revoke_own(tx, principal.user_id, session_id, "REVOKED_BY_USER"):
            raise auth.not_found()
        audit_action(tx, principal, "SESSION_REVOKED", target_type="user_session", target_id=session_id, ctx=ctx)

    response = await no_content(request, principal, run)
    if session_id == principal.session_id:
        auth.clear_session_cookie(response)
    return response


# --- email step-up ------------------------------------------------------------------------------------------------


@router.post("/auth/step-up/email-code")
async def request_step_up_code(request: Request, principal: Principal = Depends(auth.any_writer)) -> Response:  # noqa: B008
    """requestStepUpCode: an email code bound to this session; an ``Idempotency-Key`` is honoured if sent."""
    reject_unknown_query(request)
    key, rl = k_session(request), rate_limits(request)

    def handler(tx: Tx) -> dict[str, Any]:
        auth.require_active_account(principal)
        return {"expires_at": users.ts(login.request_step_up(tx, key, principal, rate_limits=rl))}

    return await optional_key(request, principal, 202, handler)


@router.post("/auth/step-up/email-code/verify")
async def verify_step_up_code(request: Request, principal: Principal = Depends(auth.any_writer)) -> Response:  # noqa: B008
    """verifyStepUpCode: rotates the session (SEC-SE5); the new CSRF token comes from ``getSession``."""
    reject_unknown_query(request)
    body = validate(OneTimeCodeRequest, await read_json(request))
    auth.require_active_account(principal)
    key, ctx = k_session(request), context(request)

    def run(tx: Tx) -> tuple[login.SteppedUp, datetime]:
        return login.verify_step_up(tx, key, principal, code=body.code, ctx=ctx), tx.now()

    result, now = await write(request, run)
    if result.verdict is login.Verdict.WRONG:
        raise TokenInvalid("the code is not valid")
    assert result.session is not None
    response = json_response(200, envelope({"step_up_until": users.ts(now + step_up_window(principal))}, now))
    auth.set_session_cookie(response, result.session.token, result.session.max_age_seconds)
    return response


# --- passkeys -----------------------------------------------------------------------------------------------------


@router.post("/auth/passkeys/registration/begin")
async def begin_passkey_registration(request: Request,
                                     principal: Principal = Depends(auth.any_writer)) -> Response:  # noqa: B008  # fmt: skip
    """beginPasskeyRegistration (SEC-PK3): recent authentication; staff also need the operator-issued enrolment code in
    ``X-Staff-Enrolment-Code`` (DEC-4; a missing or wrong code → ``403 STAFF_ENROLMENT_CODE_INVALID``, counted). The
    staff path always runs without an idempotency record so that a wrong code is counted."""
    reject_unknown_query(request)
    auth.require_active_account(principal)
    key, ipd, rl, rp = k_session(request), ip_digest(request), rate_limits(request), _rp(request)
    code = request.headers.get(staff_passkeys.HEADER)

    def handler(tx: Tx) -> dict[str, Any]:
        auth.require_step_up(principal, tx.now())
        return passkeys.begin_registration(tx, principal, rp, rate_limits=rl)

    if not principal.is_staff:
        return await optional_key(request, principal, 200, handler)

    def staff_run(tx: Tx) -> dict[str, Any] | None:
        now = tx.now()
        auth.require_step_up(principal, now)
        if not staff_passkeys.consume(tx, key, principal, code=code, ip_digest=ipd, rate_limits=rl):
            return None
        return envelope(passkeys.begin_registration(tx, principal, rp, rate_limits=rl), now)

    body = await write(request, staff_run)
    if body is None:
        raise StaffEnrolmentRequired("Staff passkey enrolment needs a valid operator-issued enrolment code.")
    return json_response(200, body)


@router.post("/auth/passkeys/registration/finish")
async def finish_passkey_registration(request: Request,
                                      principal: Principal = Depends(auth.any_writer)) -> Response:  # noqa: B008  # fmt: skip
    """finishPasskeyRegistration: verified by py_webauthn (UV required for staff); rotates the session (SEC-SE5)."""
    reject_unknown_query(request)
    raw = await read_json(request)
    body = validate(PasskeyRegistrationFinishRequest, raw)
    key, ctx, rp = k_session(request), context(request), _rp(request)
    rotated: list[sessions.NewSession] = []

    def handler(tx: Tx) -> tuple[int, dict[str, Any]]:
        auth.require_active_account(principal)
        auth.require_step_up(principal, tx.now())
        done = passkeys.finish_registration(tx, key, principal, rp, ceremony_id=body.ceremony_id,
                                            credential=body.credential, name=body.name, ctx=ctx)  # fmt: skip
        rotated.append(done.session)
        return 201, done.passkey

    response = await idempotent(request, principal, handler, body=raw)
    if rotated:
        auth.set_session_cookie(response, rotated[0].token, rotated[0].max_age_seconds)
    return response


@router.post("/auth/passkeys/authentication/begin")
async def begin_passkey_authentication(request: Request) -> Response:
    """beginPasskeyAuthentication: ``LOGIN`` without a session (Origin only), ``STEP_UP`` with session and CSRF."""
    await auth.public_writer(request)  # SEC-CS2 first (api.md §3.2), for both purposes
    reject_unknown_query(request)
    body = validate(PasskeyAuthenticationBeginRequest, await read_json(request))
    principal: Principal | None = None
    if body.purpose == "STEP_UP":
        principal = await auth.any_writer(request)
        auth.require_active_account(principal)
    ipd, rl, rp = ip_digest(request), rate_limits(request), _rp(request)

    def run(tx: Tx) -> dict[str, Any]:
        options = passkeys.begin_authentication(tx, rp, principal=principal, ip_digest=ipd, rate_limits=rl)
        return envelope(options, tx.now())

    return json_response(200, await write(request, run))


@router.post("/auth/passkeys/authentication/finish")
async def finish_passkey_authentication(request: Request) -> Response:
    """finishPasskeyAuthentication: login (a new session; the presented one is revoked) or step-up (the session is
    rotated with ``auth_method = PASSKEY``). Failures consume the challenge and answer
    ``PASSKEY_VERIFICATION_FAILED``."""
    await auth.public_writer(request)  # SEC-CS2 first (api.md §3.2), for both purposes
    reject_unknown_query(request)
    body = validate(PasskeyAuthenticationFinishRequest, await read_json(request))
    purpose = await write(request, lambda tx: passkeys.ceremony_purpose(tx, body.ceremony_id))
    principal: Principal | None = None
    if purpose == "STEP_UP":
        principal = await auth.any_writer(request)
        auth.require_active_account(principal)
    key, ctx, presented, rp = k_session(request), context(request), presented_session(request), _rp(request)

    def run(tx: Tx) -> tuple[passkeys.Authenticated, dict[str, Any] | None, datetime]:
        result = passkeys.finish_authentication(tx, key, rp, ceremony_id=body.ceremony_id,
                                                credential=body.credential, principal=principal, ctx=ctx,
                                                presented=presented)  # fmt: skip
        now = tx.now()
        info = None if result.login is None else _session_info(tx, result.login, now, AuthMethod.PASSKEY)
        return result, info, now

    result, info, now = await write(request, run)
    if result.outcome is passkeys.Outcome.FAILED:
        raise PasskeyVerificationFailed("the passkey could not be verified")
    if result.outcome is passkeys.Outcome.SUSPENDED:
        raise AccountSuspended("the account is suspended")
    if result.outcome is passkeys.Outcome.LOGGED_IN:
        assert result.login is not None and result.login.session is not None
        response = json_response(200, envelope({"purpose": "LOGIN", "session": info}, now))
        auth.set_session_cookie(response, result.login.session.token, result.login.session.max_age_seconds)
        return response
    assert principal is not None and result.session is not None
    data = {"purpose": "STEP_UP", "step_up_until": users.ts(now + step_up_window(principal))}
    response = json_response(200, envelope(data, now))
    auth.set_session_cookie(response, result.session.token, result.session.max_age_seconds)
    return response


@router.get("/auth/passkeys")
async def list_passkeys(request: Request, principal: Principal = Depends(auth.any_reader)) -> Response:  # noqa: B008
    """listPasskeys: the caller's passkeys, newest first."""

    def page(tx: Tx, limit: int, after: list[str] | None, _now: datetime) -> Any:
        return passkeys.list_page(tx, principal.user_id, limit=limit, after=after)

    return await paged(request, principal, "listPasskeys", {}, page,
                       before=lambda _tx: auth.require_active_account(principal))  # fmt: skip


@router.delete("/auth/passkeys/{passkey_id}")
async def delete_passkey(request: Request, passkey_id: UUID,
                         principal: Principal = Depends(auth.any_writer)) -> Response:  # noqa: B008  # fmt: skip
    """deletePasskey (SEC-PK6): step-up; another user's or an unknown passkey → ``404``."""
    reject_unknown_query(request)
    ctx = context(request)

    def run(tx: Tx) -> None:
        auth.require_active_account(principal)
        auth.require_step_up(principal, tx.now())
        passkeys.delete(tx, principal, passkey_id, ctx=ctx)

    return await no_content(request, principal, run)
