import random
import unittest
from fractions import Fraction

from yapbet_sim.mechanisms.clob import SHARE_YIP, CLOBMarket
from yapbet_sim.mechanisms.fixed_odds import FixedOddsMarket
from yapbet_sim.mechanisms.wagering import quad_score, to_bps, wswm_payouts


class CLOB(unittest.TestCase):
    def test_conservation(self):
        rng = random.Random(3)
        for _ in range(200):
            m = CLOBMarket()
            paid_in = {}
            for _ in range(rng.randint(0, 20)):
                t = f"t{rng.randint(0, 5)}"
                f, p, r = m.place(t, rng.randrange(2), rng.randint(1, 99) * 10_000, rng.randint(1, 50), 0.5)
                paid_in[t] = paid_in.get(t, 0) + p + r
            refunds = m.close()
            yes = rng.random() < 0.5
            pay = m.settle(yes)
            self.assertEqual(sum(paid_in.values()), sum(refunds.values()) + m.matched_sets * SHARE_YIP)
            self.assertEqual(sum(pay.values()), m.matched_sets * SHARE_YIP)

    def test_no_counterparty_no_trade(self):
        m = CLOBMarket()
        m.place("a", 1, 600_000, 10, 0.1)
        m.place("b", 1, 700_000, 10, 0.2)        # same side: never matches
        self.assertEqual(m.matched_sets, 0)
        self.assertEqual(m.close(), {"a": 6_000_000, "b": 7_000_000})


class FixedOdds(unittest.TestCase):
    def test_liability_cap(self):
        m = FixedOddsMarket([0.5, 0.5], overround_bps=0, liability_cap=10)
        self.assertEqual(m.place("a", 0, 10, 0.1), "OK")       # odds 2.0: liability if 0 wins = 20-10 = 10
        self.assertEqual(m.place("b", 0, 1, 0.1), "LIABILITY_CAP")
        self.assertEqual(m.place("c", 1, 5, 0.1), "OK")        # balancing bet reduces liability
        self.assertLessEqual(m.worst_liability(), 10)


class Wagering(unittest.TestCase):
    def test_to_bps(self):
        rng = random.Random(5)
        for _ in range(500):
            k = rng.randint(2, 6)
            p = [rng.random() for _ in range(k)]
            b = to_bps(p)
            self.assertEqual(sum(b), 10_000)
            self.assertTrue(all(x >= 1 for x in b))

    def test_budget_balance_and_nonnegative(self):
        rng = random.Random(9)
        for _ in range(500):
            k = rng.randint(2, 4)
            reps = [(f"a{i}", rng.randint(0, 10**9), to_bps([rng.random() for _ in range(k)]))
                    for i in range(rng.randint(1, 12))]
            w = rng.randrange(k)
            pay = wswm_payouts(reps, w)
            m = sum(r[1] for r in reps)
            self.assertEqual(sum(pay.values()), m)
            self.assertTrue(all(v >= 0 for v in pay.values()))
            for a, wager, _ in reps:      # nobody loses more than their wager or gains more than it
                self.assertLessEqual(pay.get(a, 0), 2 * wager + 1)

    def test_truthful_report_maximises_expected_payout(self):
        # realistic wagers (yip); with tiny wagers 1-yip flooring would dominate the score differences
        others = [("b", 100 * 10**6, to_bps([0.3, 0.7])), ("c", 50 * 10**6, to_bps([0.6, 0.4]))]
        belief = Fraction(62, 100)
        def ev(q):
            rep = [("a", 100 * 10**6, [10_000 - q, q])] + others
            return sum(prob * wswm_payouts(rep, w)["a"]
                       for w, prob in ((1, belief), (0, 1 - belief)))
        best = max(range(100, 10_000, 100), key=ev)
        self.assertEqual(best, 6_200)

    def test_score_range(self):
        self.assertEqual(quad_score([10_000, 0], 0), 1)
        self.assertEqual(quad_score([0, 10_000], 0), 0)


if __name__ == "__main__":
    unittest.main()
