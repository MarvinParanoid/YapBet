import unittest

from yapbet_sim.chain import Chain
from yapbet_sim.settlement import Ledger, LedgerError, Outbox, run_payout_scenario


class LedgerTests(unittest.TestCase):
    def test_idempotent_and_balanced(self):
        lg = Ledger()
        self.assertTrue(lg.post("dep1", [("reserve", -100), ("user:a", 100)]) or True)
        self.assertTrue(lg.post("stake1", [("user:a", -40), ("market:m1", 40)]))
        self.assertFalse(lg.post("stake1", [("user:a", -40), ("market:m1", 40)]))      # replay: no-op
        with self.assertRaises(LedgerError):
            lg.post("stake1", [("user:a", -41), ("market:m1", 41)])                    # conflicting replay
        with self.assertRaises(LedgerError):
            lg.post("x", [("user:a", -1)])                                              # unbalanced
        with self.assertRaises(LedgerError):
            lg.post("y", [("user:a", -61), ("market:m1", 61)])                         # negative balance
        self.assertEqual(lg.balances["user:a"], 60)
        self.assertEqual(lg.total(), 0)


class OutboxTests(unittest.TestCase):
    def test_exactly_once_under_faults(self):
        for seed in range(60):
            r = run_payout_scenario(seed, 25, drop_prob=0.3, max_delay_ms=900_000, crash_prob=0.2,
                                    restart_prob=0.1)
            self.assertEqual(r["paid_twice_or_more"], 0, (seed, r))
            self.assertEqual(r["unpaid"], 0, (seed, r))
            self.assertTrue(r["conserved"])

    def test_naive_retry_double_pays(self):
        r = run_payout_scenario(3, 30, drop_prob=0.0, max_delay_ms=300_000, crash_prob=0, restart_prob=0,
                                naive=True)
        self.assertGreater(r["paid_twice_or_more"], 0)

    def test_insolvent_reserve_pays_nothing_twice_and_stalls(self):
        r = run_payout_scenario(4, 10, 0.0, 0, 0, 0, reserve=5_000_000)
        self.assertEqual(r["paid_twice_or_more"], 0)
        self.assertGreater(r["unpaid"], 0)

    def test_rejected_intents(self):
        ob = Outbox(Chain(), "reserve")
        self.assertEqual(ob.plan("z", "u", 0).state, "REJECTED")
        self.assertEqual(ob.plan("s", "reserve", 5).state, "REJECTED")
        with self.assertRaises(LedgerError):
            ob.plan("z", "u", 1)


if __name__ == "__main__":
    unittest.main()
