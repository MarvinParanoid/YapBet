"""Stream C privacy (M1.7 integration contracts §7.1, D99): the dispute reason, the disagreement's evidence texts and the
arbiter's decision reason are visible only to the two parties and the arbiter the dispute names; every other member
sees that a dispute exists, who decides and the deadlines. Never in the log, the activity feed, a receipt or the
settlement view; staff and non-members get ``404``. Markers are unique strings searched in every response and every
stored public record."""

from __future__ import annotations

from typing import Any

import pytest

from tests.challenges.c_support import (
    c_world,  # noqa: F401 - the fixture ``world`` of stream C
    decide,
    disagree,
    name_arbiter,
    outsider,
    staff_member,
)
from tests.challenges.support import closed, pair, propose
from tests.markets.world import World

pytestmark = pytest.mark.db

REASON = "ZEBRA-7731 reason: the timetable record was misread"
NOTE = "ZEBRA-7731 note: screenshot of the log, row 12"
LINK = "https://evidence.example/zebra-7731"
DECISION = "ZEBRA-7731 decision: both sources agree on the later arrival"
MARKERS = ("ZEBRA-7731", "evidence.example")


def _public_texts(w: World, viewer: Any, chid: str, cid: Any) -> str:
    """Everything a member can read about the challenge and the community."""
    parts = [
        viewer.get(f"/api/v1/challenges/{chid}").text,
        viewer.get(f"/api/v1/challenges/{chid}/settlement").text,
        viewer.get(f"/api/v1/communities/{cid}/activity").text,
    ]
    return "\n".join(parts)


def _stored_public_records(w: World, cid: Any) -> str:
    """The log payloads of the community and every receipt body (what members and verifiers can obtain)."""
    log = w.rows("SELECT payload FROM log_entry WHERE community_id = %s", cid)
    rec = w.rows("SELECT body FROM receipt WHERE community_id = %s", cid)
    return "\n".join(bytes(r[0]).decode("utf-8", "replace") for r in [*log, *rec])


def test_dispute_texts_are_for_the_parties_and_the_arbiter_only(world: World) -> None:
    w = world
    p = pair(w)
    s = closed(p, a=1_000_000, c=600_000, f=250_000)
    name_arbiter(w, s.chid, p.third)
    assert propose(p.proposer, s.chid, "YES").status_code == 200
    resp = disagree(
        p.opponent, s.chid, REASON, evidence=[{"kind": "NOTE", "text": NOTE}, {"kind": "LINK", "url": LINK}]
    )
    assert resp.status_code == 200

    # the two parties and the arbiter see the texts
    for who in (p.proposer, p.opponent, p.third):
        dispute = who.get(f"/api/v1/challenges/{s.chid}").json()["data"]["dispute"]
        assert dispute["reason"] == REASON
        assert [(e.get("text"), e.get("url")) for e in dispute["evidence"]] == [(NOTE, None), (None, LINK)]
        assert dispute["decider_source"] == "ARBITER" and dispute["decider"]["is_me"] == (who is p.third)

    # another member (the community owner) sees a dispute exists, who decides and the deadlines — nothing else
    other = p.owner.get(f"/api/v1/challenges/{s.chid}").json()["data"]["dispute"]
    assert other["reason"] == "" and other["evidence"] == []
    assert other["decider_source"] == "ARBITER" and other["decider"]["cmid"] == w.cmid(p.cid, p.third)
    assert other["decider_deadline"] is not None and other["agreement_deadline"] is None
    assert other["disagreed_at"] == resp.json()["data"]["dispute"]["disagreed_at"]

    for stranger in (p.owner, outsider(w), staff_member(w)):
        r = stranger.get(f"/api/v1/challenges/{s.chid}")
        if r.status_code == 200:
            assert not any(m in r.text for m in MARKERS)
        else:
            assert r.status_code == 404
    assert not any(m in _public_texts(w, p.owner, s.chid, p.cid) for m in MARKERS)
    assert not any(m in _stored_public_records(w, p.cid) for m in MARKERS)

    # the decision: its reason follows the dispute reason; the result itself is public
    assert decide(p.third, s.chid, "CHANGE", DECISION, outcome="NO").status_code == 200
    for who in (p.proposer, p.opponent, p.third):
        decision = who.get(f"/api/v1/challenges/{s.chid}").json()["data"]["dispute"]["decision"]
        assert decision["reason"] == DECISION and decision["decided_by_kind"] == "ARBITER"
    seen = p.owner.get(f"/api/v1/challenges/{s.chid}").json()["data"]
    assert seen["dispute"]["decision"]["reason"] == "" and seen["dispute"]["decision"]["outcome"] == "NO"
    assert seen["status"] == "SETTLED" and seen["settlement_summary"]["outcome"] == "NO"
    assert not any(m in _public_texts(w, p.owner, s.chid, p.cid) for m in (*MARKERS, "decision: both"))
    assert not any(m in _stored_public_records(w, p.cid) for m in (*MARKERS, "decision: both"))
    assert (
        w.scalar(
            "SELECT count(*) FROM audit_event WHERE convert_from(convert_to(details::text, 'UTF8'), 'UTF8') LIKE '%%ZEBRA%%'"
        )
        == 0
    )


def test_a_named_arbiter_who_was_not_accepted_does_not_see_the_texts(world: World) -> None:
    """Only the arbiter the dispute names as decider (accepted at H2) sees them (§7.1)."""
    w = world
    p = pair(w)
    s = closed(p, a=300_000, c=300_000, f=300_000)
    name_arbiter(w, s.chid, p.third, accepted=False)
    assert propose(p.opponent, s.chid, "NO").status_code == 200
    assert disagree(p.proposer, s.chid, REASON).status_code == 200
    dispute = p.third.get(f"/api/v1/challenges/{s.chid}").json()["data"]["dispute"]
    assert dispute["reason"] == "" and dispute["decider_source"] == "NONE_YET" and dispute["decider"] is None
    assert dispute["agreement_deadline"] is not None
    assert p.proposer.get(f"/api/v1/challenges/{s.chid}").json()["data"]["dispute"]["reason"] == REASON


def test_the_activity_feed_never_carries_a_reason(world: World) -> None:
    w = world
    p = pair(w)
    s = closed(p, a=300_000, c=300_000, f=300_000)
    assert propose(p.proposer, s.chid, "YES").status_code == 200
    assert disagree(p.opponent, s.chid, REASON).status_code == 200
    feed = p.owner.get(f"/api/v1/communities/{p.cid}/activity")
    assert feed.status_code == 200 and "ZEBRA" not in feed.text
