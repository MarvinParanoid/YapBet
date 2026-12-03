"""Router: ``listComments``, ``postComment``, ``deleteComment``, ``hideComment``. Owner: **stream C** of M1.6 (M1.6
integration contracts §2.3); the effects are :mod:`yapbet.markets.comments`.

Precedence (api.md §3.2): session and CSRF (dependency) → existence and membership (``visibility.member_access``: the
byte-identical ``404``, before the body) → body validation (``400``) → screening (``422 PROHIBITED_TOPIC``, personal
data only, D78) → the ``Idempotency-Key`` transaction (rate limits first: ``429`` applies nothing and consumes no
key; account state; community and membership locks; state; effects). Unlike the other item writes a comment never
runs the market's ``advance`` and never takes the market row lock (gap analysis R6: a comment must not wait behind a
hidden prediction).
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BeforeValidator, Field
from starlette.responses import Response

from yapbet.api.auth import member_reader, member_writer, require_active_account
from yapbet.api.common import idempotent, paged, read_json, reject_unknown_query, validate
from yapbet.api.routes.item_common import Body, Text, ctx_of, path_id, run_tx
from yapbet.db.tx import Tx
from yapbet.identity.sessions import Principal
from yapbet.markets import comments, visibility

router = APIRouter(prefix="/api/v1")


def _uuid_or_none(value: Any) -> Any:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("a UUID")  # noqa: TRY004 - pydantic reports only ValueError as a field error
    return UUID(value)


class CommentBody(Body):
    text: Annotated[Text, Field(min_length=1, max_length=comments.MAX_TEXT)]


class HideBody(Body):
    reason: Annotated[Text, Field(min_length=1, max_length=500)]
    report_id: Annotated[UUID | None, BeforeValidator(_uuid_or_none)] = None


@router.get("/markets/{market_id}/comments")
async def list_comments(request: Request, market_id: str, principal: Principal = Depends(member_reader)) -> Response:  # noqa: B008
    mid = path_id(market_id)
    ctx = ctx_of(request)
    found: dict[str, Any] = {}

    def before(tx: Tx) -> None:
        found["m"] = visibility.member_access(tx, mid, principal.user_id)

    def page(tx: Tx, limit: int, after: list[str] | None, now: datetime) -> Any:
        del now
        return comments.list_page(tx, ctx, found["m"], principal.user_id, limit=limit, after=after)

    return await paged(request, principal, "listComments", {"market_id": str(mid)}, page, before=before)


@router.post("/markets/{market_id}/comments")
async def post_comment(request: Request, market_id: str, principal: Principal = Depends(member_writer)) -> Response:  # noqa: B008
    mid = path_id(market_id)
    ctx = ctx_of(request)
    await run_tx(request, lambda tx: visibility.member_access(tx, mid, principal.user_id))
    raw = await read_json(request)
    body = validate(CommentBody, raw)
    reject_unknown_query(request)
    comments.screen_text(body.text)
    rate_limits = request.app.state.rate_limits

    def handler(tx: Tx) -> tuple[int, Any]:
        require_active_account(principal)
        m = visibility.member_access(tx, mid, principal.user_id)
        return 201, comments.post(tx, ctx, rate_limits, m, user_id=principal.user_id, text=body.text)

    return await idempotent(request, principal, handler, body=raw)


@router.delete("/markets/{market_id}/comments/{comment_id}")
async def delete_comment(
    request: Request,
    market_id: str,
    comment_id: str,
    principal: Principal = Depends(member_writer),  # noqa: B008
) -> Response:
    """Naturally idempotent (api.md §5): a repeated delete answers ``204`` again; a sent key needs no record."""
    mid = path_id(market_id)
    cid = path_id(comment_id)
    reject_unknown_query(request)

    def run(tx: Tx) -> None:
        m = visibility.member_access(tx, mid, principal.user_id)
        require_active_account(principal)
        comments.delete(tx, m, comment_id=cid, user_id=principal.user_id)

    await run_tx(request, run)
    return Response(status_code=204)


@router.post("/markets/{market_id}/comments/{comment_id}/hide")
async def hide_comment(
    request: Request,
    market_id: str,
    comment_id: str,
    principal: Principal = Depends(member_writer),  # noqa: B008
) -> Response:
    mid = path_id(market_id)
    cid = path_id(comment_id)
    ctx = ctx_of(request)
    await run_tx(request, lambda tx: visibility.member_access(tx, mid, principal.user_id))
    raw = await read_json(request)
    body = validate(HideBody, raw)
    reject_unknown_query(request)

    def handler(tx: Tx) -> tuple[int, Any]:
        require_active_account(principal)
        m = visibility.member_access(tx, mid, principal.user_id)
        out = comments.hide(
            tx, ctx, m, comment_id=cid, user_id=principal.user_id, reason=body.reason, report_id=body.report_id
        )
        return 200, out

    return await idempotent(request, principal, handler, body=raw)
