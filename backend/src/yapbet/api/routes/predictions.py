"""Router: predictions — ``placePrediction``, ``quotePrediction``, ``reviseForecast``, ``listMarketPredictions`` and
``listMyPredictions``. Owner: **stream B** of M1.6 (M1.6 integration contracts §2.3). Shared request helpers:
:mod:`yapbet.api.routes.item_common` (frozen).

Writes follow ``item_write`` (existence → body validation → own ``advance`` → the ``Idempotency-Key`` transaction,
whose first locks are the rate counters of api.md §9). Reads are member-only (byte-identical ``404``); lists are
keyset-paged with signed cursors (PG-1–PG-3). ``listMarketPredictions`` of a names-hidden market is the same empty
page for every caller in every state (PRV-API).
"""

from __future__ import annotations

from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import Field
from starlette.concurrency import run_in_threadpool
from starlette.responses import Response

from yapbet.api.auth import member_reader, member_writer, require_active_account
from yapbet.api.common import decode_cursor, encode_cursor, page_params, paged, read, reject_unknown_query
from yapbet.api.responses import envelope, json_response
from yapbet.api.routes.item_common import (
    Amount,
    Body,
    ctx_of,
    item_write,
    market_advance,
    market_visible,
    parse_amount,
    path_id,
)
from yapbet.db.errors import translate_db_errors
from yapbet.db.tx import Tx, transaction
from yapbet.identity.sessions import Principal
from yapbet.markets import core, forecasts, predictions, quotes, visibility
from yapbet.platform import limits
from yapbet.platform.errors import validation_failed
from yapbet.resolution.common import Ctx

router = APIRouter(prefix="/api/v1")

Probability = Annotated[int, Field(ge=1, le=99)]
Declaration = Literal["YES", "NO", "UNSURE"]


class PlacePredictionIn(Body):
    side: Literal["YES", "NO"]
    stake: Amount
    probability: Probability | None = None
    influence_declaration: Declaration | None = None  # D76 (stream A's schema): required at the first participation


class ReviseForecastIn(Body):
    probability: Probability | None
    influence_declaration: Declaration | None = None  # D76


def _limits(request: Request) -> limits.RateLimits:
    rl: limits.RateLimits = request.app.state.rate_limits
    return rl


@router.post("/markets/{market_id}/predictions")
async def place_prediction(request: Request, market_id: str, principal: Principal = Depends(member_writer)) -> Response:  # noqa: B008
    rl = _limits(request)

    def run(tx: Tx, ctx: Ctx, mid: UUID, body: Any, _extra: Any) -> tuple[int, Any]:
        out = predictions.place_prediction(
            tx,
            ctx,
            market_id=mid,
            user_id=principal.user_id,
            side=body.side,
            stake=body.stake,
            probability=body.probability,
            declaration=body.influence_declaration,
            rate_limits=rl,
        )
        return 201, predictions.prediction_response(tx, out, principal.user_id)

    return await item_write(
        request,
        principal,
        market_id,
        visible=market_visible,
        advance=market_advance(core.Frozen.SKIP),
        body_model=PlacePredictionIn,
        run=run,
    )


@router.post("/markets/{market_id}/forecast-revisions")
async def revise_forecast(request: Request, market_id: str, principal: Principal = Depends(member_writer)) -> Response:  # noqa: B008
    rl = _limits(request)

    def run(tx: Tx, ctx: Ctx, mid: UUID, body: Any, _extra: Any) -> tuple[int, Any]:
        out = forecasts.revise_forecast(
            tx,
            ctx,
            market_id=mid,
            user_id=principal.user_id,
            probability=body.probability,
            declaration=body.influence_declaration,
            rate_limits=rl,
        )
        return 201, forecasts.forecast_response(out)

    return await item_write(
        request,
        principal,
        market_id,
        visible=market_visible,
        advance=market_advance(core.Frozen.SKIP),
        body_model=ReviseForecastIn,
        run=run,
    )


@router.get("/markets/{market_id}/quote")
async def quote_prediction(request: Request, market_id: str, principal: Principal = Depends(member_reader)) -> Response:  # noqa: B008
    mid = path_id(market_id)

    def handler(tx: Tx) -> Any:
        m = visibility.member_access(tx, mid, principal.user_id)
        require_active_account(principal)
        reject_unknown_query(request, frozenset({"side", "stake"}))
        errors = []
        side = request.query_params.get("side")
        if side is None:
            errors.append({"pointer": "#query/side", "code": "REQUIRED", "message": "YES or NO"})
        elif side not in ("YES", "NO"):
            errors.append({"pointer": "#query/side", "code": "INVALID_FORMAT", "message": "YES or NO"})
        raw = request.query_params.get("stake")
        stake = 0
        if raw is None:
            errors.append({"pointer": "#query/stake", "code": "REQUIRED", "message": "a stake in yip"})
        else:
            try:
                stake = parse_amount(raw)
            except ValueError:
                errors.append({"pointer": "#query/stake", "code": "INVALID_FORMAT", "message": "a positive yip amount"})
        if errors:
            raise validation_failed(errors)
        assert side is not None
        return quotes.quote(tx, m, principal.user_id, side=side, stake=stake)

    return await read(request, handler)


@router.get("/markets/{market_id}/predictions")
async def list_market_predictions(
    request: Request,
    market_id: str,
    principal: Principal = Depends(member_reader),  # noqa: B008
) -> Response:
    mid = path_id(market_id)
    ctx = ctx_of(request)
    key: bytes = request.app.state.settings.session_key
    operation = f"listMarketPredictions:{mid}"

    def run() -> dict[str, Any]:
        strict = not request.app.state.settings.is_production
        with translate_db_errors(), transaction(request.app.state.pool, strict_lock_order=strict) as tx:
            m = visibility.member_access(tx, mid, principal.user_id)
            require_active_account(principal)
            limit, cursor = page_params(request)
            now = tx.now()
            if not visibility.shows_identities(m, visibility.Channel.PREDICTION_LIST):
                # the fixed empty page: nothing about the market's predictions, whatever the caller or state
                return {"visibility": "NAMES_HIDDEN", **envelope([], now), "next_cursor": None}
            after = None
            if cursor is not None:
                after = decode_cursor(key, cursor, user_id=principal.user_id, operation=operation, filters={}, now=now)
            data, position = predictions.market_predictions(tx, ctx, m, principal.user_id, limit=limit, after=after)
            nxt = None if position is None else encode_cursor(
                key, user_id=principal.user_id, operation=operation, filters={}, position=position, now=now
            )  # fmt: skip
            return {"visibility": "OPEN", **envelope(data, now), "next_cursor": nxt}

    return json_response(200, await run_in_threadpool(run))


@router.get("/users/me/predictions")
async def list_my_predictions(request: Request, principal: Principal = Depends(member_reader)) -> Response:  # noqa: B008
    raw_cid = request.query_params.get("community_id")
    community_id: UUID | None = None
    if raw_cid is not None:
        try:
            community_id = UUID(raw_cid)
        except ValueError:
            raise validation_failed(
                [{"pointer": "#query/community_id", "code": "INVALID_FORMAT", "message": "a UUID"}]
            ) from None
    state = request.query_params.get("state", "ALL")
    if state not in ("ACTIVE", "SETTLED", "ALL"):
        raise validation_failed(
            [{"pointer": "#query/state", "code": "INVALID_FORMAT", "message": "ACTIVE, SETTLED or ALL"}]
        )
    filters = {"community_id": None if community_id is None else str(community_id), "state": state}

    def page(tx: Tx, limit: int, after: list[str] | None, _now: Any) -> tuple[list[dict[str, Any]], list[str] | None]:
        return predictions.my_predictions(
            tx, principal.user_id, community_id=community_id, state=state, limit=limit, after=after
        )

    return await paged(
        request,
        principal,
        "listMyPredictions",
        filters,
        page,
        extra=frozenset({"community_id", "state"}),
        before=lambda _tx: require_active_account(principal),
    )
