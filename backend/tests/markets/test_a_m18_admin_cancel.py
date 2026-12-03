"""M1.8 stream A — admin cancel (M7): an active owner/admin without a position, not the subject, voids an ``OPEN`` or
``CLOSED`` market (``ADMIN_CANCELLED``): every stake refunded exactly through the settlement engine, audited with the
reason, refused under ``settlement_frozen``; in both visibilities with own-facts errors only (PRV-R6, T-PRV-07)."""

from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

import pytest

from tests.markets.a18_support import closed_market, propose, vworld
from tests.markets.a_support import problem, same_404
from tests.markets.s0_support import (
    YAP,
    Cast,
    cast,
    close_market,
    entries,
    freeze_settlement,
    lift_settlement,
    make_market,
    place,
    refresh,
    settlement,
    status,
    verify_settled,
)
from tests.markets.world import World

pytestmark = pytest.mark.db
world = vworld


def cancel(who: Any, m: Any, reason: str = "The question is unresolvable.", **kw: Any) -> Any:
    return who.post(f"/api/v1/markets/{m.id}/cancellation", {"reason": reason}, **kw)


def staked(w: World, c: Cast, *, visibility: str = "OPEN", close: bool = False) -> Any:
    """Created by Bob (a plain member), Carol YES 30 and Dave NO 20 (Bob has no position)."""
    m = make_market(w, c.bob, c.cid, visibility=visibility, resolver=c.frank)
    place(m, c.carol, "YES", 30 * YAP)
    place(m, c.dave, "NO", 20 * YAP)
    return close_market(w, m) if close else m


@pytest.mark.parametrize("close", [False, True], ids=["open", "closed"])
def test_admin_cancel_voids_with_exact_refunds_and_an_audit_record(world: World, close: bool) -> None:
    w = world
    c = cast(w)
    m = staked(w, c, close=close)
    r = cancel(c.alice, m)
    assert r.status_code == 200 and r.json()["data"]["status"] == "SETTLED", r.text
    assert r.json()["data"]["settlement_summary"]["void_cause"] == "ADMIN_CANCELLED"
    assert (w.balance(c.carol), w.balance(c.dave), w.balance(c.bob)) == (100 * YAP, 100 * YAP, 100 * YAP)
    assert w.postings(market_id=m.id)[-1] == ("REFUND", {"escrow": -50 * YAP, "Carol": 30 * YAP, "Dave": 20 * YAP})
    row = settlement(w, m)
    assert (row["kind"], row["outcome"], row["void_cause"], row["scored"]) == (
        "EVENT_VOID", "CANCELLED", "ADMIN_CANCELLED", False
    )  # fmt: skip
    payload = verify_settled(
        w, m, outcome="CANCELLED", void_cause="ADMIN_CANCELLED", amounts={"Carol": 30 * YAP, "Dave": 20 * YAP}
    )
    assert payload["resolution"]["proposal_entry"] is None and payload["resolution"]["decision_entry"] is None
    audit = w.rows("SELECT actor_id, target_id, reason, details FROM audit_event WHERE action = 'MARKET_CANCELLED'")
    assert audit == [(c.alice.user_id, m.id, "The question is unresolvable.", {"void_cause": "ADMIN_CANCELLED"})]
    assert len(entries(w, c.cid).get("MARKET_CLOSED", [])) == (1 if close else 0)
    problem(cancel(c.alice, m), 409, "INVALID_STATE")  # already void: a second request changes nothing
    assert w.scalar("SELECT count(*) FROM settlement") == 1


def test_an_admin_role_works_like_the_owner(world: World) -> None:
    w = world
    c = cast(w)
    w.owner.execute(
        "UPDATE yapbet.membership SET role = 'ADMIN' WHERE community_id = %s AND user_id = %s", (c.cid, c.erin.user_id)
    )
    m = staked(w, c)
    assert cancel(c.erin, m).status_code == 200
    assert settlement(w, m)["void_cause"] == "ADMIN_CANCELLED"


def test_admin_cancel_refusals_depend_on_the_callers_own_facts_only(world: World) -> None:
    w = world
    c = cast(w)
    w.owner.execute(
        "UPDATE yapbet.membership SET role = 'ADMIN' WHERE community_id = %s AND user_id IN (%s, %s)",
        (c.cid, c.erin.user_id, c.dave.user_id),
    )
    m = make_market(w, c.bob, c.cid, subject=c.erin, resolver=c.frank)
    place(m, c.carol, "YES", 30 * YAP)
    place(m, c.dave, "NO", 20 * YAP)  # Dave is an admin with a position
    problem(cancel(c.dave, m), 403, "NOT_ELIGIBLE")
    problem(cancel(c.erin, m), 403, "NOT_ELIGIBLE")  # an admin who is the subject
    outsider = w.member("Zed")
    same_404(cancel(outsider, m), outsider.post(f"/api/v1/markets/{uuid4()}/cancellation", {"reason": "r"}))
    assert status(w, m) == "OPEN" and w.scalar("SELECT count(*) FROM settlement") == 0
    assert cancel(c.alice, m).status_code == 200  # the owner holds no position and is not the subject


def test_a_plain_member_is_forbidden_and_nothing_is_written(world: World) -> None:
    w = world
    c = cast(w)
    m = staked(w, c)
    problem(cancel(c.erin, m), 403, "FORBIDDEN")
    assert (
        status(w, m) == "OPEN" and w.scalar("SELECT count(*) FROM audit_event WHERE action = 'MARKET_CANCELLED'") == 0
    )


@pytest.mark.parametrize("stage", ["PROPOSED", "DISPUTED", "SETTLED"])
def test_admin_cancel_is_refused_after_a_proposal(world: World, stage: str) -> None:
    """State machines §3.3: once a proposal exists only moderation may void the market; a decided one is terminal."""
    w = world
    c = cast(w)
    m = closed_market(w, c, reviewer=c.erin)
    assert propose(c.alice, m, "NO").status_code == 201
    if stage in ("DISPUTED", "SETTLED"):
        assert c.bob.post(f"/api/v1/markets/{m.id}/disputes", {"ground": "OTHER", "reason": "r"}).status_code == 201
    if stage == "SETTLED":
        assert (
            c.erin.post(f"/api/v1/markets/{m.id}/dispute/decision", {"decision": "CONFIRM", "reason": "ok"}).status_code
            == 200
        )
    before = refresh(w, m)
    problem(cancel(c.alice, m), 409, "INVALID_STATE")
    assert status(w, m) == stage and w.scalar("SELECT count(*) FROM audit_event WHERE action = 'MARKET_CANCELLED'") == 0
    assert refresh(w, m).next_due_at == before.next_due_at


def test_admin_cancel_is_refused_while_settlements_are_frozen(world: World) -> None:
    w = world
    c = cast(w)
    m = staked(w, c, close=True)
    freeze_settlement(w)
    problem(cancel(c.alice, m), 503, "SETTLEMENT_FROZEN")
    assert status(w, m) == "CLOSED" and w.scalar("SELECT count(*) FROM settlement") == 0
    assert w.scalar("SELECT count(*) FROM audit_event WHERE action = 'MARKET_CANCELLED'") == 0
    lift_settlement(w)
    assert cancel(c.alice, m).status_code == 200 and status(w, m) == "SETTLED"


def test_admin_cancel_replays_with_the_same_key(world: World) -> None:
    w = world
    c = cast(w)
    m = staked(w, c)
    key = UUID("22222222-2222-4222-8222-222222222222")
    first, again = cancel(c.alice, m, key=key), cancel(c.alice, m, key=key)
    assert first.status_code == again.status_code == 200 and first.json() == again.json()
    assert again.headers.get("Idempotent-Replayed") == "true"
    assert w.scalar("SELECT count(*) FROM settlement") == 1
    assert w.scalar("SELECT count(*) FROM audit_event WHERE action = 'MARKET_CANCELLED'") == 1


def test_names_hidden_admin_cancel_exposes_no_participant(world: World) -> None:
    """The response and the audit record of a names-hidden void name no participant and no line; members see only
    their own line."""
    w = world
    c = cast(w)
    m = staked(w, c, visibility="NAMES_HIDDEN")
    r = cancel(c.alice, m)
    assert r.status_code == 200, r.text
    secret = [w.cmid(c.cid, x) for x in (c.carol, c.dave)] + [w.member_id(c.cid, x) for x in (c.carol, c.dave)]
    secret += [str(c.carol.user_id), str(c.dave.user_id)]
    audit = str(
        w.rows("SELECT actor_id, target_id, reason, details FROM audit_event WHERE action = 'MARKET_CANCELLED'")
    )
    assert not any(x in r.text for x in secret) and not any(x in audit for x in secret)
    mine = c.carol.get(f"/api/v1/markets/{m.id}/settlement").json()["data"]
    assert mine["my_line"]["payout"] == str(30 * YAP) and mine["my_line"]["outcome"] == "REFUNDED"
    assert c.erin.get(f"/api/v1/markets/{m.id}/settlement").json()["data"]["my_line"] is None
    assert w.postings(market_id=m.id)[-1] == ("REFUND", {"escrow": -50 * YAP, "Carol": 30 * YAP, "Dave": 20 * YAP})
    assert (w.balance(c.carol), w.balance(c.dave)) == (100 * YAP, 100 * YAP)
