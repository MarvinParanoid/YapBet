"""Router: market lifecycle and moderation entry — ``createMarket`` (M1.3, unchanged by the split) and, added by
stream A, consent, decline, withdraw, clarification and creator cancel. Owner: **stream A** of M1.6 (M1.6 integration
contracts §2.3). Shared request helpers: :mod:`yapbet.api.routes.item_common` (frozen).
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import Field
from starlette.responses import Response

from yapbet.api.auth import member_writer, require_active_account
from yapbet.api.common import idempotent, read_json, validate
from yapbet.api.routes.item_common import (
    Body,
    MemberId,
    Text,
    Timestamp,
    ctx_of,
    not_allowed,
    path_id,
    require_absent,
    run_tx,
)
from yapbet.db.tx import Tx
from yapbet.identity.sessions import Principal
from yapbet.markets import lifecycle, views
from yapbet.resolution.common import visible_community

router = APIRouter(prefix="/api/v1")


class CreateMarketIn(Body):
    question: Annotated[Text, Field(min_length=10, max_length=200)]
    yes_criteria: Annotated[Text, Field(min_length=1, max_length=1000)]
    source: Annotated[Text, Field(min_length=1, max_length=500)]
    close_at: Timestamp
    resolve_by: Timestamp
    resolver_member_id: MemberId = None
    reviewer_member_id: MemberId = None
    subject_member_id: Any = None
    ambiguity_rule: Literal["RESOLVER_DECIDES", "INVALID"]
    visibility: Literal["OPEN", "NAMES_HIDDEN"] | None = None
    prohibited_categories_confirmed: Literal[True]


@router.post("/communities/{community_id}/markets")
async def create_market(request: Request, community_id: str, principal: Principal = Depends(member_writer)) -> Response:  # noqa: B008
    cid = path_id(community_id)
    ctx = ctx_of(request)
    await run_tx(request, lambda tx: visible_community(tx, cid, principal.user_id))
    raw = await read_json(request)
    body = validate(CreateMarketIn, raw)
    require_absent(raw, "subject_member_id")
    if body.visibility == "NAMES_HIDDEN":
        raise not_allowed("/visibility", "names-hidden markets are not available in this version")

    def handler(tx: Tx) -> tuple[int, Any]:
        require_active_account(principal)
        m, _rules = lifecycle.create(
            tx,
            ctx,
            community_id=cid,
            user_id=principal.user_id,
            question=body.question,
            yes_criteria=body.yes_criteria,
            source=body.source,
            close_at=body.close_at,
            resolve_by=body.resolve_by,
            ambiguity_rule=body.ambiguity_rule,
            resolver_member_id=body.resolver_member_id,
            reviewer_member_id=body.reviewer_member_id,
        )
        return 201, views.view(tx, ctx, m, principal.user_id)

    return await idempotent(request, principal, handler, body=raw)
