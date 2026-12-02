"""Router: staff account operations (``staffSuspendUser``, ``staffReinstateUser``, ``staffGetUser``,
``staffListAuditEvents``). Owner: stream A (M1.5 integration contracts §2, §3).

Registered once in ``yapbet.api.routes.ROUTERS`` (M1.5 foundation); only stream A edits this module. Staff routes use
``api.auth.staff_reader`` / ``staff_writer`` (anyone else gets the byte-identical ``404``) and the staff step-up of
``api.auth.require_staff_step_up`` (5 minutes; in production only a passkey assertion with user verification counts,
fail closed — SEC-ST3, DEC-4). Every action is audited with the request context; suspension needs a reason.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field
from starlette.responses import Response

from yapbet.api import auth
from yapbet.api.common import idempotent, paged, read, read_json, reject_unknown_query, validate
from yapbet.api.routes.auth import context
from yapbet.db.tx import Tx
from yapbet.identity import audit_view, suspension
from yapbet.identity.sessions import Principal
from yapbet.platform.errors import validation_failed

router = APIRouter(prefix="/api/v1")

staff_any_reader = auth.staff_reader("OPERATOR", "MODERATOR")
operator_reader = auth.staff_reader("OPERATOR")
CASE_ID = re.compile(r"[\x21-\x7E]{1,64}")  # OpenAPI StaffCaseId
staff_any_writer = auth.staff_writer("OPERATOR", "MODERATOR")
operator_writer = auth.staff_writer("OPERATOR")


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class StaffSuspensionRequest(Body):
    reason: str = Field(min_length=1, max_length=2000)
    until: datetime | None = Field(default=None, strict=False)


class StaffRemovalRequest(Body):
    reason: str = Field(min_length=1, max_length=2000)
    report_id: UUID | None = Field(default=None, strict=False)


def _step_up(request: Request, principal: Principal, now: datetime) -> None:
    auth.require_staff_step_up(principal, now, production=request.app.state.settings.is_production)


@router.get("/staff/users/{user_id}")
async def staff_get_user(request: Request, user_id: UUID,
                         principal: Principal = Depends(operator_reader)) -> Response:  # noqa: B008  # fmt: skip
    """staffGetUser: the minimal staff view of an account, audited ``STAFF_VIEWED`` (SEC-ST6) with the optional
    ``case_id``. OPERATOR only (auth §7.2 row 58, c26; M1.5 integration): a MODERATOR gets the staff ``404``."""
    reject_unknown_query(request, frozenset({"case_id"}))
    case_id = request.query_params.get("case_id")
    if case_id is not None and CASE_ID.fullmatch(case_id) is None:
        raise validation_failed([{"pointer": "#query/case_id", "code": "INVALID_FORMAT", "message": "StaffCaseId"}])
    ctx = context(request)

    def handler(tx: Tx) -> dict[str, Any]:
        _step_up(request, principal, tx.now())
        return suspension.staff_view(tx, principal, user_id, case_id=case_id, ctx=ctx)

    return await read(request, handler)


@router.post("/staff/users/{user_id}/suspension")
async def staff_suspend_user(request: Request, user_id: UUID,
                             principal: Principal = Depends(staff_any_writer)) -> Response:  # noqa: B008  # fmt: skip
    """staffSuspendUser (§7.2 row 45, c21): MODERATOR ≤ 7 days, OPERATOR any; all sessions revoked (SEC-SE8)."""
    reject_unknown_query(request)
    raw = await read_json(request)
    body = validate(StaffSuspensionRequest, raw)
    ctx = context(request)

    def handler(tx: Tx) -> tuple[int, dict[str, Any]]:
        _step_up(request, principal, tx.now())
        result = suspension.suspend(tx, principal, user_id, reason=body.reason, until=body.until, ctx=ctx)
        return 200, result.json()

    return await idempotent(request, principal, handler, body=raw)


@router.post("/staff/users/{user_id}/reinstatement")
async def staff_reinstate_user(request: Request, user_id: UUID,
                               principal: Principal = Depends(operator_writer)) -> Response:  # noqa: B008  # fmt: skip
    """staffReinstateUser: OPERATOR only; lifts a suspension."""
    reject_unknown_query(request)
    raw = await read_json(request)
    body = validate(StaffRemovalRequest, raw)
    ctx = context(request)

    def handler(tx: Tx) -> tuple[int, dict[str, Any]]:
        _step_up(request, principal, tx.now())
        return 200, suspension.reinstate(tx, principal, user_id, reason=body.reason, ctx=ctx).json()

    return await idempotent(request, principal, handler, body=raw)


@router.get("/staff/audit-events")
async def staff_list_audit_events(request: Request,
                                  principal: Principal = Depends(staff_any_reader)) -> Response:  # noqa: B008  # fmt: skip
    """staffListAuditEvents (SEC-AL6): OPERATOR all listed events, MODERATOR moderation entries; newest first."""
    role = principal.staff_role or ""

    def page(tx: Tx, limit: int, after: list[str] | None, now: datetime) -> Any:
        _step_up(request, principal, now)
        return audit_view.list_page(tx, role=role, limit=limit, after=after)

    return await paged(request, principal, "staffListAuditEvents", {"role": role}, page)
