"""Stream A (M1.6): the names-hidden creator cancel (T-PRV-28, api.md §8.5, contracts §7.2), the permission matrix
rows 14–20 (T-SEC-57) and the absence of any trace of a market awaiting consent — names hidden or not — on every
mounted GET route for other members (leak crawler)."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest

from tests.markets.a_support import STRIP, Staff, consent, create, draft_hash, log_count, problem, setup, subject_market
from tests.markets.world import YAP, Member, World
from tests.support.leak_crawler import Markers, Scope, assert_clean, crawl
from yapbet.markets.lifecycle import first_batch_boundary

pytestmark = pytest.mark.db


def _away_from_boundary(w: World) -> None:
    """Keep at least 5 minutes before the next :00/:30 boundary so 'before the first boundary' is deterministic."""
    now = w.now()
    left = (first_batch_boundary(now) - now).total_seconds()
    if left < 300:
        w.advance_clock(left + 1)


def test_first_batch_boundary_is_strictly_after_opening() -> None:
    t = datetime(2026, 12, 2, 10, 0, 0, tzinfo=datetime.now().astimezone().tzinfo)
    assert first_batch_boundary(t) == t + timedelta(minutes=30)
    assert first_batch_boundary(t + timedelta(minutes=29, seconds=59)) == t + timedelta(minutes=30)
    assert first_batch_boundary(t + timedelta(minutes=30)) == t + timedelta(hours=1)


def _hidden(w: World, creator: Member, cid: UUID) -> str:
    r = create(creator, w, cid, visibility="NAMES_HIDDEN")
    assert r.status_code == 201, r.text
    return str(r.json()["data"]["market_id"])


def _predict(m: Member, mid: str) -> None:
    r = m.post(f"/api/v1/markets/{mid}/predictions", {"side": "YES", "stake": str(YAP), "influence_declaration": "NO"})
    assert r.status_code == 201, r.text


def test_t_prv_28_names_hidden_creator_cancel_does_not_depend_on_hidden_predictions(world: World) -> None:
    w = world
    (alice, bob, carol, _dave), cid = setup(w)
    _away_from_boundary(w)
    with_pred, without = _hidden(w, alice, cid), _hidden(w, alice, cid)
    _predict(bob, with_pred)
    a = alice.post(f"/api/v1/markets/{with_pred}/cancellation", {"reason": "wrong question"})
    b = alice.post(f"/api/v1/markets/{without}/cancellation", {"reason": "wrong question"})
    assert a.status_code == b.status_code == 200, (a.text, b.text)
    assert set(a.json()["data"]) == set(b.json()["data"]) and a.json()["data"]["status"] == "SETTLED"
    assert w.balance(bob) == 100 * YAP  # refunded by the void
    # after the first boundary: the same refusal with and without predictions
    late_pred, late_none = _hidden(w, alice, cid), _hidden(w, alice, cid)
    _predict(carol, late_pred)
    w.advance_clock(31 * 60)
    x = alice.post(f"/api/v1/markets/{late_pred}/cancellation", {"reason": "too late"})
    y = alice.post(f"/api/v1/markets/{late_none}/cancellation", {"reason": "too late"})
    problem(x, 409, "INVALID_STATE", "AFTER_FIRST_BATCH")
    assert {k: v for k, v in x.json().items() if k not in STRIP} == {
        k: v for k, v in y.json().items() if k not in STRIP
    }


def _admin(w: World, cid: UUID, m: Member) -> None:
    w.owner.execute("UPDATE yapbet.membership SET role = 'ADMIN' WHERE community_id = %s AND user_id = %s",
                    (cid, m.user_id))  # fmt: skip


def test_t_sec_57_permission_matrix_rows_14_to_20(world: World) -> None:
    w = world
    (owner, admin, member, creator, resolver, subject), cid = setup(w, 6)
    _admin(w, cid, admin)
    staff = Staff(w)
    # row 14 create: OW, AD, ME; staff never (404 as for an unknown route)
    for m in (owner, admin, member):
        assert create(m, w, cid).status_code == 201
    assert staff.post(f"/api/v1/communities/{cid}/markets", {}).status_code == 404
    # row 15 name a subject (policy allows): any member; rows 16/17 consent/decline by the subject, withdraw by Cr
    pending = subject_market(w, cid, creator, subject)["market_id"]
    for m in (owner, admin, member, resolver):
        problem(m.post(f"/api/v1/markets/{pending}/consent", {"draft_hash": draft_hash(w, pending)}), 404, "NOT_FOUND")
        problem(m.post(f"/api/v1/markets/{pending}/withdrawal"), 404, "NOT_FOUND")
    problem(creator.post(f"/api/v1/markets/{pending}/consent-decline"), 404, "NOT_FOUND")
    problem(subject.post(f"/api/v1/markets/{pending}/withdrawal"), 403, "FORBIDDEN")
    assert consent(subject, pending, draft_hash(w, pending)).status_code == 200
    second = subject_market(w, cid, creator, subject)["market_id"]
    assert creator.post(f"/api/v1/markets/{second}/withdrawal").status_code == 200
    # row 18 clarification: Cr and Rs only (owner and admin too are NOT_ELIGIBLE)
    mid = create(creator, w, cid, resolver_member_id=w.member_id(cid, resolver)).json()["data"]["market_id"]
    for m, ok in ((creator, True), (resolver, True), (owner, False), (admin, False), (member, False)):
        r = m.post(f"/api/v1/markets/{mid}/clarifications", {"text": f"clarified by {m.name}"})
        assert r.status_code == (201 if ok else 403), (m.name, r.text)
    # rows 19/20 cancel: Cr before the first prediction; OW/AD (c8, M7 since M1.8) void another member's market;
    # ME → FORBIDDEN; an admin with a position (Pa) or who is the subject (Su) → NOT_ELIGIBLE
    for m in (owner, admin):
        voided = create(creator, w, cid).json()["data"]["market_id"]
        assert m.post(f"/api/v1/markets/{voided}/cancellation", {"reason": "r"}).status_code == 200, m.name
    problem(member.post(f"/api/v1/markets/{mid}/cancellation", {"reason": "r"}), 403, "FORBIDDEN")
    about_admin = subject_market(w, cid, creator, admin)["market_id"]
    assert consent(admin, about_admin, draft_hash(w, about_admin)).status_code == 200
    problem(admin.post(f"/api/v1/markets/{about_admin}/cancellation", {"reason": "r"}), 403, "NOT_ELIGIBLE")
    _predict(owner, about_admin)
    problem(owner.post(f"/api/v1/markets/{about_admin}/cancellation", {"reason": "r"}), 403, "NOT_ELIGIBLE")
    assert creator.post(f"/api/v1/markets/{mid}/cancellation", {"reason": "r"}).status_code == 200
    for path in ("consent", "consent-decline", "withdrawal", "clarifications", "cancellation"):
        assert staff.post(f"/api/v1/markets/{mid}/{path}", {}).status_code == 404


@pytest.mark.parametrize("visibility", ["OPEN", "NAMES_HIDDEN"])
def test_a_market_awaiting_consent_leaves_no_trace_for_other_members(world: World, visibility: str) -> None:
    w = world
    (alice, bob, carol, _dave), cid = setup(w)
    before = log_count(w, cid)
    question = f"Will the subject finish the {visibility.lower()} migration {uuid4().hex[:8]}?"
    mid = subject_market(w, cid, alice, bob, visibility=visibility, question=question)["market_id"]
    assert log_count(w, cid) == before
    markers = Markers.member(user_id=bob.user_id, email=None, display_name=None, cmid=w.cmid(cid, bob),
                             member_id=w.member_id(cid, bob))  # fmt: skip
    markers.add("MARKET_ID", mid, Scope.GLOBAL).add("QUESTION", question, Scope.GLOBAL)
    queries: dict[str, list[dict[str, str]]] = {
        "/api/v1/communities/{community_id}/markets": [{"view": v} for v in
                                                      ("OPEN", "MINE", "PENDING_CONSENT", "CLOSING_SOON")],
    }  # fmt: skip

    def get(url: str, query: Any) -> Any:
        return carol.client.get(url, params=query)

    report = crawl(w.app, get, params={"community_id": str(cid), "market_id": mid}, markers=markers,
                   protected=lambda template, url: "{market_id}" in template,
                   queries=queries)  # fmt: skip
    assert report.visited
    assert_clean(report)
