"""Stream C (M1.8, D111): ``listNotifications`` and ``markNotificationsRead`` — own rows only, order, paging, filters,
validation, idempotent marking, reminders written on read, staff inbox for the report notice."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from tests.challenges.support import advance_to
from tests.markets.a_support import Staff, problem
from tests.markets.world import Member, World
from tests.moderation.support import report
from tests.notifications.support import cast, make_market, notes
from yapbet.notifications import inbox

pytestmark = pytest.mark.db


def listing(m: Member, **params: Any) -> dict[str, Any]:
    r = m.get("/api/v1/users/me/notifications", **params)
    assert r.status_code == 200, r.text
    out: dict[str, Any] = r.json()
    return out


def mark(m: Member, body: Any, key: Any = None) -> Any:
    return m.post("/api/v1/users/me/notifications/read", body, key=key)


def seed(w: World, n: int = 3) -> tuple[Any, Any]:
    c = cast(w)
    ms = [make_market(w, c.alice, c.cid) for _ in range(n)]
    with w.tx() as tx:
        for m in ms:
            inbox.resolution_proposed(tx, m.id)
    return c, ms


def test_list_is_own_newest_first_paged_and_filterable(world: World) -> None:
    w = world
    c, ms = seed(w)
    got = listing(c.bob)["data"]
    assert [n["ref"]["id"] for n in got] == [str(m.id) for m in reversed(ms)]  # newest first
    assert all(n["kind"] == "RESOLUTION_PROPOSED" and n["read_at"] is None for n in got)
    assert all(
        set(n) == {"notification_id", "kind", "created_at", "read_at", "community_id", "ref", "params"} for n in got
    )
    assert got[0]["community_id"] == str(c.cid) and got[0]["params"] == {"title": "Will the stream B suite pass?"}
    bob_ids = {n["notification_id"] for n in got}
    assert bob_ids.isdisjoint(n["notification_id"] for n in listing(c.carol)["data"])  # own rows only
    seen: list[str] = []
    cursor = None
    for _ in range(5):
        params: dict[str, Any] = {"limit": 1}
        if cursor:
            params["cursor"] = cursor
        page = listing(c.bob, **params)
        seen += [n["notification_id"] for n in page["data"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert seen == [n["notification_id"] for n in got]
    assert mark(c.bob, {"notification_ids": [got[0]["notification_id"]]}).json()["data"] == {
        "marked": 1,
        "unread_count": 2,
    }
    assert (
        len(listing(c.bob, unread_only="true")["data"]) == 2 and len(listing(c.bob, unread_only="false")["data"]) == 3
    )
    assert listing(c.bob)["data"][0]["read_at"] is not None
    cur = listing(c.bob, limit=1)["next_cursor"]
    assert c.carol.get("/api/v1/users/me/notifications", limit=1, cursor=cur).status_code == 400
    assert c.bob.get("/api/v1/users/me/notifications", limit=1, cursor=cur, unread_only="true").status_code == 400
    for bad in ({"unread_only": "yes"}, {"limit": 0}, {"limit": 101}, {"bogus": 1}, {"cursor": "!"}):
        assert c.bob.get("/api/v1/users/me/notifications", **bad).status_code == 400


def test_mark_read_is_own_only_and_idempotent(world: World) -> None:
    w = world
    c, _ms = seed(w)
    mine = [n["notification_id"] for n in listing(c.bob)["data"]]
    theirs = [n["notification_id"] for n in listing(c.carol)["data"]]
    # a foreign or unknown id is ignored, never an error and never a side effect on another member
    r = mark(c.bob, {"notification_ids": [theirs[0], str(uuid4())]})
    assert r.status_code == 200 and r.json()["data"] == {"marked": 0, "unread_count": 3}
    assert all(n["read_at"] is None for n in listing(c.carol)["data"])
    first = mark(c.bob, {"notification_ids": mine[:2]})
    assert first.json()["data"] == {"marked": 2, "unread_count": 1}
    again = mark(c.bob, {"notification_ids": mine[:2]})
    assert again.json()["data"] == {"marked": 0, "unread_count": 1}  # naturally idempotent
    key = uuid4()
    one = mark(c.bob, {"notification_ids": [mine[2]]}, key=key)
    replay = mark(c.bob, {"notification_ids": [mine[2]]}, key=key)
    assert one.json()["data"] == {"marked": 1, "unread_count": 0} and replay.headers["Idempotent-Replayed"] == "true"
    assert replay.json() == one.json()
    # up_to marks everything created at or before the instant
    up = mark(c.carol, {"up_to": "2999-01-01T00:00:00Z"})
    assert up.json()["data"] == {"marked": 3, "unread_count": 0}
    stamp = listing(c.dave)["data"][1]["created_at"]
    part = mark(c.dave, {"up_to": stamp})
    assert part.json()["data"] == {"marked": 2, "unread_count": 1}
    assert [n["read_at"] is not None for n in listing(c.dave)["data"]] == [False, True, True]


def test_mark_read_validation(world: World) -> None:
    w = world
    c, _ms = seed(w, 1)
    one = listing(c.bob)["data"][0]["notification_id"]
    for body in (
        {},
        {"notification_ids": []},
        {"notification_ids": [one, one]},
        {"notification_ids": ["nope"]},
        {"notification_ids": [str(uuid4()) for _ in range(101)]},
        {"up_to": "yesterday"},
        {"notification_ids": [one], "up_to": "2999-01-01T00:00:00Z"},
        {"notification_ids": [one], "extra": 1},
    ):
        problem(mark(c.bob, body), 400, "VALIDATION_FAILED")
    assert listing(c.bob)["data"][0]["read_at"] is None
    anonymous = TestClient(w.app, raise_server_exceptions=False)
    assert anonymous.get("/api/v1/users/me/notifications").status_code == 401
    assert anonymous.post(
        "/api/v1/users/me/notifications/read", json={"up_to": "2999-01-01T00:00:00Z"}
    ).status_code in (401, 403)


def test_due_reminders_are_written_on_read_once(world: World) -> None:
    w = world
    c = cast(w)
    m = make_market(w, c.alice, c.cid)
    void_at = m.resolve_by + timedelta(hours=144)
    advance_to(w, void_at - timedelta(hours=24), -60)
    assert listing(c.alice)["data"] == []
    advance_to(w, void_at - timedelta(hours=24), 60)
    got = listing(c.alice)["data"]
    assert [n["kind"] for n in got] == ["MARKET_CLOSED_RESOLVE"] and got[0]["params"]["reminder"] is True
    assert len(listing(c.alice)["data"]) == 1 and len(notes(w, c.alice)) == 1  # a second read writes nothing
    assert listing(c.bob)["data"] == []


def test_a_staff_account_reads_its_own_report_notices_only(world: World) -> None:
    w = world
    c = cast(w)
    staff = Staff(w, "MODERATOR")
    m = make_market(w, c.alice, c.cid)
    report(c.carol, c.cid, "MARKET", m.id, "HARASSMENT")
    got = staff.get("/api/v1/users/me/notifications").json()["data"]
    assert [n["kind"] for n in got] == ["REPORT_FILED"] and got[0]["params"] == {"category": "HARASSMENT"}
    assert got[0]["ref"]["type"] == "REPORT"
    for member in (c.alice, c.bob, c.carol):
        assert listing(member)["data"] == []
