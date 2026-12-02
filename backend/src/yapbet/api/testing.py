"""Test-only endpoint (mounted only with ``YAPBET_ENVIRONMENT=test``): a recorded effect behind Idempotency-Key.

``POST /api/v1/test/effects`` inserts one ``test_effect`` row and one outbox message in one transaction, optionally
sleeps (to hold the key while concurrent duplicates arrive) or fails with ``409 INVALID_STATE`` (to show that errors
are not stored). It exists to prove api.md §5 end to end: N concurrent requests with one key → one effect, one
outbox message, identical responses (T-CONC-03).

Principal: ``X-Test-Principal`` (a UUID) or the anonymous principal (``ANONYMOUS_PRINCIPAL``); made an ``app_user``
first (``ensure_test_principal``) because idempotency records and outbox messages reference ``app_user`` (rev. 0003).
"""

from __future__ import annotations

import json
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Header, Request
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool
from starlette.responses import Response

from yapbet import failpoints
from yapbet.api.responses import envelope, json_response
from yapbet.db.tx import Tx
from yapbet.notifications import outbox
from yapbet.platform.errors import ProblemError, validation_failed
from yapbet.platform.idempotency import ANONYMOUS_PRINCIPAL, fingerprint, parse_key, run_idempotent
from yapbet.platform.testing import ensure_test_principal, record_effect

router = APIRouter(prefix="/api/v1/test")


class EffectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    label: str = Field(min_length=1, max_length=64)
    delay_ms: int = Field(default=0, ge=0, le=10_000)
    fail_with: Literal["INVALID_STATE"] | None = None


def _principal(raw: str | None) -> UUID:
    if raw is None:
        return ANONYMOUS_PRINCIPAL
    try:
        return UUID(raw)
    except ValueError:
        raise validation_failed(
            [{"pointer": "#header/X-Test-Principal", "code": "INVALID_FORMAT", "message": "not a UUID"}]
        ) from None


@router.post("/effects", status_code=201)
async def create_test_effect(
    request: Request,
    payload: EffectRequest,
    idempotency_key: Annotated[str | None, Header()] = None,
    x_test_principal: Annotated[str | None, Header()] = None,
) -> Response:
    if request.query_params:
        name = next(iter(request.query_params.keys()))
        raise validation_failed([{"pointer": f"#query/{name}", "code": "UNKNOWN_FIELD", "message": "unknown"}])
    principal = _principal(x_test_principal)
    key = parse_key(idempotency_key)
    raw_body: Any = json.loads(await request.body())
    route = request.scope["route"].path
    fp = fingerprint(
        method=request.method,
        route=route,
        path_params=request.path_params,
        query=list(request.query_params.multi_items()),
        if_match=request.headers.get("if-match"),
        body=raw_body,
    )

    def handler(tx: Tx) -> tuple[int, dict[str, Any]]:
        effect_id = record_effect(tx, source=f"api:{principal}:{key}", label=payload.label, principal=principal)
        outbox.enqueue(
            tx,
            channel="IN_APP",
            user_id=principal,
            template="test_effect",
            payload={"effect_id": str(effect_id), "label": payload.label},
            dedupe_key=f"test_effect:{effect_id}",
        )
        if payload.delay_ms:
            tx.execute("SELECT pg_sleep(%s)", (payload.delay_ms / 1000,))
        if payload.fail_with is not None:
            raise ProblemError(409, payload.fail_with, "Requested failure (test endpoint).")
        failpoints.hit("api.effect.before_commit")
        return 201, envelope({"effect_id": str(effect_id), "label": payload.label}, tx.now())

    settings = request.app.state.settings
    await run_in_threadpool(ensure_test_principal, request.app.state.pool, principal)
    result = await run_in_threadpool(
        run_idempotent,
        request.app.state.pool,
        principal=principal,
        key=key,
        method=request.method,
        route=route,
        fp=fp,
        handler=handler,
        strict_lock_order=not settings.is_production,
    )
    headers = {"Idempotent-Replayed": "true"} if result.replayed else None
    return json_response(result.status, result.body, headers=headers)
