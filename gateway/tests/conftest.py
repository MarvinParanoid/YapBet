from __future__ import annotations

import json
import os
import secrets
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.pgharness import GatewayTestDb, PgCluster, fresh_database, make_cluster
from yapbet_gateway.pin import YapChainPin, load_pin

VECTORS = Path(__file__).parent / "vectors" / "yapchain-093927a"


def load_vectors(name: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((VECTORS / name).read_text(encoding="utf-8"))
    return data


@pytest.fixture(scope="session")
def pin() -> YapChainPin:
    return load_pin()


# --- PostgreSQL (M1.2): databases migrated by the backend's yapbet-migrate CLI (tests/pgharness.py) -------------


@pytest.fixture(scope="session")
def pg_cluster(tmp_path_factory: pytest.TempPathFactory) -> PgCluster:
    url = os.environ.get("YAPBET_TEST_PG_URL", "").strip()
    if not url:
        if os.environ.get("YAPBET_TEST_REQUIRE_PG") == "1":
            pytest.fail('YAPBET_TEST_PG_URL is not set; run: eval "$(../backend/scripts/pg-test.sh)"')
        pytest.skip("YAPBET_TEST_PG_URL is not set: database tests skipped")
    return make_cluster(url, tmp_path_factory.mktemp("pg-secrets"))


@pytest.fixture(scope="session")
def migrated_template(pg_cluster: PgCluster) -> Iterator[str]:
    """One database bootstrapped and upgraded to head by ``yapbet-migrate`` (subprocess), with the test clock
    installed (tests/pgharness.py); cloned per test."""
    name = f"yb_gwtpl_{secrets.token_hex(6)}"
    pg_cluster.create_database(name)
    try:
        pg_cluster.migrate(name)
        pg_cluster.install_test_clock(name)
        pg_cluster.init_mode(name)
        yield name
    finally:
        pg_cluster.drop_database(name)


@pytest.fixture
def gateway_db(pg_cluster: PgCluster, migrated_template: str) -> Iterator[GatewayTestDb]:
    with fresh_database(pg_cluster, migrated_template) as db:
        yield db
