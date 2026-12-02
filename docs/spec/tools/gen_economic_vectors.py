#!/usr/bin/env python3
"""Generate the economic reference vectors (M0.5, realigned to native YAP in yip in M0.5.1).

Run from the repository root:   python3 docs/spec/tools/gen_economic_vectors.py
Outputs (deterministic, byte-identical on every run; standard library only):
    docs/spec/vectors/economics/pool-settlement.json
    docs/spec/vectors/economics/cutoff-settlement.json
    docs/spec/vectors/economics/challenge-settlement.json
    docs/spec/vectors/economics/placement-checks.json
    docs/spec/vectors/economics/ledger-flows.json

Every pool and challenge settlement is computed twice: by the normative M0.2 reference
(research/economics/yapbet_sim/mechanisms/parimutuel.py and challenge.py) and by an independent
re-implementation in this file written from the rule text in docs/spec/accounting-invariants.md §5–6.
The generator stops (AssertionError) if the two disagree. Approved M0.2 defaults: zero rake, largest-remainder
residual, refund when one side is empty. The event-time cutoff (prototype/src/domain/pool.ts settleWithCutoff)
is composed from the reference: the eligible predictions are settled by the reference, late ones refunded.

Amounts are integer yip (1 YAP = 1 000 000 yip). Account names are the production ledger accounts of
docs/spec/accounting-invariants.md §2. The ledger-flow vectors replay deposits, grants, stakes, settlements,
withdrawals, corrections and anchors against a small ledger + chain model and record the reserve identity
(accounting-invariants.md §9) before and after every step.

Format: docs/spec/vectors/economics/README.md.
"""
from __future__ import annotations

import json
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "research" / "economics"))
from yapbet_sim.mechanisms.challenge import TwoPersonChallenge  # noqa: E402
from yapbet_sim.mechanisms.parimutuel import ParimutuelMarket  # noqa: E402

OUT = ROOT / "docs" / "spec" / "vectors" / "economics"
SIDES = ("YES", "NO")
SIDE_INDEX = {"YES": 0, "NO": 1}
REFERENCE = "research/economics/yapbet_sim/mechanisms (M0.2, accepted 609031f): parimutuel.py, challenge.py"
KIND_OF_REASON = {
    "WINNER": "WINNER",
    "NO_WINNING_STAKE": "ONE_SIDED_REFUND",
    "NO_LOSING_STAKE": "ONE_SIDED_REFUND",
    "NO_STAKES": "NO_STAKES",
    "INVALID": "EVENT_VOID",
    "CANCELLED": "EVENT_VOID",
}
YAP = 1_000_000                      # yip per YAP
MIN_STAKE = 10_000                   # policy default 0.01 YAP (mvp-requirements §10)
STAKE_CAP = 25_000_000               # policy default 25 YAP
MIN_FEE = 1_000                      # YapChain protocol v2 min_fee
CREATION_FEE = 1_000_000             # YapChain protocol v2 account_creation_fee (burned, paid by the sender)
BIGINT_MAX = 2**63 - 1               # PostgreSQL BIGINT; every stored amount must fit (accounting §3.5)
POLICY = {"min_stake": MIN_STAKE, "stake_cap": STAKE_CAP}


# ------------------------------------------------------------------------------------------------------
# Independent implementation (accounting-invariants §5): used only to cross-check the reference.
# ------------------------------------------------------------------------------------------------------
def independent_pool(preds: list[dict], outcome: str) -> tuple[str, dict[str, int]]:
    """preds: eligible predictions ordered by seq. Returns (reason, payout per member)."""
    total = sum(p["stake"] for p in preds)
    if outcome in ("INVALID", "CANCELLED"):
        out: dict[str, int] = {}
        for p in preds:
            out[p["member"]] = out.get(p["member"], 0) + p["stake"]
        return outcome, out
    if total == 0:
        return "NO_STAKES", {}
    win = sum(p["stake"] for p in preds if p["side"] == outcome)
    if win == 0 or win == total:
        out = {}
        for p in preds:
            out[p["member"]] = out.get(p["member"], 0) + p["stake"]
        return ("NO_WINNING_STAKE" if win == 0 else "NO_LOSING_STAKE"), out
    s: dict[str, int] = {}
    first: dict[str, int] = {}
    for p in preds:
        if p["side"] == outcome:
            s[p["member"]] = s.get(p["member"], 0) + p["stake"]
            first.setdefault(p["member"], p["seq"])
    pay = {m: (total * v) // win for m, v in s.items()}
    residual = total - sum(pay.values())
    order = sorted(s, key=lambda m: (-((total * s[m]) % win), first[m], m))
    for m in order[:residual]:
        pay[m] += 1
    return "WINNER", pay


# ------------------------------------------------------------------------------------------------------
# Pool settlement (reference + cutoff composition) in production vocabulary
# ------------------------------------------------------------------------------------------------------
def reference_pool(preds: list[dict], outcome: str) -> tuple[str, dict[str, int]]:
    m = ParimutuelMarket(n_outcomes=2)
    for p in preds:  # placed in seq order, so the reference's internal seq preserves production order
        assert m.place(p["member"], SIDE_INDEX[p["side"]], p["stake"], 0.0) == "OK"
    st = m.settle(outcome if outcome in ("INVALID", "CANCELLED") else SIDE_INDEX[outcome])
    assert st.rake == 0 and st.residual_to_operator == 0 and st.conserved()
    return st.reason, dict(st.payouts)


def checked_pool(preds: list[dict], outcome: str, cid: str) -> tuple[str, dict[str, int]]:
    """Reference and independent implementation must agree exactly; the generator stops otherwise."""
    ref = reference_pool(preds, outcome)
    ind = independent_pool(preds, outcome)
    assert ref == ind, ("reference and independent implementation disagree", cid, ref, ind)
    return ref


def settle_pool_case(case: dict) -> dict:
    preds = case["predictions"]
    outcome = case["resolution"]["outcome"]
    ev = case["resolution"].get("event_time_us")
    void = outcome in ("INVALID", "CANCELLED")
    if ev is None or void:
        eligible, late = list(preds), []
    else:
        eligible = [p for p in preds if p["t_us"] < ev]
        late = [p for p in preds if p["t_us"] >= ev]
    reason, payouts = checked_pool(eligible, outcome, case["id"])
    kind = KIND_OF_REASON[reason]

    members = []  # order of first prediction (all predictions)
    for p in preds:
        if p["member"] not in members:
            members.append(p["member"])
    total = sum(p["stake"] for p in preds)
    eligible_total = sum(p["stake"] for p in eligible)
    late_total = sum(p["stake"] for p in late)
    win_pool = lose_pool = None
    residual = 0
    ranking = None
    floor_pay: dict[str, int] = {}
    if not void:
        win_pool = sum(p["stake"] for p in eligible if p["side"] == outcome)
        lose_pool = eligible_total - win_pool
    if kind == "WINNER":
        s: dict[str, int] = {}
        first: dict[str, int] = {}
        for p in eligible:
            if p["side"] == outcome:
                s[p["member"]] = s.get(p["member"], 0) + p["stake"]
                first.setdefault(p["member"], p["seq"])
        floor_pay = {m: (eligible_total * v) // win_pool for m, v in s.items()}
        residual = eligible_total - sum(floor_pay.values())
        assert 0 <= residual < len(s)
        keys = sorted(s, key=lambda m: (-((eligible_total * s[m]) % win_pool), first[m], m))
        # (remainder, first_seq) is unique per member because seq is unique per market:
        assert len({((eligible_total * s[m]) % win_pool, first[m]) for m in s}) == len(s)
        ranking = [{"member": m, "remainder": (eligible_total * s[m]) % win_pool, "first_seq": first[m],
                    "gets_residual_yip": i < residual} for i, m in enumerate(keys)]

    lines = []
    for m in members:
        st = sum(p["stake"] for p in preds if p["member"] == m)
        el = sum(p["stake"] for p in eligible if p["member"] == m)
        lr = sum(p["stake"] for p in late if p["member"] == m)
        pay = payouts.get(m, 0)
        share = pay - floor_pay[m] if (kind == "WINNER" and m in floor_pay) else 0
        assert share in (0, 1)
        side = next(p["side"] for p in preds if p["member"] == m)
        lines.append({"member": m, "side": side, "stake_total": st, "eligible_stake": el, "payout": pay,
                      "residual_share": share, "late_refund": lr, "amount": pay + lr})
    assert sum(ln["amount"] for ln in lines) == total          # no residual left in escrow
    assert residual == sum(ln["residual_share"] for ln in lines)

    results = []
    for p in preds:
        if void:
            r = "REFUNDED"
        elif ev is not None and p["t_us"] >= ev:
            r = "LATE_REFUNDED"
        elif kind == "WINNER":
            r = "WON" if p["side"] == outcome else "LOST"
        else:
            r = "REFUNDED"
        results.append({"seq": p["seq"], "result": r})

    # ledger: each member is funded by one final deposit (DEPOSIT_CREDIT from the chain reserve)
    postings = []
    for m in members:
        fund = case["funding"][m]
        postings.append({"kind": "DEPOSIT_CREDIT", "key": f"deposit:tx-{m}",
                         "entries": [{"account": "chain_reserve", "amount": -fund},
                                     {"account": f"member:{m}", "amount": fund}]})
    for p in preds:
        postings.append({"kind": "STAKE", "key": f"stake:p{p['seq']}",
                         "entries": [{"account": f"member:{p['member']}", "amount": -p["stake"]},
                                     {"account": "market:mk", "amount": p["stake"]}]})
    settle_posting = None
    if total > 0:
        credits = [{"account": f"member:{ln['member']}", "amount": ln["amount"]} for ln in lines if ln["amount"] > 0]
        settle_posting = {"kind": "SETTLEMENT" if kind == "WINNER" else "REFUND", "key": "settle:mk",
                          "entries": [{"account": "market:mk", "amount": -total}] + credits}
        postings.append(settle_posting)
    balances = {"chain_reserve": 0, "market:mk": 0}
    for m in members:
        balances[f"member:{m}"] = 0
    for po in postings:
        assert sum(e["amount"] for e in po["entries"]) == 0
        for e in po["entries"]:
            balances[e["account"]] += e["amount"]
    assert balances["market:mk"] == 0 and sum(balances.values()) == 0
    assert all(v >= 0 for k, v in balances.items() if k != "chain_reserve")
    # reserve identity: the reserve received exactly the deposits; members hold exactly that afterwards
    assert -balances["chain_reserve"] == sum(case["funding"].values())

    return {
        "settlement": {
            "settlement_kind": kind, "settlement_reason": reason, "outcome": outcome,
            "void_cause": case["resolution"].get("void_cause"), "event_time_us": ev,
            "scored": kind != "EVENT_VOID", "total": total, "eligible_total": eligible_total,
            "late_refund_total": late_total, "winning_pool": win_pool, "losing_pool": lose_pool,
            "residual": residual, "posting_kind": settle_posting["kind"] if settle_posting else None,
        },
        "lines": lines,
        "prediction_results": results,
        "residual_ranking": ranking,
        "postings": postings,
        "balances_after": balances,
    }


def pool_case(cid: str, title: str, tags: list[str], preds: list[tuple], outcome: str,
              event_time_us: int | None = None, void_cause: str | None = None,
              in_policy: bool = True, spare: dict | None = None, expect: dict | None = None) -> dict:
    """preds: (member, side, stake[, t_us]) in acceptance order; seq starts at 1.
    expect: claims made by the title that the generator verifies (e.g. {"residual": 2, "residual_to": ["m2"]})."""
    plist = []
    for i, p in enumerate(preds):
        t = p[3] if len(p) > 3 else 1_000_000 * (i + 1)
        plist.append({"seq": i + 1, "member": p[0], "side": p[1], "stake": p[2], "t_us": t})
    side_of: dict[str, str] = {}
    for p in plist:  # production rule REQ-P1: one side per member
        assert side_of.setdefault(p["member"], p["side"]) == p["side"], cid
    assert all(plist[i]["t_us"] < plist[i + 1]["t_us"] for i in range(len(plist) - 1)), cid
    if outcome == "CANCELLED":
        void_cause = void_cause or "ADMIN_CANCELLED"
    funding = {}
    for p in plist:
        funding[p["member"]] = funding.get(p["member"], 0) + p["stake"]
    for m, extra in (spare or {}).items():
        funding[m] += extra
    assert sum(funding.values()) <= BIGINT_MAX, cid
    respects = in_policy and all(p["stake"] >= MIN_STAKE for p in plist) and all(
        sum(q["stake"] for q in plist if q["member"] == m) <= STAKE_CAP for m in funding)
    if in_policy:
        assert respects, ("case meant to respect the policy does not", cid)
    case = {
        "id": cid, "title": title, "tags": tags,
        "policy": dict(POLICY) if respects else None,
        "funding": funding, "predictions": plist,
        "resolution": {"outcome": outcome, "event_time_us": event_time_us, "void_cause": void_cause},
    }
    case["expected"] = settle_pool_case(case)
    for k, v in (expect or {}).items():
        if k == "residual_to":
            got = [r["member"] for r in case["expected"]["residual_ranking"] if r["gets_residual_yip"]]
            assert got == v, (cid, got, v)
        elif k == "reason":
            assert case["expected"]["settlement"]["settlement_reason"] == v, (cid, v)
        else:
            assert case["expected"]["settlement"][k] == v, (cid, k, case["expected"]["settlement"][k], v)
    return case


def hand_pool_cases() -> list[dict]:
    T = 10**12                      # 1 000 000 YAP
    G = 2**61                       # beyond any realistic supply; tests the arithmetic width only
    c = []
    add = c.append
    add(pool_case("POOL-E01", "Empty pool resolved YES", ["empty", "no_stakes"], [], "YES",
                  expect={"reason": "NO_STAKES"}))
    add(pool_case("POOL-E02", "Empty pool cancelled by creator (M6)", ["empty", "event_void"], [], "CANCELLED",
                  void_cause="CREATOR_CANCELLED", expect={"posting_kind": None}))
    add(pool_case("POOL-E03", "One-sided: only YES stakes, outcome YES", ["one_sided"],
                  [("m1", "YES", 100_000), ("m2", "YES", 50_000)], "YES", expect={"reason": "NO_LOSING_STAKE"}))
    add(pool_case("POOL-E04", "One-sided: only YES stakes, outcome NO", ["one_sided"],
                  [("m1", "YES", 100_000), ("m2", "YES", 50_000)], "NO", expect={"reason": "NO_WINNING_STAKE"}))
    add(pool_case("POOL-E05", "Single winner takes the whole pool", ["single_winner"],
                  [("m1", "YES", 1_000_000), ("m2", "NO", 2_000_000), ("m3", "NO", 3_000_000)], "YES",
                  expect={"residual": 0}))
    add(pool_case("POOL-E06", "Single winner, several predictions by the winner", ["single_winner", "increments"],
                  [("m1", "NO", 30_000), ("m2", "YES", 70_000), ("m1", "NO", 40_000)], "NO"))
    add(pool_case("POOL-E07", "Residual 1 yip among three equal winners: earliest first seq gets it",
                  ["residual", "tie_by_seq"],
                  [("m3", "YES", 10_000), ("m1", "YES", 10_000), ("m2", "YES", 10_000), ("m4", "NO", 70_000)], "YES",
                  expect={"residual": 1, "residual_to": ["m3"]}))
    add(pool_case("POOL-E08", "Residual 2 yip among three equal winners", ["residual", "tie_by_seq"],
                  [("m2", "NO", 10_000), ("m3", "NO", 10_000), ("m1", "NO", 10_000), ("m4", "YES", 80_000)], "NO",
                  expect={"residual": 2, "residual_to": ["m2", "m3"]}))
    add(pool_case("POOL-E09", "Larger remainder beats earlier seq", ["residual", "remainder_order"],
                  [("m1", "YES", 10_000), ("m2", "YES", 20_000), ("m3", "NO", 40_000)], "YES",
                  expect={"residual": 1, "residual_to": ["m2"]}))
    add(pool_case("POOL-E10", "Tie on remainder decided by first seq, not by later increments",
                  ["residual", "tie_by_seq", "increments"],
                  [("m2", "YES", 10_000), ("m1", "YES", 10_000), ("m2", "YES", 30_000), ("m1", "YES", 30_000),
                   ("m5", "NO", 30_001)], "YES", expect={"residual": 1, "residual_to": ["m2"]}))
    add(pool_case("POOL-E11", "Exact division: residual 0", ["residual_zero"],
                  [("m1", "YES", 100_000), ("m2", "YES", 300_000), ("m3", "NO", 400_000)], "YES",
                  expect={"residual": 0}))
    add(pool_case("POOL-E12", "INVALID: every stake refunded, not scored", ["event_void"],
                  [("m1", "YES", 100_000), ("m2", "NO", 200_000), ("m1", "YES", 50_000)], "INVALID"))
    add(pool_case("POOL-E13", "CANCELLED by moderation: refunds", ["event_void"],
                  [("m1", "YES", 100_000), ("m2", "NO", 200_000)], "CANCELLED", void_cause="MODERATION_REMOVED"))
    add(pool_case("POOL-E14", "Large values ~10^12 yip: products exceed 2^63", ["big_integers"],
                  [("m1", "YES", T + 1), ("m2", "YES", 3 * T + 7), ("m3", "NO", 2 * T + 3), ("m4", "NO", 999_999_999_989)],
                  "YES", in_policy=False))
    add(pool_case("POOL-E15", "Large values with many winners and residual", ["big_integers", "residual"],
                  [("m1", "NO", 999_999_999_999), ("m2", "NO", 999_999_999_998), ("m3", "NO", 333_333_333_333),
                   ("m4", "YES", 10**12 + 1)], "NO", in_policy=False))
    add(pool_case("POOL-E16", "Cap boundary: each member at exactly stake_cap = 25 YAP", ["cap_boundary"],
                  [("m1", "YES", 10_000_000), ("m2", "NO", 25_000_000), ("m1", "YES", 15_000_000), ("m3", "NO", 10_000)],
                  "YES"))
    add(pool_case("POOL-E17", "Minimum stakes (min_stake = 10 000 yip)", ["min_stake"],
                  [("m1", "YES", 10_000), ("m2", "NO", 10_000), ("m3", "NO", 10_000)], "YES"))
    add(pool_case("POOL-E18", "Spare balance stays with the member", ["funding"],
                  [("m1", "YES", 400_000), ("m2", "NO", 600_000)], "NO",
                  spare={"m1": 9_600_000, "m2": 9_400_000}))
    add(pool_case("POOL-E19", "Ten winners, residual 9 yip (maximum = winners - 1)", ["residual", "residual_max"],
                  [(f"m{i}", "YES", 10_000) for i in range(1, 11)] + [("m11", "NO", 90_009)], "YES",
                  expect={"residual": 9}))
    add(pool_case("POOL-E20", "Odd yip values, several winners and losers", ["odd_values", "residual"],
                  [("m1", "YES", 333_333), ("m2", "YES", 1_234_567), ("m3", "NO", 7_777_777), ("m4", "YES", 10_001),
                   ("m5", "NO", 25_000_000)], "YES"))
    add(pool_case("POOL-E21", "Stakes near 2^61 yip: T fits BIGINT, T * S_i needs 125 bits", ["big_integers", "bigint_limit"],
                  [("m1", "YES", G - 1), ("m2", "YES", G // 3), ("m3", "NO", G + 12_345)], "YES", in_policy=False))
    return c


def hand_cutoff_cases() -> list[dict]:
    c = []
    add = c.append
    add(pool_case("CUT-E01", "Cutoff removes all opposing stakes: eligible pool one-sided",
                  ["cutoff", "one_sided"],
                  [("m1", "YES", 100_000, 100), ("m2", "YES", 50_000, 200), ("m3", "NO", 500_000, 300)], "YES",
                  event_time_us=250, expect={"reason": "NO_LOSING_STAKE"}))
    add(pool_case("CUT-E02", "Cutoff removes every prediction: NO_STAKES with late refunds",
                  ["cutoff", "no_stakes"],
                  [("m1", "YES", 100_000, 300), ("m2", "NO", 200_000, 400)], "NO", event_time_us=300,
                  expect={"reason": "NO_STAKES"}))
    add(pool_case("CUT-E03", "Boundary: t = event_time is late (exclusive bound)", ["cutoff", "boundary"],
                  [("m1", "YES", 100_000, 100), ("m2", "NO", 100_000, 199), ("m3", "YES", 100_000, 200)], "YES",
                  event_time_us=200, expect={"late_refund_total": 100_000}))
    add(pool_case("CUT-E04", "Same member before and after the cutoff", ["cutoff", "increments"],
                  [("m1", "YES", 100_000, 100), ("m2", "NO", 300_000, 150), ("m1", "YES", 400_000, 500)], "YES",
                  event_time_us=400))
    add(pool_case("CUT-E05", "Late winner-side stakes do not dilute earlier winners", ["cutoff", "residual"],
                  [("m1", "NO", 10_000, 10), ("m2", "NO", 10_000, 20), ("m3", "YES", 50_001, 30),
                   ("m4", "NO", 1_000_000, 40)], "NO", event_time_us=35, expect={"residual": 1, "residual_to": ["m1"]}))
    add(pool_case("CUT-E06", "Event time ignored for an INVALID outcome", ["cutoff", "event_void"],
                  [("m1", "YES", 100_000, 100), ("m2", "NO", 100_000, 300)], "INVALID", event_time_us=200))
    add(pool_case("CUT-E07", "Event time before every prediction", ["cutoff"],
                  [("m1", "YES", 100_000, 100), ("m2", "NO", 100_000, 200)], "YES", event_time_us=1,
                  expect={"reason": "NO_STAKES"}))
    add(pool_case("CUT-E08", "Cutoff removes all winning-side stakes: NO_WINNING_STAKE", ["cutoff", "one_sided"],
                  [("m1", "NO", 70_000, 100), ("m2", "YES", 90_000, 200)], "YES", event_time_us=150,
                  expect={"reason": "NO_WINNING_STAKE"}))
    return c


AMOUNTS = [10_000, 10_001, 25_000, 33_333, 70_000, 99_999, 100_000, 250_000, 333_333, 1_000_000, 1_234_567,
           5_000_000, 9_999_999, 25_000_000]


def random_pool_cases(rng: random.Random, n: int, cutoff: bool, prefix: str) -> list[dict]:
    out = []
    for i in range(n):
        n_members = rng.randint(1, 10)
        members = [f"m{j}" for j in range(1, n_members + 1)]
        side = {m: rng.choice(SIDES) for m in members}
        if rng.random() < 0.1:
            side = {m: "YES" for m in members}
        totals = {m: 0 for m in members}
        preds = []
        t = 0
        for _ in range(rng.choice([0, 1, 2, 3, 5, 8, 12, 20])):
            m = rng.choice(members)
            amt = rng.choice(AMOUNTS)
            if totals[m] + amt > STAKE_CAP:
                continue
            totals[m] += amt
            t += rng.randint(1, 1_000_000)
            preds.append((m, side[m], amt, t))
        outcome = rng.choice(["YES", "YES", "NO", "NO", "INVALID", "CANCELLED"])
        ev = None
        if cutoff and preds:
            ev = rng.randint(1, preds[-1][3] + 1)
        vc = rng.choice(["ADMIN_CANCELLED", "RESOLVER_UNAVAILABLE", "NO_ELIGIBLE_REVIEWER",
                         "MODERATION_REMOVED"]) if outcome == "CANCELLED" else None
        out.append(pool_case(f"{prefix}-R{i + 1:03d}", "seeded random", ["random"], preds, outcome,
                             event_time_us=ev, void_cause=vc))
    return out


# ------------------------------------------------------------------------------------------------------
# Challenges
# ------------------------------------------------------------------------------------------------------
def challenge_case(cid: str, title: str, tags: list[str], side: str, a: int, c: int, steps: list[dict],
                   in_policy: bool = True) -> dict:
    ch = TwoPersonChallenge("p", "o", SIDE_INDEX[side], a, c, accept_deadline=1.0, close_time=2.0)
    postings = [
        {"kind": "DEPOSIT_CREDIT", "key": "deposit:tx-p",
         "entries": [{"account": "chain_reserve", "amount": -a}, {"account": "member:p", "amount": a}]},
        {"kind": "DEPOSIT_CREDIT", "key": "deposit:tx-o",
         "entries": [{"account": "chain_reserve", "amount": -c}, {"account": "member:o", "amount": c}]},
        {"kind": "CHALLENGE_LOCK", "key": "challenge:ch:lock",
         "entries": [{"account": "member:p", "amount": -a}, {"account": "challenge:ch", "amount": a}]},
    ]
    status = "OPEN"
    settlement = None
    step_results = []
    final = None
    F = A = None
    for st in steps:
        op = st["op"]
        if op == "ACCEPT":
            r = ch.accept("o", st["amount"], 0.5)
            # independent check of A and TOO_SMALL
            a_ind = (a * st["amount"]) // c
            assert (r == "TOO_SMALL") == (a_ind < 1), (cid, r, a_ind)
            step_results.append({"op": op, "amount": st["amount"], "result": r})
            if r == "OK":
                F, A = st["amount"], ch.at_risk
                assert A == a_ind, ("reference and independent implementation disagree", cid, A, a_ind)
                status = "ACCEPTED"
                postings.append({"kind": "CHALLENGE_ACCEPT", "key": "challenge:ch:accept",
                                 "entries": [{"account": "member:o", "amount": -F}, {"account": "challenge:ch", "amount": F}]})
                if a - A > 0:
                    postings.append({"kind": "CHALLENGE_RELEASE", "key": "challenge:ch:release",
                                     "entries": [{"account": "challenge:ch", "amount": -(a - A)},
                                                 {"account": "member:p", "amount": a - A}]})
        elif op in ("DECLINE", "WITHDRAW", "EXPIRE"):
            r = {"DECLINE": lambda: ch.decline("o", 0.5), "WITHDRAW": lambda: ch.withdraw("p", 0.5),
                 "EXPIRE": lambda: ch.expire(1.0)}[op]()
            assert r == "OK"
            step_results.append({"op": op, "result": r})
            status = {"DECLINE": "DECLINED", "WITHDRAW": "WITHDRAWN", "EXPIRE": "EXPIRED"}[op]
            postings.append({"kind": "CHALLENGE_RELEASE", "key": "challenge:ch:release",
                             "entries": [{"account": "challenge:ch", "amount": -a}, {"account": "member:p", "amount": a}]})
            final = dict(ch.final)
        elif op == "CANCEL_CONSENT":
            r = ch.mutual_cancel(st["by"], 1.5)
            step_results.append({"op": op, "by": st["by"], "result": r})
            if ch.state == "VOID_MUTUAL":
                status = "CANCELLED_MUTUAL"
                postings.append({"kind": "REFUND", "key": "challenge:ch:settle",
                                 "entries": [{"account": "challenge:ch", "amount": -(A + F)},
                                             {"account": "member:p", "amount": A},
                                             {"account": "member:o", "amount": F}]})
                final = dict(ch.final)
        elif op in ("RESOLVE", "MODERATION_REMOVE", "NO_PROPOSAL_TIMEOUT"):
            outcome = st.get("outcome", "CANCELLED")
            vc = {"MODERATION_REMOVE": "MODERATION_REMOVED", "NO_PROPOSAL_TIMEOUT": "RESOLVER_UNAVAILABLE"}.get(
                op, st.get("void_cause"))
            if outcome == "CANCELLED" and vc is None:
                vc = "CHALLENGE_NO_AGREEMENT"
            was_open = status == "OPEN"
            final = ch.resolve(outcome if outcome in ("INVALID", "CANCELLED") else SIDE_INDEX[outcome])
            step_results.append({"op": op, "outcome": outcome, "result": "OK"})
            status = "SETTLED"
            if outcome in ("INVALID", "CANCELLED"):
                kind, reason = "EVENT_VOID", outcome
                if was_open:
                    lines = [{"member": "p", "matched_stake": 0, "amount": a}]
                    entries = [{"account": "challenge:ch", "amount": -a}, {"account": "member:p", "amount": a}]
                    total = a
                else:
                    lines = [{"member": "p", "matched_stake": A, "amount": A},
                             {"member": "o", "matched_stake": F, "amount": F}]
                    entries = [{"account": "challenge:ch", "amount": -(A + F)}, {"account": "member:p", "amount": A},
                               {"account": "member:o", "amount": F}]
                    total = A + F
                pk = "REFUND"
            else:
                kind, reason = "WINNER", "WINNER"
                winner = "p" if outcome == side else "o"
                lines = [{"member": "p", "matched_stake": A, "amount": A + F if winner == "p" else 0},
                         {"member": "o", "matched_stake": F, "amount": A + F if winner == "o" else 0}]
                entries = [{"account": "challenge:ch", "amount": -(A + F)},
                           {"account": f"member:{winner}", "amount": A + F}]
                total = A + F
                pk = "SETTLEMENT"
            settlement = {"settlement_kind": kind, "settlement_reason": reason, "outcome": outcome,
                          "void_cause": vc if outcome == "CANCELLED" else None, "scored": False,
                          "total": total, "residual": 0, "posting_kind": pk, "lines": lines}
            postings.append({"kind": pk, "key": "challenge:ch:settle", "entries": entries})
        else:
            raise ValueError(op)

    balances = {"chain_reserve": 0, "challenge:ch": 0, "member:p": 0, "member:o": 0}
    for po in postings:
        assert sum(e["amount"] for e in po["entries"]) == 0
        for e in po["entries"]:
            balances[e["account"]] += e["amount"]
    terminal = status in ("SETTLED", "DECLINED", "WITHDRAWN", "EXPIRED", "CANCELLED_MUTUAL")
    if terminal:
        assert balances["challenge:ch"] == 0
        # reference cross-check: everything the reference returned to each party, including releases
        got = {"p": balances["member:p"], "o": balances["member:o"] - c}
        got = {"p": got["p"], "o": got["o"] + (F or 0)} if status in ("SETTLED", "CANCELLED_MUTUAL") else got
        ref = {"p": final.get("p", 0), "o": final.get("o", 0)}
        assert got == ref, ("reference and ledger disagree", cid, got, ref, status)
    assert all(v >= 0 for k, v in balances.items() if k != "chain_reserve")
    assert -balances["chain_reserve"] == a + c
    respects = in_policy and a <= STAKE_CAP and c <= STAKE_CAP
    if in_policy:
        assert respects, cid
    return {
        "id": cid, "title": title, "tags": tags,
        "policy": dict(POLICY) if respects else None,
        "proposer": "p", "opponent": "o", "proposer_side": side, "a": a, "c": c,
        "funding": {"p": a, "o": c},
        "steps": steps,
        "expected": {
            "step_results": step_results, "status": status, "f": F, "a_matched": A,
            "released_at_accept": (a - A) if A is not None else None,
            "settlement": settlement, "postings": postings, "balances_after": balances,
            "returned_total": None if final is None else {"p": final.get("p", 0), "o": final.get("o", 0)},
        },
    }


def hand_challenge_cases() -> list[dict]:
    T = 10**12
    c = []
    add = c.append
    add(challenge_case("CH-E01", "Accept in full (F = c): nothing released, proposer wins", ["f_equals_c"],
                       "YES", 1_000_000, 600_000, [{"op": "ACCEPT", "amount": 600_000}, {"op": "RESOLVE", "outcome": "YES"}]))
    add(challenge_case("CH-E02", "Partial acceptance with an odd A, opponent wins", ["partial"],
                       "YES", 1_000_000, 600_000, [{"op": "ACCEPT", "amount": 250_000}, {"op": "RESOLVE", "outcome": "NO"}]))
    add(challenge_case("CH-E03", "A < 1 yip rejected TOO_SMALL, then expiry releases a", ["too_small"],
                       "NO", 10_000, 25_000_000, [{"op": "ACCEPT", "amount": 2_000}, {"op": "EXPIRE"}]))
    add(challenge_case("CH-E04", "Smallest acceptance with A = 1 yip", ["too_small_boundary"],
                       "NO", 10_000, 25_000_000, [{"op": "ACCEPT", "amount": 2_500}, {"op": "RESOLVE", "outcome": "NO"}]))
    add(challenge_case("CH-E05", "Decline releases a", ["decline"], "YES", 400_000, 100_000, [{"op": "DECLINE"}]))
    add(challenge_case("CH-E06", "Withdraw releases a", ["withdraw"], "NO", 400_000, 100_000, [{"op": "WITHDRAW"}]))
    add(challenge_case("CH-E07", "Expiry releases a", ["expire"], "YES", 400_000, 100_000, [{"op": "EXPIRE"}]))
    add(challenge_case("CH-E08", "Mutual cancel refunds A and F; a - A released at acceptance", ["mutual_cancel"],
                       "YES", 100_000, 70_000, [{"op": "ACCEPT", "amount": 40_000}, {"op": "CANCEL_CONSENT", "by": "o"},
                                                {"op": "CANCEL_CONSENT", "by": "p"}]))
    add(challenge_case("CH-E09", "INVALID after acceptance: event void", ["event_void"],
                       "NO", 25_000_000, 10_000_000, [{"op": "ACCEPT", "amount": 9_999_999},
                                                      {"op": "RESOLVE", "outcome": "INVALID"}]))
    add(challenge_case("CH-E10", "No agreement on a decider: CANCELLED (CHALLENGE_NO_AGREEMENT)", ["event_void"],
                       "YES", 300_000, 300_000, [{"op": "ACCEPT", "amount": 300_000},
                                                 {"op": "RESOLVE", "outcome": "CANCELLED", "void_cause": "CHALLENGE_NO_AGREEMENT"}]))
    add(challenge_case("CH-E11", "No proposal 14 days after close (H9)", ["event_void"],
                       "YES", 300_000, 200_000, [{"op": "ACCEPT", "amount": 100_000}, {"op": "NO_PROPOSAL_TIMEOUT"}]))
    add(challenge_case("CH-E12", "Moderation removal while OPEN releases a", ["moderation", "event_void"],
                       "NO", 770_000, 50_000, [{"op": "MODERATION_REMOVE"}]))
    add(challenge_case("CH-E13", "Cap boundary: a = c = F = stake_cap = 25 YAP", ["cap_boundary"],
                       "YES", STAKE_CAP, STAKE_CAP, [{"op": "ACCEPT", "amount": STAKE_CAP}, {"op": "RESOLVE", "outcome": "NO"}]))
    add(challenge_case("CH-E14", "Large values ~10^12 yip: a*F exceeds 2^63", ["big_integers"],
                       "NO", 3 * T + 1, 7 * T + 3, [{"op": "ACCEPT", "amount": 5 * T + 11},
                                                    {"op": "RESOLVE", "outcome": "NO"}], in_policy=False))
    add(challenge_case("CH-E15", "One consent only, then close and settle", ["mutual_cancel_lapsed"],
                       "NO", 90_000, 40_000, [{"op": "ACCEPT", "amount": 20_000}, {"op": "CANCEL_CONSENT", "by": "p"},
                                              {"op": "RESOLVE", "outcome": "YES"}]))
    add(challenge_case("CH-E16", "Moderation removal after acceptance", ["moderation", "event_void"],
                       "YES", 500_000, 2_000_000, [{"op": "ACCEPT", "amount": 1_999_999}, {"op": "MODERATION_REMOVE"}]))
    return c


def random_challenge_cases(rng: random.Random, n: int) -> list[dict]:
    out = []
    for i in range(n):
        a = rng.choice([10_000, 33_333, 100_000, 400_000, 1_000_000, 25_000_000])
        c = rng.choice([10_000, 20_000, 70_000, 100_000, 600_000, 1_000_000, 25_000_000])
        side = rng.choice(SIDES)
        action = rng.choice(["accept", "accept", "accept", "accept", "decline", "withdraw", "expire",
                             "mutual", "moderation"])
        steps: list[dict] = []
        if action in ("accept", "mutual"):
            f = rng.randint(1, c)
            steps.append({"op": "ACCEPT", "amount": f})
            if (a * f) // c < 1:
                steps.append({"op": "EXPIRE"})
            elif action == "mutual":
                steps += [{"op": "CANCEL_CONSENT", "by": "p"}, {"op": "CANCEL_CONSENT", "by": "o"}]
            else:
                res = rng.choice(["YES", "NO", "YES", "NO", "INVALID", "CANCELLED"])
                st = {"op": "RESOLVE", "outcome": res}
                if res == "CANCELLED":
                    st["void_cause"] = rng.choice(["CHALLENGE_NO_AGREEMENT", "ADMIN_CANCELLED"])
                steps.append(st)
        elif action == "moderation":
            steps.append({"op": "MODERATION_REMOVE"})
        else:
            steps.append({"op": action.upper()})
        out.append(challenge_case(f"CH-R{i + 1:03d}", "seeded random", ["random"], side, a, c, steps))
    return out


# ------------------------------------------------------------------------------------------------------
# Placement checks (REQ-P1, REQ-P2, INV-9): sequences of attempts with expected accept/reject
# ------------------------------------------------------------------------------------------------------
def placement_case(cid: str, title: str, balance: dict, attempts: list[tuple], close_us: int = 1000,
                   min_stake: int = MIN_STAKE, stake_cap: int = STAKE_CAP) -> dict:
    bal = dict(balance)
    pos: dict[str, int] = {}
    side_of: dict[str, str] = {}
    seq = 0
    exp = []
    for (m, side, stake, t) in attempts:
        if t >= close_us:
            r = "CLOSED"
        elif m in side_of and side_of[m] != side:
            r = "SIDE"
        elif stake < min_stake:
            r = "MIN_STAKE"
        elif pos.get(m, 0) + stake > stake_cap:
            r = "STAKE_CAP"
        elif bal[m] < stake:
            r = "BALANCE"
        else:
            r = "ACCEPTED"
            seq += 1
            bal[m] -= stake
            pos[m] = pos.get(m, 0) + stake
            side_of[m] = side
        exp.append({"member": m, "side": side, "stake": stake, "t_us": t, "result": r,
                    "seq": seq if r == "ACCEPTED" else None})
    return {"id": cid, "title": title, "policy": {"min_stake": min_stake, "stake_cap": stake_cap},
            "close_at_us": close_us, "available_before": balance, "attempts": exp,
            "available_after": bal, "position_after": pos}


def placement_cases() -> list[dict]:
    return [
        placement_case("PLC-01", "Cap reached exactly, next minimum stake rejected", {"m1": 100_000_000},
                       [("m1", "YES", 20_000_000, 1), ("m1", "YES", 5_000_000, 2), ("m1", "YES", 10_000, 3)]),
        placement_case("PLC-02", "Balance exhausted exactly, next stake rejected", {"m1": 30_000},
                       [("m1", "NO", 30_000, 1), ("m1", "NO", 10_000, 2)]),
        placement_case("PLC-03", "Other side rejected; same side accepted", {"m1": 1_000_000},
                       [("m1", "YES", 50_000, 1), ("m1", "NO", 50_000, 2), ("m1", "YES", 50_000, 3)]),
        placement_case("PLC-04", "Close boundary is exclusive (t = close_at rejected)", {"m1": 1_000_000, "m2": 1_000_000},
                       [("m1", "YES", 50_000, 999), ("m2", "NO", 50_000, 1000)]),
        placement_case("PLC-05", "Below min_stake rejected", {"m1": 1_000_000},
                       [("m1", "YES", 49_999, 1), ("m1", "YES", 50_000, 2)], min_stake=50_000),
        placement_case("PLC-06", "Rejected attempt consumes no seq", {"m1": 100_000, "m2": 100_000},
                       [("m1", "YES", 110_000, 1), ("m2", "NO", 100_000, 2), ("m1", "YES", 100_000, 3)]),
        placement_case("PLC-07", "Cap takes precedence over balance in the check order", {"m1": 50_000},
                       [("m1", "YES", 25_000_001, 1)]),
        placement_case("PLC-08", "Any whole yip at or above min_stake is a valid stake", {"m1": 1_000_000},
                       [("m1", "NO", 10_001, 1), ("m1", "NO", 333_333, 2)]),
    ]


# ------------------------------------------------------------------------------------------------------
# Ledger flows: a small ledger + chain model (accounting-invariants §2, §4, §9)
# ------------------------------------------------------------------------------------------------------
OPERATOR = ("operator_equity", "operator_equity:grant_budget", "operator_fees")


def acct_class(a: str) -> str:
    if a.startswith("member:"):
        return "MEMBER"
    if a.startswith("market:"):
        return "MARKET_ESCROW"
    if a.startswith("challenge:"):
        return "CHALLENGE_ESCROW"
    if a.startswith("pending_withdrawal:"):
        return "PENDING_WITHDRAWAL"
    return {"suspense_deposit": "SUSPENSE_DEPOSIT", "operator_equity": "OPERATOR_EQUITY",
            "operator_equity:grant_budget": "GRANT_BUDGET", "operator_equity:unclaimed": "UNCLAIMED",
            "operator_fees": "OPERATOR_FEES", "network_fees": "NETWORK_FEES", "chain_reserve": "CHAIN_RESERVE"}[a]


def shape_ok(kind: str, entries: list[dict]) -> bool:
    """Sign pattern per posting kind (accounting §4.2; the DDL's posting_check() enforces the same)."""
    neg = sorted(acct_class(e["account"]) for e in entries if e["amount"] < 0)
    pos = sorted(acct_class(e["account"]) for e in entries if e["amount"] > 0)
    op = {"OPERATOR_EQUITY", "GRANT_BUDGET", "OPERATOR_FEES"}
    return {
        "DEPOSIT_CREDIT": lambda: pos == ["MEMBER"] and neg in (["CHAIN_RESERVE"], ["SUSPENSE_DEPOSIT"]),
        "DEPOSIT_SUSPENSE": lambda: neg == ["CHAIN_RESERVE"] and pos == ["SUSPENSE_DEPOSIT"],
        "DEPOSIT_RETURN": lambda: neg == ["SUSPENSE_DEPOSIT"] and pos == ["CHAIN_RESERVE", "NETWORK_FEES"],
        "GRANT": lambda: neg == ["GRANT_BUDGET"] and pos == ["MEMBER"],
        "GRANT_BUDGET_FUNDING": lambda: neg == ["CHAIN_RESERVE"] and pos == ["GRANT_BUDGET"],
        "OPERATOR_FUNDING": lambda: neg == ["CHAIN_RESERVE"] and pos in (["OPERATOR_FEES"], ["OPERATOR_EQUITY"]),
        "OPERATOR_TRANSFER": lambda: len(neg) == 1 and len(pos) == 1 and neg[0] in op and pos[0] in op,
        "STAKE": lambda: neg == ["MEMBER"] and pos == ["MARKET_ESCROW"],
        "CHALLENGE_LOCK": lambda: neg == ["MEMBER"] and pos == ["CHALLENGE_ESCROW"],
        "CHALLENGE_ACCEPT": lambda: neg == ["MEMBER"] and pos == ["CHALLENGE_ESCROW"],
        "CHALLENGE_RELEASE": lambda: neg == ["CHALLENGE_ESCROW"] and pos == ["MEMBER"],
        "SETTLEMENT": lambda: len(neg) == 1 and neg[0] in ("MARKET_ESCROW", "CHALLENGE_ESCROW") and set(pos) == {"MEMBER"},
        "REFUND": lambda: len(neg) == 1 and neg[0] in ("MARKET_ESCROW", "CHALLENGE_ESCROW") and set(pos) == {"MEMBER"},
        "WITHDRAWAL_REQUEST": lambda: neg == ["MEMBER"] and pos == ["PENDING_WITHDRAWAL"],
        "WITHDRAWAL_FINAL": lambda: neg == ["PENDING_WITHDRAWAL"] and pos in (
            ["CHAIN_RESERVE", "NETWORK_FEES"], ["CHAIN_RESERVE", "MEMBER", "NETWORK_FEES"],
            ["CHAIN_RESERVE", "NETWORK_FEES", "OPERATOR_FEES"]),
        "WITHDRAWAL_REJECT": lambda: neg == ["PENDING_WITHDRAWAL"] and pos in (["MEMBER"], ["MEMBER", "OPERATOR_FEES"]),
        "FEE_WAIVER": lambda: neg == ["OPERATOR_FEES"] and pos == ["PENDING_WITHDRAWAL"],
        "ANCHOR_FEE": lambda: neg == ["OPERATOR_FEES"] and pos == ["NETWORK_FEES"],
        "RESERVE_TRANSFER_FEE": lambda: neg == ["OPERATOR_FEES"] and pos == ["NETWORK_FEES"],
        "RESERVE_LOSS": lambda: len(neg) == 1 and neg[0] in op and pos in (
            ["CHAIN_RESERVE"], ["NETWORK_FEES"], ["CHAIN_RESERVE", "NETWORK_FEES"]),
        "CORRECTION": lambda: neg == ["OPERATOR_EQUITY"] and pos == ["MEMBER"],
        "UNCLAIMED_SWEEP": lambda: neg == ["MEMBER"] and pos == ["UNCLAIMED"],
        "UNCLAIMED_CLAIM": lambda: neg == ["UNCLAIMED"] and pos == ["MEMBER"],
    }[kind]()


class Rejected(Exception):
    pass


class Flow:
    """One scenario. Ledger balances, on-chain balances of the reserve set R (hot, cold, anchor), and the chain
    transactions the ledger has not yet absorbed. Every step records the reserve identity before and after it and the
    reconciliation result a cut at that point would give (accounting-invariants §9.4):

    * uningested: executed and observed by the watcher (cursor >= the cut), posting not yet written: exact effect;
    * unobserved: executed in a block above the watcher cursor; the nonce read at the cut proves how many of the
      sender's transactions executed, so an own attempt contributes one of its possible effects (bounds) and an
      advance with no own attempt at that nonce is unexplained (foreign);
    * missed: executed and below the cursor but not recorded (a watcher defect): invisible to the ledger side;
    * foreign: observed outbound transactions that match no obligation (until recorded as RESERVE_LOSS).
    """

    RESERVE = ("hot", "cold", "anchor")

    def __init__(self, cid: str, title: str, tags: list[str]):
        self.case = {"id": cid, "title": title, "tags": tags, "steps": []}
        self.bal: dict[str, int] = {}
        self.chain = {a: 0 for a in self.RESERVE}
        self.keys: set[str] = set()
        self.uningested: dict[str, int] = {}   # tx -> exact effect on the on-chain total of R
        self.foreign: dict[str, int] = {}
        self.unobserved: dict[str, dict] = {}  # tx -> {"own": bool, "effects": [possible effects], "eff": actual}
        self.missed: dict[str, int] = {}
        self.height = 100
        self.pending_postings: list[dict] = []
        self.pending_chain: list[dict] = []
        self.empty_identity = self.identity()

    # chain events ------------------------------------------------------------------------------
    def chain_in(self, tx: str, to: str, amount: int, sender: str = "wallet", recorded: bool = True) -> None:
        self.height += 1
        self.chain[to] += amount
        (self.uningested if recorded else self.missed)[tx] = amount
        self.pending_chain.append({"tx": tx, "height": self.height, "op": "TRANSFER", "from": sender, "to": to,
                                   "amount": amount, "fee_paid_by_sender_outside_R": True}
                                  | ({} if recorded else {"watcher": "MISSED"}))

    def chain_out(self, tx: str, frm: str, to: str | None, amount: int, fee: int, foreign: bool = False,
                  observed: bool = True, alt_fees: tuple[int, ...] = ()) -> None:
        self.height += 1
        assert self.chain[frm] >= amount + fee, "the reserve address cannot pay"
        self.chain[frm] -= amount + fee
        internal = to in self.RESERVE
        if internal:
            self.chain[to] += amount
        eff = -fee if internal else -(amount + fee)
        if not observed:
            effects = sorted({eff} | {(-f if internal else -(amount + f)) for f in alt_fees})
            self.unobserved[tx] = {"own": not foreign, "effects": effects, "eff": eff}
        else:
            (self.foreign if foreign else self.uningested)[tx] = eff
        self.pending_chain.append({"tx": tx, "height": self.height, "op": "BURN" if to is None else "TRANSFER",
                                   "from": frm, "to": to if to is not None else None, "amount": amount, "fee": fee}
                                  | ({} if observed else {"watcher": "NOT_YET_OBSERVED"}))

    def observe(self, tx: str) -> None:
        """The watcher reaches the block of an unobserved transaction (or re-scans a missed one)."""
        if tx in self.missed:
            self.uningested[tx] = self.missed.pop(tx)
            return
        u = self.unobserved.pop(tx)
        (self.uningested if u["own"] else self.foreign)[tx] = u["eff"]

    # ledger ------------------------------------------------------------------------------------
    def post(self, kind: str, key: str, entries: list[tuple[str, int]], ingests: str | None = None) -> None:
        ents = [{"account": a, "amount": v} for a, v in entries if v != 0]
        if key in self.keys:
            raise Rejected("DUPLICATE_KEY")
        if len(ents) < 2 or sum(e["amount"] for e in ents) != 0:
            raise Rejected("UNBALANCED")
        if len({e["account"] for e in ents}) != len(ents) or not shape_ok(kind, ents):
            raise Rejected("SHAPE")
        new = dict(self.bal)
        for e in ents:
            new[e["account"]] = new.get(e["account"], 0) + e["amount"]
        for a, v in new.items():
            if (v < 0 and a != "chain_reserve") or (v > 0 and a == "chain_reserve"):
                raise Rejected("NEGATIVE_BALANCE")
        if ingests is not None:
            # the posting's boundary entries must equal the transaction's effect on R (mirror = -(CR + NF))
            mirror_delta = -sum(e["amount"] for e in ents if e["account"] in ("chain_reserve", "network_fees"))
            eff = self.uningested.get(ingests, self.foreign.get(ingests))
            assert eff is not None and mirror_delta == eff, (self.case["id"], key, mirror_delta, eff)
        self.bal = new
        self.keys.add(key)
        if ingests is not None:
            if ingests in self.uningested:
                del self.uningested[ingests]
            else:
                del self.foreign[ingests]
        self.pending_postings.append({"kind": kind, "key": key, "entries": ents})

    def try_post(self, kind: str, key: str, entries: list[tuple[str, int]]) -> str:
        before = (dict(self.bal), set(self.keys))
        try:
            self.post(kind, key, entries)
        except Rejected as r:
            assert (self.bal, self.keys) == before
            return str(r)
        raise AssertionError(f"{self.case['id']}: {kind} {key} should have been rejected")

    # snapshots ---------------------------------------------------------------------------------
    def member_liabilities(self) -> int:
        return sum(v for a, v in self.bal.items()
                   if acct_class(a) in ("MEMBER", "MARKET_ESCROW", "CHALLENGE_ESCROW", "PENDING_WITHDRAWAL"))

    def identity(self) -> dict:
        b = self.bal
        cls: dict[str, int] = {"members": 0, "escrow": 0, "pending_withdrawal": 0, "suspense_deposit": 0,
                               "operator_fees": 0, "operator_equity": 0}
        for a, v in b.items():
            c = acct_class(a)
            if c == "MEMBER":
                cls["members"] += v
            elif c in ("MARKET_ESCROW", "CHALLENGE_ESCROW"):
                cls["escrow"] += v
            elif c == "PENDING_WITHDRAWAL":
                cls["pending_withdrawal"] += v
            elif c == "SUSPENSE_DEPOSIT":
                cls["suspense_deposit"] += v
            elif c == "OPERATOR_FEES":
                cls["operator_fees"] += v
            elif c in ("OPERATOR_EQUITY", "GRANT_BUDGET", "UNCLAIMED"):
                cls["operator_equity"] += v
        mirror = -(b.get("chain_reserve", 0) + b.get("network_fees", 0))
        assert sum(b.values()) == 0
        assert mirror == sum(cls.values())                 # double entry: liabilities + operator funds = mirror
        assert b.get("chain_reserve", 0) <= 0 and b.get("network_fees", 0) >= 0
        on_chain = sum(self.chain.values())
        # accounting §9.4: what the ledger plus the in-flight transactions can explain at this cut
        adjusted = mirror + sum(self.uningested.values())
        own = [u for u in self.unobserved.values() if u["own"]]
        low = adjusted + sum(min(u["effects"]) for u in own)
        high = None if self.unobserved else adjusted + sum(max(u["effects"]) for u in own)
        unexplained = bool(self.foreign) or any(not u["own"] for u in self.unobserved.values())
        if unexplained or on_chain < low:
            status = "SHORTFALL"
        elif high is not None and on_chain > high:
            status = "SURPLUS"
        elif self.uningested or self.unobserved:
            status = "INCONCLUSIVE"
        else:
            status = "PASS"
        if status == "PASS":
            assert on_chain == mirror == low == high and not self.missed
        return {"on_chain": dict(self.chain), "on_chain_total": on_chain, "mirror": mirror,
                "liabilities_and_operator_funds": cls,
                "unprocessed_txs": len(self.uningested) + len(self.foreign) + len(self.unobserved) + len(self.missed),
                "explained_low": low, "explained_high": high, "reconciliation": status}

    def step(self, title: str, state: dict | None = None, rejected: list[dict] | None = None) -> None:
        before = self.case["steps"][-1]["reserve_after"] if self.case["steps"] else self.empty_identity
        self.case["steps"].append({
            "title": title,
            "chain": self.pending_chain,
            "postings": self.pending_postings,
            "rejected": rejected or [],
            "state": state or {},
            "reserve_before": before,
            "balances_after": {k: v for k, v in sorted(self.bal.items()) if v != 0},
            "reserve_after": self.identity(),
        })
        self.pending_postings, self.pending_chain = [], []

    def done(self) -> dict:
        assert not self.pending_postings and not self.pending_chain
        last = self.case["steps"][-1]["reserve_after"]["reconciliation"]
        assert last == "PASS", (self.case["id"], last)
        return self.case


def fund_operator(f: Flow, equity: int = 0, grants: int = 0, fees: int = 0) -> None:
    """Testnet faucet transfers into the hot reserve with the configured funding memos (accounting §4.4)."""
    for tx, amt, kind, acct in (("tx-fund-equity", equity, "OPERATOR_FUNDING", "operator_equity"),
                                ("tx-fund-grants", grants, "GRANT_BUDGET_FUNDING", "operator_equity:grant_budget"),
                                ("tx-fund-fees", fees, "OPERATOR_FUNDING", "operator_fees")):
        if amt:
            f.chain_in(tx, "hot", amt, sender="faucet")
            f.post(kind, f"deposit:{tx}", [("chain_reserve", -amt), (acct, amt)], ingests=tx)


def deposit(f: Flow, tx: str, member: str, amount: int) -> None:
    f.chain_in(tx, "hot", amount)
    f.post("DEPOSIT_CREDIT", f"deposit:{tx}", [("chain_reserve", -amount), (f"member:{member}", amount)], ingests=tx)


def withdraw(f: Flow, wid: str, member: str, gross: int, fee_reserved: int, fee_signed: int,
             title: str, nonce: int, fee_waived: bool = False) -> None:
    """WD-1…WD-3; with fee_waived the final withdrawal of a CLOSING account (WD-6): net = gross, the operator
    reserves fee_reserved from operator_fees at the request and gets the unused part back at FINAL."""
    net = gross if fee_waived else gross - fee_reserved
    assert net >= 1 and fee_signed <= fee_reserved
    f.post("WITHDRAWAL_REQUEST", f"withdrawal:{wid}:request",
           [(f"member:{member}", -gross), (f"pending_withdrawal:{wid}", gross)])
    if fee_waived:
        f.post("FEE_WAIVER", f"withdrawal:{wid}:fee-waiver",
               [("operator_fees", -fee_reserved), (f"pending_withdrawal:{wid}", fee_reserved)])
    f.step(f"{title}: request (gross {gross}, fee reserved {fee_reserved}"
           + (" by the operator, FEE_WAIVER" if fee_waived else "") + f", net {net})",
           {"withdrawal": "REQUESTED", "fee_waived": fee_waived})
    f.step("approved; obligation created; the gateway allocates (hot, nonce), signs, verifies the decoded bytes, persists, "
           "journals (fsync), broadcasts — no ledger change",
           {"withdrawal": "SENT", "obligation": f"obligation:WITHDRAWAL:{wid}", "obligation_cancel_state": "NONE",
            "obligation_exec_state": "SIGNED", "intent": "BROADCAST", "intent_nonce": nonce, "fee_signed": fee_signed})
    f.chain_out(f"tx-{wid}", "hot", "user-wallet", net, fee_signed)
    f.step("executed in a final block; not yet ingested: the cut is incomplete, reconciliation INCONCLUSIVE",
           {"intent": "FINAL", "obligation_exec_state": "EXECUTED"})
    back = fee_reserved - fee_signed
    f.post("WITHDRAWAL_FINAL", f"withdrawal:{wid}:final",
           [(f"pending_withdrawal:{wid}", -(gross + (fee_reserved if fee_waived else 0))), ("chain_reserve", net),
            ("network_fees", fee_signed)]
           + ([("operator_fees", back)] if fee_waived else [(f"member:{member}", gross - net - fee_signed)]),
           ingests=f"tx-{wid}")
    f.step("WD-3 posting: pending -> chain_reserve (net) + network_fees (fee signed, burned/paid on chain)"
           + (" + operator_fees (unused reserve)" if fee_waived and back else "")
           + (" + member (unused account-creation surcharge)" if not fee_waived and gross - net - fee_signed else ""),
           {"withdrawal": "FINAL", "intent": "FINAL"})


def ledger_flows() -> list[dict]:
    out = []

    f = Flow("LED-01", "Deposit with a valid code credited once; a second observation of the same tx is a no-op",
             ["deposit", "duplicate"])
    f.step("start: empty ledger, empty reserve")
    deposit(f, "tx-a1", "alice", 25 * YAP)
    f.step("final block, code 0, memo = Alice's deposit code: DEPOSIT_CREDIT", {"deposit": "CREDITED"})
    rej = f.try_post("DEPOSIT_CREDIT", "deposit:tx-a1", [("chain_reserve", -25 * YAP), ("member:alice", 25 * YAP)])
    f.step("the watcher observes tx-a1 again (second instance, restart): rejected, balance unchanged",
           rejected=[{"kind": "DEPOSIT_CREDIT", "key": "deposit:tx-a1", "error": rej}])
    out.append(f.done())

    f = Flow("LED-02", "Deposit without a code goes to suspense, then is attributed once after proof of control",
             ["deposit", "suspense"])
    f.chain_in("tx-s1", "hot", 5 * YAP, sender="unknown-wallet")
    f.post("DEPOSIT_SUSPENSE", "deposit:tx-s1", [("chain_reserve", -5 * YAP), ("suspense_deposit", 5 * YAP)], ingests="tx-s1")
    f.step("memo carries no valid code: DEPOSIT_SUSPENSE", {"deposit": "SUSPENSE"})
    f.post("DEPOSIT_CREDIT", "deposit:tx-s1:attribute", [("suspense_deposit", -5 * YAP), ("member:bob", 5 * YAP)])
    f.step("staff attribution after Bob proves control of the sender address", {"deposit": "CREDITED"})
    rej = f.try_post("DEPOSIT_CREDIT", "deposit:tx-s1:attribute", [("suspense_deposit", -5 * YAP), ("member:carol", 5 * YAP)])
    rej2 = f.try_post("DEPOSIT_CREDIT", "deposit:tx-s1:attribute-2", [("suspense_deposit", -5 * YAP), ("member:carol", 5 * YAP)])
    f.step("a second attribution is rejected (same key; with another key the suspense balance would go negative)",
           rejected=[{"kind": "DEPOSIT_CREDIT", "key": "deposit:tx-s1:attribute", "error": rej},
                     {"kind": "DEPOSIT_CREDIT", "key": "deposit:tx-s1:attribute-2", "error": rej2}])
    out.append(f.done())

    f = Flow("LED-03", "Suspense deposit returned to the sender, fee deducted; dust that cannot pay the fee stays",
             ["deposit", "suspense", "return"])
    f.chain_in("tx-s2", "hot", 5 * YAP, sender="unknown-wallet")
    f.post("DEPOSIT_SUSPENSE", "deposit:tx-s2", [("chain_reserve", -5 * YAP), ("suspense_deposit", 5 * YAP)], ingests="tx-s2")
    f.chain_in("tx-s3", "hot", 1_000, sender="unknown-wallet")
    f.post("DEPOSIT_SUSPENSE", "deposit:tx-s3", [("chain_reserve", -1_000), ("suspense_deposit", 1_000)], ingests="tx-s3")
    f.step("two deposits without a code: 5 YAP and 1 000 yip", {"tx-s2": "SUSPENSE", "tx-s3": "SUSPENSE"})
    f.step("return obligation for tx-s2 (amount 4 999 000, max_fee 1 000); intent signed and broadcast — no ledger change",
           {"obligation": "obligation:DEPOSIT_RETURN:tx-s2", "intent": "BROADCAST"},
           rejected=[{"kind": "DEPOSIT_RETURN", "key": "deposit:tx-s3:return", "error": "NET_TOO_SMALL"}])
    f.chain_out("tx-r2", "hot", "unknown-wallet", 5 * YAP - MIN_FEE, MIN_FEE)
    f.post("DEPOSIT_RETURN", "deposit:tx-s2:return",
           [("suspense_deposit", -5 * YAP), ("chain_reserve", 5 * YAP - MIN_FEE), ("network_fees", MIN_FEE)], ingests="tx-r2")
    f.step("return executed: suspense -> chain_reserve (net) + network_fees (fee); 1 000 yip stays in suspense",
           {"tx-s2": "RETURNED", "intent": "FINAL"})
    out.append(f.done())

    f = Flow("LED-04", "Grant budget funded from the faucet; one welcome grant per user; refused when the budget is short",
             ["grant", "funding"])
    fund_operator(f, grants=150 * YAP, fees=1 * YAP)
    f.step("faucet -> hot with the grant-funding memo: GRANT_BUDGET_FUNDING; fee float: OPERATOR_FUNDING")
    f.chain_in("tx-fx", "hot", 3 * YAP, sender="faucet")
    f.post("DEPOSIT_SUSPENSE", "deposit:tx-fx", [("chain_reserve", -3 * YAP), ("suspense_deposit", 3 * YAP)], ingests="tx-fx")
    f.step("a faucet transfer with an unknown memo is not funding: suspense (accounting §4.4)", {"tx-fx": "SUSPENSE"})
    f.post("GRANT", "grant:alice", [("operator_equity:grant_budget", -100 * YAP), ("member:alice", 100 * YAP)])
    f.step("Alice completes sign-up by invitation: GRANT of 100 YAP", {"grant:alice": "CREDITED"})
    rej = f.try_post("GRANT", "grant:alice", [("operator_equity:grant_budget", -100 * YAP), ("member:alice", 100 * YAP)])
    f.step("parallel sign-up completion for Alice: rejected", rejected=[{"kind": "GRANT", "key": "grant:alice", "error": rej}])
    rej = f.try_post("GRANT", "grant:bob", [("operator_equity:grant_budget", -100 * YAP), ("member:bob", 100 * YAP)])
    assert rej == "NEGATIVE_BALANCE"
    f.step("Bob: budget 50 YAP < 100 YAP: grant REFUSED (BUDGET_EXHAUSTED), no posting, no overdraft",
           {"grant:bob": "REFUSED"}, rejected=[{"kind": "GRANT", "key": "grant:bob", "error": "BUDGET_EXHAUSTED"}])
    out.append(f.done())

    f = Flow("LED-05", "Stakes and a WINNER settlement with a 1-yip residual: internal only, the reserve never moves",
             ["stake", "settlement", "residual"])
    for m, amt in (("m1", 1 * YAP), ("m2", 1 * YAP), ("m3", 1 * YAP)):
        deposit(f, f"tx-{m}", m, amt)
    f.step("three members deposit 1 YAP each")
    preds = [{"seq": 1, "member": "m1", "side": "YES", "stake": 10_000},
             {"seq": 2, "member": "m2", "side": "YES", "stake": 10_000},
             {"seq": 3, "member": "m3", "side": "NO", "stake": 10_001}]
    for p in preds:
        f.post("STAKE", f"stake:p{p['seq']}", [(f"member:{p['member']}", -p["stake"]), ("market:mk", p["stake"])])
    f.step("stakes 10 000 YES, 10 000 YES, 10 001 NO (community attribution through market mk)")
    reason, pay = checked_pool(preds, "YES", "LED-05")
    assert reason == "WINNER" and pay == {"m1": 15_001, "m2": 15_000}
    f.post("SETTLEMENT", "settle:mk", [("market:mk", -30_001)] + [(f"member:{m}", v) for m, v in pay.items()])
    f.step("outcome YES: 30 001 / 2 -> 15 000 each, residual 1 yip to m1 (earliest first seq); escrow 0",
           {"settlement": "WINNER", "residual": 1})
    out.append(f.done())

    f = Flow("LED-06", "Withdrawal to an existing address: fee 1 000 yip deducted", ["withdrawal"])
    deposit(f, "tx-a1", "alice", 25 * YAP)
    f.step("Alice deposits 25 YAP")
    withdraw(f, "w1", "alice", 10 * YAP, MIN_FEE, MIN_FEE, "withdrawal w1", 0)
    out.append(f.done())

    f = Flow("LED-07", "Withdrawal to a never-funded address: account-creation surcharge 1 YAP burned",
             ["withdrawal", "account_creation"])
    deposit(f, "tx-a1", "alice", 25 * YAP)
    f.step("Alice deposits 25 YAP")
    withdraw(f, "w2", "alice", 5 * YAP, MIN_FEE + CREATION_FEE, MIN_FEE + CREATION_FEE, "withdrawal w2", 0)
    out.append(f.done())

    f = Flow("LED-08", "Surcharge reserved, but the address was created before signing: member keeps the difference (WD-2)",
             ["withdrawal", "account_creation", "fee_change"])
    deposit(f, "tx-a1", "alice", 25 * YAP)
    f.step("Alice deposits 25 YAP")
    withdraw(f, "w3", "alice", 5 * YAP, MIN_FEE + CREATION_FEE, MIN_FEE, "withdrawal w3", 0)
    out.append(f.done())

    f = Flow("LED-09", "Net amount must be at least 1 yip", ["withdrawal", "boundary"])
    deposit(f, "tx-a1", "alice", 10_000)
    f.step("Alice deposits 10 000 yip", rejected=[{"kind": "WITHDRAWAL_REQUEST", "key": "withdrawal:w4:request",
                                                  "gross": 1_000, "fee_reserved": MIN_FEE, "error": "NET_TOO_SMALL"}])
    withdraw(f, "w5", "alice", 1_001, MIN_FEE, MIN_FEE, "withdrawal w5 (net exactly 1 yip)", 0)
    out.append(f.done())

    f = Flow("LED-10", "Withdrawal cancelled during cooling-off: pending released in full, nothing on chain",
             ["withdrawal", "reject"])
    deposit(f, "tx-a1", "alice", 25 * YAP)
    f.post("WITHDRAWAL_REQUEST", "withdrawal:w6:request", [("member:alice", -20 * YAP), ("pending_withdrawal:w6", 20 * YAP)])
    f.step("request to an unverified address: COOLING_OFF (24 h)", {"withdrawal": "COOLING_OFF"})
    f.post("WITHDRAWAL_REJECT", "withdrawal:w6:reject", [("pending_withdrawal:w6", -20 * YAP), ("member:alice", 20 * YAP)])
    f.step("member cancels (WD-4): WITHDRAWAL_REJECT; no obligation ever existed", {"withdrawal": "REJECTED"})
    out.append(f.done())

    f = Flow("LED-11", "Expired attempt proven not executed, re-signed with the same nonce, then final",
             ["withdrawal", "not_executed", "same_nonce"])
    deposit(f, "tx-a1", "alice", 25 * YAP)
    f.post("WITHDRAWAL_REQUEST", "withdrawal:w7:request", [("member:alice", -10 * YAP), ("pending_withdrawal:w7", 10 * YAP)])
    f.step("request", {"withdrawal": "REQUESTED"})
    f.step("attempt 1 (nonce 0) broadcast; response lost: UNKNOWN", {"intent": "UNKNOWN", "attempt": 1, "intent_nonce": 0})
    f.step("final block with T > expires_at_ms and nonce(hot) = 0 <= 0: NOT_EXECUTED (proof recorded)",
           {"intent": "NOT_EXECUTED", "proof": {"block_time_ms_gt_expiry": True, "nonce_sender": 0}})
    f.step("attempt 2: same obligation, SAME nonce 0, fresh window; broadcast", {"intent": "BROADCAST", "attempt": 2,
                                                                                 "intent_nonce": 0})
    f.chain_out("tx-w7-2", "hot", "user-wallet", 10 * YAP - MIN_FEE, MIN_FEE)
    f.post("WITHDRAWAL_FINAL", "withdrawal:w7:final",
           [("pending_withdrawal:w7", -10 * YAP), ("chain_reserve", 10 * YAP - MIN_FEE), ("network_fees", MIN_FEE)],
           ingests="tx-w7-2")
    f.step("attempt 2 executes: FINAL; exactly one payout for the obligation", {"withdrawal": "FINAL", "intent": "FINAL"})
    out.append(f.done())

    f = Flow("LED-12", "Correction: credit only, from operator equity; never a member debit, never more than equity",
             ["correction"])
    fund_operator(f, equity=10 * YAP)
    deposit(f, "tx-b1", "bob", 1 * YAP)
    f.step("operator equity 10 YAP; Bob 1 YAP")
    f.post("CORRECTION", "correction:c1", [("operator_equity", -250_000), ("member:bob", 250_000)])
    f.step("proven bug underpaid Bob by 250 000 yip: CORRECTION", {"correction": "c1"})
    r1 = f.try_post("CORRECTION", "correction:c2", [("member:bob", -250_000), ("operator_equity", 250_000)])
    r2 = f.try_post("CORRECTION", "correction:c3", [("operator_equity", -11 * YAP), ("member:bob", 11 * YAP)])
    r3 = f.try_post("CORRECTION", "correction:c4", [("chain_reserve", -1 * YAP), ("member:bob", 1 * YAP)])
    f.step("rejected: a reversal (debits Bob), a correction above equity, a correction drawn on the chain reserve",
           rejected=[{"kind": "CORRECTION", "key": "correction:c2", "error": r1},
                     {"kind": "CORRECTION", "key": "correction:c3", "error": r2},
                     {"kind": "CORRECTION", "key": "correction:c4", "error": r3}])
    out.append(f.done())

    f = Flow("LED-13", "Anchor float top-up and a daily anchor: fees from operator_fees only", ["anchor", "fees"])
    fund_operator(f, fees=3 * YAP)
    f.step("fee float 3 YAP in the hot reserve")
    f.chain_out("tx-topup", "hot", "anchor", 1 * YAP, MIN_FEE + CREATION_FEE)
    f.post("RESERVE_TRANSFER_FEE", "obligation:RESERVE_TRANSFER:anchor-1",
           [("operator_fees", -(MIN_FEE + CREATION_FEE)), ("network_fees", MIN_FEE + CREATION_FEE)], ingests="tx-topup")
    f.step("hot -> anchor 1 YAP (TOP_UP_ANCHOR, creates the anchor account): only the fee leaves R",
           {"intent": "FINAL"})
    f.chain_out("tx-anchor", "anchor", None, 1, MIN_FEE)
    f.post("ANCHOR_FEE", "obligation:ANCHOR:2027-01-15", [("operator_fees", -(MIN_FEE + 1)), ("network_fees", MIN_FEE + 1)],
           ingests="tx-anchor")
    f.step("daily anchor Burn{1 yip} + 43-byte memo: ANCHOR_FEE 1 001 yip", {"intent": "FINAL"})
    out.append(f.done())

    f = Flow("LED-14", "Attempts to create YAP are rejected", ["no_creation"])
    fund_operator(f, grants=100 * YAP)
    f.step("grant budget 100 YAP")
    r1 = f.try_post("GRANT", "grant:mallory", [("member:mallory", 100 * YAP)])
    r2 = f.try_post("GRANT", "grant:mallory", [("operator_equity:grant_budget", -100 * YAP), ("member:mallory", 100 * YAP + 1)])
    r3 = f.try_post("STAKE", "stake:px", [("chain_reserve", -1), ("market:mk", 1)])
    f.step("member credit without a debit; unbalanced grant; a 'stake' drawn on the chain reserve",
           rejected=[{"kind": "GRANT", "key": "grant:mallory", "error": r1},
                     {"kind": "GRANT", "key": "grant:mallory", "error": r2},
                     {"kind": "STAKE", "key": "stake:px", "error": r3},
                     {"kind": "DEPOSIT_CREDIT", "key": "deposit:tx-none", "error": "AMOUNT_MISMATCH",
                      "note": "a credit must equal an executed chain transaction written by the gateway"}])
    out.append(f.done())

    f = Flow("LED-15", "One balance backs all communities: no cross-community double spending",
             ["cross_community", "balance"])
    deposit(f, "tx-a1", "alice", 1 * YAP)
    f.post("STAKE", "stake:pA1", [("member:alice", -600_000), ("market:mA", 600_000)])
    f.step("Alice stakes 0.6 YAP in market mA of community A", {"community_attribution": {"market:mA": "A"}})
    rej = f.try_post("CHALLENGE_LOCK", "challenge:chB:lock", [("member:alice", -600_000), ("challenge:chB", 600_000)])
    f.step("a 0.6 YAP challenge in community B: rejected, only 0.4 YAP is available",
           rejected=[{"kind": "CHALLENGE_LOCK", "key": "challenge:chB:lock", "error": rej}])
    f.post("CHALLENGE_LOCK", "challenge:chB:lock", [("member:alice", -400_000), ("challenge:chB", 400_000)])
    f.step("a 0.4 YAP challenge in community B succeeds; available 0", {"community_attribution": {"challenge:chB": "B"}})
    out.append(f.done())

    f = Flow("LED-16", "Foreign transaction from the hot address: reconciliation fails, freeze; owner records the loss",
             ["insolvency", "foreign_tx", "reserve_loss"])
    fund_operator(f, equity=5 * YAP)
    deposit(f, "tx-a1", "alice", 10 * YAP)
    f.step("equity 5 YAP; Alice 10 YAP")
    f.chain_out("tx-theft", "hot", "thief", 2 * YAP, MIN_FEE, foreign=True)
    f.step("an executed transfer from hot that matches no obligation (key misuse): HALTED, reconciliation FAILED, "
           "withdrawals and settlement frozen", {"intent_queue": "HALTED", "withdrawals_frozen": True,
                                                  "settlement_frozen": True})
    f.post("RESERVE_LOSS", "loss:tx-theft", [("operator_equity", -(2 * YAP + MIN_FEE)), ("chain_reserve", 2 * YAP),
                                             ("network_fees", MIN_FEE)], ingests="tx-theft")
    f.step("owner decision: the loss is absorbed by operator equity (RESERVE_LOSS); members untouched; identity holds; "
           "freeze lifted manually", {"withdrawals_frozen": False})
    out.append(f.done())

    f = Flow("LED-17", "Account deletion by closing: open position settles, fee-free final withdrawal, opt-in FORFEIT of a "
             "late remainder held in operator_equity:unclaimed, deposits after execution go to suspense",
             ["deletion", "closing", "fee_waiver", "unclaimed"])
    fund_operator(f, fees=3 * YAP)
    deposit(f, "tx-d1", "dave", 3 * YAP)
    deposit(f, "tx-e1", "erin", 1 * YAP)
    f.post("STAKE", "stake:pd1", [("member:dave", -1 * YAP), ("market:mk", 1 * YAP)])
    f.post("STAKE", "stake:pe1", [("member:erin", -1 * YAP), ("market:mk", 1 * YAP)])
    f.step("fee float 3 YAP; Dave and Erin stake 1 YAP each on opposite sides of market mk")
    f.step("Dave requests deletion: CLOSING (no new participation; his position stays); remainder_handling WITHDRAW",
           {"deletion_request": "CLOSING", "remainder_handling": "WITHDRAW"})
    preds = [{"seq": 1, "member": "dave", "side": "YES", "stake": 1 * YAP},
             {"seq": 2, "member": "erin", "side": "NO", "stake": 1 * YAP}]
    reason, pay = checked_pool(preds, "YES", "LED-17")
    assert reason == "WINNER" and pay == {"dave": 2 * YAP}
    f.post("SETTLEMENT", "settle:mk", [("market:mk", -2 * YAP), ("member:dave", 2 * YAP)])
    f.step("mk settles normally while Dave is closing: Dave wins 2 YAP (no sweep, credited to his account)",
           {"settlement": "WINNER"})
    withdraw(f, "w17", "dave", 4 * YAP, MIN_FEE + CREATION_FEE, MIN_FEE + CREATION_FEE,
             "final withdrawal of the whole 4 YAP to a never-funded address (fee and surcharge waived once)", 0,
             fee_waived=True)
    f.chain_in("tx-d2", "hot", 300_000)
    f.post("DEPOSIT_CREDIT", "deposit:tx-d2", [("chain_reserve", -300_000), ("member:dave", 300_000)], ingests="tx-d2")
    f.step("a late deposit with Dave's code arrives while CLOSING: credited (withdrawable)", {"deposit": "CREDITED"})
    f.post("UNCLAIMED_SWEEP", "unclaimed:dave:forfeit", [("member:dave", -300_000), ("operator_equity:unclaimed", 300_000)])
    f.step("Dave chooses FORFEIT (acknowledged, step-up) for the 0.3 YAP remainder; the grace period starts: "
           "UNCLAIMED_SWEEP, held and not spent while L17 is open; still a member liability in reserve reports",
           {"deletion_request": "PENDING", "remainder_handling": "FORFEIT"})
    f.chain_in("tx-d3", "hot", 200_000)
    f.post("DEPOSIT_SUSPENSE", "deposit:tx-d3", [("chain_reserve", -200_000), ("suspense_deposit", 200_000)], ingests="tx-d3")
    f.step("after execution a deposit with the old code arrives: suspense (returnable to the sender), never a credit",
           {"user:dave": "DELETED", "deposit": "SUSPENSE"})
    out.append(f.done())

    # ---- posting examples not covered above (accounting-invariants §9.8) and cancellation, transfers, reconciliation
    f = Flow("LED-18", "Challenge: lock a, accept F with partial release a − A, settle to the winner (reference-checked)",
             ["challenge", "release", "settlement"])
    ref = challenge_case("LED-18", "ledger replay", [], "YES", 1 * YAP, 600_000,
                         [{"op": "ACCEPT", "amount": 250_000}, {"op": "RESOLVE", "outcome": "YES"}])
    for po in ref["expected"]["postings"]:
        ents = [(e["account"], e["amount"]) for e in po["entries"]]
        if po["kind"] == "DEPOSIT_CREDIT":
            tx = po["key"].split(":", 1)[1]
            f.chain_in(tx, "hot", ents[1][1])
            f.post(po["kind"], po["key"], ents, ingests=tx)
            continue
        f.post(po["kind"], po["key"], ents)
        if po["kind"] == "CHALLENGE_LOCK":
            f.step("proposer p (side YES) and opponent o deposit; p locks a = 1 000 000", {"challenge": "OPEN"})
        elif po["kind"] == "CHALLENGE_RELEASE":
            f.step("o accepts F = 250 000: A = floor(a·F/c) = 416 666; a − A = 583 334 released to p",
                   {"challenge": "ACCEPTED", "a_matched": ref["expected"]["a_matched"]})
    f.step("outcome YES: SETTLEMENT escrow −(A + F) = −666 666 → p; escrow 0", {"challenge": "SETTLED"})
    assert ref["expected"]["a_matched"] == 416_666
    out.append(f.done())

    f = Flow("LED-19", "Refunds: event-void pool settlement (REFUND) and a declined challenge (CHALLENGE_RELEASE)",
             ["refund", "event_void", "challenge"])
    deposit(f, "tx-m1", "m1", 1 * YAP)
    deposit(f, "tx-m2", "m2", 1 * YAP)
    preds = [{"seq": 1, "member": "m1", "side": "YES", "stake": 30_000},
             {"seq": 2, "member": "m2", "side": "NO", "stake": 20_000}]
    for p in preds:
        f.post("STAKE", f"stake:p{p['seq']}", [(f"member:{p['member']}", -p["stake"]), ("market:mk", p["stake"])])
    f.step("stakes 30 000 YES (m1), 20 000 NO (m2)")
    reason, pay = checked_pool(preds, "INVALID", "LED-19")
    assert reason == "INVALID" and pay == {"m1": 30_000, "m2": 20_000}
    f.post("REFUND", "settle:mk", [("market:mk", -50_000)] + [(f"member:{m}", v) for m, v in pay.items()])
    f.step("dispute verdict INVALID: EVENT_VOID, every stake refunded (REFUND posting); escrow 0",
           {"settlement": "EVENT_VOID"})
    f.post("CHALLENGE_LOCK", "challenge:ch:lock", [("member:m1", -400_000), ("challenge:ch", 400_000)])
    f.post("CHALLENGE_RELEASE", "challenge:ch:release", [("challenge:ch", -400_000), ("member:m1", 400_000)])
    f.step("m1 proposes a challenge (a = 400 000), m2 declines: CHALLENGE_RELEASE of a; no settlement row",
           {"challenge": "DECLINED"})
    out.append(f.done())

    f = Flow("LED-20", "Approved withdrawal cancelled before anything was signed: released at once (NEVER_SIGNED)",
             ["withdrawal", "cancel", "never_signed"])
    deposit(f, "tx-a1", "alice", 25 * YAP)
    f.post("WITHDRAWAL_REQUEST", "withdrawal:w20:request", [("member:alice", -10 * YAP), ("pending_withdrawal:w20", 10 * YAP)])
    f.step("request 10 YAP; approved; obligation created (cancel_state NONE, exec NEVER_SIGNED)",
           {"withdrawal": "APPROVED", "obligation_cancel_state": "NONE", "obligation_exec_state": "NEVER_SIGNED"})
    f.post("WITHDRAWAL_REJECT", "withdrawal:w20:reject", [("pending_withdrawal:w20", -10 * YAP), ("member:alice", 10 * YAP)])
    f.step("member cancels; under the obligation lock no attempt exists: obligation CANCELLED, withdrawal REJECTED, "
           "WITHDRAWAL_REJECT; the gateway later finds CANCELLED and allocates no nonce",
           {"withdrawal": "REJECTED", "obligation_cancel_state": "CANCELLED", "obligation_exec_state": "NEVER_SIGNED"})
    out.append(f.done())

    f = Flow("LED-21", "Staff rejects an UNKNOWN withdrawal: nothing is released until the non-execution proof; "
             "the unused nonce is re-bound", ["withdrawal", "cancel", "unknown", "not_executed", "nonce"])
    deposit(f, "tx-a1", "alice", 25 * YAP)
    f.post("WITHDRAWAL_REQUEST", "withdrawal:w21:request", [("member:alice", -10 * YAP), ("pending_withdrawal:w21", 10 * YAP)])
    f.step("request 10 YAP; approved; attempt 1 (nonce 0) signed, verified, journaled, broadcast; response lost: UNKNOWN",
           {"withdrawal": "SENT", "intent": "UNKNOWN", "obligation_exec_state": "SIGNED", "intent_nonce": 0})
    f.step("staff rejects: the obligation can only become CANCEL_REQUESTED (stop broadcasting); withdrawal "
           "CANCEL_PENDING_PROOF; pending stays 10 YAP",
           {"withdrawal": "CANCEL_PENDING_PROOF", "obligation_cancel_state": "CANCEL_REQUESTED"},
           rejected=[{"kind": "WITHDRAWAL_REJECT", "key": "withdrawal:w21:reject", "error": "AMBIGUOUS_OBLIGATION"}])
    f.step("expires_at_ms passed by the wall clock, RPC returns nothing, CLI exit 8 (unknown), CheckTx ERR_EXPIRED: "
           "none of these is a proof; still locked",
           {"withdrawal": "CANCEL_PENDING_PROOF"},
           rejected=[{"kind": "WITHDRAWAL_REJECT", "key": "withdrawal:w21:reject", "error": "AMBIGUOUS_OBLIGATION"}])
    f.post("WITHDRAWAL_REJECT", "withdrawal:w21:reject", [("pending_withdrawal:w21", -10 * YAP), ("member:alice", 10 * YAP)])
    f.step("final block with T > expires_at_ms and nonce(hot) = 0 <= 0: proof; obligation CANCELLED, withdrawal "
           "REJECTED, WITHDRAWAL_REJECT; intent CANCELLED, nonce 0 re-bound to the next obligation of hot",
           {"withdrawal": "REJECTED", "obligation_cancel_state": "CANCELLED", "obligation_exec_state": "PROVEN_NOT_EXECUTED",
            "intent": "CANCELLED", "next_obligation_nonce": 0})
    out.append(f.done())

    f = Flow("LED-22", "Cancel requested, but the signed attempt executes: the withdrawal completes (member told)",
             ["withdrawal", "cancel", "executed_despite_cancel"])
    deposit(f, "tx-a1", "alice", 25 * YAP)
    f.post("WITHDRAWAL_REQUEST", "withdrawal:w22:request", [("member:alice", -10 * YAP), ("pending_withdrawal:w22", 10 * YAP)])
    f.step("request 10 YAP; attempt signed and broadcast", {"withdrawal": "SENT", "intent": "BROADCAST"})
    f.step("member cancels: CANCEL_REQUESTED / CANCEL_PENDING_PROOF", {"withdrawal": "CANCEL_PENDING_PROOF",
                                                                      "obligation_cancel_state": "CANCEL_REQUESTED"})
    f.chain_out("tx-w22", "hot", "user-wallet", 10 * YAP - MIN_FEE, MIN_FEE)
    f.post("WITHDRAWAL_FINAL", "withdrawal:w22:final", [("pending_withdrawal:w22", -10 * YAP),
                                                       ("chain_reserve", 10 * YAP - MIN_FEE), ("network_fees", MIN_FEE)],
           ingests="tx-w22")
    f.step("the attempt executes: intent FINAL, withdrawal FINAL despite the cancel request (cancel_requested_at kept); "
           "the member is notified", {"withdrawal": "FINAL", "obligation_exec_state": "EXECUTED"})
    out.append(f.done())

    f = Flow("LED-23", "Reserve transfers hot → cold, cold → hot and a cancelled sweep: only fees change the identity; "
             "member liabilities never move", ["reserve_transfer", "internal", "cancel"])
    fund_operator(f, fees=3 * YAP)
    deposit(f, "tx-a1", "alice", 500 * YAP)
    f.step("fee float 3 YAP; Alice 500 YAP in hot")
    ml = f.member_liabilities()
    f.chain_out("tx-sweep", "hot", "cold", 400 * YAP, MIN_FEE + CREATION_FEE)
    f.post("RESERVE_TRANSFER_FEE", "obligation:RESERVE_TRANSFER:sweep-1",
           [("operator_fees", -(MIN_FEE + CREATION_FEE)), ("network_fees", MIN_FEE + CREATION_FEE)], ingests="tx-sweep")
    assert f.member_liabilities() == ml
    f.step("SWEEP_TO_COLD 400 YAP (creates the cold account: surcharge from operator_fees); the 400 YAP stay in R",
           {"intent": "FINAL", "member_liabilities": ml})
    f.chain_out("tx-topup", "cold", "hot", 100 * YAP, MIN_FEE)
    f.post("RESERVE_TRANSFER_FEE", "obligation:RESERVE_TRANSFER:topup-1",
           [("operator_fees", -MIN_FEE), ("network_fees", MIN_FEE)], ingests="tx-topup")
    assert f.member_liabilities() == ml
    f.step("TOP_UP_HOT 100 YAP signed offline with the cold key, imported, executed", {"intent": "FINAL",
                                                                                    "member_liabilities": ml})
    f.step("a second sweep is signed; staff cancels it: CANCEL_REQUESTED; after the proof CANCELLED — no posting at all",
           {"obligation_cancel_state": "CANCELLED", "obligation_exec_state": "PROVEN_NOT_EXECUTED",
            "member_liabilities": ml})
    out.append(f.done())

    f = Flow("LED-24", "Suspense deposit: a return is cancelled (pending proof), then the deposit is attributed",
             ["deposit", "suspense", "return", "cancel"])
    f.chain_in("tx-s4", "hot", 5 * YAP, sender="unknown-wallet")
    f.post("DEPOSIT_SUSPENSE", "deposit:tx-s4", [("chain_reserve", -5 * YAP), ("suspense_deposit", 5 * YAP)], ingests="tx-s4")
    f.step("deposit without a code: suspense", {"deposit": "SUSPENSE"})
    f.step("staff creates a return (4 999 000 + fee 1 000); attempt signed and broadcast; then the member proves "
           "control of the sender address: return CANCEL_REQUESTED, attribution blocked",
           {"obligation_cancel_state": "CANCEL_REQUESTED", "obligation_exec_state": "SIGNED"},
           rejected=[{"kind": "DEPOSIT_CREDIT", "key": "deposit:tx-s4:attribute", "error": "AMBIGUOUS_OBLIGATION"}])
    f.post("DEPOSIT_CREDIT", "deposit:tx-s4:attribute", [("suspense_deposit", -5 * YAP), ("member:bob", 5 * YAP)])
    f.step("proof of non-execution: return CANCELLED; attribution to Bob", {"deposit": "CREDITED",
                                                                           "obligation_cancel_state": "CANCELLED"})
    out.append(f.done())

    f = Flow("LED-25", "Reconciliation outcomes: INCONCLUSIVE with bounds, SURPLUS, SHORTFALL from an unexplained nonce",
             ["reconciliation", "inconclusive", "surplus", "shortfall"])
    fund_operator(f, equity=5 * YAP)
    deposit(f, "tx-a1", "alice", 25 * YAP)
    f.step("equity 5 YAP; Alice 25 YAP")
    f.post("WITHDRAWAL_REQUEST", "withdrawal:w25:request", [("member:alice", -10 * YAP), ("pending_withdrawal:w25", 10 * YAP)])
    f.step("withdrawal 10 YAP to a never-funded address; attempt 1 fee 1 001 000 expired unexecuted (proven), "
           "attempt 2 signed with fee 1 000 after the address appeared", {"withdrawal": "SENT", "intent": "BROADCAST"})
    f.chain_out("tx-w25", "hot", "user-wallet", 10 * YAP - MIN_FEE - CREATION_FEE, MIN_FEE, observed=False)
    f.step("the cut H is above the watcher cursor: nonce(hot) advanced by 1 at our intent's nonce; explained range "
           "[mirror − net − fee, unbounded) -> INCONCLUSIVE (never PASS)", {"cut": "H > cursor"})
    f.observe("tx-w25")
    f.step("the watcher records the block: exact effect known, posting not yet written -> INCONCLUSIVE")
    f.post("WITHDRAWAL_FINAL", "withdrawal:w25:final",
           [("pending_withdrawal:w25", -10 * YAP), ("chain_reserve", 10 * YAP - MIN_FEE - CREATION_FEE),
            ("network_fees", MIN_FEE), ("member:alice", CREATION_FEE)], ingests="tx-w25")
    f.step("WITHDRAWAL_FINAL posted -> PASS", {"withdrawal": "FINAL"})
    f.chain_in("tx-missed", "hot", 2 * YAP, sender="unknown-wallet", recorded=False)
    f.step("an inbound transfer below the cursor the watcher failed to record: on chain above every explanation -> "
           "SURPLUS (alert; counts as no PASS for the escalation)", {"alert": "ReserveSurplus"})
    f.observe("tx-missed")
    f.post("DEPOSIT_SUSPENSE", "deposit:tx-missed", [("chain_reserve", -2 * YAP), ("suspense_deposit", 2 * YAP)],
           ingests="tx-missed")
    f.step("re-scan records it; no code: suspense -> PASS", {"deposit": "SUSPENSE"})
    f.chain_out("tx-drain", "hot", "thief", 3 * YAP, MIN_FEE, foreign=True, observed=False)
    f.step("above the cursor, nonce(hot) advanced at a nonce with no own intent: unexplained outbound -> SHORTFALL "
           "before the watcher even records it; gateway HALTED; withdrawals, settlement and exposure frozen",
           {"withdrawals_frozen": True, "settlement_frozen": True, "exposure_frozen": True, "intent_queue": "HALTED"})
    f.observe("tx-drain")
    f.post("RESERVE_LOSS", "loss:tx-drain", [("operator_equity", -(3 * YAP + MIN_FEE)), ("chain_reserve", 3 * YAP),
                                             ("network_fees", MIN_FEE)], ingests="tx-drain")
    f.step("owner decision: RESERVE_LOSS from operator equity; members untouched -> PASS; freezes lifted manually",
           {"withdrawals_frozen": False, "settlement_frozen": False, "exposure_frozen": False})
    out.append(f.done())

    f = Flow("LED-26", "Grant budget 10 000 YAP, daily cap 20 grants (2 000 YAP/day), per-inviter cap 20",
             ["grant", "caps", "abuse"])
    fund_operator(f, grants=10_000 * YAP, fees=1 * YAP)
    f.step("faucet funds the grant budget with 10 000 YAP (the maximum total grant liability) and the fee float")
    for i in range(1, 21):
        inviter = "i1" if i <= 10 else "i2"
        f.post("GRANT", f"grant:u{i:02d}", [("operator_equity:grant_budget", -100 * YAP), (f"member:u{i:02d}", 100 * YAP)])
    f.step("day 1: 20 invitees of i1 (10) and i2 (10) complete sign-up: 20 GRANTs of 100 YAP (2 000 YAP)",
           {"grants_today": 20, "inviter:i1": 10, "inviter:i2": 10},
           rejected=[{"kind": "GRANT", "key": "grant:u21", "error": "DAILY_CAP"}])
    for i in range(21, 31):
        f.post("GRANT", f"grant:u{i:02d}", [("operator_equity:grant_budget", -100 * YAP), (f"member:u{i:02d}", 100 * YAP)])
    f.step("day 2: u21 (refused yesterday, DAILY_CAP clears) and 9 more invitees of i1: credited; i1 has 20",
           {"grants_today": 10, "inviter:i1": 20, "grant:u21": "CREDITED"},
           rejected=[{"kind": "GRANT", "key": "grant:u31", "error": "INVITER_CAP"}])
    assert f.bal["operator_equity:grant_budget"] == 7_000 * YAP
    out.append(f.done())
    return out


def dump(name: str, obj: dict) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    text = json.dumps(obj, indent=1, ensure_ascii=True) + "\n"
    (OUT / name).write_text(text, encoding="utf-8")
    print(f"wrote {name}: {len(obj['cases'])} cases")


def main() -> None:
    rng = random.Random(20261202)
    pool = hand_pool_cases() + random_pool_cases(rng, 120, cutoff=False, prefix="POOL")
    cut = hand_cutoff_cases() + random_pool_cases(rng, 60, cutoff=True, prefix="CUT")
    chal = hand_challenge_cases() + random_challenge_cases(rng, 150)
    common = {"reference": REFERENCE, "unit": "yip (1 YAP = 1 000 000 yip)",
              "parameters": {"rake_bps": 0, "residual_policy": "largest_remainder", "one_sided": "refund"},
              "generator": "docs/spec/tools/gen_economic_vectors.py"}
    dump("pool-settlement.json", {"schema": "yapbet.vectors.economics.pool-settlement/2", **common, "cases": pool})
    dump("cutoff-settlement.json", {"schema": "yapbet.vectors.economics.pool-settlement/2", **common, "cases": cut})
    dump("challenge-settlement.json",
         {"schema": "yapbet.vectors.economics.challenge-settlement/2", **common, "cases": chal})
    dump("placement-checks.json", {"schema": "yapbet.vectors.economics.placement-checks/2", "unit": common["unit"],
                                   "generator": common["generator"], "cases": placement_cases()})
    dump("ledger-flows.json", {"schema": "yapbet.vectors.economics.ledger-flows/2", "unit": common["unit"],
                               "chain": {"network": "yapchain-testnet-2", "min_fee": MIN_FEE,
                                         "account_creation_fee": CREATION_FEE},
                               "generator": common["generator"], "cases": ledger_flows()})


if __name__ == "__main__":
    main()
