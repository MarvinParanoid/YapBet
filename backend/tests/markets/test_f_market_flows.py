"""Stream F markets through the API on real PostgreSQL (M1.3 contracts §3.2, §7.3, §8, §11.3): the exact figures of
markets M1 and M2, one-sided refunds, event voids, no stakes, closure by ``advance`` and duplicate settlement.

Expected amounts are computed independently in the tests (plain integer arithmetic of accounting §5.2, not
``compute_settlement``) and compared with the postings entry by entry.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest

from tests.markets.world import DAY, YAP, Member, World, code, market_body
from yapbet.ledger.settlement import settle_market
from yapbet.markets import core as service

pytestmark = pytest.mark.db


def create_market(w: World, creator: Member, cid: UUID, **kw: Any) -> dict[str, Any]:
    resp = creator.post(f"/api/v1/communities/{cid}/markets", market_body(w, cid, **kw))
    assert resp.status_code == 201, resp.text
    return dict(resp.json()["data"])


def predict(m: Member, market_id: str, side: str, stake: int) -> Any:
    # D76: the first prediction of a member needs an influence declaration; repeating the same value changes nothing
    body = {"side": side, "stake": str(stake), "influence_declaration": "NO"}
    return m.post(f"/api/v1/markets/{market_id}/predictions", body)


def propose(m: Member, market_id: str, outcome: str, note: str = "The result was announced.") -> Any:
    return m.post(
        f"/api/v1/markets/{market_id}/resolution", {"outcome": outcome, "evidence": [{"kind": "NOTE", "text": note}]}
    )


def close(w: World, market: dict[str, Any]) -> None:
    w.advance_clock(21 * 60)
    assert w.run_worker() >= 1
    assert w.scalar("SELECT status FROM market WHERE id = %s", market["market_id"]) == "CLOSED"


def settlement_row(w: World, market_id: str) -> tuple[Any, ...]:
    rows = w.rows(
        """SELECT settlement_kind, settlement_reason, outcome, total, residual, winning_pool, losing_pool, scored
             FROM settlement WHERE market_id = %s""",
        market_id,
    )
    assert len(rows) == 1
    return rows[0]


def lines(w: World, market_id: str) -> dict[str, tuple[int, int, int]]:
    names = {m.user_id: m.name for m in w.members.values()}
    rows = w.rows(
        """SELECT l.user_id, l.payout, l.residual_share, l.amount FROM settlement_line l
             JOIN settlement s ON s.id = l.settlement_id WHERE s.market_id = %s""",
        market_id,
    )
    return {names[UUID(str(u))]: (int(p), int(r), int(a)) for u, p, r, a in rows}


def test_market_m1_undisputed_yes_pays_bob_50_yap(world: World) -> None:
    """§7.3 M1: Bob YES 30 YAP, Carol NO 20 YAP, Alice proposes YES; the window passes; the worker settles."""
    w = world
    alice, bob, carol = w.member("Alice"), w.member("Bob", fund=100 * YAP), w.member("Carol", fund=100 * YAP)
    cid = w.community(alice, [bob, carol])
    market = create_market(w, alice, cid)
    mid = market["market_id"]
    assert market["status"] == "OPEN" and market["rules"]["dispute_window"] == "PT24H"
    assert predict(bob, mid, "YES", 30 * YAP).status_code == 201
    assert predict(carol, mid, "NO", 20 * YAP).status_code == 201
    close(w, market)
    assert propose(alice, mid, "YES").status_code == 201
    w.advance_clock(DAY + 1)
    assert w.run_worker() == 1

    # independent figures: T = 50 000 000, W = 30 000 000, q_bob = floor(T·30e6 / W) = 50 000 000, residual 0
    t_total, winners = 30 * YAP + 20 * YAP, 30 * YAP
    q_bob, r_bob = divmod(t_total * 30 * YAP, winners)
    assert (q_bob, r_bob) == (50_000_000, 0)
    assert w.postings(market_id=UUID(mid)) == [
        ("STAKE", {"Bob": -30_000_000, "escrow": 30_000_000}),
        ("STAKE", {"Carol": -20_000_000, "escrow": 20_000_000}),
        ("SETTLEMENT", {"escrow": -50_000_000, "Bob": q_bob}),
    ]
    assert settlement_row(w, mid) == ("WINNER", "WINNER", "YES", 50_000_000, 0, 30_000_000, 20_000_000, True)
    assert lines(w, mid) == {"Bob": (50_000_000, 0, 50_000_000), "Carol": (0, 0, 0)}
    assert w.balance(bob) == 120 * YAP and w.balance(carol) == 80 * YAP

    got = bob.get(f"/api/v1/markets/{mid}/settlement").json()["data"]
    assert got["state"] == "SETTLED" and got["summary"]["kind"] == "WINNER"
    assert got["totals"] == {"pool_total": "50000000", "payout_total": "50000000", "residual": "0"}
    assert [(ln["member"]["cmid"], ln["payout"], ln["net"], ln["outcome"]) for ln in got["lines"]] == [
        (w.cmid(cid, bob), "50000000", "20000000", "WON"),
        (w.cmid(cid, carol), "0", "-20000000", "LOST"),
    ]
    view = bob.get(f"/api/v1/markets/{mid}").json()["data"]
    assert view["status"] == "SETTLED"
    assert view["my_position"]["outcome"] == "WON" and view["my_position"]["payout"] == "50000000"
    assert view["resolution"]["proposed_outcome"] == "YES"
    types = [r[0] for r in w.rows("SELECT entry_type FROM log_entry WHERE community_id = %s ORDER BY idx", cid)]
    assert types[-6:] == [
        "MARKET_OPENED",
        "PREDICTION_ACCEPTED",
        "PREDICTION_ACCEPTED",
        "MARKET_CLOSED",
        "RESOLUTION_PROPOSED",
        "MARKET_SETTLED",
    ]


def test_market_m2_disputed_change_to_yes_gives_the_residual_yip_to_erin(world: World) -> None:
    """§7.3 M2: Bob YES 10, Carol NO 10, Erin YES 20; Alice proposes NO; Bob disputes; Dave (named reviewer)
    decides CHANGE → YES; 13 333 333 / 26 666 667 yip, the 1-yip residual to the larger remainder (Erin)."""
    w = world
    alice, bob, carol = w.member("Alice"), w.member("Bob", fund=100 * YAP), w.member("Carol", fund=100 * YAP)
    dave, erin = w.member("Dave"), w.member("Erin", fund=100 * YAP)
    cid = w.community(alice, [bob, carol, dave, erin])
    market = create_market(w, alice, cid, reviewer=dave)
    mid = market["market_id"]
    assert market["reviewer"]["cmid"] == w.cmid(cid, dave)
    for m, side, stake in ((bob, "YES", 10), (carol, "NO", 10), (erin, "YES", 20)):
        assert predict(m, mid, side, stake * YAP).status_code == 201
    close(w, market)
    assert propose(alice, mid, "NO").status_code == 201
    w.advance_clock(3600)
    resp = bob.post(
        f"/api/v1/markets/{mid}/disputes",
        {
            "ground": "WRONG_OUTCOME",
            "reason": "The official result says YES.",
            "evidence": [{"kind": "LINK", "url": "https://example.org/result"}],
        },
    )
    assert resp.status_code == 201, resp.text
    dispute = resp.json()["data"]
    assert dispute["decider"]["step"] == "NAMED_REVIEWER" and dispute["decider"]["reviewer"]["cmid"] == w.cmid(
        cid, dave
    )
    assert dispute["claims"][0]["is_mine"] and dispute["claims"][0]["evidence"][0]["kind"] == "LINK"
    assert dave.get(f"/api/v1/markets/{mid}/dispute").json()["data"]["decider"]["i_am_eligible"] is True
    resp = dave.post(
        f"/api/v1/markets/{mid}/dispute/decision",
        {"decision": "CHANGE", "outcome": "YES", "reason": "The source says YES."},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["status"] == "SETTLED"

    # independent: T = 40e6, W = 30e6; Bob 40e6·10e6/30e6 = 13 333 333 r 10e6; Erin ·20e6 = 26 666 666 r 20e6
    t_total, winners = 40 * YAP, 30 * YAP
    q_bob, r_bob = divmod(t_total * 10 * YAP, winners)
    q_erin, r_erin = divmod(t_total * 20 * YAP, winners)
    residual = t_total - q_bob - q_erin
    assert (q_bob, q_erin, residual) == (13_333_333, 26_666_666, 1) and r_erin > r_bob
    assert w.postings(market_id=UUID(mid))[-1] == (
        "SETTLEMENT",
        {"escrow": -40_000_000, "Bob": 13_333_333, "Erin": q_erin + residual},
    )
    assert settlement_row(w, mid)[:5] == ("WINNER", "WINNER", "YES", 40_000_000, 1)
    assert lines(w, mid) == {
        "Bob": (13_333_333, 0, 13_333_333),
        "Carol": (0, 0, 0),
        "Erin": (26_666_667, 1, 26_666_667),
    }
    decided = dave.get(f"/api/v1/markets/{mid}/dispute").json()["data"]
    assert decided["status"] == "DECIDED" and decided["decision"]["decision"] == "CHANGE"
    assert decided["decision"]["outcome"] == "YES"


def test_one_sided_market_refunds_every_stake(world: World) -> None:
    w = world
    alice, bob, carol = w.member("Alice"), w.member("Bob", fund=10 * YAP), w.member("Carol", fund=10 * YAP)
    cid = w.community(alice, [bob, carol])
    market = create_market(w, alice, cid)
    mid = market["market_id"]
    assert predict(bob, mid, "YES", 3 * YAP).status_code == 201
    assert predict(carol, mid, "YES", 2 * YAP).status_code == 201
    close(w, market)
    assert propose(alice, mid, "YES").status_code == 201
    w.advance_clock(DAY)
    assert w.run_worker() == 1
    assert settlement_row(w, mid)[:5] == ("ONE_SIDED_REFUND", "NO_LOSING_STAKE", "YES", 5 * YAP, 0)
    assert w.postings(market_id=UUID(mid))[-1] == ("REFUND", {"escrow": -5 * YAP, "Bob": 3 * YAP, "Carol": 2 * YAP})
    assert w.balance(bob) == 10 * YAP and w.balance(carol) == 10 * YAP
    got = carol.get(f"/api/v1/markets/{mid}/settlement").json()["data"]
    assert {ln["outcome"] for ln in got["lines"]} == {"REFUNDED"}


def test_invalid_proposal_is_an_event_void_refund(world: World) -> None:
    w = world
    alice, bob, carol = w.member("Alice"), w.member("Bob", fund=10 * YAP), w.member("Carol", fund=10 * YAP)
    cid = w.community(alice, [bob, carol])
    market = create_market(w, alice, cid)
    mid = market["market_id"]
    assert predict(bob, mid, "YES", 3 * YAP).status_code == 201
    assert predict(carol, mid, "NO", 2 * YAP).status_code == 201
    close(w, market)
    assert propose(alice, mid, "INVALID").status_code == 201
    w.advance_clock(DAY)
    assert w.run_worker() == 1
    row = settlement_row(w, mid)
    assert row == ("EVENT_VOID", "INVALID", "INVALID", 5 * YAP, 0, None, None, False)
    assert w.postings(market_id=UUID(mid))[-1] == ("REFUND", {"escrow": -5 * YAP, "Bob": 3 * YAP, "Carol": 2 * YAP})


def test_market_without_predictions_settles_no_stakes_without_a_posting(world: World) -> None:
    w = world
    alice, bob = w.member("Alice"), w.member("Bob")
    cid = w.community(alice, [bob])
    market = create_market(w, alice, cid)
    mid = market["market_id"]
    close(w, market)
    assert propose(alice, mid, "NO").status_code == 201
    w.advance_clock(DAY)
    assert w.run_worker() == 1
    assert settlement_row(w, mid)[:5] == ("NO_STAKES", "NO_STAKES", "NO", 0, 0)
    assert w.postings(market_id=UUID(mid)) == []
    assert w.scalar("SELECT posting_id FROM settlement WHERE market_id = %s", mid) is None


def test_prediction_after_close_is_market_closed_and_the_request_closes_the_market(world: World) -> None:
    """No worker run: the refused request's own ``advance`` commits the M5 closure (MARKET_CLOSED, C3)."""
    w = world
    alice, bob = w.member("Alice"), w.member("Bob", fund=10 * YAP)
    cid = w.community(alice, [bob])
    market = create_market(w, alice, cid)
    mid = market["market_id"]
    assert predict(bob, mid, "YES", YAP).status_code == 201
    w.advance_clock(20 * 60)  # exactly close_at + ε: t ≥ close_at
    resp = predict(bob, mid, "YES", YAP)
    assert resp.status_code == 409 and code(resp) == "MARKET_CLOSED"
    assert w.scalar("SELECT status FROM market WHERE id = %s", mid) == "CLOSED"
    assert w.scalar("SELECT count(*) FROM log_entry WHERE entry_type = 'MARKET_CLOSED' AND source_id = %s", mid) == 1
    assert w.scalar("SELECT count(*) FROM prediction WHERE market_id = %s", mid) == 1
    assert w.balance(bob) == 9 * YAP


def test_duplicate_settlement_is_a_no_op(world: World) -> None:
    """A second worker round, a second ``advance`` and a direct second ``settle_market`` change nothing."""
    w = world
    alice, bob, carol = w.member("Alice"), w.member("Bob", fund=10 * YAP), w.member("Carol", fund=10 * YAP)
    cid = w.community(alice, [bob, carol])
    market = create_market(w, alice, cid)
    mid = market["market_id"]
    assert predict(bob, mid, "YES", 3 * YAP).status_code == 201
    assert predict(carol, mid, "NO", 2 * YAP).status_code == 201
    close(w, market)
    assert propose(alice, mid, "NO").status_code == 201
    w.advance_clock(DAY)
    assert w.run_worker() == 1
    before = w.postings(market_id=UUID(mid))
    assert w.run_worker() == 0
    with w.tx() as tx:
        assert service.advance_by_id(tx, w.ctx, UUID(mid), frozen=service.Frozen.RAISE) is not None
        again = settle_market(
            tx,
            community_id=cid,
            market_id=UUID(mid),
            leaves=[],
            outcome="YES",
            event_time=None,
            void_cause=None,
            resolution_id=None,
            dispute_id=None,
            input_commitment=b"\0" * 32,
            t=w.now(),
        )
    assert again.created is False and again.kind == "WINNER"
    assert w.postings(market_id=UUID(mid)) == before
    assert w.scalar("SELECT count(*) FROM settlement WHERE market_id = %s", mid) == 1
    assert w.scalar("SELECT count(*) FROM log_entry WHERE entry_type = 'MARKET_SETTLED' AND source_id = %s", mid) == 1
