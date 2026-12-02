"""chain_ingest of inbound transfers on PostgreSQL (accounting §4.4; state machines §11.1 DEP-1…DEP-6; T-CONC-23,
T-CHAIN-08, -11). The owner stands in for the gateway's watcher (chain_tx rows)."""

from __future__ import annotations

import threading
from datetime import timedelta
from uuid import UUID

import pytest

from tests.transfers.deposits.conftest import FAUCET, FUNDING, World
from yapbet.ledger import naming
from yapbet.ledger.invariants import violations
from yapbet.transfers.deposits import codes
from yapbet.transfers.deposits.ingest import Outcome, ingest_one, run_once

pytestmark = pytest.mark.db


def test_deposit_with_code_is_credited_exactly_once(world: World) -> None:
    """LED-01 / DEP-2 / DEP-3: one deposit, one DEPOSIT_CREDIT keyed deposit:{tx}, amount as received."""
    alice = world.user()
    tx = world.arrive(25_000_000, memo=world.code(alice).encode())
    assert world.ingest().outcomes == {"CREDITED": 1}
    assert world.ingest().outcomes == {}  # a second pass finds nothing to do
    assert ingest_one(world.pool, tx, FUNDING, strict_lock_order=True, sealer=world.sealer) is Outcome.ALREADY
    dep = world.deposit(tx)
    assert dep is not None and dep[1:4] == ("CREDITED", "MEMBER", alice) and dep[4] is not None
    assert world.postings(tx) == [("DEPOSIT_CREDIT", naming.deposit_arrival(tx))]
    assert world.entries(naming.deposit_arrival(tx)) == {"CHAIN_RESERVE": -25_000_000, f"MEMBER:{alice}": 25_000_000}


def test_memo_code_is_read_case_and_whitespace_tolerant_but_exact(world: World) -> None:
    alice = world.user()
    code = world.code(alice)
    t1 = world.arrive(1_000, memo=f"  {code.lower()}\n".encode())  # below min_deposit: credited anyway (DEP-3)
    t2 = world.arrive(2_000, memo=(code[:-1] + "1").encode())  # not base32 alphabet: no code
    t3 = world.arrive(3_000, memo=b"\xff\xfe")  # not UTF-8
    world.ingest()
    assert world.deposit(t1)[1] == "CREDITED"  # type: ignore[index]
    assert world.deposit(t2)[1] == "SUSPENSE" and world.deposit(t3)[1] == "SUSPENSE"  # type: ignore[index]
    assert world.balance("MEMBER", alice) == 1_000 and world.balance("SUSPENSE_DEPOSIT") == 5_000


def test_two_ingestion_workers_credit_once(world: World) -> None:
    """T-CONC-23: concurrent workers on one executed deposit: one row, one credit; the loser finds the effect."""
    alice = world.user()
    tx = world.arrive(7_000_000, memo=world.code(alice).encode())
    barrier = threading.Barrier(4)
    outcomes: list[Outcome] = []
    errors: list[BaseException] = []

    def worker() -> None:
        barrier.wait()
        try:
            outcomes.append(ingest_one(world.pool, tx, FUNDING, strict_lock_order=True, sealer=world.sealer))
        except BaseException as e:  # pragma: no cover - reported below
            errors.append(e)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert sorted(outcomes) == sorted([Outcome.CREDITED] + [Outcome.ALREADY] * 3)
    assert world.scalar("SELECT count(*) FROM deposit") == 1
    assert world.scalar("SELECT count(*) FROM posting") == 1
    assert world.balance("MEMBER", alice) == 7_000_000


def test_verified_withdrawal_address_is_the_fallback(world: World) -> None:
    """Rule 5: no valid code, sender = exactly one member's VERIFIED address. The address becomes VERIFIED through
    stream B's ``verify_address_by_deposit``, called by the ingestion when a code deposit from it is credited."""
    from tests.support import factories as f  # noqa: PLC0415
    from yapbet.transfers.withdrawals import service as withdrawals  # noqa: PLC0415

    bob = world.user()
    sender = f.tyap_address()
    addr = withdrawals.register_address(world.pool, user_id=bob, address=sender)
    other = world.user()
    withdrawals.register_address(world.pool, user_id=other, address=sender)  # the same address, another member
    bob_wallet = world.arrive(1, memo=world.code(bob).encode(), sender=sender)  # proves control
    world.ingest()
    row = world.rows("SELECT status, verified_by_yap_tx_id FROM withdrawal_address WHERE id = %s", addr)[0]
    assert (row[0], bytes(row[1])) == ("VERIFIED", bob_wallet)
    assert world.rows("SELECT status FROM withdrawal_address WHERE user_id = %s", other) == [("UNVERIFIED",)]
    t = world.arrive(4_000_000, memo=b"forgot the code", sender=sender)
    world.ingest()
    assert world.deposit(t)[1:5] == ("CREDITED", "MEMBER", bob, None)  # type: ignore[index]
    assert world.balance("MEMBER", bob) == 4_000_001
    other_code = world.arrive(2, memo=world.code(other).encode(), sender=sender)
    world.ingest()  # credited to the other member by code; the address stays VERIFIED for bob only
    assert world.deposit(other_code)[1:4] == ("CREDITED", "MEMBER", other)  # type: ignore[index]
    assert world.rows("SELECT status FROM withdrawal_address WHERE user_id = %s", other) == [("UNVERIFIED",)]


def test_unattributable_and_cold_or_anchor_deposits_go_to_suspense(world: World) -> None:
    """Rule 6: no code and no verified sender; any deposit to the cold or anchor address, even with a code."""
    alice = world.user()
    code = world.code(alice).encode()
    a = world.arrive(5_000_000)
    b = world.arrive(6_000_000, memo=code, to=world.reserve.cold)
    c = world.arrive(7_000_000, memo=code, to=world.reserve.anchor)
    assert world.ingest().outcomes == {"SUSPENSE": 3}
    for t in (a, b, c):
        assert world.deposit(t)[1:4] == ("SUSPENSE", "MEMBER", None)  # type: ignore[index]
        assert world.postings(t) == [("DEPOSIT_SUSPENSE", naming.deposit_arrival(t))]
    assert world.balance("SUSPENSE_DEPOSIT") == 18_000_000 and world.balance("MEMBER", alice) == 0


def test_grant_budget_and_operator_funding_from_the_faucet(world: World) -> None:
    """Rules 1–3 (LED-04): grant memo → GRANT_BUDGET_FUNDING; fee-float/equity memo → OPERATOR_FUNDING; any other
    faucet transfer → suspense, never a member credit (even with a member's code)."""
    alice = world.user()
    g = world.arrive(150_000_000, memo=b"yapbet-grant-budget", sender=FAUCET)
    fee = world.arrive(1_000_000, memo=b"yapbet-fee-float", sender=FAUCET)
    eq = world.arrive(5_000_000, memo=b"yapbet-equity", sender=FAUCET)
    x = world.arrive(3_000_000, memo=world.code(alice).encode(), sender=FAUCET)
    world.ingest()
    assert world.postings(g) == [("GRANT_BUDGET_FUNDING", naming.deposit_arrival(g))]
    assert world.deposit(g)[1:4] == ("CREDITED", "GRANT_BUDGET", None)  # type: ignore[index]
    assert world.deposit(fee)[2] == "OPERATOR_FEES" and world.deposit(eq)[2] == "OPERATOR_EQUITY"  # type: ignore[index]
    assert world.postings(x) == [("DEPOSIT_SUSPENSE", naming.deposit_arrival(x))]
    assert (world.balance("GRANT_BUDGET"), world.balance("OPERATOR_FEES"), world.balance("OPERATOR_EQUITY")) == (
        150_000_000, 1_000_000, 5_000_000)  # fmt: skip
    assert world.balance("SUSPENSE_DEPOSIT") == 3_000_000 and world.balance("MEMBER", alice) == 0


def test_rotated_code_is_attributed_for_thirty_days(world: World) -> None:
    """DEP-5: a code revoked less than 30 days before the transfer still attributes to the same member."""
    alice = world.user()
    old = world.code(alice)
    with world.tx() as tx:
        new = codes.rotate_code(tx, alice, sealer=world.sealer).code
    assert new != old
    t1 = world.arrive(1_000_000, memo=old.encode())
    t2 = world.arrive(2_000_000, memo=new.encode())
    world.ingest()
    assert world.deposit(t1)[1] == "CREDITED" and world.deposit(t2)[1] == "CREDITED"  # type: ignore[index]
    with world.tx() as tx:  # the old code was revoked 31 days ago
        tx.execute(
            "UPDATE deposit_code SET revoked_at = now() - %s WHERE user_id = %s AND revoked_at IS NOT NULL",
            (timedelta(days=31), alice),
        )  # fmt: skip (codes are sealed: no plaintext column to match)
    t3 = world.arrive(3_000_000, memo=old.encode())
    world.ingest()
    assert world.deposit(t3)[1] == "SUSPENSE"  # type: ignore[index]
    assert world.balance("MEMBER", alice) == 3_000_000


def test_closing_member_is_credited_and_deleted_member_is_not(world: World) -> None:
    """DEP-6: credited while CLOSING (DELETION_PENDING); after execution (DELETED) the old code goes to suspense
    (the database would refuse the credit)."""
    closing = world.user()
    deleted = world.user()
    c1, c2 = world.code(closing), world.code(deleted)
    with world.tx() as tx:
        tx.execute("UPDATE app_user SET status = 'DELETION_PENDING' WHERE id = %s", (closing,))
        tx.execute("INSERT INTO deletion_request (user_id, requested_at) VALUES (%s, now())", (closing,))
    with world.db.owner() as owner:  # execution of a deletion (identity code, M1.3+): status DELETED
        owner.execute(
            """UPDATE yapbet.app_user SET status = 'DELETED', erased_at = now(), email = NULL, display_name = NULL
                WHERE id = %s""",
            (deleted,),
        )
    t1 = world.arrive(1_000_000, memo=c1.encode())
    t2 = world.arrive(2_000_000, memo=c2.encode())
    world.ingest()
    assert world.deposit(t1)[1:4] == ("CREDITED", "MEMBER", closing)  # type: ignore[index]
    assert world.deposit(t2)[1:4] == ("SUSPENSE", "MEMBER", None)  # type: ignore[index]


def test_large_deposit_stays_seen_until_the_second_node_confirms(world: World) -> None:
    """DEP-4 / T-CHAIN-11: SEEN, no posting; credited once the gateway set second_node_confirmed_at. A large funding
    arrival waits SEEN too (revision 0005) and is funded once confirmed; Q15 reports neither while they wait."""
    world.owner.execute("UPDATE yapbet.chain_network SET second_node_threshold = 10000000")
    alice = world.user()
    big = world.arrive(10_000_000, memo=world.code(alice).encode())
    fund = world.arrive(20_000_000, memo=b"yapbet-grant-budget", sender=FAUCET)
    small = world.arrive(9_999_999, memo=world.code(alice).encode())
    assert world.ingest().outcomes == {"SEEN": 2, "CREDITED": 1}
    assert world.deposit(big)[1:4] == ("SEEN", "MEMBER", None) and world.postings(big) == []  # type: ignore[index]
    assert world.deposit(fund)[1:4] == ("SEEN", "GRANT_BUDGET", None) and world.postings(fund) == []  # type: ignore[index]
    assert world.ingest().outcomes == {}  # the SEEN rows wait silently
    with world.pool.connection() as conn:
        world.owner.execute("UPDATE yapbet.chain_network SET cursor_height = cursor_height + 5")
        assert "ACC-15" not in violations(conn, ["ACC-15", "ACC-16"])
    world.owner.execute(
        "UPDATE yapbet.chain_tx SET second_node_confirmed_at = now() WHERE yap_tx_id = ANY(%s)", ([big, fund],)
    )
    assert world.ingest().outcomes == {"CREDITED": 1, "FUNDED": 1}
    assert world.deposit(big)[1:4] == ("CREDITED", "MEMBER", alice)  # type: ignore[index]
    assert world.balance("MEMBER", alice) == 19_999_999 and world.balance("GRANT_BUDGET") == 20_000_000
    assert small


def test_outbound_and_internal_transactions_are_not_deposits(world: World) -> None:
    from tests.support import factories as f  # noqa: PLC0415

    out = f.record_chain_tx(world.owner, sender=world.reserve.hot, recipient=f.tyap_address(), amount=5)
    internal = f.record_chain_tx(world.owner, sender=world.reserve.hot, recipient=world.reserve.cold, amount=5)
    assert ingest_one(world.pool, out, FUNDING, strict_lock_order=True, sealer=world.sealer) is Outcome.NOT_INBOUND
    assert ingest_one(world.pool, internal, FUNDING, strict_lock_order=True, sealer=world.sealer) is Outcome.NOT_INBOUND
    assert run_once(world.pool, FUNDING, strict_lock_order=True, sealer=world.sealer).outcomes == {}
    world.check_invariants = False  # two executed reserve transactions without their (stream B) postings: Q15/Q18


def test_freezes_do_not_stop_ingestion(world: World) -> None:
    """Accounting §9.5: deposits keep being credited while every freeze is active."""
    from yapbet.freeze import flags  # noqa: PLC0415

    with world.tx() as tx:
        flags.raise_freeze(tx, flags.ALL_FLAGS, cause=flags.FreezeCause.MANUAL, reason="test", set_by="test")
    alice = world.user()
    t = world.arrive(1_234, memo=world.code(alice).encode())
    world.ingest()
    assert world.deposit(t)[1] == "CREDITED"  # type: ignore[index]


def test_report_counts_are_by_outcome(world: World) -> None:
    alice: UUID = world.user()
    world.arrive(1, memo=world.code(alice).encode())
    world.arrive(2)
    assert world.ingest().outcomes == {"CREDITED": 1, "SUSPENSE": 1}
