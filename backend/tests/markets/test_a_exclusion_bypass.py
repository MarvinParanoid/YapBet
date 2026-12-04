"""PF-01 / PF-02: an exclusion cannot be bypassed — every participation route (stake, zero-stake forecast, revision,
dispute claim and vote), a replay of a refused request with its stored idempotency key, and concurrent requests all
stay refused and leave no trace. Comments stay allowed."""

from __future__ import annotations

import threading
from typing import Any
from uuid import UUID, uuid4, uuid7

import pytest

from tests.markets.a18_support import dispute, propose, vote
from tests.markets.a18_support import vworld as world  # noqa: F401  (shared world plus the vote router)
from tests.markets.s0_support import Cast, cast, close_market, make_market, place, refresh
from tests.markets.test_b_predictions import forecast, predict
from tests.markets.world import YAP, Member, World
from yapbet.markets import core, exclusions

pytestmark = pytest.mark.db

REASON = {"reason": "EXCLUDED_BY_CREATOR"}


def excluded_market(w: World, c: Cast, who: list[Member]) -> core.Market:
    """A market (creator Alice) whose creator excluded ``who`` at creation, before any position exists."""
    m = make_market(w, c.alice, c.cid)
    with w.tx() as tx:
        exclusions.record(tx, market_id=m.id, community_id=c.cid, user_ids=[x.user_id for x in who], t=tx.now())
    return m


def traces(w: World, m: core.Market, user: UUID) -> int:
    return sum(
        int(w.scalar(f"SELECT count(*) FROM {table} WHERE market_id = %s AND user_id = %s", m.id, user))
        for table in ("prediction", "forecast_revision")
    )


def refused(r: Any) -> None:
    assert r.status_code == 403 and r.json()["code"] == "NOT_ELIGIBLE" and r.json()["params"] == REASON, r.text


def test_every_participation_route_refuses_an_excluded_member(world: World) -> None:
    w = world
    c = cast(w)
    m = excluded_market(w, c, [c.erin])
    for side in ("YES", "NO"):  # placePrediction, with and without a stated probability
        refused(predict(c.erin, m.id, side, YAP))
        refused(predict(c.erin, m.id, side, YAP, probability=40))
        refused(predict(c.erin, m.id, side, YAP, declaration=None))  # before the influence declaration check
    for p in (1, 50, 99):  # forecast submit and every later revision, zero-stake
        refused(forecast(c.erin, m.id, p))
        refused(forecast(c.erin, m.id, p, declaration="YES"))
    refused(forecast(c.erin, m.id, 50, declaration=None))
    assert traces(w, m, c.erin.user_id) == 0
    assert w.scalar("SELECT count(*) FROM market_pseudonym WHERE market_id = %s", m.id) == 0
    assert c.erin.post(f"/api/v1/markets/{m.id}/comments", {"text": "Still allowed to comment."}).status_code == 201
    place(m, c.bob, "YES", 30 * YAP)  # the others take part normally
    assert forecast(c.dave, m.id, 55).status_code == 201


def test_an_excluded_member_cannot_open_or_join_a_dispute_or_vote(world: World) -> None:
    w = world
    c = cast(w)
    m = excluded_market(w, c, [c.erin])
    place(m, c.bob, "YES", 30 * YAP)
    place(m, c.carol, "NO", 20 * YAP)
    m = close_market(w, m)
    assert propose(c.alice, m, "NO").status_code == 201
    r = dispute(c.erin, m)  # not a participant, and excluded
    assert r.status_code >= 400, r.text
    assert w.scalar("SELECT count(*) FROM dispute_claim WHERE user_id = %s", c.erin.user_id) == 0
    assert dispute(c.bob, m).status_code == 201
    assert w.scalar("SELECT status FROM dispute WHERE market_id = %s", m.id) == "VOTING"
    refused_vote = vote(c.erin, m, "YES")
    assert refused_vote.status_code == 403 and refused_vote.json()["code"] == "NOT_ELIGIBLE", refused_vote.text
    assert w.scalar("SELECT count(*) FROM dispute_vote WHERE user_id = %s", c.erin.user_id) == 0
    assert vote(c.dave, m, "YES").status_code == 201  # an eligible member still votes
    assert refresh(w, m).id == m.id


def test_a_replay_of_a_refused_request_stays_refused(world: World) -> None:
    w = world
    c = cast(w)
    m = excluded_market(w, c, [c.erin])
    key = uuid7()
    first = predict(c.erin, m.id, "YES", YAP, key=key)
    refused(first)
    again = predict(c.erin, m.id, "YES", YAP, key=key)  # the same stored key
    refused(again)
    assert again.json()["code"] == first.json()["code"]
    fresh = predict(c.erin, m.id, "YES", YAP, key=uuid4())  # a new key does not help either
    refused(fresh)
    assert traces(w, m, c.erin.user_id) == 0


def test_concurrent_requests_of_an_excluded_member_all_stay_refused(world: World) -> None:
    w = world
    c = cast(w)
    m = excluded_market(w, c, [c.erin])
    results: list[Any] = []
    lock = threading.Lock()

    def fire(i: int) -> None:
        r = predict(c.erin, m.id, "YES", YAP) if i % 2 else forecast(c.erin, m.id, 10 + i)
        with lock:
            results.append(r)

    threads = [threading.Thread(target=fire, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(results) == 8
    for r in results:
        refused(r)
    assert traces(w, m, c.erin.user_id) == 0
    assert (
        w.scalar("SELECT balance FROM ledger_account WHERE user_id = %s AND kind = 'MEMBER'", c.erin.user_id)
        == 100 * YAP
    )
