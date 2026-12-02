"""T-MIG: migrations from empty, repeated runs, comparison with the reference DDL, downgrade, owner-only DDL."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import psycopg
import pytest

from tests.support import procs
from tests.support.testdb import Cluster, TestDatabase, fresh_database
from yapbet.db import migrate
from yapbet.db.schema_version import EXPECTED_HEAD

pytestmark = pytest.mark.db

DDL_PATH = Path(__file__).resolve().parents[2] / "docs" / "spec" / "schema" / "ddl.sql"
FOUNDATION_TABLES = (
    "audit_event",
    "outbox_message",
    "idempotency_record",
    "job_item_failure",
    "worker_heartbeat",
    "job",
)
FOUNDATION_FUNCTIONS = ("yb_now", "forbid_fact_mutation")
FOUNDATION_DOMAINS = ("sha256", "hash128")
# Constraints of ddl.sql that the foundation migration leaves out on purpose (FKs to app_user, created in M1.3/M1.5).
OMITTED_CONSTRAINTS = {
    ("idempotency_record", "idempotency_record_user_id_fkey"),
    ("outbox_message", "outbox_message_user_id_fkey"),
}


def _rows(conn: psycopg.Connection[Any], query: str, *params: Any) -> list[tuple[Any, ...]]:
    return [tuple(r) for r in conn.execute(query, params).fetchall()]  # type: ignore[arg-type]


def describe(conn: psycopg.Connection[Any]) -> dict[str, Any]:
    """Catalog description of the foundation objects in schema yapbet (columns, constraints, indexes, grants…)."""
    out: dict[str, Any] = {}
    for table in FOUNDATION_TABLES:
        rel = f"yapbet.{table}"
        out[f"{table}.owner"] = _rows(
            conn, "SELECT pg_get_userbyid(relowner) FROM pg_class WHERE oid = %s::regclass", rel
        )
        out[f"{table}.columns"] = _rows(
            conn,
            """SELECT a.attnum, a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull,
                      pg_get_expr(d.adbin, d.adrelid), col_description(a.attrelid, a.attnum)
                 FROM pg_attribute a LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
                WHERE a.attrelid = %s::regclass AND a.attnum > 0 AND NOT a.attisdropped ORDER BY a.attnum""",
            rel,
        )
        out[f"{table}.constraints"] = sorted(
            r
            for r in _rows(
                conn,
                "SELECT conname, contype, pg_get_constraintdef(oid) FROM pg_constraint WHERE conrelid = %s::regclass",
                rel,
            )
            if (table, r[0]) not in OMITTED_CONSTRAINTS
        )
        out[f"{table}.indexes"] = sorted(
            _rows(
                conn,
                "SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = 'yapbet' AND tablename = %s",
                table,
            )
        )
        out[f"{table}.triggers"] = sorted(
            _rows(
                conn,
                "SELECT tgname, pg_get_triggerdef(oid) FROM pg_trigger WHERE tgrelid = %s::regclass AND NOT tgisinternal",
                rel,
            )
        )
        out[f"{table}.table_acl"] = sorted(
            _rows(
                conn,
                """SELECT coalesce(pg_get_userbyid(nullif(a.grantee, 0)), 'PUBLIC'), a.privilege_type
                     FROM pg_class c, aclexplode(c.relacl) a WHERE c.oid = %s::regclass""",
                rel,
            )
        )
        out[f"{table}.column_acl"] = sorted(
            _rows(
                conn,
                """SELECT at.attname, coalesce(pg_get_userbyid(nullif(a.grantee, 0)), 'PUBLIC'), a.privilege_type
                     FROM pg_attribute at, aclexplode(at.attacl) a
                    WHERE at.attrelid = %s::regclass AND at.attacl IS NOT NULL""",
                rel,
            )
        )
    for fn in FOUNDATION_FUNCTIONS:
        out[f"function.{fn}"] = _rows(
            conn,
            """SELECT p.prosrc, l.lanname, p.provolatile, p.prosecdef, pg_get_function_result(p.oid),
                      pg_get_userbyid(p.proowner),
                      (SELECT array_agg(coalesce(pg_get_userbyid(nullif(a.grantee, 0)), 'PUBLIC') || ':' || a.privilege_type
                                        ORDER BY 1) FROM aclexplode(p.proacl) a)
                 FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace JOIN pg_language l ON l.oid = p.prolang
                WHERE n.nspname = 'yapbet' AND p.proname = %s""",
            fn,
        )
    for dom in FOUNDATION_DOMAINS:
        out[f"domain.{dom}"] = _rows(
            conn,
            """SELECT format_type(t.typbasetype, t.typtypmod), t.typnotnull,
                      (SELECT array_agg(pg_get_constraintdef(c.oid) ORDER BY c.conname) FROM pg_constraint c
                        WHERE c.contypid = t.oid)
                 FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace
                WHERE n.nspname = 'yapbet' AND t.typname = %s""",
            dom,
        )
    out["schema"] = _rows(
        conn,
        """SELECT pg_get_userbyid(nspowner),
                  (SELECT array_agg(coalesce(pg_get_userbyid(nullif(a.grantee, 0)), 'PUBLIC') || ':' || a.privilege_type
                                    ORDER BY 1) FROM aclexplode(nspacl) a)
             FROM pg_namespace WHERE nspname = 'yapbet'""",
    )
    return out


@pytest.fixture(scope="module")
def reference(cluster: Cluster) -> Any:
    """docs/spec/schema/ddl.sql applied as a psql script would apply it (superuser)."""
    script = "\n".join(line for line in DDL_PATH.read_text(encoding="utf-8").splitlines() if not line.startswith("\\"))
    with fresh_database(cluster, template=None) as ref:
        with ref.admin() as conn:
            conn.execute(script.encode("utf-8"))
        with ref.admin() as conn:
            yield describe(conn)


def _diff(a: dict[str, Any], b: dict[str, Any]) -> dict[str, tuple[Any, Any]]:
    return {k: (a.get(k), b.get(k)) for k in sorted(set(a) | set(b)) if a.get(k) != b.get(k)}


def test_mig01_head_equals_reference_ddl(cluster: Cluster, empty_db: TestDatabase, reference: Any) -> None:
    """T-MIG-01 (foundation subset): migrations at head reproduce ddl.sql for every foundation object (incl. job)."""
    cluster.bootstrap(empty_db.name)
    cluster.migrate(empty_db.name)
    with empty_db.admin() as conn:
        assert _diff(reference, describe(conn)) == {}


def test_mig01_revision_0001_lacks_only_the_job_queue(cluster: Cluster, empty_db: TestDatabase) -> None:
    """Revision 0001 lacks exactly what revision 0002 adds: the job table and the item type 'JOB'."""
    cluster.bootstrap(empty_db.name)
    cluster.migrate(empty_db.name, "0001")
    with empty_db.admin() as conn:
        assert conn.execute("SELECT to_regclass('yapbet.job')").fetchone() == (None,)
        (check,) = conn.execute(
            """SELECT pg_get_constraintdef(oid) FROM pg_constraint
                WHERE conname = 'job_item_failure_item_type_check'"""
        ).fetchone()
        assert "'OUTBOX'" in check and "'JOB'" not in check


def test_expected_head_matches_migrations() -> None:
    assert migrate.head_revision() == EXPECTED_HEAD


def test_empty_database_to_head_and_repeat_is_noop(cluster: Cluster, empty_db: TestDatabase) -> None:
    """Migrating an empty database works; bootstrap and `upgrade head` twice change nothing."""
    cluster.bootstrap(empty_db.name)
    cluster.migrate(empty_db.name)
    with empty_db.admin() as conn:
        first = describe(conn)
        assert migrate.current_revision(conn) == EXPECTED_HEAD
    cluster.bootstrap(empty_db.name)
    cluster.migrate(empty_db.name)
    with empty_db.admin() as conn:
        assert describe(conn) == first
        assert migrate.current_revision(conn) == EXPECTED_HEAD


def test_cli_bootstrap_and_upgrade_twice(cluster: Cluster, empty_db: TestDatabase, tmp_path: Path) -> None:
    """The console script path: bootstrap (administrator) then upgrade (owner), each run twice."""
    admin_pw = tmp_path / "admin.password"
    admin_pw.write_text(cluster.admin_url.split("://", 1)[1].split("@", 1)[0].split(":", 1)[1])
    admin_pw.chmod(0o600)
    admin_user = cluster.admin_url.split("://", 1)[1].split(":", 1)[0]
    env = empty_db.env(
        YAPBET_BOOTSTRAP_DATABASE_URL=cluster.url(admin_user, empty_db.name),
        YAPBET_BOOTSTRAP_DATABASE_PASSWORD_FILE=str(admin_pw),
        YAPBET_BOOTSTRAP_SECRETS_DIR=str(cluster.secrets_dir),
    )
    for _ in range(2):
        result = procs.run("yapbet-migrate", env, "bootstrap")
        assert result.returncode == 0, result.stdout + result.stderr
    for _ in range(2):
        result = procs.run("yapbet-migrate", env, "upgrade")
        assert result.returncode == 0, result.stdout + result.stderr
    result = procs.run("yapbet-migrate", env, "check")
    assert result.returncode == 0, result.stdout + result.stderr
    result = procs.run("yapbet-migrate", env, "current")
    assert EXPECTED_HEAD in result.stdout


def test_mig04_downgrade_latest_and_upgrade_again(cluster: Cluster, empty_db: TestDatabase) -> None:
    cluster.bootstrap(empty_db.name)
    cluster.migrate(empty_db.name)
    target = cluster.target("migrate", "yapbet_migrator", empty_db.name)
    migrate.downgrade(target, "0001")
    with empty_db.admin() as conn:
        assert migrate.current_revision(conn) == "0001"
        assert conn.execute("SELECT to_regclass('yapbet.job')").fetchone() == (None,)
    migrate.upgrade(target)
    with empty_db.admin() as conn:
        assert migrate.current_revision(conn) == EXPECTED_HEAD


def test_mig05_objects_owned_by_owner_and_app_has_no_ddl(db: TestDatabase) -> None:
    with db.admin() as conn:
        owners = conn.execute(
            """SELECT DISTINCT pg_get_userbyid(relowner) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'yapbet' AND c.relname NOT IN ('test_clock', 'test_effect')"""
        ).fetchall()
        assert owners == [("yapbet_owner",)]
        app_rights = conn.execute(
            """SELECT has_schema_privilege('yapbet_app', 'yapbet', 'CREATE'),
                      has_database_privilege('yapbet_app', current_database(), 'CREATE'),
                      has_table_privilege('yapbet_app', 'yapbet.audit_event', 'TRUNCATE'),
                      (SELECT rolcreaterole OR rolcreatedb OR rolsuper FROM pg_roles WHERE rolname = 'yapbet_app_login')"""
        ).fetchone()
        assert app_rights == (False, False, False, False)


def test_migrations_run_as_owner_not_superuser(db: TestDatabase) -> None:
    with db.owner() as conn:
        row = conn.execute(
            "SELECT current_user, session_user, (SELECT rolsuper FROM pg_roles WHERE rolname = session_user)"
        ).fetchone()
        assert row == ("yapbet_owner", "yapbet_migrator", False)
