"""Shared start-up for the console scripts: configuration, logging, failpoints, refusal to start."""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime

from yapbet import failpoints
from yapbet.config import ConfigError, Settings, load_settings, require, require_app_secrets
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
    require(settings, *databases)
    if settings.is_production:
        require(settings, *production_databases)
    if app_secrets:
        require_app_secrets(settings)  # M1.3: API and worker (contracts §5, §6)
    configure_logging(service, settings.service_version, settings.log_level)
    failpoints.configure(settings.failpoints, enabled=settings.is_test)
    return settings


__all__ = ["ConfigError", "refuse", "start"]
