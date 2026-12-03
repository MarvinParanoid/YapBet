"""Router: ``getChallengePreferences`` and ``updateChallengePreferences`` (stream A of M1.7, contracts §2.1, §7.6;
SEC-CH3, D93). Community-scoped path, global effect; private to the caller. ``PUT`` replaces the "accept challenges"
switch and the blocked set of this community's members; it is naturally idempotent, so the ``Idempotency-Key`` is
optional (api.md §5).

**Not in ``ROUTERS`` yet** — the integrator adds ``("challenge_preferences", challenge_preferences.router)`` to
``yapbet.api.routes.ROUTERS`` (contracts §2.3).
"""

from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import Field
from starlette.responses import Response

from yapbet.api.auth import member_reader, member_writer, require_active_account
from yapbet.api.common import idempotent, read, read_json, reject_unknown_query, validate, write
from yapbet.api.responses import envelope, json_response
from yapbet.api.routes.item_common import Body, RequiredMemberId, ctx_of, path_id, run_tx
from yapbet.challenges import preferences
from yapbet.db.tx import Tx
from yapbet.identity.sessions import Principal
from yapbet.platform.errors import validation_failed
from yapbet.resolution.common import visible_community

router = APIRouter(prefix="/api/v1")


@router.get("/communities/{community_id}/me/challenge-preferences")
async def get_challenge_preferences(
    request: Request,
    community_id: str,
    principal: Principal = Depends(member_reader),  # noqa: B008
) -> Response:
    cid = path_id(community_id)
    ctx = ctx_of(request)

    def handler(tx: Tx) -> Any:
        visible_community(tx, cid, principal.user_id)
        reject_unknown_query(request)
        return preferences.view(tx, ctx, cid, principal.user_id)

    return await read(request, handler)


class PreferencesIn(Body):
    accepting_challenges: bool
    blocked_member_ids: Annotated[list[RequiredMemberId], Field(max_length=preferences.MAX_BLOCKED)]


@router.put("/communities/{community_id}/me/challenge-preferences")
async def update_challenge_preferences(
    request: Request,
    community_id: str,
    principal: Principal = Depends(member_writer),  # noqa: B008
) -> Response:
    cid = path_id(community_id)
    ctx = ctx_of(request)
    await run_tx(request, lambda tx: visible_community(tx, cid, principal.user_id))
    raw = await read_json(request)
    body = validate(PreferencesIn, raw)
    ids: list[UUID] = body.blocked_member_ids
    if len(set(ids)) != len(ids):
        raise validation_failed(
            [{"pointer": "/blocked_member_ids", "code": "INVALID_FORMAT", "message": "member ids must be unique"}]
        )

    def fn(tx: Tx) -> Any:
        require_active_account(principal)
        return preferences.replace(
            tx, ctx, community_id=cid, user_id=principal.user_id, accepting=body.accepting_challenges,
            blocked_member_ids=ids,
        )  # fmt: skip

    if request.headers.get("idempotency-key") is not None:  # naturally idempotent: honoured if sent (api.md §5)
        return await idempotent(request, principal, lambda tx: (200, fn(tx)), body=raw)

    def run(tx: Tx) -> dict[str, Any]:
        return envelope(fn(tx), tx.now())

    return json_response(200, await write(request, run))
