"""Fixtures of the Standalone tests: a STANDALONE database (real ``init-mode`` code, five singleton accounts including
``ISSUANCE``), the API on it with real sessions, an operator and the invariant check (with SA-*) at teardown."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from psycopg_pool import ConnectionPool

from tests.identity.flows import Clock, World
from tests.support import factories as f
from tests.support.testdb import STANDALONE_TEST_CAP, TestDatabase
from yapbet.api.app import create_app
from yapbet.config import Settings, load_settings
from yapbet.db.pool import open_pool
from yapbet.db.tx import transaction
from yapbet.ledger.accounts import bootstrap_singletons
from yapbet.ledger.invariants import violations

CAP = STANDALONE_TEST_CAP
YAP = 1_000_000


@pytest.fixture
def sa_pool(standalone_db: TestDatabase) -> Iterator[ConnectionPool]:
    pool = open_pool(standalone_db.target("app"), max_size=20, wait=True)
    yield pool
    pool.close()


@pytest.fixture
def sa_settings(standalone_db: TestDatabase) -> Settings:
    return load_settings(standalone_db.env(standalone=True))


@pytest.fixture
def swd(standalone_db: TestDatabase, sa_pool: ConnectionPool, sa_settings: Settings) -> Iterator[World]:
    """The Standalone world: no reserve, no chain; ``world.operator`` is an OPERATOR staff user."""
    owner = standalone_db.owner()
    with transaction(sa_pool, strict_lock_order=True) as tx:
        accounts = bootstrap_singletons(tx)
        operator = f.create_staff(tx)
    app = create_app(sa_settings, pool=sa_pool)
    world = World(
        standalone_db,
        sa_pool,
        app,
        sa_settings,
        owner,
        None,
        None,
        accounts,
        operator,
        Clock(standalone_db),  # type: ignore[arg-type]
    )
    try:
        yield world
        if world.check_invariants_at_teardown:
            with sa_pool.connection() as conn, conn.transaction():
                conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                found = violations(conn)
            assert found == {}, f"invariant violations at teardown: {found}"
    finally:
        owner.close()
