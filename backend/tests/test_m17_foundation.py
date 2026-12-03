"""M1.7 foundation (S0) checks that need no database (M1.7 integration contracts §1, §2, §5.5, §8.3)."""

from __future__ import annotations

import ast
import importlib.util
from pathlib import Path

from yapbet.api.routes import ROUTERS
from yapbet.challenges import core
from yapbet.platform import limits

SRC = Path(__file__).resolve().parents[1] / "src" / "yapbet"


def test_challenge_create_rate_limit_is_in_the_catalogue() -> None:
    rule = limits.CATALOG["challenge_create.user_day"]
    assert (rule.count, int(rule.window.total_seconds())) == (10, 86400)  # auth §6.2: 10/day per proposer


def test_screening_lives_in_the_shared_platform_layer_only() -> None:
    assert importlib.util.find_spec("yapbet.platform.screening") is not None
    assert importlib.util.find_spec("yapbet.markets.screening") is None


def test_the_core_imports_no_stream_module_and_moves_money_only_through_the_ledger() -> None:
    tree = ast.parse((SRC / "challenges" / "core.py").read_text(encoding="utf-8"))
    imported = {n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert not any(m.startswith("yapbet.markets") for m in imported)
    stream_modules = {"service", "lifecycle", "eligibility", "preferences", "review", "views", "exits", "receipts",
                      "settlement_views", "outcome", "disputes", "jobs"}  # fmt: skip
    for module in imported:
        parts = module.split(".")
        assert not (parts[:2] == ["yapbet", "challenges"] and len(parts) > 2 and parts[2] in stream_modules), module
    sql = "\n".join(n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)).upper()
    for table in ("LEDGER_ACCOUNT", "POSTING", "ENTRY", "SETTLEMENT"):
        assert f"INSERT INTO {table}" not in sql and f"UPDATE {table}" not in sql, table


def test_the_deadline_constants_are_the_decided_ones() -> None:
    assert core.NO_PROPOSAL_WINDOW.total_seconds() == 14 * 86400  # D22, H9
    assert core.NO_AGREEMENT_WINDOW.total_seconds() == 48 * 3600  # H12 without an arbiter
    assert core.DECISION_WINDOW.total_seconds() == 72 * 3600  # H12 with an arbiter, H14
    assert core.MIN_ACCEPT_WINDOW.total_seconds() == 15 * 60  # D98
    assert core.TERMINAL == ("SETTLED", "DECLINED", "WITHDRAWN", "EXPIRED", "CANCELLED_MUTUAL")


def test_m18_challenge_operations_are_not_mounted() -> None:
    """H13 (`nominateChallengeDecider`) and moderation removal (`staffRemoveChallenge`) are declared in the OpenAPI but
    absent from the router list until M1.8 (D88); no stub moves YAP."""
    paths = {getattr(r, "path", "") for _, router in ROUTERS for r in router.routes}
    assert not any(p.endswith("/decider-nomination") for p in paths)
    assert not any(p.startswith("/api/v1/staff/challenges") for p in paths)
