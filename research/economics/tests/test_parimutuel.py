import random
import unittest

from yapbet_sim.mechanisms.parimutuel import CANCELLED, INVALID, ParimutuelMarket

YAP = 1_000_000


class Parimutuel(unittest.TestCase):
    def test_worked_example(self):
        m = ParimutuelMarket(2)
        m.place("ann", 1, 30 * YAP, 0.1)
        m.place("bob", 1, 10 * YAP, 0.2)
        m.place("cat", 0, 20 * YAP, 0.3)
        st = m.settle(1)
        self.assertEqual(st.payouts, {"ann": 45 * YAP, "bob": 15 * YAP})
        self.assertTrue(st.conserved())

    def test_residual_largest_remainder_exact(self):
        m = ParimutuelMarket(2)
        for p in ("a", "b", "c"):
            m.place(p, 0, 1, 0.1)
        m.place("d", 1, 1, 0.2)
        st = m.settle(0)        # 4 yip among 3 equal winners: 1,1,1 + residual 1 -> earliest first
        self.assertEqual(st.payouts, {"a": 2, "b": 1, "c": 1})
        m2 = ParimutuelMarket(2, residual_policy="operator")
        for p in ("a", "b", "c"):
            m2.place(p, 0, 1, 0.1)
        m2.place("d", 1, 1, 0.2)
        st2 = m2.settle(0)
        self.assertEqual((sum(st2.payouts.values()), st2.residual_to_operator), (3, 1))

    def test_void_rules(self):
        m = ParimutuelMarket(3)
        self.assertEqual(m.settle(0).reason, "NO_STAKES")
        m.place("a", 0, 5, 0.1)
        self.assertEqual(m.settle(0).reason, "NO_LOSING_STAKE")          # one participant / all agree
        m.place("b", 1, 7, 0.1)
        st = m.settle(2)
        self.assertEqual((st.reason, st.payouts), ("NO_WINNING_STAKE", {"a": 5, "b": 7}))
        for r in (CANCELLED, INVALID):
            self.assertEqual(m.settle(r).payouts, {"a": 5, "b": 7})
        self.assertEqual(m.settle(CANCELLED), m.settle(CANCELLED))        # idempotent / deterministic

    def test_boundaries(self):
        m = ParimutuelMarket(2, min_stake=10)
        self.assertEqual(m.place("a", 0, 9, 0.1), "BELOW_MIN")
        self.assertEqual(m.place("a", 0, 0, 0.1), "BELOW_MIN")
        self.assertEqual(m.place("a", 0, 10, 1.0), "CLOSED")              # close boundary is exclusive
        self.assertEqual(m.place("a", 0, 10, 0.999999, idempotency_key="k1"), "OK")
        self.assertEqual(m.place("a", 0, 10, 0.999999, idempotency_key="k1"), "DUPLICATE")
        self.assertEqual(m.place("a", 2, 10, 0.5), "BAD_OUTCOME")
        self.assertEqual(m.total, 10)

    def test_randomised_invariants(self):
        rng = random.Random(42)
        for _ in range(3000):
            k = rng.randint(2, 6)
            m = ParimutuelMarket(k, rake_bps=rng.choice([0, 100, 500, 10_000]),
                                 rake_base=rng.choice(["losing", "total"]),
                                 residual_policy=rng.choice(["largest_remainder", "operator"]))
            stakes = {}
            for i in range(rng.randint(0, 12)):
                p, o = f"p{rng.randint(0, 6)}", rng.randrange(k)
                amt = rng.choice([1, rng.randint(1, 10**6), rng.randint(1, 10**15)])
                m.place(p, o, amt, rng.random() * 0.99)
                stakes[(p, o)] = stakes.get((p, o), 0) + amt
            w = rng.choice(list(range(k)) + [CANCELLED])
            st = m.settle(w)
            self.assertTrue(st.conserved())
            self.assertTrue(all(v >= 0 for v in st.payouts.values()))
            self.assertLessEqual(sum(st.payouts.values()), m.total)
            if st.status == "RESOLVED" and st.reason == "WINNER":
                self.assertLess(st.residual_to_operator, max(1, len(st.payouts)))
                if m.rake_base == "losing":
                    for (p, o), s in stakes.items():
                        if o == w:   # a winner never receives less than their winning stake
                            self.assertGreaterEqual(st.payouts[p], s)

    def test_large_values(self):
        m = ParimutuelMarket(2)
        big = 10**15            # max_issuance in yip; u64 fits 1.8e19
        m.place("a", 0, big, 0.1)
        m.place("b", 1, big - 1, 0.1)
        st = m.settle(0)
        self.assertEqual(st.payouts["a"], 2 * big - 1)
        self.assertLess(max(st.payouts.values()), 2**64)


if __name__ == "__main__":
    unittest.main()


class OneSidedBoundaries(unittest.TestCase):
    def test_economic_vs_event_void(self):
        m = ParimutuelMarket(2)
        m.place("a", 1, 5, 0.1)
        m.place("b", 1, 7, 0.2)
        won = m.settle(1)                       # everyone on the winner
        lost = m.settle(0)                      # everyone on the loser
        for st in (won, lost):
            self.assertTrue(st.economic_void)
            self.assertTrue(st.outcome_valid)
            self.assertEqual(st.payouts, {"a": 5, "b": 7})
        self.assertEqual((won.reason, lost.reason), ("NO_LOSING_STAKE", "NO_WINNING_STAKE"))
        for r in (CANCELLED, INVALID):
            ev = m.settle(r)
            self.assertFalse(ev.outcome_valid)
            self.assertFalse(ev.economic_void)

    def test_multi_outcome_no_winner_and_self_hedge(self):
        m = ParimutuelMarket(3)
        m.place("a", 0, 5, 0.1)
        m.place("b", 1, 5, 0.1)
        self.assertTrue(m.settle(2).economic_void)
        h = ParimutuelMarket(2)
        h.place("a", 0, 10, 0.1)
        h.place("a", 1, 10, 0.1)                # one person on both sides: settles, pays themselves
        st = h.settle(1)
        self.assertEqual((st.status, st.payouts), ("RESOLVED", {"a": 20}))

    def test_minimum_opposing_stake_settles(self):
        m = ParimutuelMarket(2, min_stake=10_000)
        m.place("a", 1, 10_000_000, 0.1)
        m.place("b", 0, 10_000, 0.2)
        st = m.settle(1)
        self.assertEqual(st.payouts, {"a": 10_010_000})
