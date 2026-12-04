"""``yapbet-migrate``: database bootstrap and Alembic migrations.

yapbet-migrate bootstrap [--mode M]  roles, login roles and schema (YAPBET_BOOTSTRAP_DATABASE_URL, an administrator;
                           --mode STANDALONE: no gateway login role);
                           login-role passwords from YAPBET_BOOTSTRAP_SECRETS_DIR/<login role>.password
yapbet-migrate upgrade [revision]    (default) apply migrations as yapbet_owner (YAPBET_MIGRATE_DATABASE_URL)
yapbet-migrate downgrade <revision>  development aid; refused in production
yapbet-migrate current     print the database revision
yapbet-migrate check       exit 0 iff the database is at the head this build expects
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

import psycopg

from yapbet.cli.common import ConfigError, refuse, start
from yapbet.config import check_secret_file
from yapbet.db import migrate
from yapbet.db.bootstrap import bootstrap, read_password_dir
from yapbet.db.schema_version import EXPECTED_HEAD
from yapbet.logging import log_event, register_secret

logger = logging.getLogger("yapbet.migrate")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="yapbet-migrate")
    sub = parser.add_subparsers(dest="command")
    boot = sub.add_parser("bootstrap")
    boot.add_argument(
        "--mode",
        choices=["STANDALONE", "YAPCHAIN_BACKED"],
        help="default: YAPBET_DEPLOYMENT_MODE; STANDALONE creates no gateway login role",
    )
    up = sub.add_parser("upgrade")
    up.add_argument("revision", nargs="?", default="head")
    down = sub.add_parser("downgrade")
    down.add_argument("revision")
    sub.add_parser("current")
    sub.add_parser("check")
    args = parser.parse_args(argv)
    command = args.command or "upgrade"

    try:
        settings = start("migrate", "bootstrap" if command == "bootstrap" else "migrate")
    except ConfigError as exc:
        return refuse("migrate", str(exc))

    if command == "bootstrap":
        assert settings.bootstrap_db is not None
        secrets_dir = os.environ.get("YAPBET_BOOTSTRAP_SECRETS_DIR", "").strip()
        passwords: dict[str, str] = {}
        if secrets_dir:
            directory = Path(secrets_dir)
            if settings.is_production:
                for path in directory.glob("*.password"):
                    try:
                        check_secret_file(path)
                    except ConfigError as exc:
                        return refuse("migrate", str(exc))
            passwords = read_password_dir(directory)
            for value in passwords.values():
                register_secret(value)
        with psycopg.connect(settings.bootstrap_db.conninfo(connect_timeout="5"), autocommit=True) as conn:
            bootstrap(conn, passwords=passwords, mode=args.mode or settings.deployment_mode)
        log_event(logger, logging.INFO, "migrate.bootstrapped", count=len(passwords))
        return 0

    target = settings.migrate_db
    assert target is not None
    if command == "upgrade":
        migrate.upgrade(target, args.revision)
    elif command == "downgrade":
        if settings.is_production:
            return refuse("migrate", "downgrade is not allowed in production (database-design.md §10)")
        migrate.downgrade(target, args.revision)
    with psycopg.connect(target.conninfo(connect_timeout="5")) as conn:
        revision = migrate.current_revision(conn)
    log_event(logger, logging.INFO, "migrate.revision", revision=revision)
    if command == "check":
        return 0 if revision == EXPECTED_HEAD else 1
    if command == "current":
        sys.stdout.write(f"{revision}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
