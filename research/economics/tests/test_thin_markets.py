import random
import unittest

from yapbet_sim.mechanisms.challenge import ChallengeMarket
from yapbet_sim.model import PopulationConfig
from yapbet_sim.runner import MarketConfig, MechParams, run_market


class ChallengeTests(unittest.TestCase):
    def test_full_and_partial_fill(self):
        m = ChallengeMarket()
        m.propose("ann", 1, 30, 10, 0.1)          # 75 % offer: 30 against 10
        self.assertEqual(m.accept("ann", 5, 0.2), 0)   # no self-acceptance
        self.assertEqual(m.accept("bob", 4, 0.2), 4)
        self.assertEqual(m.accept("cat", 9, 0.3), 6)   # capped at the remaining 6
        self.assertEqual(m.settle(1)[1], {"ann": 40})
        self.assertEqual(m.settle(0)[1], {"bob": 16, "cat": 24})
        m2 = ChallengeMarket()
        m2.propose("ann", 1, 30, 10, 0.1)
        m2.accept("bob", 5, 0.2)                  # half filled: ann risks 15, 15 refunded
        self.assertEqual(m2.settle(0)[1], {"ann": 15, "bob": 20})
        self.assertEqual(m2.settle(1)[1], {"ann": 35})

    def test_unmatched_and_cancel(self):
        m = ChallengeMarket()
        m.propose("ann", 0, 7, 3, 0.1)
        self.assertEqual(m.settle(0), ("VOID_UNMATCHED", {"ann": 7}))
        m.accept("bob", 2, 0.5)
        self.assertEqual(m.settle("CANCELLED")[1], {"ann": 7, "bob": 2})
        self.assertEqual(m.accept("cat", 1, 1.0), 0)  # closed

    def test_randomised_conservation(self):
        rng = random.Random(17)
        for _ in range(3000):
            m = ChallengeMarket()
            m.propose("p", rng.randrange(3), rng.randint(1, 10**12), rng.randint(1, 10**12), 0.0)
            for i in range(rng.randint(0, 8)):
                m.accept(f"t{i}", rng.randint(1, 10**12), 0.5)
            for w in (0, 1, 2, "CANCELLED"):
                _, pay = m.settle(w)
                self.assertEqual(sum(pay.values()), m.total_escrow())
                self.assertTrue(all(v >= 0 for v in pay.values()))


class SeededPoolTests(unittest.TestCase):
    def test_no_voids_and_bounded_operator_loss(self):
        for n in (1, 2, 3, 5):
            for i in range(40):
                cfg = MarketConfig(mechanism="parimutuel_seeded", pop=PopulationConfig(n=n),
                                   mp=MechParams(seed_yap_per_outcome=2))
                r = run_market(cfg, 3, i)
                self.assertFalse(r["extra"]["void"])
                self.assertGreaterEqual(r["operator_pnl"], -(r["k"] - 1) * 2_000_000 - 1)


if __name__ == "__main__":
    unittest.main()
