"""The deployment mode record (revision 0012; docs/spec/standalone-contract.md §1, decision D120): one persistent,
append-only row, written once by the owner on a zero ledger; fail closed without it; the seal of the chain identity;
``init-mode`` in both modes; ``ensure_singleton_accounts`` per mode."""

from __future__ import annotations

from typing import Any
from uuid import uuid7

import psycopg
import pytest
from psycopg import errors as pg

from tests.support import factories as f
from tests.support.testdb import STANDALONE_TEST_CAP, Cluster, TestDatabase
from yapbet.db import deployment
from yapbet.db.deployment import Mode
from yapbet.db.tx import transaction
from yapbet.errors import InvalidState, ValidationFailed
from yapbet.ledger import mode_init
from yapbet.ledger.contracts import BACKED_SINGLETON_KINDS, STANDALONE_SINGLETON_KINDS, AccountKind, PostingKind
from yapbet.ledger.posting import Entry, create_account, ensure_singleton_accounts, post, singleton_kinds

pytestmark = pytest.mark.db

INSERT_MODE = """INSERT INTO yapbet.deployment_mode_event (seq, kind, mode, operator_id, economy_id, issuance_cap, provenance,
                         provenance_detail)
                 VALUES (%s, %s, %s, 'op', gen_random_uuid(), %s, %s, '{}')"""


@pytest.fixture
def bare(cluster: Cluster, empty_db: TestDatabase) -> TestDatabase:
    """Migrated to head, no mode record (what ``yapbet-migrate`` leaves behind)."""
    cluster.bootstrap(empty_db.name)
    cluster.migrate(empty_db.name)
    return empty_db


def test_the_backed_template_has_one_admin_init_row(db: TestDatabase) -> None:
    with db.owner() as conn:
        rows = conn.execute(
            "SELECT seq, kind, mode, issuance_cap, provenance FROM yapbet.deployment_mode_event"
        ).fetchall()
    assert rows == [(1, "INIT", "YAPCHAIN_BACKED", None, "ADMIN_INIT")]


def test_the_standalone_template_has_the_five_singletons_and_the_cap(standalone_db: TestDatabase) -> None:
    with standalone_db.owner() as conn:
        mode = conn.execute("SELECT mode, issuance_cap, provenance FROM yapbet.deployment_mode_event").fetchone()
        kinds = {r[0] for r in conn.execute("SELECT kind FROM yapbet.ledger_account").fetchall()}
    assert mode == ("STANDALONE", STANDALONE_TEST_CAP, "ADMIN_INIT")
    assert kinds == {k.value for k in STANDALONE_SINGLETON_KINDS}
    assert "CHAIN_RESERVE" not in kinds and "NETWORK_FEES" not in kinds


def test_the_row_is_append_only_for_every_role(db: TestDatabase) -> None:
    with db.owner() as owner:
        for stmt in (
            "UPDATE yapbet.deployment_mode_event SET operator_id = 'x'",
            "UPDATE yapbet.deployment_mode_event SET mode = 'STANDALONE', issuance_cap = 1",
            "DELETE FROM yapbet.deployment_mode_event",
            "TRUNCATE yapbet.deployment_mode_event",
        ):
            with pytest.raises(psycopg.Error):
                owner.execute(stmt)
        with pytest.raises(pg.UniqueViolation):  # exactly one row in 0012 (seq is the primary key)
            owner.execute(INSERT_MODE, (1, "INIT", "YAPCHAIN_BACKED", None, "ADMIN_INIT"))
        with pytest.raises(pg.CheckViolation):
            owner.execute(INSERT_MODE, (2, "INIT", "YAPCHAIN_BACKED", None, "ADMIN_INIT"))
    with db.app() as app:  # the application role only reads
        assert app.execute("SELECT mode FROM yapbet.deployment_mode_event").fetchone() == ("YAPCHAIN_BACKED",)
        for stmt in (
            "UPDATE yapbet.deployment_mode_event SET mode = 'STANDALONE'",
            "DELETE FROM yapbet.deployment_mode_event",
            INSERT_MODE.replace("%s", "1", 1).replace("%s", "'INIT'", 1),
        ):
            with pytest.raises(pg.InsufficientPrivilege):
                app.execute(stmt, (None,) * stmt.count("%s") if "%s" in stmt else None)


@pytest.mark.parametrize("login", ["yapbet_app_login", "yapbet_maintenance_login", "yapbet_readonly_login",
                                   "yapbet_gateway_login"])  # fmt: skip
def test_every_role_can_read_the_mode(db: TestDatabase, login: str) -> None:
    """The gateway reads it to refuse to start (an explicit grant, not part of ``GRANT SELECT ON ALL TABLES``)."""
    with db.connect(login, autocommit=True) as conn:
        assert conn.execute("SELECT deployment_mode()").fetchone() == ("YAPCHAIN_BACKED",)
        assert conn.execute("SELECT count(*) FROM yapbet.deployment_mode_event").fetchone() == (1,)


def test_check_constraints_of_the_row(bare: TestDatabase) -> None:
    with bare.owner() as owner:
        bad: list[tuple[Any, ...]] = [
            (1, "INIT", "STANDALONE", None, "ADMIN_INIT"),  # a STANDALONE row needs a cap
            (1, "INIT", "STANDALONE", 0, "ADMIN_INIT"),  # a positive one
            (1, "INIT", "YAPCHAIN_BACKED", 5, "ADMIN_INIT"),  # BACKED has none
            (1, "INIT", "STANDALONE", 5, "REVISION_0012_BACKFILL"),  # a backfill is always BACKED
            (1, "INIT", "OTHER", None, "ADMIN_INIT"),
            (1, "MIGRATION", "YAPCHAIN_BACKED", None, "ADMIN_INIT"),  # MIGRATION only in a later revision
        ]
        for params in bad:
            with pytest.raises(pg.CheckViolation):
                owner.execute(INSERT_MODE, params)
        owner.execute(INSERT_MODE, (1, "INIT", "STANDALONE", 5, "ADMIN_INIT"))


def test_without_a_mode_every_posting_is_refused_and_nothing_treats_it_as_backed(bare: TestDatabase) -> None:
    from yapbet.db.errors import translate_db_errors  # noqa: PLC0415
    from yapbet.db.pool import open_pool  # noqa: PLC0415
    from yapbet.errors import LedgerRejected  # noqa: PLC0415

    pool = open_pool(bare.target("app"), max_size=2, wait=True)
    try:
        with transaction(pool, strict_lock_order=True) as tx:
            assert deployment.read(tx) is None
            with pytest.raises(deployment.ModeMissingError):  # never the BACKED set by default (fail closed)
                ensure_singleton_accounts(tx)
            with pytest.raises(deployment.ModeMissingError):
                singleton_kinds(tx)
            accounts = {k: create_account(tx, k) for k in sorted(BACKED_SINGLETON_KINDS)}
            assert set(accounts) == set(BACKED_SINGLETON_KINDS)
            user = f.create_user(tx)
            issuance = create_account(tx, AccountKind.ISSUANCE)  # the contra account can hold a negative balance
        # the only posting that can reach posting_check on an all-zero ledger is a contra posting; it is refused
        with (
            pytest.raises(LedgerRejected, match="no deployment mode is recorded"),
            translate_db_errors(),
            transaction(pool, strict_lock_order=True) as tx,
        ):
            post(
                tx,
                PostingKind.ISSUANCE_FUNDING,
                "no-mode",
                [Entry(issuance, -1), Entry(accounts[AccountKind.GRANT_BUDGET], 1)],
                actor_user_id=user,
                reason="a posting without a recorded mode",
            )
        with pytest.raises(deployment.ModeMissingError), transaction(pool, strict_lock_order=True) as tx:
            deployment.require(tx)
    finally:
        pool.close()


def test_the_chain_identity_is_sealed_by_the_mode(bare: TestDatabase, cluster: Cluster) -> None:
    """``chain_network`` and ``reserve_address`` accept an insert only in YAPCHAIN_BACKED (the owner's step)."""
    with bare.owner() as owner:
        with pytest.raises(pg.CheckViolation, match="only in a YAPCHAIN_BACKED deployment"):  # no mode: fail closed
            f.setup_chain(owner)
        owner.execute(INSERT_MODE, (1, "INIT", "STANDALONE", 10, "ADMIN_INIT"))
        with pytest.raises(pg.CheckViolation, match="only in a YAPCHAIN_BACKED deployment"):
            f.setup_chain(owner)
        with pytest.raises(pg.CheckViolation, match="only in a YAPCHAIN_BACKED deployment"):
            owner.execute("INSERT INTO yapbet.reserve_address (address, role, next_nonce) VALUES (%s, 'HOT', 0)",
                          (f.tyap_address(),))  # fmt: skip


def test_backed_can_register_its_chain_identity(db: TestDatabase) -> None:
    with db.owner() as owner:
        reserve = f.setup_chain(owner)
        assert owner.execute("SELECT count(*) FROM yapbet.reserve_address").fetchone() == (3,)
        assert reserve.hot


def test_init_mode_standalone_writes_the_row_and_the_standalone_singletons(bare: TestDatabase) -> None:
    with bare.owner() as owner:
        owner.execute("SET search_path = yapbet")
        record = mode_init.init_mode(owner, mode=Mode.STANDALONE, operator_id="alpha", issuance_cap=5_000_000,
                                     tool_version="t")  # fmt: skip
        assert (record.mode, record.issuance_cap, record.provenance) == (Mode.STANDALONE, 5_000_000, "ADMIN_INIT")
        kinds = {r[0] for r in owner.execute("SELECT kind FROM ledger_account").fetchall()}
        assert kinds == {k.value for k in STANDALONE_SINGLETON_KINDS}
        detail = owner.execute("SELECT provenance_detail FROM deployment_mode_event").fetchone()[0]
        assert detail["ledger_facts"]["postings"] == 0
        with pytest.raises(InvalidState, match="already initialised"):  # never twice, never another mode
            mode_init.init_mode(owner, mode=Mode.YAPCHAIN_BACKED, operator_id="alpha", issuance_cap=None,
                                tool_version="t")  # fmt: skip


def test_init_mode_backed_writes_the_seven_singletons(bare: TestDatabase) -> None:
    with bare.owner() as owner:
        owner.execute("SET search_path = yapbet")
        record = mode_init.init_mode(owner, mode=Mode.YAPCHAIN_BACKED, operator_id="alpha", issuance_cap=None,
                                     tool_version="t")  # fmt: skip
        assert record.mode is Mode.YAPCHAIN_BACKED and record.issuance_cap is None
        kinds = {r[0] for r in owner.execute("SELECT kind FROM ledger_account").fetchall()}
        assert kinds == {k.value for k in BACKED_SINGLETON_KINDS} and "ISSUANCE" not in kinds


def test_init_mode_validates_the_cap_per_mode(bare: TestDatabase) -> None:
    with bare.owner() as owner:
        owner.execute("SET search_path = yapbet")
        for mode, cap in ((Mode.STANDALONE, None), (Mode.STANDALONE, 0), (Mode.YAPCHAIN_BACKED, 5),
                          (Mode.STANDALONE, 2**63)):  # fmt: skip
            with pytest.raises(ValidationFailed):
                mode_init.init_mode(owner, mode=mode, operator_id="alpha", issuance_cap=cap, tool_version="t")
        assert owner.execute("SELECT count(*) FROM deployment_mode_event").fetchone() == (0,)


def test_init_mode_refuses_a_nonzero_balance(cluster: Cluster, empty_db: TestDatabase) -> None:
    """A ledger with a balance cannot be stamped in either mode (a superuser plants one, bypassing the account guard)."""
    cluster.bootstrap(empty_db.name)
    cluster.migrate(empty_db.name)
    with empty_db.admin() as admin:
        admin.execute("ALTER TABLE yapbet.ledger_account DISABLE TRIGGER ledger_account_guard")
        admin.execute(
            "INSERT INTO yapbet.ledger_account (id, kind, balance) VALUES (gen_random_uuid(), 'GRANT_BUDGET', 5)"
        )
        admin.execute("ALTER TABLE yapbet.ledger_account ENABLE TRIGGER ledger_account_guard")
    with empty_db.owner() as owner:
        owner.execute("SET search_path = yapbet")
        for mode, cap in ((Mode.STANDALONE, 100), (Mode.YAPCHAIN_BACKED, None)):
            with pytest.raises(InvalidState, match="zero ledger") as caught:
                mode_init.init_mode(owner, mode=mode, operator_id="alpha", issuance_cap=cap, tool_version="t")
            assert caught.value.params["facts"] == {"nonzero_balances": 1}
        with pytest.raises(pg.CheckViolation, match="zero ledger"):  # the trigger is the backstop
            owner.execute(INSERT_MODE.replace("yapbet.", ""), (1, "INIT", "YAPCHAIN_BACKED", None, "ADMIN_INIT"))


def test_init_mode_refuses_chain_facts(cluster: Cluster, empty_db: TestDatabase) -> None:
    """A database that has any chain row cannot be stamped by ``init-mode`` (ADMIN_INIT): application check and
    trigger."""
    cluster.bootstrap(empty_db.name)
    cluster.migrate(empty_db.name)
    with (
        empty_db.admin() as admin
    ):  # superuser inserts a chain identity bypassing the seal (the seal is not the subject)
        admin.execute("ALTER TABLE yapbet.chain_network DISABLE TRIGGER chain_network_mode_seal")
        admin.execute(
            """INSERT INTO yapbet.chain_network (chain_id, genesis_hash, protocol_version, address_hrp, min_fee,
                      account_creation_fee, max_memo_bytes, max_tx_ttl_ms, second_node_threshold, cursor_height)
               VALUES ('x', decode(repeat('00', 32), 'hex'), 2, 'tyap', 1000, 1000000, 128, 3600000, 1, 0)"""
        )
    with empty_db.owner() as owner:
        owner.execute("SET search_path = yapbet")
        for mode, cap in ((Mode.STANDALONE, 100), (Mode.YAPCHAIN_BACKED, None)):
            with pytest.raises(InvalidState, match="zero ledger"):
                mode_init.init_mode(owner, mode=mode, operator_id="alpha", issuance_cap=cap, tool_version="t")
        # the trigger is the backstop when the application check is bypassed
        with pytest.raises(pg.CheckViolation, match="zero ledger"):
            owner.execute(INSERT_MODE.replace("yapbet.", ""), (1, "INIT", "STANDALONE", 5, "ADMIN_INIT"))


def test_init_mode_refuses_a_ledger_with_postings(cluster: Cluster, db: TestDatabase) -> None:
    """In a stamped BACKED database with postings no second row can be written (primary key), and the zero-ledger guard
    would refuse it anyway."""
    with db.owner() as owner:
        owner.execute("SET search_path = yapbet")
        record = deployment.read(owner)
        assert record is not None
        with pytest.raises(InvalidState, match="already initialised"):
            mode_init.init_mode(owner, mode=Mode.STANDALONE, operator_id="alpha", issuance_cap=1, tool_version="t")


def test_ensure_singleton_accounts_follows_the_mode(db: TestDatabase, standalone_db: TestDatabase) -> None:
    for database, expected in ((db, BACKED_SINGLETON_KINDS), (standalone_db, STANDALONE_SINGLETON_KINDS)):
        with database.app() as conn:
            assert set(ensure_singleton_accounts(conn)) == set(expected)
            assert uuid7() and conn.execute("SELECT count(*) FROM yapbet.ledger_account").fetchone()[0] >= len(expected)


@pytest.mark.parametrize("kind", ["CHAIN_RESERVE", "NETWORK_FEES", "SUSPENSE_DEPOSIT"])
def test_init_mode_standalone_refuses_zero_balance_chain_kind_accounts(bare: TestDatabase, kind: str) -> None:
    """A pre-0012 ``bootstrap-ledger`` leaves zero-balance chain singletons: STANDALONE would be frozen by SA-1 for good,
    so it is refused (application check and trigger); BACKED can still be initialised on such a database."""
    with bare.owner() as owner:
        owner.execute("SET search_path = yapbet")
        create_account(owner, AccountKind(kind))
        with pytest.raises(InvalidState, match="chain-kind accounts") as caught:
            mode_init.init_mode(owner, mode=Mode.STANDALONE, operator_id="alpha", issuance_cap=100, tool_version="t")
        assert caught.value.params["facts"] == {"chain_kind_accounts": 1}
        with pytest.raises(pg.CheckViolation, match="chain-kind accounts"):  # the trigger is the backstop
            owner.execute(INSERT_MODE.replace("yapbet.", ""), (1, "INIT", "STANDALONE", 5, "ADMIN_INIT"))
        assert owner.execute("SELECT count(*) FROM deployment_mode_event").fetchone() == (0,)
        record = mode_init.init_mode(owner, mode=Mode.YAPCHAIN_BACKED, operator_id="alpha", issuance_cap=None,
                                     tool_version="t")  # fmt: skip
        assert record.mode is Mode.YAPCHAIN_BACKED


def test_singleton_kinds_takes_an_explicit_mode_and_otherwise_fails_closed(
    bare: TestDatabase, standalone_db: TestDatabase
) -> None:
    with bare.owner() as owner:
        owner.execute("SET search_path = yapbet")
        assert singleton_kinds(owner, Mode.STANDALONE) == STANDALONE_SINGLETON_KINDS
        assert singleton_kinds(owner, Mode.YAPCHAIN_BACKED) == BACKED_SINGLETON_KINDS
        with pytest.raises(deployment.ModeMissingError):
            singleton_kinds(owner)
    with standalone_db.owner() as owner:
        owner.execute("SET search_path = yapbet")
        assert singleton_kinds(owner) == STANDALONE_SINGLETON_KINDS


@pytest.mark.parametrize("table", ["chain_intent", "chain_intent_attempt"])
def test_init_mode_refuses_intent_rows(cluster: Cluster, empty_db: TestDatabase, table: str) -> None:
    """``chain_intent`` and ``chain_intent_attempt`` rows also keep a database from being stamped, in both modes."""
    cluster.bootstrap(empty_db.name)
    cluster.migrate(empty_db.name)
    with empty_db.admin() as admin:  # a superuser plants an orphan row (foreign keys and triggers off)
        admin.execute("SET session_replication_role = replica")
        if table == "chain_intent":
            admin.execute(
                "INSERT INTO yapbet.chain_intent (id, obligation_id, sender, nonce) VALUES (%s, %s, %s, 0)",
                (uuid7(), uuid7(), f.tyap_address()),
            )
        else:
            admin.execute(
                """INSERT INTO yapbet.chain_intent_attempt (id, intent_id, attempt_no, yap_tx_id, cometbft_tx_hash,
                          signed_bytes, chain_id, fee, expires_at_ms, tx_sender, tx_nonce, tx_op, tx_amount, tx_memo,
                          verified_at)
                   SELECT %s, %s, 1,
                          pg_catalog.sha256('\\x0b'::bytea || convert_to('YAP/txid/v1', 'UTF8') || b), pg_catalog.sha256(b), b,
                          'x', 1, 1, %s, 0, 'BURN', 1, ''::bytea, now()
                     FROM (SELECT decode(repeat('03', 64), 'hex') AS b) s""",
                (uuid7(), uuid7(), f.tyap_address()),
            )
    with empty_db.owner() as owner:
        owner.execute("SET search_path = yapbet")
        for mode, cap in ((Mode.STANDALONE, 100), (Mode.YAPCHAIN_BACKED, None)):
            with pytest.raises(InvalidState, match="zero ledger") as caught:
                mode_init.init_mode(owner, mode=mode, operator_id="alpha", issuance_cap=cap, tool_version="t")
            assert caught.value.params["facts"] == {f"{table}_rows": 1}
        with pytest.raises(pg.CheckViolation, match="zero ledger"):
            owner.execute(INSERT_MODE.replace("yapbet.", ""), (1, "INIT", "YAPCHAIN_BACKED", None, "ADMIN_INIT"))
