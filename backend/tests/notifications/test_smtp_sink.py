"""M1.9 A1: the SMTP e-mail transport against a local SMTP test server (no network, no provider)."""

from __future__ import annotations

import dataclasses
import smtplib
from collections.abc import Iterator
from pathlib import Path

import pytest
from psycopg_pool import ConnectionPool

from tests.support.smtp_server import SmtpTestServer, make_certificate
from yapbet.config import ConfigError, Environment, SmtpConfig, load_settings, require_app_secrets
from yapbet.db.tx import transaction
from yapbet.notifications import outbox
from yapbet.notifications.sinks import SinkPermanentError, make_sink
from yapbet.notifications.smtp import SmtpSink

PAYLOAD = {
    "to": "alice@example.org",
    "locale": "en",
    "code": "12345678",
    "link": "https://yapbet.test/login#t=abc",
    "expires_at": "2026-12-04T10:00:00Z",
}


@pytest.fixture
def certs(tmp_path: Path) -> tuple[Path, Path]:
    return make_certificate(tmp_path)


@pytest.fixture
def server(certs: tuple[Path, Path]) -> Iterator[SmtpTestServer]:
    srv = SmtpTestServer(*certs, credentials=("relay-user", "relay-pass"))
    yield srv
    srv.close()


def cfg(server: SmtpTestServer, certs: tuple[Path, Path], **kw: object) -> SmtpConfig:
    base: dict[str, object] = {
        "host": "localhost", "port": server.port, "security": "starttls", "sender": "no-reply@yapbet.test",
        "timeout": 3.0, "username": "relay-user", "password": "relay-pass", "ca_file": certs[0],
    }  # fmt: skip
    return SmtpConfig(**(base | kw))  # type: ignore[arg-type]


def test_starttls_delivery_authenticates_and_renders(server: SmtpTestServer, certs: tuple[Path, Path]) -> None:
    SmtpSink(cfg(server, certs)).send("dk-1", "EMAIL", "login_code", PAYLOAD)
    [got] = server.inbox
    assert got.encrypted and got.authenticated_as == "relay-user"
    assert got.sender == "no-reply@yapbet.test" and got.recipients == ["alice@example.org"]
    m = got.message
    assert m["Subject"] and "$" not in m["Subject"] and "1234" not in m["Subject"]
    body = m.get_payload(decode=True).decode()  # type: ignore[union-attr]
    assert "1234 5678" in body
    assert m["Auto-Submitted"] == "auto-generated" and m["Message-ID"].endswith("@yapbet.test>")
    assert "dk-1" not in str(m)  # the idempotency key is not put on the wire
    assert m.get_content_type() == "text/plain"  # no HTML, no tracking pixel
    assert "AUTH" not in server.plaintext_commands  # credentials only after STARTTLS
    assert "MAIL" not in server.plaintext_commands


def test_implicit_tls_delivery(certs: tuple[Path, Path]) -> None:
    srv = SmtpTestServer(*certs, implicit_tls=True, credentials=("relay-user", "relay-pass"))
    try:
        SmtpSink(cfg(srv, certs, security="tls")).send("dk-2", "EMAIL", "login_code", PAYLOAD)
        assert srv.inbox[0].encrypted
    finally:
        srv.close()


def test_message_id_is_stable_per_dedupe_key(server: SmtpTestServer, certs: tuple[Path, Path]) -> None:
    sink = SmtpSink(cfg(server, certs))
    sink.send("same", "EMAIL", "login_code", PAYLOAD)
    sink.send("same", "EMAIL", "login_code", PAYLOAD)
    sink.send("other", "EMAIL", "login_code", PAYLOAD)
    ids = [r.message["Message-ID"] for r in server.inbox]
    assert ids[0] == ids[1] != ids[2]


def test_untrusted_certificate_is_refused(server: SmtpTestServer, certs: tuple[Path, Path]) -> None:
    with pytest.raises(OSError):  # system trust store does not know the test CA
        SmtpSink(cfg(server, certs, ca_file=None)).send("dk", "EMAIL", "login_code", PAYLOAD)
    assert not server.inbox


def test_starttls_downgrade_is_refused(certs: tuple[Path, Path]) -> None:
    srv = SmtpTestServer(*certs, advertise_starttls=False, credentials=("relay-user", "relay-pass"))
    try:
        with pytest.raises(smtplib.SMTPNotSupportedError):
            SmtpSink(cfg(srv, certs)).send("dk", "EMAIL", "login_code", PAYLOAD)
        assert not srv.inbox
    finally:
        srv.close()


def test_wrong_credentials_are_transient(server: SmtpTestServer, certs: tuple[Path, Path]) -> None:
    with pytest.raises(smtplib.SMTPAuthenticationError):  # not a SinkPermanentError: the outbox retries
        SmtpSink(cfg(server, certs, password="nope")).send("dk", "EMAIL", "login_code", PAYLOAD)


def test_permanent_recipient_refusal_is_dead_and_temporary_is_retry(
    server: SmtpTestServer, certs: tuple[Path, Path]
) -> None:
    sink = SmtpSink(cfg(server, certs))
    server.rcpt_reply = "550 5.1.1 no such mailbox"
    with pytest.raises(SinkPermanentError):
        sink.send("dk", "EMAIL", "login_code", PAYLOAD)
    server.rcpt_reply = "451 try again later"
    with pytest.raises(smtplib.SMTPRecipientsRefused):
        sink.send("dk", "EMAIL", "login_code", PAYLOAD)


def test_timeout_is_an_error_not_a_hang(certs: tuple[Path, Path]) -> None:
    srv = SmtpTestServer(*certs, hang=True)
    try:
        with pytest.raises(OSError):  # TimeoutError
            SmtpSink(cfg(srv, certs, timeout=0.5, username=None, password=None)).send(
                "dk", "EMAIL", "login_code", PAYLOAD
            )
    finally:
        srv.close()


@pytest.mark.parametrize("to", ["", "a@b", "bad\r\nBcc: x@y.zz", "a b@example.org", "<x@example.org>"])
def test_header_injection_and_bad_addresses_are_permanent(
    to: str, server: SmtpTestServer, certs: tuple[Path, Path]
) -> None:
    with pytest.raises(SinkPermanentError):
        SmtpSink(cfg(server, certs)).send("dk", "EMAIL", "login_code", {**PAYLOAD, "to": to})
    assert not server.inbox


def test_unknown_template_is_permanent_and_in_app_is_a_noop(server: SmtpTestServer, certs: tuple[Path, Path]) -> None:
    sink = SmtpSink(cfg(server, certs))
    with pytest.raises(SinkPermanentError):
        sink.send("dk", "EMAIL", "no_such_template", PAYLOAD)
    sink.send("dk", "IN_APP", "anything", {})
    assert not server.inbox


def test_russian_template_is_utf8(server: SmtpTestServer, certs: tuple[Path, Path]) -> None:
    SmtpSink(cfg(server, certs)).send("dk-ru", "EMAIL", "login_code", {**PAYLOAD, "locale": "ru"})
    m = server.inbox[0].message
    assert m["Content-Language"] == "ru"
    assert any(ord(ch) > 127 for ch in m.get_payload(decode=True).decode())  # type: ignore[union-attr]


# --- configuration --------------------------------------------------------------------------------------------------


def _secret(tmp_path: Path, name: str, value: str) -> Path:
    p = tmp_path / name
    p.write_text(value + "\n")
    p.chmod(0o600)
    return p


def test_smtp_settings_from_secret_files(tmp_path: Path) -> None:
    env = {
        "YAPBET_ENVIRONMENT": "test", "YAPBET_OUTBOX_SINK": "smtp", "YAPBET_SMTP_HOST": "smtp.example.org",
        "YAPBET_SMTP_FROM": "no-reply@yapbet.test",
        "YAPBET_SMTP_USERNAME_FILE": str(_secret(tmp_path, "u", "relay-user-xyz")),
        "YAPBET_SMTP_PASSWORD_FILE": str(_secret(tmp_path, "p", "relay-pass-xyz")),
    }  # fmt: skip
    s = load_settings(env)
    assert s.smtp is not None and s.smtp.port == 587 and s.smtp.security == "starttls"
    assert "relay-pass-xyz" not in repr(s) and "relay-user-xyz" not in repr(s)
    assert Path(env["YAPBET_SMTP_PASSWORD_FILE"]) in s.secret_files()
    assert make_sink("smtp", None, production=False, smtp=s.smtp).name == "smtp"
    assert load_settings(env | {"YAPBET_SMTP_SECURITY": "tls"}).smtp.port == 465  # type: ignore[union-attr]


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"YAPBET_SMTP_HOST": ""}, "YAPBET_SMTP_HOST"),
        ({"YAPBET_SMTP_FROM": "not an address"}, "YAPBET_SMTP_FROM"),
        ({"YAPBET_SMTP_SECURITY": "ssl3"}, "YAPBET_SMTP_SECURITY"),
        ({"YAPBET_SMTP_PASSWORD_FILE": ""}, "together"),
        ({"YAPBET_SMTP_SECURITY": "none", "YAPBET_ENVIRONMENT": "production"}, "not allowed in production"),
    ],
)
def test_smtp_settings_are_validated(tmp_path: Path, change: dict[str, str], message: str) -> None:
    env = {
        "YAPBET_ENVIRONMENT": "test", "YAPBET_OUTBOX_SINK": "smtp", "YAPBET_SMTP_HOST": "smtp.example.org",
        "YAPBET_SMTP_FROM": "no-reply@yapbet.test",
        "YAPBET_SMTP_USERNAME_FILE": str(_secret(tmp_path, "u", "u")),
        "YAPBET_SMTP_PASSWORD_FILE": str(_secret(tmp_path, "p", "p")),
    } | change  # fmt: skip
    with pytest.raises(ConfigError, match=message):
        load_settings(env)


def test_production_refuses_log_and_file_sinks_and_needs_credentials(tmp_path: Path) -> None:
    prod = {"YAPBET_ENVIRONMENT": "production"}
    with pytest.raises(ValueError, match="not available in production"):
        make_sink("log", None, production=True)
    with pytest.raises(ConfigError, match="credentials"):
        load_settings(prod | {"YAPBET_OUTBOX_SINK": "smtp", "YAPBET_SMTP_HOST": "h.example.org",
                              "YAPBET_SMTP_FROM": "n@yapbet.test"})  # fmt: skip
    # the startup check of the API and the worker: the default (log) sink is not a production configuration
    settings = load_settings({"YAPBET_ENVIRONMENT": "test"})
    prod_settings = dataclasses.replace(settings, environment=Environment.PRODUCTION)
    with pytest.raises(ConfigError):
        require_app_secrets(prod_settings)


# --- through the real outbox ----------------------------------------------------------------------------------------


@pytest.mark.db
def test_outbox_delivers_retries_and_buries_through_smtp(
    app_pool: ConnectionPool, server: SmtpTestServer, certs: tuple[Path, Path]
) -> None:
    sink = SmtpSink(cfg(server, certs))

    def enqueue(key: str, to: str) -> None:
        with transaction(app_pool, strict_lock_order=True) as tx:
            outbox.enqueue(tx, channel="EMAIL", user_id=None, template="login_code",
                           payload={**PAYLOAD, "to": to}, dedupe_key=key)  # fmt: skip

    def state(key: str) -> tuple[bool, bool, str | None]:
        with app_pool.connection() as conn:
            row = conn.execute(
                "SELECT sent_at IS NOT NULL, dead_at IS NOT NULL, last_error FROM outbox_message WHERE dedupe_key = %s",
                (key,),
            ).fetchone()
        assert row is not None
        return (row[0], row[1], row[2])

    enqueue("ok-1", "ok@example.org")
    assert outbox.dispatch_once(app_pool, sink, lease_seconds=60) == 1
    assert state("ok-1") == (True, False, None) and len(server.inbox) == 1

    server.rcpt_reply = "550 5.1.1 unknown user"  # a bounce at SMTP time: straight to dead
    enqueue("bounce-1", "gone@example.org")
    assert outbox.dispatch_once(app_pool, sink, lease_seconds=60) == 1
    assert state("bounce-1") == (False, True, "SinkPermanentError")

    server.rcpt_reply = "451 try later"  # temporary: stays pending with the error recorded
    enqueue("retry-1", "slow@example.org")
    assert outbox.dispatch_once(app_pool, sink, lease_seconds=60) == 1
    assert state("retry-1") == (False, False, "SMTPRecipientsRefused")
