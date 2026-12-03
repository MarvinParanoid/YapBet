"""Router: challenge creation, reads, quote and acceptance (stream A of M1.7, contracts §2.1) — ``createChallenge``
(arbiter, private probability, screening with the ``202`` held path, eligibility, the 15-minute window),
``getChallenge``, ``quoteChallengeAcceptance``, ``acceptChallenge`` (``accept_arbiter``, probability),
``listChallenges`` and ``listMyChallenges``. The M1.3 operations ``proposeChallengeOutcome``,
``confirmChallengeOutcome`` and ``getChallengeSettlement`` still live here until streams C and B mount theirs in
``challenge_outcome`` / their own routers (the integrator then removes them from this module).

Registered once in ``yapbet.api.routes.ROUTERS``. Endpoints use the shared dependencies of ``yapbet.api.auth`` and the
helpers of ``yapbet.api.common``; the write flow is the one of ``yapbet.api.routes.item_common`` (existence →
validation → own ``advance`` → idempotent transaction). ``createChallenge`` consumes ``challenge_create.user_day``
(held submissions count) before any domain lock; ``429 RATE_LIMITED`` carries the RL-2 headers.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import Field
from starlette.responses import Response

from yapbet.api.auth import member_reader, member_writer, require_active_account
from yapbet.api.common import idempotent, paged, read, read_json, reject_unknown_query, validate
from yapbet.api.routes.item_common import (
    Amount,
    Body,
    MemberId,
    RequiredMemberId,
    Text,
    Timestamp,
    ctx_of,
    item_write,
    parse_amount,
    parse_evidence,
    path_id,
    run_tx,
)
from yapbet.challenges import core, lifecycle, review, service, views
from yapbet.challenges.core import Frozen
from yapbet.db.tx import Tx
from yapbet.identity.sessions import Principal
from yapbet.markets import review_requests
from yapbet.platform import limits
from yapbet.platform.errors import validation_failed
from yapbet.resolution.common import Ctx, visible_community

router = APIRouter(prefix="/api/v1")


Probability = Annotated[int, Field(ge=1, le=99)] | None  # private (D94); 1-99 or no forecast


class CreateChallengeIn(Body):
    opponent_member_id: RequiredMemberId
    claim: Annotated[Text, Field(min_length=10, max_length=200)]
    yes_criteria: Annotated[Text, Field(min_length=1, max_length=1000)]
    source: Annotated[Text, Field(min_length=1, max_length=500)]
    proposer_side: Literal["YES", "NO"]
    proposer_stake: Amount
    asked_stake: Amount
    accept_deadline: Timestamp
    close_at: Timestamp
    arbiter_member_id: MemberId = None
    probability: Probability = None
    prohibited_categories_confirmed: Literal[True]


class TermsEcho(Body):
    terms_version: Annotated[int, Field(ge=1)]
    matched_stake: Amount


class AcceptIn(Body):
    amount: Amount
    terms: TermsEcho
    accept_arbiter: bool | None = None
    probability: Probability = None


class OutcomeIn(Body):
    outcome: Literal["YES", "NO", "INVALID"]
    evidence: Annotated[list[Any], Field(min_length=1, max_length=10)]
    note: Any = None


def _visible(tx: Tx, cid: UUID, user: UUID) -> Any:
    return core.visible(tx, cid, user)


def _advance(frozen: Frozen) -> Callable[[Tx, Ctx, UUID], Any]:
    return lambda tx, ctx, cid: core.advance_by_id(tx, ctx, cid, frozen=frozen)


def _consume_create(tx: Tx, request: Request, user_id: UUID) -> None:
    """challenge_create.user_day (10/day per proposer, held submissions included; contracts §5.5): consumed before any
    domain lock; the refusal is ``429`` with the RL-2 headers and nothing applied."""
    rl: limits.RateLimits = request.app.state.rate_limits
    limits.consume(tx, [rl.limit("challenge_create.user_day", f"challenge_create:user:{user_id}")])


@router.post("/communities/{community_id}/challenges")
async def create_challenge(
    request: Request,
    community_id: str,
    principal: Principal = Depends(member_writer),  # noqa: B008
) -> Response:
    """createChallenge: ``201`` with the challenge or ``202`` with the review request of a screening hold."""
    cid = path_id(community_id)
    ctx = ctx_of(request)
    await run_tx(request, lambda tx: visible_community(tx, cid, principal.user_id))
    raw = await read_json(request)
    body = validate(CreateChallengeIn, raw)
    inp = lifecycle.ChallengeInput(
        opponent_member_id=body.opponent_member_id,
        claim=body.claim,
        yes_criteria=body.yes_criteria,
        source=body.source,
        proposer_side=body.proposer_side,
        a=body.proposer_stake,
        c=body.asked_stake,
        accept_deadline=body.accept_deadline,
        close_at=body.close_at,
        arbiter_member_id=body.arbiter_member_id,
        probability=body.probability,
    )

    def handler(tx: Tx) -> tuple[int, Any]:
        require_active_account(principal)
        _consume_create(tx, request, principal.user_id)
        out = lifecycle.submit(tx, ctx, community_id=cid, user_id=principal.user_id, inp=inp)
        if isinstance(out, lifecycle.Held):
            rid = review.hold(tx, out)
            rr = review_requests.get(tx, rid)
            assert rr is not None
            return 202, review_requests.view(rr, tx.now())
        return 201, views.view(tx, ctx, out, principal.user_id)

    return await idempotent(request, principal, handler, body=raw)


@router.get("/communities/{community_id}/challenges")
async def list_challenges(
    request: Request,
    community_id: str,
    principal: Principal = Depends(member_reader),  # noqa: B008
) -> Response:
    """listChallenges: ``ACTIVE`` (next deadline), ``ENDED`` (newest first) or ``MINE`` (party or arbiter)."""
    cid = path_id(community_id)
    ctx = ctx_of(request)
    feed = request.query_params.get("view", "ACTIVE")

    def before(tx: Tx) -> None:
        visible_community(tx, cid, principal.user_id)
        if feed not in views.LIST_VIEWS:
            raise validation_failed([{"pointer": "#query/view", "code": "NOT_ALLOWED", "message": "unknown view"}])

    def page(tx: Tx, limit: int, after: list[str] | None, now: datetime) -> Any:
        del now
        return views.list_page(
            tx, ctx, community_id=cid, me=principal.user_id, view_name=feed, limit=limit, after=after
        )

    return await paged(
        request, principal, "listChallenges", {"community_id": str(cid), "view": feed}, page,
        extra=frozenset({"view"}), before=before,
    )  # fmt: skip


@router.get("/users/me/challenges")
async def list_my_challenges(request: Request, principal: Principal = Depends(member_reader)) -> Response:  # noqa: B008
    """listMyChallenges: the caller's own challenges across their communities (``state`` ACTIVE, ENDED or ALL)."""
    ctx = ctx_of(request)
    state = request.query_params.get("state", "ALL")
    raw = request.query_params.get("community_id")
    community: UUID | None = None
    if raw is not None:
        try:
            community = UUID(raw)
        except ValueError:
            raise validation_failed(
                [{"pointer": "#query/community_id", "code": "INVALID_FORMAT", "message": "a UUID"}]
            ) from None
    if state not in views.MY_STATES:
        raise validation_failed([{"pointer": "#query/state", "code": "NOT_ALLOWED", "message": "unknown state"}])

    def page(tx: Tx, limit: int, after: list[str] | None, now: datetime) -> Any:
        del now
        return views.list_mine(tx, ctx, me=principal.user_id, community_id=community, state=state, limit=limit,
                               after=after)  # fmt: skip

    return await paged(request, principal, "listMyChallenges", {"community_id": raw, "state": state}, page,
                       extra=frozenset({"community_id", "state"}))  # fmt: skip


@router.get("/challenges/{challenge_id}")
async def get_challenge(request: Request, challenge_id: str, principal: Principal = Depends(member_reader)) -> Response:  # noqa: B008
    chid = path_id(challenge_id)
    ctx = ctx_of(request)

    def handler(tx: Tx) -> Any:
        ch = core.visible(tx, chid, principal.user_id)
        reject_unknown_query(request)
        return views.view(tx, ctx, ch, principal.user_id)

    return await read(request, handler)


@router.get("/challenges/{challenge_id}/quote")
async def quote_challenge_acceptance(
    request: Request,
    challenge_id: str,
    principal: Principal = Depends(member_reader),  # noqa: B008
) -> Response:
    chid = path_id(challenge_id)

    def handler(tx: Tx) -> Any:
        ch = core.visible(tx, chid, principal.user_id)
        reject_unknown_query(request, frozenset({"amount"}))
        raw = request.query_params.get("amount")
        if raw is None:
            raise validation_failed([{"pointer": "#query/amount", "code": "REQUIRED", "message": "amount is required"}])
        try:
            amount = parse_amount(raw)
        except ValueError:
            raise validation_failed(
                [{"pointer": "#query/amount", "code": "INVALID_FORMAT", "message": "a positive yip amount"}]
            ) from None
        return lifecycle.quote(ch, amount)

    return await read(request, handler)


@router.post("/challenges/{challenge_id}/acceptance")
async def accept_challenge(
    request: Request,
    challenge_id: str,
    principal: Principal = Depends(member_writer),  # noqa: B008
) -> Response:
    def run(tx: Tx, ctx: Ctx, chid: UUID, body: Any, _extra: Any) -> tuple[int, Any]:
        ch = lifecycle.accept(
            tx,
            ctx,
            challenge_id=chid,
            user_id=principal.user_id,
            f=body.amount,
            terms_version=body.terms.terms_version,
            matched_stake=body.terms.matched_stake,
            accept_arbiter=body.accept_arbiter,
            probability=body.probability,
        )
        return 200, views.view(tx, ctx, ch, principal.user_id)

    return await item_write(
        request,
        principal,
        challenge_id,
        visible=_visible,
        advance=_advance(Frozen.SKIP),
        body_model=AcceptIn,
        run=run,
    )


@router.post("/challenges/{challenge_id}/outcome-proposal")
async def propose_challenge_outcome(
    request: Request,
    challenge_id: str,
    principal: Principal = Depends(member_writer),  # noqa: B008
) -> Response:
    def run(tx: Tx, ctx: Ctx, chid: UUID, body: Any, evidence: Any) -> tuple[int, Any]:
        ch = service.propose(
            tx, ctx, challenge_id=chid, user_id=principal.user_id, outcome=body.outcome, evidence=evidence
        )
        return 200, views.view(tx, ctx, ch, principal.user_id)

    return await item_write(
        request,
        principal,
        challenge_id,
        visible=_visible,
        advance=_advance(Frozen.SKIP),
        body_model=OutcomeIn,
        run=run,
        absent=("note",),
        prepare=lambda body, _raw: parse_evidence(body.evidence),
    )


@router.post("/challenges/{challenge_id}/confirmation")
async def confirm_challenge_outcome(
    request: Request,
    challenge_id: str,
    principal: Principal = Depends(member_writer),  # noqa: B008
) -> Response:
    def run(tx: Tx, ctx: Ctx, chid: UUID, _body: Any, _extra: Any) -> tuple[int, Any]:
        ch = service.confirm(tx, ctx, challenge_id=chid, user_id=principal.user_id)
        return 200, views.view(tx, ctx, ch, principal.user_id)

    return await item_write(
        request, principal, challenge_id, visible=_visible, advance=_advance(Frozen.RAISE), body_model=None, run=run
    )


@router.get("/challenges/{challenge_id}/settlement")
async def get_challenge_settlement(
    request: Request,
    challenge_id: str,
    principal: Principal = Depends(member_reader),  # noqa: B008
) -> Response:
    chid = path_id(challenge_id)
    ctx = ctx_of(request)

    def handler(tx: Tx) -> Any:
        ch = core.visible(tx, chid, principal.user_id)
        reject_unknown_query(request)
        return service.settlement_view(tx, ctx, ch, principal.user_id)

    return await read(request, handler)
