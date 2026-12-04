"""Router: market lifecycle and moderation entry (stream A of M1.6, contracts §2.3) — ``createMarket`` (both
visibilities, subject, screening with the ``202`` held path, the creator's influence declaration), ``consentToMarket``,
``declineMarketConsent``, ``withdrawMarket``, ``reviseMarketDraft`` and ``listMarketDraftRevisions`` (D86),
``addClarification``, ``cancelMarket`` (the creator, or from M1.8 an owner/admin who is not a participant: an
audited event void, M7), ``listMyReviewRequests`` and the caller's own influence declaration
(``getMyInfluenceDeclaration``, ``setMyInfluenceDeclaration``, D76). Shared request helpers:
:mod:`yapbet.api.routes.item_common` (frozen).

Precedence (api.md §3.2): session/CSRF → existence and membership (``404``, before the body) → body (``400``) → the
item's due transitions in their own transaction → the ``Idempotency-Key`` transaction: account state (``403``) →
rate limits (``429``, counters first in the lock order; held submissions count) → locks and ``advance`` → role →
state → amounts and policy (``422``).
"""

from __future__ import annotations

import re
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import Field
from starlette.responses import Response

from yapbet.api.auth import member_reader, member_writer, require_active_account
from yapbet.api.common import idempotent, paged, read, read_json, reject_unknown_query, validate
from yapbet.api.routes.item_common import (
    Body,
    MemberId,
    RequiredMemberId,
    Text,
    Timestamp,
    ctx_of,
    item_write,
    market_advance,
    market_visible,
    path_id,
    run_tx,
)
from yapbet.db.tx import Tx
from yapbet.errors import NotFound
from yapbet.identity.sessions import Principal
from yapbet.markets import core, declarations, lifecycle, review_requests, views
from yapbet.platform import limits
from yapbet.platform.errors import validation_failed
from yapbet.resolution.common import Ctx, fmt, member_refs, visible_community

router = APIRouter(prefix="/api/v1")

Declaration = Literal["YES", "NO", "UNSURE"]
_HASH = re.compile(r"^[0-9a-f]{64}$")


def _consume_create(tx: Tx, request: Request, user_id: UUID, community_id: UUID) -> None:
    """auth §6.2: 10/day per member per community and 20/day per user (held submissions included)."""
    rl: limits.RateLimits = request.app.state.rate_limits
    limits.consume(tx, [
        rl.limit("market_create.user_community_day", f"market_create:user_community:{user_id}:{community_id}"),
        rl.limit("market_create.user_day", f"market_create:user:{user_id}"),
    ])  # fmt: skip


# --- createMarket -----------------------------------------------------------------------------------------------------


class CreateMarketIn(Body):
    question: Annotated[Text, Field(min_length=10, max_length=200)]
    yes_criteria: Annotated[Text, Field(min_length=1, max_length=1000)]
    source: Annotated[Text, Field(min_length=1, max_length=500)]
    close_at: Timestamp
    resolve_by: Timestamp
    resolver_member_id: MemberId = None
    reviewer_member_id: MemberId = None
    subject_member_id: MemberId = None
    ambiguity_rule: Literal["RESOLVER_DECIDES", "INVALID"]
    visibility: Literal["OPEN", "NAMES_HIDDEN"] | None = None
    influence_declaration: Declaration | None = None
    excluded_member_ids: Annotated[list[RequiredMemberId], Field(max_length=20)] = Field(default_factory=list)
    prohibited_categories_confirmed: Literal[True]


@router.post("/communities/{community_id}/markets")
async def create_market(request: Request, community_id: str, principal: Principal = Depends(member_writer)) -> Response:  # noqa: B008
    """createMarket: ``201`` with the market (``OPEN`` or ``PENDING_CONSENT``) or ``202`` with the review request."""
    cid = path_id(community_id)
    ctx = ctx_of(request)
    await run_tx(request, lambda tx: visible_community(tx, cid, principal.user_id))
    raw = await read_json(request)
    body = validate(CreateMarketIn, raw)
    inp = lifecycle.MarketInput(
        question=body.question,
        yes_criteria=body.yes_criteria,
        source=body.source,
        close_at=body.close_at,
        resolve_by=body.resolve_by,
        ambiguity_rule=body.ambiguity_rule,
        resolver_member_id=body.resolver_member_id,
        reviewer_member_id=body.reviewer_member_id,
        subject_member_id=body.subject_member_id,
        visibility=body.visibility,
        influence=declarations.parse(body.influence_declaration),
        excluded_member_ids=tuple(body.excluded_member_ids),
    )

    def handler(tx: Tx) -> tuple[int, Any]:
        require_active_account(principal)
        _consume_create(tx, request, principal.user_id, cid)
        out = lifecycle.submit(tx, ctx, community_id=cid, user_id=principal.user_id, inp=inp)
        if isinstance(out, lifecycle.Held):
            rr = review_requests.hold(tx, out)
            return 202, review_requests.view(rr, tx.now())
        return 201, views.view(tx, ctx, out, principal.user_id)

    return await idempotent(request, principal, handler, body=raw)


# --- consent, decline, withdraw (M3, M4) ------------------------------------------------------------------------------


class ConsentIn(Body):
    draft_hash: str


def _draft_hash(body: Any, raw: Any) -> bytes:
    del raw
    assert isinstance(body, ConsentIn)
    if not _HASH.fullmatch(body.draft_hash):
        raise validation_failed([{"pointer": "/draft_hash", "code": "INVALID_FORMAT", "message": "64 hex digits"}])
    return bytes.fromhex(body.draft_hash)


_ADVANCE = market_advance(core.Frozen.SKIP)


@router.post("/markets/{market_id}/consent")
async def consent_to_market(request: Request, market_id: str,
                            principal: Principal = Depends(member_writer)) -> Response:  # noqa: B008  # fmt: skip
    """consentToMarket (M3; the subject echoes the ``draft_hash`` of the draft they read, contracts §5.7)."""

    def run(tx: Tx, ctx: Ctx, mid: UUID, body: Any, h: Any) -> tuple[int, Any]:
        del body
        m = lifecycle.consent(tx, ctx, market_id=mid, user_id=principal.user_id, draft_hash=h)
        return 200, views.view(tx, ctx, m, principal.user_id)

    return await item_write(request, principal, market_id, visible=market_visible, advance=_ADVANCE,
                            body_model=ConsentIn, run=run, prepare=_draft_hash)  # fmt: skip


@router.post("/markets/{market_id}/consent-decline")
async def decline_market_consent(request: Request, market_id: str,
                                 principal: Principal = Depends(member_writer)) -> Response:  # noqa: B008  # fmt: skip
    """declineMarketConsent (M4, subject)."""

    def run(tx: Tx, ctx: Ctx, mid: UUID, body: Any, extra: Any) -> tuple[int, Any]:
        del body, extra
        m = lifecycle.decline(tx, ctx, market_id=mid, user_id=principal.user_id)
        return 200, views.view(tx, ctx, m, principal.user_id)

    return await item_write(request, principal, market_id, visible=market_visible, advance=_ADVANCE,
                            body_model=None, run=run)  # fmt: skip


@router.post("/markets/{market_id}/withdrawal")
async def withdraw_market(request: Request, market_id: str, principal: Principal = Depends(member_writer)) -> Response:  # noqa: B008
    """withdrawMarket (M4, creator)."""

    def run(tx: Tx, ctx: Ctx, mid: UUID, body: Any, extra: Any) -> tuple[int, Any]:
        del body, extra
        m = lifecycle.withdraw(tx, ctx, market_id=mid, user_id=principal.user_id)
        return 200, views.view(tx, ctx, m, principal.user_id)

    return await item_write(request, principal, market_id, visible=market_visible, advance=_ADVANCE,
                            body_model=None, run=run)  # fmt: skip


# --- consent-draft revisions (D86) ------------------------------------------------------------------------------------


class ReviseDraftIn(Body):
    question: Annotated[Text, Field(min_length=10, max_length=200)]
    yes_criteria: Annotated[Text, Field(min_length=1, max_length=1000)]
    source: Annotated[Text, Field(min_length=1, max_length=500)]
    base_draft_hash: str


def _base_hash(body: Any, raw: Any) -> bytes:
    del raw
    assert isinstance(body, ReviseDraftIn)
    if not _HASH.fullmatch(body.base_draft_hash):
        raise validation_failed([{"pointer": "/base_draft_hash", "code": "INVALID_FORMAT", "message": "64 hex digits"}])
    return bytes.fromhex(body.base_draft_hash)


@router.post("/markets/{market_id}/draft-revisions")
async def revise_market_draft(request: Request, market_id: str,
                              principal: Principal = Depends(member_writer)) -> Response:  # noqa: B008  # fmt: skip
    """reviseMarketDraft (D86; the creator of a ``PENDING_CONSENT`` market): a new draft version, ``201``; text equal to
    the current draft changes nothing, ``200``. The market is returned with its new ``consent_draft``."""

    def run(tx: Tx, ctx: Ctx, mid: UUID, body: Any, base: Any) -> tuple[int, Any]:
        assert isinstance(body, ReviseDraftIn)
        before = lifecycle.current_draft(tx, mid)
        draft = lifecycle.revise_draft(tx, ctx, market_id=mid, user_id=principal.user_id, question=body.question,
                                       yes_criteria=body.yes_criteria, source=body.source,
                                       base_draft_hash=base)  # fmt: skip
        m = core.get(tx, mid)
        assert m is not None and before is not None
        return (200 if draft.version == before.version else 201), views.view(tx, ctx, m, principal.user_id)

    return await item_write(request, principal, market_id, visible=market_visible, advance=_ADVANCE,
                            body_model=ReviseDraftIn, run=run, prepare=_base_hash)  # fmt: skip


@router.get("/markets/{market_id}/draft-revisions")
async def list_market_draft_revisions(request: Request, market_id: str,
                                      principal: Principal = Depends(member_reader)) -> Response:  # noqa: B008  # fmt: skip
    """listMarketDraftRevisions (D86): every retained version with the subject's decision on it; the creator and the
    subject only (everyone else ``404`` — the market does not exist for them before it opens)."""
    mid = path_id(market_id)

    def handler(tx: Tx) -> dict[str, Any]:
        m = market_visible(tx, mid, principal.user_id)
        reject_unknown_query(request)
        if principal.user_id not in (m.creator_id, m.subject_id):
            raise NotFound("No such resource.")
        history = lifecycle.draft_history(tx, mid)
        return {
            "market_id": str(m.id),
            "revisions": [
                {
                    "version": r.draft.version,
                    "question": r.draft.question,
                    "yes_criteria": r.draft.yes_means,
                    "source": r.draft.source_text,
                    "draft_hash": r.draft.draft_hash.hex(),
                    "created_at": fmt(r.draft.created_at),
                    "current": r.draft.version == history[-1].draft.version,
                    "subject_decision": None
                    if r.decision is None
                    else {"decision": r.decision, "decided_at": fmt(r.decided_at) if r.decided_at else None},
                }
                for r in history
            ],
        }

    return await read(request, handler)


# --- addClarification (REQ-M4) ----------------------------------------------------------------------------------------


class ClarificationIn(Body):
    text: Annotated[Text, Field(min_length=1, max_length=1000)]


@router.post("/markets/{market_id}/clarifications")
async def add_clarification(request: Request, market_id: str,
                            principal: Principal = Depends(member_writer)) -> Response:  # noqa: B008  # fmt: skip
    """addClarification (creator or resolver; ``OPEN`` … ``DISPUTED``)."""

    def run(tx: Tx, ctx: Ctx, mid: UUID, body: Any, extra: Any) -> tuple[int, Any]:
        del extra
        assert isinstance(body, ClarificationIn)
        out = lifecycle.add_clarification(tx, ctx, market_id=mid, user_id=principal.user_id, text=body.text)
        refs = member_refs(tx, ctx.k_member, out.market.community_id, {out.author}, principal.user_id)
        return 201, {"version": out.version, "text": out.text, "added_by": refs[out.author], "added_at": fmt(out.t)}

    return await item_write(request, principal, market_id, visible=market_visible, advance=_ADVANCE,
                            body_model=ClarificationIn, run=run)  # fmt: skip


# --- cancelMarket (M6; admin cancel not in this version, D66) ---------------------------------------------------------


class CancelMarketIn(Body):
    reason: Annotated[Text, Field(min_length=1, max_length=500)]


@router.post("/markets/{market_id}/cancellation")
async def cancel_market(request: Request, market_id: str, principal: Principal = Depends(member_writer)) -> Response:  # noqa: B008
    """cancelMarket: the creator's event void (M6) through stream B's void settlement."""

    def run(tx: Tx, ctx: Ctx, mid: UUID, body: Any, extra: Any) -> tuple[int, Any]:
        del extra
        assert isinstance(body, CancelMarketIn)
        m = lifecycle.cancel(tx, ctx, market_id=mid, user_id=principal.user_id, reason=body.reason)
        return 200, views.view(tx, ctx, m, principal.user_id)

    return await item_write(request, principal, market_id, visible=market_visible,
                            advance=market_advance(core.Frozen.RAISE), body_model=CancelMarketIn, run=run)  # fmt: skip


# --- the caller's own influence declaration (D76) ---------------------------------------------------------------------


def _my_declaration(tx: Tx, m: core.Market, user_id: UUID) -> dict[str, Any]:
    history = declarations.own_history(tx, m.id, user_id)
    return {
        "market_id": str(m.id),
        "role": declarations.role_of(m, user_id).value,
        "current": history[-1].value.value if history else None,
        "history": [{"value": d.value.value, "declared_at": fmt(d.declared_at)} for d in history],
    }


@router.get("/markets/{market_id}/my-influence-declaration")
async def get_my_influence_declaration(request: Request, market_id: str,
                                       principal: Principal = Depends(member_reader)) -> Response:  # noqa: B008  # fmt: skip
    """getMyInfluenceDeclaration: the caller's own current value and history (any visibility)."""
    mid = path_id(market_id)

    def handler(tx: Tx) -> dict[str, Any]:
        m = market_visible(tx, mid, principal.user_id)
        reject_unknown_query(request)
        return _my_declaration(tx, m, principal.user_id)

    return await read(request, handler)


class DeclarationIn(Body):
    influence_declaration: Declaration


@router.put("/markets/{market_id}/my-influence-declaration")
async def set_my_influence_declaration(request: Request, market_id: str,
                                       principal: Principal = Depends(member_writer)) -> Response:  # noqa: B008  # fmt: skip
    """setMyInfluenceDeclaration: a correction (idempotent for the current value) by the creator or a declared
    participant while the market is active; earlier values stay in the history."""

    def run(tx: Tx, ctx: Ctx, mid: UUID, body: Any, extra: Any) -> tuple[int, Any]:
        del extra
        assert isinstance(body, DeclarationIn)
        value = declarations.Value(body.influence_declaration)
        m = lifecycle.correct_declaration(tx, ctx, market_id=mid, user_id=principal.user_id, value=value)
        return 200, _my_declaration(tx, m, principal.user_id)

    return await item_write(request, principal, market_id, visible=market_visible, advance=_ADVANCE,
                            body_model=DeclarationIn, run=run)  # fmt: skip


# --- listMyReviewRequests (D67, D79) ----------------------------------------------------------------------------------


@router.get("/users/me/review-requests")
async def list_my_review_requests(request: Request, principal: Principal = Depends(member_reader)) -> Response:  # noqa: B008
    """listMyReviewRequests: the caller's held submissions with their private decision status and reason."""
    raw = request.query_params.get("community_id")
    community: UUID | None = None
    if raw is not None:
        try:
            community = UUID(raw)
        except ValueError:
            raise validation_failed(
                [{"pointer": "#query/community_id", "code": "INVALID_FORMAT", "message": "a UUID"}]
            ) from None

    def fn(tx: Tx, limit: int, after: list[str] | None, now: Any) -> tuple[list[dict[str, Any]], list[str] | None]:
        return review_requests.list_for_user(tx, principal.user_id, community_id=community, limit=limit, after=after,
                                             now=now)  # fmt: skip

    return await paged(request, principal, "listMyReviewRequests", {"community_id": raw}, fn,
                       extra=frozenset({"community_id"}))  # fmt: skip
