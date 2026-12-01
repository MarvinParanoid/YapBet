"""Logarithmic market scoring rule (Hanson 2003, 2007) with integer settlement.

Units: an outcome share pays 1 yip if its outcome wins, so quantities q_k are integer yip of contingent payoff
(1 YAP payoff = 1_000_000 shares). Liquidity b is in yip.

    C(q)   = b * ln( sum_k exp(q_k / b) )                    cost function
    p_k(q) = exp(q_k / b) / sum_j exp(q_j / b)               instantaneous price (sums to 1)
    buy  x of k: trader pays  ceil( C(q + x e_k) - C(q) )    (rounding favours the market maker)
    sell x of k: trader gets floor( C(q) - C(q - x e_k) )
    worst-case maker loss  = b * ln K   (+ the maker never loses on rounding)

Reference arithmetic: `decimal` at 60 significant digits with log-sum-exp shifting; `Decimal.ln/exp` are
correctly rounded, so integer cost rounding is reproducible across platforms.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from decimal import ROUND_CEILING, ROUND_FLOOR, Context, Decimal

CTX = Context(prec=60)


def _lse(q: list[int], b: int) -> Decimal:
    """C(q) as Decimal (yip)."""
    bd = Decimal(b)
    m = max(q)
    s = sum((CTX.exp(CTX.divide(Decimal(x - m), bd)) for x in q), Decimal(0))
    return CTX.add(Decimal(m), CTX.multiply(bd, CTX.ln(s)))


def cost(q: list[int], b: int) -> Decimal:
    return _lse(q, b)


def prices(q: list[int], b: int) -> list[float]:
    m = max(q)
    e = [math.exp((x - m) / b) for x in q]
    s = sum(e)
    return [x / s for x in e]


def ceil_int(d: Decimal) -> int:
    return int(d.to_integral_value(rounding=ROUND_CEILING))


def floor_int(d: Decimal) -> int:
    return int(d.to_integral_value(rounding=ROUND_FLOOR))


@dataclass
class LMSRMarket:
    n_outcomes: int
    b: int                                   # liquidity parameter, yip
    close_time: float = 1.0
    q: list[int] = field(default_factory=list)
    positions: dict[str, list[int]] = field(default_factory=dict)
    cash_in: int = 0                         # sum of trader payments to the maker
    cash_out: int = 0                        # sum of sell proceeds paid to traders
    n_trades: int = 0

    def __post_init__(self) -> None:
        if self.n_outcomes < 2 or self.b < 1:
            raise ValueError("bad parameters")
        if not self.q:
            self.q = [0] * self.n_outcomes

    @property
    def max_loss(self) -> int:
        """ceil(b ln K): subsidy the operator must escrow before opening."""
        return ceil_int(CTX.multiply(Decimal(self.b), CTX.ln(Decimal(self.n_outcomes))))

    def prices(self) -> list[float]:
        return prices(self.q, self.b)

    def quote_buy(self, k: int, x: int) -> int:
        q2 = list(self.q)
        q2[k] += x
        return ceil_int(cost(q2, self.b) - cost(self.q, self.b))

    def quote_sell(self, k: int, x: int) -> int:
        q2 = list(self.q)
        q2[k] -= x
        return floor_int(cost(self.q, self.b) - cost(q2, self.b))

    def shares_for_budget(self, k: int, budget: int) -> int:
        """Largest integer x with quote_buy(k, x) <= budget (closed form, then integer correction)."""
        if budget <= 0:
            return 0
        bd = Decimal(self.b)
        # C(q+x e_k)-C(q) = b ln(1 - p + p e^{x/b})  =>  x = b ln((e^{c/b} - 1 + p) / p)
        p = Decimal(repr(prices(self.q, self.b)[k]))
        x = CTX.multiply(bd, CTX.ln(CTX.divide(CTX.exp(CTX.divide(Decimal(budget), bd)) - 1 + p, p)))
        xi = max(0, floor_int(x))
        while xi > 0 and self.quote_buy(k, xi) > budget:
            xi -= 1
        while self.quote_buy(k, xi + 1) <= budget:
            xi += 1
        return xi

    def shares_to_price(self, k: int, target: float) -> int:
        """Shares of k to buy (positive) or sell (negative) that move p_k to `target`."""
        p = self.prices()[k]
        target = min(max(target, 1e-9), 1 - 1e-9)
        if p <= 0 or p >= 1:
            return 0
        return int(self.b * math.log(target * (1 - p) / (p * (1 - target))))

    def buy(self, trader: str, k: int, x: int, time: float) -> int:
        """Returns yip charged; 0 if rejected/no-op."""
        if time >= self.close_time or x <= 0:
            return 0
        c = self.quote_buy(k, x)
        self.q[k] += x
        self.positions.setdefault(trader, [0] * self.n_outcomes)[k] += x
        self.cash_in += c
        self.n_trades += 1
        return c

    def sell(self, trader: str, k: int, x: int, time: float) -> int:
        pos = self.positions.get(trader)
        if time >= self.close_time or x <= 0 or pos is None or pos[k] < x:
            return 0
        r = self.quote_sell(k, x)
        self.q[k] -= x
        pos[k] -= x
        self.cash_out += r
        self.n_trades += 1
        return r

    def settle(self, w: int | str) -> dict[str, int]:
        """Winning shares pay 1 yip each. CANCELLED/INVALID: each trader's net cash refunded (see docs)."""
        if w in ("CANCELLED", "INVALID"):
            raise NotImplementedError("handled by the runner: net-cash refund requires the trade log")
        return {t: pos[w] for t, pos in self.positions.items() if pos[w] > 0}

    def maker_pnl(self, w: int) -> int:
        """Maker cash result: payments received minus sell proceeds minus winning payouts (yip)."""
        return self.cash_in - self.cash_out - self.q[w]
