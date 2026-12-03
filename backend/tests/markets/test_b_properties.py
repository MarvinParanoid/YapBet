"""Stream B of M1.6 — property tests (Hypothesis, test-only dependency, contracts §5.9):

* **T-PROP-01** — ``compute_settlement`` (the one settlement engine) against an independent re-implementation of
  accounting §5.2 for random prediction sets and outcomes: exact integer yip, conservation, no negative payout.
* **T-PROP-02** (placement subset) — random sequences of deposits (credited through the C1 path), predictions with
  and without probability, forecast revisions, zero-stake forecasts, clock moves, close, settlement (YES/NO/INVALID)
  and creator cancel, in an Open and a names-hidden market, through the API on real PostgreSQL. After every step:
  ACC-1…ACC-26 (``violations``), every member balance equal to an independent model, the double-entry identity
  ``mirror = liabilities + operator funds`` and the reserve identity against the model's on-chain figure at the cut
  (``mirror_at(cut) = Σ deposits`` → reconciliation ``PASS``); after settlement the payouts equal the independent
  reference and the forecast scores equal the model (D73), zero-stake forecasts having moved nothing (D64).
* **T-PROP-03** — replaying any prefix of the keyed requests with the same keys answers byte-identically and changes
  nothing.
"""

from __future__ import annotations

import os
import traceback
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from hypothesis import HealthCheck, Phase, given, settings
from hypothesis import strategies as st
from yapbet_canonical import compute_settlement

from tests.markets.test_b_predictions import (
    make_market,
)
from tests.markets.world import DAY, YAP, Member, World
from tests.support.auth import login
from yapbet.ledger import accounts
from yapbet.ledger.contracts import ReconcileResult
from yapbet.ledger.invariants import violations
from yapbet.markets import commitments, core

pytestmark = pytest.mark.db

STATS: dict[str, int] = defaultdict(int)
# M1.6 integration: a longer run multiplies every example budget (``YAPBET_HYPOTHESIS_SCALE=4``); CI uses the default
SCALE = max(1, int(os.environ.get("YAPBET_HYPOTHESIS_SCALE", "1")))


# --- an independent reference of accounting §5.2 (no import of the engine) ------------------------------------------


def reference(preds: list[tuple[int, str, str, int]], outcome: str) -> dict[str, int]:
    """``{member: amount credited}`` for predictions ``(seq, member, side, stake)`` without an event time."""
    stake: dict[str, int] = defaultdict(int)
    side: dict[str, str] = {}
    first: dict[str, int] = {}
    for seq, who, s, amount in sorted(preds):
        stake[who] += amount
        side.setdefault(who, s)
        first.setdefault(who, seq)
    if outcome in ("INVALID", "CANCELLED"):
        return dict(stake)
    total = sum(stake.values())
    win = sum(v for k, v in stake.items() if side[k] == outcome)
    if win in (0, total):
        return dict(stake)
    pay = {k: (total * v // win if side[k] == outcome else 0) for k, v in stake.items()}
    rest = total - sum(pay.values())
    ranking = sorted((k for k in stake if side[k] == outcome), key=lambda k: (-(total * stake[k] % win), first[k]))
    for k in ranking[:rest]:
        pay[k] += 1
    return pay


@settings(max_examples=1500 * SCALE, deadline=None)
@given(
    preds=st.lists(st.tuples(st.sampled_from("abcdef"), st.sampled_from(["YES", "NO"]),
                             st.integers(1, 10**12)), max_size=25),
    outcome=st.sampled_from(["YES", "NO", "INVALID", "CANCELLED"]),
)  # fmt: skip
def test_t_prop_01_settlement_conserves_and_matches_the_reference(
    preds: list[tuple[str, str, int]], outcome: str
) -> None:
    side_of: dict[str, str] = {}
    rows = []
    for seq, (who, wanted, amount) in enumerate(preds, 1):
        rows.append((seq, who, side_of.setdefault(who, wanted), amount))  # one side per member (REQ-P1)
    leaves = [{"seq": str(seq), "kind": "PREDICTION", "participant": who, "side": side, "stake": str(amount),
               "accepted_at": "2026-12-02T00:00:00.000000Z"} for seq, who, side, amount in rows]  # fmt: skip
    summary, lines = compute_settlement(leaves, outcome, None)
    got = {ln["participant"]: int(ln["amount"]) for ln in lines}
    assert got == reference(rows, outcome)
    assert sum(got.values()) == int(summary.total) == sum(a for *_, a in rows)
    assert all(int(ln["payout"]) >= 0 and int(ln["residual_share"]) in (0, 1) for ln in lines)
    assert int(summary.residual) < max(1, len(lines))


# --- T-PROP-02 / T-PROP-03 -------------------------------------------------------------------------------------------


@dataclass
class Model:
    """What the test expects, computed without the application: balances, deposits, predictions, forecasts."""

    balances: dict[UUID, int] = field(default_factory=lambda: defaultdict(int))
    deposits: int = 0
    preds: dict[UUID, list[tuple[int, UUID, str, int]]] = field(default_factory=lambda: defaultdict(list))
    forecasts: dict[UUID, dict[UUID, int | None]] = field(default_factory=lambda: defaultdict(dict))
    seq: dict[UUID, int] = field(default_factory=lambda: defaultdict(int))
    status: dict[UUID, str] = field(default_factory=dict)
    void_at: dict[UUID, Any] = field(default_factory=dict)  # M10 (M1.8 D114): resolve_by + 144 h, from the inputs


CAP = 10 * YAP
ops = st.one_of(
    st.tuples(st.just("predict"), st.integers(0, 4), st.integers(0, 1), st.sampled_from(["YES", "NO"]),
              st.sampled_from([YAP, 2 * YAP, 3 * YAP]), st.none() | st.integers(1, 99)),
    st.tuples(st.just("deposit"), st.integers(0, 4), st.integers(1, 15).map(lambda k: k * YAP // 2)),
    st.tuples(st.just("predict"), st.integers(0, 4), st.integers(0, 1), st.sampled_from(["YES", "NO"]),
              st.sampled_from([YAP // 2, YAP, 2 * YAP, 3 * YAP, 7 * YAP]), st.none() | st.integers(1, 99)),
    st.tuples(st.just("forecast"), st.integers(0, 4), st.integers(0, 1), st.none() | st.integers(1, 99)),
    st.tuples(st.just("clock"), st.integers(1, 400)),
)  # fmt: skip
endings = st.tuples(st.sampled_from(["YES", "NO", "INVALID", "CANCEL"]), st.sampled_from(["YES", "NO", "INVALID",
                                                                                          "CANCEL"]))  # fmt: skip


class Run:
    """The per-test state shared by every Hypothesis example (members are created once)."""

    def __init__(self, w: World) -> None:
        self.w = w
        self.model = Model()
        self.alice = w.member("Alice")
        self.people = [w.member(n) for n in ("Bob", "Carol", "Dave", "Erin", "Finn")]
        self.keyed: list[tuple[Member, str, dict[str, Any], UUID, int, bytes]] = []

    def post(self, who: Member, path: str, body: dict[str, Any]) -> Any:
        key = uuid4()
        r = who.post(path, body, key=key)
        self.keyed.append((who, path, body, key, r.status_code, r.content))
        return r

    def expect_predict(self, m: core.Market, who: Member, side: str, stake: int) -> str:
        mm = self.model
        if mm.status[m.id] != "OPEN":
            return "MARKET_CLOSED"
        mine = [p for p in mm.preds[m.id] if p[1] == who.user_id]
        if mine and mine[0][2] != side:
            return "OTHER_SIDE"
        if stake < YAP:
            return "BELOW_MIN_STAKE"
        if sum(p[3] for p in mine) + stake > CAP:
            return "OVER_STAKE_CAP"
        if mm.balances[who.user_id] < stake:
            return "INSUFFICIENT_BALANCE"
        return "OK"

    def sync_orphans(self, conn: Any) -> None:
        """M1.8 (D114, M10): a market that an aborted example left unresolved (Hypothesis stops an overrunning example
        with an exception that is not caught here) is no longer held forever: once ``resolve_by + 144 h`` has passed the
        time engine voids it and refunds every stake. The model applies exactly that rule, from its own inputs: the
        void must not happen before the deadline, and it refunds the stakes in full (``reference`` with CANCELLED)."""
        mm = self.model
        for mid, state in list(mm.status.items()):
            if state == "SETTLED":
                continue
            row = conn.execute(
                "SELECT m.status, s.void_cause, yb_now() FROM market m LEFT JOIN settlement s ON s.market_id = m.id"
                " WHERE m.id = %s",
                (mid,),
            ).fetchone()
            if row[0] == "SETTLED":
                assert row[1] == "RESOLVER_UNAVAILABLE" and row[2] >= mm.void_at[mid], (mid, row)
                for u, amount in reference(
                    [(s, str(u), side, a) for s, u, side, a in mm.preds[mid]], "CANCELLED"
                ).items():
                    mm.balances[UUID(u)] += amount
                mm.status[mid] = "SETTLED"

    def check(self) -> None:
        w, mm = self.w, self.model
        with w.pool.connection() as conn, conn.transaction():
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            self.sync_orphans(conn)
            assert violations(conn) == {}
            totals = accounts.ledger_totals(conn)
            cut = int(conn.execute("SELECT coalesce(max(height), 0) FROM chain_tx").fetchone()[0])  # type: ignore[index]
            mirror = accounts.mirror_at(conn, cut)
            for who in [self.alice, *self.people]:
                got = accounts.member_balances(conn, who.user_id).available
                assert got == mm.balances[who.user_id], who.name
        assert totals.mirror == totals.liabilities_and_operator_funds  # double entry (ACC-1)
        onchain = mm.deposits  # the model's I − O − F: only inbound transfers in this scenario
        result = ReconcileResult.PASS if mirror == onchain == totals.mirror else ReconcileResult.SHORTFALL
        assert result is ReconcileResult.PASS, (mirror, onchain, totals.mirror)
        STATS["checks"] += 1


def _settle(run: Run, m: core.Market, ending: str) -> None:
    w, mm = run.w, run.model
    if ending == "CANCEL":
        if mm.status[m.id] == "OPEN" and w.now() < m.close_at - timedelta(seconds=2):
            with w.tx() as tx:
                commitments.void_settlement(tx, w.ctx, core.lock_market(tx, m.id), void_cause="CREATOR_CANCELLED",
                                            t=tx.now())  # fmt: skip
            outcome = "CANCELLED"
        else:
            ending = "INVALID"
    if ending != "CANCEL":
        if w.scalar("SELECT status FROM market WHERE id = %s", m.id) == "OPEN":
            w.advance_clock(max(0.0, (m.close_at - w.now()).total_seconds()) + 1)
            w.run_worker()
        r = run.post(run.alice, f"/api/v1/markets/{m.id}/resolution",
                     {"outcome": ending, "evidence": [{"kind": "NOTE", "text": "Property run."}]})  # fmt: skip
        assert r.status_code == 201, r.text
        w.advance_clock(DAY + 1)
        w.run_worker()
        outcome = ending
    mm.status[m.id] = "SETTLED"
    pay = reference([(s, str(u), side, a) for s, u, side, a in mm.preds[m.id]], outcome)
    for u, amount in pay.items():
        mm.balances[UUID(u)] += amount
    # D73: the model's scores — last revision before close, non-null, stakers and zero-stake alike; none for voids
    want: dict[UUID, int] = {}
    if outcome in ("YES", "NO"):  # WINNER, ONE_SIDED_REFUND and NO_STAKES are all scored kinds
        want = {u: (p - (100 if outcome == "YES" else 0)) ** 2 for u, p in mm.forecasts[m.id].items() if p is not None}
    got = {UUID(str(u)): int(b) for u, b in w.rows("SELECT user_id, brier_e4 FROM forecast_score WHERE market_id = %s",
                                                    m.id)}  # fmt: skip
    assert got == want, (outcome, got, want)
    STATS[f"settled_{outcome}"] += 1


@settings(max_examples=150 * SCALE, deadline=None, phases=[Phase.explicit, Phase.reuse, Phase.generate],
          suppress_health_check=[HealthCheck.function_scoped_fixture,
                                                                    HealthCheck.too_slow])  # fmt: skip
@given(data=st.data())
def test_t_prop_02_03_random_placements_keep_every_invariant(world: World, data: st.DataObject) -> None:
    try:
        _example(world, data)
    except Exception:
        # an example run against shared database state cannot always be replayed by Hypothesis; print the first
        # failure itself so that it is never hidden behind a FlakyStrategyDefinition
        traceback.print_exc()
        raise


def _example(world: World, data: st.DataObject) -> None:  # noqa: PLR0912 - one branch per action
    w = world
    run: Run = getattr(world, "_b_run", None) or Run(w)
    world._b_run = run  # type: ignore[attr-defined]
    mm = run.model
    if not hasattr(world, "_b_cid"):
        world._b_cid = w.community(run.alice, run.people, stake_cap=CAP, min_stake=YAP)  # type: ignore[attr-defined]
    cid: UUID = world._b_cid  # type: ignore[attr-defined]
    for who in [run.alice, *run.people]:  # sessions do not survive the days the clock moves between examples
        who.session = login(who.client, w.pool, who.user_id)
    for who, amount in zip(run.people, data.draw(st.lists(st.integers(0, 24), min_size=5, max_size=5),
                                                 label="opening deposits (YAP/2)"), strict=True):  # fmt: skip
        if amount:
            w.fund(who, amount * YAP // 2)
            mm.balances[who.user_id] += amount * YAP // 2
            mm.deposits += amount * YAP // 2
    markets = [make_market(w, run.alice, cid), make_market(w, run.alice, cid, visibility="NAMES_HIDDEN")]
    for m in markets:
        mm.status[m.id] = "OPEN"
        mm.void_at[m.id] = m.resolve_by + timedelta(hours=144)
    steps = data.draw(st.lists(ops, min_size=4, max_size=24), label="steps")
    keyed_from = len(run.keyed)
    for op in steps:
        kind = op[0]
        if kind == "deposit":
            who = run.people[op[1]]
            w.fund(who, op[2])
            mm.balances[who.user_id] += op[2]
            mm.deposits += op[2]
        elif kind == "predict":
            _, i, mi, side, stake, prob = op
            who, m = run.people[i], markets[mi]
            expected = run.expect_predict(m, who, side, stake)
            body: dict[str, Any] = {"side": side, "stake": str(stake), "influence_declaration": "NO"}
            if prob is not None:
                body["probability"] = prob
            r = run.post(who, f"/api/v1/markets/{m.id}/predictions", body)
            got = "OK" if r.status_code == 201 else r.json()["code"]
            assert got == expected, (op, r.text)
            if got == "OK":
                mm.seq[m.id] += 1
                mm.preds[m.id].append((mm.seq[m.id], who.user_id, side, stake))
                mm.balances[who.user_id] -= stake
                if prob is not None:
                    mm.forecasts[m.id][who.user_id] = prob
            STATS[f"predict_{got}"] += 1
        elif kind == "forecast":
            _, i, mi, prob = op
            who, m = run.people[i], markets[mi]
            known = who.user_id in mm.forecasts[m.id] or any(p[1] == who.user_id for p in mm.preds[m.id])
            expected = ("MARKET_CLOSED" if mm.status[m.id] != "OPEN" else
                        "VALIDATION_FAILED" if prob is None and not known else "OK")  # fmt: skip
            before = run.w.scalar("SELECT count(*) FROM posting")
            r = run.post(who, f"/api/v1/markets/{m.id}/forecast-revisions",
                         {"probability": prob, "influence_declaration": "NO"})  # fmt: skip
            got = "OK" if r.status_code == 201 else r.json()["code"]
            assert got == expected, (op, r.text)
            assert run.w.scalar("SELECT count(*) FROM posting") == before  # D64: never a posting
            if got == "OK":
                mm.seq[m.id] += 1
                mm.forecasts[m.id][who.user_id] = prob
            STATS[f"forecast_{got}"] += 1
        else:
            w.advance_clock(op[1])
            for m in markets:  # keep clear of the close boundary (the test clock flows in real time)
                left = (m.close_at - w.now()).total_seconds()
                if 0 <= left < 2:
                    w.advance_clock(3)
            for m in markets:
                if mm.status[m.id] == "OPEN" and w.now() >= m.close_at:
                    mm.status[m.id] = "CLOSED"
        run.check()
    # T-PROP-03 within the idempotency retention (24 h; the settlement below moves the clock by a day)
    # T-PROP-03: replay a random prefix of this example's keyed requests: identical answers, nothing changes
    # only accepted requests are stored by the idempotency record; a refusal consumed no key (ID rules)
    mine = [k for k in run.keyed[keyed_from:] if 200 <= k[4] < 300]
    prefix = data.draw(st.integers(0, len(mine)), label="replay prefix")
    w.run_worker()  # due time transitions (a close) commit on any request, a replay included (M1.3 contracts §8.1)
    for m in markets:
        if mm.status[m.id] == "OPEN" and w.now() >= m.close_at:
            mm.status[m.id] = "CLOSED"
    snapshot = (w.scalar("SELECT count(*) FROM posting"), w.scalar("SELECT count(*) FROM receipt"),
                w.scalar("SELECT count(*) FROM forecast_revision"), w.scalar("SELECT count(*) FROM log_entry"))  # fmt: skip
    for who, path, body, key, status, content in mine[:prefix]:
        again = who.post(path, body, key=key)
        assert (again.status_code, again.content) == (status, content)
        STATS["replays"] += 1
    assert snapshot == (w.scalar("SELECT count(*) FROM posting"), w.scalar("SELECT count(*) FROM receipt"),
                        w.scalar("SELECT count(*) FROM forecast_revision"),
                        w.scalar("SELECT count(*) FROM log_entry"))  # fmt: skip
    ending = data.draw(endings, label="endings")
    for m, e in zip(markets, ending, strict=True):
        _settle(run, m, e)
        run.check()
        assert w.scalar("SELECT last_seq FROM market WHERE id = %s", m.id) == mm.seq[m.id]
    run.check()
    STATS["examples"] += 1
    w.advance_clock(timedelta(minutes=1).total_seconds())


def test_zz_report_property_statistics() -> None:
    """Prints the counters of the stateful run (``-s``); asserts that every path was exercised."""
    print("T-PROP-02/03 statistics:", dict(sorted(STATS.items())))
    if STATS.get("examples"):
        assert STATS["predict_OK"] > 0 and STATS["forecast_OK"] > 0 and STATS["replays"] > 0
