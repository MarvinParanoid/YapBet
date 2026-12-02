"""Router: users (getMe). Owner: stream E (M1.3 integration contracts §2, §3).

Registered once in ``yapbet.api.routes.ROUTERS``; only stream E edits this module. Endpoints use the shared
dependencies of ``yapbet.api.auth`` and the helpers of ``yapbet.api.common``.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from starlette.responses import Response

from yapbet.api import auth
from yapbet.api.common import read, reject_unknown_query
from yapbet.db.tx import Tx
from yapbet.identity import users
from yapbet.identity.sessions import Principal

router = APIRouter(prefix="/api/v1")


@router.get("/users/me")
async def get_me(request: Request, principal: Principal = Depends(auth.any_reader)) -> Response:  # noqa: B008
    """getMe: the caller's own account (members and staff; a ``DELETION_PENDING`` login may read it, api.md §2)."""
    reject_unknown_query(request)

    def handler(tx: Tx) -> dict[str, Any]:
        return users.me(tx, principal.user_id)

    return await read(request, handler)
