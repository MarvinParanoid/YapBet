"""Router: ``listNotifications`` and ``markNotificationsRead`` (M1.8 integration contracts §7.3, D111; stream C). In-app
only; the effects are :mod:`yapbet.notifications.inbox`. Any live session (a staff account reads its own
``REPORT_FILED``
notices); a member reads only their own rows. Listing writes the caller's due reminders first (idempotent by key, by the
database clock). Marking is naturally idempotent (a sent ``Idempotency-Key`` is honoured, api.md §5).
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BeforeValidator, Field, model_validator
from starlette.responses import Response

from yapbet.api.auth import any_reader, any_writer, require_active_account
from yapbet.api.common import idempotent, paged, read_json, reject_unknown_query, validate, write
from yapbet.api.responses import envelope, json_response
from yapbet.api.routes.item_common import Body, Timestamp
from yapbet.db.tx import Tx
from yapbet.identity.sessions import Principal
from yapbet.notifications import inbox
from yapbet.platform.errors import validation_failed

router = APIRouter(prefix="/api/v1")


def _uuid(value: Any) -> Any:
    if not isinstance(value, str):
        raise ValueError("a UUID")  # noqa: TRY004 - pydantic reports only ValueError as a field error
    return UUID(value)


class MarkIn(Body):
    notification_ids: (
        Annotated[list[Annotated[UUID, BeforeValidator(_uuid)]], Field(min_length=1, max_length=100)] | None
    ) = None
    up_to: Timestamp | None = None

    @model_validator(mode="after")
    def _one_of(self) -> MarkIn:
        if (self.notification_ids is None) == (self.up_to is None):
            raise ValueError("exactly one of notification_ids and up_to")
        if self.notification_ids is not None and len(set(self.notification_ids)) != len(self.notification_ids):
            raise ValueError("notification_ids must be unique")
        return self


@router.get("/users/me/notifications")
async def list_notifications(
    request: Request,
    principal: Principal = Depends(any_reader),  # noqa: B008
) -> Response:
    raw = request.query_params.get("unread_only", "false")
    if raw not in ("true", "false"):
        raise validation_failed([{"pointer": "#query/unread_only", "code": "INVALID_TYPE", "message": "a boolean"}])
    unread_only = raw == "true"

    def page(tx: Tx, limit: int, after: list[str] | None, now: datetime) -> Any:
        del now
        require_active_account(principal)
        return inbox.list_page(tx, principal.user_id, limit=limit, after=after, unread_only=unread_only)

    return await paged(
        request, principal, "listNotifications", {"unread_only": raw}, page, extra=frozenset({"unread_only"})
    )


@router.post("/users/me/notifications/read")
async def mark_notifications_read(
    request: Request,
    principal: Principal = Depends(any_writer),  # noqa: B008
) -> Response:
    raw = await read_json(request)
    body = validate(MarkIn, raw)
    reject_unknown_query(request)

    def fn(tx: Tx) -> dict[str, Any]:
        require_active_account(principal)
        marked, unread = inbox.mark_read(tx, principal.user_id, ids=body.notification_ids, up_to=body.up_to)
        return {"marked": marked, "unread_count": unread}

    if request.headers.get("idempotency-key") is not None:  # naturally idempotent: honoured if sent (api.md §5)
        return await idempotent(request, principal, lambda tx: (200, fn(tx)), body=raw)

    def run(tx: Tx) -> dict[str, Any]:
        return envelope(fn(tx), tx.now())

    return json_response(200, await write(request, run))
