"""Router: ``listCommunityActivity`` (D72, PRV-F1). Owner: **stream C** of M1.6 (M1.6 integration contracts §2.3);
the feed is :mod:`yapbet.markets.activity`. Members only (``404`` for non-members, byte-identical); keyset cursors
bound to the caller and the community (PG-2); no counts; ``Cache-Control: no-store`` and no ``ETag`` (OC-7).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Request
from starlette.responses import Response

from yapbet.api.auth import member_reader
from yapbet.api.common import paged
from yapbet.api.routes.item_common import ctx_of, path_id
from yapbet.db.tx import Tx
from yapbet.identity.sessions import Principal
from yapbet.markets import activity
from yapbet.resolution.common import visible_community

router = APIRouter(prefix="/api/v1")


@router.get("/communities/{community_id}/activity")
async def list_community_activity(
    request: Request,
    community_id: str,
    principal: Principal = Depends(member_reader),  # noqa: B008
) -> Response:
    cid = path_id(community_id)
    ctx = ctx_of(request)

    def before(tx: Tx) -> None:
        visible_community(tx, cid, principal.user_id)

    def page(tx: Tx, limit: int, after: list[str] | None, now: datetime) -> Any:
        del now
        return activity.list_page(tx, ctx, community_id=cid, me=principal.user_id, limit=limit, after=after)

    return await paged(request, principal, "listCommunityActivity", {"community_id": str(cid)}, page, before=before)
