"""Removed content leaves every ordinary list, feed and count (owner requirement, M1.8 fix; contract §14.1).

Staff removal of an Open market, a names-hidden market and a challenge: the community activity feed, ``listMarkets``,
``listChallenges`` (community scope), tasks and notifications show nothing of them for any role, pages and cursors run over the
filtered set (no gap), while the member's own financial views stay (masked: ``listMyPredictions``, ``listMyChallenges`` and the
``MINE`` views for the parties, ``listMyReceipts``) and the authorized audit view and the community log keep their entries."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

import pytest

from tests.markets.world import YAP, Member, World
from tests.privacy import leak
from tests.privacy import scenario as s

pytestmark = pytest.mark.db

Q_OPEN = "Will the removed open zebra run?"
Q_HIDDEN = "Will the removed hidden okapi run?"
Q_KEPT = "Will the kept giraffe walk?"
CLAIM = "removed-claim-zeppelin lands on Mars"


def pages(who: Member, path: str, limit: int = 1, **params: Any) -> list[dict[str, Any]]:
    """Every row of a list read page by page (no cursor may reveal a gap: the walk must end and equal the full read)."""
    rows: list[dict[str, Any]] = []
    cursor = None
    for _ in range(200):
        extra = {} if cursor is None else {"cursor": cursor}
        body = who.get(path, limit=limit, **params, **extra).json()
        rows += body["data"]
        cursor = body.get("next_cursor")
        if cursor is None:
            return rows
    raise AssertionError("pagination did not end")


def build(w: World) -> tuple[s.Cast, UUID, UUID, UUID, UUID, UUID]:
    from tests.challenges.test_f_challenges import accept, challenge_body  # noqa: PLC0415

    c = s.cast(w)
    r_open = s.open_market(w, c.creator, c.cid, question=Q_OPEN, resolver=c.resolver, close_in=4 * 3600)
    r_hidden, _ = s.names_hidden_market(
        w, c.creator, c.cid, resolver=c.resolver, reviewer=c.reviewer, question=Q_HIDDEN
    )
    kept = s.open_market(w, c.creator, c.cid, question=Q_KEPT, resolver=c.resolver, close_in=4 * 3600)
    for mid in (r_open, r_hidden, kept):
        assert s.predict(c.x, mid, "YES", s.STAKES["x"]).status_code == 201
        assert s.predict(c.z, mid, "NO", s.STAKES["z"]).status_code == 201
    assert s.comment(c.v, r_open, "zebra-comment-marker").status_code == 201
    chs = []
    for claim in (CLAIM, "kept-claim-giraffe"):
        body = challenge_body(w, c.cid, c.z, a=3 * YAP, c=3 * YAP)
        resp = c.x.post(f"/api/v1/communities/{c.cid}/challenges", {**body, "claim": claim})
        assert resp.status_code == 201, resp.text
        chid = resp.json()["data"]["challenge_id"]
        assert accept(c.z, chid, 3 * YAP, 3 * YAP).status_code == 200
        chs.append(UUID(chid))
    return c, r_open, r_hidden, kept, chs[0], chs[1]


def activity_refs(who: Member, cid: UUID, limit: int = 1) -> list[dict[str, Any]]:
    return pages(who, f"/api/v1/communities/{cid}/activity", limit=limit)


def remove_all(w: World, ids: tuple[UUID, UUID, UUID]) -> None:
    staff = leak.staff_member(w, "MODERATOR")
    for kind, item in zip(("markets", "markets", "challenges"), ids, strict=True):
        r = staff.post(f"/api/v1/staff/{kind}/{item}/removal", {"reason": "Breaks the house rules."})
        assert r.status_code == 200, r.text


def test_removed_items_leave_the_activity_feed_whatever_the_kind_and_the_role(world: World) -> None:
    w = world
    c, r_open, r_hidden, kept, ch_r, ch_k = build(w)
    everyone = (c.creator, c.admin, c.resolver, c.x, c.z, c.v, c.plain, c.y, c.subject)
    before = {m.name: activity_refs(m, c.cid) for m in everyone}
    removed_ids = {str(r_open), str(r_hidden), str(ch_r)}
    # the regression control: before the removal the feed does name them (an Open PREDICTED item shows who staked which side)
    assert any(i["ref"]["id"] in removed_ids for i in before[c.x.name])
    assert any(i["kind"] == "PREDICTED" and i["ref"]["id"] == str(r_open) and "side" in i for i in before[c.x.name])
    n_before = len(before[c.x.name])
    remove_all(w, (r_open, r_hidden, ch_r))
    for who in everyone:
        full = activity_refs(who, c.cid, limit=100)
        walked = activity_refs(who, c.cid, limit=1)
        assert [i["activity_id"] for i in full] == [i["activity_id"] for i in walked]  # cursors over the filtered set
        assert len({i["activity_id"] for i in walked}) == len(walked)
        assert not [i for i in full if i["ref"]["id"] in removed_ids], (
            who.name
        )  # no item of any kind, no actor, no side
        text = json.dumps(full)
        for marker in (Q_OPEN, Q_HIDDEN, CLAIM, "zebra-comment-marker"):
            assert marker not in text
        assert any(i["ref"]["id"] == str(kept) for i in full) and any(i["ref"]["id"] == str(ch_k) for i in full)
    after = activity_refs(c.x, c.cid, limit=100)
    assert 0 < len(after) < n_before
    gone = [i for i in before[c.x.name] if i["ref"]["id"] in removed_ids or i["kind"] == "COMMENTED"]
    assert len(after) == n_before - len(gone)  # the count drops by exactly the removed items, nothing else


def test_removed_items_leave_the_market_and_challenge_lists_and_their_pages(world: World) -> None:
    w = world
    c, r_open, r_hidden, _kept, ch_r, ch_k = build(w)
    remove_all(w, (r_open, r_hidden, ch_r))
    base = f"/api/v1/communities/{c.cid}"
    for who in (c.creator, c.admin, c.resolver, c.x, c.z, c.v, c.plain, c.y, c.subject):
        for view in ("OPEN", "CLOSING_SOON", "BEING_RESOLVED", "RESOLVED"):
            rows = pages(who, f"{base}/markets", view=view)
            assert not {str(r_open), str(r_hidden)} & {r["market_id"] for r in rows}, (who.name, view)
            assert [r["market_id"] for r in rows] == [
                r["market_id"] for r in pages(who, f"{base}/markets", limit=100, view=view)
            ]
        for view in ("ACTIVE", "ENDED"):
            rows = pages(who, f"{base}/challenges", view=view)
            assert str(ch_r) not in {r["challenge_id"] for r in rows}, (who.name, view)
        assert Q_KEPT in json.dumps(pages(who, f"{base}/markets", view="OPEN"))
        assert str(ch_k) in {r["challenge_id"] for r in pages(who, f"{base}/challenges", view="ACTIVE")}
    # MINE for a member without a position or a party role leaves them out; the unrelated see nothing of them
    for who in (c.plain, c.v, c.creator, c.resolver):
        ids = {r["market_id"] for r in pages(who, f"{base}/markets", view="MINE")}
        assert not {str(r_open), str(r_hidden)} & ids, who.name
        assert str(ch_r) not in {r["challenge_id"] for r in pages(who, f"{base}/challenges", view="MINE")}


def test_the_members_own_financial_views_keep_a_masked_entry(world: World) -> None:
    w = world
    c, r_open, r_hidden, _kept, ch_r, _ch_k = build(w)
    remove_all(w, (r_open, r_hidden, ch_r))
    base = f"/api/v1/communities/{c.cid}"
    for who in (c.x, c.z):  # stakers and parties
        mine = pages(who, "/api/v1/users/me/predictions")
        by_id = {p["market"]["market_id"]: p for p in mine}
        for mid in (r_open, r_hidden):
            assert by_id[str(mid)]["market"]["question"] == "", who.name  # kept for the financial outcome, no text
        assert json.dumps(mine).count(Q_OPEN) == 0 and json.dumps(mine).count(Q_HIDDEN) == 0
        mkt = {r["market_id"]: r for r in pages(who, f"{base}/markets", view="MINE")}
        assert mkt[str(r_open)].get("removed") is True and mkt[str(r_open)].get("question", "") in ("", None)
        assert str(r_hidden) in mkt
        for path in ("/api/v1/users/me/challenges", f"{base}/challenges"):
            params = {"state": "ALL"} if "users" in path else {"view": "MINE"}
            row = {r["challenge_id"]: r for r in pages(who, path, **params)}[str(ch_r)]
            assert row.get("removed") is True and CLAIM not in json.dumps(row), (who.name, path)
        receipts = who.get("/api/v1/users/me/receipts", market_id=str(r_open)).json()["data"]
        assert receipts, who.name  # private financial receipts stay readable
    # the staff audit view and the signed community log keep the removals
    audit = leak.staff_member(w, "OPERATOR").get("/api/v1/staff/audit-events").json()["data"]
    actions = {(a["action"], a["target"]["id"]) for a in audit if a.get("target")}
    assert {("STAFF_MARKET_REMOVED", str(r_open)), ("STAFF_CHALLENGE_REMOVED", str(ch_r))} <= actions
    assert w.scalar("SELECT count(*) FROM log_entry WHERE community_id = %s AND entry_type = 'PREDICTION_ACCEPTED'", c.cid) >= 3  # fmt: skip


def test_tasks_and_notifications_and_the_unread_count_exclude_removed_items(world: World) -> None:
    w = world
    c, r_open, r_hidden, _kept, ch_r, _ch_k = build(w)
    removed = {str(r_open), str(r_hidden), str(ch_r)}
    remove_all(w, (r_open, r_hidden, ch_r))
    for who in (c.creator, c.admin, c.resolver, c.x, c.z, c.v, c.plain):
        for path in ("/api/v1/users/me/tasks", "/api/v1/users/me/notifications"):
            for row in pages(who, path, limit=2):
                ref = row.get("ref") or {}
                assert ref.get("id") not in removed or row.get("kind") == "CONTENT_REMOVED", (who.name, path, row)
        body = who.get("/api/v1/users/me/notifications", unread_only="true", limit=100).json()
        assert all(
            (n.get("ref") or {}).get("id") not in removed or n["kind"] == "CONTENT_REMOVED" for n in body["data"]
        )
