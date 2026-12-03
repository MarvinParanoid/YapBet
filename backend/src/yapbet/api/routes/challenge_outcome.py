"""Router: the outcome path of challenges (M1.7 integration contracts §2.1, §8) — ``proposeChallengeOutcome`` (H8),
``confirmChallengeOutcome`` (H10), ``disputeChallengeOutcome`` (H12) and ``decideChallenge`` (H14). Owner: **stream C**
of M1.7. Registered by the integrator in ``yapbet.api.routes.ROUTERS`` (area ``challenge_outcome``); the write flow is
:func:`yapbet.api.routes.item_common.item_write` (existence → validation → the request's own ``advance`` → idempotent
transaction). ``nominateChallengeDecider`` (H13) is M1.8 and is not mounted.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import Field
from starlette.responses import Response

from yapbet.api.auth import member_writer
from yapbet.api.routes.item_common import Body, Text, item_write, parse_evidence
from yapbet.challenges import core, disputes, outcome, service
from yapbet.challenges.core import Frozen
from yapbet.db.tx import Tx
from yapbet.identity.sessions import Principal
from yapbet.resolution.common import Ctx

router = APIRouter(prefix="/api/v1")


class OutcomeIn(Body):
    outcome: Literal["YES", "NO", "INVALID"]
    evidence: Annotated[list[Any], Field(min_length=1, max_length=10)]
    note: Any = None


class DisagreeIn(Body):
    reason: Annotated[Text, Field(min_length=1, max_length=2000)]
    evidence: Annotated[list[Any], Field(max_length=10)] = []  # noqa: RUF012 - pydantic copies field defaults


class DecisionIn(Body):
    decision: Literal["CONFIRM", "CHANGE", "INVALID"]
    outcome: Literal["YES", "NO", "INVALID"] | None = None
    reason: Annotated[Text, Field(min_length=1, max_length=2000)]


def _visible(tx: Tx, cid: UUID, user: UUID) -> Any:
    return core.visible(tx, cid, user)


def _advance(frozen: Frozen) -> Callable[[Tx, Ctx, UUID], Any]:
    return lambda tx, ctx, cid: core.advance_by_id(tx, ctx, cid, frozen=frozen)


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


@router.post("/challenges/{challenge_id}/disagreement")
async def dispute_challenge_outcome(
    request: Request,
    challenge_id: str,
    principal: Principal = Depends(member_writer),  # noqa: B008
) -> Response:
    def run(tx: Tx, ctx: Ctx, chid: UUID, body: Any, evidence: Any) -> tuple[int, Any]:
        ch = disputes.disagree(
            tx, ctx, challenge_id=chid, user_id=principal.user_id, reason=body.reason, evidence=evidence
        )
        return 200, service.view(tx, ctx, ch, principal.user_id)

    def prepare(body: Any, _raw: Any) -> Any:
        evidence = parse_evidence(body.evidence)
        disputes.screen_texts(body.reason, evidence)  # 422 PROHIBITED_TOPIC before any state is read (§7.5)
        return evidence

    return await item_write(
        request,
        principal,
        challenge_id,
        visible=_visible,
        advance=_advance(Frozen.SKIP),  # H12 changes no YAP: a frozen H11 waits, the late disagreement is refused
        body_model=DisagreeIn,
        run=run,
        prepare=prepare,
    )


@router.post("/challenges/{challenge_id}/decision")
async def decide_challenge(
    request: Request,
    challenge_id: str,
    principal: Principal = Depends(member_writer),  # noqa: B008
) -> Response:
    def run(tx: Tx, ctx: Ctx, chid: UUID, body: Any, _extra: Any) -> tuple[int, Any]:
        ch = disputes.decide(
            tx,
            ctx,
            challenge_id=chid,
            user_id=principal.user_id,
            decision=body.decision,
            outcome=body.outcome,
            reason=body.reason,
        )
        return 200, service.view(tx, ctx, ch, principal.user_id)

    return await item_write(
        request,
        principal,
        challenge_id,
        visible=_visible,
        # SKIP, not RAISE: with H15 due and settlement_frozen the decision must be DISPUTE_WINDOW_CLOSED (contracts
        # §3.4), and a decision before the deadline gets SETTLEMENT_FROZEN from ``disputes.decide`` itself
        advance=_advance(Frozen.SKIP),
        body_model=DecisionIn,
        run=run,
        prepare=lambda body, _raw: disputes.screen_text(body.reason),
    )
