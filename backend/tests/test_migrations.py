"""T-MIG: migrations from empty, repeated runs, comparison with the reference DDL, downgrade, owner-only DDL."""

from __future__ import annotations

from datetime import timedelta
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
# Relations that exist only in migrated (alembic_version) or test (test_clock, test_effect) databases.
NOT_IN_DDL = ("alembic_version", "test_clock", "test_effect")
# Known, accepted catalog differences between `upgrade head` and ddl.sql: revision 0002 put a table comment on `job`
# (ddl.sql has none). Comments carry no semantics; published revisions are immutable.
KNOWN_DIFFERENCES = frozenset({"table.job.comment"})

ACL = """(SELECT array_agg(coalesce(pg_get_userbyid(nullif(a.grantee, 0)), 'PUBLIC') || ':' || a.privilege_type
                          || CASE WHEN a.is_grantable THEN '*' ELSE '' END ORDER BY 1) FROM aclexplode({col}) a)"""


def _rows(conn: psycopg.Connection[Any], query: str, *params: Any) -> list[tuple[Any, ...]]:
    return [tuple(r) for r in conn.execute(query, params).fetchall()]  # type: ignore[arg-type]


def describe(conn: psycopg.Connection[Any]) -> dict[str, Any]:
    """Catalog description of every object in schema yapbet, keyed by object (generic: no list of names).

    Tables (owner, columns with types/defaults/generation/comments, table comment, constraints with deferrability,
    indexes, triggers with enabled state, table and column privileges, row security), functions (body, language,
    volatility, strictness, security definer, settings, result, owner, privileges, comment), domains, other types,
    sequences, views, the schema's owner/privileges/default privileges and the group roles' settings.
    """
    out: dict[str, Any] = {}
    relations = _rows(
        conn,
        """SELECT c.relname, c.relkind FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'yapbet' AND c.relkind IN ('r', 'p', 'v', 'm', 'S', 'f')
              AND c.relname <> ALL (%s) ORDER BY 1""",
        list(NOT_IN_DDL),
    )
    out["relations"] = relations
    for name, kind in relations:
        rel = f"yapbet.{name}"
        key = f"table.{name}"
        out[f"{key}.class"] = _rows(
            conn,
            f"""SELECT pg_get_userbyid(relowner), relkind, relrowsecurity, relforcerowsecurity, reloptions,
                      relpersistence, {ACL.format(col="relacl")}
                 FROM pg_class WHERE oid = %s::regclass""",
            rel,
        )
        out[f"{key}.comment"] = _rows(conn, "SELECT obj_description(%s::regclass, 'pg_class')", rel)[0][0]
        out[f"{key}.columns"] = _rows(
            conn,
            f"""SELECT a.attnum, a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull, a.attgenerated,
                      a.attidentity, pg_get_expr(d.adbin, d.adrelid), col_description(a.attrelid, a.attnum),
                      {ACL.format(col="a.attacl")}
                 FROM pg_attribute a LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
                WHERE a.attrelid = %s::regclass AND a.attnum > 0 AND NOT a.attisdropped ORDER BY a.attnum""",
            rel,
        )
        if kind in {"v", "m"}:
            out[f"{key}.view"] = _rows(conn, "SELECT pg_get_viewdef(%s::regclass)", rel)
        out[f"{key}.constraints"] = sorted(
            _rows(
                conn,
                """SELECT conname, contype, pg_get_constraintdef(oid), condeferrable, condeferred, convalidated
                     FROM pg_constraint WHERE conrelid = %s::regclass""",
                rel,
            )
        )
        out[f"{key}.indexes"] = sorted(
            _rows(
                conn, "SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = 'yapbet' AND tablename = %s", name
            )
        )
        out[f"{key}.triggers"] = sorted(
            _rows(
                conn,
                """SELECT tgname, pg_get_triggerdef(oid), tgenabled, tgdeferrable, tginitdeferred
                     FROM pg_trigger WHERE tgrelid = %s::regclass AND NOT tgisinternal""",
                rel,
            )
        )
    for row in _rows(
        conn,
        f"""SELECT p.proname || '(' || pg_get_function_identity_arguments(p.oid) || ')', p.prokind, p.prosrc,
                  l.lanname, p.provolatile, p.proisstrict, p.prosecdef, p.proleakproof, p.proconfig,
                  pg_get_function_result(p.oid), pg_get_userbyid(p.proowner), {ACL.format(col="p.proacl")},
                  obj_description(p.oid, 'pg_proc')
             FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace JOIN pg_language l ON l.oid = p.prolang
            WHERE n.nspname = 'yapbet'""",
    ):
        out[f"function.{row[0]}"] = row[1:]
    for row in _rows(
        conn,
        f"""SELECT t.typname, t.typtype, format_type(t.typbasetype, t.typtypmod), t.typnotnull, t.typdefault,
                  pg_get_userbyid(t.typowner), {ACL.format(col="t.typacl")},
                  (SELECT array_agg(pg_get_constraintdef(c.oid) ORDER BY c.conname) FROM pg_constraint c
                    WHERE c.contypid = t.oid),
                  (SELECT array_agg(e.enumlabel ORDER BY e.enumsortorder) FROM pg_enum e WHERE e.enumtypid = t.oid)
             FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace
            WHERE n.nspname = 'yapbet' AND (t.typtype IN ('d', 'e', 'r', 'm')
                  OR (t.typtype = 'c' AND (SELECT relkind FROM pg_class WHERE oid = t.typrelid) = 'c'))""",
    ):
        out[f"type.{row[0]}"] = row[1:]
    out["schema"] = _rows(
        conn,
        f"""SELECT pg_get_userbyid(nspowner), {ACL.format(col="nspacl")}
             FROM pg_namespace WHERE nspname = 'yapbet'""",
    )
    out["default_acl"] = sorted(
        _rows(
            conn,
            f"""SELECT pg_get_userbyid(d.defaclrole), d.defaclobjtype, {ACL.format(col="d.defaclacl")}
                 FROM pg_default_acl d LEFT JOIN pg_namespace n ON n.oid = d.defaclnamespace
                WHERE n.nspname = 'yapbet' OR d.defaclnamespace = 0""",
        )
    )
    out["role_settings"] = sorted(
        _rows(
            conn,
            """SELECT r.rolname, s.setdatabase <> 0, s.setconfig FROM pg_db_role_setting s
                 JOIN pg_roles r ON r.oid = s.setrole
                WHERE r.rolname IN ('yapbet_owner', 'yapbet_app', 'yapbet_gateway', 'yapbet_maintenance',
                                    'yapbet_readonly')
                  AND s.setdatabase IN (0, (SELECT oid FROM pg_database WHERE datname = current_database()))""",
        )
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
    """T-MIG-01 (full): `upgrade head` on an empty database reproduces ddl.sql — every table, column, constraint,
    index, trigger, function, domain and privilege of schema yapbet — except the listed comment difference."""
    cluster.bootstrap(empty_db.name)
    cluster.migrate(empty_db.name)
    with empty_db.admin() as conn:
        diff = _diff(reference, describe(conn))
    assert set(diff) == KNOWN_DIFFERENCES, {k: v for k, v in diff.items() if k not in KNOWN_DIFFERENCES}
    assert diff["table.job.comment"][0] is None
    # ddl.sql: 79 tables + job (M1.1) + account_receipt, grant_email_exclusion (0008) + market_pseudonym,
    # market_draft, market_consent, market_commitment_secret, grant_email_provisional, market_influence_declaration (0009);
    # 0010 and 0011 add no table; 0012 adds deployment_mode_event; 0013 adds market_exclusion
    assert len([r for r in reference["relations"] if r[1] == "r"]) == 90


def test_mig01_upgrade_from_m11_head_keeps_data(cluster: Cluster, empty_db: TestDatabase, reference: Any) -> None:
    """A database at the M1.1 head (0002) with foundation rows upgrades to 0003 and then equals ddl.sql."""
    cluster.bootstrap(empty_db.name)
    cluster.migrate(empty_db.name, "0002")
    with empty_db.owner() as conn:
        conn.execute(
            """INSERT INTO yapbet.job (id, kind, dedupe_key, due_at) VALUES (gen_random_uuid(), 'm11_job', 'k', now());
               INSERT INTO yapbet.worker_heartbeat VALUES ('w1', now(), now());"""
        )
    cluster.migrate(empty_db.name)
    with empty_db.admin() as conn:
        assert migrate.current_revision(conn) == EXPECTED_HEAD
        assert conn.execute("SELECT count(*) FROM yapbet.job").fetchone() == (1,)
        assert conn.execute("SELECT count(*) FROM yapbet.worker_heartbeat").fetchone() == (1,)
        assert set(_diff(reference, describe(conn))) == KNOWN_DIFFERENCES


@pytest.mark.parametrize("target", ["0011", "0010", "0009", "0008", "0007", "0006", "0005", "0004", "0003", "0002"])
def test_mig04_downgrade_restores_the_earlier_schema(cluster: Cluster, empty_db: TestDatabase, target: str) -> None:
    """Downgrading from head to 0004, 0003 (or 0002, the M1.1 head) on an empty database gives exactly the catalog of a
    fresh database migrated to that revision; upgrading again reaches head."""
    with fresh_database(cluster, template=None) as earlier:
        cluster.bootstrap(earlier.name)
        cluster.migrate(earlier.name, target)
        with earlier.admin() as conn:
            expected = describe(conn)
    cluster.bootstrap(empty_db.name)
    cluster.migrate(empty_db.name)
    migrate.downgrade(cluster.target("migrate", "yapbet_migrator", empty_db.name), target)
    with empty_db.admin() as conn:
        assert migrate.current_revision(conn) == target
        assert _diff(expected, describe(conn)) == {}
    cluster.migrate(empty_db.name)
    with empty_db.admin() as conn:
        assert migrate.current_revision(conn) == EXPECTED_HEAD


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


_M15_POSITIONS = """
INSERT INTO yapbet.app_user (id, email, display_name, locale, age_confirmed_at, age_threshold, terms_version,
                             terms_accepted_at) VALUES
  ('00000000-0000-7000-8000-000000000001', 'a@example.test', 'A', 'en', now(), 18, 't1', now()),
  ('00000000-0000-7000-8000-000000000002', 'b@example.test', 'B', 'en', now(), 18, 't1', now());
INSERT INTO yapbet.community (id, name, language, created_by_user_id)
  VALUES ('00000000-0000-7000-8000-0000000000c1', 'Mig', 'en', '00000000-0000-7000-8000-000000000001');
INSERT INTO yapbet.community_policy (community_id, version, min_stake, stake_cap, dispute_window_s, created_by_user_id)
  VALUES ('00000000-0000-7000-8000-0000000000c1', 1, 10000, 25000000, 172800, '00000000-0000-7000-8000-000000000001');
INSERT INTO yapbet.membership (community_id, user_id, role) VALUES
  ('00000000-0000-7000-8000-0000000000c1', '00000000-0000-7000-8000-000000000001', 'OWNER'),
  ('00000000-0000-7000-8000-0000000000c1', '00000000-0000-7000-8000-000000000002', 'MEMBER');
INSERT INTO yapbet.market (id, community_id, policy_version, created_by_user_id, resolver_user_id, visibility,
                           ambiguity_rule, status, close_at, resolve_by, opened_at, last_event_at, created_at)
  VALUES ('00000000-0000-7000-8000-0000000000a1', '00000000-0000-7000-8000-0000000000c1', 1,
          '00000000-0000-7000-8000-000000000001', '00000000-0000-7000-8000-000000000001', 'OPEN', 'INVALID', 'OPEN',
          now() + interval '1 day', now() + interval '2 days', now(), now(), now());
INSERT INTO yapbet.market_position (market_id, user_id, community_id, side, participant_no, first_seq, pmid, created_at)
  VALUES ('00000000-0000-7000-8000-0000000000a1', '00000000-0000-7000-8000-000000000001',
          '00000000-0000-7000-8000-0000000000c1', 'YES', 1, 1, 'pmid-one', now()),
         ('00000000-0000-7000-8000-0000000000a1', '00000000-0000-7000-8000-000000000002',
          '00000000-0000-7000-8000-0000000000c1', 'NO', 2, 2, 'pmid-two', now());
"""


def test_mig_0009_moves_existing_pseudonyms_and_back(cluster: Cluster, empty_db: TestDatabase, reference: Any) -> None:
    """Revision 0009 with data (M1.6 contracts §4): existing positions keep their pmid and get a random six-digit
    label in market_pseudonym, market_position keeps its rows without the pseudonym columns and the schema equals
    ddl.sql; the downgrade moves the pseudonyms back (participant_no = label)."""
    cluster.bootstrap(empty_db.name)
    cluster.migrate(empty_db.name, "0008")
    with empty_db.owner() as conn:
        conn.execute(_M15_POSITIONS)
    cluster.migrate(empty_db.name)
    with empty_db.admin() as conn:
        rows = conn.execute(
            """SELECT p.user_id::text, p.side, p.first_seq, s.label, s.pmid FROM yapbet.market_position p
                 JOIN yapbet.market_pseudonym s USING (market_id, user_id) ORDER BY p.first_seq"""
        ).fetchall()
        assert [(r[1], r[2], r[4]) for r in rows] == [("YES", 1, "pmid-one"), ("NO", 2, "pmid-two")]
        labels = [int(r[3]) for r in rows]
        assert all(100_000 <= n <= 999_999 for n in labels) and len(set(labels)) == 2
        assert set(_diff(reference, describe(conn))) == KNOWN_DIFFERENCES
    migrate.downgrade(cluster.target("migrate", "yapbet_migrator", empty_db.name), "0008")
    with empty_db.admin() as conn:
        back = conn.execute("SELECT participant_no, pmid FROM yapbet.market_position ORDER BY first_seq").fetchall()
        assert [(int(r[0]), r[1]) for r in back] == list(zip(labels, ["pmid-one", "pmid-two"], strict=True))


_M17_STRANDED = """
INSERT INTO yapbet.app_user (id, email, display_name, locale, age_confirmed_at, age_threshold, terms_version,
                             terms_accepted_at) VALUES
  ('00000000-0000-7000-8000-000000000001', 'a@example.test', 'A', 'en', now(), 18, 't1', now()),
  ('00000000-0000-7000-8000-000000000002', 'b@example.test', 'B', 'en', now(), 18, 't1', now());
INSERT INTO yapbet.community (id, name, language, created_by_user_id)
  VALUES ('00000000-0000-7000-8000-0000000000c1', 'Mig', 'en', '00000000-0000-7000-8000-000000000001');
INSERT INTO yapbet.community_policy (community_id, version, min_stake, stake_cap, dispute_window_s, created_by_user_id)
  VALUES ('00000000-0000-7000-8000-0000000000c1', 1, 10000, 25000000, 172800, '00000000-0000-7000-8000-000000000001');
INSERT INTO yapbet.membership (community_id, user_id, role) VALUES
  ('00000000-0000-7000-8000-0000000000c1', '00000000-0000-7000-8000-000000000001', 'OWNER'),
  ('00000000-0000-7000-8000-0000000000c1', '00000000-0000-7000-8000-000000000002', 'MEMBER');
-- the published M1.3 code left a closed challenge without a due time: its escrow was stranded
INSERT INTO yapbet.challenge (id, community_id, policy_version, proposer_user_id, opponent_user_id, claim, yes_means,
                              source_text, proposer_side, a, c, f, a_matched, status, accept_deadline, close_at,
                              accepted_at, last_event_at, next_due_at, created_at)
  VALUES ('00000000-0000-7000-8000-0000000000b1', '00000000-0000-7000-8000-0000000000c1', 1,
          '00000000-0000-7000-8000-000000000001', '00000000-0000-7000-8000-000000000002', 'Claim', 'Means', 'Source',
          'YES', 300000, 200000, 100000, 150000, 'CLOSED', now() - interval '3 days', now() - interval '2 days',
          now() - interval '3 days', now() - interval '2 days', NULL, now() - interval '4 days');
"""


def test_mig_0010_gives_stranded_closed_challenges_their_h9_deadline(
    cluster: Cluster, empty_db: TestDatabase, reference: Any
) -> None:
    """Revision 0010 with data (M1.7 contracts §6, D89): a CLOSED challenge without a due time gets close_at + 14 days
    (the H9 deadline), the new check then refuses any non-terminal challenge without one, review_request can point at
    a challenge, and the downgrade restores the 0009 schema."""
    cluster.bootstrap(empty_db.name)
    cluster.migrate(empty_db.name, "0009")
    with empty_db.owner() as conn:
        conn.execute(_M17_STRANDED)  # type: ignore[arg-type]
    cluster.migrate(empty_db.name)
    with empty_db.admin() as conn:
        due, close = conn.execute(
            "SELECT next_due_at, close_at FROM yapbet.challenge WHERE id = '00000000-0000-7000-8000-0000000000b1'"
        ).fetchone()  # type: ignore[misc]
        assert due == close + timedelta(days=14)
        assert set(_diff(reference, describe(conn))) == KNOWN_DIFFERENCES
        with pytest.raises(psycopg.errors.CheckViolation, match="challenge_next_due_check"):
            conn.execute(
                "UPDATE yapbet.challenge SET next_due_at = NULL WHERE id = '00000000-0000-7000-8000-0000000000b1'"
            )
    migrate.downgrade(cluster.target("migrate", "yapbet_migrator", empty_db.name), "0009")
    with empty_db.admin() as conn:
        assert conn.execute("SELECT count(*) FROM yapbet.challenge WHERE next_due_at IS NOT NULL").fetchone() == (
            1,
        )  # the backfilled due time stays; only the constraint is gone


_M18_STRANDED = (
    _M17_STRANDED.split("-- the published M1.3 code", maxsplit=1)[0]
    + """
-- published M1.3/M1.6 code cleared next_due_at at closure and at the opening of a dispute: stranded escrow
INSERT INTO yapbet.market (id, community_id, policy_version, created_by_user_id, resolver_user_id, reviewer_user_id,
                           visibility, ambiguity_rule, status, close_at, resolve_by, opened_at, last_event_at, created_at,
                           next_due_at) VALUES
  ('00000000-0000-7000-8000-0000000000a1', '00000000-0000-7000-8000-0000000000c1', 1,
   '00000000-0000-7000-8000-000000000001', '00000000-0000-7000-8000-000000000001', '00000000-0000-7000-8000-000000000002',
   'OPEN', 'INVALID', 'CLOSED', now() - interval '9 days', now() - interval '8 days', now() - interval '10 days',
   now() - interval '9 days', now() - interval '10 days', NULL),
  ('00000000-0000-7000-8000-0000000000a2', '00000000-0000-7000-8000-0000000000c1', 1,
   '00000000-0000-7000-8000-000000000001', '00000000-0000-7000-8000-000000000001', '00000000-0000-7000-8000-000000000002',
   'NAMES_HIDDEN', 'INVALID', 'DISPUTED', now() - interval '9 days', now() - interval '8 days', now() - interval '10 days',
   now() - interval '5 days', now() - interval '10 days', NULL),
  ('00000000-0000-7000-8000-0000000000a3', '00000000-0000-7000-8000-0000000000c1', 1,
   '00000000-0000-7000-8000-000000000001', '00000000-0000-7000-8000-000000000001', NULL,
   'OPEN', 'INVALID', 'OPEN', now() + interval '1 day', now() + interval '2 days', now(),
   now(), now(), now() + interval '1 day');
INSERT INTO yapbet.resolution (id, community_id, market_id, proposer_user_id, outcome, t, window_ends_at) VALUES
  ('00000000-0000-7000-8000-0000000000e1', '00000000-0000-7000-8000-0000000000c1',
   '00000000-0000-7000-8000-0000000000a2', '00000000-0000-7000-8000-000000000001', 'YES',
   now() - interval '6 days', now() - interval '5 days');
INSERT INTO yapbet.dispute (id, community_id, resolution_id, market_id, status, opened_at, decider_step, decider_user_id,
                            decider_deadline) VALUES
  ('00000000-0000-7000-8000-0000000000d1', '00000000-0000-7000-8000-0000000000c1',
   '00000000-0000-7000-8000-0000000000e1', '00000000-0000-7000-8000-0000000000a2', 'OPEN', now() - interval '5 days',
   'NAMED_REVIEWER', '00000000-0000-7000-8000-000000000002', now() - interval '2 days');
"""
)


def test_mig_0011_repairs_due_times_only_and_enforces_the_market_time_exit(
    cluster: Cluster, empty_db: TestDatabase, reference: Any
) -> None:
    """Revision 0011 with data (M1.8 contracts §6, D114): a CLOSED market without a due time gets resolve_by + 144 h, a
    DISPUTED one its dispute's decider deadline, a healthy market is untouched; the repair writes no posting, settlement,
    log entry or state (nothing financial is manufactured); the check then refuses a non-terminal market without a due
    time, dispute_vote has its salt, and the downgrade restores the 0010 schema (the repaired due times stay)."""
    cluster.bootstrap(empty_db.name)
    cluster.migrate(empty_db.name, "0010")
    with empty_db.owner() as conn:
        conn.execute(_M18_STRANDED)  # type: ignore[arg-type]
    counts = (
        "SELECT (SELECT count(*) FROM yapbet.posting), (SELECT count(*) FROM yapbet.entry),"
        " (SELECT count(*) FROM yapbet.settlement), (SELECT count(*) FROM yapbet.log_entry),"
        " (SELECT count(*) FROM yapbet.receipt), (SELECT count(*) FROM yapbet.ledger_account),"
        " (SELECT string_agg(id::text || status::text || last_event_at::text, ',' ORDER BY id) FROM yapbet.market),"
        " (SELECT string_agg(id::text || status::text, ',' ORDER BY id) FROM yapbet.dispute)"
    )
    with empty_db.admin() as conn:
        before = conn.execute(counts).fetchone()  # type: ignore[arg-type]
    cluster.migrate(empty_db.name)
    with empty_db.admin() as conn:
        after = conn.execute(counts).fetchone()  # type: ignore[arg-type]
        assert after == before, "the repair changed more than due times"
        due = dict(
            conn.execute(
                "SELECT right(id::text, 2), next_due_at FROM yapbet.market"  # type: ignore[arg-type]
            ).fetchall()
        )
        closed_resolve_by = conn.execute(
            "SELECT resolve_by FROM yapbet.market WHERE id = '00000000-0000-7000-8000-0000000000a1'"  # type: ignore[arg-type]
        ).fetchone()
        decider_deadline = conn.execute(
            "SELECT decider_deadline FROM yapbet.dispute"  # type: ignore[arg-type]
        ).fetchone()
        assert closed_resolve_by is not None and decider_deadline is not None
        assert due["a1"] == closed_resolve_by[0] + timedelta(hours=144)  # M10 deadline
        assert due["a2"] == decider_deadline[0]  # the reviewer's deadline (already past: the engine takes it from here)
        assert due["a3"] is not None  # healthy row unchanged
        assert set(_diff(reference, describe(conn))) == KNOWN_DIFFERENCES
        for market_id in ("a1", "a2", "a3"):
            with pytest.raises(psycopg.errors.CheckViolation, match="market_next_due_check"):
                conn.execute(
                    f"UPDATE yapbet.market SET next_due_at = NULL WHERE right(id::text, 2) = '{market_id}'"  # type: ignore[arg-type]
                )
        conn.execute("SELECT salt FROM yapbet.dispute_vote")  # type: ignore[arg-type]
    migrate.downgrade(cluster.target("migrate", "yapbet_migrator", empty_db.name), "0010")
    with empty_db.admin() as conn:
        assert conn.execute("SELECT count(*) FROM yapbet.market WHERE next_due_at IS NOT NULL").fetchone() == (3,)
        with pytest.raises(psycopg.errors.UndefinedColumn):
            conn.execute("SELECT salt FROM yapbet.dispute_vote")  # type: ignore[arg-type]


# --- revision 0012: the deployment mode (docs/spec/standalone-contract.md §1) -----------------------------------------


def test_mig_0012_an_empty_database_gets_no_mode_and_down_refuses_with_one(
    cluster: Cluster, empty_db: TestDatabase
) -> None:
    """On an empty database 0012 inserts no row (``yapbet-admin init-mode`` does); with a mode row the down script refuses
    (no downgrade below 0012 with data) and leaves the database at 0012."""
    cluster.bootstrap(empty_db.name)
    cluster.migrate(empty_db.name, "0011")
    cluster.migrate(empty_db.name)
    with empty_db.admin() as conn:
        assert conn.execute("SELECT count(*) FROM yapbet.deployment_mode_event").fetchone() == (0,)
    # the same upgrade path from an empty 0011 reproduces ddl.sql (test_mig01) and the down on an empty one works
    migrate.downgrade(cluster.target("migrate", "yapbet_migrator", empty_db.name), "0011")
    with empty_db.admin() as conn:
        assert migrate.current_revision(conn) == "0011"
        assert conn.execute("SELECT to_regclass('yapbet.deployment_mode_event')").fetchone() == (None,)
    cluster.migrate(empty_db.name)
    cluster.init_mode(empty_db.name, "YAPCHAIN_BACKED")
    with pytest.raises(Exception, match="cannot be downgraded"):
        migrate.downgrade(cluster.target("migrate", "yapbet_migrator", empty_db.name), "0011")
    with empty_db.admin() as conn:
        assert migrate.current_revision(conn) == EXPECTED_HEAD


def test_mig_0012_a_populated_backed_database_is_backfilled_and_keeps_every_row(
    db: TestDatabase, cluster: Cluster, reference: Any
) -> None:
    """A BACKED database with a chain identity, a deposit credited to a member, withdrawals-free ledger and a posting
    history is upgraded from 0011: one ``YAPCHAIN_BACKED`` row with provenance ``REVISION_0012_BACKFILL`` appears, every row,
    balance and posting is untouched, the ledger invariants hold and new postings still commit."""
    from tests.support import factories as f  # noqa: PLC0415
    from yapbet.db.pool import open_pool  # noqa: PLC0415
    from yapbet.db.tx import transaction  # noqa: PLC0415
    from yapbet.ledger.invariants import violations  # noqa: PLC0415

    pool = open_pool(db.target("app"), max_size=2, wait=True)
    owner = db.owner()
    try:
        reserve = f.setup_chain(owner)
        with transaction(pool, strict_lock_order=True) as tx:
            alice = f.create_user(tx)
            f.credit_member_deposit(tx, owner, reserve, alice, 50_000_000)
    finally:
        pool.close()
        owner.close()
    snapshot = (
        "SELECT (SELECT count(*) FROM yapbet.posting), (SELECT count(*) FROM yapbet.entry),"
        " (SELECT count(*) FROM yapbet.chain_tx), (SELECT count(*) FROM yapbet.deposit),"
        " (SELECT string_agg(kind::text || ':' || balance::text, ',' ORDER BY kind, id) FROM yapbet.ledger_account),"
        " (SELECT string_agg(id::text || kind::text || idempotency_key, ',' ORDER BY id) FROM yapbet.posting)"
    )
    with db.admin() as conn:
        before = conn.execute(snapshot).fetchone()  # type: ignore[arg-type]
        # step back to a pre-0012 database: a superuser removes the mode row (the owner cannot), then 0012 is rolled back
        conn.execute("ALTER TABLE yapbet.deployment_mode_event DISABLE TRIGGER USER")
        conn.execute("DELETE FROM yapbet.deployment_mode_event")
        conn.execute("ALTER TABLE yapbet.deployment_mode_event ENABLE TRIGGER USER")
    target = cluster.target("migrate", "yapbet_migrator", db.name)
    migrate.downgrade(target, "0011")
    with db.admin() as conn:
        assert migrate.current_revision(conn) == "0011"
        assert conn.execute(snapshot).fetchone() == before  # the downgrade kept the data  # type: ignore[arg-type]
    cluster.migrate(db.name)
    with db.admin() as conn:
        assert migrate.current_revision(conn) == EXPECTED_HEAD
        assert conn.execute(snapshot).fetchone() == before  # type: ignore[arg-type]
        row = conn.execute(
            "SELECT seq, kind, mode, issuance_cap, provenance, provenance_detail FROM yapbet.deployment_mode_event"
        ).fetchone()
        assert row is not None and row[:5] == (1, "INIT", "YAPCHAIN_BACKED", None, "REVISION_0012_BACKFILL")
        assert row[5] == {"chain_network_rows": 1, "chain_reserve_entries": 1, "postings": 1}
        # the upgraded schema is ddl.sql (the test database replaces yb_now() by the test clock)
        assert set(_diff(reference, describe(conn))) == KNOWN_DIFFERENCES | {"function.yb_now()"}
    with db.app() as conn, conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        assert violations(conn) == {}
    # the sealed function still accepts a BACKED posting: one more deposit credit commits
    owner = db.owner()
    pool = open_pool(db.target("app"), max_size=2, wait=True)
    try:
        with transaction(pool, strict_lock_order=True) as tx:
            bob = f.create_user(tx)
            f.credit_member_deposit(tx, owner, reserve, bob, 5_000_000)
    finally:
        pool.close()
        owner.close()
    with db.admin() as conn:
        assert conn.execute("SELECT count(*) FROM yapbet.posting").fetchone() == (2,)
