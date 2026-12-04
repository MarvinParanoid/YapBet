"""Mode-aware freeze lift (docs/spec/standalone-contract.md §3): the BACKED branch of ``lift_blockers`` is proven equal to
the pre-0012 function over the whole matrix (cause x RESERVE run x INVARIANT run), STANDALONE lifts on the INVARIANT
conditions alone (there is no ``RESERVE`` run), and the refusal wording follows the mode."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from itertools import product
from typing import Any

import pytest

from tests.support.testdb import TestDatabase
from yapbet.errors import ExposureFrozen
from yapbet.freeze import flags
from yapbet.freeze.flags import FlagState, FreezeCause, FreezeFlag, Operation, RunSummary

pytestmark = pytest.mark.db

SET_AT = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


def old_lift_blockers(db: Any, state: FlagState) -> list[str]:
    """The function of revision 0011 and earlier, verbatim (frozen copy)."""
    problems: list[str] = []
    reserve = flags.latest_run(db, "RESERVE")
    if reserve is None or reserve.result != "PASS" or reserve.started_at <= state.set_at:
        problems.append("NO_RESERVE_PASS_AFTER_FREEZE")
    invariant = flags.latest_run(db, "INVARIANT")
    if state.cause is FreezeCause.INVARIANT and (
        invariant is None or invariant.ok is not True or invariant.started_at <= state.set_at
    ):
        problems.append("NO_INVARIANT_PASS_AFTER_FREEZE")
    elif invariant is not None and invariant.ok is False:
        problems.append("LATEST_INVARIANT_RUN_FAILED")
    return problems


RESERVE_RUNS: list[RunSummary | None] = [
    None,
    RunSummary("RESERVE", "PASS", True, SET_AT - timedelta(minutes=5)),  # stale: before the freeze
    RunSummary("RESERVE", "PASS", True, SET_AT + timedelta(minutes=5)),
    RunSummary("RESERVE", "SHORTFALL", False, SET_AT + timedelta(minutes=5)),
    RunSummary("RESERVE", "INCONCLUSIVE", False, SET_AT + timedelta(minutes=5)),
]
INVARIANT_RUNS: list[RunSummary | None] = [
    None,
    RunSummary("INVARIANT", None, True, SET_AT - timedelta(minutes=5)),  # stale
    RunSummary("INVARIANT", None, True, SET_AT + timedelta(minutes=5)),
    RunSummary("INVARIANT", None, False, SET_AT + timedelta(minutes=5)),
]


def _patched(monkeypatch: pytest.MonkeyPatch, reserve: RunSummary | None, invariant: RunSummary | None) -> None:
    monkeypatch.setattr(flags, "latest_run", lambda _db, kind: reserve if kind == "RESERVE" else invariant)


@pytest.mark.parametrize("cause", list(FreezeCause), ids=lambda c: c.value)
def test_backed_lift_blockers_equal_the_old_function_for_every_combination(
    db: TestDatabase, monkeypatch: pytest.MonkeyPatch, cause: FreezeCause
) -> None:
    state = FlagState(FreezeFlag.SETTLEMENT_FROZEN, True, cause, "reason", SET_AT, "test")
    checked = 0
    with db.app() as conn:
        for reserve, invariant in product(RESERVE_RUNS, INVARIANT_RUNS):
            _patched(monkeypatch, reserve, invariant)
            assert flags.lift_blockers(conn, state) == old_lift_blockers(conn, state), (reserve, invariant)
            checked += 1
    assert checked == len(RESERVE_RUNS) * len(INVARIANT_RUNS)


@pytest.mark.parametrize("cause", list(FreezeCause), ids=lambda c: c.value)
def test_standalone_lift_blockers_need_the_invariant_conditions_only(
    standalone_db: TestDatabase, monkeypatch: pytest.MonkeyPatch, cause: FreezeCause
) -> None:
    state = FlagState(FreezeFlag.SETTLEMENT_FROZEN, True, cause, "reason", SET_AT, "test")
    with standalone_db.app() as conn:
        for reserve, invariant in product(RESERVE_RUNS, INVARIANT_RUNS):
            _patched(monkeypatch, reserve, invariant)
            expected = [p for p in old_lift_blockers(conn, state) if p != "NO_RESERVE_PASS_AFTER_FREEZE"]
            got = flags.lift_blockers(conn, state)
            assert got == expected, (reserve, invariant)
            assert "NO_RESERVE_PASS_AFTER_FREEZE" not in got  # whatever the (nonexistent) reserve runs say


def test_a_standalone_exposure_freeze_says_paused_with_a_reason_and_backed_is_unchanged(
    db: TestDatabase, standalone_db: TestDatabase
) -> None:
    for database, standalone in ((db, False), (standalone_db, True)):
        with database.app() as conn:
            flags.raise_freeze(conn, {FreezeFlag.EXPOSURE_FROZEN}, cause=FreezeCause.MANUAL, reason="drill", set_by="t")
            with pytest.raises(ExposureFrozen) as manual:
                flags.check(conn, Operation.STAKE)
        base = {"flag": "exposure_frozen", "cause": "MANUAL", "operation": "STAKE"}
        if standalone:
            assert manual.value.params == {**base, "reason": "OPERATOR_PAUSE"}
            assert manual.value.detail == "new exposure is paused"
        else:
            assert manual.value.params == base
            assert manual.value.detail == "new exposure is frozen while the reserve is unresolved"
    with standalone_db.owner() as owner:
        owner.execute("UPDATE yapbet.system_flag SET cause = 'INVARIANT' WHERE name = 'exposure_frozen'")
    with standalone_db.app() as conn, pytest.raises(ExposureFrozen) as failed:
        flags.check(conn, Operation.GRANT)
    assert failed.value.params["reason"] == "LEDGER_CHECK_FAILED"
