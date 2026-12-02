"""Router: markets, predictions, resolution, disputes, market settlement. Owner: stream F (M1.3 integration contracts
§2, §3).

Registered once in ``yapbet.api.routes.ROUTERS``; only stream F edits this module. Endpoints use the shared
dependencies of ``yapbet.api.auth`` and the helpers of ``yapbet.api.common``.

Every write follows the precedence of api.md §3.2: session and CSRF (dependency) → existence and membership (a
read, ``404`` byte-identical for hidden and unknown ids, before the body) → body validation (``400``) → the item's
due time transitions in their own transaction (``advance``; contracts §8.1, so a transition the request triggers
commits even when the request is then refused) → the ``Idempotency-Key`` transaction (replay check, account state,
locks, ``advance``, role, state, amounts, effects, log, receipt). Request fields the slice does not implement are
refused with ``400 VALIDATION_FAILED`` (``NOT_ALLOWED``), never ignored (contracts §3).

The helpers at the top are shared with F's ``challenges`` and ``verification`` routers.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from datetime import datetime
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field
from starlette.concurrency import run_in_threadpool
from starlette.responses import Response

from yapbet.api.auth import member_reader, member_writer, not_found, require_active_account
from yapbet.api.common import idempotent, log_signer, read, read_json, reject_unknown_query, validate
from yapbet.api.responses import envelope, json_response
from yapbet.db.errors import translate_db_errors
from yapbet.db.tx import Tx, transaction
from yapbet.errors import InternalError
from yapbet.identity.sessions import Principal
from yapbet.markets import service
from yapbet.platform.errors import ProblemError, validation_failed
from yapbet.resolution.common import Ctx, visible_community
from yapbet.resolution.proposals import EvidenceIn

router = APIRouter(prefix="/api/v1")

# --- shared request helpers (also used by challenges.py and verification.py) -----------------------------------------

_TIMESTAMP = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,6})?Z$")
_AMOUNT = re.compile(r"^[1-9][0-9]{0,19}$")
U64_MAX = 2**64 - 1


def _nfc(value: Any) -> Any:
    return unicodedata.normalize("NFC", value) if isinstance(value, str) else value


def _timestamp(value: Any) -> Any:
    if not isinstance(value, str) or not _TIMESTAMP.fullmatch(value):
        raise ValueError("an RFC 3339 UTC timestamp with Z")
    return datetime.fromisoformat(value)


def parse_amount(value: Any) -> int:
    if not isinstance(value, str) or not _AMOUNT.fullmatch(value) or int(value) > U64_MAX:
        raise ValueError("a positive yip amount as a decimal string")
    return int(value)


def _uuid(value: Any) -> Any:
    if isinstance(value, str):
        return UUID(value)
    if value is None:
        return None
    raise ValueError("a UUID")


Text = Annotated[str, BeforeValidator(_nfc)]
Timestamp = Annotated[datetime, BeforeValidator(_timestamp)]
Amount = Annotated[int, BeforeValidator(parse_amount)]
MemberId = Annotated[UUID | None, BeforeValidator(_uuid)]


def _required_uuid(value: Any) -> Any:
    if not isinstance(value, str):
        raise ValueError("a UUID")  # noqa: TRY004 - pydantic reports only ValueError as a field error
    return UUID(value)


RequiredMemberId = Annotated[UUID, BeforeValidator(_required_uuid)]


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


def ctx_of(request: Request) -> Ctx:
    key = request.app.state.settings.member_id_key
    if key is None:
        raise InternalError("k_member is not configured (YAPBET_MEMBER_ID_KEY_FILE)")
    return Ctx(log_signer(request), key)


def path_id(value: str) -> UUID:
    """A path id; a malformed one names nothing, so it is ``404`` like an unknown id (api.md §8.2)."""
    try:
        return UUID(value)
    except ValueError:
        raise not_found() from None


async def run_tx(request: Request, fn: Callable[[Tx], Any]) -> Any:
    """``fn`` in one committed transaction (existence checks, a request's own ``advance``)."""

    def run() -> Any:
        strict = not request.app.state.settings.is_production
        with translate_db_errors(), transaction(request.app.state.pool, strict_lock_order=strict) as tx:
            return fn(tx)

    return await run_in_threadpool(run)


def not_allowed(pointer: str, message: str = "not available in this version") -> ProblemError:
    return validation_failed([{"pointer": pointer, "code": "NOT_ALLOWED", "message": message}])


def require_absent(raw: Any, *names: str) -> None:
    """Fields the schema allows but the slice does not implement: absent or ``null`` only."""
    if isinstance(raw, dict):
        for name in names:
            if raw.get(name) is not None:
                raise not_allowed(f"/{name}")


def _valid_url(url: str) -> bool:
    if len(url) > 2000 or not url.startswith(("http://", "https://")) or any(c.isspace() for c in url):
        return False
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return bool(parts.hostname) and parts.username is None and parts.password is None


def _evidence_item(item: Any, at: str) -> EvidenceIn | dict[str, str]:  # noqa: PLR0911 - one return per refusal
    kind = item.get("kind") if isinstance(item, dict) else None
    if not isinstance(item, dict) or kind not in ("LINK", "NOTE", "IMAGE"):
        return {"pointer": f"{at}/kind", "code": "INVALID_FORMAT", "message": "LINK or NOTE"}
    if kind == "IMAGE":
        return {"pointer": f"{at}/kind", "code": "NOT_ALLOWED", "message": "images are not available in this version"}
    if "label" in item:
        return {"pointer": f"{at}/label", "code": "NOT_ALLOWED", "message": "labels are not available in this version"}
    field = "url" if kind == "LINK" else "text"
    extra = sorted(set(item) - {"kind", field})
    value = item.get(field)
    if extra:
        return {"pointer": f"{at}/{extra[0]}", "code": "UNKNOWN_FIELD", "message": "unknown field"}
    if not isinstance(value, str):
        return {"pointer": f"{at}/{field}", "code": "REQUIRED", "message": f"{field} is required"}
    if kind == "LINK":
        if not _valid_url(value):
            return {"pointer": f"{at}/url", "code": "INVALID_FORMAT", "message": "an http(s) URL without credentials"}
        return EvidenceIn("LINK", value)
    text = _nfc(value)
    if not 1 <= len(text) <= 2000:
        return {"pointer": f"{at}/text", "code": "TOO_LONG" if text else "TOO_SHORT", "message": "1–2000 characters"}
    return EvidenceIn("NOTE", text)


def parse_evidence(items: list[Any], pointer: str = "/evidence") -> list[EvidenceIn]:
    """``EvidenceInput`` items of kind ``LINK`` (http/https URL, no credentials) or ``NOTE`` (1–2000 code points);
    ``IMAGE`` and labels are not available in the slice (contracts §3.2)."""
    parsed = [_evidence_item(item, f"{pointer}/{i}") for i, item in enumerate(items)]
    errors = [p for p in parsed if isinstance(p, dict)]
    if errors:
        raise validation_failed(errors[:50])
    return [p for p in parsed if isinstance(p, EvidenceIn)]


def list_limit(request: Request) -> int:
    """PG-1: ``limit`` 1–100 (default 25); any ``cursor`` is invalid (only the first page exists in the slice)."""
    if "cursor" in request.query_params:
        raise ProblemError(400, "INVALID_CURSOR", "The cursor is not valid.")
    raw = request.query_params.get("limit")
    if raw is None:
        return 25
    if not raw.isdigit() or not 1 <= int(raw) <= 100:
        raise validation_failed([{"pointer": "#query/limit", "code": "OUT_OF_RANGE", "message": "1–100"}])
    return int(raw)


Prepare = Callable[[Any, Any], Any]
Run = Callable[[Tx, Ctx, UUID, Any, Any], tuple[int, Any]]


async def item_write(
    request: Request,
    principal: Principal,
    item_id: str,
    *,
    visible: Callable[[Tx, UUID, UUID], Any],
    advance: Callable[[Tx, Ctx, UUID], Any],
    body_model: type[Body] | None,
    run: Run,
    absent: tuple[str, ...] = (),
    prepare: Prepare | None = None,
) -> Response:
    """The write flow of the module docstring for an existing market or challenge."""
    iid = path_id(item_id)
    ctx = ctx_of(request)
    await run_tx(request, lambda tx: visible(tx, iid, principal.user_id))
    raw = await read_json(request) if body_model is not None else None
    body = validate(body_model, raw) if body_model is not None else None
    require_absent(raw, *absent)
    extra = prepare(body, raw) if prepare is not None else None
    await run_tx(request, lambda tx: advance(tx, ctx, iid))

    def handler(tx: Tx) -> tuple[int, Any]:
        require_active_account(principal)
        return run(tx, ctx, iid, body, extra)

    return await idempotent(request, principal, handler, body=raw)


# --- bodies ----------------------------------------------------------------------------------------------------------


class CreateMarketIn(Body):
    question: Annotated[Text, Field(min_length=10, max_length=200)]
    yes_criteria: Annotated[Text, Field(min_length=1, max_length=1000)]
    source: Annotated[Text, Field(min_length=1, max_length=500)]
    close_at: Timestamp
    resolve_by: Timestamp
    resolver_member_id: MemberId = None
    reviewer_member_id: MemberId = None
    subject_member_id: Any = None
    ambiguity_rule: Literal["RESOLVER_DECIDES", "INVALID"]
    visibility: Literal["OPEN", "NAMES_HIDDEN"] | None = None
    prohibited_categories_confirmed: Literal[True]


class PlacePredictionIn(Body):
    side: Literal["YES", "NO"]
    stake: Amount
    probability: Any = None


class ProposeIn(Body):
    outcome: Literal["YES", "NO", "INVALID"]
    evidence: Annotated[list[Any], Field(min_length=1, max_length=10)]
    event_time: Any = None
    note: Any = None


class DisputeIn(Body):
    ground: Literal["WRONG_OUTCOME", "EVIDENCE_INSUFFICIENT", "WRONG_EVENT_TIME", "SHOULD_BE_INVALID", "OTHER"]
    reason: Annotated[Text, Field(min_length=1, max_length=2000)]
    evidence: Annotated[list[Any], Field(max_length=10)] = []


class DecisionIn(Body):
    decision: Literal["CONFIRM", "CHANGE", "INVALID"]
    outcome: Literal["YES", "NO", "INVALID"] | None = None
    reason: Annotated[Text, Field(min_length=1, max_length=2000)]


# --- routes ----------------------------------------------------------------------------------------------------------


def _market_visible(tx: Tx, mid: UUID, user: UUID) -> Any:
    return service.visible(tx, mid, user)


def _advance(frozen: service.Frozen) -> Callable[[Tx, Ctx, UUID], Any]:
    return lambda tx, ctx, mid: service.advance_by_id(tx, ctx, mid, frozen=frozen)


@router.post("/communities/{community_id}/markets")
async def create_market(request: Request, community_id: str, principal: Principal = Depends(member_writer)) -> Response:  # noqa: B008
    cid = path_id(community_id)
    ctx = ctx_of(request)
    await run_tx(request, lambda tx: visible_community(tx, cid, principal.user_id))
    raw = await read_json(request)
    body = validate(CreateMarketIn, raw)
    require_absent(raw, "subject_member_id")
    if body.visibility == "NAMES_HIDDEN":
        raise not_allowed("/visibility", "names-hidden markets are not available in this version")

    def handler(tx: Tx) -> tuple[int, Any]:
        require_active_account(principal)
        m, _rules = service.create(
            tx,
            ctx,
            community_id=cid,
            user_id=principal.user_id,
            question=body.question,
            yes_criteria=body.yes_criteria,
            source=body.source,
            close_at=body.close_at,
            resolve_by=body.resolve_by,
            ambiguity_rule=body.ambiguity_rule,
            resolver_member_id=body.resolver_member_id,
            reviewer_member_id=body.reviewer_member_id,
        )
        return 201, service.view(tx, ctx, m, principal.user_id)

    return await idempotent(request, principal, handler, body=raw)


@router.get("/communities/{community_id}/markets")
async def list_markets(request: Request, community_id: str, principal: Principal = Depends(member_reader)) -> Response:  # noqa: B008
    cid = path_id(community_id)
    ctx = ctx_of(request)

    def handler(tx: Tx) -> Any:
        visible_community(tx, cid, principal.user_id)
        reject_unknown_query(request, frozenset({"cursor", "limit", "view"}))
        limit = list_limit(request)
        feed = request.query_params.get("view", "OPEN")
        if feed not in service.FEED_VIEWS:
            raise validation_failed([{"pointer": "#query/view", "code": "NOT_ALLOWED", "message": "unknown view"}])
        return service.list_view(tx, ctx, community_id=cid, me=principal.user_id, feed=feed, limit=limit), None

    return await read(request, handler)


@router.get("/markets/{market_id}")
async def get_market(request: Request, market_id: str, principal: Principal = Depends(member_reader)) -> Response:  # noqa: B008
    mid = path_id(market_id)
    ctx = ctx_of(request)

    def handler(tx: Tx) -> Any:
        m = service.visible(tx, mid, principal.user_id)
        reject_unknown_query(request)
        return service.view(tx, ctx, m, principal.user_id)

    return await read(request, handler)


@router.post("/markets/{market_id}/predictions")
async def place_prediction(request: Request, market_id: str, principal: Principal = Depends(member_writer)) -> Response:  # noqa: B008
    def run(tx: Tx, ctx: Ctx, mid: UUID, body: Any, _extra: Any) -> tuple[int, Any]:
        out = service.place_prediction(
            tx, ctx, market_id=mid, user_id=principal.user_id, side=body.side, stake=body.stake
        )
        return 201, service.prediction_response(tx, out, principal.user_id)

    return await item_write(
        request,
        principal,
        market_id,
        visible=_market_visible,
        advance=_advance(service.Frozen.SKIP),
        body_model=PlacePredictionIn,
        run=run,
        absent=("probability",),
    )


@router.get("/markets/{market_id}/predictions")
async def list_market_predictions(
    request: Request,
    market_id: str,
    principal: Principal = Depends(member_reader),  # noqa: B008
) -> Response:
    mid = path_id(market_id)
    ctx = ctx_of(request)

    def run() -> dict[str, Any]:
        strict = not request.app.state.settings.is_production
        with translate_db_errors(), transaction(request.app.state.pool, strict_lock_order=strict) as tx:
            m = service.visible(tx, mid, principal.user_id)
            reject_unknown_query(request, frozenset({"cursor", "limit"}))
            limit = list_limit(request)
            body = envelope(service.predictions_view(tx, ctx, m, principal.user_id, limit), tx.now())
            return {"visibility": "OPEN", **body, "next_cursor": None}

    return json_response(200, await run_in_threadpool(run))


@router.post("/markets/{market_id}/resolution")
async def propose_resolution(
    request: Request,
    market_id: str,
    principal: Principal = Depends(member_writer),  # noqa: B008
) -> Response:
    def run(tx: Tx, ctx: Ctx, mid: UUID, body: Any, evidence: Any) -> tuple[int, Any]:
        m = service.propose(tx, ctx, market_id=mid, user_id=principal.user_id, outcome=body.outcome, evidence=evidence)
        return 201, service.view(tx, ctx, m, principal.user_id)

    return await item_write(
        request,
        principal,
        market_id,
        visible=_market_visible,
        advance=_advance(service.Frozen.SKIP),
        body_model=ProposeIn,
        run=run,
        absent=("event_time", "note"),
        prepare=lambda body, _raw: parse_evidence(body.evidence),
    )


@router.post("/markets/{market_id}/disputes")
async def open_dispute(request: Request, market_id: str, principal: Principal = Depends(member_writer)) -> Response:  # noqa: B008
    def run(tx: Tx, ctx: Ctx, mid: UUID, body: Any, evidence: Any) -> tuple[int, Any]:
        m = service.open_dispute(
            tx, ctx, market_id=mid, user_id=principal.user_id, ground=body.ground, reason=body.reason, evidence=evidence
        )
        return 201, service.dispute_view(tx, ctx, m, principal.user_id)

    return await item_write(
        request,
        principal,
        market_id,
        visible=_market_visible,
        advance=_advance(service.Frozen.RAISE),
        body_model=DisputeIn,
        run=run,
        prepare=lambda body, _raw: parse_evidence(body.evidence),
    )


@router.get("/markets/{market_id}/dispute")
async def get_dispute(request: Request, market_id: str, principal: Principal = Depends(member_reader)) -> Response:  # noqa: B008
    mid = path_id(market_id)
    ctx = ctx_of(request)

    def handler(tx: Tx) -> Any:
        m = service.visible(tx, mid, principal.user_id)
        reject_unknown_query(request)
        return service.dispute_view(tx, ctx, m, principal.user_id)

    return await read(request, handler)


@router.post("/markets/{market_id}/dispute/decision")
async def decide_dispute(request: Request, market_id: str, principal: Principal = Depends(member_writer)) -> Response:  # noqa: B008
    def run(tx: Tx, ctx: Ctx, mid: UUID, body: Any, _extra: Any) -> tuple[int, Any]:
        m = service.decide(
            tx,
            ctx,
            market_id=mid,
            user_id=principal.user_id,
            decision=body.decision,
            outcome=body.outcome,
            reason=body.reason,
        )
        return 200, service.view(tx, ctx, m, principal.user_id)

    return await item_write(
        request,
        principal,
        market_id,
        visible=_market_visible,
        advance=_advance(service.Frozen.RAISE),
        body_model=DecisionIn,
        run=run,
    )


@router.get("/markets/{market_id}/settlement")
async def get_market_settlement(
    request: Request,
    market_id: str,
    principal: Principal = Depends(member_reader),  # noqa: B008
) -> Response:
    mid = path_id(market_id)
    ctx = ctx_of(request)

    def handler(tx: Tx) -> Any:
        m = service.visible(tx, mid, principal.user_id)
        reject_unknown_query(request)
        return service.settlement_view(tx, ctx, m, principal.user_id)

    return await read(request, handler)
