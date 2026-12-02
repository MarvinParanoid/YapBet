"""Structured JSON logging (deployment-and-operations.md §5).

One JSON object per line on stdout: ``ts``, ``level``, ``service``, ``version``, ``request_id``, ``event`` and
event-specific fields. Only the fields named in ``ALLOWED_FIELDS`` are emitted, so a caller cannot leak a body,
header, cookie, token or IP address by passing it as an extra field. Every secret value read by the configuration
is registered with ``register_secret`` and replaced by ``[REDACTED]`` wherever it appears in a line (defence in
depth for messages of third-party libraries). Idempotency keys are logged only as ``key_hash`` (a short SHA-256
prefix, ``key_digest``).
"""

from __future__ import annotations

import contextvars
import hashlib
import json
import logging
import sys
import threading
import traceback
from datetime import UTC, datetime
from typing import Any, ClassVar

request_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar("yapbet_request_id", default=None)

# Fields a log call may carry (``extra={...}``). Anything else is dropped, never serialised.
ALLOWED_FIELDS = frozenset(
    {
        "event",
        "method",
        "route",
        "status",
        "duration_ms",
        "response_bytes",
        "code",
        "key_hash",
        "replayed",
        "worker_id",
        "job_id",
        "job_kind",
        "attempts",
        "item_type",
        "message_id",
        "template",
        "channel",
        "dedupe_hash",
        "sink",
        "count",
        "port",
        "revision",
        "check",
        "error_class",
        "sqlstate",
        "failpoint",
        "environment",
        "signal",
        "seq",
        "role",
    }
)

_REDACTED = "[REDACTED]"
_secrets_lock = threading.Lock()
_secrets: set[str] = set()


def register_secret(value: str) -> None:
    """Never let ``value`` appear in a log line. Short values are ignored (they would redact common text)."""
    if value and len(value) >= 6:
        with _secrets_lock:
            _secrets.add(value)


def redact(text: str) -> str:
    with _secrets_lock:
        secrets = sorted(_secrets, key=len, reverse=True)
    for secret in secrets:
        if secret in text:
            text = text.replace(secret, _REDACTED)
    return text


def key_digest(value: str) -> str:
    """A non-reversible short reference to a client key (12 hex characters of SHA-256)."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:12]


class JsonFormatter(logging.Formatter):
    service: ClassVar[str] = "yapbet"
    version: ClassVar[str] = "dev"

    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
            "level": record.levelname.lower(),
            "service": self.service,
            "version": self.version,
            "request_id": request_id_var.get(),
            "logger": record.name,
            "event": getattr(record, "event", None) or "log",
        }
        message = record.getMessage()
        if message:
            entry["message"] = message
        for name in ALLOWED_FIELDS:
            if name != "event" and name in record.__dict__:
                entry[name] = record.__dict__[name]
        if record.exc_info and record.exc_info[0] is not None:
            # The exception class and the frames only: exception messages may quote SQL parameters or bodies.
            exc_type = record.exc_info[0]
            entry["error_class"] = exc_type.__name__
            frames = traceback.extract_tb(record.exc_info[2])
            entry["stack"] = [f"{f.filename.rsplit('/', 1)[-1]}:{f.lineno}:{f.name}" for f in frames][-12:]
        return redact(json.dumps(entry, default=str, ensure_ascii=False, separators=(",", ":")))


def configure_logging(service: str, version: str, level: str) -> None:
    """Route every logger (including uvicorn, psycopg and alembic) through the JSON formatter on stdout."""
    JsonFormatter.service = service
    JsonFormatter.version = version
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    for existing in list(root.handlers):
        root.removeHandler(existing)
    root.addHandler(handler)
    root.setLevel(level)
    # uvicorn's own access and startup lines carry client and bind addresses; the API writes its own request log.
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        lg = logging.getLogger(name)
        lg.handlers.clear()
        lg.propagate = True
    logging.getLogger("uvicorn.access").setLevel(logging.CRITICAL)
    logging.getLogger("uvicorn.error").setLevel(logging.WARNING)
    # psycopg_pool reports connection attempts with host names at INFO/WARNING; keep only errors.
    logging.getLogger("psycopg.pool").setLevel(logging.ERROR)
    # Alembic announces its plugins at INFO on every command; migration steps themselves stay visible.
    logging.getLogger("alembic.runtime.plugins").setLevel(logging.WARNING)


def log_event(logger: logging.Logger, level: int, event: str, **fields: Any) -> None:
    logger.log(level, "", extra={"event": event, **fields})
