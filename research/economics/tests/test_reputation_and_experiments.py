import unittest

from yapbet_sim import experiments
from yapbet_sim.reputation import _spearman, run_season


class Reputation(unittest.TestCase):
    def test_season_deterministic(self):
        self.assertEqual(run_season(1, 0), run_season(1, 0))

    def test_skill_vs_prior_never_rewards_prior_copying(self):
        for s in range(10):
            r = run_season(7, s)
            self.assertFalse(r["skill_vs_prior"]["top_is_farmer"])

    def test_spearman(self):
        self.assertAlmostEqual(_spearman([1, 2, 3], [10, 20, 30]), 1.0)
        self.assertAlmostEqual(_spearman([1, 2, 3], [3, 2, 1]), -1.0)


class ExperimentsSmoke(unittest.TestCase):
    def test_quick_cells(self):
        e11 = experiments.e11_rounding(True, [])
        self.assertTrue(all(v["max_residual_yip"] >= 0 for v in e11.values() if "max_residual_yip" in v))
        e9 = experiments.e9_fees(True, [])
        self.assertEqual(e9["I2/per_market"]["yip"], 2_002)
        e13 = experiments.e13_cancellation(True, [])
        self.assertIn("lmsr", e13)


if __name__ == "__main__":
    unittest.main()
