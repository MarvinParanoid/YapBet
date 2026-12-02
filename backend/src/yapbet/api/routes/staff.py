"""Router: staff wallet console (withdrawal review, reconciliation status). Owner: stream E (M1.3 integration contracts
§2, §3).

Registered once in ``yapbet.api.routes.ROUTERS``; only stream E edits this module. Endpoints use the shared
dependencies of ``yapbet.api.auth`` and the helpers of ``yapbet.api.common``.

Staff routes exist only for staff sessions of the listed roles; anyone else gets the ``404`` of an unknown route
(SEC-ST4, api.md §8.2). Every staff action needs an authentication within 5 minutes (SEC-UP1, SEC-ST3; in M1.3 the
email step-up outside production, a passkey in production — fail closed, contracts §6.5) and the approval carries a
mandatory reason recorded in its audit event (SEC-ST5). Reviews and reconciliation are read only; the approval
records the review decision — the withdrawal becomes ``APPROVED`` by the worker once any cooling-off has ended — and
never overrides a freeze (``WITHDRAWALS_PAUSED``).
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import Field
from starlette.responses import Response

from yapbet.api import auth
from yapbet.api.common import idempotent, paged, read, read_json, reject_unknown_query, validate
from yapbet.api.routes.auth import Body
from yapbet.db.tx import Tx
from yapbet.freeze import flags as freeze
from yapbet.identity.sessions import Principal
from yapbet.ledger.contracts import ReviewDecision
from yapbet.transfers.withdrawals import service as withdrawals
from yapbet.transfers.withdrawals import views

router = APIRouter(prefix="/api/v1")

operator_reader = auth.staff_reader("OPERATOR")
operator_writer = auth.staff_writer("OPERATOR")
staff_any_reader = auth.staff_reader("OPERATOR", "MODERATOR")


class StaffDecisionRequest(Body):
    reason: str = Field(min_length=1, max_length=2000)


def _step_up(request: Request, principal: Principal, now: datetime) -> None:
    auth.require_staff_step_up(principal, now, production=request.app.state.settings.is_production)


def audit_event_id(entry_hash: bytes) -> UUID:
    """The ``audit_event_id`` of the response: ``audit_event`` is keyed by ``seq`` (no UUID column), so the id is a
    UUID derived from the event's ``entry_hash`` (stable, unique; reported as a spec gap)."""
    return UUID(bytes=hashlib.sha256(b"yapbet/v1/audit-event-id" + entry_hash).digest()[:16], version=8)


@router.get("/staff/wallet/withdrawal-reviews")
async def staff_list_withdrawal_reviews(request: Request,
                                        principal: Principal = Depends(operator_reader)) -> Response:  # noqa: B008  # fmt: skip
    """staffListWithdrawalReviews (SEC-W7): oldest first."""

    def page(tx: Tx, limit: int, after: list[str] | None, now: datetime) -> Any:
        _step_up(request, principal, now)  # after the query validation (api.md §3.2 step 7)
        return views.pending_reviews(tx, limit=limit, after=after)

    return await paged(request, principal, "staffListWithdrawalReviews", {}, page)


@router.post("/staff/wallet/withdrawals/{withdrawal_id}/approval")
async def staff_approve_withdrawal(request: Request, withdrawal_id: UUID,
                                   principal: Principal = Depends(operator_writer)) -> Response:  # noqa: B008  # fmt: skip
    """staffApproveWithdrawal: records the approving review decision with the staff reason (audited)."""

    def exists(tx: Tx) -> dict[str, Any]:
        withdrawals.get(tx, withdrawal_id)
        return {}

    await read(request, exists)
    reject_unknown_query(request)
    raw = await read_json(request)
    body = validate(StaffDecisionRequest, raw)

    def handler(tx: Tx) -> tuple[int, dict[str, Any]]:
        _step_up(request, principal, tx.now())
        freeze.check(tx, freeze.Operation.WITHDRAWAL_APPROVAL)  # review never overrides a freeze (SEC-W7)
        result = withdrawals.decide_review_tx(tx, withdrawal_id, staff_user_id=principal.user_id,
                                              decision=ReviewDecision.APPROVED, reason=body.reason)  # fmt: skip
        row = tx.execute("SELECT entry_hash FROM audit_event WHERE seq = %s", (result.audit_seq,)).fetchone()
        assert row is not None
        return 200, {
            "withdrawal": views.withdrawal_view(tx, result.withdrawal, frozen=False),
            "audit_event_id": str(audit_event_id(bytes(row[0]))),
        }

    return await idempotent(request, principal, handler, body=raw)


def _freeze_view(state: freeze.FlagState | None) -> dict[str, Any]:
    if state is None or not state.active:
        return {"frozen": False, "source": None, "cause": None, "since": None, "audit_event_id": None}
    if state.cause is freeze.FreezeCause.MANUAL:
        source = "STAFF"
    elif "halt" in state.reason.lower() or "halt" in state.set_by.lower():
        source = "SIGNING_HALT"
    else:
        source = "RECONCILIATION"
    return {
        "frozen": True,
        "source": source,
        "cause": state.cause.value,
        "since": views.ts(state.set_at),
        "reason": state.reason[:2000],
        "audit_event_id": None,
    }


def _findings(failures: Any) -> list[dict[str, Any]]:
    out = []
    for item in failures if isinstance(failures, list) else []:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("type", "finding")).upper()
        tx_id = item.get("tx_id")
        detail = {k: v for k, v in item.items() if k not in ("type", "tx_id")}
        out.append(
            {
                "kind": kind if kind.replace("_", "").isalnum() and kind[:1].isalpha() else "FINDING",
                "detail": json.dumps(detail, sort_keys=True, default=str)[:2000],
                "yap_tx_id": tx_id if isinstance(tx_id, str) and len(tx_id) == 64 else None,
            }
        )
    return out[:100]


def reconciliation(tx: Tx) -> dict[str, Any]:
    """``ReconciliationStatus`` from the gateway's ``RESERVE`` runs, the freeze flags and the intent states (read
    only; the gateway writes all of them)."""
    run = tx.execute(
        """SELECT id, started_at, finished_at, result, cut_height, chain_balance, mirror_balance, explained_low,
                  explained_high, failures
             FROM invariant_check_run WHERE kind = 'RESERVE' ORDER BY finished_at DESC, id DESC LIMIT 1"""
    ).fetchone()
    last_run = None
    if run is not None:
        chain, mirror = run[5], run[6]
        last_run = {
            "run_id": str(run[0]),
            "started_at": views.ts(run[1]),
            "finished_at": views.ts(run[2]),
            "status": run[3],
            "height": None if run[4] is None else int(run[4]),
            "reserve_total": str(int(chain or 0)),
            "liabilities_total": str(max(int(mirror or 0), 0)),
            "difference": str(int(chain or 0) - int(mirror or 0)),
            "explained_low": None if run[7] is None else str(max(int(run[7]), 0)),
            "explained_high": None if run[8] is None else str(max(int(run[8]), 0)),
            "findings": _findings(run[9]),
        }
    passed = tx.execute(
        """SELECT max(finished_at) FROM invariant_check_run WHERE kind = 'RESERVE' AND result = 'PASS'"""
    ).fetchone()
    last_pass = None if passed is None else passed[0]
    without = tx.execute(
        """SELECT count(*) FROM invariant_check_run WHERE kind = 'RESERVE' AND run_trigger = 'SCHEDULED'
              AND (%s::timestamptz IS NULL OR finished_at > %s::timestamptz)""",
        (last_pass, last_pass),
    ).fetchone()
    flags = freeze.status(tx)
    intents = tx.execute(
        """SELECT count(*) FILTER (WHERE status = 'UNKNOWN'), count(*) FILTER (WHERE status = 'HALTED'),
                  min(updated_at) FILTER (WHERE status = 'UNKNOWN')
             FROM chain_intent"""
    ).fetchone()
    assert intents is not None and without is not None
    hot = tx.execute(
        "SELECT address, balance_cap FROM reserve_address WHERE role = 'HOT' AND retired_at IS NULL"
    ).fetchone()
    hot_balance = 0
    if hot is not None and run is not None and isinstance(run[9], list):
        for item in run[9]:
            if isinstance(item, dict) and item.get("type") == "cut" and item.get("address") == hot[0]:
                hot_balance = int(item.get("balance") or 0)
    return {
        "last_run": last_run,
        "last_pass_at": None if last_pass is None else views.ts(last_pass),
        "runs_without_pass": int(without[0]),
        "withdrawals_freeze": _freeze_view(flags.get(freeze.FreezeFlag.WITHDRAWALS_FROZEN)),
        "settlement_freeze": _freeze_view(flags.get(freeze.FreezeFlag.SETTLEMENT_FROZEN)),
        "exposure_freeze": _freeze_view(flags.get(freeze.FreezeFlag.EXPOSURE_FROZEN)),
        "gateway": {
            "intents_unknown": int(intents[0]),
            "intents_halted": int(intents[1]),
            "oldest_unknown_since": None if intents[2] is None else views.ts(intents[2]),
            "hot_balance": str(hot_balance),
            "hot_cap": str(int(hot[1])) if hot is not None and hot[1] is not None else "0",
        },
    }


@router.get("/staff/wallet/reconciliation")
async def staff_get_reconciliation(request: Request,
                                   principal: Principal = Depends(staff_any_reader)) -> Response:  # noqa: B008  # fmt: skip
    """staffGetReconciliation (REQ-W6): OPERATOR and MODERATOR (OpenAPI ``staffSession``, auth §7.2 row 62)."""
    reject_unknown_query(request)

    def handler(tx: Tx) -> dict[str, Any]:
        _step_up(request, principal, tx.now())
        return reconciliation(tx)

    return await read(request, handler)
