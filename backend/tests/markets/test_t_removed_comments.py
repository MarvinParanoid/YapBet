"""Regression (M1.8 stream D): the comments of a removed market read as removal notices, never as their texts (contracts §7.1:
*a removed market is replaced by a removal notice in every view, list, activity item*). Before the fix the market itself was
masked but ``listComments`` still returned every comment's text."""

from __future__ import annotations

import pytest

from tests.challenges.c_support import staff_member
from tests.markets.s0_support import YAP, cast, make_market, place
from tests.markets.world import World
from tests.moderation.support import comment

pytestmark = pytest.mark.db


@pytest.mark.parametrize("visibility", ["OPEN", "NAMES_HIDDEN"])
def test_comments_of_a_removed_market_are_removal_notices(world: World, visibility: str) -> None:
    w = world
    c = cast(w)
    m = make_market(w, c.alice, c.cid, visibility=visibility)
    place(m, c.bob, "YES", 3 * YAP)
    kept = comment(c.carol, m.id, "a comment of the soon removed market")
    own = c.bob.get(f"/api/v1/markets/{m.id}/comments").json()["data"]
    assert [x["text"] for x in own] == ["a comment of the soon removed market"]  # readable before the removal
    staff = staff_member(w, "MODERATOR")
    assert (
        staff.post(f"/api/v1/staff/markets/{m.id}/removal", {"reason": "It breaks the house rules."}).status_code == 200
    )
    for who in (c.bob, c.carol, c.dave, c.alice):
        r = who.get(f"/api/v1/markets/{m.id}/comments")
        assert r.status_code == 200 and "soon removed" not in r.text, (who.name, r.text)
        items = r.json()["data"]
        assert [(x["comment_id"], x["state"]) for x in items] == [(kept, "REMOVED")]
        assert all("text" not in x for x in items)
    # the author keeps the item and its state through the single-comment view: the comment itself is not the target of a hide
    assert w.scalar("SELECT count(*) FROM hidden_content WHERE target_type = 'COMMENT'") == 0
