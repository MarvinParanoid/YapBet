"""Router: ``staffRemoveMarket`` and ``staffRemoveChallenge`` (M1.8 contracts §3.4, §7.5, §8.1; D108, D115). Owner:
**stream B** of M1.8 (the contract names the operations; this file is the router they need). OPERATOR and MODERATOR
(auth §7.2): everyone else gets the route-hiding ``404``; each needs the 5-minute staff step-up (SEC-ST3) and is audited
in its transaction. ``POST`` with a required body and a required ``Idempotency-Key``. The removal voids a funded item
with exact refunds (never a winner) and hides it; under ``settlement_frozen`` it is refused (``503``). The response
names the item and the ``MODERATION_ACTION`` log index — no participant, no line."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from starlette.responses import Response

from yapbet.api import auth
from yapbet.api.common import idempotent, read_json, reject_unknown_query, validate
from yapbet.api.routes.communities import _check
from yapbet.api.routes.item_common import ctx_of as item_ctx
from yapbet.api.routes.staff_communities import StaffRemovalRequest, audit_event_id
from yapbet.challenges import core as challenge_core
from yapbet.db.tx import Tx
from yapbet.errors import NotFound
from yapbet.identity.sessions import Principal
from yapbet.markets import core as market_core
from yapbet.moderation import removals, reports
from yapbet.notifications import inbox
from yapbet.resolution.common import Ctx, fmt

router = APIRouter(prefix="/api/v1")

staff_remover = auth.staff_writer("OPERATOR", "MODERATOR")
DEFAULT_CATEGORY = "OTHER"  # the CONTENT_REMOVED category of a removal without a report (as for comments, D113)


def _step_up(request: Request, principal: Principal, tx: Tx) -> None:
    auth.require_staff_step_up(principal, tx.now(), production=request.app.state.settings.is_production)


def _ctx(request: Request) -> Ctx:
    return item_ctx(request)


def _result(tx: Tx, done: removals.Removal) -> dict[str, Any]:
    row = tx.execute("SELECT entry_hash FROM audit_event WHERE seq = %s", (done.audit_seq,)).fetchone()
    assert row is not None
    return {
        "target": {"type": done.target_type, "id": str(done.target_id)},
        "action": "REMOVED",
        "audit_event_id": str(audit_event_id(bytes(row[0]))),
        "log_index": done.log_index,
        "at": fmt(done.at),
    }


async def _remove(request: Request, principal: Principal, item_id: UUID, *, market: bool) -> Response:
    def exists(tx: Tx) -> None:
        found = market_core.get(tx, item_id) if market else challenge_core.get(tx, item_id)
        if found is None:
            raise auth.not_found()

    await _check(request, exists)
    reject_unknown_query(request)
    raw = await read_json(request)
    body = validate(StaffRemovalRequest, raw)
    ctx = _ctx(request)

    def handler(tx: Tx) -> tuple[int, dict[str, Any]]:
        _step_up(request, principal, tx)
        kind = "MARKET" if market else "CHALLENGE"
        try:
            author = reports.resolve_target(tx, kind, item_id)  # before the lock order starts: plain reads
        except NotFound:
            author = None  # a hidden item: the removal below answers ``INVALID_STATE``
        if market:
            done = removals.remove_market(
                tx, ctx, market_id=item_id, staff_user_id=principal.user_id, reason=body.reason,
                report_id=body.report_id,
            )  # fmt: skip
        else:
            done = removals.remove_challenge(
                tx, ctx, challenge_id=item_id, staff_user_id=principal.user_id, reason=body.reason,
                report_id=body.report_id,
            )  # fmt: skip
        if author is not None and author.author_id is not None:
            category = DEFAULT_CATEGORY
            if body.report_id is not None:
                row = tx.execute("SELECT category FROM report WHERE id = %s", (body.report_id,)).fetchone()
                category = DEFAULT_CATEGORY if row is None else str(row[0])
            inbox.content_removed(tx, author_id=author.author_id, community_id=author.community_id,
                                  target_type=kind, target_id=item_id, category=category)  # fmt: skip
        return 200, _result(tx, done)

    return await idempotent(request, principal, handler, body=raw)


@router.post("/staff/markets/{market_id}/removal")
async def staff_remove_market(request: Request, market_id: UUID,
                              principal: Principal = Depends(staff_remover)) -> Response:  # noqa: B008  # fmt: skip
    """staffRemoveMarket (M8): event void ``MODERATION_REMOVED`` if unsettled (exact refunds) and the content hidden."""
    return await _remove(request, principal, market_id, market=True)


@router.post("/staff/challenges/{challenge_id}/removal")
async def staff_remove_challenge(request: Request, challenge_id: UUID,
                                 principal: Principal = Depends(staff_remover)) -> Response:  # noqa: B008  # fmt: skip
    """staffRemoveChallenge: void (``OPEN``: ``a`` released; accepted: ``A`` and ``F`` refunded) and hide; never a
    winner."""
    return await _remove(request, principal, challenge_id, market=False)
