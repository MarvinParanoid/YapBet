"""Process configuration from the environment.

Secrets (database passwords) are read from files named by ``*_PASSWORD_FILE`` variables, never from plain
environment values or URLs in production (SEC-K1). Every secret value read is registered with the logging
redactor (``yapbet.logging.register_secret``) so it can never appear in a log line, even by accident.

Variables (all prefixed ``YAPBET_``):

=============================  ==========================================================================
``ENVIRONMENT``                ``production`` (default, fail-safe), ``development`` or ``test``
``LOG_LEVEL``                  ``DEBUG`` … ``ERROR`` (default ``INFO``)
``SERVICE_VERSION``            commit or release id written into every log line (default ``dev``)
``APP_DATABASE_URL``           libpq URL of the application login role (member of ``yapbet_app``)
``MAINTENANCE_DATABASE_URL``   libpq URL of the maintenance login role (worker retention jobs)
``MIGRATE_DATABASE_URL``       libpq URL of the migration login role (member of ``yapbet_owner``)
``BOOTSTRAP_DATABASE_URL``     libpq URL of an administrator (creates roles and the schema once)
``<X>_DATABASE_PASSWORD_FILE`` password file for the URL above (required in production)
``API_HOST`` / ``API_PORT``    bind address of ``yapbet-api`` (default ``127.0.0.1:8000``)
``DB_POOL_MAX``                connections per pool (default 10)
``WORKER_ID``                  heartbeat id (default ``<hostname>-<pid>``)
``WORKER_POLL_SECONDS``        due-job scan interval (default 30)
``WORKER_HEARTBEAT_SECONDS``   heartbeat interval (default 30)
``JOB_LEASE_SECONDS``          job lease (default 300)
``OUTBOX_LEASE_SECONDS``       outbox claim lease (default 300, database-design.md §8.5)
``JOB_BACKOFF_BASE_SECONDS``   first retry delay of a failed job (default 30, doubled per attempt, ≤ 1 h)
``JOB_MAX_ATTEMPTS``           failures before a job is quarantined (default 8, database-design.md §8.3)
``OUTBOX_POLL_SECONDS``        outbox poll interval (default 1)
``OUTBOX_SINK``                ``log`` or ``file`` (development sinks; no email provider in M1.1)
``OUTBOX_SINK_DIR``            directory of the ``file`` sink
``RETENTION_INTERVAL_SECONDS`` idempotency purge interval (default 3600)
``FAILPOINTS``                 test mode only: ``name=action,…`` (see ``yapbet.failpoints``)
``CHAIN_POLL_SECONDS``         worker: deposit ingestion and withdrawal steps interval (default 5)
``INVARIANT_INTERVAL_SECONDS`` worker: ``invariant_check`` interval (default 3600; also once at start)
``WITHDRAWAL_AUTO_APPROVE``    worker approves due withdrawals (``true`` default; ``false``: staff only)
``FUNDING_ADDRESSES``          comma-separated operator funding addresses (the testnet faucet; accounting §4.4)
``GRANT_FUNDING_MEMO``         memo text of a grant-budget funding transfer from a funding address
``FEE_FLOAT_FUNDING_MEMO``     memo text of an operator fee-float funding transfer
``EQUITY_FUNDING_MEMO``        memo text of an operator equity funding transfer
``APP_ORIGIN``                 M1.3: the web app origin for the Origin check (SEC-CS2)
``OPERATOR_ID``                M1.3: the deployment's ``operator_id`` (canonical formats §3.3)
``SESSION_KEY_FILE``           M1.3: ``k_session`` (64 hex digits; session, CSRF and login-code HMACs, SEC-SE1/L5);
                               unset outside production: a random per-process key
``MEMBER_ID_KEY_FILE``         M1.3: ``k_member`` (64 hex digits; ``cmid``/``pmid``, canonical formats §3.2); unset
                               outside production = community features unavailable
``LOG_SIGNING_KEY_FILE``       M1.3: the application log-signing Ed25519 key (``yapbet.evidence.log_signing`` file
                               format); **not** a YapChain key; unset outside production = no signing.
                               The M1.3 values are required in production by ``require_app_secrets`` (API, worker)
=============================  ==========================================================================
"""

from __future__ import annotations

import os
import re
import secrets
import socket
import stat
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from yapbet.logging import register_secret


class ConfigError(Exception):
    """Configuration is missing or unsafe; the process must not start."""


class Environment(StrEnum):
    PRODUCTION = "production"
    DEVELOPMENT = "development"
    TEST = "test"


@dataclass(frozen=True)
class DatabaseTarget:
    """A libpq URL without a password plus the password read from its file (never logged)."""

    name: str
    url: str
    password: str | None = field(default=None, repr=False)
    password_file: Path | None = None

    def conninfo(self, **extra: str) -> str:
        from psycopg.conninfo import make_conninfo  # noqa: PLC0415 - keep config import-light

        kwargs: dict[str, str] = dict(extra)
        if self.password is not None:
            kwargs["password"] = self.password
        return make_conninfo(self.url, **kwargs)


@dataclass(frozen=True)
class Settings:
    environment: Environment
    log_level: str
    service_version: str
    app_db: DatabaseTarget | None
    maintenance_db: DatabaseTarget | None
    migrate_db: DatabaseTarget | None
    bootstrap_db: DatabaseTarget | None
    api_host: str
    api_port: int
    db_pool_max: int
    worker_id: str
    worker_poll_seconds: float
    worker_heartbeat_seconds: float
    job_lease_seconds: int
    outbox_lease_seconds: int
    job_backoff_base_seconds: float
    job_max_attempts: int
    outbox_poll_seconds: float
    outbox_sink: str
    outbox_sink_dir: Path | None
    retention_interval_seconds: float
    failpoints: str
    chain_poll_seconds: float = 5.0
    invariant_interval_seconds: float = 3600.0
    withdrawal_auto_approve: bool = True
    funding_addresses: tuple[str, ...] = ()
    grant_funding_memo: str = ""
    fee_float_funding_memo: str = ""
    equity_funding_memo: str = ""
    # M1.3 (integration contracts §5, §6): application secrets; never logged (registered with the redactor)
    app_origin: str = "https://yapbet.test"
    operator_id: str = "yapbet-dev"
    session_key: bytes = field(default=b"", repr=False)
    member_id_key: bytes | None = field(default=None, repr=False)
    log_signing_key_file: Path | None = None
    app_secret_files: tuple[Path, ...] = ()

    @property
    def is_production(self) -> bool:
        return self.environment is Environment.PRODUCTION

    @property
    def is_test(self) -> bool:
        return self.environment is Environment.TEST

    def secret_files(self) -> list[Path]:
        return [
            t.password_file
            for t in (self.app_db, self.maintenance_db, self.migrate_db, self.bootstrap_db)
            if t is not None and t.password_file is not None
        ] + list(self.app_secret_files)


_LOG_LEVELS = {"DEBUG", "INFO", "WARNING", "ERROR"}
_SINKS = {"log", "file"}


def check_secret_file(path: Path) -> None:
    """SEC-K1: the file exists, is a regular non-empty file and is not readable by group or others."""
    try:
        st = path.stat()
    except OSError as exc:
        raise ConfigError(f"secret file {path} is missing or unreadable") from exc
    if not stat.S_ISREG(st.st_mode):
        raise ConfigError(f"secret file {path} is not a regular file")
    if st.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise ConfigError(f"secret file {path} is accessible by group or others (mode must be 0400 or 0600)")
    if st.st_size == 0:
        raise ConfigError(f"secret file {path} is empty")


def _read_secret(path: Path, *, strict: bool) -> str:
    if strict:
        check_secret_file(path)
    try:
        value = path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise ConfigError(f"secret file {path} is missing or unreadable") from exc
    if not value:
        raise ConfigError(f"secret file {path} is empty")
    register_secret(value)
    return value


def _database(env: Mapping[str, str], prefix: str, name: str, *, production: bool) -> DatabaseTarget | None:
    url = env.get(f"YAPBET_{prefix}_DATABASE_URL", "").strip()
    pw_file = env.get(f"YAPBET_{prefix}_DATABASE_PASSWORD_FILE", "").strip()
    if not url:
        if pw_file:
            raise ConfigError(f"YAPBET_{prefix}_DATABASE_PASSWORD_FILE is set without YAPBET_{prefix}_DATABASE_URL")
        return None
    parts = urlsplit(url)
    if parts.scheme not in {"postgresql", "postgres"}:
        raise ConfigError(f"YAPBET_{prefix}_DATABASE_URL must be a postgresql:// URL")
    if parts.password is not None:
        if production:
            raise ConfigError(f"YAPBET_{prefix}_DATABASE_URL must not contain a password in production (use a file)")
        register_secret(parts.password)
    password: str | None = None
    path: Path | None = None
    if pw_file:
        path = Path(pw_file)
        password = _read_secret(path, strict=production)
    elif production:
        raise ConfigError(f"YAPBET_{prefix}_DATABASE_PASSWORD_FILE is required in production")
    return DatabaseTarget(name=name, url=url, password=password, password_file=path)


def _number(env: Mapping[str, str], key: str, default: float, *, minimum: float) -> float:
    raw = env.get(key)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ConfigError(f"{key} must be a number") from exc
    if value < minimum:
        raise ConfigError(f"{key} must be >= {minimum}")
    return value


_HEX_KEY = re.compile(r"^[0-9a-f]{64}$")
_ORIGIN = re.compile(r"^https?://[A-Za-z0-9.-]+(:[0-9]{1,5})?$")
_OPERATOR_ID = re.compile(r"^[a-z][a-z0-9-]{2,63}$")


def _hex_key(env: Mapping[str, str], key: str, *, production: bool) -> bytes | None:
    """A 256-bit HMAC key from the file named by ``key`` (64 lower-case hex digits); ``None`` when unset."""
    raw = env.get(key, "").strip()
    if not raw:
        return None  # production: refused at process start by require_app_secrets
    value = _read_secret(Path(raw), strict=production)
    if not _HEX_KEY.fullmatch(value):
        raise ConfigError(f"{key} must name a file holding 64 lower-case hex digits")
    return bytes.fromhex(value)


def _app_secrets(env: Mapping[str, str], *, production: bool) -> dict[str, Any]:
    """M1.3: origin, operator id, ``k_session``, ``k_member`` and the log-signing key file (contracts §5, §6)."""
    app_origin = env.get("YAPBET_APP_ORIGIN", "").strip()
    operator_id = env.get("YAPBET_OPERATOR_ID", "").strip()
    if production and app_origin and not app_origin.startswith("https://"):
        raise ConfigError("YAPBET_APP_ORIGIN must be https:// in production")
    app_origin = app_origin or ("" if production else "https://yapbet.test")
    operator_id = operator_id or ("" if production else "yapbet-dev")
    if app_origin and not _ORIGIN.fullmatch(app_origin):
        raise ConfigError("YAPBET_APP_ORIGIN must be a scheme://host[:port] origin without a path")
    if operator_id and not _OPERATOR_ID.fullmatch(operator_id):
        raise ConfigError("YAPBET_OPERATOR_ID must be 3–64 characters a–z, 0–9 and '-', starting with a letter")
    session_key = _hex_key(env, "YAPBET_SESSION_KEY_FILE", production=production)
    if session_key is None and not production:  # development and test: sessions do not survive a restart
        session_key = secrets.token_bytes(32)
    member_id_key = _hex_key(env, "YAPBET_MEMBER_ID_KEY_FILE", production=production)
    log_key_raw = env.get("YAPBET_LOG_SIGNING_KEY_FILE", "").strip()
    log_key_file = Path(log_key_raw) if log_key_raw else None
    if log_key_file is not None and production:
        check_secret_file(log_key_file)
    return {
        "app_origin": app_origin,
        "operator_id": operator_id,
        "session_key": session_key or b"",
        "member_id_key": member_id_key,
        "log_signing_key_file": log_key_file,
        "app_secret_files": tuple(
            Path(env[k].strip())
            for k in ("YAPBET_SESSION_KEY_FILE", "YAPBET_MEMBER_ID_KEY_FILE", "YAPBET_LOG_SIGNING_KEY_FILE")
            if env.get(k, "").strip()
        ),
    }


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    """Read and validate the configuration; raises ConfigError with a message that never contains a secret."""
    env = os.environ if env is None else env
    raw_env = env.get("YAPBET_ENVIRONMENT", "production").strip().lower()
    try:
        environment = Environment(raw_env)
    except ValueError as exc:
        raise ConfigError("YAPBET_ENVIRONMENT must be production, development or test") from exc
    production = environment is Environment.PRODUCTION

    log_level = env.get("YAPBET_LOG_LEVEL", "INFO").strip().upper()
    if log_level not in _LOG_LEVELS:
        raise ConfigError("YAPBET_LOG_LEVEL must be DEBUG, INFO, WARNING or ERROR")

    sink = env.get("YAPBET_OUTBOX_SINK", "log").strip().lower()
    if sink not in _SINKS:
        raise ConfigError("YAPBET_OUTBOX_SINK must be log or file")
    sink_dir_raw = env.get("YAPBET_OUTBOX_SINK_DIR", "").strip()
    sink_dir = Path(sink_dir_raw) if sink_dir_raw else None
    if sink == "file":
        if production:
            raise ConfigError("the file outbox sink writes message payloads to disk; it is not allowed in production")
        if sink_dir is None:
            raise ConfigError("YAPBET_OUTBOX_SINK_DIR is required for the file sink")

    failpoints = env.get("YAPBET_FAILPOINTS", "").strip()
    if failpoints and environment is not Environment.TEST:
        raise ConfigError("YAPBET_FAILPOINTS is only allowed with YAPBET_ENVIRONMENT=test")

    auto_approve = env.get("YAPBET_WITHDRAWAL_AUTO_APPROVE", "true").strip().lower()
    if auto_approve not in {"true", "false"}:
        raise ConfigError("YAPBET_WITHDRAWAL_AUTO_APPROVE must be true or false")
    funding_addresses = tuple(a.strip() for a in env.get("YAPBET_FUNDING_ADDRESSES", "").split(",") if a.strip())
    memo_keys = ("GRANT_FUNDING_MEMO", "FEE_FLOAT_FUNDING_MEMO", "EQUITY_FUNDING_MEMO")
    memos = {k: env.get(f"YAPBET_{k}", "") for k in memo_keys}
    for key, memo in memos.items():
        if memo and not 1 <= len(memo.encode("utf-8")) <= 128:
            raise ConfigError(f"YAPBET_{key} must be 1–128 bytes of UTF-8")
    set_memos = [m for m in memos.values() if m]
    if len(set(set_memos)) != len(set_memos):
        raise ConfigError("the funding memos must differ from each other")

    app = _app_secrets(env, production=production)

    port = int(_number(env, "YAPBET_API_PORT", 8000, minimum=1))
    if port > 65535:
        raise ConfigError("YAPBET_API_PORT must be <= 65535")

    return Settings(
        environment=environment,
        log_level=log_level,
        service_version=env.get("YAPBET_SERVICE_VERSION", "dev").strip() or "dev",
        app_db=_database(env, "APP", "app", production=production),
        maintenance_db=_database(env, "MAINTENANCE", "maintenance", production=production),
        migrate_db=_database(env, "MIGRATE", "migrate", production=production),
        bootstrap_db=_database(env, "BOOTSTRAP", "bootstrap", production=production),
        api_host=env.get("YAPBET_API_HOST", "127.0.0.1").strip() or "127.0.0.1",
        api_port=port,
        db_pool_max=int(_number(env, "YAPBET_DB_POOL_MAX", 10, minimum=1)),
        worker_id=env.get("YAPBET_WORKER_ID", "").strip() or f"{socket.gethostname()}-{os.getpid()}",
        worker_poll_seconds=_number(env, "YAPBET_WORKER_POLL_SECONDS", 30, minimum=0.05),
        worker_heartbeat_seconds=_number(env, "YAPBET_WORKER_HEARTBEAT_SECONDS", 30, minimum=0.05),
        job_lease_seconds=int(_number(env, "YAPBET_JOB_LEASE_SECONDS", 300, minimum=1)),
        outbox_lease_seconds=int(_number(env, "YAPBET_OUTBOX_LEASE_SECONDS", 300, minimum=1)),
        job_backoff_base_seconds=_number(env, "YAPBET_JOB_BACKOFF_BASE_SECONDS", 30, minimum=0.01),
        job_max_attempts=int(_number(env, "YAPBET_JOB_MAX_ATTEMPTS", 8, minimum=1)),
        outbox_poll_seconds=_number(env, "YAPBET_OUTBOX_POLL_SECONDS", 1, minimum=0.05),
        outbox_sink=sink,
        outbox_sink_dir=sink_dir,
        retention_interval_seconds=_number(env, "YAPBET_RETENTION_INTERVAL_SECONDS", 3600, minimum=0.05),
        failpoints=failpoints,
        chain_poll_seconds=_number(env, "YAPBET_CHAIN_POLL_SECONDS", 5, minimum=0.05),
        invariant_interval_seconds=_number(env, "YAPBET_INVARIANT_INTERVAL_SECONDS", 3600, minimum=1),
        withdrawal_auto_approve=auto_approve == "true",
        funding_addresses=funding_addresses,
        grant_funding_memo=memos["GRANT_FUNDING_MEMO"],
        fee_float_funding_memo=memos["FEE_FLOAT_FUNDING_MEMO"],
        equity_funding_memo=memos["EQUITY_FUNDING_MEMO"],
        **app,
    )


def require_app_secrets(settings: Settings) -> None:
    """M1.3: the API and the worker refuse to start in production without the application secrets (SEC-K1)."""
    if not settings.is_production:
        return
    missing = [
        name
        for name, ok in (
            ("YAPBET_APP_ORIGIN", bool(settings.app_origin)),
            ("YAPBET_OPERATOR_ID", bool(settings.operator_id)),
            ("YAPBET_SESSION_KEY_FILE", len(settings.session_key) == 32),
            ("YAPBET_MEMBER_ID_KEY_FILE", settings.member_id_key is not None),
            ("YAPBET_LOG_SIGNING_KEY_FILE", settings.log_signing_key_file is not None),
        )
        if not ok
    ]
    if missing:
        raise ConfigError(f"missing configuration in production: {', '.join(missing)}")


def require(settings: Settings, *targets: str) -> None:
    """Refuse to start when a database this process needs is not configured."""
    missing = [t for t in targets if getattr(settings, f"{t}_db") is None]
    if missing:
        names = ", ".join(f"YAPBET_{t.upper()}_DATABASE_URL" for t in missing)
        raise ConfigError(f"missing configuration: {names}")
