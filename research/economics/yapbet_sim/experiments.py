"""Reproducible M0.2 experiments.

    python -m yapbet_sim.experiments                 # all experiments, full size  (results/ + out/)
    python -m yapbet_sim.experiments --quick         # small smoke run, writes to out/quick only
    python -m yapbet_sim.experiments --only E1,E10

Compact aggregates are written to results/<id>.json and results/summary.md (tracked). Per-market raw
records go to out/<id>.jsonl (git-ignored). Root seed: 20261201. Every stream is derived from
(seed, labels) so experiments are independent of each other and of execution order.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import platform
import sys
import time
from .chain import TESTNET2, required_fee
from .mechanisms.lmsr import LMSRMarket
from .mechanisms.parimutuel import ParimutuelMarket
from .mechanisms.wagering import to_bps, wswm_payouts
from .model import DEFAULT_MIX, YAP, PopulationConfig
from .reputation import sample_size_curve, seasons
from .rng import rng_for
from .runner import MECHANISMS, MarketConfig, MechParams, run_market
from .integration import ARCHS, market_cost, onboarding_cost
from .settlement import run_payout_scenario, run_queue_scenario

ROOT_SEED = 20261201
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ONE_SHOT = {"parimutuel", "parimutuel_sealed", "fixed_odds", "wswm", "scoring"}


# ---------------------------------------------------------------------------------------------- helpers
def mean(v):
    v = list(v)
    return sum(v) / len(v) if v else float("nan")


def ci95(v):
    v = list(v)
    if len(v) < 2:
        return 0.0
    m = mean(v)
    return 1.96 * math.sqrt(sum((x - m) ** 2 for x in v) / (len(v) - 1) / len(v))


def r(x, nd=4):
    return None if x is None or (isinstance(x, float) and math.isnan(x)) else round(x, nd)


def pop_for(mech: str, **kw) -> PopulationConfig:
    p = PopulationConfig(**kw)
    if "actions_per_agent" not in kw:
        p.actions_per_agent = 1 if mech in ONE_SHOT else 3
    return p


def run_cell(cfg: MarketConfig, n_markets: int, seed: int, raw: list | None = None) -> list[dict]:
    out = []
    for i in range(n_markets):
        rec = run_market(cfg, seed, i)
        out.append(rec)
        if raw is not None:
            raw.append({k: v for k, v in rec.items() if k != "scores"})
    return out


def summarise(recs: list[dict]) -> dict:
    n_part = recs[0]["n"]
    vol = sum(x["volume"] for x in recs)
    per_kind: dict[str, list[float]] = {}
    for x in recs:
        for k, p in x["profit_by_kind"].items():
            c = x["count_by_kind"][k]
            if c:
                per_kind.setdefault(k, []).append(p / c / YAP)
    filled = sum(x["extra"].get("filled", 0) for x in recs)
    ordered = sum(x["extra"].get("ordered", 0) for x in recs)
    return {
        "markets": len(recs),
        "defined_rate": r(mean(x["defined"] for x in recs)),
        "void_rate": r(mean(bool(x["extra"].get("void")) for x in recs)),
        "brier": r(mean(x["brier"] for x in recs)),
        "brier_ci95": r(ci95(x["brier"] for x in recs)),
        "brier_prior": r(mean(x["brier_prior"] for x in recs)),
        "brier_full_info": r(mean(x["brier_full"] for x in recs)),
        "logscore": r(mean(x["logscore"] for x in recs)),
        "actions_per_participant": r(mean(x["actions"] / max(1, n_part) for x in recs)),
        "volume_yap_per_market": r(vol / len(recs) / YAP, 2),
        "operator_pnl_yap_mean": r(mean(x["operator_pnl"] / YAP for x in recs), 3),
        "operator_pnl_yap_min": r(min(x["operator_pnl"] / YAP for x in recs), 3),
        "operator_collateral_yap_max": r(max(x["operator_collateral"] / YAP for x in recs), 3),
        "gini_gains": r(mean(x["gini_gains"] for x in recs)),
        "top1_gain_share": r(mean(x["top1_gain_share"] for x in recs)),
        "profit_per_agent_yap": {k: r(mean(v), 3) for k, v in sorted(per_kind.items())},
        "tx_I1_per_market": r(mean(x["tx_I1"] for x in recs), 2),
        "fees_I1_bps_of_volume": r(10_000 * sum(x["fees_I1"] for x in recs) / vol, 3) if vol else None,
        "fees_I2_yap_per_market": r(recs[0]["fees_I2"] / YAP, 6),
        "clob_fill_rate": r(filled / ordered) if ordered else None,
    }


# ------------------------------------------------------------------------------------------ experiments
def e1_group_size(q, raw):
    sizes = (2, 5, 10, 30, 100, 1000)
    res = {}
    for mech in MECHANISMS:
        for n in sizes:
            nm = (300 if n <= 30 else 100 if n == 100 else 20) if not q else (6 if n <= 30 else 2)
            cfg = MarketConfig(mechanism=mech, pop=pop_for(mech, n=n))
            res[f"{mech}/n={n}"] = summarise(run_cell(cfg, nm, ROOT_SEED, raw))
    return res


def e1b_equal_opportunity(q, raw):
    """Control for E1: same number of actions for every mechanism. One-shot pools keep one stake (the
    first action); scoring/WSWM reports can be revised (last report counts, wager fixed)."""
    res = {}
    nm = 300 if not q else 6
    for n in (10, 30):
        for acts in (1, 3):
            for mech in ("parimutuel", "parimutuel_sealed", "lmsr", "cpmm", "clob", "wswm", "scoring"):
                cfg = MarketConfig(mechanism=mech, pop=pop_for(mech, n=n, actions_per_agent=acts))
                s = summarise(run_cell(cfg, nm, ROOT_SEED, raw))
                res[f"{mech}/n={n}/actions={acts}"] = {k: s[k] for k in (
                    "brier", "brier_ci95", "brier_prior", "brier_full_info", "actions_per_participant",
                    "operator_pnl_yap_mean", "void_rate")}
    return res


def e2_calibration(q, raw):
    res = {}
    nm = 2000 if not q else 40
    for mech in ("parimutuel", "parimutuel_sealed", "lmsr", "cpmm", "clob", "wswm", "scoring", "fixed_odds"):
        recs = run_cell(MarketConfig(mechanism=mech, pop=pop_for(mech, n=10)), nm, ROOT_SEED + 2, raw)
        bins = [[0, 0.0, 0] for _ in range(10)]
        for x in recs:
            p = x["forecast"][1]
            b = min(9, int(p * 10))
            bins[b][0] += 1
            bins[b][1] += p
            bins[b][2] += x["outcome"] == 1
        n = len(recs)
        base = mean(x["outcome"] == 1 for x in recs)
        rel = sum(c * (s / c - o / c) ** 2 for c, s, o in bins if c) / n
        resn = sum(c * (o / c - base) ** 2 for c, s, o in bins if c) / n
        res[mech] = {
            "markets": n,
            "brier": r(mean(x["brier"] for x in recs)),
            "murphy_reliability": r(rel, 5), "murphy_resolution": r(resn, 5),
            "murphy_uncertainty": r(base * (1 - base), 5),
            "bins": [{"bin": f"{i/10:.1f}-{(i+1)/10:.1f}", "n": c, "mean_forecast": r(s / c) if c else None,
                      "observed": r(o / c) if c else None} for i, (c, s, o) in enumerate(bins)],
        }
    return res


def e3_bankrolls(q, raw):
    res = {}
    nm = 600 if not q else 10
    variants = {
        "equal": dict(),
        "pareto": dict(unequal_bankrolls=True),
        "whale": dict(mix={**DEFAULT_MIX, "whale": 0.10, "informed": 0.20}),
    }
    for mech in ("parimutuel", "lmsr", "cpmm", "wswm"):
        for name, kw in variants.items():
            recs = run_cell(MarketConfig(mechanism=mech, pop=pop_for(mech, n=10, **kw)), nm, ROOT_SEED + 3, raw)
            s = summarise(recs)
            # share of each market's volume contributed by the top-bankroll agent class
            res[f"{mech}/{name}"] = s
    return res


def e4_late(q, raw):
    res = {}
    nm = 1500 if not q else 10
    mix = {"informed": 0.4, "late": 0.2, "random": 0.2, "crowd": 0.2}
    for mech in ("parimutuel", "parimutuel_sealed", "lmsr", "cpmm", "wswm"):
        for lw in (0.02, 0.10, 0.30):
            cfg = MarketConfig(mechanism=mech, pop=pop_for(mech, n=10, mix=mix, late_window=lw))
            s = summarise(run_cell(cfg, nm, ROOT_SEED + 4, raw))
            res[f"{mech}/late_window={lw}"] = {"brier": s["brier"], "profit_per_agent_yap": s["profit_per_agent_yap"]}
    return res


def e5_parameters(q, raw):
    res = {}
    nm = 400 if not q else 6
    for b in (1, 5, 20, 50, 200, 1000):
        cfg = MarketConfig(mechanism="lmsr", pop=pop_for("lmsr", n=10), mp=MechParams(lmsr_b_yap=b))
        res[f"lmsr/b={b}YAP"] = summarise(run_cell(cfg, nm, ROOT_SEED + 5, raw))
    for f in (1, 5, 20, 50, 200, 1000):
        cfg = MarketConfig(mechanism="cpmm", pop=pop_for("cpmm", n=10), mp=MechParams(cpmm_funding_yap=f))
        res[f"cpmm/funding={f}YAP"] = summarise(run_cell(cfg, nm, ROOT_SEED + 5, raw))
    for rk in (0, 200, 500, 1000):
        cfg = MarketConfig(mechanism="parimutuel", pop=pop_for("parimutuel", n=10), mp=MechParams(rake_bps=rk))
        res[f"parimutuel/rake={rk}bps"] = summarise(run_cell(cfg, nm, ROOT_SEED + 5, raw))
    for cap in (None, 50, 10):
        cfg = MarketConfig(mechanism="fixed_odds", pop=pop_for("fixed_odds", n=10),
                           mp=MechParams(odds_liability_cap_yap=cap))
        res[f"fixed_odds/cap={cap}"] = summarise(run_cell(cfg, nm, ROOT_SEED + 5, raw))
    for sp in (0.0, 0.02, 0.05, 0.10):
        cfg = MarketConfig(mechanism="clob", pop=pop_for("clob", n=10), mp=MechParams(clob_spread=sp))
        res[f"clob/half_spread={sp}"] = summarise(run_cell(cfg, nm, ROOT_SEED + 5, raw))
    return res


def e6_manipulation(q, raw):
    res = {}
    nm = 600 if not q else 8
    mix = {"informed": 0.4, "crowd": 0.3, "random": 0.3}
    for n in (10, 30):
        for ring in (0, 2, 4):
            for mech in ("parimutuel", "parimutuel_sealed", "lmsr", "cpmm", "wswm", "scoring"):
                cfg = MarketConfig(mechanism=mech, pop=pop_for(mech, n=n, mix=mix, coordinated_size=ring))
                s = summarise(run_cell(cfg, nm, ROOT_SEED + 6, raw))
                res[f"{mech}/n={n}/ring={ring}"] = {
                    "brier": s["brier"], "brier_ci95": s["brier_ci95"],
                    "profit_per_agent_yap": s["profit_per_agent_yap"],
                }
    return res


def e7_multi_outcome(q, raw):
    res = {}
    nm = 600 if not q else 8
    for k in (2, 3, 5):
        for n in (5, 10, 30):
            for mech in ("parimutuel", "lmsr", "cpmm", "wswm"):
                cfg = MarketConfig(mechanism=mech, k=k, pop=pop_for(mech, n=n))
                recs = run_cell(cfg, nm, ROOT_SEED + 7, raw)
                s = summarise(recs)
                reasons = {}
                for x in recs:
                    rs = x["extra"].get("reason")
                    if rs:
                        reasons[rs] = reasons.get(rs, 0) + 1
                res[f"{mech}/K={k}/n={n}"] = {
                    "brier": s["brier"], "brier_prior": s["brier_prior"], "void_rate": s["void_rate"],
                    "settlement_reasons": reasons, "operator_pnl_yap_min": s["operator_pnl_yap_min"],
                    "operator_collateral_yap_max": s["operator_collateral_yap_max"],
                }
    return res


def e8_participation(q, raw):
    res = {}
    nm = 600 if not q else 8
    for n in (5, 10, 30):
        for part in (0.2, 0.5, 1.0):
            for mech in ("parimutuel", "lmsr", "cpmm", "clob", "wswm"):
                cfg = MarketConfig(mechanism=mech, pop=pop_for(mech, n=n, participation=part))
                s = summarise(run_cell(cfg, nm, ROOT_SEED + 8, raw))
                res[f"{mech}/n={n}/participation={part}"] = {
                    k: s[k] for k in ("defined_rate", "void_rate", "brier", "clob_fill_rate",
                                      "actions_per_participant", "operator_pnl_yap_mean")}
    return res


def e9_fees(q, raw):
    """Analytic fee model (confirmed testnet-2 constants) for the two integration options."""
    f, c = TESTNET2.min_fee, TESTNET2.account_creation_fee
    rows = {}
    for stake_yap in (0.01, 0.1, 1, 10, 100):
        stake = int(stake_yap * YAP)
        rows[f"I1/stake={stake_yap}YAP"] = {
            "user_fee_per_prediction_yip": f,
            "fee_bps_of_stake": r(10_000 * f / stake, 3),
            "operator_fee_per_payout_yip": f,
            "first_payout_to_new_address_yip": f + c,
        }
    rows["I2/per_market"] = {"anchoring_txs": 2, "yip": 2 * (f + 1),
                             "note": "Burn{amount=1} carries a memo commitment; self-transfer is invalid (S8)"}
    rows["I2/per_user_lifetime"] = {"deposit_tx_user_pays_yip": f, "withdrawal_tx_operator_pays_yip": f,
                                    "withdrawal_to_new_address_yip": f + c}
    return rows


def e10_settlement(q, raw):
    res = {}
    seeds = 200 if not q else 5
    # The naive outbox is a counterexample: 50 runs with a 10-hour horizon suffice to show its failures
    # (deadlocked runs otherwise burn the whole 50-hour horizon).
    naive_seeds = 50 if not q else 3
    grid = [("clean", 0, 0, 0, 0), ("drops", 0.2, 0, 0, 0), ("short_delays<=5min", 0, 300_000, 0, 0),
            ("delays<=15min", 0, 900_000, 0, 0),
            ("crashes+restarts", 0.1, 300_000, 0.2, 0.1), ("hostile", 0.4, 1_800_000, 0.3, 0.2)]
    for naive in (False, True):
        for name, d, dl, cr, rs in grid:
            ns = naive_seeds if naive else seeds
            rows = [run_payout_scenario(s, 30, d, dl, cr, rs, naive=naive, ticks=600 if naive else 3000)
                    for s in range(ns)]
            res[f"{'naive' if naive else 'nonce_bound'}/{name}"] = {
                "runs": ns, "horizon_hours": 10 if naive else 50,
                "runs_all_exactly_once": sum(x["paid_once"] == 30 for x in rows),
                "runs_with_double_payment": sum(x["paid_twice_or_more"] > 0 for x in rows),
                "runs_with_unpaid": sum(x["unpaid"] > 0 for x in rows),
                "overpaid_yap_total": r(sum(x["overpaid_yip"] for x in rows) / YAP, 3),
                "mean_signatures_per_payout": r(mean(x["attempts"] / 30 for x in rows), 3),
                "mean_minutes_to_finish": r(mean(x["minutes"] for x in rows), 1),
                "conserved_all": all(x["conserved"] for x in rows),
            }
    ins = [run_payout_scenario(s, 30, 0, 0, 0, 0, reserve=200 * YAP) for s in range(seeds)]
    res["nonce_bound/insolvent_reserve"] = {
        "runs": seeds, "runs_with_double_payment": sum(x["paid_twice_or_more"] > 0 for x in ins),
        "mean_unpaid": r(mean(x["unpaid"] for x in ins), 2),
        "note": "queue stalls at the first unaffordable payout (nonces are sequential); no overpayment",
    }
    return res


def e11_rounding(q, raw):
    rng = rng_for(ROOT_SEED, "rounding")
    n = 20_000 if not q else 200
    out = {}
    for label, lo, hi in (("tiny_stakes_1-100yip", 1, 100), ("realistic_0.1-50YAP", YAP // 10, 50 * YAP)):
        resid, pos, maxr, winners = [], 0, 0, []
        for _ in range(n):
            k = rng.randint(2, 5)
            m = ParimutuelMarket(k, residual_policy="operator")
            for i in range(rng.randint(2, 30)):
                m.place(f"p{i}", rng.randrange(k), rng.randint(lo, hi), 0.5)
            st = m.settle(rng.randrange(k))
            if st.reason == "WINNER":
                resid.append(st.residual_to_operator)
                winners.append(len(st.payouts))
                pos += st.residual_to_operator > 0
                maxr = max(maxr, st.residual_to_operator)
        out[f"parimutuel/{label}"] = {"settlements": len(resid), "mean_residual_yip": r(mean(resid), 3),
                                      "max_residual_yip": maxr, "share_with_residual": r(pos / len(resid)),
                                      "mean_winners": r(mean(winners), 2)}
    wres = []
    for _ in range(n // 4):
        k = rng.randint(2, 4)
        reps = [(f"a{i}", rng.randint(YAP // 10, 50 * YAP), to_bps([rng.random() for _ in range(k)]))
                for i in range(rng.randint(2, 30))]
        w = rng.randrange(k)
        from fractions import Fraction  # local: exact reference for residual measurement
        from .mechanisms.wagering import quad_score
        M = sum(x[1] for x in reps)
        sc = [quad_score(p, w) for _, _, p in reps]
        avg = sum(Fraction(m) * s for (_, m, _), s in zip(reps, sc)) / M
        exact_floor = sum(math.floor(Fraction(m) * (1 + s - avg)) for (_, m, _), s in zip(reps, sc))
        assert sum(wswm_payouts(reps, w).values()) == M
        wres.append(M - exact_floor)
    out["wswm/realistic"] = {"settlements": len(wres), "mean_residual_before_distribution_yip": r(mean(wres), 3),
                             "max_residual_yip": max(wres)}
    gains = []
    for i in range(n // 20):
        m = LMSRMarket(2, b=50 * YAP)
        for _ in range(10):
            j = rng.randrange(2)
            m.buy("t", j, m.shares_for_budget(j, rng.randint(1, 20) * YAP), 0.5)
        exact = m.cash_in   # rounding gain = sum(ceil) - exact cost difference, measured vs fresh exact cost
        from .mechanisms.lmsr import cost
        gains.append(exact - float(cost(m.q, m.b) - cost([0, 0], m.b)))
    out["lmsr/ceil_rounding_gain_to_maker"] = {"markets": len(gains), "mean_yip": r(mean(gains), 3),
                                               "max_yip": r(max(gains), 3)}
    return out


def e12_reputation(q, raw):
    return {"seasons_n30_m40": seasons(ROOT_SEED, 300 if not q else 3),
            "p_better_brier_vis0.5_vs_vis0.1_by_questions":
                sample_size_curve(ROOT_SEED, trials=600 if not q else 10)}


def e13_cancellation(q, raw):
    """Refund obligations when a tradable market is cancelled after trading (N/A resolution)."""
    nm = 400 if not q else 6
    out = {}
    for mech in ("lmsr", "cpmm"):
        clawbacks, negs = [], []
        for i in range(nm):
            from .runner import make_adapter
            from .model import make_event, make_population
            cfg = MarketConfig(mechanism=mech, pop=pop_for(mech, n=10))
            ev = make_event(rng_for(ROOT_SEED + 13, "ev", i), 2)
            agents = make_population(rng_for(ROOT_SEED + 13, "pop", i), ev, cfg.pop)
            ad = make_adapter(mech, ev, cfg.mp)
            arng = rng_for(ROOT_SEED + 13, "act", i)
            for t, aid in sorted((t, a.aid) for a in agents for t in a.action_times):
                a = next(x for x in agents if x.aid == aid)
                ad.act(a, a.belief(ev, t), t, arng)
            net = {a.aid: ad.spent.get(a.aid, 0) - ad.received.get(a.aid, 0) for a in agents}
            negs.append(sum(1 for v in net.values() if v < 0))
            clawbacks.append(sum(-v for v in net.values() if v < 0) / YAP)
        out[mech] = {"markets": nm, "mean_traders_with_negative_net_cash": r(mean(negs), 3),
                     "share_markets_needing_clawback": r(mean(x > 0 for x in clawbacks), 4),
                     "mean_clawback_yap": r(mean(clawbacks), 3)}
    out["parimutuel"] = {"note": "refund = each stake; no position can be sold, so net cash >= 0 always"}
    return out


THIN_MECHS = ("parimutuel", "parimutuel_sealed", "challenge", "wswm", "scoring", "parimutuel_seeded")


def thin_summary(recs: list[dict]) -> dict:
    s = summarise(recs)
    act = [x for x in recs if x["active"] > 0]
    return {
        "markets": len(recs),
        "share_with_any_participant": r(len(act) / len(recs)),
        # among markets with at least one participant:
        "share_transfer_between_people": r(mean(x["n_nonzero_profit"] >= 2 for x in act)) if act else None,
        "share_void": r(mean(bool(x["extra"].get("void")) for x in act)) if act else None,
        "share_forecast_defined": r(mean(x["defined"] for x in act)) if act else None,
        # a scored probability exists whenever someone predicted (recommended design: probability required)
        "share_score_record": r(mean(x["any_report"] for x in act)) if act else None,
        "brier": s["brier"], "brier_prior": s["brier_prior"],
        "operator_pnl_yap_mean": s["operator_pnl_yap_mean"], "operator_pnl_yap_min": s["operator_pnl_yap_min"],
        "operator_collateral_yap_max": s["operator_collateral_yap_max"],
        "user_volume_yap": s["volume_yap_per_market"],
        "profit_per_agent_yap": s["profit_per_agent_yap"],
    }


def e14_two_person(q, raw):
    """Two-person disagreements and challenges: every pair acts once."""
    res = {}
    nm = 1000 if not q else 10
    pairs = {"informed+informed": {"informed": 1.0}, "informed+overconfident": {"informed": .5, "overconfident": .5},
             "informed+random": {"informed": .5, "random": .5}, "informed+crowd": {"informed": .5, "crowd": .5}}
    for pname, mix in pairs.items():
        for mech in THIN_MECHS + ("lmsr", "cpmm"):
            mp = MechParams(lmsr_b_yap=5, cpmm_funding_yap=5)
            cfg = MarketConfig(mechanism=mech, pop=pop_for(mech, n=2, mix=mix, actions_per_agent=1), mp=mp)
            res[f"{pname}/{mech}"] = thin_summary(run_cell(cfg, nm, ROOT_SEED + 14, raw))
    return res


def e15_low_participation(q, raw):
    """No opposing positions and low participation: what does each mechanism still deliver?"""
    res = {}
    nm = 600 if not q else 8
    for n in (2, 3, 5, 10):
        for part in (0.3, 0.6, 1.0):
            for mech in THIN_MECHS:
                cfg = MarketConfig(mechanism=mech, pop=pop_for(mech, n=n, participation=part))
                res[f"{mech}/n={n}/participation={part}"] = {
                    k: v for k, v in thin_summary(run_cell(cfg, nm, ROOT_SEED + 15, raw)).items()
                    if k != "profit_per_agent_yap"}
    return res


def e16_thin_capital(q, raw):
    """Capital and losses of user-funded vs operator-funded liquidity at n = 2..10."""
    res = {}
    nm = 600 if not q else 8
    variants = [("parimutuel", "user", MechParams()), ("challenge", "user", MechParams()),
                ("wswm", "user", MechParams()),
                ("parimutuel_seeded", "operator seed 0.5 YAP/outcome", MechParams(seed_yap_per_outcome=0.5)),
                ("parimutuel_seeded", "operator seed 2 YAP/outcome", MechParams(seed_yap_per_outcome=2)),
                ("lmsr", "operator b=5 YAP", MechParams(lmsr_b_yap=5)),
                ("lmsr", "operator b=20 YAP", MechParams(lmsr_b_yap=20)),
                ("cpmm", "operator F=5 YAP", MechParams(cpmm_funding_yap=5)),
                ("cpmm", "operator F=20 YAP", MechParams(cpmm_funding_yap=20))]
    for n in (2, 3, 5, 10):
        for mech, label, mp in variants:
            cfg = MarketConfig(mechanism=mech, pop=pop_for(mech, n=n), mp=mp)
            recs = run_cell(cfg, nm, ROOT_SEED + 16, raw)
            t = thin_summary(recs)
            pnl = sorted(x["operator_pnl"] / YAP for x in recs)
            t["operator_pnl_yap_p5"] = r(pnl[int(0.05 * len(pnl))], 3)
            t["funding"] = label
            t.pop("profit_per_agent_yap")
            res[f"{mech}[{label}]/n={n}"] = t
    return res


def e17_architecture_fees(q, raw):
    """Fee overhead per market and per member for I0/I1/I2/I4 (none selected), small stakes."""
    res = {}
    nm = 300 if not q else 6
    for mech in ("parimutuel", "challenge", "wswm"):
        for n in (2, 5, 10):
            for stake_yap in (0.01, 0.1, 1, 10):
                cfg = MarketConfig(mechanism=mech, pop=pop_for(mech, n=n, stake_frac=stake_yap / 100))
                recs = run_cell(cfg, nm, ROOT_SEED + 17, None)
                vol = sum(x["volume"] for x in recs)
                for arch in ARCHS:
                    cs = [market_cost(x, arch) for x in recs]
                    tot = sum(c_["user_yip"] + c_["operator_yip"] for c_ in cs)
                    res[f"{mech}/n={n}/stake={stake_yap}YAP/{arch}"] = {
                        "fee_yap_per_market": r(tot / len(recs) / YAP, 6),
                        "fee_pct_of_stakes": r(100 * tot / vol, 3) if vol else None,
                        "user_share_of_fees": r(sum(c_["user_yip"] for c_ in cs) / tot, 3) if tot else None,
                        "creation_burn_yap_per_market": r(sum(c_["creation_burn_yip"] for c_ in cs)
                                                          / len(recs) / YAP, 4),
                        "txs_per_market": r(mean(c_["txs"] for c_ in cs), 2),
                    }
    res["onboarding_per_member"] = {a: onboarding_cost(a) for a in ARCHS}
    return res


def e18_partial_payouts(q, raw):
    """On-chain settlement (I1/I4) under partial payout failures: one shared escrow vs per-market escrows.
    I0 and I2 settle in the database; I2 uses the same queue only for withdrawals."""
    res = {}
    seeds = 100 if not q else 3
    grid = [("clean", 0, 0, 0), ("moderate", 0.2, 300_000, 0.05), ("hostile", 0.4, 1_800_000, 0.2)]
    for per in (False, True):
        for name, d, dl, rs in grid:
            rows = [run_queue_scenario(sd, 20, per, d, dl, rs) for sd in range(seeds)]
            key = f"{'per_market_escrow' if per else 'shared_escrow'}/{name}"
            res[key] = {
                "runs": seeds, "markets_per_run": 20,
                "latency_mean_min": r(mean(x["latency_mean_min"] for x in rows), 1),
                "latency_p95_min": r(mean(x["latency_p95_min"] for x in rows), 1),
                "partially_paid_mean_min": r(mean(x["partial_mean_min"] for x in rows), 1),
                "partially_paid_p95_min": r(mean(x["partial_p95_min"] for x in rows), 1),
                "runs_with_double_payment": sum(x["paid_twice"] > 0 for x in rows),
                "unfinished_markets": sum(x["unfinished_markets"] for x in rows),
                "escrow_creation_burn_yap_per_market": 1.0 if per else 0.05,
            }
    return res


def e18b_payout_sensitivity(q, raw):
    """Sensitivity of E18 to its synthetic assumptions: signature validity window (10 vs 60 min, the protocol
    maximum) and the fault model (independent per-attempt faults vs correlated 30-minute outages)."""
    res = {}
    seeds = 100 if not q else 3
    faults = {
        "hostile_independent": dict(drop_prob=0.4, max_delay_ms=1_800_000, restart_prob=0.2),
        "moderate_independent": dict(drop_prob=0.2, max_delay_ms=300_000, restart_prob=0.05),
        "outages_30min_every_~6h": dict(drop_prob=0.0, max_delay_ms=60_000, restart_prob=0.0,
                                        outage_prob=1 / 360, outage_ticks=30),
    }
    for per in (False, True):
        for fname, fk in faults.items():
            for ttl_min in (10, 60):
                rows = [run_queue_scenario(sd, 20, per, ttl_ms=ttl_min * 60_000, **fk) for sd in range(seeds)]
                res[f"{'per_market_escrow' if per else 'shared_escrow'}/{fname}/ttl={ttl_min}min"] = {
                    "runs": seeds,
                    "latency_mean_min": r(mean(x["latency_mean_min"] for x in rows), 1),
                    "latency_p95_min": r(mean(x["latency_p95_min"] for x in rows), 1),
                    "partially_paid_p95_min": r(mean(x["partial_p95_min"] for x in rows), 1),
                    "runs_with_double_payment": sum(x["paid_twice"] > 0 for x in rows),
                    "unfinished_markets": sum(x["unfinished_markets"] for x in rows),
                }
    return res


EXPERIMENTS = {
    "E1": ("Group size sweep, all mechanisms", e1_group_size),
    "E1b": ("Equal-opportunity control for E1", e1b_equal_opportunity),
    "E2": ("Calibration (reliability, Murphy decomposition)", e2_calibration),
    "E3": ("Unequal bankrolls and whales", e3_bankrolls),
    "E4": ("Late entrants", e4_late),
    "E5": ("Mechanism parameter sensitivity", e5_parameters),
    "E6": ("Coordinated manipulation", e6_manipulation),
    "E7": ("Multiple outcomes", e7_multi_outcome),
    "E8": ("Participation / thin markets", e8_participation),
    "E9": ("Blockchain fee overhead (analytic)", e9_fees),
    "E10": ("Payout exactly-once under faults", e10_settlement),
    "E11": ("Rounding residuals", e11_rounding),
    "E12": ("Reputation leaderboards", e12_reputation),
    "E13": ("Cancellation after trading", e13_cancellation),
    "E14": ("Two-person disagreements and challenges", e14_two_person),
    "E15": ("No opposing positions and low participation", e15_low_participation),
    "E16": ("Thin-market capital: user- vs operator-funded liquidity", e16_thin_capital),
    "E17": ("Fee overhead by integration option (none selected)", e17_architecture_fees),
    "E18": ("Partial payout failures: shared vs per-market escrow", e18_partial_payouts),
    "E18b": ("Sensitivity of E18 to validity window and fault model", e18b_payout_sensitivity),
}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--only", default="")
    a = ap.parse_args(argv)
    ids = [x for x in a.only.split(",") if x] or list(EXPERIMENTS)
    res_dir = os.path.join(HERE, "out", "quick") if a.quick else os.path.join(HERE, "results")
    raw_dir = os.path.join(HERE, "out", "quick" if a.quick else "raw")
    os.makedirs(res_dir, exist_ok=True)
    os.makedirs(raw_dir, exist_ok=True)
    meta = {"root_seed": ROOT_SEED, "python": platform.python_version(), "quick": a.quick,
            "chain_params": TESTNET2.__dict__, "required_fee_new_account": required_fee(True)}
    for eid in ids:
        title, fn = EXPERIMENTS[eid]
        t0 = time.time()
        raw: list = []
        res = fn(a.quick, raw)
        dt = time.time() - t0
        with open(os.path.join(res_dir, f"{eid}.json"), "w") as fh:
            json.dump({"id": eid, "title": title, "meta": meta, "results": res}, fh, indent=1, sort_keys=True)
            fh.write("\n")
        if raw:
            with open(os.path.join(raw_dir, f"{eid}.jsonl"), "w") as fh:
                for rec in raw:
                    fh.write(json.dumps(rec, sort_keys=True) + "\n")
        print(f"{eid} {title}: {dt:.1f}s", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
