"""Stream B of M1.6 — ``quotePrediction`` (REQ-P7, D31, PRV-A4) and T-PRV-30: deterministic integer/rational payout
previews from the exact Open pool or, for names-hidden markets, from the published rounded share only; pool shares,
payout multipliers and the subjective probability stay distinct quantities (D64)."""

from __future__ import annotations

from fractions import Fraction
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from tests.markets.test_b_predictions import (
    close_now,
    five,
    forecast,
    make_market,
    predict,
)
from tests.markets.world import YAP, World, code
from yapbet.markets import predictions, quotes

pytestmark = pytest.mark.db

amounts = st.integers(min_value=0, max_value=10**13)


@settings(max_examples=500, deadline=None)
@given(yes=amounts, no=amounts, stake=st.integers(1, 10**12), held=amounts, side=st.sampled_from(["YES", "NO"]))
def test_pool_estimate_is_exact_integer_and_rational(yes: int, no: int, stake: int, held: int, side: str) -> None:
    held = min(held, yes if side == "YES" else no)  # the own position is part of its side's pool
    est = quotes.pool_estimate(yes=yes, no=no, side=side, stake=stake, held_on_side=held)
    t_total, w = yes + no + stake, (yes if side == "YES" else no) + stake
    if t_total == w:
        assert est == "NO_OPPOSING_STAKE"
        return
    assert isinstance(est, dict)
    a = held + stake
    gross = int(est["estimated_gross_payout"])
    assert gross == (t_total * a) // w and a <= gross <= t_total  # never below the stake back, never above the pool
    assert int(est["estimated_net_gain"]) == gross - a and est["amount_at_risk"] == str(a)
    mult = est["estimated_multiplier"]
    assert Fraction(mult["num"], mult["den"]) == Fraction(t_total, w)
    assert Fraction(mult["num"], mult["den"]).denominator == mult["den"]  # lowest terms
    assert not any(isinstance(v, float) for v in (*est.values(), *mult.values()))


@settings(max_examples=300, deadline=None)
@given(pct=st.integers(0, 20).map(lambda k: 5 * k), stake=st.integers(1, 10**12), held=amounts,
       side=st.sampled_from(["YES", "NO"]))  # fmt: skip
def test_batch_estimate_uses_only_the_rounded_share(pct: int, stake: int, held: int, side: str) -> None:
    est = quotes.batch_estimate(yes_share_pct=pct, side=side, stake=stake, held_on_side=held)
    share = pct if side == "YES" else 100 - pct
    if share == 100:
        assert est == "NO_OPPOSING_STAKE"
        return
    assert isinstance(est, dict)
    s = max(share, 5)
    assert int(est["estimated_gross_payout"]) == (held + stake) * 100 // s
    assert Fraction(est["estimated_multiplier"]["num"], est["estimated_multiplier"]["den"]) == Fraction(100, s)


def _quote(m: Any, mid: Any, side: str, stake: int) -> Any:
    return m.get(f"/api/v1/markets/{mid}/quote", side=side, stake=str(stake))


def test_quote_prediction_current_pool_exact_figures(world: World) -> None:
    w = world
    (alice, bob, carol, dave, _e), cid = five(w, stake_cap=10 * YAP)
    m = make_market(w, alice, cid)
    none = _quote(dave, m.id, "YES", YAP).json()["data"]
    assert none == {"basis": "NONE", "side": "YES", "stake": str(YAP), "amount_at_risk": str(YAP),
                    "max_stake": str(10 * YAP), "reason": "NO_OPPOSING_STAKE"}  # fmt: skip
    assert predict(bob, m.id, "YES", 3 * YAP).status_code == 201
    assert predict(carol, m.id, "NO", 2 * YAP).status_code == 201
    q = _quote(bob, m.id, "YES", YAP).json()["data"]
    # T' = 6, W' = 4, a = 3 + 1 = 4 → gross = 6 · 4 / 4 = 6 YAP, multiplier 3/2, net 2 YAP
    assert (q["basis"], q["amount_at_risk"], q["estimated_gross_payout"], q["estimated_net_gain"]) == (
        "CURRENT_POOL", str(4 * YAP), str(6 * YAP), str(2 * YAP))  # fmt: skip
    assert q["estimated_multiplier"] == {"num": 3, "den": 2} and q["max_stake"] == str(7 * YAP)
    q2 = _quote(dave, m.id, "NO", 3 * YAP).json()["data"]  # T' = 8, W' = 5, a = 3 → 4.8 YAP, multiplier 8/5
    assert (q2["estimated_gross_payout"], q2["estimated_net_gain"], q2["estimated_multiplier"]) == (
        str(4_800_000), str(1_800_000), {"num": 8, "den": 5})  # fmt: skip
    poor = w.member("Pat", fund=YAP // 2)
    w.join(cid, poor)
    assert _quote(poor, m.id, "NO", YAP).json()["data"]["max_stake"] == str(YAP // 2)
    # the quote does not check eligibility (placePrediction does): the resolver gets a quote
    assert _quote(alice, m.id, "YES", YAP).status_code == 200
    # validation and closure
    assert code(dave.get(f"/api/v1/markets/{m.id}/quote", side="YES")) == "VALIDATION_FAILED"
    assert code(dave.get(f"/api/v1/markets/{m.id}/quote", side="MAYBE", stake="1")) == "VALIDATION_FAILED"
    assert code(dave.get(f"/api/v1/markets/{m.id}/quote", side="YES", stake="1.5")) == "VALIDATION_FAILED"
    assert code(dave.get(f"/api/v1/markets/{m.id}/quote", side="YES", stake="1", x="1")) == "VALIDATION_FAILED"
    close_now(w, m)
    assert code(_quote(dave, m.id, "YES", YAP)) == "MARKET_CLOSED"


def test_quote_prediction_published_batch_only_for_names_hidden(world: World) -> None:
    w = world
    (alice, bob, carol, dave, erin), cid = five(w)
    m = make_market(w, alice, cid, visibility="NAMES_HIDDEN")
    assert _quote(dave, m.id, "YES", YAP).json()["data"]["reason"] == "AGGREGATES_NOT_SHOWN"
    for who, side in ((bob, "YES"), (carol, "NO"), (erin, "YES")):
        assert predict(who, m.id, side, 2 * YAP).status_code == 201
    # still no published batch: the live pool is never used
    assert _quote(dave, m.id, "YES", YAP).json()["data"]["reason"] == "AGGREGATES_NOT_SHOWN"
    with w.tx() as tx:  # the stored batch as stream C publishes it (rounded values only)
        tx.execute(
            """INSERT INTO market_published_aggregate (market_id, as_of, final, shown, predictors, yes_share_pct,
                                                       pool_total_rounded, community_probability_pct, computed_at)
               VALUES (%s, %s, false, true, 'RANGE_3_4', 65, 5000000, NULL, yb_now())""",
            (m.id, m.opened_at),
        )
    q = _quote(dave, m.id, "YES", YAP).json()["data"]
    # gross = 1 YAP · 100 / 65 (floor), multiplier 20/13
    assert (q["basis"], q["estimated_gross_payout"], q["estimated_multiplier"]) == (
        "PUBLISHED_BATCH", str(100 * YAP // 65), {"num": 20, "den": 13})  # fmt: skip
    assert m.opened_at is not None and q["as_of"].startswith(m.opened_at.strftime("%Y-%m-%dT%H:%M:%S"))
    before = dict(q)
    # more stakes and forecasts: repeated quotes reveal nothing new until the next batch
    assert predict(dave, m.id, "NO", 5 * YAP).status_code == 201
    assert forecast(erin, m.id, 99).status_code == 201
    after = _quote(w.second_client(dave), m.id, "YES", YAP).json()["data"]
    assert {k: v for k, v in after.items() if k != "max_stake"} == {k: v for k, v in before.items()
                                                                    if k != "max_stake"}  # fmt: skip
    # own data (max_stake, amount_at_risk) is the caller's own
    assert _quote(bob, m.id, "YES", YAP).json()["data"]["amount_at_risk"] == str(3 * YAP)


def test_t_prv_30_pool_figures_and_forecasts_are_distinct_quantities(world: World) -> None:
    """Forecasts (revisions, zero-stake) never move pool shares or multipliers; stakes never move anyone's forecast."""
    w = world
    (alice, bob, carol, dave, erin), cid = five(w)
    m = make_market(w, alice, cid)
    assert predict(bob, m.id, "YES", 3 * YAP, probability=80).status_code == 201
    assert predict(carol, m.id, "NO", YAP, probability=30).status_code == 201
    q0 = _quote(dave, m.id, "YES", YAP).json()["data"]
    for p in (10, 90, None, 55):
        assert forecast(bob, m.id, p).status_code == 201
    assert forecast(erin, m.id, 1).status_code == 201
    q1 = _quote(dave, m.id, "YES", YAP).json()["data"]
    assert {k: v for k, v in q1.items() if k != "as_of"} == {k: v for k, v in q0.items() if k != "as_of"}
    with w.pool.connection() as conn:
        probs0 = predictions.current_probabilities(conn, m.id, {bob.user_id, carol.user_id, erin.user_id})
    # the Open view's community probability: the exact mean of current forecasts, zero-stake ones included (D64)
    pool0 = dave.get(f"/api/v1/markets/{m.id}").json()["data"]["pool"]
    assert pool0["community_probability"] == {"num": 86, "den": 3} and pool0["forecast_count"] == 3
    assert predict(carol, m.id, "NO", 5 * YAP, declaration=None).status_code == 201
    assert predict(dave, m.id, "YES", 4 * YAP).status_code == 201
    with w.pool.connection() as conn:
        probs1 = predictions.current_probabilities(conn, m.id, {bob.user_id, carol.user_id, erin.user_id})
    assert probs0 == probs1 == {bob.user_id: 55, carol.user_id: 30, erin.user_id: 1}
    pool1 = dave.get(f"/api/v1/markets/{m.id}").json()["data"]["pool"]
    assert pool1["total"] != pool0["total"]  # stakes moved the pool ...
    assert (pool1["community_probability"], pool1["forecast_count"]) == ({"num": 86, "den": 3}, 3)  # ... never this
    # a withdrawn forecast counts for nobody; a new zero-stake forecast counts at once
    assert forecast(erin, m.id, None).status_code == 201
    assert forecast(dave, m.id, 70).status_code == 201
    pool2 = dave.get(f"/api/v1/markets/{m.id}").json()["data"]["pool"]
    assert (pool2["community_probability"], pool2["forecast_count"]) == ({"num": 155, "den": 3}, 3)
    assert pool2["total"] == pool1["total"] and pool2["yes_total"] == pool1["yes_total"]
    assert _quote(dave, m.id, "YES", YAP).json()["data"] != q1  # the pool moved, the quote follows the pool only
