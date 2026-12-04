"""The ledger side of the reserve identity (accounting §9.1, §9.2): totals, Q20 (mirror as of a cut height) and Q21
(expected nonces) — and why internal conservation is not external coverage."""

from __future__ import annotations

import pytest

from tests.ledger import fixtures as fx
from tests.ledger.conftest import World
from tests.support import factories as f
from yapbet.ledger import accounts, boundary, naming
from yapbet.ledger.contracts import AccountKind, ObligationKind
from yapbet.ledger.invariants import violations

pytestmark = pytest.mark.db


def test_double_entry_and_the_mirror_by_cut_height(world: World) -> None:
    with world.tx() as tx:
        alice = f.create_user(tx)
        f.credit_member_deposit(tx, world.owner, world.reserve, alice, 25_000_000)
    h_deposit = int(world.scalar("SELECT max(height) FROM chain_tx"))
    fees_tx = world.chain.inbound("faucet", "hot", 3_000_000)
    with world.tx() as tx:
        boundary.post_deposit_funding(tx, fx.deposit(tx, fees_tx, purpose="OPERATOR_FEES", status="CREDITED"))
        oid = fx.obligation(tx, kind="RESERVE_TRANSFER", key=naming.obligation(ObligationKind.RESERVE_TRANSFER, "t1"),
                            sender=world.reserve.hot, recipient=world.reserve.cold, amount=10_000_000,
                            max_fee=1_001_000, transfer_purpose="SWEEP_TO_COLD", created_by=world.operator)  # fmt: skip
    world.chain.execute(world.chain.sign(oid, fee=1_001_000), amount=10_000_000)
    h_transfer = int(world.scalar("SELECT max(height) FROM chain_tx"))
    with world.tx() as tx:
        boundary.post_obligation_fee(tx, oid)
    with world.pool.connection() as conn:
        t = accounts.ledger_totals(conn)
        assert t.mirror == t.liabilities_and_operator_funds == 25_000_000 + 3_000_000 - 1_001_000
        assert (t.members, t.operator_fees, t.network_fees, t.chain_reserve) == (
            25_000_000,
            1_999_000,
            1_001_000,
            -28_000_000,
        )
        assert t.member_liabilities == 25_000_000 and t.coverage_base == 25_000_000 and t.operator_funds == 1_999_000
        # Q20 counts only postings of transactions up to the cut: before the fee funding, before the transfer, all
        assert accounts.mirror_at(conn, h_deposit) == 25_000_000
        assert accounts.mirror_at(conn, h_transfer - 1) == 28_000_000
        assert accounts.mirror_at(conn, h_transfer) == t.mirror
        # Q21: baseline + executed transactions from each reserve address up to the cut
        assert accounts.expected_nonces(conn, h_transfer - 1)[world.reserve.hot] == 0
        assert accounts.expected_nonces(conn, h_transfer) == {world.reserve.hot: 1, world.reserve.cold: 0,
                                                              world.reserve.anchor: 0}  # fmt: skip


def test_a_balanced_ledger_is_not_proof_of_coverage(world: World) -> None:
    """Internal conservation (ACC-1…ACC-26 all hold) says nothing about the chain: given a lower on-chain figure for
    the same cut, the reserve identity fails (C's reconciliation classifies it SHORTFALL); the ledger cannot see it."""
    with world.tx() as tx:
        alice = f.create_user(tx)
        f.credit_member_deposit(tx, world.owner, world.reserve, alice, 30_000_000)
    cut = int(world.scalar("SELECT max(height) FROM chain_tx"))
    with world.pool.connection() as conn, conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        assert violations(conn) == {}  # internally consistent
        totals, mirror = accounts.ledger_totals(conn), accounts.mirror_at(conn, cut)
    assert totals.mirror == mirror == totals.liabilities_and_operator_funds == 30_000_000
    onchain = 29_000_000  # what the own node reports at the cut (e.g. after an unrecorded outflow)
    assert onchain != mirror  # ACC-20 fails at this cut
    assert onchain < totals.coverage_base  # coverage < 1: the operator funds (0 here) cannot absorb it
    with world.pool.connection() as conn:
        assert accounts.member_balances(conn, alice).available == 30_000_000


def test_one_account_per_owner_and_per_singleton(world: World) -> None:
    with world.tx() as tx:
        uid = f.create_user(tx)  # the operator (staff) has no member account
        assert accounts.open_member_account(tx, uid) == accounts.open_member_account(tx, uid)
    with world.pool.connection() as conn:
        counts = dict(conn.execute("SELECT kind, count(*) FROM ledger_account GROUP BY kind").fetchall())
    # the seven singletons of a YAPCHAIN_BACKED deployment (ISSUANCE exists only in STANDALONE, revision 0012)
    assert counts == {**{k.value: 1 for k in AccountKind if k is not AccountKind.MEMBER and "ESCROW" not in k
                         and k is not AccountKind.PENDING_WITHDRAWAL and k is not AccountKind.ISSUANCE}, "MEMBER": 1}  # fmt: skip
