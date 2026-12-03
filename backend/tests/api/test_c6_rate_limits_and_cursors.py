"""Stream C (M1.6): the market rate limits across the operations of streams A, B and C (T-SEC-59: ``429`` with
``Retry-After`` and ``params.retry_after_seconds``, nothing applied, the ``Idempotency-Key`` not consumed), the
permission-matrix row 24 (T-SEC-57), the own-list cursors of stream B under concurrent inserts (T-API-05) and 20 mixed
concurrent market actions with a gap-free community log (T-CONC-08). Cases whose operation or limit is not in the tree
yet are ``xfail`` (pending stream A/B)."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from typing import Any
from uuid import uuid4

import pytest
from psycopg_pool import ConnectionPool

from tests.markets.world import (
    YAP,
    Member,
    World,
    make_world,
    market_body,
)
from tests.privacy import leak
from tests.privacy import scenario as s
from tests.support import leak_crawler as lc
from tests.support.testdb import TestDatabase

pytestmark = pytest.mark.db


@pytest.fixture
def world(db: TestDatabase, app_pool: ConnectionPool) -> Iterator[World]:
    yield from make_world(db, app_pool)


def _refused_then_key_unused(world: World, send: Any, wait: int) -> None:
    """The refused request is ``429`` and its key is not consumed: after the window the same key applies."""
    key = uuid4()
    refused = send(key)
    assert refused.status_code == 429 and refused.json()["code"] == "RATE_LIMITED", refused.text
    retry = int(refused.headers["Retry-After"])
    assert 1 <= retry <= wait + 1 and refused.json()["params"]["retry_after_seconds"] == retry
    world.advance_clock(retry)
    again = send(key)
    assert again.status_code in (200, 201) and "Idempotent-Replayed" not in again.headers, again.text


def _fresh_window(world: World, seconds: int) -> None:
    now = world.now()
    world.advance_clock(seconds - (now.timestamp() % seconds) + 0.5)


def test_t_sec_59_create_market_10_per_member_and_community_per_day(world: World) -> None:
    c = s.cast(world)
    _fresh_window(world, 86400)
    for i in range(10):
        s.open_market(world, c.x, c.cid, question=f"Question number {i}?")
    body = s._declared(market_body(world, c.cid, question="The eleventh question?"))
    resp = c.x.post(f"/api/v1/communities/{c.cid}/markets", body)
    assert resp.status_code == 429, resp.text
    _refused_then_key_unused(world, lambda key: c.x.post(f"/api/v1/communities/{c.cid}/markets",
                                                         s._declared(market_body(world, c.cid, question="Is this the twelfth question?")),
                                                         key=key), 86400)  # fmt: skip


def test_t_sec_59_predictions_60_per_minute(world: World) -> None:
    c = s.cast(world)
    mid = s.open_market(world, c.creator, c.cid, close_in=3 * 3600)
    _fresh_window(world, 60)
    for i in range(60):
        resp = s.predict(c.x, mid, "YES", YAP)
        assert resp.status_code == 201, (i, resp.text)
    resp = s.predict(c.x, mid, "YES", YAP)
    assert resp.status_code == 429, resp.text
    body = {"side": "YES", "stake": str(YAP)}
    _refused_then_key_unused(world, lambda key: c.x.post(f"/api/v1/markets/{mid}/predictions", body, key=key), 60)


def test_t_sec_59_forecast_revisions_30_per_hour_per_market(world: World) -> None:
    c = s.cast(world)
    mid, _ = s.names_hidden_market(world, c.creator, c.cid, resolver=c.resolver)
    _fresh_window(world, 3600)
    assert s.forecast(c.y, mid, 10).status_code == 201
    for i in range(29):
        assert s.forecast(c.y, mid, 11 + i, declare=None).status_code == 201
    resp = s.forecast(c.y, mid, 50, declare=None)
    assert resp.status_code == 429, resp.text
    body = {"probability": 51}
    _refused_then_key_unused(world, lambda key: c.y.post(f"/api/v1/markets/{mid}/forecast-revisions", body, key=key),
                             3600)  # fmt: skip


def test_t_sec_57_row_24_open_market_identities_for_every_member_role_not_for_staff(world: World) -> None:
    c = s.cast(world)
    mid = s.open_market(world, c.creator, c.cid, resolver=c.resolver, reviewer=c.reviewer)
    assert s.predict(c.x, mid, "YES", 2 * YAP).status_code == 201
    member_id = world.member_id(c.cid, c.x)
    for who in (c.creator, c.admin, c.resolver, c.reviewer, c.plain, c.subject, c.x):
        rows = who.get(f"/api/v1/markets/{mid}/predictions").json()["data"]
        assert [r["member"]["member_id"] for r in rows] == [member_id]
    for role in ("OPERATOR", "MODERATOR"):  # c1: only through the staff console within a case (not a member route)
        assert leak.staff_member(world, role).get(f"/api/v1/markets/{mid}/predictions").status_code == 404
    assert c.outsider.get(f"/api/v1/markets/{mid}/predictions").status_code == 404


def _pages(m: Member, path: str, limit: int, first: dict[str, Any] | None = None) -> list[str]:
    out: list[str] = []
    page = first or m.get(path, limit=limit).json()
    while True:
        out += [str(x.get("receipt_id") or x.get("market", {}).get("market_id") or x) for x in page["data"]]
        if page["next_cursor"] is None:
            return out
        page = m.get(path, limit=limit, cursor=page["next_cursor"]).json()


@pytest.mark.parametrize("path", ["/api/v1/users/me/receipts", "/api/v1/users/me/predictions"])
def test_t_api_05_own_lists_are_stable_under_concurrent_inserts(world: World, path: str) -> None:
    assert path in lc.get_routes(world.app), f"{path} is not mounted"
    c = s.cast(world)
    markets = [s.open_market(world, c.creator, c.cid, close_in=3 * 3600) for _ in range(4)]
    for mid in markets:
        assert s.predict(c.x, mid, "YES", YAP).status_code == 201
        world.advance_clock(1)
    resp = c.x.get(path, limit=2)
    assert resp.status_code == 200, resp.text
    first = resp.json()
    later = s.open_market(world, c.creator, c.cid, close_in=3 * 3600)
    assert s.predict(c.x, later, "YES", YAP).status_code == 201  # newer: before the cursor in a newest-first list
    seen = _pages(c.x, path, 2, first)
    assert len(seen) == len(set(seen)) == 4
    assert c.y.get(path, cursor=first["next_cursor"]).status_code == 400  # bound to the user
    assert all(str(c.y.user_id) not in c.y.get(path).text for _ in (0,))
    assert c.y.get(path).json()["data"] == []  # nobody else's rows


def test_t_conc_08_twenty_mixed_market_actions_leave_a_gap_free_log(world: World) -> None:
    c = s.cast(world)
    open_mid = s.open_market(world, c.creator, c.cid, close_in=3 * 3600)
    hidden, _ = s.names_hidden_market(world, c.creator, c.cid, resolver=c.resolver)
    seed = s.comment(c.y, open_mid, "to hide").json()["data"]["comment_id"]
    start = int(world.scalar("SELECT max(idx) FROM log_entry WHERE community_id = %s", c.cid))
    actors = [world.second_client(m) for m in (c.x, c.z, c.v, c.plain, c.y)]
    actions: list[Any] = []
    for i in range(4):
        a = actors[i % 5]
        actions.append(lambda a=a: s.predict(a, open_mid, "YES", YAP))  # PREDICTION_ACCEPTED
        actions.append(lambda a=a, i=i: s.predict(a, hidden, "NO" if i % 2 else "YES", YAP))  # no entry
        actions.append(lambda a=a, i=i: s.comment(a, hidden, f"c{i}"))  # no entry
        actions.append(lambda a=a, i=i: s.comment(a, open_mid, f"o{i}"))  # no entry
    actions.append(lambda: s.open_market(world, c.admin, c.cid))  # MARKET_OPENED
    actions.append(lambda: c.admin.post(f"/api/v1/markets/{open_mid}/comments/{seed}/hide", {"reason": "r"}))
    actions.append(lambda: s.forecast(world.second_client(c.subject), hidden, 50))
    actions.append(lambda: s.open_market(world, c.creator, c.cid))
    assert len(actions) == 20
    barrier = threading.Barrier(len(actions))
    results: list[Any] = [None] * len(actions)

    def run(i: int) -> None:
        barrier.wait(10)
        results[i] = actions[i]()

    threads = [threading.Thread(target=run, args=(i,)) for i in range(len(actions))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    codes = [getattr(r, "status_code", 201) for r in results]
    assert all(code in (200, 201) for code in codes), codes
    idx = [int(r[0]) for r in world.rows("SELECT idx FROM log_entry WHERE community_id = %s AND idx > %s ORDER BY idx",
                                         c.cid, start)]  # fmt: skip
    assert idx == list(range(start + 1, start + 1 + len(idx)))
    types = sorted(r[0] for r in world.rows("SELECT entry_type FROM log_entry WHERE community_id = %s AND idx > %s",
                                            c.cid, start))  # fmt: skip
    assert types == sorted(["PREDICTION_ACCEPTED"] * 4 + ["MARKET_OPENED"] * 2 + ["MODERATION_ACTION"])
    linked = world.scalar(
        """SELECT count(*) FROM log_entry e JOIN log_entry p ON p.community_id = e.community_id AND p.idx = e.idx - 1
            WHERE e.community_id = %s AND e.idx > %s AND e.prev_hash = p.entry_hash""",
        c.cid, start,
    )  # fmt: skip
    assert int(linked) == len(idx)  # the hash chain links every new entry to its predecessor
