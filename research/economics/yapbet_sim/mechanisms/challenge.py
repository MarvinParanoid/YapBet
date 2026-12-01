"""Peer-to-peer challenge ("I stake a YAP that X; who puts up c against it?"), exact integer settlement.

The proposer backs outcome k with stake `a` and asks for a total counter-stake `c` on "not k". The implied
probability of the offer is q = a / (a + c). Takers fill the counter-stake first-come until `c` is reached or
the market closes. Everything is fully escrowed; the operator never takes a side.

With filled counter-stake F (0 <= F <= c):
    proposer at risk   A = floor(a * F / c);   proposer refund a - A at settlement (unmatched part)
    if k wins:          proposer receives A + F (plus the refund)
    if k loses:         each taker j receives f_j + floor(A * f_j / F), residual (< #takers yip) by largest
                        remainder, ties by fill order
    F == 0:             void (nobody accepted): proposer refunded in full
    CANCELLED/INVALID:  everyone refunded in full

Every matched yip is backed by escrow, so the sum of payouts equals the sum of escrowed stakes exactly.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class ChallengeMarket:
    close_time: float = 1.0
    proposer: str | None = None
    outcome: int | None = None
    a: int = 0
    c: int = 0
    fills: list[tuple[str, int]] = field(default_factory=list)

    @property
    def filled(self) -> int:
        return sum(f for _, f in self.fills)

    @property
    def implied_q(self) -> float | None:
        return None if self.proposer is None else self.a / (self.a + self.c)

    def propose(self, who: str, outcome: int, a: int, c: int, time: float) -> str:
        if self.proposer is not None:
            return "ALREADY_PROPOSED"
        if time >= self.close_time or a < 1 or c < 1:
            return "REJECTED"
        self.proposer, self.outcome, self.a, self.c = who, outcome, a, c
        return "OK"

    def accept(self, who: str, amount: int, time: float) -> int:
        """Returns yip actually filled (0 if rejected)."""
        if self.proposer is None or who == self.proposer or time >= self.close_time or amount < 1:
            return 0
        x = min(amount, self.c - self.filled)
        if x <= 0:
            return 0
        self.fills.append((who, x))
        return x

    def total_escrow(self) -> int:
        return self.a + self.filled

    def settle(self, resolution) -> tuple[str, dict[str, int]]:
        pay: dict[str, int] = {}

        def add(p, v):
            if v:
                pay[p] = pay.get(p, 0) + v

        if self.proposer is None:
            return "NO_PROPOSAL", {}
        F = self.filled
        if resolution in ("CANCELLED", "INVALID") or F == 0:
            add(self.proposer, self.a)
            for t, f in self.fills:
                add(t, f)
            return ("VOID_UNMATCHED" if F == 0 else str(resolution)), pay
        A = self.a * F // self.c
        add(self.proposer, self.a - A)                 # unmatched part of the proposer's stake
        if resolution == self.outcome:
            add(self.proposer, A + F)
        else:
            shares = [(t, f, divmod(A * f, F)) for t, f in self.fills]
            for t, f, (qt, _) in shares:
                add(t, f + qt)
            residual = A - sum(qt for _, _, (qt, _) in shares)
            order = sorted(range(len(shares)), key=lambda i: (-shares[i][2][1], i))
            for i in order[:residual]:
                add(shares[i][0], 1)
        assert sum(pay.values()) == self.total_escrow()
        return "SETTLED", pay
