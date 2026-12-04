"""Test databases on a real PostgreSQL 18 cluster (``YAPBET_TEST_PG_URL``, a superuser URL).

A session creates the cluster roles once (``yapbet-migrate bootstrap`` code path, random login passwords written to
0600 files), migrates one *template* database to head and installs the test-only objects in it as the owner:

* ``test_clock`` + the replacement ``yb_now() = clock_timestamp() + test_clock.offset`` (test-strategy.md §2.1);
* ``test_effect``, the table written by the test-only endpoint and job kinds.

Tests that need isolation get a fresh database cloned from the template (``CREATE DATABASE … TEMPLATE``).
"""

from __future__ import annotations

import os
import secrets
import socket
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import psycopg
from psycopg import sql

from yapbet.config import DatabaseTarget
from yapbet.db import migrate
from yapbet.db.bootstrap import LOGIN_ROLES, bootstrap
from yapbet.db.deployment import Mode
from yapbet.evidence.log_signing import LogSigner, generate_key_file, load_signer, register_public_key
from yapbet.ledger import mode_init

# test_clock + the replacement yb_now(); shared with the gateway test harness (gateway/tests/pgharness.py)
TEST_CLOCK_SQL = Path(__file__).with_name("test_clock.sql").read_text(encoding="utf-8")

TEST_EFFECT_SQL = """
SET search_path = yapbet;
CREATE TABLE test_effect (
  id          uuid PRIMARY KEY,
  source      text NOT NULL,
  label       text NOT NULL,
  principal   uuid NOT NULL,
  created_at  timestamptz NOT NULL
);
REVOKE ALL ON test_effect FROM PUBLIC;
GRANT SELECT, INSERT ON test_effect TO yapbet_app;
GRANT SELECT ON test_effect TO yapbet_readonly;
"""


# The issuance cap of the STANDALONE test databases: 10 000 units (the D35 scale), in yip.
STANDALONE_TEST_CAP = 10_000 * 1_000_000


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _with_db(url: str, dbname: str, user: str | None = None, password: str | None = None) -> str:
    parts = urlsplit(url)
    host = parts.hostname or "127.0.0.1"
    port = parts.port or 5432
    if user is None:
        netloc = parts.netloc.rsplit("@", 1)[0] + "@" + f"{host}:{port}"
    else:
        netloc = f"{user}{':' + password if password else ''}@{host}:{port}"
    return urlunsplit((parts.scheme, netloc, f"/{dbname}", "", ""))


@dataclass
class Cluster:
    admin_url: str
    secrets_dir: Path
    passwords: dict[str, str] = field(default_factory=dict)

    def admin(self, dbname: str = "postgres") -> psycopg.Connection[Any]:
        return psycopg.connect(_with_db(self.admin_url, dbname), autocommit=True)

    def url(self, login: str, dbname: str) -> str:
        """libpq URL for a login role without the password (the password lives in a file)."""
        return _with_db(self.admin_url, dbname, user=login)

    def password_file(self, login: str) -> Path:
        return self.secrets_dir / f"{login}.password"

    def target(self, name: str, login: str, dbname: str) -> DatabaseTarget:
        return DatabaseTarget(
            name=name,
            url=self.url(login, dbname),
            password=self.passwords[login],
            password_file=self.password_file(login),
        )

    def connect(self, login: str, dbname: str, **kwargs: Any) -> psycopg.Connection[Any]:
        return psycopg.connect(_with_db(self.admin_url, dbname, user=login, password=self.passwords[login]), **kwargs)

    def create_database(self, dbname: str, *, template: str | None = None) -> None:
        with self.admin() as conn:
            if template is None:
                conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(dbname)))
            else:
                conn.execute(
                    sql.SQL("CREATE DATABASE {} TEMPLATE {}").format(sql.Identifier(dbname), sql.Identifier(template))
                )

    def bootstrap(self, dbname: str) -> None:
        with self.admin(dbname) as conn:
            bootstrap(conn, passwords=self.passwords)

    def drop_database(self, dbname: str) -> None:
        with self.admin() as conn:
            conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(dbname)))

    def migrate(self, dbname: str, revision: str = "head") -> None:
        migrate.upgrade(self.target("migrate", "yapbet_migrator", dbname), revision)

    def init_mode(self, dbname: str, mode: str = "YAPCHAIN_BACKED", *, cap: int | None = None) -> None:
        """Initialise the deployment mode as the owner (the fixture of every test database; revision 0012 fails closed
        without a mode record).

        A BACKED test database is stamped ``ADMIN_INIT`` on its empty ledger and its singleton accounts are created by
        the tests themselves (factories), as before. A STANDALONE one goes through the real ``init-mode`` code
        (``ledger.mode_init``): the mode row and the five singleton accounts including ``ISSUANCE``."""
        if (mode == "STANDALONE") != (cap is not None):
            raise ValueError("a STANDALONE mode needs an issuance cap and BACKED must not have one")
        with self.connect("yapbet_migrator", dbname, autocommit=True) as conn:
            conn.execute("SET search_path = yapbet")
            if mode == "STANDALONE":
                mode_init.init_mode(conn, mode=Mode.STANDALONE, operator_id="yapbet-test", issuance_cap=cap,
                                    tool_version="test")  # fmt: skip
                return
            conn.execute(
                """INSERT INTO deployment_mode_event (seq, kind, mode, operator_id, economy_id, issuance_cap, provenance,
                          provenance_detail)
                   VALUES (1, 'INIT', %s, 'yapbet-test', gen_random_uuid(), NULL, 'ADMIN_INIT', '{"fixture": true}')""",
                (mode,),
            )

    @property
    def session_key_file(self) -> Path:
        return self.secrets_dir / "k_session.hex"

    @property
    def member_id_key_file(self) -> Path:
        return self.secrets_dir / "k_member.hex"

    @property
    def log_signing_key_file(self) -> Path:
        return self.secrets_dir / "log-signing.key"

    @property
    def deposit_code_key_file(self) -> Path:
        """M1.5: ``k_deposit`` (SEC-DC2), version 1, generated per test session."""
        return self.secrets_dir / "k_deposit.keys"

    def log_signer(self) -> LogSigner:
        return load_signer(self.log_signing_key_file, strict=True)

    def install_test_objects(self, dbname: str) -> None:
        with self.connect("yapbet_migrator", dbname, autocommit=True) as conn:
            conn.execute(TEST_CLOCK_SQL)
            conn.execute(TEST_EFFECT_SQL)
            conn.execute("SET search_path = yapbet")
            register_public_key(conn, self.log_signer())  # the session's test key (M1.3 contracts §5)


def make_cluster(admin_url: str, secrets_dir: Path) -> Cluster:
    secrets_dir.mkdir(parents=True, exist_ok=True)
    secrets_dir.chmod(0o700)
    passwords = {login: "pw-" + secrets.token_hex(16) for login in LOGIN_ROLES}
    for login, value in passwords.items():
        path = secrets_dir / f"{login}.password"
        path.write_text(value + "\n", encoding="utf-8")
        path.chmod(0o600)
    # M1.3 application secrets, generated at test time (never in the repository): k_session, k_member and the
    # application log-signing key (an Ed25519 key for YapBet records, not a YapChain key)
    for name in ("k_session.hex", "k_member.hex"):
        path = secrets_dir / name
        path.write_text(secrets.token_hex(32) + "\n", encoding="utf-8")
        path.chmod(0o600)
    generate_key_file(secrets_dir / "log-signing.key")
    # M1.5: k_deposit (SEC-DC2) in the versioned file format of yapbet.config
    deposit = secrets_dir / "k_deposit.keys"
    deposit.write_text(f"v1:{secrets.token_hex(32)}\n", encoding="utf-8")
    deposit.chmod(0o600)
    return Cluster(admin_url=admin_url, secrets_dir=secrets_dir, passwords=passwords)


@dataclass
class TestDatabase:
    __test__ = False

    cluster: Cluster
    name: str

    def target(self, role: str) -> DatabaseTarget:
        login = {
            "app": "yapbet_app_login",
            "maintenance": "yapbet_maintenance_login",
            "migrate": "yapbet_migrator",
        }[role]
        return self.cluster.target(role, login, self.name)

    def connect(self, login: str, **kwargs: Any) -> psycopg.Connection[Any]:
        return self.cluster.connect(login, self.name, **kwargs)

    def owner(self) -> psycopg.Connection[Any]:
        return self.connect("yapbet_migrator", autocommit=True)

    def app(self) -> psycopg.Connection[Any]:
        return self.connect("yapbet_app_login", autocommit=True)

    def admin(self) -> psycopg.Connection[Any]:
        return self.cluster.admin(self.name)

    def set_clock_offset(self, seconds: float) -> None:
        with self.owner() as conn:
            conn.execute('UPDATE yapbet.test_clock SET "offset" = make_interval(secs => %s)', (seconds,))

    def env(self, *, standalone: bool = False, **overrides: str) -> dict[str, str]:
        """Process environment for a subprocess (API, worker, migrate) against this database.

        ``standalone``: the environment of a STANDALONE deployment (``YAPBET_DEPLOYMENT_MODE=STANDALONE`` and no chain
        variable: the deposit-code key is not set)."""
        env = {k: v for k, v in os.environ.items() if not k.startswith("YAPBET_")}
        env.update(
            {
                "YAPBET_ENVIRONMENT": "test",
                "YAPBET_LOG_LEVEL": "INFO",
                "YAPBET_APP_DATABASE_URL": self.cluster.url("yapbet_app_login", self.name),
                "YAPBET_APP_DATABASE_PASSWORD_FILE": str(self.cluster.password_file("yapbet_app_login")),
                "YAPBET_MAINTENANCE_DATABASE_URL": self.cluster.url("yapbet_maintenance_login", self.name),
                "YAPBET_MAINTENANCE_DATABASE_PASSWORD_FILE": str(
                    self.cluster.password_file("yapbet_maintenance_login")
                ),
                "YAPBET_MIGRATE_DATABASE_URL": self.cluster.url("yapbet_migrator", self.name),
                "YAPBET_MIGRATE_DATABASE_PASSWORD_FILE": str(self.cluster.password_file("yapbet_migrator")),
                "YAPBET_SESSION_KEY_FILE": str(self.cluster.session_key_file),
                "YAPBET_MEMBER_ID_KEY_FILE": str(self.cluster.member_id_key_file),
                "YAPBET_LOG_SIGNING_KEY_FILE": str(self.cluster.log_signing_key_file),
                "YAPBET_DEPOSIT_CODE_KEY_FILE": str(self.cluster.deposit_code_key_file),
                "YAPBET_TERMS_VERSION": "2026-12",
                "YAPBET_MIN_AGE": "18",
                "YAPBET_OPERATOR_ID": "yapbet-test",
                "YAPBET_APP_ORIGIN": "https://yapbet.test",
            }
        )
        if standalone:
            env.pop("YAPBET_DEPOSIT_CODE_KEY_FILE", None)
            env["YAPBET_DEPLOYMENT_MODE"] = "STANDALONE"
        env.update(overrides)
        return env


def unique_name(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(6)}"


@contextmanager
def fresh_database(cluster: Cluster, *, template: str | None) -> Iterator[TestDatabase]:
    name = unique_name("yb_test")
    cluster.create_database(name, template=template)
    try:
        yield TestDatabase(cluster, name)
    finally:
        cluster.drop_database(name)
