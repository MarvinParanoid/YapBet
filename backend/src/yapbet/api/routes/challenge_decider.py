"""Router: ``nominateChallengeDecider`` (H13, M1.8 contracts §3.9, §8.1; D115). Owner: **stream B** of M1.8. Registered
by the integrator in ``yapbet.api.routes.ROUTERS`` (area ``challenge_decider``); the write flow is
:func:`yapbet.api.routes.item_common.item_write` (existence → validation → the request's own ``advance`` → idempotent
transaction). H13 moves no YAP and continues during ``settlement_frozen`` (a frozen settling step waits)."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from starlette.responses import Response

from yapbet.api.auth import member_writer
from yapbet.api.routes.item_common import Body, RequiredMemberId, item_write
from yapbet.challenges import core, disputes, views
from yapbet.challenges.core import Frozen
from yapbet.db.tx import Tx
from yapbet.identity.sessions import Principal
from yapbet.resolution.common import Ctx

router = APIRouter(prefix="/api/v1")


class NominateIn(Body):
    nominee_member_id: RequiredMemberId


@router.post("/challenges/{challenge_id}/decider-nomination")
async def nominate_challenge_decider(
    request: Request,
    challenge_id: str,
    principal: Principal = Depends(member_writer),  # noqa: B008
) -> Response:
    def run(tx: Tx, ctx: Ctx, chid: UUID, body: Any, _extra: Any) -> tuple[int, Any]:
        ch = disputes.nominate(
            tx, ctx, challenge_id=chid, user_id=principal.user_id, nominee_member_id=body.nominee_member_id
        )
        return 200, views.view(tx, ctx, ch, principal.user_id)

    return await item_write(
        request,
        principal,
        challenge_id,
        visible=core.visible,
        advance=lambda tx, ctx, cid: core.advance_by_id(tx, ctx, cid, frozen=Frozen.SKIP),
        body_model=NominateIn,
        run=run,
    )


@router.post("/challenges/{challenge_id}/arbitration-refusal")
async def decline_challenge_arbitration(
    request: Request,
    challenge_id: str,
    principal: Principal = Depends(member_writer),  # noqa: B008
) -> Response:
    """declineChallengeArbitration (D118): the named arbiter declines; the dispute continues without an arbiter."""

    def run(tx: Tx, ctx: Ctx, chid: UUID, _body: Any, _extra: Any) -> tuple[int, Any]:
        ch = disputes.decline_arbitration(tx, ctx, challenge_id=chid, user_id=principal.user_id)
        return 200, views.view(tx, ctx, ch, principal.user_id)

    return await item_write(
        request,
        principal,
        challenge_id,
        visible=core.visible,
        advance=lambda tx, ctx, cid: core.advance_by_id(tx, ctx, cid, frozen=Frozen.SKIP),
        body_model=None,
        run=run,
    )
