"""The real e-mail transport (M1.9 A1): an SMTP sink for the transactional outbox.

Provider-agnostic (D38 is open): any relay that speaks SMTP with STARTTLS (587) or implicit TLS (465) and
``AUTH`` works; credentials come from secret files (``YAPBET_SMTP_USERNAME_FILE``/``_PASSWORD_FILE``). Properties:

* the certificate is verified against the system trust store (or ``YAPBET_SMTP_CA_FILE``) and the host name; the
  password is never sent before the channel is encrypted (``none`` security exists only outside production);
* every command has the configured timeout (a hung relay becomes a retry, not a stuck worker);
* delivery is at least once through the existing outbox (``outbox.dispatch_once``): connection, timeout, ``4xx`` and
  authentication problems raise ordinary exceptions and are retried with the outbox backoff, then ``dead`` after the
  attempt limit; a ``5xx`` refusal of the recipient is :class:`SinkPermanentError` and goes straight to ``dead``.
  Asynchronous bounces (DSN) reach the relay's bounce mailbox, not this process (stated in the trust notes);
* plain text only, rendered by ``notifications.templates``: no HTML, no tracking pixel, no tracked or third-party
  link (SEC-L13); the subject has no placeholder, so a code never reaches a lock-screen preview;
* a stable ``Message-ID`` derived from the outbox ``dedupe_key`` lets a receiver and the operator recognise a
  duplicate of at-least-once delivery; the key itself is never put on the wire.

A message with an address that could inject a header or that names no template is permanent, never sent.
"""

from __future__ import annotations

import hashlib
import logging
import re
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formatdate
from typing import Any

from yapbet.config import SmtpConfig
from yapbet.logging import key_digest, log_event
from yapbet.notifications import templates
from yapbet.notifications.sinks import SinkPermanentError

logger = logging.getLogger(__name__)

_ADDRESS = re.compile(r"^[A-Za-z0-9._%+'!#$&*/=?^`{|}~-]{1,64}@[A-Za-z0-9.-]{1,255}\.[A-Za-z]{2,63}$")


def _tls_context(cfg: SmtpConfig) -> ssl.SSLContext:
    ctx = ssl.create_default_context(cafile=None if cfg.ca_file is None else str(cfg.ca_file))
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx


class SmtpSink:
    name = "smtp"

    def __init__(self, cfg: SmtpConfig) -> None:
        self.cfg = cfg

    # ------------------------------------------------------------------------------------------------ message
    def build(self, dedupe_key: str, template: str, payload: dict[str, Any]) -> tuple[str, EmailMessage]:
        to = str(payload.get("to", ""))
        if not _ADDRESS.fullmatch(to):
            raise SinkPermanentError("recipient address is missing or malformed")
        if template not in templates.names():
            raise SinkPermanentError("no e-mail template with this name")
        locale = payload.get("locale")
        subject, body = templates.render(template, locale, payload)
        msg = EmailMessage()
        msg["From"] = self.cfg.sender
        msg["To"] = to
        msg["Subject"] = subject
        msg["Date"] = formatdate(localtime=False, usegmt=True)
        domain = self.cfg.sender.rpartition("@")[2]
        msg["Message-ID"] = f"<{hashlib.sha256(dedupe_key.encode()).hexdigest()[:40]}@{domain}>"
        msg["Auto-Submitted"] = "auto-generated"
        msg.set_content(body, charset="utf-8")
        msg["Content-Language"] = str(locale) if locale in templates.LOCALES else "en"
        return to, msg

    # ------------------------------------------------------------------------------------------------ transport
    def _connect(self) -> smtplib.SMTP:
        cfg = self.cfg
        if cfg.security == "tls":
            return smtplib.SMTP_SSL(cfg.host, cfg.port, timeout=cfg.timeout, context=_tls_context(cfg))
        smtp = smtplib.SMTP(cfg.host, cfg.port, timeout=cfg.timeout)
        if cfg.security == "starttls":
            try:
                smtp.starttls(context=_tls_context(cfg))
            except BaseException:
                smtp.close()
                raise
        return smtp

    def send(self, dedupe_key: str, channel: str, template: str, payload: dict[str, Any]) -> None:
        if channel != "EMAIL":
            return  # in-app notices are read through the inbox; there is nothing to mail
        to, msg = self.build(dedupe_key, template, payload)
        try:
            with self._connect() as smtp:
                if self.cfg.username is not None and self.cfg.password is not None:
                    smtp.login(self.cfg.username, self.cfg.password)
                smtp.send_message(msg, from_addr=self.cfg.sender, to_addrs=[to])
        except smtplib.SMTPRecipientsRefused as exc:
            codes = {code for code, _ in exc.recipients.values()}
            log_event(logger, logging.WARNING, "smtp.recipient_refused", dedupe_hash=key_digest(dedupe_key),
                      codes=sorted(codes))  # fmt: skip
            if codes and all(500 <= c < 600 for c in codes):
                raise SinkPermanentError("recipient refused by the relay") from exc
            raise
