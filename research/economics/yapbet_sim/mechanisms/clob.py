"""Binary central limit order book with complete-set matching (integer prices).

A share pays SHARE_YIP yip if its side wins. Prices are integer yip per share in ticks of `tick` yip,
1 <= price <= SHARE_YIP - 1. Two order books hold *bids* only: YES bids and NO bids. A YES bid at a and a
NO bid at c cross when a + c >= SHARE_YIP; the pair mints one complete set per share. Execution price is
the resting order's price; the aggressor pays SHARE_YIP - resting price and any price improvement stays
with the aggressor (it was escrowed at its own limit and the difference is refunded).

Collateral: each order escrows price * qty when placed; unfilled remainder is refunded at close.
The operator never takes the other side, so its liability is zero; every matched share is fully backed.
"""

from __future__ import annotations

from dataclasses import dataclass, field

SHARE_YIP = 1_000_000


@dataclass
class Order:
    seq: int
    trader: str
    side: int          # 1 = YES, 0 = NO
    price: int         # yip per share
    qty: int           # shares remaining


@dataclass
class CLOBMarket:
    tick: int = 10_000
    close_time: float = 1.0
    books: dict[int, list[Order]] = field(default_factory=lambda: {0: [], 1: []})
    positions: dict[str, list[int]] = field(default_factory=dict)   # [NO, YES] shares
    escrow: dict[str, int] = field(default_factory=dict)            # yip currently locked in resting orders
    matched_sets: int = 0
    n_orders: int = 0
    n_fills: int = 0
    last_price_yes: int | None = None
    _seq: int = 0

    def _best(self, side: int) -> Order | None:
        b = self.books[side]
        return b[0] if b else None

    def _insert(self, o: Order) -> None:
        b = self.books[o.side]
        i = 0
        while i < len(b) and (b[i].price > o.price or (b[i].price == o.price and b[i].seq < o.seq)):
            i += 1
        b.insert(i, o)

    def place(self, trader: str, side: int, price: int, qty: int, time: float) -> tuple[int, int, int]:
        """Returns (filled_shares, yip_paid_for_fills, yip_escrowed_for_remainder)."""
        if time >= self.close_time or qty <= 0:
            return 0, 0, 0
        price = max(self.tick, min(SHARE_YIP - self.tick, price // self.tick * self.tick))
        self.n_orders += 1
        o = Order(self._seq, trader, side, price, qty)
        self._seq += 1
        filled = paid = 0
        opp = 1 - side
        while o.qty > 0:
            best = self._best(opp)
            if best is None or best.price + o.price < SHARE_YIP:
                break
            if best.trader == trader:          # self-trade prevention: stop matching
                break
            n = min(o.qty, best.qty)
            exec_price = SHARE_YIP - best.price            # aggressor's price
            best.qty -= n
            o.qty -= n
            self.escrow[best.trader] -= best.price * n     # resting escrow converts into backing
            pos_r = self.positions.setdefault(best.trader, [0, 0])
            pos_r[opp] += n
            pos_a = self.positions.setdefault(trader, [0, 0])
            pos_a[side] += n
            self.matched_sets += n
            filled += n
            paid += exec_price * n
            self.n_fills += 1
            self.last_price_yes = exec_price if side == 1 else best.price
            if best.qty == 0:
                self.books[opp].pop(0)
        rested = 0
        if o.qty > 0:
            rested = o.price * o.qty
            self.escrow[trader] = self.escrow.get(trader, 0) + rested
            self._insert(o)
        return filled, paid, rested

    def mid_yes(self) -> float | None:
        by, bn = self._best(1), self._best(0)
        if by and bn:
            return (by.price + (SHARE_YIP - bn.price)) / 2 / SHARE_YIP
        if self.last_price_yes is not None:
            return self.last_price_yes / SHARE_YIP
        return None

    def close(self) -> dict[str, int]:
        """Cancel resting orders; returns refunds per trader."""
        refunds = {t: v for t, v in self.escrow.items() if v > 0}
        self.books = {0: [], 1: []}
        self.escrow = {}
        return refunds

    def settle(self, yes_wins: bool) -> dict[str, int]:
        w = 1 if yes_wins else 0
        return {t: p[w] * SHARE_YIP for t, p in self.positions.items() if p[w] > 0}
