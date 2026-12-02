"""Router: market reads — ``listMarkets``, ``getMarket``, ``getDispute``, ``getMarketSettlement`` (M1.3, unchanged by
the split); stream C adds the names-hidden views, cursors and the ``PENDING_CONSENT`` view. Owner: **stream C** of
M1.6 (M1.6 integration contracts §2.3). Shared request helpers: :mod:`yapbet.api.routes.item_common` (frozen).
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from starlette.responses import Response

from yapbet.api.auth import member_reader
from yapbet.api.common import read, reject_unknown_query
from yapbet.api.routes.item_common import ctx_of, list_limit, path_id
from yapbet.db.tx import Tx
from yapbet.identity.sessions import Principal
from yapbet.markets import views, visibility
from yapbet.platform.errors import validation_failed
from yapbet.resolution.common import visible_community

router = APIRouter(prefix="/api/v1")


@router.get("/communities/{community_id}/markets")
async def list_markets(request: Request, community_id: str, principal: Principal = Depends(member_reader)) -> Response:  # noqa: B008
    cid = path_id(community_id)
    ctx = ctx_of(request)

    def handler(tx: Tx) -> Any:
        visible_community(tx, cid, principal.user_id)
        reject_unknown_query(request, frozenset({"cursor", "limit", "view"}))
        limit = list_limit(request)
        feed = request.query_params.get("view", "OPEN")
        if feed not in views.FEED_VIEWS:
            raise validation_failed([{"pointer": "#query/view", "code": "NOT_ALLOWED", "message": "unknown view"}])
        return views.list_view(tx, ctx, community_id=cid, me=principal.user_id, feed=feed, limit=limit), None

    return await read(request, handler)


@router.get("/markets/{market_id}")
async def get_market(request: Request, market_id: str, principal: Principal = Depends(member_reader)) -> Response:  # noqa: B008
    mid = path_id(market_id)
    ctx = ctx_of(request)

    def handler(tx: Tx) -> Any:
        m = visibility.member_access(tx, mid, principal.user_id)
        reject_unknown_query(request)
        return views.view(tx, ctx, m, principal.user_id)

    return await read(request, handler)


@router.get("/markets/{market_id}/dispute")
async def get_dispute(request: Request, market_id: str, principal: Principal = Depends(member_reader)) -> Response:  # noqa: B008
    mid = path_id(market_id)
    ctx = ctx_of(request)

    def handler(tx: Tx) -> Any:
        m = visibility.member_access(tx, mid, principal.user_id)
        reject_unknown_query(request)
        return views.dispute_view(tx, ctx, m, principal.user_id)

    return await read(request, handler)


@router.get("/markets/{market_id}/settlement")
async def get_market_settlement(
    request: Request,
    market_id: str,
    principal: Principal = Depends(member_reader),  # noqa: B008
) -> Response:
    mid = path_id(market_id)
    ctx = ctx_of(request)

    def handler(tx: Tx) -> Any:
        m = visibility.member_access(tx, mid, principal.user_id)
        reject_unknown_query(request)
        return views.settlement_view(tx, ctx, m, principal.user_id)

    return await read(request, handler)
