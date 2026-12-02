"""Router: the M1.3 resolution slice of markets — ``proposeResolution``, ``openDispute``, ``decideDispute``
(unchanged by the split; made names-hidden-safe by stream B, D63). Owner: **stream B** of M1.6 (M1.6 integration
contracts §2.3). Responses are rendered by stream C's views (``markets.views``). Shared request helpers:
:mod:`yapbet.api.routes.item_common` (frozen).
"""

from __future__ import annotations

from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import Field
from starlette.responses import Response

from yapbet.api.auth import member_writer
from yapbet.api.routes.item_common import (
    Body,
    Text,
    item_write,
    market_advance,
    market_visible,
    parse_evidence,
)
from yapbet.db.tx import Tx
from yapbet.identity.sessions import Principal
from yapbet.markets import core, resolution_slice, views
from yapbet.resolution.common import Ctx

router = APIRouter(prefix="/api/v1")


class ProposeIn(Body):
    outcome: Literal["YES", "NO", "INVALID"]
    evidence: Annotated[list[Any], Field(min_length=1, max_length=10)]
    event_time: Any = None
    note: Any = None


class DisputeIn(Body):
    ground: Literal["WRONG_OUTCOME", "EVIDENCE_INSUFFICIENT", "WRONG_EVENT_TIME", "SHOULD_BE_INVALID", "OTHER"]
    reason: Annotated[Text, Field(min_length=1, max_length=2000)]
    evidence: Annotated[list[Any], Field(max_length=10)] = []  # noqa: RUF012 - pydantic copies field defaults


class DecisionIn(Body):
    decision: Literal["CONFIRM", "CHANGE", "INVALID"]
    outcome: Literal["YES", "NO", "INVALID"] | None = None
    reason: Annotated[Text, Field(min_length=1, max_length=2000)]


@router.post("/markets/{market_id}/resolution")
async def propose_resolution(
    request: Request,
    market_id: str,
    principal: Principal = Depends(member_writer),  # noqa: B008
) -> Response:
    def run(tx: Tx, ctx: Ctx, mid: UUID, body: Any, evidence: Any) -> tuple[int, Any]:
        m = resolution_slice.propose(
            tx, ctx, market_id=mid, user_id=principal.user_id, outcome=body.outcome, evidence=evidence
        )
        return 201, views.view(tx, ctx, m, principal.user_id)

    return await item_write(
        request,
        principal,
        market_id,
        visible=market_visible,
        advance=market_advance(core.Frozen.SKIP),
        body_model=ProposeIn,
        run=run,
        absent=("event_time", "note"),
        prepare=lambda body, _raw: parse_evidence(body.evidence),
    )


@router.post("/markets/{market_id}/disputes")
async def open_dispute(request: Request, market_id: str, principal: Principal = Depends(member_writer)) -> Response:  # noqa: B008
    def run(tx: Tx, ctx: Ctx, mid: UUID, body: Any, evidence: Any) -> tuple[int, Any]:
        m = resolution_slice.open_dispute(
            tx, ctx, market_id=mid, user_id=principal.user_id, ground=body.ground, reason=body.reason, evidence=evidence
        )
        return 201, views.dispute_view(tx, ctx, m, principal.user_id)

    return await item_write(
        request,
        principal,
        market_id,
        visible=market_visible,
        advance=market_advance(core.Frozen.RAISE),
        body_model=DisputeIn,
        run=run,
        prepare=lambda body, _raw: parse_evidence(body.evidence),
    )


@router.post("/markets/{market_id}/dispute/decision")
async def decide_dispute(request: Request, market_id: str, principal: Principal = Depends(member_writer)) -> Response:  # noqa: B008
    def run(tx: Tx, ctx: Ctx, mid: UUID, body: Any, _extra: Any) -> tuple[int, Any]:
        m = resolution_slice.decide(
            tx,
            ctx,
            market_id=mid,
            user_id=principal.user_id,
            decision=body.decision,
            outcome=body.outcome,
            reason=body.reason,
        )
        return 200, views.view(tx, ctx, m, principal.user_id)

    return await item_write(
        request,
        principal,
        market_id,
        visible=market_visible,
        advance=market_advance(core.Frozen.RAISE),
        body_model=DecisionIn,
        run=run,
    )
