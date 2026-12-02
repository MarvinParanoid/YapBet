"""The OpenAPI contract check of ``tests/support/contract.py`` itself: conforming responses pass, wrong bodies,
undocumented statuses and media types fail, routes outside the document are not checked, and the ``TestClient`` hook
of ``tests/conftest.py`` records a mismatch against the test line that sent the request (no database needed)."""

from __future__ import annotations

import json
from typing import Any

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from jsonschema import Draft202012Validator
from starlette.testclient import TestClient

from tests.support import contract
from tests.support.contract import Contract

T = "2026-12-02T10:30:00Z"
PROBLEM = "application/problem+json"


def _problem(status: int, code: str, **extra: Any) -> bytes:
    return json.dumps({"type": "about:blank", "title": "x", "status": status, "code": code, "request_id": "r1",
                       "server_time": T, **extra}).encode()  # fmt: skip


# a separate instance, so these calls do not count in the session's contract statistics
C = Contract(Contract.load().doc)


def _check(method: str, url: str, status: int, body: bytes, media: str = "application/json") -> list[str]:
    return C.check(method, url, status, media, body)


def test_operations_are_matched_by_method_and_most_specific_path() -> None:
    c = C
    get = c.match("GET", "/api/v1/markets/0190f3a4-1c2b-7d3e-8f4a-5b6c7d8e9f01?x=1")
    assert get is not None and get.operation_id == "getMarket"
    post = c.match("POST", "http://testserver/api/v1/auth/login-requests/verify")
    assert post is not None and post.operation_id == "verifyLoginCode"
    assert c.match("GET", "/api/v1/_t/member") is None  # test probes and unknown routes are not checked
    assert c.match("DELETE", "/api/v1/verification/keys") is None
    assert _check("GET", "/api/v1/no-such-route", 404, b"{}") == []


def test_problem_bodies_validate_against_the_documented_problem_schema() -> None:
    url = "/api/v1/users/me/wallet/welcome-grant/claim"
    ok = _problem(409, "GRANT_UNAVAILABLE", params={"reason": "COMMUNITY_TOO_NEW"})
    assert _check("POST", url, 409, ok, PROBLEM) == []
    frozen = _problem(
        503, "RESERVE_FROZEN", params={"flag": "exposure_frozen", "cause": "MANUAL", "operation": "GRANT"}
    )
    assert _check("POST", url, 503, frozen, PROBLEM) == []
    [err] = _check("POST", url, 409, _problem(409, "GRANT_UNAVAILABLE", params={"reason": "SOMETHING_ELSE"}), PROBLEM)
    assert "claimWelcomeGrant" in err and "/params/reason" in err
    [err] = _check("POST", url, 409, _problem(409, "MARKET_CLOSED"), PROBLEM)  # a code not documented for the status
    assert "/code" in err
    [err] = _check("POST", url, 409, _problem(409, "GRANT_UNAVAILABLE", params={"member_id": "x"}), PROBLEM)
    assert "member_id" in err  # ProblemParams is closed: no other member's data can slip in


def test_wrong_bodies_statuses_and_media_types_fail() -> None:
    url = "/api/v1/verification/keys"
    [err] = _check("GET", url, 200, json.dumps({"data": {"unexpected": 1}, "server_time": T}).encode())
    assert err.startswith("getVerificationKeys (GET /api/v1/verification/keys) → body")
    [err] = _check("GET", url, 418, b"{}")
    assert "status 418 is not documented" in err
    [err] = _check("GET", url, 200, b"<html></html>", "text/html")
    assert "media type text/html is not documented" in err
    [err] = _check("GET", url, 200, b"not json")
    assert "not JSON" in err


def test_named_settlement_lines_carry_a_member_and_own_lines_do_not() -> None:
    c = C
    member = {"member_id": "0190f3a4-1c2b-7d3e-8f4a-5b6c7d8e9f01", "cmid": "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567",
              "display_name": "Alex", "avatar_hue": 200, "status": "ACTIVE", "is_me": False}  # fmt: skip
    line = {"side": "YES", "staked": "10000000", "payout": "15000000", "net": "5000000", "outcome": "WON",
            "scored": True}  # fmt: skip

    def valid(schema: str, instance: Any) -> bool:
        ref = {"$ref": f"{contract.BASE}#/components/schemas/{schema}"}
        return bool(Draft202012Validator(ref, registry=c.registry).is_valid(instance))

    assert valid("NamedSettlementLine", {**line, "member": member})
    assert not valid("NamedSettlementLine", line)
    assert not valid("NamedSettlementLine", {**line, "member": member, "extra": 1})
    assert valid("SettlementLine", line)
    assert not valid("SettlementLine", {**line, "member": member})


def test_the_testclient_hook_records_a_mismatch_with_the_sending_line() -> None:
    app = FastAPI()

    @app.get("/api/v1/verification/keys")
    async def keys() -> JSONResponse:
        return JSONResponse({"data": {"wrong": True}, "server_time": T})

    contract.MISMATCHES.clear()
    response = TestClient(app).get("/api/v1/verification/keys")
    found = list(contract.MISMATCHES)
    contract.MISMATCHES.clear()  # the deliberate mismatch must not fail this test at teardown
    assert response.status_code == 200
    assert len(found) == 1
    assert found[0].startswith("test_contract_openapi.py:") and "getVerificationKeys" in found[0]
