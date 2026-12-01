"""Fixed-product prediction-market AMM (Gnosis conditional-tokens FPMM style), integer arithmetic.

Units: outcome tokens pay 1 yip each if their outcome wins; collateral is yip. A complete set (one token of
every outcome) is always redeemable for exactly 1 yip, so the market is fully collateralised by construction.

Funding F: the liquidity provider (operator) deposits F yip, F complete sets are minted, pools r_k = F.
Invariant: prod_k r_k is non-decreasing (rounding favours the pool).

    buy k with a yip (after fee):  r_j += a for all j;  r_k' = ceil( prod_old / prod_{j!=k} r_j );
                                   trader receives r_k + a - r_k' tokens of k
    sell k for a yip:              r_j -= a for j != k; r_k' = ceil( prod_old / prod_{j!=k} r_j );
                                   trader gives r_k' - r_k + a tokens of k (requires r_j > a)
    price  p_k = (1/r_k) / sum_j (1/r_j)          (binary: p_yes = r_no / (r_yes + r_no))

Operator (LP) worst-case loss is the funding F: at resolution the LP owns the pool tokens, worth r_w >= 0.
Fee (fee_bps) is taken from the investment and kept outside the pool (to the operator fee account).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from fractions import Fraction
from math import prod


def _cdiv(a: int, b: int) -> int:
    return -(-a // b)


@dataclass
class CPMMMarket:
    n_outcomes: int
    funding: int
    fee_bps: int = 0
    close_time: float = 1.0
    r: list[int] = field(default_factory=list)
    positions: dict[str, list[int]] = field(default_factory=dict)
    collateral: int = 0           # yip backing all complete sets in existence
    fees: int = 0
    cash_in: int = 0
    cash_out: int = 0
    n_trades: int = 0

    def __post_init__(self) -> None:
        if self.n_outcomes < 2 or self.funding < 1:
            raise ValueError("bad parameters")
        if not self.r:
            self.r = [self.funding] * self.n_outcomes
            self.collateral = self.funding

    def prices(self) -> list[float]:
        inv = [Fraction(1, x) for x in self.r]
        s = sum(inv)
        return [float(v / s) for v in inv]

    def quote_buy(self, k: int, investment: int) -> int:
        fee = investment * self.fee_bps // 10_000
        a = investment - fee
        if a <= 0:
            return 0
        old = prod(self.r)
        others = prod(self.r[j] + a for j in range(self.n_outcomes) if j != k)
        new_rk = _cdiv(old, others)
        return self.r[k] + a - new_rk

    def buy(self, trader: str, k: int, investment: int, time: float) -> int:
        """Returns outcome tokens received (0 if rejected)."""
        if time >= self.close_time or investment <= 0:
            return 0
        fee = investment * self.fee_bps // 10_000
        a = investment - fee
        if a <= 0:
            return 0
        old = prod(self.r)
        for j in range(self.n_outcomes):
            self.r[j] += a
        others = prod(self.r[j] for j in range(self.n_outcomes) if j != k)
        new_rk = _cdiv(old, others)
        out = self.r[k] - new_rk
        self.r[k] = new_rk
        assert prod(self.r) >= old and out >= 0
        self.positions.setdefault(trader, [0] * self.n_outcomes)[k] += out
        self.collateral += a
        self.fees += fee
        self.cash_in += investment
        self.n_trades += 1
        return out

    def tokens_to_sell_for(self, k: int, amount: int) -> int | None:
        if any(self.r[j] <= amount for j in range(self.n_outcomes) if j != k):
            return None
        old = prod(self.r)
        others = prod(self.r[j] - amount for j in range(self.n_outcomes) if j != k)
        new_rk = _cdiv(old, others)
        return new_rk - self.r[k] + amount

    def sell(self, trader: str, k: int, amount: int, time: float) -> int:
        """Sell enough k-tokens to receive `amount` yip. Returns tokens spent (0 if rejected)."""
        pos = self.positions.get(trader)
        if time >= self.close_time or amount <= 0 or pos is None:
            return 0
        need = self.tokens_to_sell_for(k, amount)
        if need is None or need > pos[k]:
            return 0
        old = prod(self.r)
        for j in range(self.n_outcomes):
            if j != k:
                self.r[j] -= amount
        self.r[k] += need - amount
        assert prod(self.r) >= old
        pos[k] -= need
        self.collateral -= amount
        self.cash_out += amount
        self.n_trades += 1
        return need

    def max_sell_value(self, k: int, tokens: int) -> int:
        """Largest yip amount obtainable by selling at most `tokens` of k (bisection on integers)."""
        lo, hi = 0, min(self.r[j] for j in range(self.n_outcomes) if j != k) - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            need = self.tokens_to_sell_for(k, mid)
            if need is not None and need <= tokens:
                lo = mid
            else:
                hi = mid - 1
        return lo

    def settle(self, w: int) -> tuple[dict[str, int], int]:
        """(trader payouts, LP payout). Sum equals collateral exactly."""
        pay = {t: pos[w] for t, pos in self.positions.items() if pos[w] > 0}
        lp = self.r[w]
        return pay, lp

    def outstanding_sets_check(self) -> bool:
        """Every outcome's tokens (pool + traders) equal the number of complete sets = collateral."""
        for k in range(self.n_outcomes):
            if self.r[k] + sum(p[k] for p in self.positions.values()) != self.collateral:
                return False
        return True
