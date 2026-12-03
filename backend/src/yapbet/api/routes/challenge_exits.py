"""Router: the exits that need a party — ``declineChallenge`` (H3), ``withdrawChallenge`` (H4) and
``consentToCancelChallenge`` (H6) (M1.7 integration contracts §2.1, §8). Owner: M1.7 stream B.

Not listed in ``yapbet.api.routes.ROUTERS`` by this stream (the integrator adds ``("challenge_exits",
challenge_exits.router)``); the tests mount it themselves. The write flow is the one of
``yapbet.api.routes.item_common.item_write``: existence → own ``advance`` (in its own transaction, so a time transition
the request triggers commits even when the request is refused) → the keyed idempotent transaction. The three bodies are
empty; the response is the ``Challenge`` view of the caller.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from starlette.responses import Response

from yapbet.api.auth import member_writer
from yapbet.api.routes.item_common import item_write
from yapbet.challenges import core, exits, service
from yapbet.challenges.core import Challenge, Frozen
from yapbet.db.tx import Tx
from yapbet.identity.sessions import Principal
from yapbet.resolution.common import Ctx

router = APIRouter(prefix="/api/v1")

Action = Callable[..., Challenge]


def _visible(tx: Tx, cid: UUID, user: UUID) -> Any:
    return core.visible(tx, cid, user)


def _advance(tx: Tx, ctx: Ctx, cid: UUID) -> Any:
    return core.advance_by_id(tx, ctx, cid, frozen=Frozen.SKIP)


async def _exit(request: Request, principal: Principal, challenge_id: str, action: Action) -> Response:
    def run(tx: Tx, ctx: Ctx, chid: UUID, _body: Any, _extra: Any) -> tuple[int, Any]:
        ch = action(tx, ctx, challenge_id=chid, user_id=principal.user_id)
        return 200, service.view(tx, ctx, ch, principal.user_id)

    return await item_write(
        request, principal, challenge_id, visible=_visible, advance=_advance, body_model=None, run=run
    )


@router.post("/challenges/{challenge_id}/decline")
async def decline_challenge(
    request: Request,
    challenge_id: str,
    principal: Principal = Depends(member_writer),  # noqa: B008
) -> Response:
    return await _exit(request, principal, challenge_id, exits.decline)


@router.post("/challenges/{challenge_id}/withdrawal")
async def withdraw_challenge(
    request: Request,
    challenge_id: str,
    principal: Principal = Depends(member_writer),  # noqa: B008
) -> Response:
    return await _exit(request, principal, challenge_id, exits.withdraw)


@router.post("/challenges/{challenge_id}/cancel-consent")
async def consent_to_cancel_challenge(
    request: Request,
    challenge_id: str,
    principal: Principal = Depends(member_writer),  # noqa: B008
) -> Response:
    return await _exit(request, principal, challenge_id, exits.consent_to_cancel)
