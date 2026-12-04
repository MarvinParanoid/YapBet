"""M1.9 A5: the basic leaderboards (reputation.md §2, §4–§6) through the API on PostgreSQL, plus the exact-arithmetic
helpers. Names-hidden contributions appear only in a finalised season (D37, REP-H2/H3)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from fractions import Fraction
from uuid import UUID

import pytest

from tests.markets.test_b_forecasts import settle_via_proposal
from tests.markets.test_b_predictions import five, forecast, make_market, predict
from tests.markets.world import YAP, Member, World
from yapbet.markets import boards

pytestmark = pytest.mark.db

BASE = "/api/v1/communities"


def play(w: World, who: tuple[Member, ...], cid: UUID, visibility: str) -> None:
    alice, bob, carol, dave, _erin = who
    m = make_market(w, alice, cid, visibility=visibility)
    assert predict(bob, m.id, "YES", 10 * YAP, probability=80).status_code == 201
    assert predict(carol, m.id, "NO", 10 * YAP, probability=30).status_code == 201
    assert forecast(dave, m.id, 60).status_code == 201  # zero-stake
    settle_via_proposal(w, alice, m, "YES")


def test_results_and_forecasting_boards_open_market(world: World) -> None:
    w = world
    people, cid = five(w)
    alice, bob, carol, dave, _erin = people
    play(w, tuple(people), cid, "OPEN")
    r = bob.get(f"{BASE}/{cid}/leaderboards/results")
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["finalised"] is False and data["season"]["status"] == "CURRENT"
    mid = {n: w.member_id(cid, m) for n, m in zip(("Alice", "Bob", "Carol", "Dave", "Erin"), people, strict=True)}
    name = {v: k for k, v in mid.items()}
    rows = {name[x["member"]["member_id"]]: x for x in data["rows"]}
    assert set(rows) == {"Bob", "Carol"}
    assert rows["Bob"]["figures"] == {"net": str(10 * YAP), "items": 1, "staked": str(10 * YAP), "corrections": "0"}
    assert rows["Carol"]["figures"]["net"] == str(-10 * YAP)
    assert [x["rank"] for x in data["rows"]] == [1, 2]
    assert rows["Bob"]["member"]["is_me"] is True and rows["Carol"]["member"]["is_me"] is False
    assert {name[x["member_id"]] for x in data["unlisted"]} == {"Alice", "Dave", "Erin"}  # zero-stake: no item (§4.1)
    f = carol.get(f"{BASE}/{cid}/leaderboards/forecasting")
    assert f.status_code == 200, f.text
    fd = f.json()["data"]
    assert fd["rows"] == []  # fewer than 10 scored forecasts: nobody is listed
    ns = {name[x["member"]["member_id"]]: x["n"] for x in fd["unlisted"]}
    assert ns == {"Bob": 1, "Carol": 1, "Dave": 1, "Alice": 0, "Erin": 0}  # the zero-stake forecast counts (D47)
    assert [x["n"] for x in fd["unlisted"]] == [1, 1, 1, 0, 0]  # n descending
    assert alice.get(f"{BASE}/{cid}/seasons").status_code == 200
    assert dave.get(f"{BASE}/{cid}/leaderboards/results", season="2999-Q1").status_code == 404


def test_names_hidden_contributions_only_in_a_finalised_season(world: World) -> None:
    w = world
    people, cid = five(w)
    play(w, tuple(people), cid, "NAMES_HIDDEN")
    bob = people[1]
    name = {w.member_id(cid, m): n for n, m in zip(("Alice", "Bob", "Carol", "Dave", "Erin"), people, strict=True)}
    live = bob.get(f"{BASE}/{cid}/leaderboards/results").json()["data"]
    assert live["rows"] == [] and len(live["unlisted"]) == 5  # nothing moved: live boards exclude hidden items
    assert bob.get(f"{BASE}/{cid}/leaderboards/forecasting").json()["data"]["unlisted"][0]["n"] == 0
    with w.tx() as tx:
        now = tx.now()
        season = boards.span_of(now)
        later = season.ends + timedelta(hours=25)
        k = w.settings.member_id_key
        assert k is not None
        done = boards.results_board(tx, k, cid, bob.user_id, later, season=season.id)
        assert done["finalised"] is True and done["season"]["status"] == "FINALISED"
        assert {name[r["member"]["member_id"]]: r["figures"]["net"] for r in done["rows"]} == {
            "Bob": str(10 * YAP), "Carol": str(-10 * YAP)}  # fmt: skip
        ended = boards.results_board(tx, k, cid, bob.user_id, season.ends + timedelta(hours=1), season=season.id)
        assert ended["finalised"] is False and ended["rows"] == []  # ENDED but not yet finalised (24 h)
        fin = boards.forecasting_board(tx, k, cid, bob.user_id, later, season=season.id)
        assert {name[x["member"]["member_id"]]: x["n"] for x in fin["unlisted"]}["Dave"] == 1


def test_non_members_and_bad_queries(world: World) -> None:
    w = world
    people, cid = five(w)
    outsider = w.member("Zed")
    for path in ("/leaderboards/results", "/leaderboards/forecasting", "/seasons"):
        assert outsider.get(f"{BASE}/{cid}{path}").status_code == 404
        assert outsider.get(f"{BASE}/{cid}{path}", bogus="1").status_code == 404  # 404 precedes query validation
    bad = people[0].get(f"{BASE}/{cid}/leaderboards/results", season="2026Q4")
    assert bad.status_code == 400
    assert people[0].get(f"{BASE}/{cid}/leaderboards/results", bogus="1").status_code == 400


def test_seasons_listing_and_paging(world: World) -> None:
    w = world
    people, cid = five(w)
    r = people[0].get(f"{BASE}/{cid}/seasons")
    data = r.json()["data"]
    assert len(data) == 1 and data[0]["status"] == "CURRENT" and data[0]["season_id"] == boards.span_of(w.now()).id


def test_season_arithmetic_and_exact_helpers() -> None:
    s = boards.parse_season("2026-Q4")
    assert (s.starts, s.ends) == (datetime(2026, 10, 1, tzinfo=UTC), datetime(2027, 1, 1, tzinfo=UTC))
    assert s.previous().id == "2026-Q3" and boards.parse_season("2026-Q1").previous().id == "2025-Q4"
    assert boards.span_of(datetime(2026, 12, 31, 23, 59, tzinfo=UTC)).id == "2026-Q4"
    assert s.status(datetime(2026, 12, 4, tzinfo=UTC)) == "CURRENT"
    assert s.status(datetime(2027, 1, 1, 23, tzinfo=UTC)) == "ENDED"
    assert s.status(datetime(2027, 1, 2, tzinfo=UTC)) == "FINALISED"
    assert boards._display(Fraction(1234, 10000)) == "0.123" and boards._display(Fraction(1235, 10000)) == "0.124"
    assert boards._display(Fraction(1)) == "1.000"
    assert [boards._tier(t * 100, 10) for t in (119, 120, 199, 200, 269, 270)] == [
        "SHARP", "SOLID", "SOLID", "COINFLIP", "COINFLIP", "OFF_TARGET"]  # fmt: skip
    ranked = boards._rank([1, 1, 2, 3, 3], lambda x: x)
    assert [(r, s) for r, s, _ in ranked] == [(1, True), (1, True), (3, False), (4, True), (4, True)]
