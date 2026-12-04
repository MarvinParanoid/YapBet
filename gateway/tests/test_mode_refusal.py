"""The gateway runs only in a YAPCHAIN_BACKED deployment (standalone-contract.md §4): ``verify_mode`` reads the stored
mode through the gateway role's explicit SELECT grant and refuses a STANDALONE database and a database without a mode
record."""

from __future__ import annotations

import secrets
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.pgharness import GatewayTestDb, PgCluster, fresh_database
from yapbet_gateway import cli
from yapbet_gateway import db as gwdb
from yapbet_gateway.errors import DatabaseRoleMismatch

pytestmark = pytest.mark.db

STANDALONE_ROW = """INSERT INTO yapbet.deployment_mode_event (seq, kind, mode, operator_id, economy_id, issuance_cap,
                         provenance, provenance_detail)
                    VALUES (1, 'INIT', 'STANDALONE', 'gateway-test', gen_random_uuid(), 1000000, 'ADMIN_INIT', '{}')"""


@pytest.fixture
def bare_template(pg_cluster: PgCluster) -> Iterator[str]:
    """Migrated to head with no mode record (what ``yapbet-migrate`` leaves behind)."""
    name = f"yb_gwbare_{secrets.token_hex(6)}"
    pg_cluster.create_database(name)
    try:
        pg_cluster.migrate(name)
        yield name
    finally:
        pg_cluster.drop_database(name)


def test_a_backed_deployment_passes(gateway_db: GatewayTestDb) -> None:
    with gwdb.connect(gateway_db.gateway_config()) as conn:
        gwdb.verify_mode(conn)  # the gateway role can read the mode (explicit grant)


def test_a_standalone_deployment_is_refused(pg_cluster: PgCluster, bare_template: str) -> None:
    with fresh_database(pg_cluster, bare_template) as database:
        with database.connect("yapbet_migrator") as owner:
            owner.execute(STANDALONE_ROW)
        with gwdb.connect(database.gateway_config()) as conn, pytest.raises(DatabaseRoleMismatch, match="STANDALONE"):
            gwdb.verify_mode(conn)


def test_a_database_without_a_mode_is_refused(pg_cluster: PgCluster, bare_template: str) -> None:
    with (
        fresh_database(pg_cluster, bare_template) as database,
        gwdb.connect(database.gateway_config()) as conn,
        pytest.raises(DatabaseRoleMismatch, match="no deployment mode"),
    ):
        gwdb.verify_mode(conn)


def _restore_config(database: GatewayTestDb, tmp_path: Path) -> Path:
    """A minimal gateway config whose ``[restore]`` owner points at ``database`` (the journal need not exist)."""
    from tests.pgharness import _url  # the harness's own URL builder

    owner_url = _url(database.cluster.admin_url, database.name, "yapbet_migrator")
    password_file = database.cluster.password_file("yapbet_migrator")
    path = tmp_path / "gateway.toml"
    path.write_text(
        '[network]\nchain_id = "yapchain-test"\ngenesis_hash = "00"\nrpc_url = "http://127.0.0.1:1"\n'
        f'[journal]\npath = "{tmp_path / "journal.jsonl"}"\n'
        f'[restore]\nowner_url = "{owner_url}"\nowner_password_file = "{password_file}"\n',
        encoding="utf-8",
    )
    return path


def test_reimport_journal_is_refused_in_a_standalone_deployment(
    pg_cluster: PgCluster, bare_template: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with fresh_database(pg_cluster, bare_template) as database:
        with database.connect("yapbet_migrator") as owner:
            owner.execute(STANDALONE_ROW)
        assert cli.main(["reimport-journal", "--config", str(_restore_config(database, tmp_path))]) == 1
    assert "STANDALONE" in capsys.readouterr().err


def test_reimport_journal_is_refused_without_a_mode(
    pg_cluster: PgCluster, bare_template: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with fresh_database(pg_cluster, bare_template) as database:
        assert cli.main(["reimport-journal", "--config", str(_restore_config(database, tmp_path))]) == 1
    assert "no deployment mode" in capsys.readouterr().err
