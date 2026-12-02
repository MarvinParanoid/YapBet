"""Alembic runner: hand-written SQL revisions in ``backend/migrations`` applied as ``yapbet_owner``."""

from __future__ import annotations

import os
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory

from yapbet.config import DatabaseTarget
from yapbet.db.schema_version import current_revision

__all__ = ["current_revision", "downgrade", "head_revision", "upgrade"]


def migrations_dir() -> Path:
    override = os.environ.get("YAPBET_MIGRATIONS_DIR")
    if override:
        return Path(override)
    # src/yapbet/db/migrate.py -> backend/migrations
    return Path(__file__).resolve().parents[3] / "migrations"


def alembic_config(target: DatabaseTarget) -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(migrations_dir()))
    # Read by migrations/env.py; never written to a file or logged.
    cfg.attributes["yapbet_target"] = target
    return cfg


def head_revision() -> str:
    cfg = Config()
    cfg.set_main_option("script_location", str(migrations_dir()))
    head = ScriptDirectory.from_config(cfg).get_current_head()
    if head is None:
        raise RuntimeError("no migrations found")
    return head


def upgrade(target: DatabaseTarget, revision: str = "head") -> None:
    command.upgrade(alembic_config(target), revision)


def downgrade(target: DatabaseTarget, revision: str) -> None:
    command.downgrade(alembic_config(target), revision)
