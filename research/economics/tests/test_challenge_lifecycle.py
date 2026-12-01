import random
import unittest

from yapbet_sim.mechanisms.challenge import ChallengeError, TwoPersonChallenge

YAP = 1_000_000


def mk(**kw):
    d = dict(proposer="ann", opponent="bob", outcome=1, a=30 * YAP, c=10 * YAP, accept_deadline=0.5,
             close_time=1.0, min_stake=YAP // 100)
    d.update(kw)
    return TwoPersonChallenge(**d)


class Lifecycle(unittest.TestCase):
    def test_creation_rules(self):
        with self.assertRaises(ChallengeError):
            mk(opponent="ann")
        with self.assertRaises(ChallengeError):
            mk(c=0)
        with self.assertRaises(ChallengeError):
            mk(accept_deadline=1.5)
        self.assertAlmostEqual(mk().implied_q, 0.75)

    def test_full_acceptance_unequal_stakes(self):
        ch = mk()
        self.assertEqual(ch.accept("bob", 10 * YAP, 0.2), "OK")
        self.assertEqual(ch.resolve(1), {"ann": 40 * YAP})
        ch2 = mk()
        ch2.accept("bob", 10 * YAP, 0.2)
        self.assertEqual(ch2.resolve(0), {"bob": 40 * YAP})

    def test_partial_acceptance_releases_unmatched(self):
        ch = mk(a=7, c=3, min_stake=1)
        self.assertEqual(ch.accept("bob", 2, 0.1), "OK")     # A = floor(7*2/3) = 4, 3 released
        self.assertEqual(ch.released, {"ann": 3})
        self.assertEqual(ch.resolve(0), {"ann": 3, "bob": 6})
        self.assertEqual(sum(ch.final.values()), 9)

    def test_rejections_and_races(self):
        ch = mk()
        self.assertEqual(ch.accept("cat", YAP, 0.1), "NOT_OPPONENT")
        self.assertEqual(ch.accept("bob", 11 * YAP, 0.1), "BAD_AMOUNT")
        self.assertEqual(ch.accept("bob", 10 * YAP, 0.5), "EXPIRED")  # deadline exclusive
        tiny = mk(a=1, c=10, min_stake=1)
        self.assertEqual(tiny.accept("bob", 9, 0.1), "TOO_SMALL")
        # withdraw and accept race: first in sequence wins
        r = mk()
        self.assertEqual(r.withdraw("ann", 0.2), "OK")
        self.assertEqual(r.accept("bob", YAP, 0.2), "NOT_OPEN")
        self.assertEqual(r.final, {"ann": 30 * YAP})

    def test_economic_voids_are_scored(self):
        for op in ("decline", "withdraw", "expire"):
            ch = mk()
            if op == "decline":
                ch.decline("bob", 0.1)
            elif op == "withdraw":
                ch.withdraw("ann", 0.1)
            else:
                self.assertEqual(ch.expire(0.4), "NOT_DUE")
                ch.expire(0.5)
            self.assertEqual(ch.resolve(1), {"ann": 30 * YAP})
            self.assertTrue(ch.outcome_scored)
        declined_then_invalid = mk()
        declined_then_invalid.decline("bob", 0.1)
        declined_then_invalid.resolve("INVALID")
        self.assertFalse(declined_then_invalid.outcome_scored)
        self.assertFalse(mk().outcome_scored)                       # unresolved: nothing to score yet
        unaccepted = mk()
        self.assertEqual(unaccepted.resolve(0), {"ann": 30 * YAP})   # never accepted: expires at resolution
        self.assertEqual(unaccepted.state, "EXPIRED")

    def test_cancellation_after_acceptance(self):
        ch = mk()
        ch.accept("bob", 4 * YAP, 0.1)                       # A = 12, 18 released
        self.assertEqual(ch.mutual_cancel("ann", 0.6), "OK")
        self.assertEqual(ch.state, "ACCEPTED")                # one consent is not enough
        ch.mutual_cancel("bob", 0.7)
        self.assertEqual(ch.final, {"ann": 30 * YAP, "bob": 4 * YAP})
        ch.resolve(0)
        self.assertTrue(ch.outcome_scored)
        late = mk()
        late.accept("bob", YAP, 0.1)
        self.assertEqual(late.mutual_cancel("ann", 1.0), "CLOSED")
        for r in ("CANCELLED", "INVALID"):
            ev = mk()
            ev.accept("bob", YAP, 0.1)
            self.assertEqual(ev.resolve(r), {"ann": 30 * YAP, "bob": YAP})
            self.assertFalse(ev.outcome_scored)

    def test_idempotent_resolution(self):
        ch = mk()
        ch.accept("bob", 10 * YAP, 0.1)
        self.assertEqual(ch.resolve(1), ch.resolve(1))
        with self.assertRaises(ChallengeError):
            ch.resolve(0)

    def test_randomised_conservation(self):
        rng = random.Random(23)
        for _ in range(5000):
            a, c = rng.randint(1, 10**15), rng.randint(1, 10**15)
            ch = mk(a=a, c=c, min_stake=1)
            if rng.random() < 0.8:
                ch.accept("bob", rng.randint(1, c), 0.1)
            if rng.random() < 0.1:
                ch.mutual_cancel("ann", 0.2)
                ch.mutual_cancel("bob", 0.3)
            out = ch.resolve(rng.choice([0, 1, "CANCELLED", "INVALID"]))
            self.assertEqual(sum(out.values()), ch.escrowed())
            self.assertTrue(all(v >= 0 for v in out.values()))
            self.assertLess(max(out.values()), 2**64)


if __name__ == "__main__":
    unittest.main()
