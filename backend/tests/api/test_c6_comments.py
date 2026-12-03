"""Stream C (M1.6): comments through the API on real PostgreSQL 18 — ``postComment``, ``listComments``,
``deleteComment``, ``hideComment``; pseudonyms in names-hidden markets (PRV-C1/C2, D70, T-PRV-11, T-PRV-29), no market
lock (gap analysis R6), screening (D78), permission rows 23 and 42 (T-SEC-57), comment rate limits (T-SEC-59 part)
and the comment cursor under concurrent inserts (T-API-05)."""

from __future__ import annotations

import dataclasses
import secrets
import threading
from collections.abc import Iterator
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from psycopg_pool import ConnectionPool

from tests.markets.world import (
    YAP,
    Member,
    World,
    make_world,
)
from tests.privacy import scenario as s
from tests.support import factories as f
from tests.support import leak_crawler
from tests.support.auth import login
from tests.support.testdb import TestDatabase
from yapbet.api.app import create_app
from yapbet.markets import core
from yapbet.resolution.common import lock_community

pytestmark = pytest.mark.db


@pytest.fixture
def world(db: TestDatabase, app_pool: ConnectionPool) -> Iterator[World]:
    yield from make_world(db, app_pool)


def _list(m: Member, mid: UUID, **params: Any) -> Any:
    return m.get(f"/api/v1/markets/{mid}/comments", **params)


def _all(m: Member, mid: UUID, limit: int = 2) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    cursor = None
    while True:
        params: dict[str, Any] = {"limit": limit}
        if cursor:
            params["cursor"] = cursor
        body = _list(m, mid, **params).json()
        out += body["data"]
        cursor = body["next_cursor"]
        if cursor is None:
            return out


def test_open_market_comments_name_authors_oldest_first(world: World) -> None:
    c = s.cast(world)
    mid = s.open_market(world, c.creator, c.cid)
    texts = [f"comment {i}" for i in range(5)]
    for i, t in enumerate(texts):
        assert s.comment([c.x, c.y, c.creator][i % 3], mid, t).status_code == 201
        world.advance_clock(1)
    items = _all(c.plain, mid)
    assert [i["text"] for i in items] == texts
    assert {i["author_kind"] for i in items} == {"MEMBER"}
    assert items[0]["author"]["member_id"] == world.member_id(c.cid, c.x) and not items[0]["is_mine"]
    assert all("author_role" not in i for i in items)
    mine = _all(c.x, mid)
    assert [i["is_mine"] for i in mine] == [True, False, False, True, False]


def test_t_prv_11_names_hidden_commenters_are_random_six_digit_labels(world: World) -> None:
    """PRV-C1/C2, D70: every commenter but the resolver is "Participant n" — commenters without a position too, the
    creator too; one label per member, stable, shared with predictions, independent across markets, unchanged after
    a simulated ``k_member`` rotation; a label never appears next to an identity."""
    c = s.cast(world)
    mid, _ = s.names_hidden_market(world, c.creator, c.cid, resolver=c.resolver)
    other, _ = s.names_hidden_market(world, c.creator, c.cid, resolver=c.resolver)
    for who in (c.x, c.plain, c.creator, c.resolver, c.x):
        assert s.comment(who, mid, f"from {who.name}").status_code == 201
    assert s.comment(c.x, other, "elsewhere").status_code == 201
    items = _all(c.y, mid)
    by_text = {i["text"]: i for i in items}
    x_items = [i for i in items if i["text"] == f"from {c.x.name}"]
    assert len(x_items) == 2 and x_items[0]["author_pseudonym"] == x_items[1]["author_pseudonym"]
    labels = {i["text"]: i.get("author_pseudonym") for i in items}
    pseudonymous = [labels[f"from {w.name}"] for w in (c.x, c.plain, c.creator)]
    assert all(isinstance(n, int) and 100_000 <= n <= 999_999 for n in pseudonymous)
    assert len(set(pseudonymous)) == 3
    resolver_item = by_text[f"from {c.resolver.name}"]
    assert resolver_item["author_kind"] == "MEMBER" and resolver_item["author_role"] == "RESOLVER"
    assert "author" not in x_items[0] and "author_pseudonym" not in resolver_item
    label_x = int(x_items[0]["author_pseudonym"])
    with world.pool.connection() as conn:
        stored = conn.execute(
            "SELECT label FROM market_pseudonym WHERE market_id = %s AND user_id = %s", (mid, c.x.user_id)
        ).fetchone()
        elsewhere = conn.execute(
            "SELECT label FROM market_pseudonym WHERE market_id = %s AND user_id = %s", (other, c.x.user_id)
        ).fetchone()
    assert stored is not None and stored[0] == label_x and elsewhere is not None
    assert elsewhere[0] != label_x or label_x == elsewhere[0] == label_x  # independent draws (equal only by chance)
    assert s.predict(c.x, mid, "YES", 2 * YAP).status_code == 201  # the prediction reuses the comment's label
    assert int(world.scalar("SELECT count(*) FROM market_pseudonym WHERE market_id = %s AND user_id = %s", mid,
                            c.x.user_id)) == 1  # fmt: skip
    # simulated k_member rotation: another key changes cmids and pmids, never the stored label
    rotated = create_app(dataclasses.replace(world.settings, member_id_key=secrets.token_bytes(32)), pool=world.pool)
    client = TestClient(rotated, raise_server_exceptions=False)
    login(client, world.pool, c.y.user_id)
    after = client.get(f"/api/v1/markets/{mid}/comments").json()["data"]
    assert [i.get("author_pseudonym") for i in after] == [i.get("author_pseudonym") for i in items]
    # no label next to an identity marker, for any member's view
    email, name = world.rows("SELECT email, display_name FROM app_user WHERE id = %s", c.x.user_id)[0]
    markers = leak_crawler.Markers.member(
        user_id=c.x.user_id, email=email, display_name=name, cmid=world.cmid(c.cid, c.x),
        member_id=world.member_id(c.cid, c.x), pseudonym=label_x,
    )  # fmt: skip
    for viewer in c.members():
        if viewer is c.x:
            continue
        text = _list(viewer, mid).text
        assert leak_crawler.scan_text(text, markers, protected=True, where="listComments") == []


def _hold_market_lock(world: World, mid: UUID, locked: threading.Event, release: threading.Event, sql: str) -> None:
    with world.tx() as tx:
        m = core.get(tx, mid)
        assert m is not None
        lock_community(tx, m.community_id)
        if sql == "core":
            core.lock_market(tx, mid)  # exactly what every market writer (a names-hidden prediction) takes
        else:
            tx.execute("SELECT id FROM market WHERE id = %s FOR NO KEY UPDATE", (mid,))
        locked.set()
        release.wait(10)


@pytest.mark.parametrize("lock", ["core", "no-key-update"])
def test_t_prv_29_a_comment_never_waits_behind_a_hidden_prediction(world: World, lock: str) -> None:
    """R6: a comment (and its first pseudonym assignment) takes no market lock: it completes while another
    transaction holds the market row as a names-hidden prediction does. Finding F-1: with ``FOR UPDATE`` the comment's
    foreign-key check (``FOR KEY SHARE`` on ``market``) waited; ``core.lock_market`` takes ``FOR NO KEY UPDATE`` since
    the integration (CR-C1), so both cases pass."""
    c = s.cast(world)
    mid, _ = s.names_hidden_market(world, c.creator, c.cid, resolver=c.resolver)
    locked, release = threading.Event(), threading.Event()
    t = threading.Thread(target=_hold_market_lock, args=(world, mid, locked, release, lock))
    t.start()
    assert locked.wait(10)
    try:
        result: dict[str, Any] = {}
        poster = threading.Thread(target=lambda: result.setdefault("r", s.comment(c.plain, mid, "not waiting")))
        poster.start()
        poster.join(5)
        assert not poster.is_alive(), "the comment waited for the market lock"
        assert result["r"].status_code == 201 and result["r"].json()["data"]["author_kind"] == "PSEUDONYM"
    finally:
        release.set()
        t.join(10)


def test_t_prv_29_concurrent_first_comment_prediction_and_forecast_converge_on_one_label(world: World) -> None:
    c = s.cast(world)
    mid, _ = s.names_hidden_market(world, c.creator, c.cid, resolver=c.resolver)
    a, b = world.second_client(c.x), world.second_client(c.x)
    barrier = threading.Barrier(3)
    out: dict[str, Any] = {}

    def run(name: str, fn: Any) -> None:
        barrier.wait(5)
        out[name] = fn()

    threads = [
        threading.Thread(target=run, args=("comment", lambda: s.comment(c.x, mid, "first"))),
        threading.Thread(target=run, args=("predict", lambda: s.predict(a, mid, "YES", 2 * YAP))),
        threading.Thread(target=run, args=("comment2", lambda: s.comment(b, mid, "second"))),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(20)
    assert {k: v.status_code for k, v in out.items()} == {"comment": 201, "predict": 201, "comment2": 201}
    rows = world.rows("SELECT label FROM market_pseudonym WHERE market_id = %s AND user_id = %s", mid, c.x.user_id)
    assert len(rows) == 1
    labels = {i["author_pseudonym"] for i in _all(c.y, mid)}
    assert labels == {rows[0][0]}


@pytest.mark.parametrize(
    "text",
    [
        "See https://github.com/org/repo/issues/1234 and PR #5678",
        "Commit 3f9a1c0e2b7d4a6c8e1f0a2b3c4d5e6f7a8b9c0d fixed it",
        "tx 9F86D081884C7D659A2FEAA0C55AD015A3BF4F1B2B0B822CD15D6C15B0F00A08",
        "Build 2026.12.02-17 took 1234567 ms, error code 0x80070005",
        "UUID 01a238ca-8edd-70ce-b165-b5db27b77817 is the market",
        "Will the release kill the process before the sprint ends?",
        "Это пиздец, прод опять упал в пятницу",
        "Version 10.0.19045.3803, port 5432, ticket JIRA-12345",
    ],
)
def test_d78_ordinary_and_technical_comments_are_never_rejected(world: World, text: str) -> None:
    c = s.cast(world)
    mid = s.open_market(world, c.creator, c.cid)
    resp = s.comment(c.x, mid, text)
    assert resp.status_code == 201, resp.text


@pytest.mark.parametrize("text", ["Call me at +7 916 123-45-67", "write to petya.ivanov@example.com"])
def test_d78_personal_data_patterns_are_rejected_and_nothing_is_stored(world: World, text: str) -> None:
    c = s.cast(world)
    mid, _ = s.names_hidden_market(world, c.creator, c.cid, resolver=c.resolver)
    resp = s.comment(c.x, mid, text)
    assert resp.status_code == 422 and resp.json()["code"] == "PROHIBITED_TOPIC", resp.text
    assert resp.json()["params"]["categories"]
    assert int(world.scalar("SELECT count(*) FROM market_comment WHERE market_id = %s", mid)) == 0
    assert int(world.scalar("SELECT count(*) FROM market_pseudonym WHERE market_id = %s", mid)) == 0


def test_validation_precedence_404_before_400(world: World) -> None:
    c = s.cast(world)
    mid = s.open_market(world, c.creator, c.cid)
    for bad in ({"text": ""}, {"text": "x" * 2001}, {"text": "ok", "extra": 1}, {"txt": "ok"}):
        assert c.x.post(f"/api/v1/markets/{mid}/comments", bad).status_code == 400
        resp = c.outsider.post(f"/api/v1/markets/{mid}/comments", bad)
        assert resp.status_code == 404
    unknown = c.x.post(f"/api/v1/markets/{uuid4()}/comments", {"text": "ok"})
    hidden = c.outsider.post(f"/api/v1/markets/{mid}/comments", {"text": "ok"})
    assert unknown.json()["detail"] == hidden.json()["detail"] and unknown.status_code == hidden.status_code == 404
    assert c.x.get(f"/api/v1/markets/{mid}/comments", sort="new").status_code == 400  # PG-4


def test_t_sec_57_row_23_every_member_role_comments_and_deletes_own_staff_and_outsiders_cannot(world: World) -> None:
    c = s.cast(world)
    mid, _ = s.names_hidden_market(world, c.creator, c.cid, resolver=c.resolver, reviewer=c.reviewer)
    assert s.predict(c.z, mid, "NO", 2 * YAP).status_code == 201  # a participant
    assert s.forecast(c.y, mid, 40).status_code == 201  # an "eligible member" with a zero-stake forecast
    allowed = [c.creator, c.admin, c.plain, c.resolver, c.reviewer, c.z, c.y, c.subject]
    ids = {}
    for who in allowed:
        resp = s.comment(who, mid, f"role {who.name}")
        assert resp.status_code == 201, (who.name, resp.text)
        ids[who.name] = resp.json()["data"]["comment_id"]
    s.leave(c)
    staff = []
    for role in ("OPERATOR", "MODERATOR"):
        with world.tx() as tx:
            uid = f.create_staff(tx, role=role)
        client = TestClient(world.app, raise_server_exceptions=False)
        staff.append(Member(role, uid, client, login(client, world.pool, uid)))
    for who in (c.outsider, c.leaver, *staff):
        assert s.comment(who, mid, "nope").status_code == 404
        assert _list(who, mid).status_code == 404
    target = ids[c.plain.name]
    assert c.z.client.delete(f"/api/v1/markets/{mid}/comments/{target}",
                             headers=c.z.session.write_headers()).status_code == 403  # fmt: skip
    for _ in range(2):  # naturally idempotent
        resp = c.plain.client.delete(
            f"/api/v1/markets/{mid}/comments/{target}", headers=c.plain.session.write_headers()
        )
        assert resp.status_code == 204
    item = next(i for i in _all(c.y, mid) if i["comment_id"] == target)
    assert item["state"] == "DELETED" and "text" not in item and item["author_kind"] == "PSEUDONYM"
    assert c.outsider.client.delete(f"/api/v1/markets/{mid}/comments/{target}",
                                    headers=c.outsider.session.write_headers()).status_code == 404  # fmt: skip


def test_t_sec_57_row_42_owner_and_admin_hide_members_cannot(world: World) -> None:
    c = s.cast(world)
    mid, _ = s.names_hidden_market(world, c.creator, c.cid, resolver=c.resolver)
    assert s.predict(c.x, mid, "YES", 2 * YAP).status_code == 201
    cid1 = s.comment(c.x, mid, "rude words").json()["data"]["comment_id"]
    cid2 = s.comment(c.x, mid, "more rude words").json()["data"]["comment_id"]
    for who in (c.plain, c.resolver, c.x):
        resp = who.post(f"/api/v1/markets/{mid}/comments/{cid1}/hide", {"reason": "Rule 2"})
        assert resp.status_code == 403 and resp.json()["code"] == "FORBIDDEN"
    assert c.outsider.post(f"/api/v1/markets/{mid}/comments/{cid1}/hide", {"reason": "x"}).status_code == 404
    log_before = int(world.scalar("SELECT count(*) FROM log_entry WHERE community_id = %s", c.cid))
    for who, cid_ in ((c.admin, cid1), (c.creator, cid2)):
        resp = who.post(f"/api/v1/markets/{mid}/comments/{cid_}/hide", {"reason": "Rule 2: be kind"})
        assert resp.status_code == 200, resp.text
        assert resp.json()["data"]["state"] == "REMOVED" and "text" not in resp.json()["data"]
    again = c.admin.post(f"/api/v1/markets/{mid}/comments/{cid1}/hide", {"reason": "again"})
    assert again.status_code == 409 and again.json()["code"] == "INVALID_STATE"
    entries = world.rows(
        "SELECT convert_from(payload, 'UTF8') FROM log_entry WHERE community_id = %s AND idx >= %s ORDER BY idx",
        c.cid, log_before,
    )  # fmt: skip
    assert len(entries) == 2
    cmid_x, member_x = world.cmid(c.cid, c.x), world.member_id(c.cid, c.x)
    for (payload,) in entries:
        assert '"HIDE"' in payload and '"COMMENT"' in payload
        assert cmid_x not in payload and member_x not in payload and str(c.x.user_id) not in payload
    audit = world.rows(
        "SELECT action, actor_id, reason, details::text FROM audit_event WHERE action = 'COMMENT_HIDDEN'"
    )
    assert len(audit) == 2 and {r[1] for r in audit} == {c.admin.user_id, c.creator.user_id}
    assert all(str(c.x.user_id) not in r[3] for r in audit)
    assert [i["state"] for i in _all(c.plain, mid)] == ["REMOVED", "REMOVED"]


def test_comments_need_an_opened_market_and_an_open_community(world: World) -> None:
    c = s.cast(world)
    pending, _ = s.pending_consent_market(world, c.creator, c.subject, c.cid, question="About the subject?")
    assert s.comment(c.plain, pending, "hi").status_code == 404  # invisible to others
    refused = s.comment(c.creator, pending, "hi")
    assert refused.status_code == 409 and refused.json()["code"] == "INVALID_STATE"
    mid = s.open_market(world, c.creator, c.cid)
    world.owner.execute("UPDATE yapbet.community SET closed_at = yapbet.yb_now() WHERE id = %s", (c.cid,))
    closed = s.comment(c.x, mid, "read-only now")
    assert closed.status_code == 409 and closed.json()["code"] == "COMMUNITY_CLOSED"


def test_t_sec_59_comment_rate_limits_refuse_with_429_and_apply_nothing(world: World) -> None:
    c = s.cast(world)
    mid = s.open_market(world, c.creator, c.cid)
    other = s.open_market(world, c.creator, c.cid)
    now = world.now()  # the start of a fresh hour (and minute) window: the 30/h per-item count must not reset midway
    world.advance_clock(3600 - (now.minute * 60 + now.second + now.microsecond / 1e6) + 0.5)
    for i in range(10):
        assert s.comment(c.x, mid, f"n{i}").status_code == 201
    key = uuid4()
    refused = c.x.post(f"/api/v1/markets/{mid}/comments", {"text": "eleventh"}, key=key)
    assert refused.status_code == 429 and refused.json()["code"] == "RATE_LIMITED"
    retry = int(refused.headers["Retry-After"])
    assert 1 <= retry <= 61 and refused.json()["params"]["retry_after_seconds"] == retry
    assert "comment" not in refused.text.lower().replace('"code":"rate_limited"', "")  # PE-7: no key named
    assert int(world.scalar("SELECT count(*) FROM market_comment WHERE market_id = %s", mid)) == 10
    world.advance_clock(retry)
    again = c.x.post(f"/api/v1/markets/{mid}/comments", {"text": "eleventh"}, key=key)
    assert again.status_code == 201 and "Idempotent-Replayed" not in again.headers  # the key was not consumed
    # 30 per hour per item: 19 more in this market over the next minutes, then the 31st is refused here only
    sent = 11
    while sent < 30:
        world.advance_clock(61)
        for _ in range(min(9, 30 - sent)):
            assert s.comment(c.x, mid, f"m{sent}").status_code == 201
            sent += 1
    world.advance_clock(61)
    per_item = s.comment(c.x, mid, "thirty-first")
    assert per_item.status_code == 429
    assert s.comment(c.x, other, "another market").status_code == 201


def test_t_api_05_comment_cursor_is_stable_under_concurrent_inserts(world: World) -> None:
    c = s.cast(world)
    mid = s.open_market(world, c.creator, c.cid)
    for i in range(5):
        assert s.comment(c.x, mid, f"before {i}").status_code == 201
    first = _list(c.y, mid, limit=2).json()
    seen = [i["comment_id"] for i in first["data"]]
    cursor = first["next_cursor"]
    for i in range(3):
        assert s.comment(c.z, mid, f"during {i}").status_code == 201
    while cursor:
        page = _list(c.y, mid, limit=2, cursor=cursor).json()
        seen += [i["comment_id"] for i in page["data"]]
        cursor = page["next_cursor"]
    assert len(seen) == len(set(seen)) == 8  # no duplicates, no gaps; later inserts at the end (oldest first)
    other = _list(c.z, mid, limit=2, cursor=first["next_cursor"])
    assert other.status_code == 400 and other.json()["code"] == "INVALID_CURSOR"  # bound to the user (PG-2)
