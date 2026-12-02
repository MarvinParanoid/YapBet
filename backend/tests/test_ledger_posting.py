"""The posting primitive (yapbet.ledger.posting) on real PostgreSQL: balanced postings commit, the database guards
reject unbalanced postings at commit and negative balances at once, keys are idempotent, conflicting repeats fail,
and concurrent debits of one account serialise without a negative balance (T-CONC-11 shape)."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid7

import pytest
from psycopg_pool import ConnectionPool

from tests.support import factories as f
from tests.support.testdb import TestDatabase
from yapbet.db.errors import translate_db_errors
from yapbet.db.tx import LockOrderViolation, Tx, transaction
from yapbet.errors import InsufficientBalance, LedgerRejected, PostingInvalid, PostingKeyConflict
from yapbet.ledger import naming
from yapbet.ledger.contracts import AccountKind, PostingKind
from yapbet.ledger.posting import (
    Entry,
    create_account,
    ensure_singleton_accounts,
    find_account,
    lock_accounts,
    post,
)

pytestmark = pytest.mark.db


@dataclass
class World:
    db: TestDatabase
    pool: ConnectionPool
    reserve: f.Reserve


@pytest.fixture
def world(db: TestDatabase, app_pool: ConnectionPool) -> Iterator[World]:
    with db.owner() as owner:
        reserve = f.setup_chain(owner)
    with app_pool.connection() as conn:
        ensure_singleton_accounts(conn)
    yield World(db, app_pool, reserve)


def _tx(pool: ConnectionPool) -> Any:
    return transaction(pool, strict_lock_order=True)


def _balances(pool: ConnectionPool) -> dict[UUID, int]:
    with pool.connection() as conn:
        return {r[0]: r[1] for r in conn.execute("SELECT id, balance FROM ledger_account").fetchall()}


def _invariants(pool: ConnectionPool) -> None:
    """ACC-1 (Σ = 0), ACC-4 (signs), ACC-9 (cache = Σ entries), ACC-3 (every posting balances)."""
    with pool.connection() as conn:
        assert conn.execute("SELECT coalesce(sum(balance), 0) FROM ledger_account").fetchone() == (0,)
        assert conn.execute(
            """SELECT count(*) FROM ledger_account WHERE (kind <> 'CHAIN_RESERVE' AND balance < 0)
                    OR (kind = 'CHAIN_RESERVE' AND balance > 0)"""
        ).fetchone() == (0,)
        assert conn.execute(
            """SELECT count(*) FROM ledger_account a
                    WHERE a.balance <> (SELECT coalesce(sum(e.amount), 0) FROM entry e WHERE e.account_id = a.id)"""
        ).fetchone() == (0,)
        assert conn.execute(
            """SELECT count(*) FROM (SELECT p.id FROM posting p LEFT JOIN entry e ON e.posting_id = p.id
                    GROUP BY p.id HAVING count(e.account_id) < 2 OR coalesce(sum(e.amount), 0) <> 0) x"""
        ).fetchone() == (0,)


def _funded_member(w: World, amount: int) -> UUID:
    with _tx(w.pool) as tx, w.db.owner() as owner:
        user = f.create_user(tx)
        f.credit_member_deposit(tx, owner, w.reserve, user, amount)
    return user


def _withdrawal_request(tx: Tx, user: UUID, gross: int, *, key_suffix: str = "") -> tuple[UUID, Any]:
    """Withdrawal row + pending account + WITHDRAWAL_REQUEST posting (P10), in ``tx``."""
    address_id, wid = uuid7(), uuid7()
    address = f.tyap_address()
    tx.execute("INSERT INTO withdrawal_address (id, user_id, address) VALUES (%s, %s, %s)", (address_id, user, address))
    tx.execute(
        """INSERT INTO withdrawal (id, user_id, address_id, address, gross, fee_reserved, net, requested_at)
           VALUES (%s, %s, %s, %s, %s, %s, %s, yb_now())""",
        (wid, user, address_id, address, gross, f.MIN_FEE, gross - f.MIN_FEE),
    )
    pending = create_account(tx, AccountKind.PENDING_WITHDRAWAL, wid)
    member = find_account(tx, AccountKind.MEMBER, user)
    assert member is not None
    result = post(
        tx,
        PostingKind.WITHDRAWAL_REQUEST,
        naming.withdrawal(wid, "request") + key_suffix,
        [Entry(member, -gross), Entry(pending, gross)],
        user_id=user,
        withdrawal_id=wid,
    )
    return wid, result


def test_balanced_posting_commits_and_moves_balances(world: World) -> None:
    with _tx(world.pool) as tx, world.db.owner() as owner:
        user = f.create_user(tx)
        deposit = f.credit_member_deposit(tx, owner, world.reserve, user, 25_000_000)  # P1
    assert deposit.posting.created
    with world.pool.connection() as conn:
        member = find_account(conn, AccountKind.MEMBER, user)
        reserve = find_account(conn, AccountKind.CHAIN_RESERVE)
    balances = _balances(world.pool)
    assert balances[member] == 25_000_000
    assert balances[reserve] == -25_000_000
    with _tx(world.pool) as tx:
        wid, result = _withdrawal_request(tx, user, 10_000_000)  # P10
    assert result.created
    balances = _balances(world.pool)
    assert balances[member] == 15_000_000
    with world.pool.connection() as conn:
        assert balances[find_account(conn, AccountKind.PENDING_WITHDRAWAL, wid)] == 10_000_000  # type: ignore[index]
    _invariants(world.pool)


def _post_unbalanced_deposit_credit(world: World) -> None:
    with translate_db_errors(), _tx(world.pool) as tx, world.db.owner() as owner:
        user = f.create_user(tx)
        yap_tx_id = f.record_chain_tx(owner, sender=f.tyap_address(), recipient=world.reserve.hot, amount=100)
        singletons = ensure_singleton_accounts(tx)
        member = find_account(tx, AccountKind.MEMBER, user)
        assert member is not None
        did = uuid7()
        tx.execute(
            "INSERT INTO deposit (id, yap_tx_id, purpose, status, user_id) VALUES (%s, %s, 'MEMBER', 'CREDITED', %s)",
            (did, yap_tx_id, user),
        )
        result = post(  # Σ = −10: accepted by the statement, refused by posting_check at commit
            tx,
            PostingKind.DEPOSIT_CREDIT,
            naming.deposit_arrival(yap_tx_id),
            [Entry(singletons[AccountKind.CHAIN_RESERVE], -100), Entry(member, 90)],
            user_id=user,
            deposit_id=did,
            yap_tx_id=yap_tx_id,
        )
        assert result.created  # the statement accepted it; the commit refuses it


def test_unbalanced_posting_is_rejected_at_commit(world: World) -> None:
    with pytest.raises(LedgerRejected, match="does not balance") as info:
        _post_unbalanced_deposit_credit(world)
    assert info.value.params["sqlstate"] == "23514"
    with world.pool.connection() as conn:
        assert conn.execute("SELECT count(*) FROM posting").fetchone() == (0,)
        assert conn.execute("SELECT count(*) FROM deposit").fetchone() == (0,)
    _invariants(world.pool)


def test_wrong_shape_is_rejected_at_commit(world: World) -> None:
    user = _funded_member(world, 1_000_000)
    with pytest.raises(LedgerRejected, match="invalid shape"), translate_db_errors(), _tx(world.pool) as tx:
        member = find_account(tx, AccountKind.MEMBER, user)
        fees = find_account(tx, AccountKind.OPERATOR_FEES)
        assert member is not None and fees is not None
        # a CORRECTION must debit operator_equity, never a member (ACC-22); balanced but the wrong shape
        cid = uuid7()
        staff = f.create_staff(tx)
        tx.execute(
            """INSERT INTO correction (id, user_id, amount, reason, incident_ref, created_by_user_id, t)
               VALUES (%s, %s, 5, 'a test correction reason text', 'INC-1', %s, yb_now())""",
            (cid, user, staff),
        )
        post(
            tx,
            PostingKind.CORRECTION,
            naming.correction(cid),
            [Entry(member, -5), Entry(fees, 5)],
            user_id=user,
            correction_id=cid,
        )
    _invariants(world.pool)


def test_negative_balance_is_rejected_immediately(world: World) -> None:
    user = _funded_member(world, 5_000_000)
    with pytest.raises(InsufficientBalance) as info, _tx(world.pool) as tx:
        _withdrawal_request(tx, user, 5_000_001)
    assert info.value.code == "INSUFFICIENT_BALANCE"
    assert info.value.params["constraint"] == "ledger_account_check"
    _invariants(world.pool)


def test_duplicate_key_with_same_content_is_idempotent(world: World) -> None:
    user = _funded_member(world, 3_000_000)
    with _tx(world.pool) as tx:
        wid, first = _withdrawal_request(tx, user, 2_000_000)
    with world.pool.connection() as conn:
        member = find_account(conn, AccountKind.MEMBER, user)
        pending = find_account(conn, AccountKind.PENDING_WITHDRAWAL, wid)
    assert member is not None and pending is not None
    before = _balances(world.pool)
    with _tx(world.pool) as tx:
        again = post(
            tx,
            PostingKind.WITHDRAWAL_REQUEST,
            naming.withdrawal(wid, "request"),
            [Entry(pending, 2_000_000), Entry(member, -2_000_000)],  # order does not matter
            user_id=user,
            withdrawal_id=wid,
        )
    assert again.id == first.id and not again.created
    assert _balances(world.pool) == before
    with world.pool.connection() as conn:
        assert conn.execute("SELECT count(*) FROM entry WHERE posting_id = %s", (first.id,)).fetchone() == (2,)
    _invariants(world.pool)


def test_duplicate_key_with_other_content_is_rejected(world: World) -> None:
    user = _funded_member(world, 3_000_000)
    with _tx(world.pool) as tx:
        wid, _ = _withdrawal_request(tx, user, 2_000_000)
    with world.pool.connection() as conn:
        member = find_account(conn, AccountKind.MEMBER, user)
        pending = find_account(conn, AccountKind.PENDING_WITHDRAWAL, wid)
    assert member is not None and pending is not None
    with pytest.raises(PostingKeyConflict) as info, _tx(world.pool) as tx:
        post(
            tx,
            PostingKind.WITHDRAWAL_REQUEST,
            naming.withdrawal(wid, "request"),
            [Entry(member, -1_000_000), Entry(pending, 1_000_000)],
            user_id=user,
            withdrawal_id=wid,
        )
    assert info.value.params["fields"] == ["entries"]
    assert info.value.code == "INTERNAL_ERROR"
    _invariants(world.pool)


def test_malformed_postings_never_reach_the_database(world: World) -> None:
    user = _funded_member(world, 1_000)
    with world.pool.connection() as conn:
        member = find_account(conn, AccountKind.MEMBER, user)
        fees = find_account(conn, AccountKind.OPERATOR_FEES)
    assert member is not None and fees is not None
    cases = [
        [Entry(member, 1)],
        [Entry(member, 0), Entry(fees, 0)],
        [Entry(member, -1), Entry(member, 1)],
        [Entry(member, -(2**63)), Entry(fees, 2**63)],
    ]
    for entries in cases:
        with pytest.raises(PostingInvalid), _tx(world.pool) as tx:
            post(tx, PostingKind.OPERATOR_TRANSFER, "operator-transfer:x", entries)
    with pytest.raises(PostingInvalid), _tx(world.pool) as tx:
        post(tx, PostingKind.OPERATOR_TRANSFER, "operator-transfer:y", [Entry(member, -1), Entry(uuid7(), 1)])


def test_accounts_are_locked_once_per_transaction(world: World) -> None:
    user = _funded_member(world, 1_000)
    other = _funded_member(world, 1_000)
    with world.pool.connection() as conn:
        a = find_account(conn, AccountKind.MEMBER, user)
        b = find_account(conn, AccountKind.MEMBER, other)
    assert a is not None and b is not None
    with _tx(world.pool) as tx:
        locked = lock_accounts(tx, [b, a])
        assert {k: v.balance for k, v in locked.items()} == {a: 1_000, b: 1_000}
        assert lock_accounts(tx, [a])[a].kind is AccountKind.MEMBER  # a subset: no new lock
    with pytest.raises(LockOrderViolation), _tx(world.pool) as tx:
        lock_accounts(tx, [a])
        lock_accounts(tx, [a, b])  # a second lock call with a new account


def test_create_account_is_get_or_create(world: World) -> None:
    with world.pool.connection() as conn:
        user = f.create_user(conn, with_account=False)
        first = create_account(conn, AccountKind.MEMBER, user)
        assert create_account(conn, AccountKind.MEMBER, user) == first
        assert ensure_singleton_accounts(conn) == ensure_singleton_accounts(conn)
        assert len(ensure_singleton_accounts(conn)) == 7
        with pytest.raises(PostingInvalid):
            create_account(conn, AccountKind.MEMBER)
        with pytest.raises(PostingInvalid):
            create_account(conn, AccountKind.NETWORK_FEES, user)
        assert conn.execute("SELECT balance FROM ledger_account WHERE id = %s", (first,)).fetchone() == (0,)


def test_concurrent_debits_of_one_account_serialise(world: World) -> None:
    """Two withdrawal requests of the whole balance race: exactly one commits, the other fails
    INSUFFICIENT_BALANCE after waiting for the account lock; no negative balance (T-CONC-11 shape)."""
    user = _funded_member(world, 4_000_000)
    barrier = threading.Barrier(2)
    outcomes: list[str] = []
    errors: list[BaseException] = []

    def worker(n: int) -> None:
        try:
            with _tx(world.pool) as tx:
                barrier.wait(timeout=10)
                _withdrawal_request(tx, user, 4_000_000, key_suffix=f":{n}")
                tx.execute("SELECT pg_sleep(0.2)")  # hold the account lock while the other waits
            outcomes.append("committed")
        except InsufficientBalance:
            outcomes.append("insufficient")
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert not errors, errors
    assert sorted(outcomes) == ["committed", "insufficient"]
    with world.pool.connection() as conn:
        member = find_account(conn, AccountKind.MEMBER, user)
        assert conn.execute("SELECT balance FROM ledger_account WHERE id = %s", (member,)).fetchone() == (0,)
        assert conn.execute("SELECT count(*) FROM withdrawal").fetchone() == (1,)
    _invariants(world.pool)
