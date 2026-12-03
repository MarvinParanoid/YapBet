"""Router: ``listMyTasks`` (M1.8 integration contracts §7.3, D111; stream C): what is waiting for the caller, derived
from
state at read time by :mod:`yapbet.notifications.tasks`. Any live session (members see their required actions and
deadlines; staff see the report queue as ``HANDLE_REPORT``); keyset cursors bound to the caller and the filter (PG-2);
``Cache-Control: no-store`` (app middleware). ``community_id`` restricts to one community; an unknown or foreign id
gives
an empty page, never an error.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from starlette.responses import Response

from yapbet.api.auth import any_reader, require_active_account
from yapbet.api.common import paged
from yapbet.db.tx import Tx
from yapbet.identity.sessions import Principal
from yapbet.notifications import tasks
from yapbet.platform.errors import validation_failed

router = APIRouter(prefix="/api/v1")


@router.get("/users/me/tasks")
async def list_my_tasks(
    request: Request,
    principal: Principal = Depends(any_reader),  # noqa: B008
) -> Response:
    raw = request.query_params.get("community_id")
    cid: UUID | None = None
    if raw is not None:
        try:
            cid = UUID(raw)
        except ValueError:
            raise validation_failed([{"pointer": "#query/community_id", "code": "INVALID_FORMAT",
                                      "message": "a UUID"}]) from None  # fmt: skip

    def page(tx: Tx, limit: int, after: list[str] | None, now: datetime) -> Any:
        del now
        require_active_account(principal)
        return tasks.list_page(tx, principal.user_id, community_id=cid, limit=limit, after=after)

    return await paged(
        request, principal, "listMyTasks", {"community_id": raw}, page, extra=frozenset({"community_id"})
    )
