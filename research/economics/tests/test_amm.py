import random
import unittest
from math import log, prod

from yapbet_sim.mechanisms.cpmm import CPMMMarket
from yapbet_sim.mechanisms.lmsr import LMSRMarket

YAP = 1_000_000


class LMSR(unittest.TestCase):
    def test_prices_and_bound(self):
        rng = random.Random(7)
        for _ in range(60):
            k = rng.randint(2, 5)
            m = LMSRMarket(k, b=rng.choice([5, 50, 500]) * YAP)
            self.assertAlmostEqual(sum(m.prices()), 1.0, places=12)
            self.assertAlmostEqual(m.max_loss, m.b * log(k), delta=2)
            for _ in range(rng.randint(1, 30)):
                j = rng.randrange(k)
                if rng.random() < 0.7:
                    m.buy(f"t{rng.randint(0, 3)}", j, m.shares_for_budget(j, rng.randint(1, 200) * YAP), 0.5)
                else:
                    t = f"t{rng.randint(0, 3)}"
                    pos = m.positions.get(t)
                    if pos and pos[j]:
                        m.sell(t, j, rng.randint(1, pos[j]), 0.5)
            for w in range(k):
                self.assertGreaterEqual(m.maker_pnl(w), -m.max_loss)       # loss <= b ln K
                self.assertLessEqual(m.q[w], m.cash_in - m.cash_out + m.max_loss)  # collateral suffices

    def test_round_trip_never_profits(self):
        m = LMSRMarket(2, b=20 * YAP)
        x = m.shares_for_budget(1, 7 * YAP)
        paid = m.buy("a", 1, x, 0.1)
        self.assertLessEqual(paid, 7 * YAP)
        self.assertLessEqual(m.sell("a", 1, x, 0.2), paid)

    def test_closed_form_matches_quote(self):
        m = LMSRMarket(3, b=10 * YAP)
        x = m.shares_for_budget(0, 4 * YAP)
        self.assertLessEqual(m.quote_buy(0, x), 4 * YAP)
        self.assertGreater(m.quote_buy(0, x + 1), 4 * YAP)


class CPMM(unittest.TestCase):
    def test_invariants(self):
        rng = random.Random(11)
        for _ in range(100):
            k = rng.randint(2, 5)
            m = CPMMMarket(k, funding=rng.choice([1, 10, 100]) * YAP, fee_bps=rng.choice([0, 100]))
            for _ in range(rng.randint(1, 25)):
                j = rng.randrange(k)
                t = f"t{rng.randint(0, 3)}"
                before = prod(m.r)
                if rng.random() < 0.7:
                    m.buy(t, j, rng.randint(1, 100) * YAP, 0.5)
                else:
                    pos = m.positions.get(t)
                    if pos and pos[j]:
                        m.sell(t, j, m.max_sell_value(j, pos[j]) // 2, 0.5)
                self.assertGreaterEqual(prod(m.r), before)
                self.assertTrue(m.outstanding_sets_check())
            for w in range(k):
                pay, lp = m.settle(w)
                self.assertEqual(sum(pay.values()) + lp, m.collateral)
                self.assertGreaterEqual(lp, 0)                               # LP loss <= funding

    def test_round_trip(self):
        m = CPMMMarket(2, funding=10 * YAP)
        got = m.buy("a", 1, 5 * YAP, 0.1)
        v = m.max_sell_value(1, got)
        self.assertLessEqual(v, 5 * YAP)


if __name__ == "__main__":
    unittest.main()
