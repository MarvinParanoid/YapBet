"""M1.8 stream D: the remaining economic vectors through the database path (contracts §4.2, §10.1), in both
visibilities. Expected figures come from the vector files only.

* the 68 event-time ``cutoff-settlement.json`` cases (62 with an event time): every case is built with the real
  operations (predictions placed one after the other, the market closed by the worker). The vector's microsecond offsets
  cannot be reproduced on a real clock, so the cutoff is mapped onto the *recorded* prediction times by the vector's
  rule (late when ``t >= event_time``): the real event time is the recorded time of the first prediction the vector
  marks late, or one microsecond after the last prediction when none is late;
* the 24 ``CANCELLED`` pool cases with their own cause, each through the real exit: admin cancel (HTTP, owner), staff
  removal (HTTP, moderator), the no-proposal void of a closed market (worker), the dispute without any eligible voter
  (worker), the creator's cancel (HTTP);
* the four beyond-schema cases (``POOL-E14``, ``POOL-E15``, ``POOL-E21``, ``CH-E14``) stay pure-replay by rule, listed.
"""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from tests.challenges.b8_support import remove_market, staff_member
from tests.markets.test_b_predictions import make_market
from tests.markets.test_f_vectors import VECTORS, _community, _drain, _entries, _expected, _users
from tests.markets.world import DAY, Member, World
from tests.support.auth import login
from yapbet.markets import core, resolution_slice
from yapbet.markets.predictions import place_prediction
from yapbet.resolution.proposals import EvidenceIn

pytestmark = pytest.mark.db

CUTOFF: list[dict[str, Any]] = json.loads((VECTORS / "cutoff-settlement.json").read_text(encoding="utf-8"))["cases"]
POOL: list[dict[str, Any]] = json.loads((VECTORS / "pool-settlement.json").read_text(encoding="utf-8"))["cases"]
CANCELLED = [c for c in POOL if c["resolution"]["outcome"] == "CANCELLED"]
NOTE = [EvidenceIn("NOTE", "Recorded by the vector replay.")]
OPEN_CAUSES = ("ADMIN_CANCELLED", "MODERATION_REMOVED", "CREATOR_CANCELLED")


def _kind(case: dict[str, Any]) -> str:
    res = case["resolution"]
    return res["void_cause"] if res["outcome"] == "CANCELLED" else "PROPOSAL"


def test_the_vector_sets_are_complete_and_the_beyond_schema_cases_are_listed() -> None:
    assert len(CUTOFF) == 68 and sum(c["resolution"]["event_time_us"] is not None for c in CUTOFF) == 62
    assert all(c["policy"] is not None for c in CUTOFF)
    assert {_kind(c) for c in CUTOFF} == {"PROPOSAL", "ADMIN_CANCELLED", "MODERATION_REMOVED", "RESOLVER_UNAVAILABLE",
                                          "NO_ELIGIBLE_REVIEWER"}  # fmt: skip
    assert len(CANCELLED) == 24 and all(c["policy"] is not None for c in CANCELLED)
    causes = sorted(_kind(c) for c in CANCELLED)
    assert [causes.count(k) for k in ("MODERATION_REMOVED", "RESOLVER_UNAVAILABLE", "ADMIN_CANCELLED",
                                      "NO_ELIGIBLE_REVIEWER", "CREATOR_CANCELLED")] == [11, 5, 4, 3, 1]  # fmt: skip
    # the only cases no community can host (stakes beyond the schema's stake_cap of 10^10 yip): pure replay, by rule
    beyond = sorted(c["id"] for c in POOL if c["policy"] is None)
    assert beyond == ["POOL-E14", "POOL-E15", "POOL-E21"]  # (CH-E14 is listed in test_f_vectors)


def _build(w: World, case: dict[str, Any], visibility: str) -> tuple[core.Market, dict[UUID, str], dict[str, UUID]]:
    kind = _kind(case)
    # a dispute's electorate is the community minus its participants: no bystanders where the vote must not exist
    extra = [] if kind == "NO_ELIGIBLE_REVIEWER" else ["watcher", "w2", "w3"]
    names = ["resolver", *extra, *dict.fromkeys(p["member"] for p in case["predictions"])]
    users = _users(w, case, names)
    cid = _community(w, users, case["policy"])
    client = TestClient(w.app, raise_server_exceptions=False)
    owner = Member("resolver", users["resolver"], client, login(client, w.pool, users["resolver"]))
    # an admin cancel is the owner acting on a market somebody else created; every other path is the resolver's own
    creator = Member("watcher", users["watcher"], client, None) if kind == "ADMIN_CANCELLED" else owner  # type: ignore[arg-type]
    m = make_market(w, creator, cid, visibility=visibility, resolver=owner)
    for p in sorted(case["predictions"], key=lambda p: p["seq"]):
        with w.tx() as tx:
            place_prediction(tx, w.ctx, market_id=m.id, user_id=users[p["member"]], side=p["side"],
                             stake=int(p["stake"]), declaration="NO")  # fmt: skip
    users["_owner_client"] = owner  # type: ignore[assignment]
    return m, {u: n for n, u in users.items() if isinstance(u, UUID)}, users


def _real_event_time(w: World, case: dict[str, Any], m: core.Market) -> Any:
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


def _replay(w: World, cases: list[dict[str, Any]], visibility: str) -> None:
    built = {c["id"]: _build(w, c, visibility) for c in cases}
    staff = staff_member(w, "MODERATOR")
    for case in cases:  # the causes that act on an open market, through the real operations
        m, _, users = built[case["id"]]
        match _kind(case):
            case "ADMIN_CANCELLED" | "CREATOR_CANCELLED" as cause:
                r = users["_owner_client"].post(f"/api/v1/markets/{m.id}/cancellation", {"reason": "Vector replay."})  # type: ignore[attr-defined]
                assert r.status_code == 200, (case["id"], cause, r.text)
            case "MODERATION_REMOVED":
                r = remove_market(staff, str(m.id), "Breaks the house rules.")
                assert r.status_code == 200, (case["id"], r.text)
    w.advance_clock(21 * 60)
    _drain(w)  # the worker closes every open market
    for case in cases:
        m, _, users = built[case["id"]]
        kind = _kind(case)
        if kind in ("RESOLVER_UNAVAILABLE", *OPEN_CAUSES):
            continue
        res = case["resolution"]
        outcome = "YES" if kind == "NO_ELIGIBLE_REVIEWER" else res["outcome"]
        event = None if kind == "NO_ELIGIBLE_REVIEWER" else _real_event_time(w, case, m)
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
    for case in cases:
        m, labels, _ = built[case["id"]]
        _check(w, case, m.id, labels)
        if _kind(case) != "PROPOSAL":
            assert w.scalar("SELECT void_cause FROM settlement WHERE market_id = %s", m.id) == _kind(case)
    assert w.scalar("SELECT count(*) FROM settlement") == len(cases)
    late = sum(1 for c in cases if c["expected"]["settlement"]["late_refund_total"] > 0)
    assert w.scalar("SELECT count(*) FROM settlement WHERE late_refund_total > 0") == late
    w.assert_invariants()


@pytest.mark.parametrize("visibility", ["OPEN", "NAMES_HIDDEN"])
def test_cutoff_vectors_through_the_database(world: World, visibility: str) -> None:
    _replay(world, CUTOFF, visibility)


@pytest.mark.parametrize("visibility", ["OPEN", "NAMES_HIDDEN"])
def test_cancelled_pool_vectors_each_through_its_own_exit(world: World, visibility: str) -> None:
    _replay(world, CANCELLED, visibility)
