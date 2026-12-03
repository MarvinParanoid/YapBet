"""Stream C (M1.6): market reads through the API on real PostgreSQL 18 — ``listMarkets`` keyset cursors in every view
(T-API-05, PG-1…PG-5), the ``PENDING_CONSENT`` view (D69, api.md §8.2), the names-hidden market, settlement and
dispute views (PRV-API1, PRV-S1, PRV-C3, D63), the caller's own data, and the cache rules (OC-7, PE-5)."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from uuid import UUID, uuid4

import pytest
from psycopg_pool import ConnectionPool

from tests.markets.world import (
    YAP,
    Member,
    World,
    make_world,
)
from tests.privacy import scenario as s
from tests.support.testdb import TestDatabase

pytestmark = pytest.mark.db


@pytest.fixture
def world(db: TestDatabase, app_pool: ConnectionPool) -> Iterator[World]:
    yield from make_world(db, app_pool)


VIEWS = ("OPEN", "CLOSING_SOON", "BEING_RESOLVED", "RESOLVED", "MINE", "PENDING_CONSENT")


def _ids(m: Member, cid: UUID, view: str, limit: int = 2) -> list[str]:
    out: list[str] = []
    cursor = None
    while True:
        params: dict[str, Any] = {"view": view, "limit": limit}
        if cursor:
            params["cursor"] = cursor
        resp = m.get(f"/api/v1/communities/{cid}/markets", **params)
        assert resp.status_code == 200, resp.text
        out += [x["market_id"] for x in resp.json()["data"]]
        cursor = resp.json()["next_cursor"]
        if cursor is None:
            return out


def test_t_api_05_market_cursors_are_stable_under_concurrent_inserts_and_bound_to_user_and_view(world: World) -> None:
    c = s.cast(world)
    made = [s.open_market(world, c.creator, c.cid, close_in=(30 + 10 * i) * 60) for i in range(5)]
    first = c.plain.get(f"/api/v1/communities/{c.cid}/markets", view="OPEN", limit=2).json()
    seen = [x["market_id"] for x in first["data"]]
    later = [s.open_market(world, c.creator, c.cid, close_in=(200 + i) * 60) for i in range(2)]
    earlier = s.open_market(world, c.creator, c.cid, close_in=20 * 60)  # sorts before the cursor: not a gap
    cursor = first["next_cursor"]
    while cursor:
        page = c.plain.get(f"/api/v1/communities/{c.cid}/markets", view="OPEN", limit=2, cursor=cursor).json()
        seen += [x["market_id"] for x in page["data"]]
        cursor = page["next_cursor"]
    assert len(seen) == len(set(seen))
    assert [str(m) for m in made] == seen[:5] and set(seen[5:]) == {str(m) for m in later}
    assert str(earlier) not in seen
    for wrong in (
        c.x.get(f"/api/v1/communities/{c.cid}/markets", view="OPEN", cursor=first["next_cursor"]),  # another user
        c.plain.get(f"/api/v1/communities/{c.cid}/markets", view="MINE", cursor=first["next_cursor"]),  # another view
        c.plain.get(f"/api/v1/communities/{c.cid}/markets", view="OPEN", cursor=first["next_cursor"][:-2] + "AA"),
    ):
        assert wrong.status_code == 400 and wrong.json()["code"] == "INVALID_CURSOR"
    world.advance_clock(25 * 3600)
    expired = c.plain.get(f"/api/v1/communities/{c.cid}/markets", view="OPEN", cursor=first["next_cursor"])
    assert expired.status_code == 400 and expired.json()["code"] == "INVALID_CURSOR"
    world.check_invariants = True


def test_views_order_and_membership_of_each_view(world: World) -> None:
    c = s.cast(world)
    soon = s.open_market(world, c.creator, c.cid, close_in=60 * 60)
    late = s.open_market(world, c.x, c.cid, close_in=48 * 3600)
    nh, _ = s.names_hidden_market(world, c.creator, c.cid, resolver=c.resolver, close_in=30 * 3600)
    assert s.forecast(c.y, nh, 30).status_code == 201  # a zero-stake forecast makes the market "mine"
    assert _ids(c.plain, c.cid, "OPEN") == [str(soon), str(nh), str(late)]  # close_at ascending
    assert _ids(c.plain, c.cid, "CLOSING_SOON") == [str(soon)]
    assert _ids(c.x, c.cid, "MINE") == [str(late)]
    assert _ids(c.y, c.cid, "MINE") == [str(nh)]
    assert _ids(c.creator, c.cid, "MINE") == [str(nh), str(soon)]  # created_at descending
    assert _ids(c.plain, c.cid, "MINE") == []
    bad = c.plain.get(f"/api/v1/communities/{c.cid}/markets", view="POPULAR")
    assert bad.status_code == 400
    assert c.outsider.get(f"/api/v1/communities/{c.cid}/markets", view="POPULAR").status_code == 404  # 404 first


def test_pending_consent_markets_reach_only_creator_and_subject_in_every_view(world: World) -> None:
    c = s.cast(world)
    question = "Will the subject agree to this private question?"
    pending, _ = s.pending_consent_market(world, c.creator, c.subject, c.cid, question=question)
    for who in (c.creator, c.subject):
        assert _ids(who, c.cid, "PENDING_CONSENT") == [str(pending)]
        view = who.get(f"/api/v1/markets/{pending}").json()["data"]
        assert view["status"] == "PENDING_CONSENT" and view["question"] == question
        assert view["consent_deadline"] is not None and view["opened_at"] is None
        assert view["subject"]["member_id"] == world.member_id(c.cid, c.subject)
    assert "CONSENT" in c.subject.get(f"/api/v1/markets/{pending}").json()["data"]["actions"]
    assert c.creator.get(f"/api/v1/markets/{pending}").json()["data"]["actions"] == ["WITHDRAW"]
    unknown = c.plain.get(f"/api/v1/markets/{uuid4()}")
    for who in (c.plain, c.admin, c.resolver, c.x, c.outsider):
        hidden = who.get(f"/api/v1/markets/{pending}")
        assert hidden.status_code == 404 and hidden.json()["detail"] == unknown.json()["detail"]
        assert set(hidden.json()) == set(unknown.json())
        for view in VIEWS:
            if who is not c.outsider:
                assert str(pending) not in _ids(who, c.cid, view)
                assert question not in who.get(f"/api/v1/communities/{c.cid}/markets", view=view).text
        for sub in ("settlement", "dispute", "comments", "predictions"):
            assert who.get(f"/api/v1/markets/{pending}/{sub}").status_code == 404


def test_names_hidden_view_shows_own_data_only(world: World) -> None:
    c = s.cast(world)
    mid, _ = s.names_hidden_market(world, c.creator, c.cid, resolver=c.resolver, reviewer=c.reviewer)
    assert s.predict(c.x, mid, "YES", s.STAKES["x"], probability=62).status_code == 201
    assert s.forecast(c.x, mid, 71).status_code == 201
    assert s.forecast(c.y, mid, 33).status_code == 201
    x = c.x.get(f"/api/v1/markets/{mid}").json()["data"]
    assert x["visibility"] == "NAMES_HIDDEN" and "pool" not in x
    assert x["my_position"]["total_stake"] == str(s.STAKES["x"]) and x["my_position"]["current_probability"] == 71
    assert x["my_zero_stake_forecast"] is None
    y = c.y.get(f"/api/v1/markets/{mid}").json()["data"]
    assert y["my_position"] is None and y["my_zero_stake_forecast"]["current_probability"] == 33
    assert "REVISE_FORECAST" in y["actions"]
    other = c.plain.get(f"/api/v1/markets/{mid}").json()["data"]
    assert other["my_position"] is None and other["my_zero_stake_forecast"] is None
    assert "FORECAST" in other["actions"]
    reviewer = c.reviewer.get(f"/api/v1/markets/{mid}").json()["data"]
    assert "PREDICT" not in reviewer["actions"]  # PRV-R2: a public role, not a hidden fact
    for v in (x, y, other):
        assert set(v["aggregates"]) == {"shown", "as_of", "final"}
        assert "resolver_has_position" not in v  # the policy does not let the resolver predict


def test_resolver_disclosure_comes_from_the_batch_only(world: World) -> None:
    """PRV-API3: with ``resolver_may_predict`` the market discloses whether the resolver has a position — at the next
    batch, never immediately."""
    c = s.cast(world, resolver_may_predict=True)
    mid, _ = s.names_hidden_market(world, c.creator, c.cid, resolver=c.resolver)
    s.to_next_boundary(world)
    s.run_aggregates(world)
    assert c.plain.get(f"/api/v1/markets/{mid}").json()["data"]["resolver_has_position"] is False
    resp = s.predict(c.resolver, mid, "YES", 2 * YAP)
    assert resp.status_code == 201, resp.text  # resolver_may_predict (stream B, integrated)
    assert c.plain.get(f"/api/v1/markets/{mid}").json()["data"]["resolver_has_position"] is False
    s.to_next_boundary(world)
    s.run_aggregates(world)
    assert c.plain.get(f"/api/v1/markets/{mid}").json()["data"]["resolver_has_position"] is True


def _settle(world: World, c: s.Cast, mid: UUID, outcome: str = "YES") -> None:
    world.advance_clock(3 * 3600 + 60)
    world.run_worker()
    resp = s.propose(c.resolver, mid, outcome)
    assert resp.status_code in (200, 201), resp.text
    world.advance_clock(2 * 86400)
    world.run_worker()
    assert world.scalar("SELECT status FROM market WHERE id = %s", mid) == "SETTLED"


def test_names_hidden_settlement_shows_the_own_line_and_the_final_batch(world: World) -> None:
    c = s.cast(world)
    mid, _ = s.names_hidden_market(world, c.creator, c.cid, resolver=c.resolver)
    for who, side, stake in ((c.x, "YES", s.STAKES["x"]), (c.z, "NO", s.STAKES["z"]), (c.v, "YES", s.STAKES["v"])):
        assert s.predict(who, mid, side, stake).status_code == 201
    _settle(world, c, mid)
    x = c.x.get(f"/api/v1/markets/{mid}/settlement").json()["data"]
    assert x["visibility"] == "NAMES_HIDDEN" and "lines" not in x and "totals" not in x
    assert x["my_line"]["staked"] == str(s.STAKES["x"]) and x["my_line"]["outcome"] == "WON"
    plain = c.plain.get(f"/api/v1/markets/{mid}/settlement").json()["data"]
    assert plain["my_line"] is None and plain["aggregates"] == x["aggregates"] and plain["aggregates"]["final"]
    z = c.z.get(f"/api/v1/markets/{mid}/settlement").json()["data"]
    assert z["my_line"]["outcome"] == "LOST" and z["my_line"]["payout"] == "0"
    assert c.x.get(f"/api/v1/markets/{mid}").json()["data"]["my_position"]["outcome"] == "WON"


def test_names_hidden_dispute_names_claimants_by_pseudonym(world: World) -> None:
    c = s.cast(world)
    mid, _ = s.names_hidden_market(world, c.creator, c.cid, resolver=c.resolver, reviewer=c.reviewer)
    for who, side in ((c.x, "NO"), (c.z, "YES"), (c.v, "YES")):
        assert s.predict(who, mid, side, 2 * YAP).status_code == 201
    world.advance_clock(3 * 3600 + 60)
    world.run_worker()
    assert s.propose(c.resolver, mid, "YES").status_code in (200, 201)
    body = {"ground": "WRONG_OUTCOME", "reason": "It did not happen.",
            "evidence": [{"kind": "NOTE", "text": "See the chat."}]}  # fmt: skip
    resp = c.x.post(f"/api/v1/markets/{mid}/disputes", body)
    assert resp.status_code in (200, 201), resp.text  # names-hidden openDispute (stream B, integrated)
    label = world.scalar("SELECT label FROM market_pseudonym WHERE market_id = %s AND user_id = %s", mid, c.x.user_id)
    for viewer, mine in ((c.plain, False), (c.x, True), (c.reviewer, False)):
        d = viewer.get(f"/api/v1/markets/{mid}/dispute").json()["data"]
        assert d["visibility"] == "NAMES_HIDDEN" and "votes" not in d
        claim = d["claims"][0]
        assert claim["claimant"] == {"author_kind": "PSEUDONYM", "pseudonym": label} and claim["is_mine"] is mine
        assert claim["evidence"][0]["added_by"] == {"author_kind": "PSEUDONYM", "pseudonym": label}
        assert d["decider"]["reviewer"]["member_id"] == world.member_id(c.cid, c.reviewer)


def test_reads_carry_no_cache_validators_and_are_never_shared(world: World) -> None:
    """OC-7, PE-5, D72: ``Cache-Control: no-store``, no ``ETag``/``Last-Modified``/``Vary`` games on any C read."""
    c = s.cast(world)
    mid, _ = s.names_hidden_market(world, c.creator, c.cid, resolver=c.resolver)
    paths = [
        f"/api/v1/markets/{mid}",
        f"/api/v1/markets/{mid}/comments",
        f"/api/v1/markets/{mid}/settlement",
        f"/api/v1/communities/{c.cid}/markets",
        f"/api/v1/communities/{c.cid}/activity",
    ]
    for p in paths:
        resp = c.plain.get(p)
        assert resp.status_code == 200, (p, resp.text)
        assert resp.headers["cache-control"] == "no-store"
        assert "etag" not in resp.headers and "last-modified" not in resp.headers
    assert c.plain.get(f"/api/v1/markets/{mid}/dispute").headers["cache-control"] == "no-store"  # 404 too
