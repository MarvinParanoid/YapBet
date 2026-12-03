"""Router: staff community operations (``staffRevokeInvitation``, ``staffRemoveMember``). Owner: stream B (M1.5
integration contracts §2, §3).

Registered once in ``yapbet.api.routes.ROUTERS`` (M1.5 foundation); only stream B edits this module. Staff routes use
``api.auth.staff_reader`` / ``staff_writer`` and ``api.auth.require_staff_step_up``: anyone without the staff role of
auth §7.2 gets the ``404`` of an unknown route (SEC-ST4, api.md §8.2) — ``staffRemoveMember`` is for operators and
moderators (row 9), ``staffRevokeInvitation`` for operators only (row 6). Every staff action needs an authentication
within 5 minutes (SEC-UP1, SEC-ST3) and is audited in its transaction (SEC-ST5); both append ``MODERATION_ACTION`` to
the community log (targets ``MEMBER`` and ``INVITATION``). Both are ``POST`` actions with a required body and a
required ``Idempotency-Key`` (api.md §5.1); the former ``DELETE`` form of ``staffRevokeInvitation`` is not mounted
(M1.5 publication corrections: a body on ``DELETE`` is dropped by some proxies, and no alias is kept).
"""

from __future__ import annotations

import hashlib
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import Field
from starlette.responses import Response

from yapbet.api import auth
from yapbet.api.common import idempotent, read, read_json, reject_unknown_query, validate
from yapbet.api.routes.auth import Body
from yapbet.api.routes.communities import OptionalUuid, _check, log_context
from yapbet.communities import governance, invitations, members
from yapbet.db.tx import Tx
from yapbet.errors import NotFound
from yapbet.identity.sessions import Principal

router = APIRouter(prefix="/api/v1")

staff_remover = auth.staff_writer("OPERATOR", "MODERATOR")
operator_writer = auth.staff_writer("OPERATOR")


class StaffRemovalRequest(Body):
    reason: str = Field(min_length=1, max_length=2000)
    report_id: OptionalUuid = None


class StaffClosureRequest(Body):
    reason: str = Field(min_length=1, max_length=2000)


class StaffInvitationRevocationRequest(Body):
    """SEC-ST5: the staff reason is mandatory (M1.5 integration); ``case_id`` as OpenAPI ``StaffCaseId``."""

    reason: str = Field(min_length=1, max_length=2000)
    case_id: str | None = Field(default=None, pattern=r"^[\x21-\x7E]{1,64}$")


def audit_event_id(entry_hash: bytes) -> UUID:
    """The ``audit_event_id`` of a staff response: ``audit_event`` is keyed by ``seq``, so the id is derived from the
    event's ``entry_hash`` exactly as ``api/routes/staff.py`` derives it (one derivation, M1.3 report gap)."""
    return UUID(bytes=hashlib.sha256(b"yapbet/v1/audit-event-id" + entry_hash).digest()[:16], version=8)


def _step_up(request: Request, principal: Principal, tx: Tx) -> None:
    auth.require_staff_step_up(principal, tx.now(), production=request.app.state.settings.is_production)


@router.post("/staff/communities/{community_id}/members/{member_id}/removal")
async def staff_remove_member(request: Request, community_id: UUID, member_id: UUID,
                              principal: Principal = Depends(staff_remover)) -> Response:  # noqa: B008  # fmt: skip
    """staffRemoveMember: ``REMOVED`` with a mandatory reason; ``MODERATION_ACTION`` + audit in one transaction."""
    k_member = request.app.state.settings.member_id_key

    def exists(tx: Tx) -> None:
        if not members.exists_for_staff(tx, k_member, community_id, member_id):
            raise auth.not_found()

    await _check(request, exists)
    reject_unknown_query(request)
    raw = await read_json(request)
    body = validate(StaffRemovalRequest, raw)
    ctx = log_context(request)

    def handler(tx: Tx) -> tuple[int, dict[str, Any]]:
        _step_up(request, principal, tx)
        done = members.staff_remove_member(tx, ctx, community_id=community_id, staff_user_id=principal.user_id,
                                           member_id=member_id, reason=body.reason,
                                           report_id=body.report_id)  # fmt: skip
        row = tx.execute("SELECT entry_hash FROM audit_event WHERE seq = %s", (done["audit_seq"],)).fetchone()
        assert row is not None
        return 200, {
            "target": {"type": "USER", "id": str(done["user_id"])},
            "action": "REMOVED",
            "audit_event_id": str(audit_event_id(bytes(row[0]))),
            "log_index": done["log_index"],
            "at": done["at"],
        }

    return await idempotent(request, principal, handler, body=raw)


@router.post("/staff/communities/{community_id}/invitations/{invitation_id}/revocation")
async def staff_revoke_invitation(request: Request, community_id: UUID, invitation_id: UUID,
                                  principal: Principal = Depends(operator_writer)) -> Response:  # noqa: B008  # fmt: skip
    """staffRevokeInvitation (operators): immediate; ``MODERATION_ACTION`` (target ``INVITATION``) + audited
    ``STAFF_INVITATION_REVOKED`` with the mandatory staff reason and the optional case id (SEC-ST5); ``204``. An
    invitation that is already revoked stays revoked and nothing is written (still ``204``)."""

    def exists(tx: Tx) -> None:
        if not invitations.belongs(tx, community_id, invitation_id):
            raise auth.not_found()

    await _check(request, exists)
    reject_unknown_query(request)
    raw = await read_json(request)
    body = validate(StaffInvitationRevocationRequest, raw)
    ctx = log_context(request)

    def handler(tx: Tx) -> tuple[int, None]:
        _step_up(request, principal, tx)
        invitations.staff_revoke(tx, ctx, community_id=community_id, staff_user_id=principal.user_id,
                                 invitation_id=invitation_id, reason=body.reason, case_id=body.case_id)  # fmt: skip
        return 204, None

    replayed = (await idempotent(request, principal, handler, body=raw)).headers.get("Idempotent-Replayed")
    return Response(status_code=204, headers={"Idempotent-Replayed": replayed} if replayed else None)


staff_closure_reader = auth.staff_reader("OPERATOR", "MODERATOR")


def _community_exists(tx: Tx, community_id: UUID) -> None:
    if tx.execute("SELECT 1 FROM community WHERE id = %s", (community_id,)).fetchone() is None:
        raise auth.not_found()


@router.post("/staff/communities/{community_id}/closure")
async def staff_close_community(request: Request, community_id: UUID,
                                principal: Principal = Depends(operator_writer)) -> Response:  # noqa: B008  # fmt: skip
    """staffCloseCommunity (M1.8, D110, D117; operators, step-up): closes the community in one short transaction (one
    ``MODERATION_ACTION`` entry with ``target_type COMMUNITY``, audit, ``COMMUNITY_CLOSED`` notifications) and answers
    with the closure's progress; the cascade itself is the time engine's. A repeat appends nothing."""
    await _check(request, lambda tx: _community_exists(tx, community_id))
    reject_unknown_query(request)
    raw = await read_json(request)
    body = validate(StaffClosureRequest, raw)
    ctx = log_context(request)

    def handler(tx: Tx) -> tuple[int, dict[str, Any]]:
        _step_up(request, principal, tx)
        result = governance.staff_close(tx, ctx, community_id=community_id, staff_user_id=principal.user_id,
                                        reason=body.reason)  # fmt: skip
        row = tx.execute(
            """SELECT entry_hash FROM audit_event
                WHERE action = 'STAFF_COMMUNITY_CLOSED' AND target_id = %s ORDER BY seq LIMIT 1""",
            (community_id,),
        ).fetchone()
        assert row is not None
        return 200, {**result, "audit_event_id": str(audit_event_id(bytes(row[0])))}

    return await idempotent(request, principal, handler, body=raw)


@router.get("/staff/communities/{community_id}/closure")
async def get_community_closure(request: Request, community_id: UUID,
                                principal: Principal = Depends(staff_closure_reader)) -> Response:  # noqa: B008  # fmt: skip
    """getCommunityClosure (M1.8, D117): the closure record and the cascade's progress (counts and statuses only);
    ``financially_complete`` only when nothing is pending and no escrow holds YAP. A community that is not closed is
    ``404``."""
    reject_unknown_query(request)

    def handler(tx: Tx) -> dict[str, Any]:
        _community_exists(tx, community_id)
        try:
            return governance.closure_result(tx, community_id)
        except NotFound as exc:
            raise auth.not_found() from exc

    return await read(request, handler)
