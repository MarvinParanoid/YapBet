"""Router: predictions — ``placePrediction`` and ``listMarketPredictions`` (M1.3, unchanged by the split) and, added
by stream B, ``quotePrediction``, ``reviseForecast`` and ``listMyPredictions``. Owner: **stream B** of M1.6 (M1.6
integration contracts §2.3). Shared request helpers: :mod:`yapbet.api.routes.item_common` (frozen).
"""

from __future__ import annotations

from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from starlette.concurrency import run_in_threadpool
from starlette.responses import Response

from yapbet.api.auth import member_reader, member_writer
from yapbet.api.common import reject_unknown_query
from yapbet.api.responses import envelope, json_response
from yapbet.api.routes.item_common import (
    Amount,
    Body,
    ctx_of,
    item_write,
    list_limit,
    market_advance,
    market_visible,
    path_id,
)
from yapbet.db.errors import translate_db_errors
from yapbet.db.tx import Tx, transaction
from yapbet.identity.sessions import Principal
from yapbet.markets import core, predictions, visibility
from yapbet.resolution.common import Ctx

router = APIRouter(prefix="/api/v1")


class PlacePredictionIn(Body):
    side: Literal["YES", "NO"]
    stake: Amount
    probability: Any = None


@router.post("/markets/{market_id}/predictions")
async def place_prediction(request: Request, market_id: str, principal: Principal = Depends(member_writer)) -> Response:  # noqa: B008
    def run(tx: Tx, ctx: Ctx, mid: UUID, body: Any, _extra: Any) -> tuple[int, Any]:
        out = predictions.place_prediction(
            tx, ctx, market_id=mid, user_id=principal.user_id, side=body.side, stake=body.stake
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
        absent=("probability",),
    )


@router.get("/markets/{market_id}/predictions")
async def list_market_predictions(
    request: Request,
    market_id: str,
    principal: Principal = Depends(member_reader),  # noqa: B008
) -> Response:
    mid = path_id(market_id)
    ctx = ctx_of(request)

    def run() -> dict[str, Any]:
        strict = not request.app.state.settings.is_production
        with translate_db_errors(), transaction(request.app.state.pool, strict_lock_order=strict) as tx:
            m = visibility.member_access(tx, mid, principal.user_id)
            reject_unknown_query(request, frozenset({"cursor", "limit"}))
            limit = list_limit(request)
            body = envelope(predictions.predictions_view(tx, ctx, m, principal.user_id, limit), tx.now())
            return {"visibility": "OPEN", **body, "next_cursor": None}

    return json_response(200, await run_in_threadpool(run))
