"""M1.6 shared foundation (docs/spec/m1.6-integration-contracts.md): the operation list and router owners after the
market split (the M1.5 router tests, generalised)."""

from __future__ import annotations

import ast
from pathlib import Path

from tests.test_m13_foundation import _openapi_operations
from tests.test_m15_foundation import M15_OPERATIONS
from yapbet.api.routes import ROUTERS

SRC = Path(__file__).resolve().parents[1] / "src" / "yapbet"

# --- the M1.6 operation list (contracts §3): operationId -> owner ---------------------------------------------------

_M13_MARKETS_REOWNED = {
    "createMarket": "A6",
    "placePrediction": "B6",
    "listMarketPredictions": "B6",
    "proposeResolution": "B6",
    "openDispute": "B6",
    "decideDispute": "B6",
    "listMarkets": "C6",
    "getMarket": "C6",
    "getDispute": "C6",
    "getMarketSettlement": "C6",
}
M16_NEW: dict[str, str] = {
    **dict.fromkeys(
        [
            "consentToMarket",
            "declineMarketConsent",
            "withdrawMarket",
            "addClarification",
            "cancelMarket",
            "staffListReviewRequests",
            "staffDecideReviewRequest",
            "listMyReviewRequests",
        ],
        "A6",
    ),
    **dict.fromkeys(
        ["quotePrediction", "reviseForecast", "listMyPredictions", "listMyReceipts", "listMyInclusionProofs"], "B6"
    ),
    **dict.fromkeys(["listComments", "postComment", "deleteComment", "hideComment", "listCommunityActivity"], "C6"),
}
M16_OPERATIONS: dict[str, str] = {op: _M13_MARKETS_REOWNED.get(op, o) for op, o in M15_OPERATIONS.items()} | M16_NEW
ROUTER_OWNERS: dict[str, frozenset[str]] = {
    "auth": frozenset({"A"}),
    "users": frozenset({"A"}),
    "communities": frozenset({"B"}),
    "wallet": frozenset({"C"}),
    "staff": frozenset({"C"}),
    "markets": frozenset({"A6"}),
    "challenges": frozenset({"F"}),
    "verification": frozenset({"F", "B", "B6"}),
    "staff_accounts": frozenset({"A"}),
    "staff_communities": frozenset({"B"}),
    "predictions": frozenset({"B6"}),
    "market_resolution": frozenset({"B6"}),
    "market_reads": frozenset({"C6"}),
    "comments": frozenset({"C6"}),
    "activity": frozenset({"C6"}),
    "staff_moderation": frozenset({"A6"}),
}


def test_the_m16_operation_list_is_the_m15_list_plus_18_operations_of_the_openapi_document() -> None:
    ops = _openapi_operations()
    assert len(M16_NEW) == 18 and len(M16_OPERATIONS) == 109  # gap analysis §2: 91 + 15 + 3 (DEC-5 / D67)
    assert not set(M16_NEW) & set(M15_OPERATIONS)
    assert sorted(set(M16_OPERATIONS) - set(ops)) == []
    assert "F" not in {M16_OPERATIONS[op] for op in _M13_MARKETS_REOWNED}


def test_router_registry_has_one_router_per_area_with_known_owners() -> None:
    assert [area for area, _ in ROUTERS] == list(ROUTER_OWNERS)
    assert len({id(r) for _, r in ROUTERS}) == len(ROUTERS)
    assert all(r.prefix == "/api/v1" for _, r in ROUTERS)


def test_every_mounted_route_is_an_operation_of_its_router_owner() -> None:
    """Each router mounts only operations of the M1.6 list owned by its stream, at the OpenAPI path and method
    (generalised from the M1.5 test: streams A6/B6/C6 own the split M1.3 market routers)."""
    by_route = {route: op for op, route in _openapi_operations().items()}
    problems = []
    for area, router in ROUTERS:
        for route in router.routes:
            for method in getattr(route, "methods", set()) - {"HEAD"}:
                op = by_route.get((method, route.path))  # type: ignore[attr-defined]
                if op is None or M16_OPERATIONS.get(op) not in ROUTER_OWNERS[area]:
                    problems.append(f"{area}: {method} {route.path} -> {op}")  # type: ignore[attr-defined]
    assert problems == []


def test_the_market_package_split_keeps_one_module_per_owner() -> None:
    """contracts §2.1: the M1.3 service is gone; stream modules import the core, the core imports stream modules only
    at its hook points (lazily, inside the dispatching functions)."""
    markets = SRC / "markets"
    assert not (markets / "service.py").exists()
    tree = ast.parse((markets / "core.py").read_text(encoding="utf-8"))
    top = [n for n in tree.body if isinstance(n, ast.ImportFrom) and (n.module or "").startswith("yapbet.markets")]
    assert top == []
    lazy = {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module == "yapbet.markets"
        for alias in node.names
    }
    assert lazy == {"lifecycle", "commitments", "aggregates", "forecasts"}
