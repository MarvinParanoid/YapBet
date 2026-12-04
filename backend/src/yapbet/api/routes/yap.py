"""Router: the member's YAP balance and transfers under /users/me/wallet (balance, history, deposit instructions and
code rotation, grant claim, addresses, withdrawals and their cancellation, account receipts) and ``getChainStatus``
(tag ``reserve``). OpenAPI tag ``wallet``; no backend module is named "wallet" (D16).
Owner: stream C (M1.5 integration contracts §2; M1.3: stream E).

Registered once in ``yapbet.api.routes.ROUTERS``; only stream C edits this module. Endpoints use the shared
dependencies of ``yapbet.api.auth`` and the helpers of ``yapbet.api.common``.

Every operation is user-scoped (auth §7.2 c24): the caller's own rows only (PRV-T5), never another member's;
unknown and foreign ids are the same ``404``. Money moves only through the M1.2 services, here in their
transaction-scoped variants (``transfers.withdrawals.service.*_tx``, contracts §9.1) so the effect commits with the
idempotency record. ``addWithdrawalAddress`` and ``createWithdrawal`` need a recent authentication (SEC-UP3),
checked inside the transaction after the replay check (ID-8): ``403 STEP_UP_REQUIRED`` applies nothing.
``quoteWithdrawal`` needs none; ``cancelWithdrawal`` and ``revokeWithdrawalAddress`` are protective and need none
(SEC-W1, T-SEC-48). The SEC-W8 security hold, suspension and the anomaly flag are enforced in the service
(``request_tx``, ``approve_tx``), not here.

M1.5: every wallet action counts against its limit of auth §6.2 (``platform.limits`` catalog, ``RATE_COUNTER`` first in
the transaction; a refusal applies nothing and consumes no idempotency key: ``429`` + ``Retry-After``); deposit codes
are sealed (``app.state.deposit_code_sealer``); withdrawal receipts are signed with the application log-signing key
inside the request, cancellation and revocation transactions; the review threshold is
``settings.withdrawal_review_yip`` (D51, defect D-8).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import Field, field_validator
from starlette.concurrency import run_in_threadpool
from starlette.responses import Response
from yapbet_canonical import parse_address

from yapbet.api import auth
from yapbet.api.common import (
    idempotent,
    log_signer,
    paged,
    read,
    read_json,
    reject_unknown_query,
    validate,
    write,
)
from yapbet.api.routes.auth import Body
from yapbet.audit import events as audit
from yapbet.communities import service as communities
from yapbet.config import Settings
from yapbet.db.tx import Tx
from yapbet.errors import (
    AddressAlreadyRegistered,
    AddressInvalid,
    DomainError,
    FeeChanged,
    InvalidState,
    WithdrawalLimitExceeded,
)
from yapbet.identity import yap
from yapbet.identity.sessions import Principal
from yapbet.ledger.contracts import CancelReason
from yapbet.platform import limits
from yapbet.platform.errors import ProblemError, validation_failed
from yapbet.transfers import notices
from yapbet.transfers.deposits.sealing import DepositCodeSealer
from yapbet.transfers.receipts import ReceiptIssuer
from yapbet.transfers.withdrawals import service as withdrawals
from yapbet.transfers.withdrawals import views

router = APIRouter(prefix="/api/v1")

MAX_ACTIVE_ADDRESSES = 5  # SEC-W1
YIP_RE = r"^[1-9][0-9]{0,18}$"
FEE_RE = r"^(0|[1-9][0-9]{0,18})$"
_HRP = "tyap"


def _consume(tx: Tx, request: Request, name: str, key: str) -> None:
    """Count one attempt against the named limit of auth §6.2 (``RATE_LIMITED`` rolls the transaction back)."""
    rate_limits: limits.RateLimits = request.app.state.rate_limits
    limits.consume(tx, [rate_limits.limit(name, key)])


def _settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def _receipts(request: Request) -> ReceiptIssuer | None:
    return ReceiptIssuer.from_settings(request.app.state.settings, request.app.state.log_signer)


def _sealer(request: Request) -> DepositCodeSealer | None:
    sealer: DepositCodeSealer | None = request.app.state.deposit_code_sealer
    return sealer


def _review_threshold(request: Request) -> int:
    return int(request.app.state.settings.withdrawal_review_yip)


async def limited(call: Awaitable[Response]) -> Response:
    """A read (``read``/``paged``) whose handler consumed a rate limit: ``RATE_LIMITED`` → ``429`` with
    ``Retry-After`` (SEC-RL1; the read helpers of ``api.common`` render only the body). Local adapter of stream C."""
    try:
        return await call
    except limits.RateLimited as exc:
        raise ProblemError(429, "RATE_LIMITED", "Too many requests.", params={"retry_after_seconds": exc.retry_after},
                           headers={"Retry-After": str(exc.retry_after)}) from None  # fmt: skip


# ProblemParams of the OpenAPI document (additionalProperties: false): service errors may carry internal params
# (``status``, ``why``, internal reasons) that the API must not leak; only documented ones pass (local adapter).
_PARAM_KEYS = frozenset({"available", "reason", "flag", "cause", "operation", "retry_after_seconds", "phase", "fee",
                         "current_fee", "daily_limit", "remaining"})  # fmt: skip
_REASONS = frozenset({"MALFORMED", "BAD_CHECKSUM", "WRONG_NETWORK", "RESERVE_ADDRESS", "REVOKED", "NOT_ELIGIBLE",
                      "ALREADY_CREDITED", "BUDGET_EXHAUSTED", "DAILY_CAP", "INVITER_CAP", "PAUSED", "NOT_YET_ELIGIBLE",
                      "COMMUNITY_TOO_NEW", "RECONCILIATION_FAILED", "OPERATOR_PAUSE", "SIGNING_HALTED",
                      "LEDGER_CHECK_FAILED", "ISSUANCE_CAP_EXCEEDED"})  # fmt: skip


def documented_params[T](fn: Callable[[Tx], T]) -> Callable[[Tx], T]:
    """Wrap a handler so a ``DomainError`` leaves with the documented ``params`` only (the detail is kept)."""

    def run(tx: Tx) -> T:
        try:
            return fn(tx)
        except DomainError as exc:
            params = {k: v for k, v in exc.params.items() if k in _PARAM_KEYS}
            if params.get("reason") not in _REASONS:
                params.pop("reason", None)
            exc.params = params
            raise

    return run


def _err(pointer: str, code: str, message: str) -> dict[str, str]:
    return {"pointer": pointer, "code": code, "message": message}


def _yip(raw: str, pointer: str) -> int:
    value = int(raw)
    if value > withdrawals.BIGINT_MAX:
        raise validation_failed([_err(pointer, "OUT_OF_RANGE", "at most 2^63 − 1 yip")])
    return value


class AddWithdrawalAddressRequest(Body):
    address: str = Field(min_length=1, max_length=90)
    label: str = Field(default="", max_length=40)

    @field_validator("label")
    @classmethod
    def _label(cls, value: str) -> str:
        from yapbet.api.routes.auth import clean_text  # noqa: PLC0415 - same rule as every text field

        return clean_text(value)


class CreateWithdrawalRequest(Body):
    address_id: UUID
    amount: str = Field(pattern=YIP_RE)
    fee: str = Field(pattern=FEE_RE)

    @field_validator("address_id", mode="before")
    @classmethod
    def _uuid(cls, value: Any) -> Any:
        if isinstance(value, str):
            return UUID(value)  # strict mode accepts only UUID instances; the JSON carries a string
        return value


def canonical_address(raw: str) -> str:
    """SEC-W11: trimmed, upper case accepted and canonicalised; Bech32m with the network HRP, version 0, 32 bytes."""
    text = raw.strip()
    lowered = text.lower()
    if text != lowered and text != text.upper():
        raise AddressInvalid("mixed case is not a valid address", params={"reason": "MALFORMED"})
    pos = lowered.rfind("1")
    if pos < 1 or any(c not in "qpzry9x8gf2tvdw0s3jn54khce6mua7l" for c in lowered[pos + 1 :]):
        raise AddressInvalid("not a Bech32m address", params={"reason": "MALFORMED"})
    if lowered[:pos] != _HRP:
        raise AddressInvalid("another network's address", params={"reason": "WRONG_NETWORK"})
    if parse_address(lowered, _HRP) is None:
        reason = "MALFORMED" if len(lowered) != 64 else "BAD_CHECKSUM"
        raise AddressInvalid("the address is not valid", params={"reason": reason})
    return lowered


# --- balance, history, deposits, grant ------------------------------------------------------------------------------


@router.get("/users/me/wallet")
async def get_yap_balance(request: Request, principal: Principal = Depends(auth.member_reader)) -> Response:  # noqa: B008
    """getYapBalance (REQ-W1): one balance per user, with the welcome-grant status."""
    reject_unknown_query(request)
    auth.require_active_account(principal)

    def handler(tx: Tx) -> dict[str, Any]:
        _consume(tx, request, "wallet_read.user_minute", f"wallet_read:user:{principal.user_id}")
        return {
            "balance": yap.balance(tx, principal.user_id),
            "welcome_grant": communities.grant_status(tx, principal.user_id, k_member=_settings(request).member_id_key),
            "as_of": views.ts(tx.now()),
            "chain_delayed": yap.chain_delayed(tx),
        }

    return await limited(read(request, handler))


@router.get("/users/me/wallet/history")
async def list_yap_history(request: Request, principal: Principal = Depends(auth.member_reader)) -> Response:  # noqa: B008
    """listYapHistory: the caller's postings, newest first."""
    auth.require_active_account(principal)
    return await limited(paged(
        request, principal, "listYapHistory", {},
        lambda tx, limit, after, _now: yap.history(tx, principal.user_id, limit=limit, after=after),
        before=lambda tx: _consume(tx, request, "wallet_read.user_minute", f"wallet_read:user:{principal.user_id}"),
    ))  # fmt: skip


@router.get("/users/me/wallet/deposit-instructions")
async def get_deposit_instructions(request: Request,
                                   principal: Principal = Depends(auth.member_reader)) -> Response:  # noqa: B008  # fmt: skip
    """getDepositInstructions (REQ-W2): the deposit code is created on first use; shown only to its owner."""
    reject_unknown_query(request)
    auth.require_active_account(principal)

    def handler(tx: Tx) -> dict[str, Any]:
        communities.require_not_closing(tx, principal.user_id)
        return yap.deposit_instructions(tx, principal.user_id, sealer=_sealer(request))

    return await read(request, handler)


@router.post("/users/me/wallet/deposit-code/rotation")
async def rotate_deposit_code(request: Request, principal: Principal = Depends(auth.member_writer)) -> Response:  # noqa: B008
    """rotateDepositCode (DEP-5, SEC-DC4): a new sealed code at once; the previous one is still attributed to the
    caller for 30 days. 3/day per user; audited ``DEPOSIT_CODE_ROTATED`` (code ids only, never a code)."""
    reject_unknown_query(request)

    def handler(tx: Tx) -> tuple[int, dict[str, Any]]:
        auth.require_active_account(principal)
        _consume(tx, request, "deposit_code_rotate.user_day", f"deposit_code_rotate:user:{principal.user_id}")
        communities.require_not_closing(tx, principal.user_id)
        data = yap.rotate_deposit_code(tx, principal.user_id, sealer=_sealer(request))
        audit.append(tx, actor_kind="USER", actor_id=principal.user_id, action="DEPOSIT_CODE_ROTATED",
                     target_type="user", target_id=principal.user_id)  # fmt: skip
        return 201, data

    return await idempotent(request, principal, documented_params(handler))


@router.post("/users/me/wallet/welcome-grant/claim")
async def claim_welcome_grant(request: Request, principal: Principal = Depends(auth.member_writer)) -> Response:  # noqa: B008
    """claimWelcomeGrant (D56): credits a grant refused for a temporary reason once the reason cleared; the e-mail
    exclusion (SEC-GR1), the signed grant receipt, the ``grant_credited`` notice and ``WELCOME_GRANT_CREDITED`` run
    in the crediting transaction (M1.5 integration CR-B2)."""
    reject_unknown_query(request)
    settings = _settings(request)
    ctx = communities.LogContext(log_signer(request), settings.member_id_key, settings.operator_id,
                                 request.app.state.rate_limits)  # fmt: skip

    def handler(tx: Tx) -> tuple[int, dict[str, Any]]:
        auth.require_active_account(principal)
        _consume(tx, request, "grant_claim.user_day", f"grant_claim:user:{principal.user_id}")
        return 201, communities.claim_grant(tx, user_id=principal.user_id, ctx=ctx)

    return await idempotent(request, principal, documented_params(handler))


# --- withdrawal addresses -------------------------------------------------------------------------------------------


@router.get("/users/me/wallet/addresses")
async def list_withdrawal_addresses(request: Request,
                                    principal: Principal = Depends(auth.member_reader)) -> Response:  # noqa: B008  # fmt: skip
    """listWithdrawalAddresses: active first, then revoked, newest first."""
    auth.require_active_account(principal)
    return await paged(request, principal, "listWithdrawalAddresses", {},
                       lambda tx, limit, after, now: views.list_addresses(tx, principal.user_id, limit=limit,
                                                                           after=after, now=now))  # fmt: skip


@router.post("/users/me/wallet/addresses")
async def add_withdrawal_address(request: Request, principal: Principal = Depends(auth.member_writer)) -> Response:  # noqa: B008
    """addWithdrawalAddress (SEC-W1, SEC-W11): step-up; ≤ 5 active; ``UNVERIFIED`` with a 24 h cooling-off."""
    reject_unknown_query(request)
    raw = await read_json(request)
    body = validate(AddWithdrawalAddressRequest, raw)

    def handler(tx: Tx) -> tuple[int, dict[str, Any]]:
        now = tx.now()
        auth.require_step_up(principal, now)
        auth.require_active_account(principal)
        if views.active_address_count(tx, principal.user_id) >= MAX_ACTIVE_ADDRESSES:
            raise validation_failed([_err("/address", "TOO_MANY", "at most 5 active withdrawal addresses")])
        _consume(tx, request, "withdrawal_address_add.user_day", f"withdrawal_address_add:user:{principal.user_id}")
        address = canonical_address(body.address)
        aid, created = withdrawals.register_address_tx(tx, user_id=principal.user_id, address=address,
                                                       label=body.label or None)  # fmt: skip
        if not created:
            raise AddressAlreadyRegistered("this address is already registered")
        audit.append(tx, actor_kind="USER", actor_id=principal.user_id, action="WITHDRAWAL_ADDRESS_ADDED",
                     target_type="withdrawal_address", target_id=aid)  # fmt: skip
        notices.notify(tx, principal.user_id, "wallet_address_added",
                       {"address_id": str(aid), "address_short": notices.short_address(address)},
                       dedupe_key=f"address:{aid}:added")  # fmt: skip
        return 201, views.address_view(views.address_of(tx, principal.user_id, aid), now)

    return await idempotent(request, principal, documented_params(handler), body=raw)


@router.delete("/users/me/wallet/addresses/{address_id}")
async def revoke_withdrawal_address(request: Request, address_id: UUID,
                                    principal: Principal = Depends(auth.member_writer)) -> Response:  # noqa: B008  # fmt: skip
    """revokeWithdrawalAddress (SEC-W5): protective, no step-up; ``204``; revoking twice is a no-op. The member's
    withdrawals to the address that are not terminal are cancelled right after the commit, one transaction each
    (``REQUESTED``/``COOLING_OFF``/unsigned ``APPROVED`` → ``REJECTED`` and released; a signed one →
    ``CANCEL_PENDING_PROOF``); none of them can be approved meanwhile, and the worker completes the cancellation after
    a crash. ``Idempotency-Key`` is optional (a key is honoured if sent)."""
    reject_unknown_query(request)
    found: list[UUID] = []

    def handler(tx: Tx) -> tuple[int, dict[str, Any]]:
        views.address_of(tx, principal.user_id, address_id)  # 404 precedes 429 (api.md §3.2)
        auth.require_active_account(principal)
        _consume(tx, request, "wallet_protective.user_day", f"wallet_protective:user:{principal.user_id}")
        revocation = withdrawals.revoke_address_tx(tx, user_id=principal.user_id, address_id=address_id)
        found.extend(revocation.open_withdrawals)
        return 204, {}

    replayed = False
    if request.headers.get("idempotency-key") is None:
        await write(request, documented_params(handler))
    else:
        replayed = (await idempotent(request, principal, documented_params(handler))).headers.get(
            "Idempotent-Replayed"
        ) == "true"
    open_ids = found
    if replayed:  # the original request's follow-up may have been interrupted: complete it now
        open_ids = await run_in_threadpool(_open_to, request, address_id)
    await run_in_threadpool(
        withdrawals.cancel_for_revoked, request.app.state.pool, open_ids, actor_user_id=principal.user_id,
        receipts=_receipts(request), strict=not request.app.state.settings.is_production,
    )  # fmt: skip
    return Response(status_code=204, headers={"Idempotent-Replayed": "true"} if replayed else None)


def _open_to(request: Request, address_id: UUID) -> list[UUID]:
    with request.app.state.pool.connection() as conn:
        return withdrawals.open_withdrawals(conn, address_id)


# --- withdrawals ----------------------------------------------------------------------------------------------------


def _quote_params(request: Request) -> tuple[UUID, int]:
    reject_unknown_query(request, frozenset({"address_id", "amount"}))
    errors = []
    raw_id, raw_amount = request.query_params.get("address_id"), request.query_params.get("amount")
    address_id: UUID | None = None
    if raw_id is None:
        errors.append(_err("#query/address_id", "REQUIRED", "required"))
    else:
        try:
            address_id = UUID(raw_id)
        except ValueError:
            errors.append(_err("#query/address_id", "INVALID_FORMAT", "a UUID"))
    amount = 0
    if raw_amount is None:
        errors.append(_err("#query/amount", "REQUIRED", "required"))
    elif not raw_amount.isdigit() or raw_amount.startswith("0") or len(raw_amount) > 19:
        errors.append(_err("#query/amount", "INVALID_FORMAT", "a positive yip amount"))
    else:
        amount = int(raw_amount)
        if amount > withdrawals.BIGINT_MAX:
            errors.append(_err("#query/amount", "OUT_OF_RANGE", "at most 2^63 − 1 yip"))
    if errors:
        raise validation_failed(errors)
    assert address_id is not None
    return address_id, amount


@router.get("/users/me/wallet/withdrawal-quote")
async def quote_withdrawal(request: Request, principal: Principal = Depends(auth.member_reader)) -> Response:  # noqa: B008
    """quoteWithdrawal: a fee preview from the own-node facts (contracts §9.4); never ``CHAIN_UNAVAILABLE``."""
    address_id, amount = _quote_params(request)
    auth.require_active_account(principal)

    def handler(tx: Tx) -> dict[str, Any]:
        views.address_of(tx, principal.user_id, address_id)  # 404 precedes 429 (api.md §3.2)
        _consume(tx, request, "withdrawal_quote.user_hour", f"withdrawal_quote:user:{principal.user_id}")
        return views.quote(tx, user_id=principal.user_id, address_id=address_id, gross=amount, now=tx.now(),
                           threshold=_review_threshold(request))  # fmt: skip

    return await limited(read(request, handler))


@router.get("/users/me/wallet/withdrawals")
async def list_withdrawals(request: Request, principal: Principal = Depends(auth.member_reader)) -> Response:  # noqa: B008
    """listWithdrawals: newest first."""
    auth.require_active_account(principal)
    return await paged(
        request, principal, "listWithdrawals", {},
        lambda tx, limit, after, _now: views.list_own(tx, principal.user_id, limit=limit, after=after),
    )  # fmt: skip


@router.post("/users/me/wallet/withdrawals")
async def create_withdrawal(request: Request, principal: Principal = Depends(auth.member_writer)) -> Response:  # noqa: B008
    """createWithdrawal (WD-1…WD-5, SEC-W2): step-up, fee echo (OC-8), 24 h limit, cooling-off for an unverified
    address, staff review per SEC-W7; the gross amount moves member → pending in the request transaction."""
    reject_unknown_query(request)
    raw = await read_json(request)
    body = validate(CreateWithdrawalRequest, raw)
    gross, echoed = _yip(body.amount, "/amount"), _yip(body.fee, "/fee")

    def handler(tx: Tx) -> tuple[int, dict[str, Any]]:
        now = tx.now()
        auth.require_step_up(principal, now)
        auth.require_active_account(principal)
        addr = views.address_of(tx, principal.user_id, body.address_id)  # 404 precedes 429 (api.md §3.2)
        _consume(tx, request, "withdrawal_request.user_day", f"withdrawal_request:user:{principal.user_id}")
        if addr[3] == "REVOKED":
            raise InvalidState("the address is revoked")
        exists = views.address_exists_on_chain(tx, addr[1])
        current = withdrawals.quote_fee(tx, address_exists=exists)
        if echoed != current:
            raise FeeChanged("the network fee changed", params={"current_fee": str(current)})
        reasons = views.review_reasons(tx, user_id=principal.user_id, gross=gross, address=addr, at=now,
                                       threshold=_review_threshold(request))  # fmt: skip
        used = views.withdrawn_24h(tx, principal.user_id)  # before the request row exists (limit params)
        try:
            w = withdrawals.request_tx(tx, user_id=principal.user_id, address_id=body.address_id, gross=gross,
                                       address_exists=exists, echoed_fee=echoed, review_required=bool(reasons),
                                       receipts=_receipts(request))  # fmt: skip
        except WithdrawalLimitExceeded:
            raise views.limit_error(tx, principal.user_id, used=used) from None
        except FeeChanged:
            raise FeeChanged("the network fee changed", params={"current_fee": str(current)}) from None
        except AddressInvalid:  # revoked by a revocation that committed while this request waited for the row
            raise InvalidState("the address is revoked") from None
        return 201, views.withdrawal_view(tx, w, frozen=views.withdrawals_frozen(tx))

    return await idempotent(request, principal, documented_params(handler), body=raw)


@router.get("/users/me/wallet/withdrawals/{withdrawal_id}")
async def get_withdrawal(request: Request, withdrawal_id: UUID,
                         principal: Principal = Depends(auth.member_reader)) -> Response:  # noqa: B008  # fmt: skip
    """getWithdrawal: the caller's own withdrawal (``404`` for any other id)."""

    def handler(tx: Tx) -> dict[str, Any]:
        w = views.own(tx, principal.user_id, withdrawal_id)
        reject_unknown_query(request)
        auth.require_active_account(principal)
        return views.withdrawal_view(tx, w, frozen=views.withdrawals_frozen(tx))

    return await read(request, handler)


@router.post("/users/me/wallet/withdrawals/{withdrawal_id}/cancellation")
async def cancel_withdrawal(request: Request, withdrawal_id: UUID,
                            principal: Principal = Depends(auth.member_writer)) -> Response:  # noqa: B008  # fmt: skip
    """cancelWithdrawal (WD-4): protective, no step-up. ``200`` ``REJECTED`` (released) when nothing capable of
    execution was signed; ``202`` ``CANCEL_PENDING_PROOF`` otherwise (funds stay locked until the proof or the
    execution; repeatable); ``409 WITHDRAWAL_ALREADY_FINAL`` after execution, ``409 INVALID_STATE`` when rejected."""
    reject_unknown_query(request)

    def handler(tx: Tx) -> tuple[int, dict[str, Any]]:
        views.own(tx, principal.user_id, withdrawal_id)  # 404 for another member's id
        auth.require_active_account(principal)
        _consume(tx, request, "wallet_protective.user_day", f"wallet_protective:user:{principal.user_id}")
        result = withdrawals.cancel_tx(tx, withdrawal_id, reason=CancelReason.MEMBER_CANCELLED,
                                       actor_user_id=principal.user_id, receipts=_receipts(request))  # fmt: skip
        view = views.withdrawal_view(tx, result.withdrawal, frozen=views.withdrawals_frozen(tx))
        return (200 if result.released else 202), view

    return await idempotent(request, principal, documented_params(handler))


# --- account receipts and chain status ------------------------------------------------------------------------------

_RECEIPT_TYPES = frozenset({"DEPOSIT", "GRANT", "WITHDRAWAL"})


@router.get("/users/me/wallet/receipts")
async def list_my_account_receipts(request: Request,
                                   principal: Principal = Depends(auth.member_reader)) -> Response:  # noqa: B008  # fmt: skip
    """listMyAccountReceipts (canonical formats §5.11): the caller's signed receipts only, newest first."""
    auth.require_active_account(principal)
    kind = request.query_params.get("type")
    if kind is not None and kind not in _RECEIPT_TYPES:
        raise validation_failed([_err("#query/type", "NOT_ALLOWED", "DEPOSIT, GRANT or WITHDRAWAL")])
    return await limited(paged(
        request, principal, "listMyAccountReceipts", {"type": kind},
        lambda tx, limit, after, _now: yap.receipts(tx, principal.user_id, kind=kind, limit=limit, after=after),
        extra=frozenset({"type"}),
        before=lambda tx: _consume(tx, request, "wallet_read.user_minute", f"wallet_read:user:{principal.user_id}"),
    ))  # fmt: skip


@router.get("/chain/status")
async def get_chain_status(request: Request, principal: Principal = Depends(auth.any_reader)) -> Response:  # noqa: B008
    """getChainStatus (REQ-N11, REQ-N12): the own node's view, the stall flag and whether withdrawals are paused.
    Members and staff (auth §7.2 row 57)."""
    reject_unknown_query(request)
    auth.require_active_account(principal)

    def handler(tx: Tx) -> dict[str, Any]:
        _consume(tx, request, "wallet_read.user_minute", f"wallet_read:user:{principal.user_id}")
        return yap.chain_status(tx)

    return await limited(read(request, handler))
