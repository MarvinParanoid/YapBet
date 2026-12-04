"""FastAPI application: ``/healthz``, ``/readyz``, the error model and the request context.

Product routers (M1.3+) are listed in ``yapbet.api.routes.ROUTERS``. With ``YAPBET_ENVIRONMENT=test`` the test-only
router
(``yapbet.api.testing``) adds ``POST /api/v1/test/effects``; it is not mounted in any other environment.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any
from uuid import uuid7

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from psycopg_pool import ConnectionPool
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers, MutableHeaders
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from yapbet.api.common import rate_limit_headers
from yapbet.api.gating import mode_gate
from yapbet.api.responses import json_response, problem_body, problem_response
from yapbet.api.routes import ROUTERS
from yapbet.api.routes.auth import context as request_context
from yapbet.api.validation import field_error
from yapbet.audit import context as audit_context
from yapbet.config import Settings
from yapbet.db.clock import read_now
from yapbet.db.pool import open_pool
from yapbet.errors import DomainError, YapbetError
from yapbet.evidence.log_signing import load_signer
from yapbet.logging import log_event, request_id_var
from yapbet.platform import limits
from yapbet.platform.errors import ProblemError, problem_from
from yapbet.transfers.deposits import sealing

logger = logging.getLogger("yapbet.api")

MAX_JSON_BODY = 64 * 1024  # api.md §1.1
_UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
_WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def accepted_request_id(raw: str | None) -> str | None:
    """An incoming ``X-Request-Id`` is reused only if it is a UUID (no free text reaches the logs)."""
    if raw is not None and _UUID_RE.match(raw.strip()):
        return raw.strip().lower()
    return None


def server_time(pool: ConnectionPool | None) -> datetime:
    """``server_time`` from the database clock; the application clock only if the database is unreachable."""
    if pool is not None:
        try:
            with pool.connection(timeout=1.0) as conn:
                value = read_now(conn)
                conn.rollback()
                return value
        except Exception:  # noqa: BLE001 - an error response must still be produced
            log_event(logger, logging.WARNING, "server_time.fallback")
    return datetime.now(UTC)


async def problem_for(request_scope: Scope, error: ProblemError) -> Response:
    app = request_scope.get("app")
    pool = getattr(app.state, "pool", None) if app is not None else None
    now = await run_in_threadpool(server_time, pool)
    body = problem_body(
        status=error.status,
        code=error.code,
        detail=error.detail,
        request_id=request_id_var.get() or "",
        server_time=now,
        params=error.params,
        errors=error.errors,
    )
    return problem_response(body, headers=error.headers)


def _precheck(scope: Scope, headers: Headers) -> ProblemError | None:
    """Body size and media type (api.md §1.1, precedence step 1 of §3.2) for ``/api/`` write requests."""
    if not scope["path"].startswith("/api/") or scope["method"] not in _WRITE_METHODS:
        return None
    length = headers.get("content-length")
    has_body = (length is not None and length != "0") or "transfer-encoding" in headers
    if length is not None and (not length.isdigit() or int(length) > MAX_JSON_BODY):
        return ProblemError(413, "PAYLOAD_TOO_LARGE", "The request body exceeds 64 KiB.")
    if has_body:
        media = headers.get("content-type", "").split(";")[0].strip().lower()
        if media != "application/json":
            return ProblemError(415, "UNSUPPORTED_MEDIA_TYPE", "Request bodies must be application/json.")
    return None


class RequestContextMiddleware:
    """Request id (SEC-AL7), request log line, response headers and the last-resort ``INTERNAL_ERROR``."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        request_id = accepted_request_id(headers.get("x-request-id")) or str(uuid7())
        token = request_id_var.set(request_id)
        # SEC-AL1/K3 (M1.5 CR-C5): every audit event of this request carries its request id, hashed client IP and
        # device label (``audit.context``), also those appended by the communities and wallet code paths
        audit_token = audit_context.bind(request_context(Request(scope)))
        usage_token = limits.track()  # RL-2: the user-keyed limits this request counts (M1.6 integration CR-C5)
        started = time.perf_counter()
        outcome: dict[str, Any] = {"status": 500, "bytes": 0, "started": False}

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                outcome["status"] = message["status"]
                outcome["started"] = True
                out = MutableHeaders(scope=message)
                out["X-Request-Id"] = request_id
                if "cache-control" not in out:
                    out["Cache-Control"] = "no-store"
                status = message["status"]
                if (200 <= status < 300 or status == 429) and "ratelimit" not in out:  # RL-2 (api.common)
                    for name, value in rate_limit_headers(refused=status == 429).items():
                        out[name] = value
            elif message["type"] == "http.response.body":
                outcome["bytes"] += len(message.get("body", b""))
            await send(message)

        try:
            early = _precheck(scope, headers)
            if early is not None:
                response = await problem_for(scope, early)
                await response(scope, receive, send_wrapper)
            else:
                await self.app(scope, receive, send_wrapper)
        except Exception:
            logger.exception("", extra={"event": "request.error"})
            if not outcome["started"]:
                response = await problem_for(
                    scope, ProblemError(500, "INTERNAL_ERROR", "Unexpected error; nothing was committed.")
                )
                await response(scope, receive, send_wrapper)
        finally:
            route = scope.get("route")
            log_event(
                logger,
                logging.INFO,
                "request",
                method=scope["method"],
                route=getattr(route, "path", None) or "unmatched",
                status=outcome["status"],
                duration_ms=round((time.perf_counter() - started) * 1000, 2),
                response_bytes=outcome["bytes"],
            )
            audit_context.reset(audit_token)
            limits.untrack(usage_token)
            request_id_var.reset(token)


def create_app(settings: Settings, *, pool: ConnectionPool | None = None) -> FastAPI:
    """Build the API. Without ``pool`` the lifespan opens one for the application role."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        own_pool = None
        if pool is None and settings.app_db is not None:
            own_pool = open_pool(settings.app_db, max_size=settings.db_pool_max, statement_timeout="15s")
        app.state.pool = pool or own_pool
        try:
            yield
        finally:
            if own_pool is not None:
                own_pool.close()

    app = FastAPI(
        title="YapBet API",
        version=settings.service_version,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
        dependencies=[Depends(mode_gate)],  # NOT_AVAILABLE_IN_MODE for chain-only operations (contract §7)
    )
    app.state.settings = settings
    app.state.pool = pool
    # M1.3 contracts §5: the application log-signing key (never a YapChain key); None = signing unavailable (dev/test)
    app.state.log_signer = (
        load_signer(settings.log_signing_key_file, strict=settings.is_production)
        if settings.log_signing_key_file is not None
        else None
    )
    # M1.5 contracts §5: the rate limits in force (SEC-RL3; refuses unknown overrides) and the deposit-code sealer
    # (SEC-DC2; None outside production without a key file)
    app.state.rate_limits = limits.from_settings(settings)
    app.state.deposit_code_sealer = sealing.from_settings(settings)

    @app.exception_handler(ProblemError)
    async def _problem(request: Request, exc: ProblemError) -> Response:
        return await problem_for(request.scope, exc)

    @app.exception_handler(YapbetError)
    async def _service_error(request: Request, exc: YapbetError) -> Response:
        if not isinstance(exc, DomainError):
            logger.error("", exc_info=exc, extra={"event": "request.service_error", "code": exc.code})
        return await problem_for(request.scope, problem_from(exc))

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError) -> Response:
        errors = [field_error(dict(e)) for e in exc.errors()][:50]
        return await problem_for(
            request.scope, ProblemError(400, "VALIDATION_FAILED", "The request is not valid.", errors=errors)
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http(request: Request, exc: StarletteHTTPException) -> Response:
        # Unknown routes and methods: NOT_FOUND (api.md has no code for 405; existence is not revealed either).
        if exc.status_code in (404, 405):
            error = ProblemError(404, "NOT_FOUND", "No such resource.")
        else:
            error = ProblemError(500, "INTERNAL_ERROR", "Unexpected error; nothing was committed.")
        return await problem_for(request.scope, error)

    @app.get("/healthz", include_in_schema=False)
    def healthz() -> Response:
        # Liveness: the event loop answers; never touches the database.
        return json_response(200, {"status": "ok"})

    @app.get("/readyz", include_in_schema=False)
    async def readyz(request: Request) -> Response:
        from yapbet.api.readiness import check_readiness  # noqa: PLC0415

        ok, body = await run_in_threadpool(check_readiness, settings, request.app.state.pool)
        return json_response(200 if ok else 503, body)

    for _area, router in ROUTERS:
        app.include_router(router)

    from yapbet.moderation import wiring as moderation_wiring  # noqa: PLC0415 - M1.8 report -> removal wiring

    moderation_wiring.install()

    if settings.is_test:
        from yapbet.api.testing import router as test_router  # noqa: PLC0415

        app.include_router(test_router)

    app.add_middleware(RequestContextMiddleware)
    return app
