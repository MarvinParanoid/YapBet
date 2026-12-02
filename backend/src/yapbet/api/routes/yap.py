"""Router: the member's YAP balance and transfers under /users/me/wallet (balance, history, deposit instructions,
grant claim, addresses, withdrawals). OpenAPI tag ``wallet``; no backend module is named "wallet" (D16).
Owner: stream E (M1.3 integration contracts §2, §3).

Registered once in ``yapbet.api.routes.ROUTERS``; only stream E edits this module. Endpoints use the shared
dependencies of ``yapbet.api.auth`` and the helpers of ``yapbet.api.common``.

Every operation is user-scoped (auth §7.2 c24): the caller's own rows only (PRV-T5), never another member's;
unknown and foreign ids are the same ``404``. Money moves only through the M1.2 services, here in their
transaction-scoped variants (``transfers.withdrawals.service.*_tx``, contracts §9.1) so the effect commits with the
idempotency record. ``addWithdrawalAddress`` and ``createWithdrawal`` need a recent authentication (SEC-UP3),
checked inside the transaction after the replay check (ID-8): ``403 STEP_UP_REQUIRED`` applies nothing.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import Field, field_validator
from starlette.responses import Response
from yapbet_canonical import parse_address

from yapbet.api import auth
from yapbet.api.common import idempotent, paged, read, read_json, reject_unknown_query, validate
from yapbet.api.routes.auth import Body
from yapbet.communities import service as communities
from yapbet.db.tx import Tx
from yapbet.errors import AddressAlreadyRegistered, AddressInvalid, FeeChanged, InvalidState, WithdrawalLimitExceeded
from yapbet.identity import yap
from yapbet.identity.sessions import Principal
from yapbet.platform.errors import validation_failed
from yapbet.transfers.withdrawals import service as withdrawals
from yapbet.transfers.withdrawals import views

router = APIRouter(prefix="/api/v1")

MAX_ACTIVE_ADDRESSES = 5  # SEC-W1
YIP_RE = r"^[1-9][0-9]{0,18}$"
FEE_RE = r"^(0|[1-9][0-9]{0,18})$"
_HRP = "tyap"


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
        return {
            "balance": yap.balance(tx, principal.user_id),
            "welcome_grant": communities.grant_status(tx, principal.user_id),
            "as_of": views.ts(tx.now()),
            "chain_delayed": yap.chain_delayed(tx),
        }

    return await read(request, handler)


@router.get("/users/me/wallet/history")
async def list_yap_history(request: Request, principal: Principal = Depends(auth.member_reader)) -> Response:  # noqa: B008
    """listYapHistory: the caller's postings, newest first."""
    auth.require_active_account(principal)
    return await paged(
        request, principal, "listYapHistory", {},
        lambda tx, limit, after, _now: yap.history(tx, principal.user_id, limit=limit, after=after),
    )  # fmt: skip


@router.get("/users/me/wallet/deposit-instructions")
async def get_deposit_instructions(request: Request,
                                   principal: Principal = Depends(auth.member_reader)) -> Response:  # noqa: B008  # fmt: skip
    """getDepositInstructions (REQ-W2): the deposit code is created on first use; shown only to its owner."""
    reject_unknown_query(request)
    auth.require_active_account(principal)

    def handler(tx: Tx) -> dict[str, Any]:
        communities.require_not_closing(tx, principal.user_id)
        return yap.deposit_instructions(tx, principal.user_id)

    return await read(request, handler)


@router.post("/users/me/wallet/welcome-grant/claim")
async def claim_welcome_grant(request: Request, principal: Principal = Depends(auth.member_writer)) -> Response:  # noqa: B008
    """claimWelcomeGrant (D56): credits a grant refused for a temporary reason once the reason cleared."""
    reject_unknown_query(request)

    def handler(tx: Tx) -> tuple[int, dict[str, Any]]:
        auth.require_active_account(principal)
        return 201, communities.claim_grant(tx, user_id=principal.user_id)

    return await idempotent(request, principal, handler)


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
        address = canonical_address(body.address)
        if views.active_address_count(tx, principal.user_id) >= MAX_ACTIVE_ADDRESSES:
            raise validation_failed([_err("/address", "TOO_MANY", "at most 5 active withdrawal addresses")])
        aid, created = withdrawals.register_address_tx(tx, user_id=principal.user_id, address=address,
                                                       label=body.label or None)  # fmt: skip
        if not created:
            raise AddressAlreadyRegistered("this address is already registered")
        return 201, views.address_view(views.address_of(tx, principal.user_id, aid), now)

    return await idempotent(request, principal, handler, body=raw)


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
        return views.quote(tx, user_id=principal.user_id, address_id=address_id, gross=amount, now=tx.now())

    return await read(request, handler)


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
        addr = views.address_of(tx, principal.user_id, body.address_id)
        if addr[3] == "REVOKED":
            raise InvalidState("the address is revoked")
        exists = views.address_exists_on_chain(tx, addr[1])
        current = withdrawals.quote_fee(tx, address_exists=exists)
        if echoed != current:
            raise FeeChanged("the network fee changed", params={"current_fee": str(current)})
        reasons = views.review_reasons(tx, user_id=principal.user_id, gross=gross, address=addr, at=now)
        used = views.withdrawn_24h(tx, principal.user_id)  # before the request row exists (limit params)
        try:
            w = withdrawals.request_tx(tx, user_id=principal.user_id, address_id=body.address_id, gross=gross,
                                       address_exists=exists, echoed_fee=echoed,
                                       review_required=bool(reasons))  # fmt: skip
        except WithdrawalLimitExceeded:
            raise views.limit_error(tx, principal.user_id, used=used) from None
        except FeeChanged:
            raise FeeChanged("the network fee changed", params={"current_fee": str(current)}) from None
        return 201, views.withdrawal_view(tx, w, frozen=views.withdrawals_frozen(tx))

    return await idempotent(request, principal, handler, body=raw)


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
