"""Stream B of M1.6 — forecasts: revisions (P2), zero-stake forecasts (P3, D47, D64) and the forecast scores written in
the settlement transaction (D73), on real PostgreSQL 18 through the API (T-DB P2/P3, T-PRV-26, T-CONC-47, PRV-ZF7)."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

import pytest

from tests.markets.test_b_predictions import (
    close_now,
    five,
    forecast,
    ledger_snapshot,
    log_size,
    make_market,
    parallel,
    predict,
    verified_receipt,
)
from tests.markets.world import DAY, YAP, World, code
from yapbet.freeze import flags
from yapbet.markets import core, forecasts, scoring_inputs

pytestmark = pytest.mark.db


def settle_via_proposal(w: World, resolver: Any, m: core.Market, outcome: str) -> None:
    close_now(w, m)
    r = resolver.post(f"/api/v1/markets/{m.id}/resolution",
                      {"outcome": outcome, "evidence": [{"kind": "NOTE", "text": "Announced."}]})  # fmt: skip
    assert r.status_code == 201, r.text
    w.advance_clock(DAY + 1)
    w.run_worker()
    assert w.scalar("SELECT status FROM market WHERE id = %s", m.id) == "SETTLED"


def test_t_db_p3_zero_stake_forecast_both_visibilities(world: World) -> None:
    w = world
    (alice, bob, carol, _d, _e), cid = five(w)
    for vis in ("OPEN", "NAMES_HIDDEN"):
        m = make_market(w, alice, cid, visibility=vis)
        first_null = forecast(bob, m.id, None)
        assert first_null.status_code == 400 and first_null.json()["errors"][0] == {
            "pointer": "/probability", "code": "REQUIRED", "message": "a first zero-stake forecast needs a value"}  # fmt: skip
        logs = log_size(w, cid)
        r = forecast(bob, m.id, 25)
        assert r.status_code == 201, r.text
        data = r.json()["data"]
        assert (data["zero_stake"], data["probability"], data["receipt"]["kind"]) == (True, 25, "FORECAST_REVISION")
        rec = verified_receipt(w, bob, data["receipt"]["receipt_id"], cid, m.id)
        leaf = rec["leaf"]
        assert (leaf["kind"], leaf["side"], leaf["stake"], leaf["probability"]) == (
            "FORECAST_REVISION",
            None,
            None,
            "25",
        )
        assert w.scalar("SELECT count(*) FROM market_position WHERE market_id = %s", m.id) == 0
        assert w.scalar("SELECT count(*) FROM market_pseudonym WHERE market_id = %s", m.id) == 1  # PRV-ZF6
        assert w.rows("SELECT stake_free, probability FROM forecast_revision WHERE market_id = %s", m.id) == [
            (True, 25)
        ]
        if vis == "OPEN":
            assert log_size(w, cid)[0] == logs[0] + 1 and leaf["seq"] == "1"
            assert rec["log_entry"] is not None
        else:
            assert log_size(w, cid) == logs and leaf["seq"] is None and rec["log_entry"] is None
            assert w.scalar("SELECT leaf_kind FROM private_leaf WHERE market_id = %s", m.id) == "FORECAST_REVISION"
        # P2 by the zero-stake forecaster: withdraw, then set again (still stake-free)
        assert forecast(bob, m.id, None).json()["data"]["probability"] is None
        assert forecast(bob, m.id, 30).json()["data"]["zero_stake"] is True
        # P3 → P1 → P2: a later prediction turns the forecaster into a participant; the forecast continues
        assert predict(bob, m.id, "NO", YAP, declaration=None).status_code == 201
        later = forecast(bob, m.id, 35).json()["data"]
        assert later["zero_stake"] is False
        assert w.rows("SELECT seq, stake_free FROM forecast_revision WHERE market_id = %s ORDER BY seq", m.id) == [
            (1, True), (2, True), (3, True), (5, False)]  # fmt: skip
        assert w.scalar("SELECT last_seq FROM market WHERE id = %s", m.id) == 5
        # P2 without a position or a forecast is a P3 (carol's first)
        assert forecast(carol, m.id, 80).json()["data"]["zero_stake"] is True


def test_t_prv_26_zero_stake_forecasts_have_no_financial_effect(world: World) -> None:
    """No posting, entry, balance, escrow, position, pool, share, multiplier or settlement line moves; accepted while
    ``exposure_frozen``; the quote and the settlement are identical with and without the forecasts."""
    w = world
    (alice, bob, carol, dave, erin), cid = five(w)
    m = make_market(w, alice, cid)
    assert predict(bob, m.id, "YES", 3 * YAP).status_code == 201
    assert predict(carol, m.id, "NO", 2 * YAP).status_code == 201
    quote_before = dave.get(f"/api/v1/markets/{m.id}/quote", side="YES", stake=str(YAP)).json()["data"]
    before = ledger_snapshot(w, m.id)
    with w.tx() as tx:
        flags.raise_freeze(tx, {flags.FreezeFlag.EXPOSURE_FROZEN}, cause=flags.FreezeCause.MANUAL, reason="t",
                           set_by="test")  # fmt: skip
    assert forecast(dave, m.id, 90).status_code == 201  # never RESERVE_FROZEN: it moves no YAP
    assert forecast(erin, m.id, 5).status_code == 201
    assert forecast(dave, m.id, 95).status_code == 201
    assert ledger_snapshot(w, m.id) == before
    quote_after = dave.get(f"/api/v1/markets/{m.id}/quote", side="YES", stake=str(YAP)).json()["data"]
    assert {k: v for k, v in quote_after.items() if k != "as_of"} == {
        k: v for k, v in quote_before.items() if k != "as_of"}  # fmt: skip
    assert code(predict(dave, m.id, "YES", YAP)) == "RESERVE_FROZEN"  # a stake is still refused
    settle_via_proposal(w, alice, m, "YES")
    assert w.rows("""SELECT l.user_id FROM settlement_line l JOIN settlement s ON s.id = l.settlement_id
                      WHERE s.market_id = %s ORDER BY 1""", m.id) == sorted([(bob.user_id,), (carol.user_id,)])  # fmt: skip
    assert w.balance(dave) == w.balance(erin) == 100 * YAP
    scored = {UUID(str(u)): bool(sf) for u, sf in w.rows("SELECT user_id, stake_free FROM forecast_score")}
    assert scored == {dave.user_id: True, erin.user_id: True}  # stakers gave no probability; forecasters scored


def test_t_conc_47_concurrent_first_forecast_and_first_prediction_of_one_member(world: World) -> None:
    w = world
    (alice, bob, _c, _d, _e), cid = five(w)
    for vis in ("OPEN", "NAMES_HIDDEN"):
        for _ in range(3):
            m = make_market(w, alice, cid, visibility=vis)
            tabs = [w.second_client(bob) for _ in range(4)]
            mid, t = m.id, tabs
            results = parallel(
                lambda t=t, mid=mid: forecast(t[0], mid, 40), lambda t=t, mid=mid: predict(t[1], mid, "YES", YAP),
                lambda t=t, mid=mid: forecast(t[2], mid, 60), lambda t=t, mid=mid: predict(t[3], mid, "YES", YAP),
            )  # fmt: skip
            assert all(r.status_code == 201 for r in results), [r.text for r in results]
            assert w.scalar("SELECT count(*) FROM market_position WHERE market_id = %s", m.id) == 1
            assert w.scalar("SELECT count(*) FROM market_pseudonym WHERE market_id = %s", m.id) == 1
            seqs = sorted(r[0] for r in w.rows(
                "SELECT seq FROM prediction WHERE market_id = %s UNION ALL SELECT seq FROM forecast_revision "
                "WHERE market_id = %s AND prediction_id IS NULL", m.id, m.id))  # fmt: skip
            assert seqs == [1, 2, 3, 4]
            # a revision is stake-free iff no position existed when it was accepted
            first_pos = w.scalar("SELECT first_seq FROM market_position WHERE market_id = %s", m.id)
            for seq, stake_free in w.rows("SELECT seq, stake_free FROM forecast_revision WHERE market_id = %s", m.id):
                assert stake_free == (seq < first_pos)
            if vis == "NAMES_HIDDEN":
                assert w.scalar("SELECT count(*) FROM private_leaf WHERE market_id = %s", m.id) == 4


def test_d73_forecast_scores_at_settlement(world: World) -> None:
    """Last eligible revision before the cutoff, withdrawn forecasts unscored, zero-stake forecasters scored with
    ``stake_free`` (REP-I7), the subject never scored (D36), exact Brier, the season; idempotent; stakes never enter."""
    w = world
    (alice, bob, carol, dave, erin), cid = five(w)
    m = make_market(w, alice, cid, subject=erin, subject_may_predict=True)
    blocked = make_market(w, alice, cid, subject=erin)
    assert code(forecast(erin, blocked.id, 50)) == "SUBJECT_CANNOT_PREDICT"
    assert predict(bob, m.id, "YES", 5 * YAP, probability=70).status_code == 201
    assert forecast(bob, m.id, 80).status_code == 201  # bob's qualifying revision: 80
    assert forecast(carol, m.id, 20).status_code == 201
    assert forecast(carol, m.id, None).status_code == 201  # withdrawn: nothing scored
    assert forecast(dave, m.id, 40).status_code == 201  # zero-stake first, later a staker: stake_free = false
    assert predict(dave, m.id, "NO", YAP, declaration=None).status_code == 201
    assert forecast(erin, m.id, 90).status_code == 201  # allowed by the policy, never scored (D36)
    assert predict(erin, m.id, "NO", YAP).status_code == 201
    settle_via_proposal(w, alice, m, "YES")
    rows = {UUID(str(u)): (p, oy, b, sf, season) for u, p, oy, b, sf, season in w.rows(
        "SELECT user_id, probability, outcome_yes, brier_e4, stake_free, season FROM forecast_score")}  # fmt: skip
    settled_at = w.scalar("SELECT t FROM settlement WHERE market_id = %s", m.id)
    season = scoring_inputs.season_of(settled_at)
    assert rows == {bob.user_id: (80, True, 400, False, season), dave.user_id: (40, True, 3600, False, season)}
    revs = {UUID(str(u)): UUID(str(r)) for u, r in w.rows("SELECT user_id, forecast_revision_id FROM forecast_score")}
    assert w.scalar("SELECT probability FROM forecast_revision WHERE id = %s", revs[bob.user_id]) == 80
    # idempotent: a second call writes nothing
    sid = w.scalar("SELECT id FROM settlement WHERE market_id = %s", m.id)
    with w.tx() as tx:
        again = forecasts.record_scores(tx, core.lock_market(tx, m.id), settlement_id=sid, outcome="YES",
                                        t=settled_at)  # fmt: skip
    assert again == 0 and w.scalar("SELECT count(*) FROM forecast_score") == 2


def test_d73_zero_stake_forecaster_scored_stake_free_and_late_stake_does_not_change_it(world: World) -> None:
    w = world
    (alice, bob, carol, dave, _e), cid = five(w)
    m = make_market(w, alice, cid, visibility="NAMES_HIDDEN")
    assert predict(bob, m.id, "YES", 2 * YAP, probability=55).status_code == 201
    assert predict(carol, m.id, "NO", 2 * YAP).status_code == 201
    assert forecast(dave, m.id, 15).status_code == 201
    assert forecast(dave, m.id, 25).status_code == 201
    settle_via_proposal(w, alice, m, "NO")
    rows = {UUID(str(u)): (p, b, sf, nh) for u, p, b, sf, nh in w.rows(
        "SELECT user_id, probability, brier_e4, stake_free, names_hidden FROM forecast_score")}  # fmt: skip
    assert rows == {bob.user_id: (55, 3025, False, True), dave.user_id: (25, 625, True, True)}


def test_no_scores_for_void_outcomes_and_reviewer_eligibility_counts_forecasts(world: World) -> None:
    """INVALID (dispute decision) and CANCELLED (creator cancel) write no score; a reviewer who made a zero-stake
    forecast is not eligible (PRV-ZF7) — the dispute then goes to the vote stage (D107), and with fewer than two eligible
    members the market is void (``NO_ELIGIBLE_REVIEWER``): no score either."""
    w = world
    (alice, bob, carol, dave, erin), cid = five(w)
    m = make_market(w, alice, cid, reviewer=dave)
    assert predict(bob, m.id, "YES", YAP, probability=60).status_code == 201
    assert predict(carol, m.id, "NO", YAP, probability=30).status_code == 201
    assert forecast(dave, m.id, 50).status_code == 201  # the named reviewer forecasts (allowed in Open markets)
    close_now(w, m)
    assert alice.post(f"/api/v1/markets/{m.id}/resolution",
                      {"outcome": "YES", "evidence": [{"kind": "NOTE", "text": "x"}]}).status_code == 201  # fmt: skip
    d = carol.post(f"/api/v1/markets/{m.id}/disputes", {"ground": "WRONG_OUTCOME", "reason": "No."})
    assert d.status_code == 201, d.text  # Erin alone could vote (Dave forecast, Alice proposed): fewer than two
    assert w.scalar("SELECT decider_step FROM dispute WHERE market_id = %s", m.id) is None
    w.run_worker()
    assert w.scalar("SELECT void_cause FROM settlement WHERE market_id = %s", m.id) == "NO_ELIGIBLE_REVIEWER"
    assert w.scalar("SELECT count(*) FROM forecast_score WHERE market_id = %s", m.id) == 0
    # a market with an eligible reviewer, decided INVALID: no scores
    m2 = make_market(w, alice, cid, reviewer=erin)
    assert predict(bob, m2.id, "YES", YAP, probability=60).status_code == 201
    assert predict(carol, m2.id, "NO", YAP, probability=30).status_code == 201
    close_now(w, m2)
    assert alice.post(f"/api/v1/markets/{m2.id}/resolution",
                      {"outcome": "YES", "evidence": [{"kind": "NOTE", "text": "x"}]}).status_code == 201  # fmt: skip
    assert carol.post(f"/api/v1/markets/{m2.id}/disputes", {"ground": "WRONG_OUTCOME", "reason": "No."}
                      ).status_code == 201  # fmt: skip
    dec = erin.post(f"/api/v1/markets/{m2.id}/dispute/decision", {"decision": "INVALID", "reason": "Unclear."})
    assert dec.status_code == 200, dec.text
    assert w.scalar("SELECT count(*) FROM forecast_score WHERE market_id = %s", m2.id) == 0
    # creator cancel (void settlement): no scores
    m3 = make_market(w, alice, cid)
    assert predict(bob, m3.id, "YES", YAP, probability=60).status_code == 201
    from yapbet.markets import commitments  # noqa: PLC0415

    with w.tx() as tx:
        commitments.void_settlement(tx, w.ctx, core.lock_market(tx, m3.id), void_cause="CREATOR_CANCELLED", t=tx.now())
    assert w.scalar("SELECT count(*) FROM forecast_score WHERE market_id = %s", m3.id) == 0
    assert w.scalar("SELECT scored FROM settlement WHERE market_id = %s", m3.id) is False


def test_names_hidden_reviewer_cannot_forecast_and_revisions_never_reach_the_log(world: World) -> None:
    w = world
    (alice, bob, _c, dave, _e), cid = five(w)
    m = make_market(w, alice, cid, visibility="NAMES_HIDDEN", reviewer=dave)
    assert code(forecast(dave, m.id, 50)) == "NOT_ELIGIBLE"
    logs = log_size(w, cid)
    for p in (10, 20, None, 30):
        assert forecast(bob, m.id, p).status_code == 201
    assert log_size(w, cid) == logs
    payloads = b"".join(bytes(p) for (p,) in w.rows("SELECT payload FROM log_entry WHERE community_id = %s", cid))
    pmid = w.scalar("SELECT pmid FROM market_pseudonym WHERE market_id = %s", m.id)
    assert pmid.encode() not in payloads and json.dumps(str(m.id)).encode()[1:-1] in payloads
