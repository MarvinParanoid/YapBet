"""Fixtures of the ledger tests: a migrated database with the chain network, reserve, singleton accounts, an operator
and the published grant policy; and the invariant check in teardown (accounting §7: "in the test-suite teardown")."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import pytest
from psycopg_pool import ConnectionPool

from tests.ledger import fixtures as fx
from tests.support import factories as f
from tests.support.testdb import TestDatabase
from yapbet.db.tx import transaction
from yapbet.ledger.accounts import bootstrap_singletons
from yapbet.ledger.contracts import AccountKind
from yapbet.ledger.invariants import violations

pytestmark = pytest.mark.db


@dataclass
class World:
    db: TestDatabase
    pool: ConnectionPool
    reserve: f.Reserve
    owner: Any  # yapbet_migrator connection, autocommit: chain facts as the gateway would write them
    chain: fx.Chain
    accounts: dict[AccountKind, UUID]
    operator: UUID
    check_invariants_at_teardown: bool = True

    def tx(self) -> Any:
        return transaction(self.pool, strict_lock_order=True)

    def balance(self, account_id: UUID) -> int:
        with self.pool.connection() as conn:
            row = conn.execute("SELECT balance FROM ledger_account WHERE id = %s", (account_id,)).fetchone()
        assert row is not None
        return int(row[0])

    def scalar(self, query: str, params: Any = None) -> Any:
        with self.pool.connection() as conn:
            row = conn.execute(query, params).fetchone()  # type: ignore[arg-type]
        return None if row is None else row[0]


@pytest.fixture
def world(db: TestDatabase, app_pool: ConnectionPool) -> Iterator[World]:
    owner = db.owner()
    reserve = f.setup_chain(owner)
    with transaction(app_pool, strict_lock_order=True) as tx:
        accounts = bootstrap_singletons(tx)
        operator = f.create_staff(tx)
    w = World(db, app_pool, reserve, owner, fx.Chain(owner, reserve), accounts, operator)
    try:
        yield w
        if w.check_invariants_at_teardown:
            with app_pool.connection() as conn, conn.transaction():
                conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                found = violations(conn)
            assert found == {}, f"invariant violations at teardown: {found}"
    finally:
        owner.close()
