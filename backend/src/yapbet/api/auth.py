"""Authentication, CSRF and Origin checks for the API (api.md §2, §3.2; auth SEC-SE*, SEC-CS1/CS2, SEC-UP*;
M1.3 integration contracts §6). Shared M1.3 foundation: every router uses these dependencies, nobody re-implements
them.

Dependencies (FastAPI ``Depends``) in the precedence order of api.md §3.2 — they run before the body is validated:

==========================  ==========================================================================================
``member_reader``           a member session (``401 NOT_AUTHENTICATED`` otherwise); a staff session → ``404``
                            (staff are never members, SEC-ST2); for GETs
``member_writer``           ``member_reader`` + Origin (SEC-CS2) + ``X-CSRF-Token`` (``403 CSRF_FAILED``)
``staff_reader(*roles)``    a staff session with one of ``roles``; anyone else → ``404 NOT_FOUND`` (api.md §8.2)
``staff_writer(*roles)``    ``staff_reader`` + Origin + CSRF
``any_reader``              a session of a member **or** a staff account (``401`` otherwise): ``getSession``,
                            ``getMe``, ``logout``, the step-up operations
``any_writer``              ``any_reader`` + Origin + CSRF
``public_writer``           no session; Origin check only (login operations, SEC-L11)
==========================  ==========================================================================================

Checks that come later in the precedence (after existence, validation and the idempotency replay) are plain
functions the handler calls: :func:`require_step_up` / :func:`require_staff_step_up` (``403 STEP_UP_REQUIRED``,
step 7) and
:func:`require_active_account` (``403 ACCOUNT_DELETION_PENDING``, step 7). Cookie helpers set and clear
``__Host-yb_session`` with the SEC-SE2 attributes.
"""

from __future__ import annotations

from collections.abc import Callable, Coroutine
from datetime import datetime
from typing import Any

from fastapi import Request
from psycopg_pool import ConnectionPool
from starlette.concurrency import run_in_threadpool
from starlette.responses import Response

from yapbet.config import Settings
from yapbet.identity.sessions import AuthMethod, Principal, csrf_matches, resolve
from yapbet.platform.errors import ProblemError

SESSION_COOKIE = "__Host-yb_session"
LOGIN_COOKIE = "__Host-yb_login"
CSRF_HEADER = "X-CSRF-Token"
_SAFE = frozenset({"GET", "HEAD", "OPTIONS"})


def not_authenticated() -> ProblemError:
    return ProblemError(401, "NOT_AUTHENTICATED", "No valid session.")


def not_found() -> ProblemError:
    """The one ``404`` body for hidden and unknown resources (api.md §8.2: byte-identical but for request id/time)."""
    return ProblemError(404, "NOT_FOUND", "No such resource.")


def _settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def _resolve(pool: ConnectionPool, k_session: bytes, token: str | None) -> Principal | None:
    with pool.connection() as conn:
        return resolve(conn, k_session, token)  # autocommit off: the touch commits with the block


def origin_ok(request: Request, settings: Settings) -> bool:
    """SEC-CS2: ``Origin`` equals the app origin; without ``Origin``, ``Sec-Fetch-Site: same-origin``."""
    origin = request.headers.get("origin")
    if origin is not None:
        return origin == settings.app_origin
    return request.headers.get("sec-fetch-site") == "same-origin"


async def _principal(request: Request) -> Principal | None:
    cached: Principal | None = getattr(request.state, "principal", None)
    if cached is not None:
        return cached
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return None
    settings = _settings(request)
    principal = await run_in_threadpool(_resolve, request.app.state.pool, settings.session_key, token)
    request.state.principal = principal
    return principal


def _write_checks(request: Request, principal: Principal) -> None:
    settings = _settings(request)
    if request.method in _SAFE:
        return
    if not origin_ok(request, settings) or not csrf_matches(
        settings.session_key, principal, request.headers.get(CSRF_HEADER)
    ):
        raise ProblemError(403, "CSRF_FAILED", "X-CSRF-Token or Origin missing or wrong.")


async def member_reader(request: Request) -> Principal:
    principal = await _principal(request)
    if principal is None:
        raise not_authenticated()
    if principal.is_staff:
        raise not_found()
    return principal


async def member_writer(request: Request) -> Principal:
    principal = await member_reader(request)
    _write_checks(request, principal)
    return principal


def staff_reader(*roles: str) -> Callable[[Request], Coroutine[Any, Any, Principal]]:
    allowed = frozenset(roles) or frozenset({"OPERATOR", "MODERATOR"})

    async def dependency(request: Request) -> Principal:
        principal = await _principal(request)
        if principal is None or principal.staff_role not in allowed:
            raise not_found()  # non-staff and the wrong staff role: the route does not exist for them
        return principal

    return dependency


def staff_writer(*roles: str) -> Callable[[Request], Coroutine[Any, Any, Principal]]:
    reader = staff_reader(*roles)

    async def dependency(request: Request) -> Principal:
        principal = await reader(request)
        _write_checks(request, principal)
        return principal

    return dependency


async def any_reader(request: Request) -> Principal:
    """Any live session, member or staff (``401 NOT_AUTHENTICATED`` otherwise)."""
    principal = await _principal(request)
    if principal is None:
        raise not_authenticated()
    return principal


async def any_writer(request: Request) -> Principal:
    principal = await any_reader(request)
    _write_checks(request, principal)
    return principal


async def public_writer(request: Request) -> None:
    if not origin_ok(request, _settings(request)):
        raise ProblemError(403, "CSRF_FAILED", "Origin missing or wrong.")


def require_step_up(principal: Principal, now: datetime) -> None:
    """SEC-UP1/UP3 (precedence step 7): recent authentication, else ``403 STEP_UP_REQUIRED`` (nothing applied)."""
    if not principal.recently_authenticated(now):
        raise ProblemError(403, "STEP_UP_REQUIRED", "This action needs a recent authentication.")


def require_staff_step_up(principal: Principal, now: datetime, *, production: bool) -> None:
    """Every staff action needs an authentication within 5 minutes (SEC-UP1, SEC-ST3). SEC-ST3 asks for a passkey
    with user verification; passkeys are deferred in M1.3, so outside production an email step-up counts, and in
    production a staff session not authenticated by a passkey is refused (fail closed; contracts §6.5)."""
    if not principal.is_staff or not principal.recently_authenticated(now):
        raise ProblemError(403, "STEP_UP_REQUIRED", "This action needs a recent authentication.")
    if production and principal.auth_method is not AuthMethod.PASSKEY:
        raise ProblemError(403, "STEP_UP_REQUIRED", "Staff actions need a passkey step-up.")


def require_active_account(principal: Principal) -> None:
    """api.md §2 (precedence step 7): a ``DELETION_PENDING`` account may only read its status, cancel and log out.
    (The ``CLOSING`` phase of a deletion request is not part of the M1.3 slice.) A ``SUSPENDED`` account is refused
    with ``ACCOUNT_SUSPENDED`` (SEC-GR4; its sessions are revoked at suspension, so this is defence in depth)."""
    if principal.user_status == "SUSPENDED":
        raise ProblemError(403, "ACCOUNT_SUSPENDED", "The account is suspended.")
    if principal.user_status != "ACTIVE":
        raise ProblemError(403, "ACCOUNT_DELETION_PENDING", "Account deletion is pending.", params={"phase": "GRACE"})


def set_session_cookie(response: Response, token: str, max_age: int) -> None:
    """SEC-SE2: ``__Host-`` prefix, ``Secure; HttpOnly; SameSite=Lax; Path=/``, no ``Domain``."""
    response.set_cookie(SESSION_COOKIE, token, max_age=max_age, path="/", secure=True, httponly=True, samesite="lax")


def clear_session_cookie(response: Response) -> None:
    response.set_cookie(SESSION_COOKIE, "", max_age=0, path="/", secure=True, httponly=True, samesite="lax")
