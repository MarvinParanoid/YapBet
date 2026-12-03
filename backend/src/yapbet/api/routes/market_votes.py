"""Router: ``castDisputeVote`` (V1; M1.8 stream A, contracts §2.1, §8.1) — the one vote of an eligible member in the
``VOTING`` stage of a market dispute. Mounted by the integrator (``api/routes/__init__.py``: ``("market_votes",
market_votes.router)``). The response is ``VoteRecorded`` (the caller's own vote); nothing about any other vote or
voter is ever returned. Request flow: :func:`yapbet.api.routes.item_common.item_write`.
"""

from __future__ import annotations

from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from starlette.responses import Response

from yapbet.api.auth import member_writer
from yapbet.api.routes.item_common import Body, item_write, market_advance, market_visible
from yapbet.db.tx import Tx
from yapbet.identity.sessions import Principal
from yapbet.markets import core, votes
from yapbet.resolution.common import Ctx, fmt

router = APIRouter(prefix="/api/v1")


class VoteIn(Body):
    vote: Literal["YES", "NO", "INVALID"]


@router.post("/markets/{market_id}/dispute/votes")
async def cast_vote(request: Request, market_id: str, principal: Principal = Depends(member_writer)) -> Response:  # noqa: B008
    def run(tx: Tx, ctx: Ctx, mid: UUID, body: Any, _extra: Any) -> tuple[int, Any]:
        m, t = votes.cast_vote(tx, ctx, market_id=mid, user_id=principal.user_id, vote=body.vote)
        return 201, {"market_id": str(m.id), "my_vote": body.vote, "recorded_at": fmt(t)}

    return await item_write(
        request,
        principal,
        market_id,
        visible=market_visible,
        advance=market_advance(core.Frozen.SKIP),
        body_model=VoteIn,
        run=run,
    )
