import unittest

from yapbet_sim.model import PopulationConfig
from yapbet_sim.runner import MECHANISMS, MarketConfig, run_market


class Runner(unittest.TestCase):
    def test_deterministic_and_conserving(self):
        for mech in MECHANISMS:
            for n in (1, 2, 5, 30):
                cfg = MarketConfig(mechanism=mech, pop=PopulationConfig(n=n, actions_per_agent=2))
                for i in range(3):
                    a, b = run_market(cfg, 123, i), run_market(cfg, 123, i)   # run_market asserts conservation
                    self.assertEqual(a, b)

    def test_same_event_across_mechanisms(self):
        outs = {run_market(MarketConfig(mechanism=m), 5, 0)["outcome"] for m in MECHANISMS}
        self.assertEqual(len(outs), 1)

    def test_multi_outcome(self):
        for mech in ("parimutuel", "lmsr", "cpmm", "wswm"):
            r = run_market(MarketConfig(mechanism=mech, k=4), 9, 1)
            self.assertEqual(len(r["forecast"]), 4)


if __name__ == "__main__":
    unittest.main()
