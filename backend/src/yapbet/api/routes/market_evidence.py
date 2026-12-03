"""Router: ``getEvidence`` (read-only; M1.8 stream A, contracts §2.1, §8.1) — one evidence item of a market proposal or
dispute claim, through the market's visibility guard. Links and notes only (D112): the backend never fetches a URL.
Mounted by the integrator (``api/routes/__init__.py``: ``("market_evidence", market_evidence.router)``).
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from starlette.responses import Response

from yapbet.api.auth import member_reader
from yapbet.api.common import read, reject_unknown_query
from yapbet.api.routes.item_common import ctx_of, path_id
from yapbet.db.tx import Tx
from yapbet.identity.sessions import Principal
from yapbet.markets import views

router = APIRouter(prefix="/api/v1")


@router.get("/evidence/{evidence_id}")
async def get_evidence(request: Request, evidence_id: str, principal: Principal = Depends(member_reader)) -> Response:  # noqa: B008
    eid = path_id(evidence_id)
    ctx = ctx_of(request)

    def handler(tx: Tx) -> Any:
        reject_unknown_query(request)
        return views.evidence_item_view(tx, ctx, eid, principal.user_id)

    return await read(request, handler)
