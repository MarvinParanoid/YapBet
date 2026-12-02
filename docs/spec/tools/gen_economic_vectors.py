#!/usr/bin/env python3
"""Generate the M0.5 economic reference vectors from the accepted M0.2 reference.

Run from the repository root:   python3 docs/spec/tools/gen_economic_vectors.py
Outputs (deterministic, byte-identical on every run; standard library only):
    docs/spec/vectors/economics/pool-settlement.json
    docs/spec/vectors/economics/cutoff-settlement.json
    docs/spec/vectors/economics/challenge-settlement.json
    docs/spec/vectors/economics/placement-checks.json

Every settlement is computed twice: by the normative M0.2 reference
(research/economics/yapbet_sim/mechanisms/parimutuel.py and challenge.py) and by an independent
re-implementation in this file written from the rule text in docs/spec/accounting-invariants.md §5–6.
The generator stops if the two disagree. Approved M0.2 defaults: zero rake, largest-remainder residual,
refund when one side is empty. The event-time cutoff (prototype/src/domain/pool.ts settleWithCutoff) is
composed from the reference: the eligible predictions are settled by the reference, late ones refunded.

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
    reason, payouts = reference_pool(eligible, outcome)
    i_reason, i_payouts = independent_pool(eligible, outcome)
    assert (reason, payouts) == (i_reason, i_payouts), (case["id"], reason, payouts, i_reason, i_payouts)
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
        keys = sorted(s, key=lambda m: (-((eligible_total * s[m]) % win_pool), first[m], m))
        # (remainder, first_seq) is unique per member because seq is unique per market:
        assert len({((eligible_total * s[m]) % win_pool, first[m]) for m in s}) == len(s)
        ranking = [{"member": m, "remainder": (eligible_total * s[m]) % win_pool, "first_seq": first[m],
                    "gets_residual_point": i < residual} for i, m in enumerate(keys)]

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
    assert sum(ln["amount"] for ln in lines) == total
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

    # ledger
    postings = []
    for m in members:
        fund = case["funding"][m]
        postings.append({"kind": "ALLOWANCE", "key": f"allowance:c:{m}",
                         "entries": [{"account": "issuance", "amount": -fund},
                                     {"account": f"member:{m}", "amount": fund}]})
    for p in preds:
        postings.append({"kind": "STAKE", "key": f"stake:p{p['seq']}",
                         "entries": [{"account": f"member:{p['member']}", "amount": -p["stake"]},
                                     {"account": "market", "amount": p["stake"]}]})
    settle_posting = None
    if total > 0:
        credits = [{"account": f"member:{ln['member']}", "amount": ln["amount"]} for ln in lines if ln["amount"] > 0]
        settle_posting = {"kind": "SETTLEMENT" if kind == "WINNER" else "REFUND", "key": "settle:mk",
                          "entries": [{"account": "market", "amount": -total}] + credits}
        postings.append(settle_posting)
    balances = {"issuance": 0, "market": 0}
    for m in members:
        balances[f"member:{m}"] = 0
    for po in postings:
        assert sum(e["amount"] for e in po["entries"]) == 0
        for e in po["entries"]:
            balances[e["account"]] += e["amount"]
    assert balances["market"] == 0 and sum(balances.values()) == 0
    assert all(v >= 0 for k, v in balances.items() if k != "issuance")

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
              stake_cap: int | None = 250, spare: dict | None = None) -> dict:
    """preds: (member, side, stake[, t_us]) in acceptance order; seq starts at 1."""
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
    in_policy = stake_cap is not None and all(
        sum(q["stake"] for q in plist if q["member"] == m) <= stake_cap for m in funding)
    case = {
        "id": cid, "title": title, "tags": tags,
        "policy": {"min_stake": 1, "stake_cap": stake_cap} if in_policy else None,
        "funding": funding, "predictions": plist,
        "resolution": {"outcome": outcome, "event_time_us": event_time_us, "void_cause": void_cause},
    }
    case["expected"] = settle_pool_case(case)
    return case


def hand_pool_cases() -> list[dict]:
    T = 10**12
    c = []
    add = c.append
    add(pool_case("POOL-E01", "Empty pool resolved YES", ["empty", "no_stakes"], [], "YES"))
    add(pool_case("POOL-E02", "Empty pool cancelled by creator (M6)", ["empty", "event_void"], [], "CANCELLED",
                  void_cause="CREATOR_CANCELLED"))
    add(pool_case("POOL-E03", "One-sided: only YES stakes, outcome YES", ["one_sided"],
                  [("m1", "YES", 10), ("m2", "YES", 5)], "YES"))
    add(pool_case("POOL-E04", "One-sided: only YES stakes, outcome NO", ["one_sided"],
                  [("m1", "YES", 10), ("m2", "YES", 5)], "NO"))
    add(pool_case("POOL-E05", "Single winner takes the whole pool", ["single_winner"],
                  [("m1", "YES", 10), ("m2", "NO", 20), ("m3", "NO", 30)], "YES"))
    add(pool_case("POOL-E06", "Single winner, several predictions by the winner", ["single_winner", "increments"],
                  [("m1", "NO", 3), ("m2", "YES", 7), ("m1", "NO", 4)], "NO"))
    add(pool_case("POOL-E07", "Residual 1 among three equal winners: earliest first seq gets it",
                  ["residual", "tie_by_seq"],
                  [("m3", "YES", 1), ("m1", "YES", 1), ("m2", "YES", 1), ("m4", "NO", 7)], "YES"))
    add(pool_case("POOL-E08", "Residual 2 among three equal winners", ["residual", "tie_by_seq"],
                  [("m2", "NO", 1), ("m3", "NO", 1), ("m1", "NO", 1), ("m4", "YES", 8)], "NO"))
    add(pool_case("POOL-E09", "Larger remainder beats earlier seq", ["residual", "remainder_order"],
                  [("m1", "YES", 1), ("m2", "YES", 2), ("m3", "NO", 4)], "YES"))
    add(pool_case("POOL-E10", "Tie on remainder decided by first seq, not by later increments",
                  ["residual", "tie_by_seq", "increments"],
                  [("m2", "YES", 1), ("m1", "YES", 1), ("m2", "YES", 3), ("m1", "YES", 3), ("m5", "NO", 3)],
                  "YES"))
    add(pool_case("POOL-E11", "Exact division: residual 0", ["residual_zero"],
                  [("m1", "YES", 10), ("m2", "YES", 30), ("m3", "NO", 40)], "YES"))
    add(pool_case("POOL-E12", "INVALID: every stake refunded, not scored", ["event_void"],
                  [("m1", "YES", 10), ("m2", "NO", 20), ("m1", "YES", 5)], "INVALID"))
    add(pool_case("POOL-E13", "CANCELLED by moderation: refunds", ["event_void"],
                  [("m1", "YES", 10), ("m2", "NO", 20)], "CANCELLED", void_cause="MODERATION_REMOVED"))
    add(pool_case("POOL-E14", "Large values ~10^12: products exceed 2^63", ["big_integers"],
                  [("m1", "YES", T + 1), ("m2", "YES", 3 * T + 7), ("m3", "NO", 2 * T + 3), ("m4", "NO", 999_999_999_989)],
                  "YES", stake_cap=None))
    add(pool_case("POOL-E15", "Large values with many winners and residual", ["big_integers", "residual"],
                  [("m1", "NO", 999_999_999_999), ("m2", "NO", 999_999_999_998), ("m3", "NO", 333_333_333_333),
                   ("m4", "YES", 10**12 + 1)], "NO", stake_cap=None))
    add(pool_case("POOL-E16", "Cap boundary: each member at exactly stake_cap = 250", ["cap_boundary"],
                  [("m1", "YES", 100), ("m2", "NO", 250), ("m1", "YES", 150), ("m3", "NO", 1)], "YES"))
    add(pool_case("POOL-E17", "Minimum stakes of 1 point", ["min_stake"],
                  [("m1", "YES", 1), ("m2", "NO", 1), ("m3", "NO", 1)], "YES"))
    add(pool_case("POOL-E18", "Spare balance stays with the member", ["funding"],
                  [("m1", "YES", 40), ("m2", "NO", 60)], "NO", spare={"m1": 960, "m2": 940}))
    add(pool_case("POOL-E19", "Ten winners, residual 9 (maximum = winners - 1)", ["residual", "residual_max"],
                  [(f"m{i}", "YES", 1) for i in range(1, 11)] + [("m11", "NO", 9)], "YES"))
    return c


def hand_cutoff_cases() -> list[dict]:
    c = []
    add = c.append
    add(pool_case("CUT-E01", "Cutoff removes all opposing stakes: eligible pool one-sided",
                  ["cutoff", "one_sided"],
                  [("m1", "YES", 10, 100), ("m2", "YES", 5, 200), ("m3", "NO", 50, 300)], "YES", event_time_us=250))
    add(pool_case("CUT-E02", "Cutoff removes every prediction: NO_STAKES with late refunds",
                  ["cutoff", "no_stakes"],
                  [("m1", "YES", 10, 300), ("m2", "NO", 20, 400)], "NO", event_time_us=300))
    add(pool_case("CUT-E03", "Boundary: t = event_time is late (exclusive bound)", ["cutoff", "boundary"],
                  [("m1", "YES", 10, 100), ("m2", "NO", 10, 199), ("m3", "YES", 10, 200)], "YES", event_time_us=200))
    add(pool_case("CUT-E04", "Same member before and after the cutoff", ["cutoff", "increments"],
                  [("m1", "YES", 10, 100), ("m2", "NO", 30, 150), ("m1", "YES", 40, 500)], "YES", event_time_us=400))
    add(pool_case("CUT-E05", "Late winner-side stakes do not dilute earlier winners", ["cutoff", "residual"],
                  [("m1", "NO", 1, 10), ("m2", "NO", 1, 20), ("m3", "YES", 5, 30), ("m4", "NO", 100, 40)],
                  "NO", event_time_us=35))
    add(pool_case("CUT-E06", "Event time ignored for an INVALID outcome", ["cutoff", "event_void"],
                  [("m1", "YES", 10, 100), ("m2", "NO", 10, 300)], "INVALID", event_time_us=200))
    add(pool_case("CUT-E07", "Event time before every prediction", ["cutoff"],
                  [("m1", "YES", 10, 100), ("m2", "NO", 10, 200)], "YES", event_time_us=1))
    add(pool_case("CUT-E08", "Cutoff removes all winning-side stakes: NO_WINNING_STAKE", ["cutoff", "one_sided"],
                  [("m1", "NO", 7, 100), ("m2", "YES", 9, 200)], "YES", event_time_us=150))
    return c


def random_pool_cases(rng: random.Random, n: int, cutoff: bool, prefix: str) -> list[dict]:
    out = []
    amounts = [1, 2, 3, 7, 10, 25, 33, 50, 99, 100, 250]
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
            amt = rng.choice(amounts)
            if totals[m] + amt > 250:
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
                   stake_cap: int | None = 250) -> dict:
    ch = TwoPersonChallenge("p", "o", SIDE_INDEX[side], a, c, accept_deadline=1.0, close_time=2.0)
    postings = [
        {"kind": "ALLOWANCE", "key": "allowance:c:p",
         "entries": [{"account": "issuance", "amount": -a}, {"account": "member:p", "amount": a}]},
        {"kind": "ALLOWANCE", "key": "allowance:c:o",
         "entries": [{"account": "issuance", "amount": -c}, {"account": "member:o", "amount": c}]},
        {"kind": "CHALLENGE_LOCK", "key": "challenge:ch:lock",
         "entries": [{"account": "member:p", "amount": -a}, {"account": "challenge", "amount": a}]},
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
            assert (r == "TOO_SMALL") == (a_ind < 1)
            step_results.append({"op": op, "amount": st["amount"], "result": r})
            if r == "OK":
                F, A = st["amount"], ch.at_risk
                assert A == a_ind
                status = "ACCEPTED"
                postings.append({"kind": "CHALLENGE_ACCEPT", "key": "challenge:ch:accept",
                                 "entries": [{"account": "member:o", "amount": -F}, {"account": "challenge", "amount": F}]})
                if a - A > 0:
                    postings.append({"kind": "CHALLENGE_RELEASE", "key": "challenge:ch:release",
                                     "entries": [{"account": "challenge", "amount": -(a - A)},
                                                 {"account": "member:p", "amount": a - A}]})
        elif op in ("DECLINE", "WITHDRAW", "EXPIRE"):
            r = {"DECLINE": lambda: ch.decline("o", 0.5), "WITHDRAW": lambda: ch.withdraw("p", 0.5),
                 "EXPIRE": lambda: ch.expire(1.0)}[op]()
            assert r == "OK"
            step_results.append({"op": op, "result": r})
            status = {"DECLINE": "DECLINED", "WITHDRAW": "WITHDRAWN", "EXPIRE": "EXPIRED"}[op]
            postings.append({"kind": "CHALLENGE_RELEASE", "key": "challenge:ch:release",
                             "entries": [{"account": "challenge", "amount": -a}, {"account": "member:p", "amount": a}]})
            final = dict(ch.final)
        elif op == "CANCEL_CONSENT":
            r = ch.mutual_cancel(st["by"], 1.5)
            step_results.append({"op": op, "by": st["by"], "result": r})
            if ch.state == "VOID_MUTUAL":
                status = "CANCELLED_MUTUAL"
                postings.append({"kind": "REFUND", "key": "challenge:ch:settle",
                                 "entries": [{"account": "challenge", "amount": -(A + F)},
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
                    entries = [{"account": "challenge", "amount": -a}, {"account": "member:p", "amount": a}]
                    total = a
                else:
                    lines = [{"member": "p", "matched_stake": A, "amount": A},
                             {"member": "o", "matched_stake": F, "amount": F}]
                    entries = [{"account": "challenge", "amount": -(A + F)}, {"account": "member:p", "amount": A},
                               {"account": "member:o", "amount": F}]
                    total = A + F
                pk = "REFUND"
            else:
                kind, reason = "WINNER", "WINNER"
                winner = "p" if outcome == side else "o"
                lines = [{"member": "p", "matched_stake": A, "amount": A + F if winner == "p" else 0},
                         {"member": "o", "matched_stake": F, "amount": A + F if winner == "o" else 0}]
                entries = [{"account": "challenge", "amount": -(A + F)},
                           {"account": f"member:{winner}", "amount": A + F}]
                total = A + F
                pk = "SETTLEMENT"
            settlement = {"settlement_kind": kind, "settlement_reason": reason, "outcome": outcome,
                          "void_cause": vc if outcome == "CANCELLED" else None, "scored": False,
                          "total": total, "residual": 0, "posting_kind": pk, "lines": lines}
            postings.append({"kind": pk, "key": "challenge:ch:settle", "entries": entries})
        else:
            raise ValueError(op)

    balances = {"issuance": 0, "challenge": 0, "member:p": 0, "member:o": 0}
    for po in postings:
        assert sum(e["amount"] for e in po["entries"]) == 0
        for e in po["entries"]:
            balances[e["account"]] += e["amount"]
    terminal = status in ("SETTLED", "DECLINED", "WITHDRAWN", "EXPIRED", "CANCELLED_MUTUAL")
    if terminal:
        assert balances["challenge"] == 0
        # reference cross-check: everything the reference returned to each party, including releases
        got = {"p": balances["member:p"], "o": balances["member:o"] - c}
        got = {"p": got["p"], "o": got["o"] + (F or 0)} if status in ("SETTLED", "CANCELLED_MUTUAL") else got
        ref = {"p": final.get("p", 0), "o": final.get("o", 0)}
        assert got == ref, (cid, got, ref, status)
    assert all(v >= 0 for k, v in balances.items() if k != "issuance")
    in_policy = stake_cap is not None and a <= stake_cap and c <= stake_cap
    return {
        "id": cid, "title": title, "tags": tags,
        "policy": {"min_stake": 1, "stake_cap": stake_cap} if in_policy else None,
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
                       "YES", 100, 60, [{"op": "ACCEPT", "amount": 60}, {"op": "RESOLVE", "outcome": "YES"}]))
    add(challenge_case("CH-E02", "Partial acceptance, opponent wins", ["partial"],
                       "YES", 100, 60, [{"op": "ACCEPT", "amount": 25}, {"op": "RESOLVE", "outcome": "NO"}]))
    add(challenge_case("CH-E03", "A < 1 rejected TOO_SMALL, then expiry releases a", ["too_small"],
                       "NO", 1, 7, [{"op": "ACCEPT", "amount": 3}, {"op": "EXPIRE"}]))
    add(challenge_case("CH-E04", "Smallest acceptance with A = 1", ["too_small_boundary"],
                       "NO", 1, 7, [{"op": "ACCEPT", "amount": 7}, {"op": "RESOLVE", "outcome": "NO"}]))
    add(challenge_case("CH-E05", "Decline releases a", ["decline"], "YES", 40, 10, [{"op": "DECLINE"}]))
    add(challenge_case("CH-E06", "Withdraw releases a", ["withdraw"], "NO", 40, 10, [{"op": "WITHDRAW"}]))
    add(challenge_case("CH-E07", "Expiry releases a", ["expire"], "YES", 40, 10, [{"op": "EXPIRE"}]))
    add(challenge_case("CH-E08", "Mutual cancel refunds A and F; a - A released at acceptance", ["mutual_cancel"],
                       "YES", 10, 7, [{"op": "ACCEPT", "amount": 4}, {"op": "CANCEL_CONSENT", "by": "o"},
                                      {"op": "CANCEL_CONSENT", "by": "p"}]))
    add(challenge_case("CH-E09", "INVALID after acceptance: event void", ["event_void"],
                       "NO", 250, 100, [{"op": "ACCEPT", "amount": 99}, {"op": "RESOLVE", "outcome": "INVALID"}]))
    add(challenge_case("CH-E10", "No agreement on a decider: CANCELLED (CHALLENGE_NO_AGREEMENT)", ["event_void"],
                       "YES", 30, 30, [{"op": "ACCEPT", "amount": 30},
                                       {"op": "RESOLVE", "outcome": "CANCELLED", "void_cause": "CHALLENGE_NO_AGREEMENT"}]))
    add(challenge_case("CH-E11", "No proposal 14 days after close (H9)", ["event_void"],
                       "YES", 30, 20, [{"op": "ACCEPT", "amount": 10}, {"op": "NO_PROPOSAL_TIMEOUT"}]))
    add(challenge_case("CH-E12", "Moderation removal while OPEN releases a", ["moderation", "event_void"],
                       "NO", 77, 5, [{"op": "MODERATION_REMOVE"}]))
    add(challenge_case("CH-E13", "Cap boundary: a = c = stake_cap = 250, F = c", ["cap_boundary"],
                       "YES", 250, 250, [{"op": "ACCEPT", "amount": 250}, {"op": "RESOLVE", "outcome": "NO"}]))
    add(challenge_case("CH-E14", "Large values ~10^12: a*F exceeds 2^63", ["big_integers"],
                       "NO", 3 * T + 1, 7 * T + 3, [{"op": "ACCEPT", "amount": 5 * T + 11},
                                                    {"op": "RESOLVE", "outcome": "NO"}], stake_cap=None))
    add(challenge_case("CH-E15", "One consent only, then close and settle", ["mutual_cancel_lapsed"],
                       "NO", 9, 4, [{"op": "ACCEPT", "amount": 2}, {"op": "CANCEL_CONSENT", "by": "p"},
                                    {"op": "RESOLVE", "outcome": "YES"}]))
    add(challenge_case("CH-E16", "Moderation removal after acceptance", ["moderation", "event_void"],
                       "YES", 50, 200, [{"op": "ACCEPT", "amount": 199}, {"op": "MODERATION_REMOVE"}]))
    return c


def random_challenge_cases(rng: random.Random, n: int) -> list[dict]:
    out = []
    for i in range(n):
        a = rng.choice([1, 3, 10, 40, 100, 250])
        c = rng.choice([1, 2, 7, 10, 60, 100, 250])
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
                   min_stake: int = 1, stake_cap: int = 250) -> dict:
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
        placement_case("PLC-01", "Cap reached exactly, next point rejected", {"m1": 1000},
                       [("m1", "YES", 200, 1), ("m1", "YES", 50, 2), ("m1", "YES", 1, 3)]),
        placement_case("PLC-02", "Balance exhausted exactly, next point rejected", {"m1": 30},
                       [("m1", "NO", 30, 1), ("m1", "NO", 1, 2)]),
        placement_case("PLC-03", "Other side rejected; same side accepted", {"m1": 100},
                       [("m1", "YES", 5, 1), ("m1", "NO", 5, 2), ("m1", "YES", 5, 3)]),
        placement_case("PLC-04", "Close boundary is exclusive (t = close_at rejected)", {"m1": 100, "m2": 100},
                       [("m1", "YES", 5, 999), ("m2", "NO", 5, 1000)]),
        placement_case("PLC-05", "Below min_stake rejected", {"m1": 100},
                       [("m1", "YES", 4, 1), ("m1", "YES", 5, 2)], min_stake=5),
        placement_case("PLC-06", "Rejected attempt consumes no seq", {"m1": 10, "m2": 10},
                       [("m1", "YES", 11, 1), ("m2", "NO", 10, 2), ("m1", "YES", 10, 3)]),
        placement_case("PLC-07", "Cap takes precedence over balance in the check order", {"m1": 5},
                       [("m1", "YES", 251, 1)]),
    ]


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
    common = {"reference": REFERENCE, "parameters": {"rake_bps": 0, "residual_policy": "largest_remainder",
                                                     "one_sided": "refund"},
              "generator": "docs/spec/tools/gen_economic_vectors.py"}
    dump("pool-settlement.json", {"schema": "yapbet.vectors.economics.pool-settlement/1", **common, "cases": pool})
    dump("cutoff-settlement.json", {"schema": "yapbet.vectors.economics.pool-settlement/1", **common, "cases": cut})
    dump("challenge-settlement.json",
         {"schema": "yapbet.vectors.economics.challenge-settlement/1", **common, "cases": chal})
    dump("placement-checks.json", {"schema": "yapbet.vectors.economics.placement-checks/1",
                                   "generator": common["generator"], "cases": placement_cases()})


if __name__ == "__main__":
    main()
