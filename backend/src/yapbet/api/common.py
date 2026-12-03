"""Shared helpers for the M1.3 routers (api.md §1, §3.2, §4 PG-4, §5; M1.3 integration contracts §8).

* :func:`read_json` / :func:`validate` — parse the body **after** the existence and membership checks (api.md §3.2:
  ``404`` before ``400``) and map pydantic errors to ``VALIDATION_FAILED`` field errors exactly as the app does.
* :func:`reject_unknown_query` — PG-4: an unknown query parameter is ``400 VALIDATION_FAILED`` (``UNKNOWN_FIELD``).
* :func:`idempotent` — run one state change in the ``Idempotency-Key`` transaction of ``platform.idempotency``
  (ID-1…ID-8): the handler receives the request ``Tx`` and returns ``(status, data)``; the response is the envelope
  ``{data, server_time}`` stored and replayed byte-identically. Service errors raised in the handler roll everything
  back (including the key) and are rendered by the app's exception handlers. Database errors are translated with
  ``translate_db_errors`` around the whole transaction including its commit (M1.2 contracts §10).
* :func:`read` — a read-only transaction for GET handlers, returning the envelope.
* :func:`write` — one write transaction **without** an ``Idempotency-Key`` (the single-use-credential operations of
  contracts §9.1: login, sign-up, logout, step-up).
* ``RATE_LIMITED`` (any taxonomy error with that code and a ``retry_after``) raised in :func:`idempotent` or
  :func:`write` is rendered as ``429`` with ``Retry-After`` and ``params.retry_after_seconds`` (SEC-RL1).
* Opaque keyset cursors (api.md PG-1–PG-3): :func:`encode_cursor` / :func:`decode_cursor`, :func:`page_params`,
  :func:`paged`. A cursor is ``base64url(mac16 ‖ JSON)`` where the JSON holds the user, the operation, its filters,
  the keyset position (immutable sort key and id of the last row returned) and the issue time (database clock), and
  ``mac16 = HMAC(k_session, "yapbet/v1/cursor" ‖ JSON)[:16]``. A cursor used by another user, with another operation
  or filter set, edited, or older than 24 h → ``400 INVALID_CURSOR`` (PG-2).

(M1.3 integration: :func:`write`, the cursor helpers and the ``Retry-After`` rendering moved here from stream E's
local adapters in ``api/routes/auth.py`` and ``identity/paging.py``.)
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from fastapi import Request
from pydantic import BaseModel, ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.responses import Response

from yapbet.api.responses import envelope, json_response
from yapbet.api.validation import field_error
from yapbet.db.errors import translate_db_errors
from yapbet.db.tx import Tx, transaction
from yapbet.errors import DomainError, InternalError, YapbetError
from yapbet.evidence.log_signing import LogSigner
from yapbet.identity.sessions import Principal
from yapbet.platform import limits
from yapbet.platform.errors import ProblemError, validation_failed
from yapbet.platform.idempotency import Retained, fingerprint, parse_key, run_idempotent


async def read_json(request: Request) -> Any:
    raw = await request.body()
    if not raw:
        raise validation_failed([{"pointer": "", "code": "REQUIRED", "message": "a JSON body is required"}])
    try:
        return json.loads(raw)
    except UnicodeDecodeError, json.JSONDecodeError:
        raise validation_failed([{"pointer": "", "code": "INVALID_FORMAT", "message": "not JSON"}]) from None


def validate[M: BaseModel](model: type[M], data: Any) -> M:
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        errors = [field_error({**dict(e), "loc": ("body", *e["loc"])}) for e in exc.errors()][:50]
        raise validation_failed(errors) from None


def reject_unknown_query(request: Request, allowed: frozenset[str] = frozenset()) -> None:
    for name in request.query_params:
        if name not in allowed:
            raise validation_failed([{"pointer": f"#query/{name}", "code": "UNKNOWN_FIELD", "message": "unknown"}])


def _strict(request: Request) -> bool:
    return not request.app.state.settings.is_production


def rate_limit_headers(*, refused: bool) -> dict[str, str]:
    """RL-2 (api.md; draft-ietf-httpapi-ratelimit-headers, structured fields): ``RateLimit-Policy`` and ``RateLimit``
    for the **user-keyed** limits this request counted (``platform.limits.track``); nothing when it counted none.
    ``r`` is what is left in the window after this request — for a refused request (rolled back, not counted) the
    exhausted limits show ``0`` and the others what they had; ``t`` is the seconds until the window resets."""
    usage = sorted(limits.tracked().values(), key=lambda u: u.policy)
    if not usage:
        return {}
    left = [max(u.quota - u.count + (1 if refused else 0), 0) if u.count <= u.quota else 0 for u in usage]
    return {
        "RateLimit-Policy": ", ".join(f'"{u.policy}";q={u.quota};w={u.window_seconds}' for u in usage),
        "RateLimit": ", ".join(f'"{u.policy}";r={r};t={u.reset_seconds}' for u, r in zip(usage, left, strict=True)),
    }


def _rate_limited(exc: YapbetError) -> ProblemError | None:
    """SEC-RL1: ``429`` with ``Retry-After``; the body never names the key that triggered it. RL-2 (M1.6 integration
    CR-C5): the ``RateLimit-Policy``/``RateLimit`` fields of the user-keyed limits involved (advisory)."""
    retry_after = getattr(exc, "retry_after", None)
    if exc.code != "RATE_LIMITED" or not isinstance(retry_after, int):
        return None
    return ProblemError(
        429, "RATE_LIMITED", "Too many requests.", params={"retry_after_seconds": retry_after},
        headers={"Retry-After": str(retry_after), **rate_limit_headers(refused=True)},
    )  # fmt: skip


async def write[T](request: Request, fn: Callable[[Tx], T]) -> T:
    """One write transaction without an ``Idempotency-Key`` (single-use-credential operations, contracts §9.1)."""

    def run() -> T:
        with translate_db_errors(), transaction(request.app.state.pool, strict_lock_order=_strict(request)) as tx:
            return fn(tx)

    try:
        return await run_in_threadpool(run)
    except YapbetError as exc:
        problem_ = _rate_limited(exc)
        if problem_ is None:
            raise
        raise problem_ from None


async def idempotent(
    request: Request,
    principal: Principal,
    handler: Callable[[Tx], tuple[int, Any]],
    *,
    body: Any = None,
    headers: dict[str, str] | None = None,
    retain: Callable[[Any], Any] | None = None,
) -> Response:
    """Run ``handler`` once per ``(user, Idempotency-Key)``; see the module docstring. ``retain`` maps the handler's
    data to what the idempotency record stores and a replay returns (data that must not be duplicated into the
    generic table; the first response still carries everything)."""
    key = parse_key(request.headers.get("idempotency-key"))
    route = request.scope["route"].path
    fp = fingerprint(
        method=request.method,
        route=route,
        path_params=request.path_params,
        query=list(request.query_params.multi_items()),
        if_match=request.headers.get("if-match"),
        body=body,
    )

    def wrapped(tx: Tx) -> tuple[int, dict[str, Any]]:
        status, data = handler(tx)
        now = tx.now()
        if retain is None:
            return status, envelope(data, now)
        return status, Retained(envelope(data, now), envelope(retain(data), now))

    def run() -> Any:
        with translate_db_errors():
            return run_idempotent(
                request.app.state.pool, principal=principal.user_id, key=key, method=request.method, route=route,
                fp=fp, handler=wrapped, strict_lock_order=_strict(request),
            )  # fmt: skip

    try:
        result = await run_in_threadpool(run)
    except YapbetError as exc:
        problem_ = _rate_limited(exc)
        if problem_ is None:
            raise
        raise problem_ from None
    out = dict(headers or {})
    if result.replayed:
        out["Idempotent-Replayed"] = "true"
    return json_response(result.status, result.body, headers=out or None)


async def read(request: Request, handler: Callable[[Tx], Any], *, status: int = 200) -> Response:
    """A GET: one transaction, ``{data, server_time}`` (``handler`` may return a dict with ``next_cursor`` for
    lists by returning ``(data, next_cursor)``)."""

    def run() -> dict[str, Any]:
        with translate_db_errors(), transaction(request.app.state.pool, strict_lock_order=_strict(request)) as tx:
            result = handler(tx)
            if isinstance(result, tuple):
                data, cursor = result
                body = envelope(data, tx.now())
                body["next_cursor"] = cursor
                return body
            return envelope(result, tx.now())

    return json_response(status, await run_in_threadpool(run))


def log_signer(request: Request) -> LogSigner:
    """The loaded application log-signing key (``app.state.log_signer``); a missing key is a deployment error."""
    signer: LogSigner | None = request.app.state.log_signer
    if signer is None:
        raise InternalError("the log-signing key is not configured (YAPBET_LOG_SIGNING_KEY_FILE)")
    return signer


def problem(status: int, code: str, detail: str, **params: Any) -> ProblemError:
    return ProblemError(status, code, detail, params=params or None)


# --- opaque keyset cursors (api.md PG-1–PG-3) ----------------------------------------------------------------------

_CURSOR_TAG = b"yapbet/v1/cursor"
CURSOR_MAX_AGE = timedelta(hours=24)
DEFAULT_LIMIT = 25


class InvalidCursor(DomainError):  # noqa: N818 - named after its API code
    code = "INVALID_CURSOR"
    http_status = 400


def _cursor_mac(k_session: bytes, body: bytes) -> bytes:
    return hmac.new(k_session, _CURSOR_TAG + body, hashlib.sha256).digest()[:16]


def encode_cursor(k_session: bytes, *, user_id: UUID, operation: str, filters: dict[str, Any], position: list[str],
                  now: datetime) -> str:  # fmt: skip
    body = json.dumps(
        {"u": str(user_id), "o": operation, "f": filters, "p": position, "t": int(now.timestamp())},
        sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")  # fmt: skip
    return base64.urlsafe_b64encode(_cursor_mac(k_session, body) + body).rstrip(b"=").decode("ascii")


def decode_cursor(k_session: bytes, cursor: str, *, user_id: UUID, operation: str, filters: dict[str, Any],
                  now: datetime) -> list[str]:  # fmt: skip
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
    except binascii.Error, ValueError:
        raise InvalidCursor("the cursor is not valid") from None
    mac, body = raw[:16], raw[16:]
    if len(mac) != 16 or not hmac.compare_digest(mac, _cursor_mac(k_session, body)):
        raise InvalidCursor("the cursor is not valid")
    data = json.loads(body)
    if data.get("u") != str(user_id) or data.get("o") != operation or data.get("f") != filters:
        raise InvalidCursor("the cursor belongs to another request")
    if now.timestamp() - int(data.get("t", 0)) > CURSOR_MAX_AGE.total_seconds():
        raise InvalidCursor("the cursor expired")
    position = data.get("p")
    if not isinstance(position, list) or not all(isinstance(x, str) for x in position):
        raise InvalidCursor("the cursor is not valid")
    return position


def page_params(request: Request, extra: frozenset[str] = frozenset()) -> tuple[int, str | None]:
    """``limit`` (1–100, default 25) and ``cursor`` (PG-1); unknown query parameters → ``UNKNOWN_FIELD`` (PG-4)."""
    reject_unknown_query(request, frozenset({"limit", "cursor"}) | extra)
    raw = request.query_params.get("limit")
    limit = DEFAULT_LIMIT
    if raw is not None:
        if not raw.isdigit():
            raise validation_failed([{"pointer": "#query/limit", "code": "INVALID_TYPE", "message": "an integer"}])
        limit = int(raw)
        if not 1 <= limit <= 100:
            raise validation_failed([{"pointer": "#query/limit", "code": "OUT_OF_RANGE", "message": "1–100"}])
    cursor = request.query_params.get("cursor")
    if cursor is not None and not (1 <= len(cursor) <= 512 and all(c.isalnum() or c in "-_" for c in cursor)):
        raise validation_failed([{"pointer": "#query/cursor", "code": "INVALID_FORMAT", "message": "a cursor"}])
    return limit, cursor


ListFn = Callable[[Tx, int, list[str] | None, datetime], tuple[list[dict[str, Any]], list[str] | None]]


async def paged(
    request: Request,
    principal: Principal,
    operation: str,
    filters: dict[str, Any],
    fn: ListFn,
    *,
    extra: frozenset[str] = frozenset(),
    before: Callable[[Tx], None] | None = None,
) -> Response:
    """A cursor-paginated list (PG-1–PG-3): ``fn(tx, limit, after, now)`` returns the page and the keyset position
    of its last row when more rows exist. ``before(tx)`` runs first (existence and membership: ``404`` precedes
    every ``400`` of the query, api.md §3.2)."""
    key: bytes = request.app.state.settings.session_key

    def handler(tx: Tx) -> tuple[list[dict[str, Any]], str | None]:
        if before is not None:
            before(tx)
        limit, cursor = page_params(request, extra)
        now = tx.now()
        after = None
        if cursor is not None:
            after = decode_cursor(key, cursor, user_id=principal.user_id, operation=operation, filters=filters,
                                  now=now)  # fmt: skip
        page, position = fn(tx, limit, after, now)
        nxt = None if position is None else encode_cursor(
            key, user_id=principal.user_id, operation=operation, filters=filters, position=position, now=now
        )  # fmt: skip
        return page, nxt

    return await read(request, handler)
