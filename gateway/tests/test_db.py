"""The gateway's database access (M1.2 contract §5): yapbet_gateway.db connects only as yapbet_gateway; the gateway
role writes the chain tables and nothing of the ledger or wallet; the application role cannot write chain facts or
read signed bytes (database-design.md §5). The database is migrated by the backend's yapbet-migrate (subprocess)."""

from __future__ import annotations

import re
import secrets
from enum import StrEnum
from pathlib import Path
from typing import Any

import psycopg
import pytest
from psycopg import errors

from tests.pgharness import GatewayTestDb
from yapbet_gateway import db as gwdb
from yapbet_gateway import schema
from yapbet_gateway.bech32m import encode_address
from yapbet_gateway.errors import DatabaseConfigError, DatabaseRoleMismatch
from yapbet_gateway.lifecycle import IntentState

pytestmark = pytest.mark.db

APP = "yapbet_app_login"
OWNER = "yapbet_migrator"
READONLY = "yapbet_readonly_login"


def _address() -> str:
    return encode_address("tyap", secrets.token_bytes(32))


def _seed_chain(db: GatewayTestDb) -> str:
    """chain_network and a HOT reserve address, as the deployment bootstrap writes them (owner)."""
    hot = _address()
    with db.connect(OWNER) as owner:
        owner.execute(
            """INSERT INTO chain_network (chain_id, genesis_hash, protocol_version, address_hrp, min_fee,
                      account_creation_fee, max_memo_bytes, max_tx_ttl_ms, second_node_threshold, cursor_height)
               VALUES ('yapbet-localnet-1', %s, 2, 'tyap', 1000, 1000000, 128, 3600000, 1000000000000, 0)""",
            (secrets.token_bytes(32),),
        )
        owner.execute("INSERT INTO reserve_address (address, role, next_nonce) VALUES (%s, 'HOT', 0)", (hot,))
    return hot


def _insert_chain_tx(conn: psycopg.Connection[Any], recipient: str, height: int = 1) -> bytes:
    tx_id = secrets.token_bytes(32)
    conn.execute(
        """INSERT INTO chain_tx (yap_tx_id, cometbft_tx_hash, height, tx_index, block_time_ms, op, sender, recipient,
                                 amount, fee, nonce)
           VALUES (%s, %s, %s, 0, 1700000000000, 'TRANSFER', %s, %s, 5000000, 1000, 0)""",
        (tx_id, secrets.token_bytes(32), height, _address(), recipient),
    )
    return tx_id


def _refused(conn: psycopg.Connection[Any], query: str, params: tuple[Any, ...] = ()) -> None:
    with pytest.raises(errors.InsufficientPrivilege):
        conn.execute(query, params)  # type: ignore[arg-type]


def test_connect_verifies_the_gateway_role(gateway_db: GatewayTestDb) -> None:
    conn = gwdb.connect(gateway_db.gateway_config())
    try:
        with gwdb.transaction(conn):
            row = conn.execute("SELECT current_user, session_user, current_setting('transaction_isolation')").fetchone()
        assert row == ("yapbet_gateway", "yapbet_gateway_login", "read committed")
    finally:
        conn.close()
    wrong = gwdb.DatabaseConfig(
        url=gateway_db.gateway_config().url.replace("yapbet_gateway_login", APP),
        password_file=gateway_db.cluster.password_file(APP),
    )
    with pytest.raises(DatabaseRoleMismatch, match="yapbet_app"):
        gwdb.connect(wrong)


def test_transaction_rolls_back_on_error(gateway_db: GatewayTestDb) -> None:
    hot = _seed_chain(gateway_db)
    conn = gwdb.connect(gateway_db.gateway_config())
    try:

        def failing() -> None:
            with gwdb.transaction(conn):
                _insert_chain_tx(conn, hot)
                raise RuntimeError

        with pytest.raises(RuntimeError):
            failing()
        assert conn.execute("SELECT count(*) FROM chain_tx").fetchone() == (0,)
    finally:
        conn.close()


def test_database_config_is_strict(tmp_path: Path) -> None:
    with pytest.raises(DatabaseConfigError, match="not set"):
        gwdb.load_database_config({})
    with pytest.raises(DatabaseConfigError, match="password"):
        gwdb.load_database_config({gwdb.URL_ENV: "postgresql://u:secret@h/db"})
    with pytest.raises(DatabaseConfigError, match="postgresql://"):
        gwdb.load_database_config({gwdb.URL_ENV: "mysql://u@h/db"})
    pw = tmp_path / "pw"
    pw.write_text("x\n")
    pw.chmod(0o644)
    cfg = gwdb.load_database_config({gwdb.URL_ENV: "postgresql://u@h/db", gwdb.PASSWORD_FILE_ENV: str(pw)})
    with pytest.raises(DatabaseConfigError, match="group or others"):
        cfg.conninfo()
    pw.chmod(0o600)
    assert "password=x" in cfg.conninfo()


def test_gateway_writes_chain_observations_cursor_nonces_runs_and_raises(gateway_db: GatewayTestDb) -> None:
    hot = _seed_chain(gateway_db)
    conn = gwdb.connect(gateway_db.gateway_config())
    conn.autocommit = True
    try:
        tx_id = _insert_chain_tx(conn, hot)
        conn.execute("UPDATE chain_tx SET second_node_confirmed_at = now() WHERE yap_tx_id = %s", (tx_id,))
        conn.execute("UPDATE chain_network SET cursor_height = 1, cursor_updated_at = now()")
        conn.execute("UPDATE reserve_address SET next_nonce = 1 WHERE address = %s", (hot,))
        conn.execute(
            """INSERT INTO invariant_check_run (id, kind, started_at, finished_at, result, run_trigger)
               VALUES (gen_random_uuid(), 'RESERVE', now(), now(), 'INCONCLUSIVE', 'SCHEDULED')"""
        )
        conn.execute(
            """INSERT INTO system_flag (name, active, reason, cause, set_by)
               VALUES ('withdrawals_frozen', true, 'reserve shortfall', 'RESERVE_SHORTFALL', 'gateway')"""
        )
        conn.execute("SELECT signed_bytes FROM chain_intent_attempt").fetchall()
        assert conn.execute("SELECT count(*) FROM gateway_lock_obligation(gen_random_uuid())").fetchone() == (0,)
        conn.execute("INSERT INTO worker_heartbeat VALUES ('gateway-1', now(), now())")
        conn.execute("UPDATE worker_heartbeat SET beat_at = now() WHERE worker_id = 'gateway-1'")
        # reads it needs: obligations, withdrawals, deposits and the ledger
        for table in ("chain_obligation", "withdrawal", "deposit", "ledger_account", "posting", "entry"):
            conn.execute(f"SELECT count(*) FROM {table}").fetchone()  # noqa: S608 - fixed names
        # guarded even for the gateway: the cursor and the nonce allocator are monotonic; chain_tx is immutable
        with pytest.raises(errors.CheckViolation):
            conn.execute("UPDATE chain_network SET cursor_height = 0")
        with pytest.raises(errors.CheckViolation):
            conn.execute("UPDATE reserve_address SET next_nonce = 0")
        _refused(conn, "UPDATE chain_tx SET second_node_confirmed_at = now() WHERE yap_tx_id = %s", (tx_id,))
    finally:
        conn.close()


def test_gateway_cannot_write_ledger_wallet_or_obligations(gateway_db: GatewayTestDb) -> None:
    hot = _seed_chain(gateway_db)
    with gateway_db.connect(OWNER) as owner:
        owner.execute(
            "INSERT INTO system_flag (name, active, reason, cause, set_by) "
            "VALUES ('settlement_frozen', true, 'm', 'MANUAL', 'op')"
        )
    conn = gwdb.connect(gateway_db.gateway_config())
    conn.autocommit = True
    try:
        tx_id = _insert_chain_tx(conn, hot)
        for query in (
            "INSERT INTO posting (id, kind, idempotency_key, t) VALUES (gen_random_uuid(), 'GRANT', 'k', now())",
            "INSERT INTO entry (posting_id, account_id, amount) VALUES (gen_random_uuid(), gen_random_uuid(), 1)",
            "INSERT INTO ledger_account (id, kind) VALUES (gen_random_uuid(), 'NETWORK_FEES')",
            "INSERT INTO deposit (id, yap_tx_id, purpose, status) "
            "VALUES (gen_random_uuid(), '\\x00', 'MEMBER', 'SEEN')",
            "UPDATE withdrawal SET status = 'FINAL'",
            "UPDATE chain_obligation SET cancel_state = 'CANCELLED'",
            "INSERT INTO chain_obligation (id) VALUES (gen_random_uuid())",
            "SELECT count(*) FROM app_user",
            "SELECT count(*) FROM idempotency_record",
            "DELETE FROM chain_tx",
            "UPDATE chain_tx SET amount = 1",
            "UPDATE chain_network SET min_fee = 1",
            "SELECT ledger_lock_accounts(ARRAY[gen_random_uuid()])",
        ):
            _refused(conn, query)
        # triggers: the gateway writes RESERVE runs only, and cannot lift a manual freeze
        _refused(
            conn,
            "INSERT INTO invariant_check_run (id, kind, started_at, finished_at, ok, run_trigger) "
            "VALUES (gen_random_uuid(), 'INVARIANT', now(), now(), true, 'MANUAL')",
        )
        _refused(conn, "UPDATE system_flag SET active = false WHERE name = 'settlement_frozen'")
        assert conn.execute("SELECT count(*) FROM chain_tx WHERE yap_tx_id = %s", (tx_id,)).fetchone() == (1,)
    finally:
        conn.close()


def test_application_cannot_write_chain_facts_or_read_signed_bytes(gateway_db: GatewayTestDb) -> None:
    hot = _seed_chain(gateway_db)
    with gateway_db.connect(APP) as app:
        for query, params in (
            (
                """INSERT INTO chain_tx (yap_tx_id, cometbft_tx_hash, height, tx_index, block_time_ms, op, sender,
                                         recipient, amount, fee, nonce)
                   VALUES (%s, %s, 1, 0, 1, 'TRANSFER', %s, %s, 1, 1000, 0)""",
                (secrets.token_bytes(32), secrets.token_bytes(32), _address(), hot),
            ),
            (
                "INSERT INTO chain_intent (id, obligation_id, sender, nonce) "
                "VALUES (gen_random_uuid(), gen_random_uuid(), %s, 0)",
                (hot,),
            ),
            ("INSERT INTO chain_intent_attempt (id) VALUES (gen_random_uuid())", ()),
            ("UPDATE chain_intent SET status = 'FINAL'", ()),
            ("UPDATE chain_intent_attempt SET proof_height = 1", ()),
            ("SELECT signed_bytes FROM chain_intent_attempt", ()),
            ("SELECT * FROM chain_intent_attempt", ()),
            ("UPDATE chain_network SET cursor_height = 5", ()),
            ("UPDATE reserve_address SET next_nonce = 5", ()),
            ("SELECT gateway_lock_obligation(gen_random_uuid())", ()),
            (
                "INSERT INTO invariant_check_run (id, kind, started_at, finished_at, result, run_trigger) "
                "VALUES (gen_random_uuid(), 'RESERVE', now(), now(), 'INCONCLUSIVE', 'MANUAL')",
                (),
            ),
        ):
            _refused(app, query, params)
        app.execute("SELECT id, yap_tx_id, cometbft_tx_hash, tx_amount, proof_height FROM chain_intent_attempt")
        app.execute("SELECT obligation_exec_state_of(gen_random_uuid())")
    with gateway_db.connect(READONLY) as ro:
        _refused(ro, "SELECT signed_bytes FROM chain_intent_attempt")


ROLE_MATRIX: list[tuple[str, str, str, bool]] = [
    # (role, table, privilege, expected) — database-design.md §5.2 and ddl.sql §19 (e)
    *[("yapbet_gateway", t, "INSERT", True) for t in ("chain_tx", "chain_intent", "chain_intent_attempt")],
    *[
        ("yapbet_gateway", t, p, False)
        for t in (
            "posting",
            "entry",
            "ledger_account",
            "deposit",
            "deposit_code",
            "withdrawal",
            "withdrawal_address",
            "chain_obligation",
            "welcome_grant",
            "correction",
            "settlement",
            "grant_policy",
            "chain_network",
            "reserve_address",
        )
        for p in ("INSERT", "UPDATE", "DELETE")
        if not (t in ("chain_network", "reserve_address") and p == "UPDATE")
    ],
    *[
        ("yapbet_app", t, p, False)
        for t in ("chain_tx", "chain_intent", "chain_intent_attempt", "chain_network", "reserve_address")
        for p in ("INSERT", "UPDATE", "DELETE")
    ],
    *[
        ("yapbet_app", t, "INSERT", True)
        for t in ("posting", "entry", "ledger_account", "deposit", "withdrawal", "chain_obligation")
    ],
    *[("yapbet_app", t, "UPDATE", False) for t in ("posting", "entry", "ledger_account")],
]


def test_role_privilege_matrix(gateway_db: GatewayTestDb) -> None:
    with gateway_db.admin() as conn:
        wrong = []
        for role, table, privilege, expected in ROLE_MATRIX:
            rel = f"yapbet.{table}"
            (has,) = conn.execute("SELECT has_table_privilege(%s, %s, %s)", (role, rel, privilege)).fetchone()
            if not has and privilege != "DELETE":  # column grants (INSERT/UPDATE of some columns)
                (has,) = conn.execute("SELECT has_any_column_privilege(%s, %s, %s)", (role, rel, privilege)).fetchone()
            if has != expected:
                wrong.append((role, table, privilege, has))
        assert wrong == []
        column_rights = conn.execute(
            """SELECT r, has_column_privilege(r, 'yapbet.chain_intent_attempt', 'signed_bytes', 'SELECT')
                 FROM unnest(ARRAY['yapbet_gateway', 'yapbet_app', 'yapbet_readonly', 'yapbet_maintenance']) r"""
        ).fetchall()
        assert dict(column_rights) == {
            "yapbet_gateway": True,
            "yapbet_app": False,
            "yapbet_readonly": False,
            "yapbet_maintenance": False,
        }


_LITERAL = re.compile(r"'((?:[^']|'')*)'::")
SCHEMA_ENUMS: dict[str, type[StrEnum]] = {
    "domain:intent_status": schema.IntentStatus,
    "domain:obligation_cancel_state": schema.ObligationCancelState,
    "domain:obligation_exec_state": schema.ObligationExecState,
    "domain:reconcile_result": schema.ReconcileResult,
    "check:chain_obligation.kind": schema.ObligationKind,
    "check:chain_obligation.transfer_purpose": schema.TransferPurpose,
    "check:chain_tx.op": schema.ChainOp,
    "check:reserve_address.role": schema.ReserveRole,
    "check:invariant_check_run.kind": schema.CheckRunKind,
    "check:system_flag.name": schema.FreezeFlag,
    "check:system_flag.cause": schema.FreezeCause,
}


@pytest.mark.parametrize("source", sorted(SCHEMA_ENUMS))
def test_schema_enums_equal_the_catalog(gateway_db: GatewayTestDb, source: str) -> None:
    kind, name = source.split(":")
    with gateway_db.admin() as conn:
        if kind == "domain":
            rows = conn.execute(
                """SELECT pg_get_constraintdef(c.oid) FROM pg_constraint c JOIN pg_type t ON t.oid = c.contypid
                     JOIN pg_namespace n ON n.oid = t.typnamespace WHERE n.nspname = 'yapbet' AND t.typname = %s""",
                (name,),
            ).fetchall()
        else:
            table, column = name.split(".")
            rows = conn.execute(
                """SELECT pg_get_constraintdef(c.oid) FROM pg_constraint c
                     JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1]
                    WHERE c.conrelid = ('yapbet.' || %s)::regclass AND c.contype = 'c'
                      AND array_length(c.conkey, 1) = 1 AND a.attname = %s""",
                (table, column),
            ).fetchall()
    lists = [set(_LITERAL.findall(r[0])) for r in rows]
    lists = [v for v in lists if len(v) > 1]
    assert len(lists) == 1, rows
    assert {m.value for m in SCHEMA_ENUMS[source]} == lists[0]


def test_m11_lifecycle_states_are_database_states() -> None:
    assert {s.value for s in IntentState} <= {s.value for s in schema.IntentStatus}
