import unittest

from yapbet_sim.chain import (ERR_CREATION_FEE, ERR_EXPIRED, ERR_NONCE, ERR_PAYLOAD, OK, TESTNET2, YIP_PER_YAP,
                              Chain, Transfer, fee_split, required_fee)


class ChainFacts(unittest.TestCase):
    def test_constants_match_yapchain_testnet2(self):
        self.assertEqual(YIP_PER_YAP, 1_000_000)
        self.assertEqual(TESTNET2.min_fee, 1_000)
        self.assertEqual(TESTNET2.fee_burn_bps, 5_000)
        self.assertEqual(TESTNET2.account_creation_fee, 1_000_000)
        self.assertEqual(TESTNET2.max_memo_bytes, 128)
        self.assertEqual(TESTNET2.max_tx_ttl_ms, 3_600_000)

    def test_fee_split_economics_example(self):
        # economics.md §5: 1 yip to a new address with fee 1 001 000 -> burned 1 000 000 + 500, treasury 500
        self.assertEqual(fee_split(1_001_000, True), (1_000_500, 500))
        self.assertEqual(fee_split(1_000, False), (500, 500))
        self.assertEqual(required_fee(True), 1_001_000)

    def test_transfer_rules(self):
        c = Chain()
        c.credit_genesis("a", 10_000_000)
        c.credit_genesis("b", 1)
        t = lambda **kw: Transfer(**{**dict(tx_id="x", sender="a", nonce=0, fee=1_000, to="b", amount=5,
                                            expires_at_ms=1_000), **kw})
        self.assertEqual(c.check(t(to="a")), ERR_PAYLOAD)
        self.assertEqual(c.check(t(amount=0)), ERR_PAYLOAD)
        self.assertEqual(c.check(t(nonce=1)), ERR_NONCE)
        self.assertEqual(c.check(t(to="new")), ERR_CREATION_FEE)
        self.assertEqual(c.execute(t()), OK)
        self.assertEqual(c.check(t(tx_id="y")), ERR_NONCE)          # replay impossible
        c.time_ms = 2_000
        self.assertEqual(c.check(t(nonce=1)), ERR_EXPIRED)
        self.assertEqual(c.nonces["a"], 1)
        self.assertEqual(c.total() + c.burned + c.treasury, 10_000_001)


if __name__ == "__main__":
    unittest.main()
