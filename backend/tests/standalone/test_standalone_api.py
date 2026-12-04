"""The Standalone API contract (docs/spec/standalone-contract.md §5–§9) on a real PostgreSQL 18: ``getCapabilities`` in both
modes, ``NOT_AVAILABLE_IN_MODE`` for every operation annotated ``x-capability`` (and nothing else), the mode-neutral
balance, history and receipts, the welcome grant without an account receipt, ``staffGetEconomy`` and
``staffIssueInternalCurrency``, the freeze wording. Every response is also validated against the OpenAPI document by the
suite-wide contract check (``tests/support/contract.py``)."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import yaml

from tests.identity.flows import *  # noqa: F403 - the BACKED ``world`` fixture, for the side-by-side checks
from tests.identity.flows import Member, World, problem
from tests.standalone.conftest import CAP, YAP
from tests.support.testdb import TestDatabase
from tests.transfers import c_support as c
from yapbet.api.app import create_app
from yapbet.api.gating import GATED, capability_of
from yapbet.config import load_settings
from yapbet.db.deployment import CAPABILITY_MODE, Capability
from yapbet.db.tx import transaction
from yapbet.freeze import flags as freeze
from yapbet.ledger import issuance

pytestmark = pytest.mark.db

SPEC = Path(__file__).resolve().parents[3] / "docs" / "spec" / "openapi" / "yapbet-api.yaml"
S = "/api/v1/staff/wallet"
REASON = "alpha issuance for the welcome grants (test)"


def _issue(world: World, amount: int) -> None:
    with transaction(world.pool, strict_lock_order=True) as tx:
        issuance.issue_internal_currency(tx, amount=amount, actor_user_id=world.operator, reason=REASON)


def _operator(world: World) -> Member:
    return c.staff_member(world)


# --- getCapabilities -------------------------------------------------------------------------------------------------

STANDALONE_FLAGS = {"deposits": False, "withdrawals": False, "chain_status": False, "reserve_reports": False,
                    "welcome_grants": True, "account_receipts": False, "community_log": True, "anchoring": False}  # fmt: skip
BACKED_FLAGS = {
    **STANDALONE_FLAGS,
    "deposits": True,
    "withdrawals": True,
    "chain_status": True,
    "account_receipts": True,
}


def test_capabilities_of_a_standalone_deployment(swd: World) -> None:
    r = swd.client().get("/api/v1/capabilities")  # public: no session
    assert r.status_code == 200, r.text
    assert r.headers["Cache-Control"] == "public, max-age=300"
    data = r.json()["data"]
    assert data["mode"] == "STANDALONE" and data["capabilities"] == STANDALONE_FLAGS
    assert data["economy"]["backed"] is False and data["economy"]["external_value"] is False
    assert data["economy"]["issuance_bounded"] is True
    assert data["economy"]["currency"] == {"code": "yip", "decimals": 6, "display_name": "YAP", "symbol": "YAP"}
    assert data["verification"] == {"log_signing": True, "anchored": False}
    assert data["economy"]["id"] == swd.scalar("SELECT economy_id::text FROM deployment_mode_event")
    assert set(r.json()) == {"data", "server_time"}


def test_the_public_document_never_contains_an_issuance_number(swd: World) -> None:
    _issue(swd, 123 * YAP)
    doc = swd.client().get("/api/v1/capabilities").json()["data"]

    def keys(node: Any) -> set[str]:
        if isinstance(node, dict):
            return set(node) | {k for v in node.values() for k in keys(v)}
        return set()

    assert keys(doc).isdisjoint({"cap", "issuance_cap", "issued_total", "remaining_cap", "balance", "total"})
    text = str(doc)
    assert str(CAP) not in text and str(123 * YAP) not in text


def test_capabilities_of_a_backed_deployment(world: World) -> None:
    data = world.client().get("/api/v1/capabilities").json()["data"]
    assert data["mode"] == "YAPCHAIN_BACKED" and data["capabilities"] == BACKED_FLAGS
    assert data["economy"]["backed"] is True and data["economy"]["external_value"] is True
    assert data["economy"]["issuance_bounded"] is False
    assert data["economy"]["currency"]["display_name"] == "YAP"


def test_capabilities_without_a_mode_is_unavailable(cluster: Any, empty_db: TestDatabase) -> None:
    from fastapi.testclient import TestClient  # noqa: PLC0415

    from yapbet.db.pool import open_pool  # noqa: PLC0415

    cluster.bootstrap(empty_db.name)
    cluster.migrate(empty_db.name)
    pool = open_pool(empty_db.target("app"), max_size=2, wait=True)
    try:
        app = create_app(load_settings(empty_db.env()), pool=pool)
        r = TestClient(app).get("/api/v1/capabilities")
        assert r.status_code == 503 and r.json()["code"] == "SERVICE_UNAVAILABLE"
        ready = TestClient(app).get("/readyz")  # fail closed: no mode, not ready
        assert ready.status_code == 503 and "mode" in ready.json()["failed"]
        assert ready.json()["info"]["mode"] == "missing"
    finally:
        pool.close()


def test_readiness_reports_the_mode(swd: World) -> None:
    body = swd.client().get("/readyz").json()
    assert body["checks"]["mode"]["ok"] is True and body["info"]["mode"] == "STANDALONE"


# --- NOT_AVAILABLE_IN_MODE -------------------------------------------------------------------------------------------


def test_the_gating_table_equals_the_openapi_annotations() -> None:
    doc = yaml.safe_load(SPEC.read_text(encoding="utf-8"))
    annotated: dict[tuple[str, str], str] = {}
    for path, item in doc["paths"].items():
        for method, op in item.items():
            if isinstance(op, dict) and "x-capability" in op:
                annotated[(method.upper(), path)] = op["x-capability"]
    assert annotated == {key: cap.value for key, cap in GATED.items()}
    assert {Capability(v) for v in annotated.values()} == set(CAPABILITY_MODE) - {
        Capability.RESERVE_REPORTS
    }  # reports: not mounted
    assert capability_of("GET", "/api/v1/chain/status") is Capability.CHAIN_STATUS
    assert capability_of("GET", "/api/v1/users/me/wallet") is None


def _call(m: Member, method: str, url: str) -> Any:
    if method == "GET":
        return m.client.get(url)
    if method == "DELETE":
        return m.client.request("DELETE", url, headers=m.headers(uuid4()))
    return m.post(url, {})


def _concrete(path: str) -> str:
    out = path
    for name in ("deposit_id", "withdrawal_id", "address_id"):
        out = out.replace("{" + name + "}", str(uuid4()))
    return "/api/v1" + out


def test_every_annotated_operation_answers_not_available_in_a_standalone_deployment(swd: World) -> None:
    member = swd.sign_up("Member")
    op = _operator(swd)
    refused = 0
    for (method, path), cap in GATED.items():
        if CAPABILITY_MODE[cap].value == "STANDALONE":
            continue  # the reverse capability: tested for BACKED below
        caller = op if path.startswith("/staff/") else member
        r = _call(caller, method, _concrete(path))
        body = problem(r, 404, "NOT_FOUND")
        assert body["params"] == {"reason": "NOT_AVAILABLE_IN_MODE", "mode": "STANDALONE", "capability": cap.value}, (
            path
        )
        refused += 1
    assert refused == 18


def test_an_operation_without_the_annotation_is_not_gated(swd: World) -> None:
    member = swd.sign_up("Member")
    for url in ("/api/v1/users/me/wallet", "/api/v1/users/me/wallet/history", "/api/v1/users/me/wallet/receipts"):
        assert member.get(url).status_code == 200, url


def test_the_standalone_only_operations_are_not_available_in_a_backed_deployment(world: World) -> None:
    op = _operator(world)
    for method, path in (("GET", "/staff/wallet/economy"), ("POST", "/staff/wallet/grant-budget/issuance")):
        body = problem(_call(op, method, "/api/v1" + path), 404, "NOT_FOUND")
        assert body["params"] == {
            "reason": "NOT_AVAILABLE_IN_MODE",
            "mode": "YAPCHAIN_BACKED",
            "capability": "issuance",
        }


def test_the_backed_chain_operations_still_work_in_a_backed_deployment(world: World) -> None:
    """BACKED unchanged: the gate lets every chain operation through (their own tests cover the behaviour)."""
    m = world.sign_up("Member")
    assert m.get("/api/v1/users/me/wallet/deposit-instructions").status_code == 200
    assert m.get("/api/v1/chain/status").status_code == 200
    assert m.get("/api/v1/users/me/wallet/addresses").status_code == 200
    op = _operator(world)
    assert op.get(f"{S}/reconciliation").status_code == 200


# --- balance, history, receipts, grants ------------------------------------------------------------------------------


def test_balance_history_and_receipts_are_mode_neutral(swd: World) -> None:
    _issue(swd, 1_000 * YAP)
    swd.publish_grant_policy()
    owner, bob = swd.sign_up("Owner"), swd.sign_up("Bob")
    cid = swd.grant_ready_community(owner)
    joined = swd.join(bob, swd.invite(owner, cid))
    assert joined.status_code == 201, joined.text
    assert joined.json()["data"]["welcome_grant"]["status"] == "CREDITED"
    wallet = bob.get("/api/v1/users/me/wallet").json()["data"]
    assert wallet["balance"] == {"available": str(100 * YAP), "locked": "0", "pending_deposits": "0",
                                 "pending_withdrawals": "0", "total": str(100 * YAP)}  # fmt: skip
    assert wallet["chain_delayed"] is False and wallet["welcome_grant"]["status"] == "CREDITED"
    history = bob.get("/api/v1/users/me/wallet/history").json()["data"]
    assert [(h["reason"], h["delta"], h["yap_tx_id"], h["ref"]["type"]) for h in history] == [
        ("WELCOME_GRANT", str(100 * YAP), None, "WELCOME_GRANT")
    ]
    # no account receipt is issued in STANDALONE (the grant receipt needs a chain id): an empty list
    assert bob.get("/api/v1/users/me/wallet/receipts").json()["data"] == []
    assert swd.scalar("SELECT count(*) FROM account_receipt") == 0
    # issuance is on the grant budget: never in a member's history; the budget paid the grant
    assert swd.scalar("SELECT balance FROM ledger_account WHERE kind = 'GRANT_BUDGET'") == 900 * YAP


def test_budget_exhausted_is_a_claimable_temporary_refusal_and_issuing_makes_it_claimable(swd: World) -> None:
    _issue(swd, 100 * YAP)  # one grant
    swd.publish_grant_policy()
    owner = swd.sign_up("Owner")
    cid = swd.grant_ready_community(owner)
    first, second = swd.sign_up("First"), swd.sign_up("Second")
    code = swd.invite(owner, cid, max_uses=5)
    assert swd.join(first, code).json()["data"]["welcome_grant"]["status"] == "CREDITED"
    refused = swd.join(second, code).json()["data"]["welcome_grant"]
    assert (refused["status"], refused["refusal_reason"], refused["claimable"]) == ("REFUSED", "BUDGET_EXHAUSTED", True)
    assert problem(second.post("/api/v1/users/me/wallet/welcome-grant/claim"), 409, "GRANT_UNAVAILABLE")["params"][
        "reason"] == "BUDGET_EXHAUSTED"  # fmt: skip
    _issue(swd, 100 * YAP)  # the operator issues again, within the cap
    claimed = second.post("/api/v1/users/me/wallet/welcome-grant/claim")
    assert claimed.status_code == 201, claimed.text
    assert (
        swd.scalar("SELECT balance FROM ledger_account WHERE kind = 'MEMBER' AND user_id = %s", (second.user_id,))
        == 100 * YAP
    )


# --- staffGetEconomy and staffIssueInternalCurrency ------------------------------------------------------------------


def test_staff_economy_view(swd: World) -> None:
    op = _operator(swd)
    _issue(swd, 250 * YAP)
    data = op.get(f"{S}/economy").json()["data"]
    assert data["issuance"] == {"cap": str(CAP), "issued_total": str(250 * YAP), "remaining_cap": str(CAP - 250 * YAP),
                                "last_issued_at": data["issuance"]["last_issued_at"]}  # fmt: skip
    assert data["issuance"]["last_issued_at"] is not None
    assert data["grant_budget"] == {"balance": str(250 * YAP)} and data["liabilities_total"] == "0"
    assert data["settlement_freeze"]["frozen"] is False and data["last_invariant_run"] is None
    assert data["economy_id"] == swd.scalar("SELECT economy_id::text FROM deployment_mode_event")
    member = swd.sign_up("Member")
    problem(member.get(f"{S}/economy"), 404, "NOT_FOUND")  # members: the route does not exist
    problem(c.staff_member(swd, "MODERATOR").get(f"{S}/economy"), 404, "NOT_FOUND")  # OPERATOR only
    swd.clock.advance(6 * 60)
    problem(op.get(f"{S}/economy"), 403, "STEP_UP_REQUIRED")


def test_staff_issuance(swd: World) -> None:
    op = _operator(swd)
    url = f"{S}/grant-budget/issuance"
    body = {"amount": str(1_000 * YAP), "confirm_amount": str(1_000 * YAP),
            "reason": "issuance for the first grants of the alpha"}  # fmt: skip
    problem(op.post(url, {}), 400, "VALIDATION_FAILED")
    problem(op.post(url, {k: v for k, v in body.items() if k != "confirm_amount"}), 400, "VALIDATION_FAILED")
    mismatch = problem(op.post(url, {**body, "confirm_amount": str(999 * YAP)}), 400, "VALIDATION_FAILED")
    assert mismatch["errors"][0]["pointer"] == "/confirm_amount"
    assert swd.scalar("SELECT count(*) FROM audit_event WHERE action = 'LEDGER_ISSUANCE'") == 0  # nothing issued
    problem(op.post(url, {**body, "amount": "0", "confirm_amount": "0"}), 400, "VALIDATION_FAILED")
    problem(op.post(url, {**body, "reason": "too short"}), 400, "VALIDATION_FAILED")
    problem(
        op.post(url, {**body, "amount": str(CAP + 1), "confirm_amount": str(CAP + 1)}, key=uuid4()),
        409,
        "INVALID_STATE",
    )
    key = uuid4()
    r = op.post(url, body, key=key)
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert (data["issued"], data["issued_total"], data["remaining_cap"], data["grant_budget_balance"]) == (
        str(1_000 * YAP),
        str(1_000 * YAP),
        str(CAP - 1_000 * YAP),
        str(1_000 * YAP),
    )
    assert op.post(url, body, key=key).content == r.content  # an idempotent replay
    assert swd.scalar("SELECT count(*) FROM audit_event WHERE action = 'LEDGER_ISSUANCE'") == 1
    over = problem(op.post(url, {**body, "amount": str(CAP), "confirm_amount": str(CAP)}), 409, "INVALID_STATE")
    assert over["params"] == {"reason": "ISSUANCE_CAP_EXCEEDED"}
    assert swd.scalar("SELECT balance FROM ledger_account WHERE kind = 'ISSUANCE'") == -1_000 * YAP
    problem(swd.sign_up("Member").post(url, body), 404, "NOT_FOUND")
    problem(c.staff_member(swd, "MODERATOR").post(url, body), 404, "NOT_FOUND")  # OPERATOR only


def test_issuance_needs_the_step_up_and_counts_ten_a_day(swd: World) -> None:
    op = _operator(swd)
    url = f"{S}/grant-budget/issuance"
    body = {"amount": str(YAP), "confirm_amount": str(YAP), "reason": "issuance for the first grants of the alpha"}
    swd.clock.advance(6 * 60)
    problem(op.post(url, body), 403, "STEP_UP_REQUIRED")
    swd.step_up(op)
    limited = c.client_as(c.app_with(swd, YAPBET_RATE_LIMITS="issuance.staff_day=2/86400"), op)
    assert limited.post(url, body).status_code == 200 and limited.post(url, body).status_code == 200
    problem(limited.post(url, body), 429, "RATE_LIMITED")


def test_staff_issuance_is_refused_while_the_ledger_fails_its_checks(swd: World) -> None:
    op = _operator(swd)
    body = {"amount": str(YAP), "confirm_amount": str(YAP), "reason": "issuance for the first grants of the alpha"}
    with transaction(swd.pool, strict_lock_order=True) as tx:
        freeze.raise_freeze(
            tx, freeze.INVARIANT_FLAGS, cause=freeze.FreezeCause.INVARIANT, reason="drill", set_by="test"
        )
    problem(op.post(f"{S}/grant-budget/issuance", body), 503, "SETTLEMENT_FROZEN")


# --- freeze wording ---------------------------------------------------------------------------------------------------


def _owner_and_joiner(swd: World) -> tuple[Member, Member, str]:
    owner, bob = swd.sign_up("Owner"), swd.sign_up("Bob")
    cid = swd.grant_ready_community(owner)
    return owner, bob, swd.invite(owner, cid, max_uses=5)


def test_exposure_freeze_keeps_its_code_and_says_why_in_standalone(swd: World) -> None:
    _issue(swd, 1_000 * YAP)
    swd.publish_grant_policy()
    _, bob, code = _owner_and_joiner(swd)
    first = swd.join(bob, code)
    assert first.status_code == 201
    carol = swd.sign_up("Carol")
    swd.set_flag("exposure_frozen", True)  # MANUAL
    # the grant is refused while exposure is frozen: PAUSED at join, and RESERVE_FROZEN on an explicit claim
    swd.join(carol, code)
    r = problem(carol.post("/api/v1/users/me/wallet/welcome-grant/claim"), 503, "RESERVE_FROZEN")
    assert r["params"]["reason"] == "OPERATOR_PAUSE" and r["params"]["cause"] == "MANUAL"
    assert "reserve" not in r["detail"].lower()
    swd.owner.execute("UPDATE yapbet.system_flag SET cause = 'INVARIANT' WHERE name = 'exposure_frozen'")
    r = problem(carol.post("/api/v1/users/me/wallet/welcome-grant/claim"), 503, "RESERVE_FROZEN")
    assert r["params"]["reason"] == "LEDGER_CHECK_FAILED" and r["params"]["cause"] == "INVARIANT"


def test_backed_exposure_freeze_is_byte_identical_to_before(world: World) -> None:
    world.fund_grant_budget(1_000 * YAP)
    world.publish_grant_policy()
    owner, bob = world.sign_up("Owner"), world.sign_up("Bob")
    cid = world.grant_ready_community(owner)
    code = world.invite(owner, cid, max_uses=5)
    world.set_flag("exposure_frozen", True)
    world.join(bob, code)
    r = problem(bob.post("/api/v1/users/me/wallet/welcome-grant/claim"), 503, "RESERVE_FROZEN")
    assert "reason" not in r["params"] and r["detail"] == "new exposure is frozen while the reserve is unresolved"


def test_a_standalone_freeze_lifts_without_any_reserve_run(swd: World) -> None:
    """STANDALONE has no ``RESERVE`` run (nothing writes one): the lift needs the INVARIANT conditions only."""
    op = _operator(swd)
    swd.set_flag("settlement_frozen", True)  # MANUAL
    r = op.post(f"{S}/unfreeze", {"scope": ["SETTLEMENT"], "reason": "the drill is over"})
    assert r.status_code == 200 and r.json()["data"]["settlement_freeze"]["frozen"] is False
    assert swd.scalar("SELECT count(*) FROM invariant_check_run WHERE kind = 'RESERVE'") == 0
