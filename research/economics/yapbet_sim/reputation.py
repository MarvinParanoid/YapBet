"""Season-level reputation experiments (M0.2.7).

Each season: `n` forecasters, `m` binary questions. Forecaster i has a latent skill = signal visibility v_i;
calibrated agents report their Bayes posterior at a random time. Two special behaviours:
  - "farmer": answers only questions whose public prior is already extreme (>= 0.9 or <= 0.1), reporting
    the prior - the "trivial prediction farming" strategy;
  - "random": reports a uniform random probability.
Each question is also run as a pari-mutuel pool (each participant stakes 10 YAP on its value pick) to
compare "YAP balance" leaderboards with scoring-rule leaderboards.

Ranking methods (higher rank = better):
  profit        - YAP won in the pari-mutuel pools (economic leaderboard)
  brier         - mean Brier (lower better), any participation count
  brier_min10   - mean Brier, only forecasters with >= 10 answered questions are ranked
  log           - mean log score
  peer          - mean over answered questions of (own log score - mean log score of the other answerers),
                  the Metaculus-style peer score; zero-sum per question
  skill_vs_prior- mean (Brier(prior) - Brier(report)): improvement over the public prior
  bss_uniform   - Brier skill score vs a uniform 50 % forecast: 1 - mean Brier / 0.25 (same order as brier)
  peer_brier    - mean over answered questions of (mean Brier of the others - own Brier)
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass

from .mechanisms.parimutuel import ParimutuelMarket
from .model import YAP, make_event, posterior
from .rng import rng_for


@dataclass
class Forecaster:
    fid: str
    kind: str                  # "skilled" | "farmer" | "random"
    vis: float
    part: float                # participation probability


def _spearman(x: list[float], y: list[float]) -> float:
    def ranks(v):
        order = sorted(range(len(v)), key=lambda i: v[i])
        r = [0.0] * len(v)
        i = 0
        while i < len(v):
            j = i
            while j + 1 < len(v) and v[order[j + 1]] == v[order[i]]:
                j += 1
            for t in range(i, j + 1):
                r[order[t]] = (i + j) / 2
            i = j + 1
        return r
    rx, ry = ranks(x), ranks(y)
    n = len(x)
    mx, my = sum(rx) / n, sum(ry) / n
    cov = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    sx = math.sqrt(sum((a - mx) ** 2 for a in rx))
    sy = math.sqrt(sum((b - my) ** 2 for b in ry))
    return cov / (sx * sy) if sx and sy else 0.0


def run_season(seed: int, season: int, n: int = 30, m: int = 40, n_farmers: int = 2, n_random: int = 3,
               min_answers: int = 10) -> dict:
    rng = rng_for(seed, "season", season, n, m)
    fs: list[Forecaster] = []
    for i in range(n):
        if i < n_farmers:
            fs.append(Forecaster(f"f{i}", "farmer", 0.0, 1.0))
        elif i < n_farmers + n_random:
            fs.append(Forecaster(f"f{i}", "random", 0.0, rng.uniform(0.3, 1.0)))
        else:
            fs.append(Forecaster(f"f{i}", "skilled", rng.uniform(0.0, 0.6), rng.uniform(0.2, 1.0)))
    answers: dict[str, list[tuple[float, float, float]]] = {f.fid: [] for f in fs}   # (brier, log, brier_prior)
    peer: dict[str, list[float]] = {f.fid: [] for f in fs}
    peer_brier: dict[str, list[float]] = {f.fid: [] for f in fs}
    profit = {f.fid: 0 for f in fs}
    for q in range(m):
        ev = make_event(rng, 2, n_signals=8, accuracy=0.65, dirichlet_alpha=0.6)
        y = ev.outcome
        reports: dict[str, float] = {}
        for f in fs:
            if f.kind == "farmer":
                if max(ev.prior) >= 0.9:
                    reports[f.fid] = ev.prior[1]
                continue
            if rng.random() > f.part:
                continue
            if f.kind == "random":
                reports[f.fid] = rng.random()
                continue
            t = rng.random()
            seen = [v for (ts, v) in ev.signals if ts <= t and rng.random() < f.vis]
            reports[f.fid] = posterior(ev.prior, seen, ev.accuracy)[1]
        if not reports:
            continue
        pm = ParimutuelMarket(2)
        for fid, p in sorted(reports.items()):
            pm.place(fid, 1 if p >= 0.5 else 0, 10 * YAP, 0.5)
        st = pm.settle(y)
        for fid in reports:
            profit[fid] += st.payouts.get(fid, 0) - 10 * YAP
        logs = {}
        for fid, p in reports.items():
            pc = min(max(p, 0.01), 0.99)            # reports clipped to [1 %, 99 %] for scoring
            b = (pc - y) ** 2
            lg = math.log(pc if y == 1 else 1 - pc)
            bp = (ev.prior[1] - y) ** 2
            answers[fid].append((b, lg, bp))
            logs[fid] = lg
        if len(logs) >= 2:
            tot = sum(logs.values())
            for fid, lg in logs.items():
                peer[fid].append(lg - (tot - lg) / (len(logs) - 1))
            briers = {fid: answers[fid][-1][0] for fid in logs}
            btot = sum(briers.values())
            for fid, b in briers.items():
                peer_brier[fid].append((btot - b) / (len(briers) - 1) - b)   # others' mean Brier - own

    def mean(v):
        return sum(v) / len(v) if v else None

    scores = {}
    for f in fs:
        a = answers[f.fid]
        scores[f.fid] = {
            "profit": profit[f.fid],
            "brier": None if not a else -mean([x[0] for x in a]),
            "brier_min10": None if len(a) < min_answers else -mean([x[0] for x in a]),
            "log": None if not a else mean([x[1] for x in a]),
            "peer": mean(peer[f.fid]),
            "skill_vs_prior": None if not a else mean([x[2] - x[0] for x in a]),
            # Brier skill score against a uniform 50 % baseline (Brier 0.25): 1 - mean Brier / 0.25
            "bss_uniform": None if not a else 1 - mean([x[0] for x in a]) / 0.25,
            "bss_uniform_min10": None if len(a) < min_answers else 1 - mean([x[0] for x in a]) / 0.25,
            "peer_brier": mean(peer_brier[f.fid]),
            "answered": len(a),
        }
    out = {}
    skilled = [f for f in fs if f.kind == "skilled"]
    for method in ("profit", "brier", "brier_min10", "log", "peer", "skill_vs_prior", "bss_uniform",
                   "bss_uniform_min10", "peer_brier"):
        ranked = [f for f in fs if scores[f.fid][method] is not None]
        sk = [f for f in skilled if scores[f.fid][method] is not None]
        rho = _spearman([f.vis for f in sk], [scores[f.fid][method] for f in sk]) if len(sk) > 2 else 0.0
        order = sorted(ranked, key=lambda f: -scores[f.fid][method])
        pos = {f.fid: i for i, f in enumerate(order)}
        farm_pct = [1 - pos[f.fid] / max(1, len(order) - 1) for f in fs if f.kind == "farmer" and f.fid in pos]
        rand_pct = [1 - pos[f.fid] / max(1, len(order) - 1) for f in fs if f.kind == "random" and f.fid in pos]
        top = order[0].kind if order else None
        out[method] = {
            "spearman_skill": rho,
            "farmer_percentile": mean(farm_pct),
            "random_percentile": mean(rand_pct),
            "top_is_farmer": top == "farmer",
            "ranked": len(ranked),
        }
    return out


def sample_size_curve(seed: int, ms=(5, 10, 20, 40, 80, 160), trials: int = 400) -> dict:
    """P(skilled forecaster with visibility 0.5 has better mean Brier than one with visibility 0.1)."""
    res = {}
    for m in ms:
        wins = 0
        for t in range(trials):
            rng = rng_for(seed, "ss", m, t)
            sa = sb = 0.0
            for _ in range(m):
                ev = make_event(rng, 2, 8, 0.65, dirichlet_alpha=1.0)
                y = ev.outcome
                for vis, acc in ((0.5, "a"), (0.1, "b")):
                    tt = rng.random()
                    seen = [v for (ts, v) in ev.signals if ts <= tt and rng.random() < vis]
                    p = posterior(ev.prior, seen, ev.accuracy)[1]
                    if acc == "a":
                        sa += (p - y) ** 2
                    else:
                        sb += (p - y) ** 2
            wins += sa < sb
        res[m] = wins / trials
    return res


def seasons(seed: int, n_seasons: int) -> dict:
    agg: dict[str, dict[str, list]] = {}
    for s in range(n_seasons):
        for method, v in run_season(seed, s).items():
            d = agg.setdefault(method, {})
            for k, x in v.items():
                if x is not None:
                    d.setdefault(k, []).append(float(x))
    return {m: {k: sum(v) / len(v) for k, v in d.items()} for m, d in agg.items()}


if __name__ == "__main__":
    print(seasons(1, 5))
    print(sample_size_curve(1, (5, 20), 50))
    _ = random
