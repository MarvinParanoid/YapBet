"""Router: challenges and challenge settlement. Owner: stream F (M1.3 integration contracts §2, §3).

Registered once in ``yapbet.api.routes.ROUTERS``; only stream F edits this module. Endpoints use the shared
dependencies of ``yapbet.api.auth`` and the helpers of ``yapbet.api.common``; the write flow is the one of
``yapbet.api.routes.item_common`` (existence → validation → own ``advance`` → idempotent transaction).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import Field
from starlette.responses import Response

from yapbet.api.auth import member_reader, member_writer, require_active_account
from yapbet.api.common import idempotent, read, read_json, reject_unknown_query, validate
from yapbet.api.routes.item_common import (
    Amount,
    Body,
    RequiredMemberId,
    Text,
    Timestamp,
    ctx_of,
    item_write,
    not_allowed,
    parse_amount,
    parse_evidence,
    path_id,
    require_absent,
    run_tx,
)
from yapbet.challenges import core, outcome, service
from yapbet.challenges.core import Frozen
from yapbet.db.tx import Tx
from yapbet.identity.sessions import Principal
from yapbet.platform.errors import validation_failed
from yapbet.resolution.common import Ctx, visible_community

router = APIRouter(prefix="/api/v1")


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
    arbiter_member_id: Any = None
    probability: Any = None
    prohibited_categories_confirmed: Literal[True]


class TermsEcho(Body):
    terms_version: Annotated[int, Field(ge=1)]
    matched_stake: Amount


class AcceptIn(Body):
    amount: Amount
    terms: TermsEcho
    accept_arbiter: Any = None
    probability: Any = None


class OutcomeIn(Body):
    outcome: Literal["YES", "NO", "INVALID"]
    evidence: Annotated[list[Any], Field(min_length=1, max_length=10)]
    note: Any = None


def _visible(tx: Tx, cid: UUID, user: UUID) -> Any:
    return core.visible(tx, cid, user)


def _advance(frozen: Frozen) -> Callable[[Tx, Ctx, UUID], Any]:
    return lambda tx, ctx, cid: core.advance_by_id(tx, ctx, cid, frozen=frozen)


@router.post("/communities/{community_id}/challenges")
async def create_challenge(
    request: Request,
    community_id: str,
    principal: Principal = Depends(member_writer),  # noqa: B008
) -> Response:
    cid = path_id(community_id)
    ctx = ctx_of(request)
    await run_tx(request, lambda tx: visible_community(tx, cid, principal.user_id))
    raw = await read_json(request)
    body = validate(CreateChallengeIn, raw)
    require_absent(raw, "arbiter_member_id", "probability")

    def handler(tx: Tx) -> tuple[int, Any]:
        require_active_account(principal)
        ch = service.create(
            tx,
            ctx,
            community_id=cid,
            user_id=principal.user_id,
            opponent_member_id=body.opponent_member_id,
            claim=body.claim,
            yes_criteria=body.yes_criteria,
            source=body.source,
            proposer_side=body.proposer_side,
            a=body.proposer_stake,
            c=body.asked_stake,
            accept_deadline=body.accept_deadline,
            close_at=body.close_at,
        )
        return 201, service.view(tx, ctx, ch, principal.user_id)

    return await idempotent(request, principal, handler, body=raw)


@router.get("/challenges/{challenge_id}")
async def get_challenge(request: Request, challenge_id: str, principal: Principal = Depends(member_reader)) -> Response:  # noqa: B008
    chid = path_id(challenge_id)
    ctx = ctx_of(request)

    def handler(tx: Tx) -> Any:
        ch = core.visible(tx, chid, principal.user_id)
        reject_unknown_query(request)
        return service.view(tx, ctx, ch, principal.user_id)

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
        return service.quote(ch, amount)

    return await read(request, handler)


@router.post("/challenges/{challenge_id}/acceptance")
async def accept_challenge(
    request: Request,
    challenge_id: str,
    principal: Principal = Depends(member_writer),  # noqa: B008
) -> Response:
    def run(tx: Tx, ctx: Ctx, chid: UUID, body: Any, _extra: Any) -> tuple[int, Any]:
        ch = service.accept(
            tx,
            ctx,
            challenge_id=chid,
            user_id=principal.user_id,
            f=body.amount,
            terms_version=body.terms.terms_version,
            matched_stake=body.terms.matched_stake,
        )
        return 200, service.view(tx, ctx, ch, principal.user_id)

    def prepare(_body: Any, raw: Any) -> None:
        if isinstance(raw, dict) and "accept_arbiter" in raw:
            raise not_allowed("/accept_arbiter")

    return await item_write(
        request,
        principal,
        challenge_id,
        visible=_visible,
        advance=_advance(Frozen.SKIP),
        body_model=AcceptIn,
        run=run,
        absent=("probability",),
        prepare=prepare,
    )


@router.post("/challenges/{challenge_id}/outcome-proposal")
async def propose_challenge_outcome(
    request: Request,
    challenge_id: str,
    principal: Principal = Depends(member_writer),  # noqa: B008
) -> Response:
    def run(tx: Tx, ctx: Ctx, chid: UUID, body: Any, evidence: Any) -> tuple[int, Any]:
        ch = outcome.propose(
            tx, ctx, challenge_id=chid, user_id=principal.user_id, outcome=body.outcome, evidence=evidence
        )
        return 200, service.view(tx, ctx, ch, principal.user_id)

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
        ch = outcome.confirm(tx, ctx, challenge_id=chid, user_id=principal.user_id)
        return 200, service.view(tx, ctx, ch, principal.user_id)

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
