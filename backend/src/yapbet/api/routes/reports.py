"""Router: ``reportContent`` (members), ``staffListReports``, ``staffGetReport``, ``staffDecideReport``,
``staffRemoveComment``, ``staffRemoveEvidence`` (M1.8 integration contracts §7.4, §7.5, D113; stream C). The effects are
:mod:`yapbet.moderation.reports`.

The staff operations are for OPERATOR and MODERATOR (everyone else gets the route-hiding ``404``) and need the 5-minute
staff step-up (SEC-ST3; the queue shows the reporter and the reported content). Writes follow api.md §3.2: session and
CSRF → existence (``404`` before the body) → body validation (``400``) → ``Idempotency-Key`` transaction.
``reportContent`` screens the free text for reliable personal-data patterns only (``400`` ``/text`` ``NOT_ALLOWED``).
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import Field, model_validator
from starlette.responses import Response

from yapbet.api import auth
from yapbet.api.common import idempotent, paged, read, read_json, reject_unknown_query, validate
from yapbet.api.routes.item_common import Body, RequiredMemberId, Text, ctx_of, not_allowed, path_id, run_tx
from yapbet.db.tx import Tx
from yapbet.identity.sessions import Principal
from yapbet.moderation import reports
from yapbet.resolution.common import visible_community

router = APIRouter(prefix="/api/v1")

staff_reader = auth.staff_reader("OPERATOR", "MODERATOR")
staff_writer = auth.staff_writer("OPERATOR", "MODERATOR")


def _step_up(request: Request, principal: Principal, tx: Tx) -> None:
    auth.require_staff_step_up(principal, tx.now(), production=request.app.state.settings.is_production)


class TargetIn(Body):
    type: Literal["MARKET", "CHALLENGE", "COMMENT", "EVIDENCE"]
    id: RequiredMemberId


class ReportIn(Body):
    target: TargetIn
    category: Literal["PROHIBITED_TOPIC", "HARASSMENT", "SPAM", "MISLEADING_RULES", "PERSONAL_DATA", "OTHER"]
    prohibited_category: Annotated[str, Field(pattern=r"^X([1-9]|1[0-6])$")] | None = None
    text: Annotated[Text, Field(min_length=1, max_length=reports.MAX_TEXT)] | None = None

    @model_validator(mode="after")
    def _prohibited_only_with_topic(self) -> ReportIn:
        if self.prohibited_category is not None and self.category != "PROHIBITED_TOPIC":
            raise ValueError("prohibited_category goes with PROHIBITED_TOPIC")
        return self


@router.post("/communities/{community_id}/reports")
async def report_content(
    request: Request,
    community_id: str,
    principal: Principal = Depends(auth.member_writer),  # noqa: B008
) -> Response:
    """reportContent: any active member; ``201`` for a new report, ``200`` with the existing one for a repeat."""
    cid = path_id(community_id)
    await run_tx(request, lambda tx: visible_community(tx, cid, principal.user_id))
    raw = await read_json(request)
    body = validate(ReportIn, raw)
    reject_unknown_query(request)
    if body.text is not None:
        reports.screen_text(body.text)
    rate_limits = request.app.state.rate_limits

    def handler(tx: Tx) -> tuple[int, Any]:
        auth.require_active_account(principal)
        created, view = reports.report_content(
            tx, rate_limits, user_id=principal.user_id, community_id=cid, target_type=body.target.type,
            target_id=body.target.id, category=body.category, prohibited_category=body.prohibited_category,
            text=body.text,
        )  # fmt: skip
        return (201 if created else 200), view

    return await idempotent(request, principal, handler, body=raw)


@router.get("/staff/reports")
async def staff_list_reports(
    request: Request,
    principal: Principal = Depends(staff_reader),  # noqa: B008
) -> Response:
    """staffListReports: ``OPEN`` first, oldest first (``status=ALL`` adds the decided ones; there is no
    ``IN_REVIEW``)."""
    status = request.query_params.get("status", "OPEN")

    def before(tx: Tx) -> None:
        _step_up(request, principal, tx)

    def page(tx: Tx, limit: int, after: list[str] | None, now: datetime) -> Any:
        del now
        if status not in ("OPEN", "ALL"):
            raise not_allowed("#query/status", "OPEN or ALL")
        return reports.staff_list(tx, status=status, limit=limit, after=after)

    return await paged(request, principal, "staffListReports", {"status": status}, page,
                       extra=frozenset({"status"}), before=before)  # fmt: skip


@router.get("/staff/reports/{report_id}")
async def staff_get_report(
    request: Request,
    report_id: str,
    principal: Principal = Depends(staff_reader),  # noqa: B008
) -> Response:
    """staffGetReport: audited ``STAFF_VIEWED`` (SEC-ST6)."""
    rid = path_id(report_id)

    def handler(tx: Tx) -> Any:
        _step_up(request, principal, tx)
        reject_unknown_query(request)
        return reports.staff_get(tx, rid, staff_user_id=principal.user_id)

    return await read(request, handler)


class DecisionIn(Body):
    action: Literal["START_REVIEW", "DISMISS", "MARK_ACTIONED"]
    reason: Annotated[Text, Field(min_length=1, max_length=2000)]


@router.post("/staff/reports/{report_id}/decision")
async def staff_decide_report(
    request: Request,
    report_id: str,
    principal: Principal = Depends(staff_writer),  # noqa: B008
) -> Response:
    """staffDecideReport: ``DISMISS`` or ``MARK_ACTIONED`` (hide or remove the content; the author is told the category
    only). ``START_REVIEW`` is refused: there is one queue and no ``IN_REVIEW`` state (D113)."""
    rid = path_id(report_id)

    def exists(tx: Tx) -> None:
        if tx.execute("SELECT 1 FROM report WHERE id = %s", (rid,)).fetchone() is None:
            raise auth.not_found()

    await run_tx(request, exists)
    reject_unknown_query(request)
    raw = await read_json(request)
    body = validate(DecisionIn, raw)
    if body.action == "START_REVIEW":
        raise not_allowed("/action", "there is no IN_REVIEW state")
    ctx = ctx_of(request)

    def handler(tx: Tx) -> tuple[int, Any]:
        _step_up(request, principal, tx)
        view, _audit, _index = reports.staff_decide(tx, ctx, staff_user_id=principal.user_id, report_id=rid,
                                                    action=body.action, reason=body.reason)  # fmt: skip
        return 200, view

    return await idempotent(request, principal, handler, body=raw)


class RemovalIn(Body):
    reason: Annotated[Text, Field(min_length=1, max_length=2000)]
    report_id: RequiredMemberId | None = None


async def _removal(request: Request, principal: Principal, target_type: str, target_id: str) -> Response:
    tid = path_id(target_id)

    table = "market_comment" if target_type == "COMMENT" else "evidence_item"

    def exists(tx: Tx) -> None:
        # plain existence: a replay of a completed removal must reach the idempotency record (the target is hidden)
        found = tx.execute(f"SELECT 1 FROM {table} WHERE id = %s", (tid,)).fetchone()
        if found is None:
            raise auth.not_found()

    await run_tx(request, exists)
    reject_unknown_query(request)
    raw = await read_json(request)
    body = validate(RemovalIn, raw)
    ctx = ctx_of(request)

    def handler(tx: Tx) -> tuple[int, Any]:
        _step_up(request, principal, tx)
        if target_type == "COMMENT":
            out = reports.remove_comment(tx, ctx, staff_user_id=principal.user_id, comment_id=tid, reason=body.reason,
                                         report_id=body.report_id)  # fmt: skip
        else:
            out = reports.remove_evidence(tx, ctx, staff_user_id=principal.user_id, evidence_id=tid, reason=body.reason,
                                          report_id=body.report_id)  # fmt: skip
        return 200, out

    return await idempotent(request, principal, handler, body=raw)


@router.post("/staff/comments/{comment_id}/removal")
async def staff_remove_comment(
    request: Request,
    comment_id: str,
    principal: Principal = Depends(staff_writer),  # noqa: B008
) -> Response:
    """staffRemoveComment: hide only (no YAP); ``MODERATION_ACTION`` entry and audit event in one transaction."""
    return await _removal(request, principal, "COMMENT", comment_id)


@router.post("/staff/evidence/{evidence_id}/removal")
async def staff_remove_evidence(
    request: Request,
    evidence_id: str,
    principal: Principal = Depends(staff_writer),  # noqa: B008
) -> Response:
    """staffRemoveEvidence: hide only (SEC-EV11: the hash stays in the resolution record and the log)."""
    return await _removal(request, principal, "EVIDENCE", evidence_id)
