"""Pari-mutuel pool with exact integer settlement.

Formulation (K outcomes). Stakes s_{i,k} >= min_stake yip. Pools P_k = sum_i s_{i,k}, total T = sum_k P_k.
On resolution to outcome w with W = P_w and losing pool L = T - W:

    rake R      = floor(base * rake_bps / 10_000),  base = L ("losing", default) or T ("total")
    distributable D = T - R
    payout_i    = floor(D * S_i / W) + residual share,     S_i = participant i's aggregated stake on w

Residual r = D - sum floor(...) satisfies 0 <= r < (number of winners). Residual policies:
    "largest_remainder" (default): +1 yip to the r winners with the largest remainders
        (D * S_i mod W), ties broken by earliest first-stake sequence number, then participant id.
    "operator": r goes to the operator fee account (explicitly accounted).

Void rules (full refund of every stake, no rake):
    - resolution is CANCELLED or INVALID;
    - no stake on the winning outcome (W == 0)       -> policy no_winner = "refund" (default) or "operator";
    - no losing stake (L == 0): nobody to win from   -> refund (no rake can be taken from winners' own stakes).

The pool share P_k / T is a *pool share*: under risk-neutral bettors it approximates a wealth-weighted
consensus (Eisenberg & Gale 1959); it is not a calibrated probability and is undefined while T == 0.
"""

from __future__ import annotations

from dataclasses import dataclass, field

CANCELLED = "CANCELLED"
INVALID = "INVALID"


@dataclass(frozen=True)
class Stake:
    seq: int
    participant: str
    outcome: int
    amount: int
    time: float


@dataclass(frozen=True)
class Settlement:
    status: str                     # "RESOLVED" | "VOID"
    reason: str
    payouts: dict[str, int]         # participant -> yip returned (includes own stake back)
    rake: int
    residual_to_operator: int
    total: int
    outcome_valid: bool = True      # False only for CANCELLED / INVALID (event void): forecasts not scored

    @property
    def economic_void(self) -> bool:
        """Valid outcome, but stakes returned because nobody was on one side. Forecasts are still scored."""
        return self.status == "VOID" and self.outcome_valid

    def conserved(self) -> bool:
        return sum(self.payouts.values()) + self.rake + self.residual_to_operator == self.total


@dataclass
class ParimutuelMarket:
    n_outcomes: int
    rake_bps: int = 0
    rake_base: str = "losing"            # "losing" | "total"
    residual_policy: str = "largest_remainder"
    no_winner_policy: str = "refund"     # "refund" | "operator"
    min_stake: int = 1
    close_time: float = 1.0
    stakes: list[Stake] = field(default_factory=list)
    pools: list[int] = field(default_factory=list)
    _seen_ids: set = field(default_factory=set)
    _seq: int = 0

    def __post_init__(self) -> None:
        if self.n_outcomes < 2:
            raise ValueError("need at least two outcomes")
        if not 0 <= self.rake_bps <= 10_000:
            raise ValueError("rake_bps out of range")
        if not self.pools:
            self.pools = [0] * self.n_outcomes

    # --- trading -------------------------------------------------------------------------------------
    def place(self, participant: str, outcome: int, amount: int, time: float,
              idempotency_key: object | None = None) -> str:
        """Returns "OK" or a rejection reason. Closing boundary is exclusive: time >= close_time rejects."""
        if idempotency_key is not None:
            if idempotency_key in self._seen_ids:
                return "DUPLICATE"
        if time >= self.close_time:
            return "CLOSED"
        if not 0 <= outcome < self.n_outcomes:
            return "BAD_OUTCOME"
        if not isinstance(amount, int) or amount < self.min_stake or amount < 1:
            return "BELOW_MIN"
        if idempotency_key is not None:
            self._seen_ids.add(idempotency_key)
        self.stakes.append(Stake(self._seq, participant, outcome, amount, time))
        self._seq += 1
        self.pools[outcome] += amount
        return "OK"

    @property
    def total(self) -> int:
        return sum(self.pools)

    def pool_shares(self) -> list[float] | None:
        t = self.total
        if t == 0:
            return None
        return [p / t for p in self.pools]

    def indicative_multiplier(self, outcome: int, extra: int = 0) -> float | None:
        """Gross return per yip if `outcome` wins and `extra` more is staked on it now (display only)."""
        w = self.pools[outcome] + extra
        if w == 0:
            return None
        t = self.total + extra
        lose = t - w
        rake = (lose if self.rake_base == "losing" else t) * self.rake_bps // 10_000
        return (t - rake) / w

    # --- settlement ----------------------------------------------------------------------------------
    def _refund_all(self, reason: str, outcome_valid: bool = True) -> Settlement:
        pay: dict[str, int] = {}
        for s in self.stakes:
            pay[s.participant] = pay.get(s.participant, 0) + s.amount
        return Settlement("VOID", reason, pay, 0, 0, self.total, outcome_valid)

    def settle(self, resolution: int | str) -> Settlement:
        total = self.total
        if resolution in (CANCELLED, INVALID):
            return self._refund_all(str(resolution), outcome_valid=False)
        w = int(resolution)
        if not 0 <= w < self.n_outcomes:
            raise ValueError("bad resolution")
        win_pool = self.pools[w]
        if total == 0:
            return Settlement("VOID", "NO_STAKES", {}, 0, 0, 0)
        if win_pool == 0:
            if self.no_winner_policy == "refund":
                return self._refund_all("NO_WINNING_STAKE")
            return Settlement("RESOLVED", "NO_WINNING_STAKE_TO_OPERATOR", {}, 0, total, total)
        lose_pool = total - win_pool
        if lose_pool == 0:
            return self._refund_all("NO_LOSING_STAKE")

        base = lose_pool if self.rake_base == "losing" else total
        rake = base * self.rake_bps // 10_000
        dist = total - rake

        agg: dict[str, int] = {}
        first_seq: dict[str, int] = {}
        for s in self.stakes:
            if s.outcome == w:
                agg[s.participant] = agg.get(s.participant, 0) + s.amount
                first_seq.setdefault(s.participant, s.seq)
        pay: dict[str, int] = {}
        rems: list[tuple[int, int, str]] = []
        for pid, st in agg.items():
            q, r = divmod(dist * st, win_pool)
            pay[pid] = q
            rems.append((-r, first_seq[pid], pid))
        residual = dist - sum(pay.values())
        assert 0 <= residual < max(1, len(agg))
        to_operator = 0
        if self.residual_policy == "largest_remainder":
            rems.sort()
            for _, _, pid in rems[:residual]:
                pay[pid] += 1
        elif self.residual_policy == "operator":
            to_operator = residual
        else:
            raise ValueError("unknown residual policy")
        st = Settlement("RESOLVED", "WINNER", pay, rake, to_operator, total)
        assert st.conserved()
        return st
