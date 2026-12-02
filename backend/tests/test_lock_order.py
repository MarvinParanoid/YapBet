"""Lock-order helper (state machines §8.1): ordered acquisition, rejection out of order, real row locks."""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterator

import pytest
from psycopg_pool import ConnectionPool

from tests.support.testdb import TestDatabase
from yapbet.db.tx import LockLevel, LockOrderViolation, LockTracker, transaction

COMMUNITY = "SELECT id FROM lock_community WHERE id = %s FOR SHARE"
ITEM = "SELECT id FROM lock_item WHERE id = %s FOR UPDATE"
ACCOUNTS = "SELECT id FROM lock_account WHERE id = ANY(%s) ORDER BY id FOR UPDATE"


def test_forward_order_is_accepted() -> None:
    t = LockTracker(strict=True)
    for level in (
        LockLevel.IDEMPOTENCY_CLAIM,
        LockLevel.RATE_COUNTER,
        LockLevel.COMMUNITY,
        LockLevel.ITEM,
        LockLevel.MEMBERSHIP,
        LockLevel.LEDGER_ACCOUNTS,
        LockLevel.LOG_HEAD,
        LockLevel.AUDIT_CHAIN,
        LockLevel.IDEMPOTENCY_RECORD,
    ):
        t.check(level, "k")
    assert len(t.acquired) == 9


def test_skipping_levels_is_fine() -> None:
    t = LockTracker(strict=True)
    t.check(LockLevel.ITEM, "m1")
    t.check(LockLevel.IDEMPOTENCY_RECORD, "")


@pytest.mark.parametrize(
    ("first", "second"),
    [
        (LockLevel.ITEM, LockLevel.COMMUNITY),
        (LockLevel.LEDGER_ACCOUNTS, LockLevel.MEMBERSHIP),
        (LockLevel.LOG_HEAD, LockLevel.LEDGER_ACCOUNTS),
        (LockLevel.IDEMPOTENCY_RECORD, LockLevel.LOG_HEAD),
        (LockLevel.COMMUNITY, LockLevel.RATE_COUNTER),
        (LockLevel.ITEM, LockLevel.IDEMPOTENCY_CLAIM),
    ],
)
def test_backwards_is_rejected(first: LockLevel, second: LockLevel) -> None:
    t = LockTracker(strict=True)
    t.check(first, "a")
    with pytest.raises(LockOrderViolation):
        t.check(second, "b")


def test_two_items_in_one_transaction_are_rejected() -> None:
    t = LockTracker(strict=True)
    t.check(LockLevel.ITEM, "m1")
    with pytest.raises(LockOrderViolation, match="only once"):
        t.check(LockLevel.ITEM, "m2")


def test_same_lock_again_is_reentrant() -> None:
    t = LockTracker(strict=True)
    t.check(LockLevel.ITEM, "m1")
    t.check(LockLevel.ITEM, "m1")
    assert len(t.acquired) == 1


def test_multi_row_levels_need_ascending_keys() -> None:
    t = LockTracker(strict=True)
    t.check(LockLevel.MEMBERSHIP, "u1")
    t.check(LockLevel.MEMBERSHIP, "u2")
    with pytest.raises(LockOrderViolation, match="ascending"):
        t.check(LockLevel.MEMBERSHIP, "u0")


def test_production_mode_logs_instead_of_raising(caplog: pytest.LogCaptureFixture) -> None:
    t = LockTracker(strict=False)
    t.check(LockLevel.ITEM, "m")
    with caplog.at_level(logging.ERROR):
        t.check(LockLevel.COMMUNITY, "c")
    assert any(getattr(r, "event", None) == "lock_order.violation" for r in caplog.records)


@pytest.fixture
def lock_tables(db: TestDatabase) -> Iterator[None]:
    with db.owner() as conn:
        conn.execute(
            """
            CREATE TABLE yapbet.lock_community (id int PRIMARY KEY);
            CREATE TABLE yapbet.lock_item (id int PRIMARY KEY, n int NOT NULL DEFAULT 0);
            CREATE TABLE yapbet.lock_account (id int PRIMARY KEY, n int NOT NULL DEFAULT 0);
            INSERT INTO yapbet.lock_community VALUES (1);
            INSERT INTO yapbet.lock_item VALUES (1), (2);
            INSERT INTO yapbet.lock_account SELECT g FROM generate_series(1, 10) g;
            GRANT SELECT, UPDATE ON yapbet.lock_community, yapbet.lock_item, yapbet.lock_account TO yapbet_app;
            """
        )
    yield


@pytest.mark.db
@pytest.mark.usefixtures("lock_tables")
def test_out_of_order_statement_is_not_executed(app_pool: ConnectionPool) -> None:
    with pytest.raises(LockOrderViolation), transaction(app_pool, strict_lock_order=True) as tx:
        tx.lock(LockLevel.ITEM, ITEM, (1,), key="1")
        tx.lock(LockLevel.COMMUNITY, COMMUNITY, (1,), key="1")
    # the violation rolled the transaction back and released the item lock
    with transaction(app_pool, strict_lock_order=True) as tx:
        tx.execute("SET LOCAL lock_timeout = '100ms'")
        assert tx.lock(LockLevel.ITEM, ITEM, (1,), key="1").fetchone() == (1,)


@pytest.mark.db
@pytest.mark.usefixtures("lock_tables")
def test_ordered_concurrent_transactions_never_deadlock(app_pool: ConnectionPool) -> None:
    """Many threads locking community → item → accounts (ascending) on overlapping rows all commit."""
    errors: list[BaseException] = []
    barrier = threading.Barrier(8)

    def worker(i: int) -> None:
        try:
            barrier.wait()
            for _ in range(10):
                with transaction(app_pool, strict_lock_order=True) as tx:
                    tx.lock(LockLevel.COMMUNITY, COMMUNITY, (1,), key="1")
                    item = 1 + i % 2
                    tx.lock(LockLevel.ITEM, ITEM, (item,), key=str(item))
                    ids = sorted({1 + i % 10, 1 + (i * 3) % 10, 1 + (i * 7) % 10})
                    tx.lock(LockLevel.LEDGER_ACCOUNTS, ACCOUNTS, (ids,))
                    tx.execute("UPDATE lock_account SET n = n + 1 WHERE id = ANY(%s)", (ids,))
                    tx.execute("UPDATE lock_item SET n = n + 1 WHERE id = %s", (item,))
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert errors == []
    with transaction(app_pool, strict_lock_order=True) as tx:
        assert tx.execute("SELECT sum(n) FROM lock_item").fetchone() == (80,)
