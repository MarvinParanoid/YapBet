"""Router: ``staffListReviewRequests`` and ``staffDecideReviewRequest`` (D67, D79; ``listMyReviewRequests`` is in
``markets``). Owner: **stream A** of M1.6 (contracts §2.3). OPERATOR and MODERATOR (permission row 44); everyone else
gets the route-hiding ``404``. Both need the 5-minute staff step-up (SEC-ST3; the queue shows submitted texts).
Decisions are audit-only (no community-log entry, D79); see :mod:`yapbet.markets.review_requests`.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import Field
from starlette.responses import Response

from yapbet.api import auth
from yapbet.api.common import idempotent, paged, read_json, reject_unknown_query, validate
from yapbet.api.routes.item_common import Body, Text, ctx_of, path_id, run_tx
from yapbet.challenges import review as challenge_review
from yapbet.db.tx import Tx
from yapbet.identity.sessions import Principal
from yapbet.markets import review_requests
from yapbet.platform.errors import validation_failed

router = APIRouter(prefix="/api/v1")

staff_reader = auth.staff_reader("OPERATOR", "MODERATOR")
staff_writer = auth.staff_writer("OPERATOR", "MODERATOR")


def _step_up(request: Request, principal: Principal, tx: Tx) -> None:
    auth.require_staff_step_up(principal, tx.now(), production=request.app.state.settings.is_production)


@router.get("/staff/review-requests")
async def staff_list_review_requests(request: Request, principal: Principal = Depends(staff_reader)) -> Response:  # noqa: B008
    """staffListReviewRequests: pending, unexpired submissions, oldest first (keyset cursor)."""

    def fn(tx: Tx, limit: int, after: list[str] | None, now: Any) -> tuple[list[dict[str, Any]], list[str] | None]:
        return review_requests.list_for_staff(tx, limit=limit, after=after, now=now)

    return await paged(request, principal, "staffListReviewRequests", {}, fn,
                       before=lambda tx: _step_up(request, principal, tx))  # fmt: skip


class DecisionIn(Body):
    """Owner decision 5 (M1.6 acceptance): ``staff_note`` is internal (the audit reason; never shown to the
    submitter); ``rejection_category`` and ``author_message`` are the author-facing reason of a rejection (at least one
    of them; neither is allowed on an approval)."""

    decision: Literal["APPROVE", "REJECT"]
    staff_note: Annotated[Text, Field(min_length=1, max_length=2000)]
    rejection_category: Annotated[str, Field(pattern=r"^X([1-9]|1[0-6])$")] | None = None
    author_message: Annotated[Text, Field(min_length=1, max_length=1000)] | None = None


def _check_reasons(body: DecisionIn) -> None:
    if body.decision == "APPROVE":
        extra = [f for f in ("rejection_category", "author_message") if getattr(body, f) is not None]
        if extra:
            raise validation_failed(
                [{"pointer": f"/{f}", "code": "NOT_ALLOWED", "message": "only with a rejection"} for f in extra]
            )
    elif body.rejection_category is None and body.author_message is None:
        raise validation_failed(
            [{"pointer": "/author_message", "code": "REQUIRED",
              "message": "a rejection needs a rejection_category or an author_message"}]
        )  # fmt: skip


@router.post("/staff/review-requests/{review_request_id}/decision")
async def staff_decide_review_request(request: Request, review_request_id: str,
                                      principal: Principal = Depends(staff_writer)) -> Response:  # noqa: B008  # fmt: skip
    """staffDecideReviewRequest: approve (creation re-run, consent still required) or reject; audited, nothing
    member-visible for a rejection. An expired request is marked ``EXPIRED`` first (own transaction)."""
    rid = path_id(review_request_id)

    def exists(tx: Tx) -> None:
        if review_requests.get(tx, rid) is None:
            raise auth.not_found()

    await run_tx(request, exists)
    reject_unknown_query(request)
    raw = await read_json(request)
    body = validate(DecisionIn, raw)
    _check_reasons(body)
    ctx = ctx_of(request)
    await run_tx(request, lambda tx: review_requests.expire_one(tx, rid))

    def handler(tx: Tx) -> tuple[int, Any]:
        _step_up(request, principal, tx)
        found = review_requests.get(tx, rid)
        if found is not None and found.item_type == "CHALLENGE":
            # M1.7 granted exception (contracts §2.4): a held challenge is approved or rejected by its own module
            challenge_review.decide(
                tx, ctx, request_id=rid, staff_user_id=principal.user_id, decision=body.decision,
                staff_note=body.staff_note, rejection_category=body.rejection_category,
                author_message=body.author_message,
            )  # fmt: skip
            rr = review_requests.get(tx, rid)
            assert rr is not None
        else:
            rr, _market = review_requests.decide(
                tx, ctx, request_id=rid, staff_user_id=principal.user_id, decision=body.decision,
                staff_note=body.staff_note, rejection_category=body.rejection_category,
                author_message=body.author_message,
            )  # fmt: skip
        return 200, review_requests.view(rr, tx.now())

    return await idempotent(request, principal, handler, body=raw)
