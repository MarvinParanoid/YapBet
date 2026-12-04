"""PostgreSQL test databases for the gateway (M1.2 contract §11), migrated by the backend's own migration runner.

The gateway never imports the application. The schema therefore comes from the **backend's ``yapbet-migrate`` CLI,
run as a subprocess** against the test database — the production path (bootstrap creates the cluster roles, the
login roles and the schema; ``upgrade`` applies the revisions as ``yapbet_owner``). Applying ddl.sql directly was
rejected: it creates no login roles and would test the reference, not the migrations the gateway will meet.

``yapbet-migrate`` is found in this order: ``YAPBET_MIGRATE_BIN`` (a command line), ``backend/.venv/bin/
yapbet-migrate`` (after ``cd backend && uv sync --locked``), ``uv run --locked --project backend yapbet-migrate``.

The migrated template also gets the **test clock** (M1.3 integration contracts §10): ``test_clock`` and the
replacement ``yb_now() = clock_timestamp() + offset``, installed as the owner role from the SAME SQL file the backend
test harness uses (``backend/tests/support/test_clock.sql``; the gateway reads the file, it imports no backend code).
Time moves only through :meth:`GatewayTestDb.set_clock_offset`; no test updates a timestamp column directly.

Environment: ``YAPBET_TEST_PG_URL`` = a superuser URL of a scratch PostgreSQL 18 (``backend/scripts/pg-test.sh``).
Without it the database tests are skipped, unless ``YAPBET_TEST_REQUIRE_PG=1`` (CI), which makes them fail. The
login-role passwords are cluster-wide and reset per session: do not run the backend and gateway database suites
against one cluster at the same time.
"""

from __future__ import annotations

import os
import secrets
import shlex
import shutil
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import psycopg
from psycopg import sql

from yapbet_gateway.db import DatabaseConfig

REPO = Path(__file__).resolve().parents[2]
BACKEND = REPO / "backend"
TEST_CLOCK_SQL_FILE = BACKEND / "tests" / "support" / "test_clock.sql"
LOGIN_ROLES = (
    "yapbet_migrator",
    "yapbet_app_login",
    "yapbet_maintenance_login",
    "yapbet_gateway_login",
    "yapbet_readonly_login",
)


def migrate_command() -> list[str]:
    explicit = os.environ.get("YAPBET_MIGRATE_BIN", "").strip()
    if explicit:
        return shlex.split(explicit)
    venv = BACKEND / ".venv" / "bin" / "yapbet-migrate"
    if venv.exists():
        return [str(venv)]
    uv = shutil.which("uv")
    if uv is None:
        raise RuntimeError("yapbet-migrate not found: run `cd backend && uv sync --locked` or set YAPBET_MIGRATE_BIN")
    return [uv, "run", "--locked", "--project", str(BACKEND), "yapbet-migrate"]


def _url(admin_url: str, dbname: str, user: str | None = None) -> str:
    parts = urlsplit(admin_url)
    host, port = parts.hostname or "127.0.0.1", parts.port or 5432
    login = user if user is not None else (parts.username or "postgres")
    return urlunsplit((parts.scheme, f"{login}@{host}:{port}", f"/{dbname}", "", ""))


@dataclass
class PgCluster:
    admin_url: str
    secrets_dir: Path
    passwords: dict[str, str] = field(default_factory=dict)

    def admin(self, dbname: str = "postgres") -> psycopg.Connection[Any]:
        parts = urlsplit(self.admin_url)
        url = urlunsplit((parts.scheme, parts.netloc, f"/{dbname}", "", ""))
        return psycopg.connect(url, autocommit=True)

    def password_file(self, login: str) -> Path:
        return self.secrets_dir / f"{login}.password"

    def _run(self, env: dict[str, str], *args: str) -> None:
        result = subprocess.run(
            [*migrate_command(), *args], env=env, capture_output=True, text=True, check=False, timeout=180
        )
        if result.returncode != 0:
            raise RuntimeError(f"yapbet-migrate {' '.join(args)} failed:\n{result.stdout}\n{result.stderr}")

    def migrate(self, dbname: str) -> None:
        """``yapbet-migrate bootstrap`` (administrator) then ``upgrade`` (owner) on ``dbname``."""
        base = {k: v for k, v in os.environ.items() if not k.startswith("YAPBET_") and k != "VIRTUAL_ENV"}
        base["YAPBET_ENVIRONMENT"] = "test"
        admin_pw = self.secrets_dir / "admin.password"
        admin_pw.write_text((urlsplit(self.admin_url).password or "") + "\n", encoding="utf-8")
        admin_pw.chmod(0o600)
        self._run(
            {
                **base,
                "YAPBET_BOOTSTRAP_DATABASE_URL": _url(self.admin_url, dbname),
                "YAPBET_BOOTSTRAP_DATABASE_PASSWORD_FILE": str(admin_pw),
                "YAPBET_BOOTSTRAP_SECRETS_DIR": str(self.secrets_dir),
            },
            "bootstrap",
        )
        self._run(
            {
                **base,
                "YAPBET_MIGRATE_DATABASE_URL": _url(self.admin_url, dbname, "yapbet_migrator"),
                "YAPBET_MIGRATE_DATABASE_PASSWORD_FILE": str(self.password_file("yapbet_migrator")),
            },
            "upgrade",
        )

    def install_test_clock(self, dbname: str) -> None:
        """The backend's test clock (test databases only), installed as the owner role ``yapbet_migrator``."""
        url = _url(self.admin_url, dbname, "yapbet_migrator")
        with psycopg.connect(url, password=self.passwords["yapbet_migrator"], autocommit=True) as owner:
            owner.execute(TEST_CLOCK_SQL_FILE.read_text(encoding="utf-8"))

    def init_mode(self, dbname: str) -> None:
        """Stamp the database YAPCHAIN_BACKED as the owner (docs/spec/standalone-contract.md §1): revision 0012 refuses
        every posting and every chain identity without a mode row. The gateway only ever runs in a BACKED deployment."""
        url = _url(self.admin_url, dbname, "yapbet_migrator")
        with psycopg.connect(url, password=self.passwords["yapbet_migrator"], autocommit=True) as owner:
            owner.execute(
                """INSERT INTO yapbet.deployment_mode_event (seq, kind, mode, operator_id, economy_id, issuance_cap,
                          provenance, provenance_detail)
                   VALUES (1, 'INIT', 'YAPCHAIN_BACKED', 'yapbet-gateway-test', gen_random_uuid(), NULL, 'ADMIN_INIT',
                           '{"fixture": true}')"""
            )

    def create_database(self, name: str, template: str | None = None) -> None:
        with self.admin() as conn:
            if template is None:
                conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
            else:
                conn.execute(
                    sql.SQL("CREATE DATABASE {} TEMPLATE {}").format(sql.Identifier(name), sql.Identifier(template))
                )

    def drop_database(self, name: str) -> None:
        with self.admin() as conn:
            conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


def make_cluster(admin_url: str, secrets_dir: Path) -> PgCluster:
    secrets_dir.mkdir(parents=True, exist_ok=True)
    secrets_dir.chmod(0o700)
    passwords = {login: "pw-" + secrets.token_hex(16) for login in LOGIN_ROLES}
    for login, value in passwords.items():
        path = secrets_dir / f"{login}.password"
        path.write_text(value + "\n", encoding="utf-8")
        path.chmod(0o600)
    return PgCluster(admin_url=admin_url, secrets_dir=secrets_dir, passwords=passwords)


@dataclass
class GatewayTestDb:
    """One migrated test database; connections per login role."""

    __test__ = False

    cluster: PgCluster
    name: str

    def gateway_config(self) -> DatabaseConfig:
        return DatabaseConfig(
            url=_url(self.cluster.admin_url, self.name, "yapbet_gateway_login"),
            password_file=self.cluster.password_file("yapbet_gateway_login"),
        )

    def connect(self, login: str, *, autocommit: bool = True) -> psycopg.Connection[Any]:
        """A connection as a login role (``yapbet_app_login``, ``yapbet_migrator`` = owner, …)."""
        return psycopg.connect(
            _url(self.cluster.admin_url, self.name, login),
            password=self.cluster.passwords[login],
            autocommit=autocommit,
        )

    def admin(self) -> psycopg.Connection[Any]:
        return self.cluster.admin(self.name)

    def clock_offset(self) -> float:
        with self.connect("yapbet_migrator") as owner:
            row = owner.execute('SELECT extract(epoch FROM "offset") FROM yapbet.test_clock WHERE id = 1').fetchone()
        assert row is not None
        return float(row[0])

    def set_clock_offset(self, seconds: float) -> None:
        """Move ``yb_now()`` of every process on this database to ``clock_timestamp() + seconds`` (owner role).
        Offsets only grow within a test (M1.3 integration contracts §10)."""
        current = self.clock_offset()
        if seconds < current:
            raise ValueError(f"the test clock only moves forward: offset {seconds} s < current {current} s")
        with self.connect("yapbet_migrator") as owner:
            owner.execute('UPDATE yapbet.test_clock SET "offset" = make_interval(secs => %s) WHERE id = 1', (seconds,))

    def advance_clock(self, seconds: float) -> float:
        """Advance the test clock by ``seconds`` (> 0); returns the new offset."""
        if seconds <= 0:
            raise ValueError("advance by a positive number of seconds")
        offset = self.clock_offset() + seconds
        self.set_clock_offset(offset)
        return offset


@contextmanager
def fresh_database(cluster: PgCluster, template: str) -> Iterator[GatewayTestDb]:
    name = f"yb_gw_{secrets.token_hex(6)}"
    cluster.create_database(name, template)
    try:
        yield GatewayTestDb(cluster, name)
    finally:
        cluster.drop_database(name)
