"""Development delivery sinks for the outbox (M1.1 has no email provider).

* ``LogSink`` records that a message would be sent: message metadata only (template, channel, hash of the dedupe
  key), never the payload, which may hold personal data.
* ``FileSink`` (development and test only; refused in production) appends one JSON line per delivery to
  ``<dir>/outbox.jsonl`` including the payload, so tests and developers can inspect messages. Every delivery
  attempt is appended, so duplicates of at-least-once delivery are visible. M1.5 (contracts §7.1): each line also
  carries the message as it would be mailed — ``subject`` and ``body`` rendered by ``notifications.templates`` in the
  payload's ``locale`` — or ``"rendered": null`` for a name without a template file (test probes).
"""

from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path
from typing import Any, Protocol

from yapbet.config import SmtpConfig
from yapbet.logging import key_digest, log_event
from yapbet.notifications import templates

logger = logging.getLogger(__name__)


class SinkPermanentError(Exception):
    """The message can never be delivered (e.g. a provider 4xx); it is marked dead."""


class Sink(Protocol):
    name: str

    def send(self, dedupe_key: str, channel: str, template: str, payload: dict[str, Any]) -> None: ...


class LogSink:
    name = "log"

    def send(self, dedupe_key: str, channel: str, template: str, payload: dict[str, Any]) -> None:
        log_event(
            logger,
            logging.INFO,
            "outbox.delivered",
            sink=self.name,
            channel=channel,
            template=template,
            dedupe_hash=key_digest(dedupe_key),
        )


class FileSink:
    name = "file"

    def __init__(self, directory: Path) -> None:
        directory.mkdir(parents=True, exist_ok=True)
        self.path = directory / "outbox.jsonl"
        self._lock = threading.Lock()

    def send(self, dedupe_key: str, channel: str, template: str, payload: dict[str, Any]) -> None:
        record: dict[str, Any] = {
            "dedupe_key": dedupe_key,
            "channel": channel,
            "template": template,
            "payload": payload,
        }
        if template in templates.names():
            subject, body = templates.render(template, payload.get("locale"), payload)
            record |= {"subject": subject, "body": body}
        else:
            record["rendered"] = None
        line = json.dumps(
            record,
            sort_keys=True,
            ensure_ascii=False,
        )
        with self._lock, self.path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
            fh.flush()
            os.fsync(fh.fileno())


def make_sink(kind: str, directory: Path | None, *, production: bool = True, smtp: SmtpConfig | None = None) -> Sink:
    """The configured sink. The ``file`` sink is the **development mail sink** (M1.3 contracts §6.2): it writes
    message payloads — login codes and links included — to disk, so it is refused in production (here and in
    ``load_settings``) and tests read the codes from it or from ``outbox_message``. M1.9 A1: ``smtp`` is the real
    transport (``notifications.smtp``); the ``log`` sink (nothing is delivered) is refused in production too."""
    if kind == "smtp":
        if smtp is None:
            raise ValueError("the smtp sink needs its configuration")
        from yapbet.notifications.smtp import SmtpSink  # noqa: PLC0415 - smtp imports this module

        return SmtpSink(smtp)
    if kind == "log" and production:
        raise ValueError("the log sink delivers nothing; it is not available in production (use smtp)")
    if kind == "file":
        if production:
            raise ValueError("the file sink (development mail sink) is not available in production")
        if directory is None:
            raise ValueError("the file sink needs a directory")
        return FileSink(directory)
    return LogSink()
