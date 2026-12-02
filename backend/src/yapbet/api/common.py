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
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from fastapi import Request
from pydantic import BaseModel, ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.responses import Response

from yapbet.api.responses import envelope, json_response
from yapbet.api.validation import field_error
from yapbet.db.errors import translate_db_errors
from yapbet.db.tx import Tx, transaction
from yapbet.errors import InternalError
from yapbet.evidence.log_signing import LogSigner
from yapbet.identity.sessions import Principal
from yapbet.platform.errors import ProblemError, validation_failed
from yapbet.platform.idempotency import fingerprint, parse_key, run_idempotent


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


async def idempotent(
    request: Request,
    principal: Principal,
    handler: Callable[[Tx], tuple[int, Any]],
    *,
    body: Any = None,
    headers: dict[str, str] | None = None,
) -> Response:
    """Run ``handler`` once per ``(user, Idempotency-Key)``; see the module docstring."""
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
        return status, envelope(data, tx.now())

    def run() -> Any:
        with translate_db_errors():
            return run_idempotent(
                request.app.state.pool, principal=principal.user_id, key=key, method=request.method, route=route,
                fp=fp, handler=wrapped, strict_lock_order=_strict(request),
            )  # fmt: skip

    result = await run_in_threadpool(run)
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
