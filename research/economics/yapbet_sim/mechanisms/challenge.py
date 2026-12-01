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


# ---------------------------------------------------------------------------------------------------------
# Two-person challenge lifecycle (MVP specification model, D-M1). One named opponent, one acceptance.
#
#   OPEN --accept--> ACCEPTED --resolve(k / not k)--> SETTLED
#     |                 |--resolve(CANCELLED|INVALID)--> VOID_EVENT     (outcome not valid: not scored)
#     |                 '--mutual_cancel (both, before close)--> VOID_MUTUAL (economic void)
#     |--decline (opponent)-----> DECLINED   (economic void)
#     |--withdraw (proposer)----> WITHDRAWN  (economic void)
#     '--expire (t >= accept_deadline)--> EXPIRED (economic void)
#
# Every transition is decided in server sequence order; the first valid operation wins, later conflicting ones
# get "NOT_OPEN" / "NOT_ACCEPTED". Settlement is idempotent: repeating the same resolution returns the same
# payouts; a different resolution after settlement is an error.
# ---------------------------------------------------------------------------------------------------------


class ChallengeError(Exception):
    pass


@dataclass
class TwoPersonChallenge:
    proposer: str
    opponent: str
    outcome: int                   # outcome the proposer backs (binary: 0/1)
    a: int                         # proposer stake, yip
    c: int                         # requested counter-stake, yip (odds a : c, implied q = a/(a+c))
    accept_deadline: float
    close_time: float
    min_stake: int = 1
    state: str = "OPEN"
    filled: int = 0                # opponent's accepted stake F, 1 <= F <= c
    at_risk: int = 0               # A = floor(a * F / c)
    released: dict = field(default_factory=dict)        # refunds already released (unmatched part, voids)
    final: dict | None = None
    resolution: object = None
    _cancel_consents: set = field(default_factory=set)

    def __post_init__(self):
        if self.proposer == self.opponent:
            raise ChallengeError("proposer and opponent must differ")
        if min(self.a, self.c) < max(1, self.min_stake):
            raise ChallengeError("stakes below minimum")
        if not self.accept_deadline <= self.close_time:
            raise ChallengeError("acceptance deadline after close")

    @property
    def implied_q(self) -> float:
        return self.a / (self.a + self.c)

    def escrowed(self) -> int:
        return self.a + self.filled

    def _release(self, who: str, v: int) -> None:
        if v:
            self.released[who] = self.released.get(who, 0) + v

    def accept(self, who: str, amount: int, t: float) -> str:
        if self.state != "OPEN":
            return "NOT_OPEN"
        if who != self.opponent:
            return "NOT_OPPONENT"
        if t >= self.accept_deadline:
            return "EXPIRED"
        if not self.min_stake <= amount <= self.c:
            return "BAD_AMOUNT"
        at_risk = self.a * amount // self.c
        if at_risk < 1:
            return "TOO_SMALL"            # the proposer would risk nothing
        self.filled, self.at_risk, self.state = amount, at_risk, "ACCEPTED"
        self._release(self.proposer, self.a - at_risk)       # unmatched part released immediately
        return "OK"

    def _void_open(self, new_state: str) -> str:
        if self.state != "OPEN":
            return "NOT_OPEN"
        self.state = new_state
        self._release(self.proposer, self.a)
        self.final = dict(self.released)
        return "OK"

    def decline(self, who: str, t: float) -> str:
        return "NOT_OPPONENT" if who != self.opponent else self._void_open("DECLINED")

    def withdraw(self, who: str, t: float) -> str:
        return "NOT_PROPOSER" if who != self.proposer else self._void_open("WITHDRAWN")

    def expire(self, t: float) -> str:
        return "NOT_DUE" if t < self.accept_deadline else self._void_open("EXPIRED")

    def mutual_cancel(self, who: str, t: float) -> str:
        if self.state != "ACCEPTED":
            return "NOT_ACCEPTED"
        if t >= self.close_time:
            return "CLOSED"               # after close only the resolver can cancel (event void)
        if who not in (self.proposer, self.opponent):
            return "NOT_PARTY"
        self._cancel_consents.add(who)
        if self._cancel_consents == {self.proposer, self.opponent}:
            self.state = "VOID_MUTUAL"
            self._release(self.proposer, self.at_risk)
            self._release(self.opponent, self.filled)
            self.final = dict(self.released)
        return "OK"

    def resolve(self, resolution) -> dict:
        """Resolver's decision. Returns total payouts per party (including earlier releases)."""
        if self.final is not None and self.state in ("SETTLED", "VOID_EVENT"):
            if resolution != self.resolution:
                raise ChallengeError("already resolved differently")
            return dict(self.final)
        if self.state == "OPEN":
            self.expire(max(self.accept_deadline, self.close_time))
        if self.state != "ACCEPTED":
            # already an economic void: stakes were returned; record the event result for scoring
            if self.resolution is not None and resolution != self.resolution:
                raise ChallengeError("already resolved differently")
            self.resolution = resolution
            return dict(self.final)
        pot = self.at_risk + self.filled
        if resolution in ("CANCELLED", "INVALID"):
            self.state = "VOID_EVENT"
            self._release(self.proposer, self.at_risk)
            self._release(self.opponent, self.filled)
        else:
            self.state = "SETTLED"
            self._release(self.proposer if resolution == self.outcome else self.opponent, pot)
        self.resolution = resolution
        self.final = dict(self.released)
        assert sum(self.final.values()) == self.escrowed()
        return dict(self.final)

    @property
    def outcome_scored(self) -> bool:
        """Forecasts count for reputation once the event resolves to a valid outcome, whatever happened to
        the stakes; never when the event is cancelled or invalid."""
        return self.resolution is not None and self.resolution not in ("CANCELLED", "INVALID")
