"""Fixed-odds operator ("bookmaker") model with integer payouts.

The operator quotes decimal odds o_k = 1 / (phat_k * (1 + overround)) as an exact rational num/den (bps).
A stake s on k returns floor(s * num / den) if k wins (stake included), else 0.
Operator liability if k wins: L_k = sum of returns on k - total stakes. Worst-case liability max_k L_k must be
escrowed by the operator; a per-market cap rejects bets that would push max_k L_k above `liability_cap`.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class FixedOddsMarket:
    phat: list[float]
    overround_bps: int = 500
    liability_cap: int | None = None
    close_time: float = 1.0
    odds_bps: list[int] = field(default_factory=list)   # decimal odds * 10_000, floor
    returns_if: list[int] = field(default_factory=list)
    stakes: dict[str, int] = field(default_factory=dict)
    bets: list[tuple[str, int, int, int]] = field(default_factory=list)  # trader, k, stake, return
    total: int = 0
    rejected: int = 0

    def __post_init__(self) -> None:
        k = len(self.phat)
        if not self.odds_bps:
            self.odds_bps = [max(10_001, int(10_000 / (max(p, 1e-6) * (1 + self.overround_bps / 10_000))))
                             for p in self.phat]
        self.returns_if = [0] * k

    def implied(self) -> list[float]:
        inv = [10_000 / o for o in self.odds_bps]
        s = sum(inv)
        return [x / s for x in inv]

    def worst_liability(self) -> int:
        return max(r - self.total for r in self.returns_if)

    def place(self, trader: str, k: int, stake: int, time: float) -> str:
        if time >= self.close_time or stake < 1:
            return "REJECTED"
        ret = stake * self.odds_bps[k] // 10_000
        if self.liability_cap is not None:
            new_ret = list(self.returns_if)
            new_ret[k] += ret
            if max(r - (self.total + stake) for r in new_ret) > self.liability_cap:
                self.rejected += 1
                return "LIABILITY_CAP"
        self.returns_if[k] += ret
        self.total += stake
        self.stakes[trader] = self.stakes.get(trader, 0) + stake
        self.bets.append((trader, k, stake, ret))
        return "OK"

    def settle(self, w: int) -> dict[str, int]:
        pay: dict[str, int] = {}
        for t, k, _, ret in self.bets:
            if k == w:
                pay[t] = pay.get(t, 0) + ret
        return pay

    def operator_pnl(self, w: int) -> int:
        return self.total - self.returns_if[w]
