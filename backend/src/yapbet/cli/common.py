"""Shared start-up for the console scripts: configuration, logging, failpoints, refusal to start."""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime

import psycopg

from yapbet import failpoints
from yapbet.config import (
    ConfigError,
    Settings,
    load_settings,
    require,
    require_app_secrets,
    require_mode_environment,
)
from yapbet.db import deployment
from yapbet.logging import configure_logging, redact


def refuse(service: str, message: str) -> int:
    line = {
        "ts": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
        "level": "critical",
        "service": service,
        "event": "startup.refused",
        "message": redact(message),
    }
    sys.stderr.write(json.dumps(line) + "\n")
    return 2


def start(
    service: str, *databases: str, production_databases: tuple[str, ...] = (), app_secrets: bool = False
) -> Settings:
    """Load and validate configuration; raises ConfigError (the caller exits with status 2)."""
    settings = load_settings()
    require_mode_environment(settings)  # STANDALONE: no chain variable may be set (docs/spec/standalone-contract.md §4)
    require(settings, *databases)
    if settings.is_production:
        require(settings, *production_databases)
    if app_secrets:
        require_app_secrets(settings)  # M1.3: API and worker (contracts §5, §6)
    configure_logging(service, settings.service_version, settings.log_level)
    failpoints.configure(settings.failpoints, enabled=settings.is_test)
    return settings


def assert_deployment_mode(
    settings: Settings, *, databases: tuple[str, ...] = ("app", "migrate", "maintenance")
) -> deployment.ModeRecord | None:
    """The stored mode, checked against the asserted one (``YAPBET_DEPLOYMENT_MODE``): configuration asserts, never
    selects. A missing mode row or a mismatch stops the process (``ConfigError``); a database that cannot be reached or
    is not migrated yet returns ``None`` (the process still starts and ``/readyz`` reports the database and the
    migrations as before; every posting and every gated operation fails closed without a mode anyway)."""
    target = next((getattr(settings, f"{d}_db") for d in databases if getattr(settings, f"{d}_db") is not None), None)
    if target is None:
        raise ConfigError("missing configuration: no database to read the deployment mode from")
    try:
        with psycopg.connect(target.conninfo(connect_timeout="5"), autocommit=True) as conn:
            conn.execute("SET search_path = yapbet")
            record = deployment.read(conn)
    except psycopg.OperationalError, psycopg.errors.UndefinedTable:
        return None
    except psycopg.Error as exc:
        raise ConfigError(f"the deployment mode cannot be read ({type(exc).__name__})") from None
    if record is None:
        raise ConfigError("no deployment mode is recorded in the database: run `yapbet-admin init-mode`")
    if settings.deployment_mode is not None and settings.deployment_mode != record.mode.value:
        raise ConfigError(
            f"YAPBET_DEPLOYMENT_MODE={settings.deployment_mode} but the database records {record.mode.value}"
        )
    if record.mode is deployment.Mode.STANDALONE and settings.chain_env_set:
        raise ConfigError("a STANDALONE deployment has no chain: unset " + ", ".join(settings.chain_env_set))
    return record


__all__ = ["ConfigError", "assert_deployment_mode", "refuse", "start"]
