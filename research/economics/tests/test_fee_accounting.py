import random
import unittest

from yapbet_sim.integration import plan_onchain_payouts, plan_withdrawal

YAP = 1_000_000


class FeeAccounting(unittest.TestCase):
    def test_operator_pays_gross_payouts(self):
        r = plan_onchain_payouts({"a": 5 * YAP, "b": 3}, {}, {"a", "b"}, fee_float=10_000,
                                 min_onchain_payout=10_000)
        self.assertEqual(r["transfers"], [("a", 5 * YAP, 1_000)])
        self.assertEqual(r["carried"], {"b": 3})            # dust stays owed, not sent at a loss
        self.assertEqual(r["fee_float"], 9_000)

    def test_dust_accumulates_then_sends(self):
        r1 = plan_onchain_payouts({"b": 6_000}, {}, {"b"}, 5_000, 10_000)
        r2 = plan_onchain_payouts({"b": 6_000}, r1["carried"], {"b"}, r1["fee_float"], 10_000)
        self.assertEqual(r2["transfers"], [("b", 12_000, 1_000)])

    def test_float_exhaustion_stalls_without_touching_collateral(self):
        r = plan_onchain_payouts({"a": YAP, "b": YAP}, {}, {"a", "b"}, fee_float=1_500, min_onchain_payout=1)
        self.assertEqual(len(r["transfers"]), 1)
        self.assertEqual(r["stalled"], ["b"])
        self.assertEqual(r["carried"], {"b": YAP})

    def test_recipient_pays_net(self):
        r = plan_onchain_payouts({"a": 5_000, "b": 900}, {}, {"a", "b"}, 0, 1, policy="recipient_pays")
        self.assertEqual(r["transfers"], [("a", 4_000, 1_000)])
        self.assertEqual(r["carried"], {"b": 900})

    def test_new_address_surcharge(self):
        r = plan_onchain_payouts({"new": 2 * YAP}, {}, set(), 2 * YAP, 1)
        self.assertEqual(r["transfers"], [("new", 2 * YAP, 1_001_000)])

    def test_randomised_conservation(self):
        rng = random.Random(31)
        for _ in range(3000):
            owed = {f"u{i}": rng.randint(1, 10 * YAP) for i in range(rng.randint(0, 8))}
            carried = {f"u{i}": rng.randint(1, 20_000) for i in range(rng.randint(0, 4))}
            exists = {k for k in set(owed) | set(carried) if rng.random() < 0.8}
            plan_onchain_payouts(owed, carried, exists, rng.randint(0, 5 * YAP), rng.choice([1, 10_000, YAP]),
                                 rng.choice(["operator_pays", "recipient_pays"]))   # asserts conservation

    def test_withdrawals(self):
        self.assertEqual(plan_withdrawal(YAP, True)["sent"], YAP - 1_000)
        self.assertEqual(plan_withdrawal(YAP, False)["reason"], "AMOUNT_BELOW_FEE")
        self.assertEqual(plan_withdrawal(2 * YAP, False)["sent"], 2 * YAP - 1_001_000)
        self.assertEqual(plan_withdrawal(YAP, True, "operator_pays")["reserve_debit"], YAP + 1_000)


if __name__ == "__main__":
    unittest.main()
