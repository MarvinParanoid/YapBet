"""Fixtures: a PostgreSQL 18 cluster from ``YAPBET_TEST_PG_URL`` (start one with ``scripts/pg-test.sh``)."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from psycopg_pool import ConnectionPool

from tests.support import contract
from tests.support.testdb import STANDALONE_TEST_CAP, Cluster, TestDatabase, fresh_database, make_cluster, unique_name
from yapbet.db.pool import open_pool


@pytest.fixture(scope="session")
def cluster(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Cluster]:
    url = os.environ.get("YAPBET_TEST_PG_URL")
    if not url:
        pytest.fail('YAPBET_TEST_PG_URL is not set; run: eval "$(scripts/pg-test.sh)"')
    c = make_cluster(url, tmp_path_factory.mktemp("secrets"))
    with c.admin() as conn:
        version = conn.execute("SHOW server_version_num").fetchone()
        assert version is not None and int(version[0]) >= 180000, "tests need PostgreSQL 18"
    yield c


@pytest.fixture(scope="session")
def template_db(cluster: Cluster) -> Iterator[str]:
    """A YAPCHAIN_BACKED database migrated to head with the test clock and test_effect installed; cloned per test.

    The mode record is seeded once here (revision 0012 fails closed without one): every existing BACKED suite runs
    against a database that was initialised the way ``yapbet-admin init-mode --mode YAPCHAIN_BACKED`` initialises it."""
    name = unique_name("yb_tpl")
    cluster.create_database(name)
    cluster.bootstrap(name)
    cluster.migrate(name)
    cluster.install_test_objects(name)
    cluster.init_mode(name, "YAPCHAIN_BACKED")
    yield name
    cluster.drop_database(name)


@pytest.fixture(scope="session")
def standalone_template_db(cluster: Cluster) -> Iterator[str]:
    """A STANDALONE database (mode record with the test issuance cap) migrated to head; cloned per test."""
    name = unique_name("yb_tpl_sa")
    cluster.create_database(name)
    cluster.bootstrap(name)
    cluster.migrate(name)
    cluster.install_test_objects(name)
    cluster.init_mode(name, "STANDALONE", cap=STANDALONE_TEST_CAP)
    yield name
    cluster.drop_database(name)


@pytest.fixture
def standalone_db(cluster: Cluster, standalone_template_db: str) -> Iterator[TestDatabase]:
    with fresh_database(cluster, template=standalone_template_db) as database:
        yield database


@pytest.fixture
def db(cluster: Cluster, template_db: str) -> Iterator[TestDatabase]:
    with fresh_database(cluster, template=template_db) as database:
        yield database


@pytest.fixture
def empty_db(cluster: Cluster, template_db: str) -> Iterator[TestDatabase]:
    """A new database with only the cluster roles (created with this session's passwords by ``template_db``)."""
    with fresh_database(cluster, template=None) as database:
        yield database


@pytest.fixture
def app_pool(db: TestDatabase) -> Iterator[ConnectionPool]:
    pool = open_pool(db.target("app"), max_size=20, wait=True)
    yield pool
    pool.close()


@pytest.fixture
def maintenance_pool(db: TestDatabase) -> Iterator[ConnectionPool]:
    pool = open_pool(db.target("maintenance"), max_size=2, wait=True)
    yield pool
    pool.close()


@pytest.fixture
def logdir(tmp_path: Path) -> Path:
    path = tmp_path / "logs"
    path.mkdir()
    return path


# --- contract check: every TestClient response against the OpenAPI document (tests/support/contract.py) -------------


def pytest_configure(config: pytest.Config) -> None:
    contract.install()


def pytest_unconfigure(config: pytest.Config) -> None:
    contract.uninstall()


@pytest.fixture(autouse=True)
def _contract_check() -> Iterator[None]:
    """Fails the test (at teardown) if a response it produced does not match the OpenAPI document."""
    contract.MISMATCHES.clear()
    yield
    if contract.MISMATCHES:
        found = list(contract.MISMATCHES)
        contract.MISMATCHES.clear()
        pytest.fail("responses that do not match docs/spec/openapi/yapbet-api.yaml:\n  " + "\n  ".join(found),
                    pytrace=False)  # fmt: skip


def pytest_terminal_summary(terminalreporter: Any) -> None:
    if line := contract.summary():
        terminalreporter.write_line(line)
