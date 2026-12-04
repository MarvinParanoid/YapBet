"""Router: the basic leaderboards (M1.9 A5, reputation.md §9) — ``listSeasons``, ``getResultsBoard``,
``getForecastingBoard``. Read-only; the computation is :mod:`yapbet.markets.boards`. A caller who is not an active
member of the community gets the generic ``404`` before any query parameter is validated (api.md §3.2)."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from starlette.responses import Response

from yapbet.api.auth import member_reader
from yapbet.api.common import paged, read, reject_unknown_query
from yapbet.db.tx import Tx
from yapbet.identity.sessions import Principal
from yapbet.markets import boards
from yapbet.platform.errors import validation_failed
from yapbet.resolution.common import visible_community

router = APIRouter(prefix="/api/v1")

_SEASON = re.compile(r"^[0-9]{4}-Q[1-4]$")


def _season(request: Request) -> str | None:
    raw = request.query_params.get("season")
    if raw is not None and not _SEASON.fullmatch(raw):
        raise validation_failed([{"pointer": "#query/season", "code": "INVALID_FORMAT", "message": "YYYY-Qn"}])
    return raw


@router.get("/communities/{community_id}/seasons")
async def list_seasons(request: Request, community_id: UUID,
                       principal: Principal = Depends(member_reader)) -> Response:  # noqa: B008  # fmt: skip
    """listSeasons: newest first."""

    def before(tx: Tx) -> None:
        visible_community(tx, community_id, principal.user_id)

    return await paged(
        request, principal, f"listSeasons:{community_id}", {},
        lambda tx, limit, after, now: boards.list_seasons(tx, community_id, principal.user_id, limit=limit,
                                                          after=after, now=now),
        before=before,
    )  # fmt: skip


async def _board(request: Request, community_id: UUID, principal: Principal,
                 compute: Callable[..., dict[str, Any]]) -> Response:  # fmt: skip
    k_member = request.app.state.settings.member_id_key

    def handler(tx: Tx) -> dict[str, Any]:
        visible_community(tx, community_id, principal.user_id)
        reject_unknown_query(request, frozenset({"season"}))
        season = _season(request)
        return compute(tx, k_member, community_id, principal.user_id, tx.now(), season=season)

    return await read(request, handler)


@router.get("/communities/{community_id}/leaderboards/results")
async def get_results_board(request: Request, community_id: UUID,
                            principal: Principal = Depends(member_reader)) -> Response:  # noqa: B008  # fmt: skip
    """getResultsBoard (net YAP in a season)."""
    return await _board(request, community_id, principal, boards.results_board)


@router.get("/communities/{community_id}/leaderboards/forecasting")
async def get_forecasting_board(request: Request, community_id: UUID,
                                principal: Principal = Depends(member_reader)) -> Response:  # noqa: B008  # fmt: skip
    """getForecastingBoard (mean Brier in a season)."""
    return await _board(request, community_id, principal, boards.forecasting_board)
