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
``OUTBOX_SINK``                ``smtp`` (the real e-mail transport, M1.9 A1; the only sink production accepts) or the
                               development sinks ``log`` / ``file``
``OUTBOX_SINK_DIR``            directory of the ``file`` sink
``SMTP_HOST`` / ``SMTP_PORT``  the SMTP relay (provider-agnostic, D38 open); port 587 (``starttls``) or 465 (``tls``)
``SMTP_SECURITY``              ``starttls`` (default) or ``tls``; ``none`` (plain) only outside production
``SMTP_FROM``                  the envelope and header sender address (required with the ``smtp`` sink)
``SMTP_USERNAME_FILE`` / ``SMTP_PASSWORD_FILE``  relay credentials from secret files (both or neither; SEC-K1)
``SMTP_CA_FILE``               optional PEM bundle that replaces the system trust store for the relay certificate
``SMTP_TIMEOUT_SECONDS``       connect and per-command timeout (default 20)
``RETENTION_INTERVAL_SECONDS`` idempotency purge interval (default 3600)
``FAILPOINTS``                 test mode only: ``name=action,…`` (see ``yapbet.failpoints``)
``CHAIN_POLL_SECONDS``         worker: deposit ingestion and withdrawal steps interval (default 5)
``INVARIANT_INTERVAL_SECONDS`` worker: ``invariant_check`` interval (default 3600; also once at start)
``WITHDRAWAL_AUTO_APPROVE``    worker approves due withdrawals (``true`` default; ``false``: staff only)
``FUNDING_ADDRESSES``          comma-separated operator funding addresses (the testnet faucet; accounting §4.4)
``GRANT_FUNDING_MEMO``         memo text of a grant-budget funding transfer from a funding address
``FEE_FLOAT_FUNDING_MEMO``     memo text of an operator fee-float funding transfer
``EQUITY_FUNDING_MEMO``        memo text of an operator equity funding transfer
``DEPLOYMENT_MODE``            ``STANDALONE`` or ``YAPCHAIN_BACKED``: the mode this process **asserts**. The mode itself
                               is stored in the database (``deployment_mode_event``) and never changed by
                               configuration; a mismatch or a missing row stops the process. Required in production
                               (api, worker, admin); a STANDALONE process refuses to start with a chain variable set
                               (``FUNDING_ADDRESSES``, ``*_FUNDING_MEMO``, ``DEPOSIT_CODE_KEY_FILE``, ``GATEWAY_*``)
``APP_ORIGIN``                 M1.3: the web app origin for the Origin check (SEC-CS2)
``OPERATOR_ID``                M1.3: the deployment's ``operator_id`` (canonical formats §3.3)
``SESSION_KEY_FILE``           M1.3: ``k_session`` (64 hex digits; session, CSRF and login-code HMACs, SEC-SE1/L5);
                               unset outside production: a random per-process key
``MEMBER_ID_KEY_FILE``         M1.3: ``k_member`` (64 hex digits; ``cmid``/``pmid``, canonical formats §3.2); unset
                               outside production = community features unavailable
``LOG_SIGNING_KEY_FILE``       M1.3: the application log-signing Ed25519 key (``yapbet.evidence.log_signing`` file
                               format); **not** a YapChain key; unset outside production = no signing.
                               The M1.3 values are required in production by ``require_app_secrets`` (API, worker)
``AUDIT_HEAD_DIR``             M1.9 A3: directory of the worker's daily signed audit-log heads (required in production)
``AUDIT_HEAD_EXPORT_DIR``      M1.9 A3: optional second target (a mounted off-host volume) written with every head
``AUDIT_HEAD_INTERVAL_SECONDS`` M1.9 A3: head interval (default 86400)
``DEPOSIT_CODE_KEY_FILE``      M1.5: ``k_deposit`` versions (SEC-DC2, SEC-K2): one line ``v<N>:<64 hex>`` per version,
                               the highest is current; older versions stay for the 30-day attribution of revoked
                               codes. Required in production; unset outside production = no sealing
``MIN_AGE``                    M1.5: the configured minimum age (D14; 16–21, default 18), stored with the account;
                               must be set explicitly in production; below 18 only with ``MIN_AGE_LEGAL_BASIS``
``MIN_AGE_LEGAL_BASIS``        M1.5: reference to the legal assessment that allows a threshold below 18 (8–200 chars)
``TERMS_VERSION``              M1.5: the terms and privacy notice version sign-up must accept (empty = not checked,
                               outside production only)
``TRUSTED_PROXIES``            M1.5: comma-separated IPs/CIDRs of the reverse proxies whose ``X-Forwarded-For`` is
                               trusted (``yapbet.api.client_ip``); empty = the peer address is the client
``WITHDRAWAL_REVIEW_YAP``      M1.5: a single withdrawal above this many YAP goes to staff review (D51; default 100)
``RATE_LIMITS``                M1.5: overrides of the auth §6.2 limits (SEC-RL3), ``name=count/seconds,…`` with the
                               names of ``yapbet.platform.limits.CATALOG``; the defaults apply otherwise
=============================  ==========================================================================
"""

from __future__ import annotations

import ipaddress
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
class SmtpConfig:
    """M1.9 A1: the SMTP relay of the ``smtp`` outbox sink. Credentials never appear in ``repr``."""

    host: str
    port: int
    security: str  # "starttls" | "tls" | "none"
    sender: str
    timeout: float
    username: str | None = field(default=None, repr=False)
    password: str | None = field(default=None, repr=False)
    ca_file: Path | None = None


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
    signed_heads_interval_seconds: float = 86400.0  # M1.5: the daily J4 signed-heads job (evidence.heads_job)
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
    # M1.5 (integration contracts §5): deposit-code sealing keys, sign-up rules, proxy trust, review threshold, limits
    deposit_code_keys: tuple[tuple[int, bytes], ...] = field(default=(), repr=False)
    min_age: int = 18
    min_age_explicit: bool = False
    min_age_legal_basis: str = ""
    terms_version: str = ""
    trusted_proxies: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...] = ()
    withdrawal_review_yip: int = 100 * 1_000_000
    rate_limit_overrides: tuple[tuple[str, int, int], ...] = ()
    # Stream B (docs/spec/standalone-contract.md §1, §4): the asserted deployment mode and the chain-only variables set
    deployment_mode: str | None = None
    chain_env_set: tuple[str, ...] = ()
    smtp: SmtpConfig | None = None  # M1.9 A1: set iff outbox_sink == "smtp"
    audit_head_dir: Path | None = None  # M1.9 A3: the worker's daily signed audit-log head target
    audit_head_export_dir: Path | None = None
    audit_head_interval_seconds: float = 86400.0

    @property
    def is_production(self) -> bool:
        return self.environment is Environment.PRODUCTION

    @property
    def is_test(self) -> bool:
        return self.environment is Environment.TEST

    @property
    def webauthn_rp_id(self) -> str:
        """SEC-PK2: the RP ID is the exact host of the application origin (never a parent domain)."""
        return urlsplit(self.app_origin).hostname or ""

    @property
    def webauthn_origin(self) -> str:
        """SEC-PK2: the only expected WebAuthn origin."""
        return self.app_origin

    def secret_files(self) -> list[Path]:
        return [
            t.password_file
            for t in (self.app_db, self.maintenance_db, self.migrate_db, self.bootstrap_db)
            if t is not None and t.password_file is not None
        ] + list(self.app_secret_files)


_LOG_LEVELS = {"DEBUG", "INFO", "WARNING", "ERROR"}
_SINKS = {"log", "file", "smtp"}
_SMTP_SECURITY = {"starttls", "tls", "none"}
_ADDRESS = re.compile(r"^[^\s@<>\"]+@[^\s@<>\"]+\.[^\s@<>\"]+$")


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


DEPLOYMENT_MODES = ("STANDALONE", "YAPCHAIN_BACKED")
# Variables that exist only for the chain (YAPBET_GATEWAY_* too): a STANDALONE process refuses to start with one set.
CHAIN_ONLY_VARIABLES = frozenset(
    {
        "YAPBET_FUNDING_ADDRESSES",
        "YAPBET_GRANT_FUNDING_MEMO",
        "YAPBET_FEE_FLOAT_FUNDING_MEMO",
        "YAPBET_EQUITY_FUNDING_MEMO",
        "YAPBET_DEPOSIT_CODE_KEY_FILE",
    }
)

DEFAULT_MIN_AGE = 18  # D14 default (legal); lower values need an explicit legal basis
_DEPOSIT_KEY_LINE = re.compile(r"^v([1-9][0-9]{0,3}):([0-9a-f]{64})$")
_LIMIT_ITEM = re.compile(r"^([a-z][a-z0-9_.]{2,63})=([0-9]{1,7})/([0-9]{1,8})$")
_TERMS_VERSION = re.compile(r"^[A-Za-z0-9._-]{1,32}$")


def _deposit_code_keys(env: Mapping[str, str], *, production: bool) -> tuple[tuple[int, bytes], ...]:
    """SEC-DC2/SEC-K2: ``v<N>:<64 hex>`` lines, distinct versions, sorted ascending (the last is current)."""
    raw = env.get("YAPBET_DEPOSIT_CODE_KEY_FILE", "").strip()
    if not raw:
        return ()
    text = _read_secret(Path(raw), strict=production)
    keys: dict[int, bytes] = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        m = _DEPOSIT_KEY_LINE.fullmatch(line.strip())
        if m is None:
            raise ConfigError("YAPBET_DEPOSIT_CODE_KEY_FILE lines must be v<N>:<64 lower-case hex digits>")
        if int(m[1]) in keys:
            raise ConfigError("YAPBET_DEPOSIT_CODE_KEY_FILE repeats a key version")
        keys[int(m[1])] = bytes.fromhex(m[2])
        register_secret(m[2])
    return tuple(sorted(keys.items()))


def _trusted_proxies(env: Mapping[str, str]) -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]:
    out = []
    for item in env.get("YAPBET_TRUSTED_PROXIES", "").split(","):
        if not item.strip():
            continue
        try:
            out.append(ipaddress.ip_network(item.strip(), strict=True))
        except ValueError as exc:
            raise ConfigError("YAPBET_TRUSTED_PROXIES must be comma-separated IP addresses or CIDR networks") from exc
    return tuple(out)


def _rate_limit_overrides(env: Mapping[str, str]) -> tuple[tuple[str, int, int], ...]:
    """SEC-RL3: ``name=count/seconds`` items; the names are checked against the catalog when the API or worker
    starts (``yapbet.platform.limits.from_settings``)."""
    out: dict[str, tuple[int, int]] = {}
    for item in env.get("YAPBET_RATE_LIMITS", "").split(","):
        if not item.strip():
            continue
        m = _LIMIT_ITEM.fullmatch(item.strip())
        if m is None or int(m[3]) < 1:
            raise ConfigError("YAPBET_RATE_LIMITS items must be name=count/seconds (seconds >= 1)")
        if m[1] in out:
            raise ConfigError("YAPBET_RATE_LIMITS repeats a limit")
        out[m[1]] = (int(m[2]), int(m[3]))
    return tuple((name, count, seconds) for name, (count, seconds) in sorted(out.items()))


def _m15(env: Mapping[str, str], *, production: bool) -> dict[str, Any]:
    """M1.5 settings (integration contracts §5)."""
    min_age = _number(env, "YAPBET_MIN_AGE", DEFAULT_MIN_AGE, minimum=16)
    if min_age > 21 or min_age != int(min_age):
        raise ConfigError("YAPBET_MIN_AGE must be a whole number from 16 to 21 (D14; app_user.age_threshold)")
    basis = env.get("YAPBET_MIN_AGE_LEGAL_BASIS", "").strip()
    if min_age < DEFAULT_MIN_AGE and not 8 <= len(basis) <= 200:
        # no silent weakening (D14, legal): a threshold below the default needs a recorded legal basis
        raise ConfigError(
            f"YAPBET_MIN_AGE below {DEFAULT_MIN_AGE} needs YAPBET_MIN_AGE_LEGAL_BASIS (8–200 characters, e.g. a "
            "reference to the legal assessment)"
        )
    terms = env.get("YAPBET_TERMS_VERSION", "").strip()
    if terms and not _TERMS_VERSION.fullmatch(terms):
        raise ConfigError("YAPBET_TERMS_VERSION must be 1–32 characters A–Z, a–z, 0–9, '.', '_' or '-'")
    review = _number(env, "YAPBET_WITHDRAWAL_REVIEW_YAP", 100, minimum=1)
    if review != int(review):
        raise ConfigError("YAPBET_WITHDRAWAL_REVIEW_YAP must be a whole number of YAP")
    return {
        "deposit_code_keys": _deposit_code_keys(env, production=production),
        "min_age": int(min_age),
        "min_age_explicit": bool(env.get("YAPBET_MIN_AGE", "").strip()),
        "min_age_legal_basis": basis,
        "terms_version": terms,
        "trusted_proxies": _trusted_proxies(env),
        "withdrawal_review_yip": int(review) * 1_000_000,
        "rate_limit_overrides": _rate_limit_overrides(env),
    }


def _smtp(env: Mapping[str, str], *, production: bool) -> tuple[SmtpConfig, tuple[Path, ...]]:
    host = env.get("YAPBET_SMTP_HOST", "").strip()
    if not host:
        raise ConfigError("YAPBET_SMTP_HOST is required for the smtp sink")
    security = env.get("YAPBET_SMTP_SECURITY", "starttls").strip().lower()
    if security not in _SMTP_SECURITY:
        raise ConfigError("YAPBET_SMTP_SECURITY must be starttls, tls or none")
    if security == "none" and production:
        raise ConfigError("YAPBET_SMTP_SECURITY=none (plain SMTP) is not allowed in production")
    port = int(_number(env, "YAPBET_SMTP_PORT", 465 if security == "tls" else 587, minimum=1))
    if port > 65535:
        raise ConfigError("YAPBET_SMTP_PORT must be <= 65535")
    sender = env.get("YAPBET_SMTP_FROM", "").strip()
    if not _ADDRESS.fullmatch(sender):
        raise ConfigError("YAPBET_SMTP_FROM must be a plain sender address")
    user_file = env.get("YAPBET_SMTP_USERNAME_FILE", "").strip()
    pw_file = env.get("YAPBET_SMTP_PASSWORD_FILE", "").strip()
    if bool(user_file) != bool(pw_file):
        raise ConfigError("YAPBET_SMTP_USERNAME_FILE and YAPBET_SMTP_PASSWORD_FILE are set together or not at all")
    if production and not user_file:
        raise ConfigError("the smtp sink needs relay credentials (YAPBET_SMTP_*_FILE) in production")
    files = tuple(Path(f) for f in (user_file, pw_file) if f)
    ca = env.get("YAPBET_SMTP_CA_FILE", "").strip()
    cfg = SmtpConfig(
        host=host,
        port=port,
        security=security,
        sender=sender,
        timeout=_number(env, "YAPBET_SMTP_TIMEOUT_SECONDS", 20, minimum=0.1),
        username=_read_secret(Path(user_file), strict=production) if user_file else None,
        password=_read_secret(Path(pw_file), strict=production) if pw_file else None,
        ca_file=Path(ca) if ca else None,
    )
    return cfg, files


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    """Read and validate the configuration; raises ConfigError with a message that never contains a secret."""
    env = os.environ if env is None else env
    raw_env = env.get("YAPBET_ENVIRONMENT", "production").strip().lower()
    try:
        environment = Environment(raw_env)
    except ValueError as exc:
        raise ConfigError("YAPBET_ENVIRONMENT must be production, development or test") from exc
    production = environment is Environment.PRODUCTION
    mode_raw = env.get("YAPBET_DEPLOYMENT_MODE", "").strip()
    if mode_raw and mode_raw not in DEPLOYMENT_MODES:
        raise ConfigError("YAPBET_DEPLOYMENT_MODE must be STANDALONE or YAPCHAIN_BACKED")
    chain_env_set = tuple(
        sorted(
            key
            for key, value in env.items()
            if value.strip()
            and (
                key in CHAIN_ONLY_VARIABLES
                or (key.startswith("YAPBET_GATEWAY_") and key != "YAPBET_GATEWAY_DATABASE_URL")
            )
        )
    )
    if mode_raw == "STANDALONE" and chain_env_set:  # before any secret file is read
        raise ConfigError("a STANDALONE deployment has no chain: unset " + ", ".join(chain_env_set))

    log_level = env.get("YAPBET_LOG_LEVEL", "INFO").strip().upper()
    if log_level not in _LOG_LEVELS:
        raise ConfigError("YAPBET_LOG_LEVEL must be DEBUG, INFO, WARNING or ERROR")

    sink = env.get("YAPBET_OUTBOX_SINK", "log").strip().lower()
    if sink not in _SINKS:
        raise ConfigError("YAPBET_OUTBOX_SINK must be log, file or smtp")
    sink_dir_raw = env.get("YAPBET_OUTBOX_SINK_DIR", "").strip()
    sink_dir = Path(sink_dir_raw) if sink_dir_raw else None
    if sink == "file":
        if production:
            raise ConfigError("the file outbox sink writes message payloads to disk; it is not allowed in production")
        if sink_dir is None:
            raise ConfigError("YAPBET_OUTBOX_SINK_DIR is required for the file sink")

    smtp: SmtpConfig | None = None
    smtp_files: tuple[Path, ...] = ()
    if sink == "smtp":
        smtp, smtp_files = _smtp(env, production=production)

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
    m15 = _m15(env, production=production)
    if env.get("YAPBET_DEPOSIT_CODE_KEY_FILE", "").strip():
        app["app_secret_files"] = (*app["app_secret_files"], Path(env["YAPBET_DEPOSIT_CODE_KEY_FILE"].strip()))

    app["app_secret_files"] = (*app["app_secret_files"], *smtp_files)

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
        signed_heads_interval_seconds=_number(env, "YAPBET_SIGNED_HEADS_INTERVAL_SECONDS", 86400, minimum=1),
        withdrawal_auto_approve=auto_approve == "true",
        funding_addresses=funding_addresses,
        grant_funding_memo=memos["GRANT_FUNDING_MEMO"],
        fee_float_funding_memo=memos["FEE_FLOAT_FUNDING_MEMO"],
        equity_funding_memo=memos["EQUITY_FUNDING_MEMO"],
        deployment_mode=mode_raw or None,
        chain_env_set=chain_env_set,
        smtp=smtp,
        audit_head_dir=Path(env["YAPBET_AUDIT_HEAD_DIR"].strip())
        if env.get("YAPBET_AUDIT_HEAD_DIR", "").strip()
        else None,
        audit_head_export_dir=(
            Path(env["YAPBET_AUDIT_HEAD_EXPORT_DIR"].strip())
            if env.get("YAPBET_AUDIT_HEAD_EXPORT_DIR", "").strip()
            else None
        ),
        audit_head_interval_seconds=_number(env, "YAPBET_AUDIT_HEAD_INTERVAL_SECONDS", 86400, minimum=1),
        **app,
        **m15,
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
            ("YAPBET_DEPLOYMENT_MODE", settings.deployment_mode is not None),  # Stream B: asserted, required
            # M1.5, SEC-DC2: the sealing key of deposit codes; a STANDALONE deployment has no deposits and no such key
            (
                "YAPBET_DEPOSIT_CODE_KEY_FILE",
                bool(settings.deposit_code_keys) or settings.deployment_mode == "STANDALONE",
            ),
            ("YAPBET_TERMS_VERSION", bool(settings.terms_version)),  # M1.5, SEC-S1
            ("YAPBET_MIN_AGE", settings.min_age_explicit),  # M1.5, D14: set explicitly in production
            ("YAPBET_AUDIT_HEAD_DIR", settings.audit_head_dir is not None),  # M1.9 A3, SEC-AL4
        )
        if not ok
    ]
    if missing:
        raise ConfigError(f"missing configuration in production: {', '.join(missing)}")
    if settings.outbox_sink != "smtp":  # M1.9 A1: the log and file sinks are development and test only
        raise ConfigError("YAPBET_OUTBOX_SINK must be smtp in production (the log and file sinks are development only)")


def require_mode_environment(settings: Settings) -> None:
    """A STANDALONE process refuses to start with a chain-only variable set (no chain process, gateway or key exists in
    that deployment; docs/spec/standalone-contract.md §4)."""
    if settings.deployment_mode == "STANDALONE" and settings.chain_env_set:
        raise ConfigError("a STANDALONE deployment has no chain: unset " + ", ".join(settings.chain_env_set))


def require(settings: Settings, *targets: str) -> None:
    """Refuse to start when a database this process needs is not configured."""
    missing = [t for t in targets if getattr(settings, f"{t}_db") is None]
    if missing:
        names = ", ".join(f"YAPBET_{t.upper()}_DATABASE_URL" for t in missing)
        raise ConfigError(f"missing configuration: {names}")
