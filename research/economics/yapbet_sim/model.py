"""Synthetic events, information arrival and participant behaviours.

SYNTHETIC BEHAVIOUR IS NOT EVIDENCE OF REAL USER BEHAVIOUR. These agents exist to stress mechanisms, not to
predict what YapBet communities will do.

Event model. K outcomes, public prior pi (Dirichlet or fixed), true outcome Y ~ pi. During the market
(normalised time [0, 1]) `n_signals` signals arrive at uniform times. A signal equals Y with probability
`accuracy`, otherwise a uniformly random other outcome. Each agent observes each signal independently with
probability `visibility` (its information level). A calibrated agent's belief is the exact Bayes posterior
given the signals it has seen so far; an overconfident agent raises each likelihood ratio to `gamma` > 1.
The full-information posterior (all signals) is the best forecast any aggregator could make.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field

YAP = 1_000_000

AGENT_TYPES = (
    "informed", "random", "overconfident", "crowd", "contrarian", "late", "whale", "coordinated", "inactive",
)


@dataclass
class Event:
    k: int
    prior: list[float]
    outcome: int
    accuracy: float
    signals: list[tuple[float, int]]          # (arrival time, value), sorted by time


def make_event(rng: random.Random, k: int = 2, n_signals: int = 8, accuracy: float = 0.65,
               prior: list[float] | None = None, dirichlet_alpha: float = 2.0) -> Event:
    if prior is None:
        g = [rng.gammavariate(dirichlet_alpha, 1.0) for _ in range(k)]
        s = sum(g)
        prior = [x / s for x in g]
    y = rng.choices(range(k), weights=prior)[0]
    sig = []
    for _ in range(n_signals):
        t = rng.random()
        if rng.random() < accuracy:
            v = y
        else:
            v = rng.choice([j for j in range(k) if j != y])
        sig.append((t, v))
    sig.sort()
    return Event(k, prior, y, accuracy, sig)


def posterior(prior: list[float], values: list[int], accuracy: float, gamma: float = 1.0) -> list[float]:
    k = len(prior)
    miss = (1 - accuracy) / (k - 1)
    logp = [math.log(max(p, 1e-12)) for p in prior]
    lr_hit, lr_miss = math.log(accuracy), math.log(miss)
    for v in values:
        for j in range(k):
            logp[j] += gamma * (lr_hit if j == v else lr_miss)
    m = max(logp)
    e = [math.exp(x - m) for x in logp]
    s = sum(e)
    return [x / s for x in e]


def full_posterior(ev: Event) -> list[float]:
    return posterior(ev.prior, [v for _, v in ev.signals], ev.accuracy)


@dataclass
class Agent:
    aid: str
    kind: str
    bankroll: int
    stake_frac: float
    visibility: float
    gamma: float
    action_times: list[float]
    sees: list[bool] = field(default_factory=list)   # per signal
    target: int | None = None                         # coordinated groups only

    def belief(self, ev: Event, t: float) -> list[float]:
        vals = [v for (ts, v), s in zip(ev.signals, self.sees) if s and ts <= t]
        return posterior(ev.prior, vals, ev.accuracy, self.gamma)


DEFAULT_MIX = {
    "informed": 0.30, "random": 0.15, "overconfident": 0.15, "crowd": 0.15,
    "contrarian": 0.05, "late": 0.10, "inactive": 0.10,
}


@dataclass
class PopulationConfig:
    n: int = 10
    mix: dict[str, float] = field(default_factory=lambda: dict(DEFAULT_MIX))
    bankroll_yap: int = 100
    unequal_bankrolls: bool = False
    pareto_alpha: float = 1.5
    stake_frac: float = 0.10
    whale_stake_frac: float = 0.50
    whale_bankroll_mult: int = 20
    actions_per_agent: int = 1          # pari-mutuel/wagering: 1; tradable markets may use more
    late_window: float = 0.10           # late entrants act in [1 - late_window, 1)
    participation: float = 1.0          # probability a non-inactive agent acts at all
    coordinated_size: int = 0           # extra accounts in a coordinated ring (counted inside n)
    coordinated_time: float = 0.05
    coordinated_stake_frac: float = 0.5


def _assign_kinds(rng: random.Random, cfg: PopulationConfig) -> list[str]:
    n_free = cfg.n - cfg.coordinated_size
    kinds: list[str] = []
    items = sorted(cfg.mix.items())
    total = sum(w for _, w in items)
    # deterministic largest-remainder allocation of types, then shuffled
    raw = [(k, w / total * n_free) for k, w in items]
    base = {k: int(x) for k, x in raw}
    rem = n_free - sum(base.values())
    for k, _ in sorted(raw, key=lambda kx: (-(kx[1] - int(kx[1])), kx[0]))[:rem]:
        base[k] += 1
    for k, c in sorted(base.items()):
        kinds += [k] * c
    rng.shuffle(kinds)
    return kinds + ["coordinated"] * cfg.coordinated_size


def make_population(rng: random.Random, ev: Event, cfg: PopulationConfig) -> list[Agent]:
    kinds = _assign_kinds(rng, cfg)
    target = min(range(ev.k), key=lambda j: (ev.prior[j], j))   # ring pushes the least likely outcome
    agents = []
    for i, kind in enumerate(kinds):
        if cfg.unequal_bankrolls:
            br = int(cfg.bankroll_yap * YAP * min(rng.paretovariate(cfg.pareto_alpha) / 1.6, 100))
        else:
            br = cfg.bankroll_yap * YAP
        vis, gamma, frac = 0.0, 1.0, cfg.stake_frac
        if kind in ("informed", "late", "whale"):
            vis = 0.5
        elif kind == "overconfident":
            vis, gamma = 0.25, 3.0
        elif kind in ("crowd", "contrarian"):
            vis = 0.1
        if kind == "whale":
            br *= cfg.whale_bankroll_mult
            frac = cfg.whale_stake_frac
        if kind == "coordinated":
            frac = cfg.coordinated_stake_frac
        acts = cfg.actions_per_agent
        if kind == "inactive" or (kind != "coordinated" and rng.random() > cfg.participation):
            times: list[float] = []
        elif kind == "late":
            times = sorted(1 - cfg.late_window * rng.random() for _ in range(acts))
        elif kind == "coordinated":
            times = [cfg.coordinated_time + 0.001 * j for j in range(acts)]
        else:
            times = sorted(rng.random() * (1 - 1e-9) for _ in range(acts))
        times = [min(t, 1 - 1e-9) for t in times]
        sees = [rng.random() < vis for _ in ev.signals]
        agents.append(Agent(f"a{i:04d}", kind, max(br, YAP), frac, vis, gamma, times, sees,
                            target if kind == "coordinated" else None))
    return agents
