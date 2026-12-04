"""Mode gating of operations (docs/spec/standalone-contract.md §7): ``404 NOT_FOUND`` with
``params.reason = NOT_AVAILABLE_IN_MODE`` for an operation whose capability the deployment's mode does not provide.

One application-level dependency (:func:`mode_gate`) looks the matched route up in :data:`GATED` and only then reads the
mode row, so ungated operations pay nothing. The gate runs before any chain table is read: the answer does not depend on
what the database holds. :data:`GATED` is the runtime side of the ``x-capability`` annotations of the OpenAPI document
(``tests/standalone/test_standalone_api.py`` compares them).
"""

from __future__ import annotations

from fastapi import Request

from yapbet.db import deployment
from yapbet.db.deployment import Capability
from yapbet.platform.errors import ProblemError

PREFIX = "/api/v1"

# (method, route path) -> capability. Keep in step with ``x-capability`` in docs/spec/openapi/yapbet-api.yaml.
GATED: dict[tuple[str, str], Capability] = {
    ("GET", "/users/me/wallet/deposit-instructions"): Capability.DEPOSITS,  # getDepositInstructions
    ("POST", "/users/me/wallet/deposit-code/rotation"): Capability.DEPOSITS,  # rotateDepositCode
    ("GET", "/staff/wallet/suspense-deposits"): Capability.DEPOSITS,  # staffListSuspenseDeposits
    ("POST", "/staff/wallet/suspense-deposits/{deposit_id}/attribution"): Capability.DEPOSITS,  # staffAttributeDeposit
    ("POST", "/staff/wallet/suspense-deposits/{deposit_id}/return"): Capability.DEPOSITS,  # staffReturnDeposit
    ("GET", "/users/me/wallet/addresses"): Capability.WITHDRAWALS,  # listWithdrawalAddresses
    ("POST", "/users/me/wallet/addresses"): Capability.WITHDRAWALS,  # addWithdrawalAddress
    ("DELETE", "/users/me/wallet/addresses/{address_id}"): Capability.WITHDRAWALS,  # revokeWithdrawalAddress
    ("GET", "/users/me/wallet/withdrawal-quote"): Capability.WITHDRAWALS,  # quoteWithdrawal
    ("GET", "/users/me/wallet/withdrawals"): Capability.WITHDRAWALS,  # listWithdrawals
    ("POST", "/users/me/wallet/withdrawals"): Capability.WITHDRAWALS,  # createWithdrawal
    ("GET", "/users/me/wallet/withdrawals/{withdrawal_id}"): Capability.WITHDRAWALS,  # getWithdrawal
    ("POST", "/users/me/wallet/withdrawals/{withdrawal_id}/cancellation"): Capability.WITHDRAWALS,  # cancelWithdrawal
    ("GET", "/staff/wallet/withdrawal-reviews"): Capability.WITHDRAWALS,  # staffListWithdrawalReviews
    ("POST", "/staff/wallet/withdrawals/{withdrawal_id}/approval"): Capability.WITHDRAWALS,  # staffApproveWithdrawal
    ("POST", "/staff/wallet/withdrawals/{withdrawal_id}/rejection"): Capability.WITHDRAWALS,  # staffRejectWithdrawal
    ("GET", "/chain/status"): Capability.CHAIN_STATUS,  # getChainStatus
    ("GET", "/staff/wallet/reconciliation"): Capability.RESERVE_RECONCILIATION,  # staffGetReconciliation
    ("GET", "/staff/wallet/economy"): Capability.ISSUANCE,  # staffGetEconomy
    ("POST", "/staff/wallet/grant-budget/issuance"): Capability.ISSUANCE,  # staffIssueInternalCurrency
}


def capability_of(method: str, path: str) -> Capability | None:
    """The capability the route ``path`` (a template, with or without the ``/api/v1`` prefix) needs, if gated."""
    bare = path[len(PREFIX) :] if path.startswith(PREFIX) else path
    return GATED.get((method.upper(), bare))


def mode_gate(request: Request) -> None:
    """Application dependency: refuse a gated operation the deployment's mode does not provide."""
    route = request.scope.get("route")
    path = getattr(route, "path", None)
    if path is None:
        return
    capability = capability_of(request.method, path)
    if capability is None:
        return
    pool = request.app.state.pool
    if pool is None:
        raise ProblemError(503, "SERVICE_UNAVAILABLE", "Service unavailable; nothing was committed.")
    with pool.connection(timeout=5.0) as conn:
        record = deployment.read(conn)
        conn.rollback()
    if record is None:  # fail closed: an uninitialised deployment serves no gated operation
        raise ProblemError(503, "SERVICE_UNAVAILABLE", "The deployment has no mode yet.")
    if deployment.CAPABILITY_MODE[capability] is not record.mode:
        raise ProblemError(
            404,
            "NOT_FOUND",
            f"{capability.value} is not available in a {record.mode.value} deployment.",
            params={"reason": "NOT_AVAILABLE_IN_MODE", "mode": record.mode.value, "capability": capability.value},
        )
