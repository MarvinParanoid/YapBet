"""Router: staff wallet console (withdrawal review approve/reject, reconciliation status, grant budget, manual freeze
and unfreeze, suspense deposits: list, attribute, return). Owner: stream C (M1.5 integration contracts §2; M1.3:
stream E).

Registered once in ``yapbet.api.routes.ROUTERS``; only stream C edits this module. Endpoints use the shared
dependencies of ``yapbet.api.auth`` and the helpers of ``yapbet.api.common``.

Staff routes exist only for staff sessions of the listed roles; anyone else gets the ``404`` of an unknown route
(SEC-ST4, api.md §8.2). Every staff action needs an authentication within 5 minutes (SEC-UP1, SEC-ST3; in M1.3 the
email step-up outside production, a passkey in production — fail closed, contracts §6.5) and the approval carries a
mandatory reason recorded in its audit event (SEC-ST5). Reviews and reconciliation are read only; the approval
records the review decision — the withdrawal becomes ``APPROVED`` by the worker once any cooling-off has ended — and
never overrides a freeze (``WITHDRAWALS_PAUSED``).

M1.5 (SEC-ST9, SEC-W9/W10/W12, auth §7.2 rows 59–64): every staff wallet action (attribute, return, approve, reject,
freeze, unfreeze) needs the 5-minute staff step-up, a mandatory reason recorded in its audit event (SEC-AL2 names
``STAFF_*``) and counts against 50/day per staff user (``staff_wallet.staff_day``); the member is told the category of
a rejection, never the staff reason. Freeze: OPERATOR or MODERATOR; unfreeze: OPERATOR only, after a later passing
reconciliation, never a ``RECONCILE_STALLED`` freeze, alert on every unfreeze. Reads (reviews, reconciliation, grant
budget, suspense list) need the step-up too.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import Field, field_validator
from starlette.responses import Response

from yapbet.api import auth
from yapbet.api.common import idempotent, paged, read, read_json, reject_unknown_query, validate
from yapbet.api.routes.auth import Body
from yapbet.api.routes.yap import documented_params
from yapbet.db.tx import Tx
from yapbet.errors import InvalidState, WithdrawalBelowFee
from yapbet.freeze import flags as freeze
from yapbet.identity.sessions import Principal
from yapbet.ledger import issuance
from yapbet.ledger.contracts import ReviewDecision
from yapbet.platform import limits
from yapbet.platform.errors import validation_failed
from yapbet.transfers import staff_actions as staff_wallet
from yapbet.transfers.deposits import suspense
from yapbet.transfers.deposits.sealing import DepositCodeSealer
from yapbet.transfers.receipts import ReceiptIssuer
from yapbet.transfers.withdrawals import service as withdrawals
from yapbet.transfers.withdrawals import views

router = APIRouter(prefix="/api/v1")

operator_reader = auth.staff_reader("OPERATOR")
operator_writer = auth.staff_writer("OPERATOR")
staff_any_reader = auth.staff_reader("OPERATOR", "MODERATOR")
staff_any_writer = auth.staff_writer("OPERATOR", "MODERATOR")


class StaffDecisionRequest(Body):
    reason: str = Field(min_length=1, max_length=2000)


class WalletFreezeRequest(Body):
    scope: list[str] = Field(min_length=1, max_length=3)
    reason: str = Field(min_length=1, max_length=2000)


CASE_ID = r"^[\x21-\x7E]{1,64}$"  # OpenAPI StaffCaseId (SEC-W12: a case id is mandatory; M1.5 integration CR-C4)


class StaffReturnDepositRequest(Body):
    reason: str = Field(min_length=1, max_length=2000)
    case_id: str = Field(pattern=CASE_ID)


class StaffAttributeDepositRequest(Body):
    user_id: UUID
    reason: str = Field(min_length=1, max_length=2000)
    proof: str = Field(min_length=1, max_length=2000)
    case_id: str = Field(pattern=CASE_ID)

    @field_validator("user_id", mode="before")
    @classmethod
    def _uuid(cls, value: Any) -> Any:
        if isinstance(value, str):
            try:
                return UUID(value)  # strict mode accepts only UUID instances; the JSON carries a string
            except ValueError:
                return value
        return value


def _step_up(request: Request, principal: Principal, now: datetime) -> None:
    auth.require_staff_step_up(principal, now, production=request.app.state.settings.is_production)


def _action(tx: Tx, request: Request, principal: Principal) -> None:
    """Every staff wallet action: the 5-minute staff step-up, then 50/day per staff user (auth §6.2)."""
    _step_up(request, principal, tx.now())
    rate_limits: limits.RateLimits = request.app.state.rate_limits
    limits.consume(tx, [rate_limits.limit("staff_wallet.staff_day", f"staff_wallet:staff:{principal.user_id}")])


def _receipts(request: Request) -> ReceiptIssuer | None:
    return ReceiptIssuer.from_settings(request.app.state.settings, request.app.state.log_signer)


def _sealer(request: Request) -> DepositCodeSealer | None:
    sealer: DepositCodeSealer | None = request.app.state.deposit_code_sealer
    return sealer


def _event_id(tx: Tx, seq: int) -> str:
    row = tx.execute("SELECT entry_hash FROM audit_event WHERE seq = %s", (seq,)).fetchone()
    assert row is not None
    return str(audit_event_id(bytes(row[0])))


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
        return views.pending_reviews(tx, limit=limit, after=after,
                                     threshold=int(request.app.state.settings.withdrawal_review_yip))  # fmt: skip

    return await paged(request, principal, "staffListWithdrawalReviews", {}, page)


async def _decide(request: Request, withdrawal_id: UUID, principal: Principal, decision: ReviewDecision) -> Response:
    def exists(tx: Tx) -> dict[str, Any]:
        withdrawals.get(tx, withdrawal_id)
        return {}

    await read(request, exists)
    reject_unknown_query(request)
    raw = await read_json(request)
    body = validate(StaffDecisionRequest, raw)

    def handler(tx: Tx) -> tuple[int, dict[str, Any]]:
        _action(tx, request, principal)
        if decision is ReviewDecision.APPROVED:
            freeze.check(tx, freeze.Operation.WITHDRAWAL_APPROVAL)  # review never overrides a freeze (SEC-W7)
        result = withdrawals.decide_review_tx(tx, withdrawal_id, staff_user_id=principal.user_id, decision=decision,
                                              reason=body.reason, receipts=_receipts(request))  # fmt: skip
        return 200, {
            "withdrawal": views.withdrawal_view(tx, result.withdrawal, frozen=views.withdrawals_frozen(tx)),
            "audit_event_id": _event_id(tx, result.audit_seq),
        }

    return await idempotent(request, principal, documented_params(handler), body=raw)


@router.post("/staff/wallet/withdrawals/{withdrawal_id}/approval")
async def staff_approve_withdrawal(request: Request, withdrawal_id: UUID,
                                   principal: Principal = Depends(operator_writer)) -> Response:  # noqa: B008  # fmt: skip
    """staffApproveWithdrawal: records the approving review decision with the staff reason (audited)."""
    return await _decide(request, withdrawal_id, principal, ReviewDecision.APPROVED)


@router.post("/staff/wallet/withdrawals/{withdrawal_id}/rejection")
async def staff_reject_withdrawal(request: Request, withdrawal_id: UUID,
                                  principal: Principal = Depends(operator_writer)) -> Response:  # noqa: B008  # fmt: skip
    """staffRejectWithdrawal (§11.2 ``REQUESTED/COOLING_OFF → REJECTED``, ``STAFF_REJECTED``): the funds return to
    the member at once (no obligation exists before approval), the ``REJECTED`` receipt is issued and the member is
    told the category only. Audited ``STAFF_WITHDRAWAL_REJECTED`` with the staff reason."""
    return await _decide(request, withdrawal_id, principal, ReviewDecision.REJECTED)


def _freeze_view(state: freeze.FlagState | None, audit_id: str | None = None) -> dict[str, Any]:
    if state is None or not state.active:
        return {"frozen": False, "source": None, "cause": None, "since": None, "audit_event_id": audit_id}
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
        "audit_event_id": audit_id,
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


# --- grant budget, freeze and unfreeze ------------------------------------------------------------------------------


@router.get("/staff/wallet/grant-budget")
async def staff_get_grant_budget(request: Request,
                                 principal: Principal = Depends(operator_reader)) -> Response:  # noqa: B008  # fmt: skip
    """staffGetGrantBudget (D35, SEC-GR4): OPERATOR (auth §7.2 row 61)."""
    reject_unknown_query(request)

    def handler(tx: Tx) -> dict[str, Any]:
        _step_up(request, principal, tx.now())
        return staff_wallet.grant_budget(tx) | {"as_of": views.ts(tx.now())}

    return await read(request, handler)


# --- Standalone economy and issuance (docs/spec/standalone-contract.md §8; the mode gate refuses both in BACKED) ------


class StaffIssuanceRequest(Body):
    amount: str = Field(pattern=r"^[1-9][0-9]{0,18}$")
    confirm_amount: str = Field(pattern=r"^[1-9][0-9]{0,18}$")
    reason: str = Field(min_length=20, max_length=2000)


@router.get("/staff/wallet/economy")
async def staff_get_economy(request: Request, principal: Principal = Depends(operator_reader)) -> Response:  # noqa: B008
    """staffGetEconomy: OPERATOR with step-up; the cap, the issued total, the budget, the freezes, the last run."""
    reject_unknown_query(request)

    def handler(tx: Tx) -> dict[str, Any]:
        _step_up(request, principal, tx.now())
        flags = freeze.status(tx)
        return staff_wallet.economy(tx) | {
            "withdrawals_freeze": _freeze_view(flags.get(freeze.FreezeFlag.WITHDRAWALS_FROZEN)),
            "settlement_freeze": _freeze_view(flags.get(freeze.FreezeFlag.SETTLEMENT_FROZEN)),
            "exposure_freeze": _freeze_view(flags.get(freeze.FreezeFlag.EXPOSURE_FROZEN)),
            "as_of": views.ts(tx.now()),
        }

    return await read(request, handler)


@router.post("/staff/wallet/grant-budget/issuance")
async def staff_issue_internal_currency(request: Request,
                                        principal: Principal = Depends(operator_writer)) -> Response:  # noqa: B008  # fmt: skip
    """staffIssueInternalCurrency: ``ISSUANCE_FUNDING`` into the grant budget within the immutable cap; OPERATOR,
    step-up, ``confirm_amount`` echoing ``amount`` (else 400), 10/day (``issuance.staff_day``),
    audited ``LEDGER_ISSUANCE``; ``INVALID_STATE`` ``ISSUANCE_CAP_EXCEEDED`` over the cap,
    ``SETTLEMENT_FROZEN`` while the ledger fails its own checks."""
    reject_unknown_query(request)
    raw = await read_json(request)
    body = validate(StaffIssuanceRequest, raw)
    amount = int(body.amount)
    if amount > withdrawals.BIGINT_MAX:
        raise validation_failed([{"pointer": "/amount", "code": "OUT_OF_RANGE", "message": "at most 2^63 - 1 yip"}])
    if int(body.confirm_amount) != amount:  # explicit operator confirmation: the amount echoed back
        raise validation_failed([{"pointer": "/confirm_amount", "code": "NOT_ALLOWED",
                                  "message": "must equal amount (explicit confirmation)"}])  # fmt: skip

    def handler(tx: Tx) -> tuple[int, dict[str, Any]]:
        _step_up(request, principal, tx.now())
        rate_limits: limits.RateLimits = request.app.state.rate_limits
        limits.consume(tx, [rate_limits.limit("issuance.staff_day", f"issuance:staff:{principal.user_id}")])
        done = issuance.issue_internal_currency(
            tx, amount=amount, actor_user_id=principal.user_id, reason=body.reason
        )  # a retry of the same Idempotency-Key replays the stored answer (the ledger key is a fresh id per intent)
        assert done.audit_seq is not None  # a fresh id always creates the posting and its audit event
        return 200, {
            "issued": str(done.issued),
            "issued_total": str(done.issued_total),
            "remaining_cap": str(done.remaining_cap),
            "grant_budget_balance": str(done.grant_budget_balance),
            "audit_event_id": _event_id(tx, done.audit_seq),
        }

    return await idempotent(request, principal, documented_params(handler), body=raw)


def _scope(body: WalletFreezeRequest) -> list[str]:
    bad = [s for s in body.scope if s not in staff_wallet.SCOPES]
    if bad or len(set(body.scope)) != len(body.scope):
        raise validation_failed([{"pointer": "/scope", "code": "NOT_ALLOWED",
                                  "message": "distinct values of WITHDRAWALS, SETTLEMENT, EXPOSURE"}])  # fmt: skip
    return body.scope


def _freeze_result(tx: Tx, done: staff_wallet.FreezeAction) -> dict[str, Any]:
    event = _event_id(tx, done.audit_seq)
    flags = freeze.status(tx)

    def view(flag: freeze.FreezeFlag) -> dict[str, Any]:
        return _freeze_view(flags.get(flag), event if flag in done.flags else None)

    return {
        "withdrawals_freeze": view(freeze.FreezeFlag.WITHDRAWALS_FROZEN),
        "settlement_freeze": view(freeze.FreezeFlag.SETTLEMENT_FROZEN),
        "exposure_freeze": view(freeze.FreezeFlag.EXPOSURE_FROZEN),
        "audit_event_id": event,
    }


@router.post("/staff/wallet/freeze")
async def staff_freeze_wallet(request: Request, principal: Principal = Depends(staff_any_writer)) -> Response:  # noqa: B008
    """staffFreezeWallet (SEC-W10): OPERATOR or MODERATOR, protective, cause ``MANUAL``, effective at once for the
    application and the gateway. Audited ``STAFF_WALLET_FROZEN``."""
    reject_unknown_query(request)
    raw = await read_json(request)
    body = validate(WalletFreezeRequest, raw)
    scope = _scope(body)

    def handler(tx: Tx) -> tuple[int, dict[str, Any]]:
        _action(tx, request, principal)
        done = staff_wallet.freeze_tx(tx, staff_user_id=principal.user_id, scope=scope, reason=body.reason)
        return 200, _freeze_result(tx, done)

    return await idempotent(request, principal, documented_params(handler), body=raw)


@router.post("/staff/wallet/unfreeze")
async def staff_unfreeze_wallet(request: Request, principal: Principal = Depends(operator_writer)) -> Response:  # noqa: B008
    """staffUnfreezeWallet (SEC-W10): OPERATOR only; ``INVALID_STATE`` unless a reconciliation that started after the
    freeze passed and no sender is ``HALTED``; never a ``RECONCILE_STALLED`` freeze. Audited, alerts."""
    reject_unknown_query(request)
    raw = await read_json(request)
    body = validate(WalletFreezeRequest, raw)
    scope = _scope(body)

    def handler(tx: Tx) -> tuple[int, dict[str, Any]]:
        _action(tx, request, principal)
        done = staff_wallet.unfreeze_tx(tx, staff_user_id=principal.user_id, scope=scope, reason=body.reason)
        return 200, _freeze_result(tx, done)

    return await idempotent(request, principal, documented_params(handler), body=raw)


# --- suspense deposits ----------------------------------------------------------------------------------------------

_SUSPENSE_STATUS = frozenset({"SUSPENSE", "RESOLVED", "ALL"})


@router.get("/staff/wallet/suspense-deposits")
async def staff_list_suspense_deposits(request: Request,
                                       principal: Principal = Depends(operator_reader)) -> Response:  # noqa: B008  # fmt: skip
    """staffListSuspenseDeposits (SEC-W12): oldest first; sender and memo are public chain data (memo as hex)."""
    status = request.query_params.get("status", "SUSPENSE")
    if status not in _SUSPENSE_STATUS:
        raise validation_failed([{"pointer": "#query/status", "code": "NOT_ALLOWED",
                                  "message": "SUSPENSE, RESOLVED or ALL"}])  # fmt: skip

    def page(tx: Tx, limit: int, after: list[str] | None, now: datetime) -> Any:
        _step_up(request, principal, now)
        return suspense.list_suspense(tx, status=status, limit=limit, after=after, sealer=_sealer(request))

    return await paged(request, principal, "staffListSuspenseDeposits", {"status": status}, page,
                       extra=frozenset({"status"}))  # fmt: skip


def _deposit_exists(request: Request, deposit_id: UUID) -> Any:
    def exists(tx: Tx) -> dict[str, Any]:
        suspense.staff_view(tx, deposit_id)
        return {}

    return read(request, exists)


@router.post("/staff/wallet/suspense-deposits/{deposit_id}/attribution")
async def staff_attribute_deposit(request: Request, deposit_id: UUID,
                                  principal: Principal = Depends(operator_writer)) -> Response:  # noqa: B008  # fmt: skip
    """staffAttributeDeposit (§11.1 ``SUSPENSE → CREDITED``, SEC-W12): after proof of control of the sender address;
    the member gets the signed deposit receipt (attribution ``STAFF``) and a notice. Audited
    ``STAFF_DEPOSIT_ATTRIBUTED`` with the reason, the proof and the mandatory case id."""
    await _deposit_exists(request, deposit_id)
    reject_unknown_query(request)
    raw = await read_json(request)
    body = validate(StaffAttributeDepositRequest, raw)

    def handler(tx: Tx) -> tuple[int, dict[str, Any]]:
        _action(tx, request, principal)
        done = suspense.attribute_tx(tx, deposit_id, user_id=body.user_id, staff_user_id=principal.user_id,
                                     reason=f"{body.reason}\nproof: {body.proof}"[:2000], case_id=body.case_id,
                                     receipts=_receipts(request))  # fmt: skip
        return 200, {"deposit": suspense.staff_view(tx, deposit_id, _sealer(request)),
                     "audit_event_id": _event_id(tx, done.audit_seq)}  # fmt: skip

    return await idempotent(request, principal, documented_params(handler), body=raw)


@router.post("/staff/wallet/suspense-deposits/{deposit_id}/return")
async def staff_return_deposit(request: Request, deposit_id: UUID,
                               principal: Principal = Depends(operator_writer)) -> Response:  # noqa: B008  # fmt: skip
    """staffReturnDeposit (§11.1 ``SUSPENSE → RETURNED``, SEC-W12): a gateway obligation paying ``amount − fee`` to
    the sender (``WITHDRAWAL_BELOW_FEE`` if nothing would remain; ``WITHDRAWALS_PAUSED`` while frozen). Audited
    ``STAFF_DEPOSIT_RETURNED`` with the reason and the mandatory case id; the deposit stays ``SUSPENSE`` until the
    return is final on chain."""
    await _deposit_exists(request, deposit_id)
    reject_unknown_query(request)
    raw = await read_json(request)
    body = validate(StaffReturnDepositRequest, raw)

    def handler(tx: Tx) -> tuple[int, dict[str, Any]]:
        _action(tx, request, principal)
        try:
            done = suspense.request_return_tx(tx, deposit_id, staff_user_id=principal.user_id, reason=body.reason,
                                              case_id=body.case_id)  # fmt: skip
        except InvalidState as exc:
            if exc.params.get("reason") == "NET_TOO_SMALL":
                raise WithdrawalBelowFee("the deposit cannot pay the network fee of a return") from None
            raise
        return 200, {"deposit": suspense.staff_view(tx, deposit_id, _sealer(request)),
                     "audit_event_id": _event_id(tx, done.audit_seq)}  # fmt: skip

    return await idempotent(request, principal, documented_params(handler), body=raw)
