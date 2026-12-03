"""M1.8 integration: actioning a MARKET or CHALLENGE report runs stream B's removal in the same transaction (void with
exact refunds, hide, ``MODERATION_ACTION`` entry), and both removals are listed for moderators in the audit view."""

from __future__ import annotations

from uuid import UUID

import pytest

from tests.challenges.b8_support import build_accepted, staff_member
from tests.challenges.support import pair
from tests.markets.a_support import Staff
from tests.markets.s0_support import cast, make_market, place
from tests.markets.world import YAP, World
from tests.moderation.support import decide, report

pytestmark = pytest.mark.db


def test_actioning_a_market_report_voids_and_hides_the_market(world: World) -> None:
    w = world
    c = cast(w)
    m = make_market(w, c.alice, c.cid, close_in=30 * 86400)
    place(m, c.bob, "YES", 9 * YAP)
    place(m, c.carol, "NO", 4 * YAP)
    staff = Staff(w, "MODERATOR")
    rid = report(c.carol, c.cid, "MARKET", m.id, "PROHIBITED_TOPIC").json()["data"]["report_id"]
    r = decide(staff, rid, "MARK_ACTIONED", "removed as prohibited")
    assert r.status_code == 200, r.text
    assert w.scalar("SELECT status FROM report WHERE id = %s", UUID(rid)) == "ACTIONED"
    assert w.rows("SELECT status FROM market WHERE id = %s", m.id) == [("SETTLED",)]
    assert w.rows("SELECT void_cause FROM settlement WHERE market_id = %s", m.id) == [("MODERATION_REMOVED",)]
    assert w.balance(c.bob) == 100 * YAP and w.balance(c.carol) == 100 * YAP  # every stake came back
    assert w.rows("SELECT target_type, target_id FROM hidden_content") == [("MARKET", m.id)]
    assert w.scalar("SELECT report_id FROM moderation_action") == UUID(rid)
    assert w.scalar("SELECT count(*) FROM notification WHERE kind = 'CONTENT_REMOVED'") == 1
    # the moderator finds the removal in the audit view
    actions = [e["action"] for e in staff.get("/api/v1/staff/audit-events").json()["data"]]
    assert "STAFF_MARKET_REMOVED" in actions
    # the removed market is a notice in every view: no question, no rules texts; the money facts stay
    shown = c.dave.get(f"/api/v1/markets/{m.id}").json()["data"]
    assert shown["removed"] is True and shown["question"] == "" and shown["rules"]["yes_criteria"] == ""
    listed = [x for x in c.dave.get(f"/api/v1/communities/{c.cid}/markets", view="RESOLVED").json()["data"]
              if x["market_id"] == str(m.id)]  # fmt: skip
    assert listed == []  # a removed market leaves the ordinary community lists (contract 14.1)
    own = [x for x in c.bob.get(f"/api/v1/communities/{c.cid}/markets", view="MINE").json()["data"]
           if x["market_id"] == str(m.id)]  # fmt: skip
    assert own and own[0]["removed"] is True and own[0]["question"] == ""  # the staker keeps a masked entry
    mine = c.bob.get("/api/v1/users/me/predictions").json()["data"]
    assert [x["market"]["question"] for x in mine if x["market"]["market_id"] == str(m.id)] == [""]
    feed = c.dave.get(f"/api/v1/communities/{c.cid}/activity").json()["data"]
    assert not [x for x in feed if x["ref"] == {"type": "MARKET", "id": str(m.id)}]  # no item of a removed market


def test_actioning_a_challenge_report_voids_and_hides_the_challenge(world: World) -> None:
    w = world
    p = pair(w)
    chid = build_accepted(w, p)
    staff = staff_member(w, "MODERATOR")
    rid = report(p.opponent, p.cid, "CHALLENGE", chid, "HARASSMENT").json()["data"]["report_id"]
    r = decide(staff, rid, "MARK_ACTIONED", "removed")
    assert r.status_code == 200, r.text
    assert w.scalar("SELECT status FROM challenge WHERE id = %s", chid) == "SETTLED"
    assert w.rows("SELECT void_cause FROM settlement WHERE challenge_id = %s", chid) == [("MODERATION_REMOVED",)]
    assert w.balance(p.proposer) == 100 * YAP and w.balance(p.opponent) == 100 * YAP
    assert w.scalar("SELECT report_id FROM moderation_action") == UUID(rid)
    actions = [e["action"] for e in staff.get("/api/v1/staff/audit-events").json()["data"]]
    assert "STAFF_CHALLENGE_REMOVED" in actions
