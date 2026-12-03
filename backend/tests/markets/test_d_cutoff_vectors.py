"""M1.8 stream D: the 68 event-time ``cutoff-settlement.json`` cases through the database path, in both visibilities
(contracts §4.2, §10.1). Expected figures come from the vector file only. Every case is built with the real
operations (predictions placed one after the other, the market closed by the worker); the vector's microsecond
offsets cannot be reproduced on a real clock, so the cutoff is mapped onto the *recorded* prediction times by the one
rule the vector states (a prediction is late when ``accepted_at >= event_time``): the real event time is the
acceptance time of the first prediction the vector marks late, or one microsecond after the last prediction when none
is late. The void cases run the real exits where one exists: the no-proposal void of a closed market
(``RESOLVER_UNAVAILABLE``, worker) and the dispute without a vote (``NO_ELIGIBLE_REVIEWER``, worker); the two
direct causes (``ADMIN_CANCELLED``, ``MODERATION_REMOVED``) call the one void function with the vector's cause —
their operations are proven in the admin-cancel and removal suites with their own figures. Nothing is skipped."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from tests.markets.test_b_predictions import make_market
from tests.markets.test_f_vectors import VECTORS, _community, _drain, _entries, _expected, _users
from tests.markets.world import DAY, Member, World
from yapbet.markets import commitments, core, resolution_slice
from yapbet.markets.predictions import place_prediction
from yapbet.resolution.proposals import EvidenceIn

pytestmark = pytest.mark.db

CASES: list[dict[str, Any]] = json.loads((VECTORS / "cutoff-settlement.json").read_text(encoding="utf-8"))["cases"]
NOTE = [EvidenceIn("NOTE", "Recorded by the cutoff vector replay.")]
DIRECT = ("ADMIN_CANCELLED", "MODERATION_REMOVED")


def _kind(case: dict[str, Any]) -> str:
    res = case["resolution"]
    return res["void_cause"] if res["outcome"] == "CANCELLED" else "PROPOSAL"


def test_the_cutoff_vector_set_is_complete() -> None:
    assert len(CASES) == 68 and all(c["policy"] is not None for c in CASES)
    assert {_kind(c) for c in CASES} == {"PROPOSAL", "ADMIN_CANCELLED", "MODERATION_REMOVED", "RESOLVER_UNAVAILABLE",
                                         "NO_ELIGIBLE_REVIEWER"}  # fmt: skip


def _build(w: World, case: dict[str, Any], visibility: str) -> tuple[core.Market, dict[UUID, str], dict[str, UUID]]:
    needs_closed_electorate = _kind(case) == "NO_ELIGIBLE_REVIEWER"
    # the electorate of a dispute is the community minus its participants: no bystanders where the vote must not exist
    extra = [] if needs_closed_electorate else ["watcher", "w2", "w3"]
    names = ["resolver", *extra, *dict.fromkeys(p["member"] for p in case["predictions"])]
    users = _users(w, case, names)
    cid = _community(w, users, case["policy"])
    resolver = Member("resolver", users["resolver"], None, None)  # type: ignore[arg-type]
    m = make_market(w, resolver, cid, visibility=visibility)
    for p in sorted(case["predictions"], key=lambda p: p["seq"]):
        with w.tx() as tx:
            place_prediction(tx, w.ctx, market_id=m.id, user_id=users[p["member"]], side=p["side"],
                             stake=int(p["stake"]), declaration="NO")  # fmt: skip
    return m, {u: n for n, u in users.items()}, users


def _real_event_time(w: World, case: dict[str, Any], m: core.Market, users: dict[str, UUID]) -> Any:
    event_us = case["resolution"]["event_time_us"]
    if event_us is None or case["resolution"]["outcome"] == "INVALID":
        return None
    preds = sorted(case["predictions"], key=lambda p: p["seq"])
    late = [p for p in preds if p["t_us"] >= event_us]
    rows = w.rows("SELECT t FROM prediction WHERE market_id = %s ORDER BY t, seq", m.id)
    assert len(rows) == len(preds)
    if late:
        return rows[len(preds) - len(late)][0]
    return rows[-1][0] + timedelta(microseconds=1) if rows else m.close_at - timedelta(microseconds=1)


def _check(w: World, case: dict[str, Any], mid: UUID, labels: dict[UUID, str]) -> None:
    s = case["expected"]["settlement"]
    assert _entries(w, labels, market_id=mid) == _expected(case), case["id"]
    row = w.rows(
        """SELECT settlement_kind, settlement_reason, outcome, void_cause, scored, total, eligible_total,
                  late_refund_total, winning_pool, losing_pool, residual FROM settlement WHERE market_id = %s""",
        mid,
    )
    void = s["settlement_kind"] == "EVENT_VOID"
    assert row == [(s["settlement_kind"], s["settlement_reason"], s["outcome"], s["void_cause"], s["scored"],
                    s["total"], s["eligible_total"], s["late_refund_total"],
                    None if void else s["winning_pool"], None if void else s["losing_pool"], s["residual"])
                   ], case["id"]  # fmt: skip
    got = {
        labels[UUID(str(u))]: (int(sk), int(es), int(p), int(r), int(lr), int(a))
        for u, sk, es, p, r, lr, a in w.rows(
            """SELECT l.user_id, l.stake_total, l.eligible_stake, l.payout, l.residual_share, l.late_refund, l.amount
                 FROM settlement_line l JOIN settlement s ON s.id = l.settlement_id WHERE s.market_id = %s""",
            mid,
        )
    }
    want = {ln["member"]: (ln["stake_total"], ln["eligible_stake"], ln["payout"], ln["residual_share"],
                           ln["late_refund"], ln["amount"]) for ln in case["expected"]["lines"]}  # fmt: skip
    assert got == want, case["id"]
    assert w.scalar("SELECT balance FROM ledger_account WHERE kind = 'MARKET_ESCROW' AND market_id = %s", mid) == 0


@pytest.mark.parametrize("visibility", ["OPEN", "NAMES_HIDDEN"])
def test_cutoff_vectors_through_the_database(world: World, visibility: str) -> None:
    w = world
    built = {c["id"]: _build(w, c, visibility) for c in CASES}
    for case in CASES:  # causes that act on an open market
        if _kind(case) in DIRECT:
            m, _, _ = built[case["id"]]
            with w.tx() as tx:
                commitments.void_settlement(
                    tx, w.ctx, core.lock_market(tx, m.id), void_cause=case["resolution"]["void_cause"], t=tx.now()
                )
    w.advance_clock(21 * 60)
    _drain(w)  # the worker closes every open market
    for case in CASES:
        m, _, users = built[case["id"]]
        kind = _kind(case)
        if kind in ("RESOLVER_UNAVAILABLE", *DIRECT):
            continue
        res = case["resolution"]
        outcome = "YES" if kind == "NO_ELIGIBLE_REVIEWER" else res["outcome"]
        event = None if kind == "NO_ELIGIBLE_REVIEWER" else _real_event_time(w, case, m, users)
        with w.tx() as tx:
            resolution_slice.propose(tx, w.ctx, market_id=m.id, user_id=users["resolver"], outcome=outcome,
                                     evidence=NOTE, event_time=event)  # fmt: skip
        if kind == "NO_ELIGIBLE_REVIEWER":
            claimant = case["predictions"][0]["member"]
            with w.tx() as tx:
                resolution_slice.open_dispute(tx, w.ctx, market_id=m.id, user_id=users[claimant],
                                              ground="WRONG_OUTCOME", reason="It did not happen.", evidence=NOTE)  # fmt: skip
    _drain(w)
    w.advance_clock(DAY + 60)
    _drain(w)
    w.advance_clock(30 * DAY)  # past resolve_by + 144 h: the no-proposal void
    _drain(w)
    for case in CASES:
        m, labels, _ = built[case["id"]]
        _check(w, case, m.id, labels)
        if _kind(case) in ("RESOLVER_UNAVAILABLE", "NO_ELIGIBLE_REVIEWER"):
            assert w.scalar("SELECT void_cause FROM settlement WHERE market_id = %s", m.id) == _kind(case)
    assert w.scalar("SELECT count(*) FROM settlement") == len(CASES)
    late = sum(1 for c in CASES if c["expected"]["settlement"]["late_refund_total"] > 0)
    assert late >= 30 and w.scalar("SELECT count(*) FROM settlement WHERE late_refund_total > 0") == late
    w.assert_invariants()
