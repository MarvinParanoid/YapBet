# ruff: noqa: F811
"""M1.8 stream B: ``staffRemoveMarket`` (M8; contracts §3.2, §3.6, §7.1, §7.5; D108). Real PostgreSQL 18. Expected
refunds come from the stakes the test places; Open-visibility commitments are recomputed with ``yapbet_canonical``
(``verify_settled``). Staff learn nothing about participants: the response names the market and the log index only."""

from __future__ import annotations

from collections.abc import Callable
from uuid import UUID

import pytest
from yapbet_canonical import parse_canonical_value

from tests.challenges.b8_support import (
    b8world,  # noqa: F401 - the fixture
    remove_market,
    staff_member,
)
from tests.challenges.b_support import problem
from tests.markets.s0_support import (
    YAP,
    Cast,
    advance_to,
    cast,
    close_market,
    freeze_settlement,
    lift_settlement,
    make_market,
    place,
    refresh,
    settlement,
    status,
    verify_settled,
)
from tests.markets.test_s0_decider import disputed
from tests.markets.world import World
from yapbet.markets import core
from yapbet.moderation import removals

pytestmark = pytest.mark.db


def _open(w: World, c: Cast, visibility: str) -> tuple[core.Market, dict[str, int]]:
    m = make_market(w, c.alice, c.cid, visibility=visibility, close_in=30 * 86400)
    place(m, c.bob, "YES", 9 * YAP)
    place(m, c.carol, "NO", 4 * YAP)
    return m, {"Bob": 9 * YAP, "Carol": 4 * YAP}


def _closed(w: World, c: Cast, visibility: str) -> tuple[core.Market, dict[str, int]]:
    m = make_market(w, c.alice, c.cid, visibility=visibility)
    place(m, c.bob, "YES", 7 * YAP)
    place(m, c.carol, "NO", 3 * YAP)
    return close_market(w, m), {"Bob": 7 * YAP, "Carol": 3 * YAP}


def _proposed(w: World, c: Cast, visibility: str) -> tuple[core.Market, dict[str, int]]:
    m, wanted = _closed(w, c, visibility)
    resp = c.alice.post(
        f"/api/v1/markets/{m.id}/resolution", {"outcome": "YES", "evidence": [{"kind": "NOTE", "text": "Announced."}]}
    )
    assert resp.status_code == 201, resp.text
    return m, wanted


def _disputed(w: World, c: Cast, visibility: str) -> tuple[core.Market, dict[str, int]]:
    return disputed(w, c, visibility=visibility), {"Bob": 30 * YAP, "Carol": 20 * YAP}


BUILDERS: dict[str, Callable[[World, Cast, str], tuple[core.Market, dict[str, int]]]] = {
    "OPEN": _open,
    "CLOSED": _closed,
    "PROPOSED": _proposed,
    "DISPUTED": _disputed,
}


@pytest.mark.parametrize("visibility", ["OPEN", "NAMES_HIDDEN"])
@pytest.mark.parametrize("state", list(BUILDERS))
def test_removal_voids_every_funded_state_with_exact_refunds_and_hides(
    b8world: World, state: str, visibility: str
) -> None:
    w = b8world
    c = cast(w)
    m, stakes = BUILDERS[state](w, c, visibility)
    assert status(w, m) == state
    staff = staff_member(w, "MODERATOR")
    resp = remove_market(staff, str(m.id), "Breaks the rules.")
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["target"] == {"type": "MARKET", "id": str(m.id)} and data["action"] == "REMOVED"
    assert set(data) == {"target", "action", "audit_event_id", "log_index", "at"}  # no participant, no line (§7.1)
    assert status(w, m) == "SETTLED"
    row = settlement(w, m)
    assert (row["kind"], row["outcome"], row["void_cause"], row["scored"]) == (
        "EVENT_VOID", "CANCELLED", "MODERATION_REMOVED", False)  # fmt: skip
    assert row["total"] == sum(stakes.values())
    for name, stake in stakes.items():  # every stake comes back to its owner, exactly
        assert w.balance(w.members[name]) == 100 * YAP, (name, stake)
    assert w.postings(market_id=m.id)[-1] == ("REFUND", {"escrow": -sum(stakes.values()), **stakes})
    if visibility == "OPEN":
        verify_settled(w, m, outcome="CANCELLED", void_cause="MODERATION_REMOVED", amounts=stakes)
    # the MODERATION_ACTION entry names the market, never a participant, a reporter or the staff account
    action = w.rows("SELECT id, action, target_type, target_id FROM moderation_action")
    assert len(action) == 1 and action[0][1:] == ("REMOVE", "MARKET", m.id)
    body = parse_canonical_value(bytes(w.scalar("SELECT payload FROM log_entry WHERE source_id = %s", action[0][0])))
    assert isinstance(body, dict)
    assert (body["target_type"], body["action"], body["target_id"]) == ("MARKET", "REMOVE", str(m.id))
    assert set(body) == {"case_id", "target_type", "target_id", "action", "reason_code"}
    with w.pool.connection() as conn:
        assert removals.is_hidden(conn, "MARKET", m.id) and removals.hidden_ids(conn, "MARKET", [m.id]) == {m.id}
        conn.rollback()
    audit = w.rows(
        "SELECT actor_kind, action, target_type, target_id, details FROM audit_event ORDER BY seq DESC LIMIT 1"
    )
    assert audit[0][:4] == ("STAFF", "STAFF_MARKET_REMOVED", "market", m.id)
    assert not any(n in str(audit[0][4]) for n in w.members)  # no participant name in the audit record
    if state == "DISPUTED":
        assert w.rows("SELECT status FROM dispute WHERE market_id = %s", m.id) == [("DECIDED",)]
        assert w.scalar("SELECT count(*) FROM dispute_verdict") == 0
    problem(remove_market(staff, str(m.id)), 409, "INVALID_STATE")
    assert w.scalar("SELECT count(*) FROM settlement") == 1


def test_a_removal_under_settlement_frozen_is_refused_and_runs_after_the_lift(b8world: World) -> None:
    w = b8world
    c = cast(w)
    m, stakes = _open(w, c, "OPEN")
    staff = staff_member(w)
    freeze_settlement(w)
    problem(remove_market(staff, str(m.id)), 503, "SETTLEMENT_FROZEN")
    assert status(w, m) == "OPEN" and w.scalar("SELECT count(*) FROM moderation_action") == 0
    assert w.scalar("SELECT count(*) FROM hidden_content") == 0  # no hidden-but-live market
    lift_settlement(w)
    assert remove_market(staff, str(m.id)).status_code == 200
    assert all(w.balance(w.members[n]) == 100 * YAP for n in stakes)


def test_a_pending_consent_market_is_rejected_and_nothing_moves(b8world: World) -> None:
    from tests.markets.a_support import subject_market  # noqa: PLC0415

    w = b8world
    c = cast(w)
    pending = subject_market(w, c.cid, c.alice, c.bob)
    mid = UUID(pending["market_id"])
    resp = remove_market(staff_member(w), str(mid))
    assert resp.status_code == 200, resp.text
    assert status(w, mid) == "REJECTED" and w.scalar("SELECT count(*) FROM settlement") == 0
    assert w.rows("SELECT action FROM moderation_action") == [("REMOVE",)]


def test_a_settled_market_is_only_hidden(b8world: World) -> None:
    w = b8world
    c = cast(w)
    m, _stakes = _closed(w, c, "OPEN")
    advance_to(w, refresh(w, m).void_at, 2)
    w.run_worker()
    assert status(w, m) == "SETTLED"
    postings = w.postings(market_id=m.id)
    assert remove_market(staff_member(w), str(m.id)).status_code == 200
    assert w.postings(market_id=m.id) == postings and w.rows("SELECT action FROM moderation_action") == [("HIDE",)]
    assert w.scalar("SELECT count(*) FROM settlement") == 1


def test_staff_rules_for_market_removal(b8world: World) -> None:
    w = b8world
    c = cast(w)
    m, _ = _open(w, c, "OPEN")
    for member in (c.alice, c.bob):
        assert remove_market(member, str(m.id)).status_code == 404  # members never see the staff route
    staff = staff_member(w, "OPERATOR")
    assert remove_market(staff, "00000000-0000-7000-8000-000000000009").status_code == 404
    assert staff.post(f"/api/v1/staff/markets/{m.id}/removal", {}).status_code == 400
    w.advance_clock(6 * 60)
    problem(remove_market(staff, str(m.id)), 403, "STEP_UP_REQUIRED")
    assert status(w, m) == "OPEN"


def test_idempotent_replay_removes_once(b8world: World) -> None:
    w = b8world
    c = cast(w)
    m, _ = _open(w, c, "OPEN")
    staff = staff_member(w)
    key = "3f0a1d1c-8f0e-4a55-9a41-52f4a3b0a300"
    first = staff.post(f"/api/v1/staff/markets/{m.id}/removal", {"reason": "Rules."}, key=key)
    again = staff.post(f"/api/v1/staff/markets/{m.id}/removal", {"reason": "Rules."}, key=key)
    assert first.status_code == again.status_code == 200 and again.json() == first.json()
    assert again.headers.get("Idempotent-Replayed") == "true"
    assert w.scalar("SELECT count(*) FROM settlement") == 1 and w.scalar("SELECT count(*) FROM moderation_action") == 1
