"""Run one synthetic market under one mechanism and return compact metrics.

Every adapter records, per agent, yip paid in (`spent`) and yip paid out (`received`: payouts, sell proceeds,
refunds), and counts the transfers each direction would need if every action were an on-chain transfer
(integration I1). Operator P&L and the operator collateral needed up front are reported in yip.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field

from .chain import TESTNET2
from .mechanisms.challenge import ChallengeMarket
from .mechanisms.clob import SHARE_YIP, CLOBMarket
from .mechanisms.cpmm import CPMMMarket
from .mechanisms.fixed_odds import FixedOddsMarket
from .mechanisms.lmsr import LMSRMarket
from .mechanisms.parimutuel import ParimutuelMarket
from .mechanisms.wagering import brier, log_score, to_bps, wswm_payouts
from .model import YAP, Agent, Event, PopulationConfig, full_posterior, make_event, make_population
from .rng import rng_for

MECHANISMS = ("parimutuel", "parimutuel_sealed", "lmsr", "cpmm", "clob", "fixed_odds", "wswm", "scoring",
              "challenge", "parimutuel_seeded")


@dataclass
class MechParams:
    rake_bps: int = 0
    lmsr_b_yap: int = 50
    cpmm_funding_yap: int = 50
    cpmm_fee_bps: int = 0
    clob_spread: float = 0.05
    odds_overround_bps: int = 500
    odds_liability_cap_yap: int | None = None
    trade_threshold: float = 0.02
    seed_yap_per_outcome: float = 1.0       # operator-seeded pool
    challenge_margin: float = 0.05          # proposer shades its probability toward the taker


class Adapter:
    def __init__(self, ev: Event, mp: MechParams):
        self.ev, self.mp = ev, mp
        self.spent: dict[str, int] = {}
        self.received: dict[str, int] = {}
        self.tx_in = 0
        self.tx_out = 0
        self.actions = 0
        self.extra: dict = {}

    def _pay_in(self, aid: str, v: int) -> None:
        if v > 0:
            self.spent[aid] = self.spent.get(aid, 0) + v
            self.tx_in += 1

    def _pay_out(self, aid: str, v: int) -> None:
        if v > 0:
            self.received[aid] = self.received.get(aid, 0) + v
            self.tx_out += 1

    def cash(self, a: Agent) -> int:
        return a.bankroll - self.spent.get(a.aid, 0) + self.received.get(a.aid, 0)

    def budget(self, a: Agent) -> int:
        return min(self.cash(a), int(a.bankroll * a.stake_frac))

    # interface
    def forecast(self) -> list[float] | None: ...
    def act(self, a: Agent, belief: list[float], t: float, rng: random.Random) -> None: ...
    def settle(self) -> tuple[int, int]:
        """Pay out; return (operator_pnl, operator_collateral_required)."""
        ...


def _choose(a: Agent, belief: list[float], fc: list[float] | None, rng: random.Random, k: int) -> int | None:
    """Outcome a non-value-seeking type picks; None means 'use value logic'."""
    if a.kind == "random":
        return rng.randrange(k)
    if a.kind == "coordinated":
        return a.target
    if a.kind == "crowd":
        ref = fc if fc is not None else belief
        return max(range(k), key=lambda j: (ref[j], -j))
    if a.kind == "contrarian":
        ref = fc if fc is not None else belief
        return min(range(k), key=lambda j: (ref[j], j))
    return None


class Parimutuel(Adapter):
    def __init__(self, ev, mp, sealed=False):
        super().__init__(ev, mp)
        self.m = ParimutuelMarket(ev.k, rake_bps=mp.rake_bps, min_stake=YAP // 100)
        self.sealed = sealed
        self.done: set[str] = set()

    def forecast(self):
        return self.m.pool_shares()

    def act(self, a, belief, t, rng):
        if a.aid in self.done:
            return
        s = self.budget(a)
        if s < self.m.min_stake:
            return
        vis = None if self.sealed else self.m.pool_shares()
        k = _choose(a, belief, vis, rng, self.ev.k)
        if k is None:
            if vis is None:
                k = max(range(self.ev.k), key=lambda j: (belief[j], -j))
            else:
                k = max(range(self.ev.k),
                        key=lambda j: (belief[j] * (self.m.indicative_multiplier(j, s) or 0), -j))
        if self.m.place(a.aid, k, s, t) == "OK":
            self._pay_in(a.aid, s)
            self.done.add(a.aid)
            self.actions += 1

    def settle(self):
        st = self.m.settle(self.ev.outcome)
        for aid, v in sorted(st.payouts.items()):
            self._pay_out(aid, v)
        self.extra["void"] = st.status == "VOID"
        self.extra["reason"] = st.reason
        return st.rake + st.residual_to_operator, 0


class LMSR(Adapter):
    def __init__(self, ev, mp):
        super().__init__(ev, mp)
        self.m = LMSRMarket(ev.k, b=mp.lmsr_b_yap * YAP)

    def forecast(self):
        return self.m.prices()

    def act(self, a, belief, t, rng):
        p = self.m.prices()
        k = _choose(a, belief, p, rng, self.ev.k)
        bud = self.budget(a)
        if k is not None:
            x = self.m.shares_for_budget(k, bud)
            c = self.m.buy(a.aid, k, x, t)
            self._pay_in(a.aid, c)
            self.actions += c > 0
            return
        # value logic: sell an overpriced holding first, else buy the most underpriced outcome
        pos = self.m.positions.get(a.aid)
        if pos:
            for j in range(self.ev.k):
                if pos[j] > 0 and p[j] > belief[j] + self.mp.trade_threshold:
                    x = min(pos[j], -self.m.shares_to_price(j, belief[j]))
                    if x > 0:
                        self._pay_out(a.aid, self.m.sell(a.aid, j, x, t))
                        self.actions += 1
                        return
        j = max(range(self.ev.k), key=lambda i: (belief[i] - p[i], -i))
        if belief[j] - p[j] <= self.mp.trade_threshold:
            return
        x = min(self.m.shares_to_price(j, belief[j]), self.m.shares_for_budget(j, bud))
        c = self.m.buy(a.aid, j, x, t)
        self._pay_in(a.aid, c)
        self.actions += c > 0

    def settle(self):
        w = self.ev.outcome
        for aid, v in sorted(self.m.settle(w).items()):
            self._pay_out(aid, v)
        return self.m.maker_pnl(w), self.m.max_loss


class CPMM(Adapter):
    def __init__(self, ev, mp):
        super().__init__(ev, mp)
        self.m = CPMMMarket(ev.k, funding=mp.cpmm_funding_yap * YAP, fee_bps=mp.cpmm_fee_bps)

    def forecast(self):
        return self.m.prices()

    def _invest_to_price(self, k: int, target: float, cap: int) -> int:
        lo, hi = 0, cap
        while lo < hi:
            mid = (lo + hi + 1) // 2
            out = self.m.quote_buy(k, mid)
            fee = mid * self.m.fee_bps // 10_000
            a = mid - fee
            r = [x + a for x in self.m.r]
            r[k] -= out
            inv = [1 / x for x in r]
            if inv[k] / sum(inv) <= target:
                lo = mid
            else:
                hi = mid - 1
        return lo

    def act(self, a, belief, t, rng):
        p = self.m.prices()
        k = _choose(a, belief, p, rng, self.ev.k)
        bud = self.budget(a)
        if k is not None:
            if self.m.buy(a.aid, k, bud, t) > 0:
                self._pay_in(a.aid, bud)
                self.actions += 1
            return
        pos = self.m.positions.get(a.aid)
        if pos:
            for j in range(self.ev.k):
                if pos[j] > 0 and p[j] > belief[j] + self.mp.trade_threshold:
                    v = self.m.max_sell_value(j, pos[j])
                    v = min(v, max(0, int(v * (p[j] - belief[j]) / max(p[j], 1e-9) * 2)))
                    if v > 0 and self.m.sell(a.aid, j, v, t) > 0:
                        self._pay_out(a.aid, v)
                        self.actions += 1
                        return
        j = max(range(self.ev.k), key=lambda i: (belief[i] - p[i], -i))
        if belief[j] - p[j] <= self.mp.trade_threshold:
            return
        inv = self._invest_to_price(j, belief[j], bud)
        if inv > 0 and self.m.buy(a.aid, j, inv, t) > 0:
            self._pay_in(a.aid, inv)
            self.actions += 1

    def settle(self):
        pay, lp = self.m.settle(self.ev.outcome)
        for aid, v in sorted(pay.items()):
            self._pay_out(aid, v)
        assert sum(pay.values()) + lp == self.m.collateral
        funding = self.m.funding
        return lp - funding + self.m.fees, funding


class CLOB(Adapter):
    """Binary only (YES = outcome 1)."""

    def __init__(self, ev, mp):
        super().__init__(ev, mp)
        if ev.k != 2:
            raise ValueError("CLOB adapter is binary")
        self.m = CLOBMarket()

    def forecast(self):
        m = self.m.mid_yes()
        return None if m is None else [1 - m, m]

    def act(self, a, belief, t, rng):
        mid = self.m.mid_yes()
        b = belief[1]
        d = self.mp.clob_spread
        if a.kind == "random":
            side, px = rng.randrange(2), rng.uniform(0.1, 0.9)
        elif a.kind in ("crowd", "contrarian", "coordinated"):
            ref = 0.5 if mid is None else mid
            if a.kind == "coordinated":
                side = a.target
            else:
                side = int(ref >= 0.5) if a.kind == "crowd" else int(ref < 0.5)
            px = (ref if side == 1 else 1 - ref) + d          # aggressive: willing to pay through the mid
        else:
            ref = 0.5 if mid is None else mid
            side = 1 if b >= ref else 0
            px = (b if side == 1 else 1 - b) - d
        price = int(min(max(px, 0.01), 0.99) * SHARE_YIP)
        price = max(self.m.tick, price // self.m.tick * self.m.tick)
        qty = self.budget(a) // price
        if qty <= 0:
            return
        filled, paid, rest = self.m.place(a.aid, side, price, qty, t)
        self._pay_in(a.aid, paid + rest)
        self.actions += 1
        self.extra["filled"] = self.extra.get("filled", 0) + filled
        self.extra["ordered"] = self.extra.get("ordered", 0) + qty

    def settle(self):
        for aid, v in sorted(self.m.close().items()):
            self._pay_out(aid, v)
        for aid, v in sorted(self.m.settle(self.ev.outcome == 1).items()):
            self._pay_out(aid, v)
        return 0, 0


class FixedOdds(Adapter):
    def __init__(self, ev, mp):
        super().__init__(ev, mp)
        cap = None if mp.odds_liability_cap_yap is None else mp.odds_liability_cap_yap * YAP
        self.m = FixedOddsMarket(list(ev.prior), overround_bps=mp.odds_overround_bps, liability_cap=cap)
        self.done: set[str] = set()

    def forecast(self):
        return self.m.implied()

    def act(self, a, belief, t, rng):
        if a.aid in self.done:
            return
        s = self.budget(a)
        k = _choose(a, belief, self.m.implied(), rng, self.ev.k)
        if k is None:
            k = max(range(self.ev.k), key=lambda j: (belief[j] * self.m.odds_bps[j], -j))
            if belief[k] * self.m.odds_bps[k] / 10_000 <= 1.0:
                return                                   # no value at these odds: abstain
        if s > 0 and self.m.place(a.aid, k, s, t) == "OK":
            self._pay_in(a.aid, s)
            self.done.add(a.aid)
            self.actions += 1

    def settle(self):
        w = self.ev.outcome
        for aid, v in sorted(self.m.settle(w).items()):
            self._pay_out(aid, v)
        self.extra["worst_liability"] = max(0, self.m.worst_liability())
        return self.m.operator_pnl(w), max(0, self.m.worst_liability())


class Wagering(Adapter):
    """Sealed reports (visible only after close). staked=False is pure proper-scoring forecasting."""

    def __init__(self, ev, mp, staked=True):
        super().__init__(ev, mp)
        self.staked = staked
        self.reports: dict[str, tuple[int, list[int], list[float]]] = {}
        self.order: list[str] = []

    def forecast(self):
        if not self.reports:
            return None
        wsum = sum(max(m, 1) for m, _, _ in self.reports.values())
        k = self.ev.k
        return [sum(max(m, 1) * p[j] for m, _, p in self.reports.values()) / wsum for j in range(k)]

    def act(self, a, belief, t, rng):
        k = self.ev.k
        if a.kind == "random":
            g = [rng.random() for _ in range(k)]
            rep = [x / sum(g) for x in g]
        elif a.kind == "coordinated":
            rep = [0.98 if j == a.target else 0.02 / (k - 1) for j in range(k)]
        else:
            rep = belief                           # sealed: crowd/contrarian have no crowd to follow
        m = 0
        if self.staked:
            if a.aid in self.reports:
                m = self.reports[a.aid][0]
            else:
                m = self.budget(a)
                self._pay_in(a.aid, m)
        if a.aid not in self.reports:
            self.order.append(a.aid)
        self.reports[a.aid] = (m, to_bps(rep), rep)
        self.actions += 1

    def settle(self):
        if self.staked:
            reps = [(aid, self.reports[aid][0], self.reports[aid][1]) for aid in self.order]
            for aid, v in sorted(wswm_payouts(reps, self.ev.outcome).items()):
                self._pay_out(aid, v)
        self.extra["scores"] = {aid: brier(self.reports[aid][2], self.ev.outcome) / 2 for aid in self.order}
        return 0, 0


class SeededParimutuel(Parimutuel):
    """Operator-funded liquidity in pool form: the operator stakes `seed` on every outcome at open.
    No-winner and no-losing-stake voids disappear; the operator's loss is bounded by (K-1)*seed."""

    def __init__(self, ev, mp):
        super().__init__(ev, mp)
        self.seed = int(mp.seed_yap_per_outcome * YAP)
        for k in range(ev.k):
            self.m.place("__operator__", k, self.seed, 0.0)

    def settle(self):
        st = self.m.settle(self.ev.outcome)
        op_back = st.payouts.get("__operator__", 0)
        for aid, v in sorted(st.payouts.items()):
            if aid != "__operator__":
                self._pay_out(aid, v)
        self.extra["void"] = st.status == "VOID"
        self.extra["reason"] = st.reason
        return st.rake + st.residual_to_operator + op_back - self.seed * self.ev.k, self.seed * self.ev.k


class Challenge(Adapter):
    """First actor proposes a challenge on its most-likely outcome; later actors may accept."""

    def __init__(self, ev, mp):
        super().__init__(ev, mp)
        self.m = ChallengeMarket()

    def forecast(self):
        q = self.m.implied_q
        if q is None:
            return None
        k, rest = self.m.outcome, [p for j, p in enumerate(self.ev.prior) if j != self.m.outcome]
        s = sum(rest) or 1.0
        return [q if j == k else (1 - q) * self.ev.prior[j] / s for j in range(self.ev.k)]

    def act(self, a, belief, t, rng):
        kk = self.ev.k
        if self.m.proposer is None:
            k = _choose(a, belief, list(self.ev.prior), rng, kk)
            if k is None:
                k = max(range(kk), key=lambda j: (belief[j], -j))
            q = belief[k] if a.kind != "random" else rng.uniform(0.3, 0.9)
            q = min(max(q - self.mp.challenge_margin, 0.05), 0.95)
            stake = self.budget(a)
            if stake < 1:
                return
            c = max(1, int(stake * (1 - q) / q))
            if self.m.propose(a.aid, k, stake, c, t) == "OK":
                self._pay_in(a.aid, stake)
                self.actions += 1
            return
        if a.aid == self.m.proposer or self.m.filled >= self.m.c:
            return
        k, q = self.m.outcome, self.m.implied_q
        if a.kind == "random":
            take = rng.random() < 0.5
        elif a.kind == "coordinated":
            take = a.target != k
        elif a.kind == "crowd":
            take = False                       # nobody to follow but the proposer
        elif a.kind == "contrarian":
            take = True
        else:
            take = belief[k] < q
        if take:
            x = self.m.accept(a.aid, self.budget(a), t)
            self._pay_in(a.aid, x)
            self.actions += x > 0

    def settle(self):
        status, pay = self.m.settle(self.ev.outcome)
        for aid, v in sorted(pay.items()):
            self._pay_out(aid, v)
        self.extra["void"] = status != "SETTLED"
        self.extra["reason"] = status
        self.extra["takers"] = len(self.m.fills)
        return 0, 0


def make_adapter(name: str, ev: Event, mp: MechParams) -> Adapter:
    return {
        "parimutuel": lambda: Parimutuel(ev, mp),
        "parimutuel_sealed": lambda: Parimutuel(ev, mp, sealed=True),
        "lmsr": lambda: LMSR(ev, mp),
        "cpmm": lambda: CPMM(ev, mp),
        "clob": lambda: CLOB(ev, mp),
        "fixed_odds": lambda: FixedOdds(ev, mp),
        "wswm": lambda: Wagering(ev, mp, staked=True),
        "scoring": lambda: Wagering(ev, mp, staked=False),
        "challenge": lambda: Challenge(ev, mp),
        "parimutuel_seeded": lambda: SeededParimutuel(ev, mp),
    }[name]()


def gini(xs: list[int]) -> float:
    xs = sorted(x for x in xs if x > 0)
    n = len(xs)
    if n == 0:
        return 0.0
    s = sum(xs)
    return sum((2 * (i + 1) - n - 1) * x for i, x in enumerate(xs)) / (n * s)


@dataclass
class MarketConfig:
    mechanism: str = "parimutuel"
    k: int = 2
    n_signals: int = 8
    accuracy: float = 0.65
    prior: list[float] | None = None
    pop: PopulationConfig = field(default_factory=PopulationConfig)
    mp: MechParams = field(default_factory=MechParams)


def run_market(cfg: MarketConfig, seed: int, market_index: int) -> dict:
    """The event and population depend only on (seed, market_index, population settings), not on the
    mechanism, so mechanisms are compared on identical events and identical agents."""
    ev_rng = rng_for(seed, "event", market_index, cfg.k, cfg.n_signals, cfg.accuracy)
    ev = make_event(ev_rng, cfg.k, cfg.n_signals, cfg.accuracy, cfg.prior)
    pop_rng = rng_for(seed, "pop", market_index, cfg.pop.n, repr(sorted(cfg.pop.mix.items())),
                      cfg.pop.unequal_bankrolls, cfg.pop.coordinated_size, cfg.pop.actions_per_agent,
                      cfg.pop.participation)
    agents = make_population(pop_rng, ev, cfg.pop)
    act_rng = rng_for(seed, "act", market_index, cfg.mechanism)
    ad = make_adapter(cfg.mechanism, ev, cfg.mp)

    schedule = sorted((t, a.aid) for a in agents for t in a.action_times)
    by_id = {a.aid: a for a in agents}
    for t, aid in schedule:
        a = by_id[aid]
        ad.act(a, a.belief(ev, t), t, act_rng)

    fc = ad.forecast()
    op_pnl, op_collateral = ad.settle()
    y = ev.outcome
    used = fc if fc is not None else ev.prior
    profits = {a.aid: ad.received.get(a.aid, 0) - ad.spent.get(a.aid, 0) for a in agents}
    by_kind: dict[str, list[int]] = {}
    for a in agents:
        by_kind.setdefault(a.kind, []).append(profits[a.aid])
    gains = [v for v in profits.values() if v > 0]
    volume = sum(ad.spent.values())
    total_gain = sum(gains)
    # conservation: traders' net + operator net == 0 (fees to chain are reported separately)
    assert sum(profits.values()) + op_pnl == 0, (cfg.mechanism, sum(profits.values()), op_pnl)
    fee = TESTNET2.min_fee
    return {
        "mechanism": cfg.mechanism, "n": cfg.pop.n, "k": cfg.k, "outcome": y,
        "defined": fc is not None,
        "forecast": [round(x, 6) for x in used],
        "brier": brier(used, y) / 2,
        "brier_prior": brier(ev.prior, y) / 2,
        "brier_full": brier(full_posterior(ev), y) / 2,
        "logscore": log_score(used, y),
        "actions": ad.actions,
        "active": sum(1 for a in agents if ad.spent.get(a.aid) or a.aid in getattr(ad, "reports", {})),
        "volume": volume,
        "operator_pnl": op_pnl,
        "operator_collateral": op_collateral,
        "gini_gains": gini(gains),
        "top1_gain_share": (max(gains) / total_gain) if total_gain else 0.0,
        "profit_by_kind": {k: sum(v) for k, v in sorted(by_kind.items())},
        "count_by_kind": {k: len(v) for k, v in sorted(by_kind.items())},
        "bankroll_by_kind": {k: sum(by_id[a].bankroll for a in by_id if by_id[a].kind == k)
                             for k in sorted(by_kind)},
        "tx_I1": ad.tx_in + ad.tx_out,
        "tx_in": ad.tx_in, "tx_out": ad.tx_out,
        "stakers": sum(1 for v in ad.spent.values() if v > 0),
        "n_nonzero_profit": sum(1 for v in profits.values() if v != 0),
        "any_report": bool(getattr(ad, "reports", None)) or ad.actions > 0,
        "fees_I1": (ad.tx_in + ad.tx_out) * fee,
        "fees_I2": 2 * (fee + 1),          # two anchoring Burn{1 yip} txs per market (open, settle)
        "extra": {k: v for k, v in ad.extra.items() if k != "scores"},
        "scores": ad.extra.get("scores"),
    }
