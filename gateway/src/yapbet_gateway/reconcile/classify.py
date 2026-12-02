"""Reserve reconciliation, the pure part (accounting §9.4 steps 4–5; vectors LED-06…09, LED-16, LED-17, LED-25).

Inputs: the consistent cut at height ``H`` (balance and nonce of every reserve address, all answered at ``H``) and
one ledger snapshot (cursor ``C``, mirror ``M = Q20(H)``, expected nonces ``E_a = Q21(a, min(H, C))``, the recorded
but unposted transactions up to ``min(H, C)``, the foreign recorded outbound transactions, and the own open intents
with their attempts). Output: the classification and the run row's figures.

* ``B = Σ_a balance(a, H)``;
* *observed, not yet posted*: exact effect each (inbound ``+amount``; outbound ``−(amount + fee)``; internal ``−fee``),
  ``U = Σ``; a recorded outbound transaction from R that is the final transaction of no intent is **foreign** and
  not in ``U``;
* *unobserved* nonces ``E_a ≤ n < N_a``: an own intent at ``(a, n)`` contributes ``[min_i, max_i]`` over its attempts;
  a nonce without one is an **unexplained** outbound transaction; inbound transfers above the cursor are unknown,
  so ``explained_high`` is unbounded when ``C < H``;
* pending attempts whose nonce is not consumed at ``H`` contribute 0 (the nonce decides);
* ``explained_low = M + U + Σ min``, ``explained_high = M + U + Σ max`` (``None`` if ``C < H``).

Classification, first match: ``INCONCLUSIVE`` (no consistent cut) → ``SHORTFALL`` (foreign, unexplained nonce, or
``B < explained_low``) → ``SURPLUS`` (``B > explained_high``, bounded) → ``INCONCLUSIVE`` (anything unposted or
unobserved, the node's nonce behind the recorded transactions, or a stalled chain) → ``PASS`` (everything up to
``H`` posted, ``C ≥ H``, ``B = M``, ``N_a = E_a`` for every address).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from yapbet_gateway.schema import ReconcileResult

MAX_UNOBSERVED_NONCES = 10_000  # per address; beyond that every nonce is unexplained (bounded work)


class Cause(StrEnum):
    NO_CONSISTENT_CUT = "NO_CONSISTENT_CUT"
    CHAIN_UNAVAILABLE = "CHAIN_UNAVAILABLE"
    CURSOR_BELOW_CUT = "CURSOR_BELOW_CUT"
    UNPOSTED = "UNPOSTED"
    UNOBSERVED_NONCES = "UNOBSERVED_NONCES"
    FOREIGN_TX = "FOREIGN_TX"
    UNEXPLAINED_NONCE = "UNEXPLAINED_NONCE"
    NONCE_BEHIND_RECORDS = "NONCE_BEHIND_RECORDS"
    CHAIN_STALLED = "CHAIN_STALLED"
    BELOW_EXPLAINED = "BELOW_EXPLAINED"
    ABOVE_EXPLAINED = "ABOVE_EXPLAINED"


@dataclass(frozen=True, slots=True)
class AddressObs:
    address: str
    role: str
    balance: int
    nonce: int
    exists: bool
    height: int


@dataclass(frozen=True, slots=True)
class Cut:
    height: int
    last_block_time_ms: int
    addresses: tuple[AddressObs, ...]
    attempts: int

    @property
    def balance(self) -> int:
        return sum(a.balance for a in self.addresses)


@dataclass(frozen=True, slots=True)
class RecordedTx:
    """A recorded (``chain_tx``) reserve transaction without a posting."""

    yap_tx_id: str
    height: int
    op: str
    sender: str
    recipient: str | None
    amount: int
    fee: int
    nonce: int
    from_reserve: bool
    to_reserve: bool
    own: bool  # the final transaction of an own intent
    waiting_second_node: bool = False  # DEP-4 deposit still SEEN

    @property
    def kind(self) -> str:
        if self.from_reserve and self.to_reserve:
            return "INTERNAL"
        return "OUTBOUND" if self.from_reserve else "INBOUND"

    @property
    def effect(self) -> int:
        if not self.from_reserve:
            return self.amount
        if self.to_reserve:
            return -self.fee
        return -(self.amount + self.fee)

    @property
    def foreign(self) -> bool:
        return self.from_reserve and not self.own


@dataclass(frozen=True, slots=True)
class OwnAttempt:
    """One signed attempt of an open own intent (status ``SIGNED``, ``BROADCAST`` or ``UNKNOWN``)."""

    sender: str
    nonce: int
    op: str
    amount: int
    fee: int
    to_reserve: bool

    @property
    def effect(self) -> int:
        return -self.fee if self.to_reserve else -(self.amount + self.fee)


@dataclass(frozen=True, slots=True)
class Snapshot:
    cursor_height: int
    mirror: int  # Q20(H)
    expected_nonces: dict[str, int]  # Q21(a, min(H, C))
    unposted: tuple[RecordedTx, ...]  # height <= min(H, C), no posting (foreign ones included)
    open_attempts: tuple[OwnAttempt, ...]


@dataclass
class Classification:
    result: ReconcileResult
    cut_height: int | None
    chain_balance: int | None
    mirror_balance: int | None
    explained_low: int | None
    explained_high: int | None
    causes: list[Cause] = field(default_factory=list)
    failures: list[dict[str, Any]] = field(default_factory=list)

    @property
    def ok(self) -> bool | None:
        return {ReconcileResult.PASS: True, ReconcileResult.INCONCLUSIVE: None}.get(self.result, False)


def no_cut(cause: Cause, attempts: list[dict[str, Any]]) -> Classification:
    return Classification(
        ReconcileResult.INCONCLUSIVE,
        None,
        None,
        None,
        None,
        None,
        causes=[cause],
        failures=[{"type": "cause", "cause": cause.value}, *attempts],
    )


def classify(cut: Cut, snap: Snapshot, *, stale: bool = False) -> Classification:
    h, c = cut.height, snap.cursor_height
    b, m = cut.balance, snap.mirror
    failures: list[dict[str, Any]] = [
        {
            "type": "cut",
            "address": a.address,
            "role": a.role,
            "balance": a.balance,
            "nonce": a.nonce,
            "exists": a.exists,
            "height": a.height,
        }
        for a in cut.addresses
    ]
    causes: list[Cause] = []

    foreign = [t for t in snap.unposted if t.foreign]
    unposted = [t for t in snap.unposted if not t.foreign]
    u = sum(t.effect for t in unposted)
    for t in unposted:
        failures.append(
            {
                "type": "unposted",
                "tx_id": t.yap_tx_id,
                "height": t.height,
                "kind": t.kind,
                "effect": t.effect,
                "waiting_second_node": t.waiting_second_node,
            }
        )
    for t in foreign:
        failures.append(
            {
                "type": "foreign",
                "tx_id": t.yap_tx_id,
                "height": t.height,
                "sender": t.sender,
                "nonce": t.nonce,
                "kind": t.kind,
                "amount": t.amount,
                "fee": t.fee,
            }
        )
    if unposted:
        causes.append(Cause.UNPOSTED)
    if foreign:
        causes.append(Cause.FOREIGN_TX)

    attempts: dict[tuple[str, int], list[int]] = {}
    for a in snap.open_attempts:
        attempts.setdefault((a.sender, a.nonce), []).append(a.effect)
    sum_low = sum_high = 0
    unexplained: list[tuple[str, int]] = []
    unobserved = False
    nonce_behind = False
    for obs in cut.addresses:
        expected = snap.expected_nonces.get(obs.address, 0)
        if obs.nonce < expected:
            nonce_behind = True
            failures.append(
                {"type": "nonce_behind", "address": obs.address, "node_nonce": obs.nonce, "recorded_nonce": expected}
            )
            continue
        if obs.nonce == expected:
            continue
        unobserved = True
        span = range(expected, min(obs.nonce, expected + MAX_UNOBSERVED_NONCES))
        for n in span:
            effects = attempts.get((obs.address, n))
            if effects:
                sum_low += min(effects)
                sum_high += max(effects)
                failures.append(
                    {
                        "type": "unobserved_own",
                        "address": obs.address,
                        "nonce": n,
                        "low": min(effects),
                        "high": max(effects),
                    }
                )
            else:
                unexplained.append((obs.address, n))
        if obs.nonce > span.stop:
            unexplained.extend((obs.address, n) for n in range(span.stop, span.stop + 1))
    for addr, n in unexplained:
        failures.append({"type": "unexplained_nonce", "address": addr, "nonce": n})
    if unobserved:
        causes.append(Cause.UNOBSERVED_NONCES)
    if unexplained:
        causes.append(Cause.UNEXPLAINED_NONCE)
    if nonce_behind:
        causes.append(Cause.NONCE_BEHIND_RECORDS)
    if c < h:
        causes.append(Cause.CURSOR_BELOW_CUT)
        failures.append({"type": "cursor", "cursor_height": c, "cut_height": h})

    low = m + u + sum_low
    high = m + u + sum_high if c >= h else None

    if foreign or unexplained or b < low:
        if b < low:
            causes.append(Cause.BELOW_EXPLAINED)
        result = ReconcileResult.SHORTFALL
    elif high is not None and b > high:
        causes.append(Cause.ABOVE_EXPLAINED)
        result = ReconcileResult.SURPLUS
    elif unposted or unobserved or nonce_behind or c < h or b != m or stale:
        if stale:
            causes.append(Cause.CHAIN_STALLED)
        result = ReconcileResult.INCONCLUSIVE
    else:
        result = ReconcileResult.PASS
    failures.insert(0, {"type": "causes", "causes": [x.value for x in causes]})
    return Classification(result, h, b, m, low, high, causes=causes, failures=failures)
