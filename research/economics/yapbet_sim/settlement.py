"""Off-chain accounting and exactly-once on-chain transfers with ordinary YapChain Transfers.

Two pieces, both research models:

`Ledger` — a double-entry ledger of integer yip. Every posting is a list of (account, delta) summing to zero,
applied atomically under a unique idempotency key; replaying a key with identical entries is a no-op, with
different entries is an error. Accounts named `user:*` and `market:*` may never go negative.

`Outbox` — sends transfers from one operator-controlled address (the reserve). Exactly-once rests on one
protocol fact (protocol.md §6.4): for a given sender, a nonce is consumed by at most one successful tx and
the history answers `executed(sender, nonce)`. The outbox therefore binds each intent to one nonce *forever*
(persisted before signing) and, when a signed tx's validity window has closed in a final block without that
nonce being executed, re-signs the *same* intent with the *same* nonce. At most one tx per nonce can execute,
so an intent can never be paid twice; it is retried until paid, so it is paid at least once while the
reserve stays solvent. `NaiveOutbox` re-sends on a timeout with a fresh nonce and is used to show the
double-payment failure mode.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field

from .chain import OK, Chain, Transfer, required_fee


class LedgerError(Exception):
    pass


@dataclass
class Ledger:
    balances: dict[str, int] = field(default_factory=dict)
    journal: dict[object, tuple[tuple[str, int], ...]] = field(default_factory=dict)

    def post(self, key: object, entries: list[tuple[str, int]]) -> bool:
        """Apply atomically. Returns False if `key` was already applied with identical entries."""
        norm = tuple(sorted(entries))
        if key in self.journal:
            if self.journal[key] != norm:
                raise LedgerError(f"idempotency key reused with different entries: {key!r}")
            return False
        if sum(d for _, d in entries) != 0:
            raise LedgerError("unbalanced posting")
        new = dict(self.balances)
        for acct, d in entries:
            new[acct] = new.get(acct, 0) + d
            if new[acct] < 0 and acct.split(":")[0] in ("user", "market", "pending"):
                raise LedgerError(f"negative balance on {acct}")
        self.balances = new
        self.journal[key] = norm
        return True

    def total(self, prefix: str = "") -> int:
        return sum(v for a, v in self.balances.items() if a.startswith(prefix))


@dataclass
class Intent:
    key: object
    to: str
    amount: int
    nonce: int | None = None
    tx: Transfer | None = None
    state: str = "PLANNED"        # PLANNED -> SIGNED -> FINAL   (or REJECTED at planning)
    attempts: int = 0
    final_at: int | None = None


@dataclass
class Network:
    """Lossy, delaying mempool in front of a final chain. Blocks are final when produced."""

    chain: Chain
    rng: random.Random
    drop_prob: float = 0.0
    max_delay_ms: int = 0
    pending: list[tuple[int, Transfer]] = field(default_factory=list)   # (eligible_at_ms, tx)

    def submit(self, tx: Transfer, now: int) -> None:
        if self.rng.random() < self.drop_prob:
            return
        delay = self.rng.randrange(self.max_delay_ms + 1) if self.max_delay_ms else 0
        self.pending.append((now + delay, tx))

    def restart(self) -> None:
        """Mempool is in memory only: a node restart forgets it."""
        self.pending.clear()

    def produce_block(self, now: int) -> None:
        self.chain.time_ms = now
        progress = True
        while progress:
            progress = False
            keep = []
            for eligible, tx in sorted(self.pending, key=lambda p: (p[1].sender, p[1].nonce, p[1].tx_id)):
                if eligible > now:
                    keep.append((eligible, tx))
                    continue
                code = self.chain.check(tx)
                if code == OK:
                    self.chain.execute(tx)
                    progress = True
                elif code == "ERR_NONCE" and tx.nonce > self.chain.nonces.get(tx.sender, 0):
                    keep.append((eligible, tx))                 # future nonce: wait in mempool
                elif code == "ERR_INSUFFICIENT_FUNDS":
                    keep.append((eligible, tx))                 # may become valid if the reserve is topped up
                # anything else (expired, stale nonce, ...) is evicted
            self.pending = keep


@dataclass
class Outbox:
    chain: Chain
    sender: str
    ttl_ms: int = 600_000
    intents: dict[object, Intent] = field(default_factory=dict)   # persisted
    order: list[object] = field(default_factory=list)            # persisted
    next_nonce: int = 0                                           # persisted
    _ids: int = 0

    def plan(self, key: object, to: str, amount: int) -> Intent:
        if key in self.intents:
            it = self.intents[key]
            if (it.to, it.amount) != (to, amount):
                raise LedgerError(f"conflicting re-plan for {key!r}")
            return it
        it = Intent(key, to, amount)
        if amount < 1 or to == self.sender:
            it.state = "REJECTED"            # protocol S8: amount >= 1 and to != sender; settle in ledger only
        self.intents[key] = it
        self.order.append(key)
        return it

    def _sign(self, it: Intent, now: int) -> None:
        creates = not self.chain.exists(it.to)        # accounts are never deleted (protocol.md §7.4)
        self._ids += 1
        it.attempts += 1
        it.tx = Transfer(f"{it.key}#{it.attempts}", self.sender, it.nonce, required_fee(creates), it.to,
                         it.amount, now + self.ttl_ms)
        it.state = "SIGNED"

    def step(self, net: Network, now: int, crash_before_broadcast: bool = False) -> None:
        # 1. reconcile against final history
        for key in self.order:
            it = self.intents[key]
            if it.state != "SIGNED":
                continue
            ex = self.chain.executed.get((self.sender, it.nonce))
            if ex is not None:
                if ex != it.tx.tx_id and not ex.startswith(f"{it.key}#"):
                    raise LedgerError("nonce consumed by a foreign tx: reserve key compromised?")
                it.state = "FINAL"
                it.final_at = now
            elif self.chain.time_ms > it.tx.expires_at_ms:
                self._sign(it, now)                     # same intent, same nonce, fresh window
        # 2. bind planned intents to nonces (persist first), then sign
        for key in self.order:
            it = self.intents[key]
            if it.state == "PLANNED":
                it.nonce = self.next_nonce
                self.next_nonce += 1
                self._sign(it, now)
        if crash_before_broadcast:
            return
        # 3. (re)broadcast every signed, unexpired tx; identical bytes are harmless
        for key in self.order:
            it = self.intents[key]
            if it.state == "SIGNED" and it.tx.expires_at_ms >= now:
                net.submit(it.tx, now)

    def unfinished(self) -> list[Intent]:
        return [self.intents[k] for k in self.order if self.intents[k].state in ("PLANNED", "SIGNED")]


@dataclass
class NaiveOutbox(Outbox):
    """Anti-pattern: if a payout is not seen within `timeout_ms`, send it again with the next free nonce."""

    timeout_ms: int = 120_000
    sent_at: dict[object, int] = field(default_factory=dict)
    extra: dict[object, list[Transfer]] = field(default_factory=dict)

    def step(self, net: Network, now: int, crash_before_broadcast: bool = False) -> None:
        for key in self.order:
            it = self.intents[key]
            if it.state == "PLANNED":
                it.nonce = self.next_nonce
                self.next_nonce += 1
                self._sign(it, now)
                self.sent_at[key] = now
                net.submit(it.tx, now)
            elif it.state == "SIGNED":
                if any(self.chain.executed.get((self.sender, t.nonce)) == t.tx_id
                       for t in [it.tx] + self.extra.get(key, [])):
                    it.state = "FINAL"
                elif now - self.sent_at[key] > self.timeout_ms:
                    self._ids += 1
                    tx = Transfer(f"{key}#r{self._ids}", self.sender, self.next_nonce, it.tx.fee, it.to,
                                  it.amount, now + self.ttl_ms)
                    self.next_nonce += 1
                    self.extra.setdefault(key, []).append(tx)
                    self.sent_at[key] = now
                    net.submit(tx, now)


def paid_count(chain: Chain, sender: str, key: object) -> int:
    """How many executed txs from `sender` carry intent `key` (ground truth from chain history)."""
    prefix = f"{key}#"
    return sum(1 for (s, _), txid in chain.executed.items() if s == sender and txid.startswith(prefix))


def run_payout_scenario(seed: int, n_payouts: int, drop_prob: float, max_delay_ms: int,
                        crash_prob: float, restart_prob: float, naive: bool = False,
                        reserve: int | None = None, new_recipient_frac: float = 0.3,
                        ticks: int = 400, tick_ms: int = 60_000) -> dict:
    """Plan n payouts (twice, to model a repeated settlement run), then drive the outbox under faults."""
    rng = random.Random(seed)
    chain = Chain()
    amounts = [rng.randrange(1, 50) * 1_000_000 for _ in range(n_payouts)]
    recipients = []
    for i in range(n_payouts):
        addr = f"u{i}"
        if rng.random() >= new_recipient_frac:
            chain.credit_genesis(addr, 1)                     # already exists on chain
        recipients.append(addr)
    need = sum(amounts) + sum(required_fee(not chain.exists(r)) for r in recipients)
    # A pooled reserve also holds other users' balances (here: as much again), so it can be drained.
    chain.credit_genesis("reserve", 2 * need if reserve is None else reserve)
    start_total = chain.total() + chain.burned + chain.treasury
    net = Network(chain, random.Random(seed + 1), drop_prob, max_delay_ms)
    ob = (NaiveOutbox if naive else Outbox)(chain, "reserve")
    for _ in range(2):                                        # repeated settlement attempt
        for i in range(n_payouts):
            ob.plan(("m1", recipients[i]), recipients[i], amounts[i])
    now = 0
    for _ in range(ticks):
        now += tick_ms
        ob.step(net, now, crash_before_broadcast=rng.random() < crash_prob)
        if rng.random() < restart_prob:
            net.restart()
        net.produce_block(now)
        if not ob.unfinished() and not net.pending:
            break
    counts = [paid_count(chain, "reserve", ("m1", r)) for r in recipients]
    return {
        "paid_once": sum(c == 1 for c in counts),
        "paid_twice_or_more": sum(c > 1 for c in counts),
        "unpaid": sum(c == 0 for c in counts),
        "overpaid_yip": sum((c - 1) * a for c, a in zip(counts, amounts) if c > 1),
        "attempts": sum(it.attempts for it in ob.intents.values())
        + sum(len(v) for v in getattr(ob, "extra", {}).values()),
        "fees_paid": chain.burned + chain.treasury,
        "conserved": chain.total() + chain.burned + chain.treasury == start_total,
        "nonce_final": chain.nonces.get("reserve", 0),
        "minutes": now // 60_000,
    }


def run_queue_scenario(seed: int, n_markets: int, per_market_escrow: bool, drop_prob: float,
                       max_delay_ms: int, restart_prob: float, max_winners: int = 10,
                       interval_ms: int = 1_800_000, tick_ms: int = 60_000, ticks: int = 6000,
                       ttl_ms: int = 600_000, outage_prob: float = 0.0, outage_ticks: int = 0) -> dict:
    """Settle `n_markets` markets (1..max_winners on-chain payouts each, one every `interval_ms`) either from
    one shared escrow address (one nonce queue) or from one escrow address per market (independent queues).
    Returns per-market latency from settlement to the last final payout and the time markets stay
    partially paid (some winners final, others pending)."""
    rng = random.Random(seed)
    chain = Chain()
    markets = []
    for m in range(n_markets):
        w = rng.randint(1, max_winners)
        pays = [(f"u{m}_{i}", rng.randint(1, 30) * 1_000_000) for i in range(w)]
        for addr, _ in pays:
            chain.credit_genesis(addr, 1)
        markets.append(pays)
    senders = [f"escrow{m}" for m in range(n_markets)] if per_market_escrow else ["escrow"]
    for m, pays in enumerate(markets):
        need = sum(a for _, a in pays) + 1_000 * len(pays)
        chain.credit_genesis(senders[m] if per_market_escrow else "escrow", need)
    net = Network(chain, random.Random(seed + 7), drop_prob, max_delay_ms)
    boxes = {s_: Outbox(chain, s_, ttl_ms=ttl_ms) for s_ in senders}
    planned_at = {}
    now = 0
    outage_left = 0
    for _ in range(ticks):
        now += tick_ms
        if outage_left == 0 and outage_prob and rng.random() < outage_prob:
            outage_left = outage_ticks            # correlated outage: no blocks, no mempool, no submissions
        if outage_left:
            outage_left -= 1
            net.restart()
            continue                              # settlement planning and signing wait for the outage
        for m, pays in enumerate(markets):
            if m not in planned_at and now >= m * interval_ms:
                ob = boxes[senders[m] if per_market_escrow else "escrow"]
                for addr, amt in pays:
                    ob.plan((m, addr), addr, amt)
                planned_at[m] = now
        for ob in boxes.values():
            ob.step(net, now)
        if rng.random() < restart_prob:
            net.restart()
        net.produce_block(now)
        if len(planned_at) == n_markets and not any(ob.unfinished() for ob in boxes.values()) \
                and not net.pending:
            break
    lat, partial = [], []
    unfinished = 0
    for m, pays in enumerate(markets):
        ob = boxes[senders[m] if per_market_escrow else "escrow"]
        fins = [ob.intents[(m, a)].final_at for a, _ in pays]
        if any(f is None for f in fins):
            unfinished += 1
            continue
        lat.append((max(fins) - planned_at[m]) / 60_000)
        partial.append((max(fins) - min(fins)) / 60_000)
    lat.sort()
    partial.sort()
    p95 = lambda v: v[min(len(v) - 1, int(0.95 * len(v)))] if v else None
    paid_twice = sum(1 for k in (k for ob in boxes.values() for k in ob.intents)
                     if paid_count(chain, senders[k[0]] if per_market_escrow else "escrow", k) > 1)
    return {"latency_mean_min": sum(lat) / len(lat) if lat else None, "latency_p95_min": p95(lat),
            "partial_mean_min": sum(partial) / len(partial) if partial else None,
            "partial_p95_min": p95(partial), "unfinished_markets": unfinished, "paid_twice": paid_twice,
            "escrow_addresses": len(senders)}
