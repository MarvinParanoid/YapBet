"""Stream C (M1.6): ``listCommunityActivity`` through the API on real PostgreSQL 18 (D72, PRV-F1/F2, T-PRV-02 part,
T-API-05): Open markets with named actions, names-hidden markets with only opened/closed/settled system items, public
event times only, newest first with keyset cursors."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from uuid import UUID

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


def _feed(m: Member, cid: UUID, limit: int = 3) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    cursor = None
    while True:
        params: dict[str, Any] = {"limit": limit}
        if cursor:
            params["cursor"] = cursor
        resp = m.get(f"/api/v1/communities/{cid}/activity", **params)
        assert resp.status_code == 200, resp.text
        out += resp.json()["data"]
        cursor = resp.json()["next_cursor"]
        if cursor is None:
            return out


def _market_items(feed: list[dict[str, Any]], mid: UUID) -> list[dict[str, Any]]:
    return [i for i in feed if i["ref"]["id"] == str(mid) or i["ref"]["type"] == "COMMENT"]


def test_open_market_activity_names_members_newest_first(world: World) -> None:
    c = s.cast(world)
    mid = s.open_market(world, c.creator, c.cid, close_in=20 * 60)
    world.advance_clock(1)
    assert s.predict(c.x, mid, "YES", 2 * YAP).status_code == 201
    world.advance_clock(1)
    assert s.comment(c.y, mid, "nice").status_code == 201
    world.advance_clock(30 * 60)
    world.run_worker()
    feed = _feed(c.plain, c.cid)
    kinds = [i["kind"] for i in _market_items(feed, mid)]
    assert kinds == ["MARKET_CLOSED", "COMMENTED", "PREDICTED", "MARKET_OPENED"]
    by = {i["kind"]: i for i in feed}
    assert by["PREDICTED"]["actor"]["member_id"] == world.member_id(c.cid, c.x) and by["PREDICTED"]["side"] == "YES"
    assert by["COMMENTED"]["actor"]["member_id"] == world.member_id(c.cid, c.y)
    assert by["MARKET_OPENED"]["actor"]["member_id"] == world.member_id(c.cid, c.creator)
    assert "actor" not in by["MARKET_CLOSED"]
    m = world.rows("SELECT close_at FROM market WHERE id = %s", mid)[0][0]
    assert by["MARKET_CLOSED"]["at"] == s.iso(m)  # the public close time, not when the worker applied it
    assert len([i for i in feed if i["kind"] == "MEMBER_JOINED"]) == 11
    ats = [i["at"] for i in feed]
    assert ats == sorted(ats, reverse=True) and len({i["activity_id"] for i in feed}) == len(feed)


def test_t_prv_02_names_hidden_markets_contribute_only_opened_closed_settled(world: World) -> None:
    c = s.cast(world)
    mid, _ = s.names_hidden_market(world, c.creator, c.cid, resolver=c.resolver)
    before = _feed(c.plain, c.cid)
    for who, side in ((c.x, "YES"), (c.z, "NO"), (c.v, "YES")):
        assert s.predict(who, mid, side, 2 * YAP, probability=55).status_code == 201
    assert s.forecast(c.x, mid, 70).status_code == 201
    assert s.forecast(c.y, mid, 20).status_code == 201
    assert s.comment(c.x, mid, "hidden comment").status_code == 201
    assert _feed(c.plain, c.cid) == before  # nothing per prediction, forecast or comment (PRV-F1)
    assert [i["activity_id"] for i in _feed(c.x, c.cid)] == [i["activity_id"] for i in before]  # nor for X (PRV-F2)
    world.advance_clock(3 * 3600 + 60)
    world.run_worker()
    assert s.propose(c.resolver, mid, "YES").status_code in (200, 201)
    world.advance_clock(2 * 86400)
    world.run_worker()
    items = _market_items(_feed(c.plain, c.cid), mid)
    assert [i["kind"] for i in items] == ["MARKET_SETTLED", "MARKET_CLOSED", "MARKET_OPENED"]
    assert all("actor" not in i and "side" not in i for i in items)
    for viewer in (c.x, c.creator, c.resolver):  # the same for participants and roles
        assert _market_items(_feed(viewer, c.cid), mid) == items
    kinds = world.rows(
        """SELECT entry_type FROM log_entry WHERE community_id = %s AND idx > (SELECT idx FROM log_entry
            WHERE community_id = %s AND entry_type = 'MARKET_OPENED' AND source_id = %s) ORDER BY idx""",
        c.cid, c.cid, mid,
    )  # fmt: skip
    assert [k[0] for k in kinds] == ["MARKET_CLOSED", "RESOLUTION_PROPOSED", "MARKET_SETTLED"]


def test_activity_is_members_only_and_bound_cursors(world: World) -> None:
    c = s.cast(world)
    assert c.outsider.get(f"/api/v1/communities/{c.cid}/activity").status_code == 404
    s.leave(c)
    assert c.leaver.get(f"/api/v1/communities/{c.cid}/activity").status_code == 404
    page = c.plain.get(f"/api/v1/communities/{c.cid}/activity", limit=2).json()
    other = c.x.get(f"/api/v1/communities/{c.cid}/activity", cursor=page["next_cursor"])
    assert other.status_code == 400 and other.json()["code"] == "INVALID_CURSOR"
    assert c.plain.get(f"/api/v1/communities/{c.cid}/activity", kind="PREDICTED").status_code == 400


def test_t_api_05_activity_cursor_under_concurrent_inserts(world: World) -> None:
    c = s.cast(world)
    first = c.plain.get(f"/api/v1/communities/{c.cid}/activity", limit=4).json()
    seen = [i["activity_id"] for i in first["data"]]
    world.advance_clock(1)
    mid = s.open_market(world, c.creator, c.cid)  # newer than the cursor: appears only on a fresh first page
    cursor = first["next_cursor"]
    while cursor:
        page = c.plain.get(f"/api/v1/communities/{c.cid}/activity", limit=4, cursor=cursor).json()
        seen += [i["activity_id"] for i in page["data"]]
        cursor = page["next_cursor"]
    assert len(seen) == len(set(seen)) == 11  # every MEMBER_JOINED that existed, no duplicates
    assert _feed(c.plain, c.cid)[0]["ref"]["id"] == str(mid)
