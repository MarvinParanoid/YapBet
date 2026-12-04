"""A small local SMTP test server (STARTTLS, implicit TLS, AUTH PLAIN/LOGIN, scripted refusals) for the e-mail
transport tests (M1.9 A1). It runs in a thread on 127.0.0.1 with a throw-away self-signed certificate; nothing leaves
the machine. Behaviour knobs are plain attributes the test sets before a delivery."""

from __future__ import annotations

import base64
import contextlib
import datetime
import socket
import ssl
import threading
from dataclasses import dataclass, field
from email import message_from_bytes
from email.message import Message
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID


def make_certificate(directory: Path) -> tuple[Path, Path]:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
        .sign(key, hashes.SHA256())
    )
    cert_path, key_path = directory / "cert.pem", directory / "key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    return cert_path, key_path


@dataclass
class Received:
    sender: str
    recipients: list[str]
    message: Message
    authenticated_as: str | None
    encrypted: bool


@dataclass
class SmtpTestServer:
    cert: Path
    key: Path
    implicit_tls: bool = False
    credentials: tuple[str, str] | None = None
    rcpt_reply: str = "250 ok"  # e.g. "550 no such user" or "451 try later"
    data_reply: str = "250 queued"
    hang: bool = False  # accept the connection, never answer (timeout test)
    advertise_starttls: bool = True
    inbox: list[Received] = field(default_factory=list)
    plaintext_commands: list[str] = field(default_factory=list)
    port: int = 0

    def __post_init__(self) -> None:
        self._sock = socket.socket()
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(8)
        self.port = self._sock.getsockname()[1]
        self._ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self._ctx.load_cert_chain(self.cert, self.key)
        self._stop = False
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._stop = True
        with contextlib.suppress(OSError):
            socket.create_connection(("127.0.0.1", self.port), timeout=1).close()
        self._sock.close()

    def _serve(self) -> None:
        while not self._stop:
            try:
                conn, _ = self._sock.accept()
            except OSError:
                return
            threading.Thread(target=self._session, args=(conn,), daemon=True).start()

    def _session(self, raw: socket.socket) -> None:  # noqa: PLR0912 - a linear protocol script
        raw.settimeout(10)
        conn: socket.socket = raw
        encrypted = False
        try:
            if self.implicit_tls:
                conn = self._ctx.wrap_socket(raw, server_side=True)
                encrypted = True
            if self.hang:
                threading.Event().wait(5)
                return
            f = conn.makefile("rwb", buffering=0)

            def say(line: str) -> None:
                f.write(line.encode() + b"\r\n")

            say("220 localhost test ESMTP")
            sender, rcpts, user = "", [], None
            while True:
                raw_line = f.readline()
                if not raw_line:
                    return
                line = raw_line.decode().rstrip("\r\n")
                if not encrypted:
                    self.plaintext_commands.append(line.split(" ", 1)[0].upper())
                cmd = line.upper()
                if cmd.startswith("EHLO"):
                    ext = ["250-localhost", "250-SIZE 1000000"]
                    if self.advertise_starttls and not encrypted:
                        ext.append("250-STARTTLS")
                    if self.credentials and (encrypted or self.implicit_tls):
                        ext.append("250-AUTH PLAIN LOGIN")
                    ext.append("250 8BITMIME")
                    for e in ext:
                        say(e)
                elif cmd == "STARTTLS":
                    say("220 go ahead")
                    f.close()
                    conn = self._ctx.wrap_socket(conn, server_side=True)
                    f = conn.makefile("rwb", buffering=0)
                    encrypted = True
                elif cmd.startswith("AUTH PLAIN"):
                    _, _, user_pass = base64.b64decode(line.split(" ", 2)[2]).decode().split("\0")
                    ok = self.credentials is not None and base64.b64decode(line.split(" ", 2)[2]).decode().split("\0")[
                        1:
                    ] == list(self.credentials)
                    user = self.credentials[0] if ok else None
                    say("235 ok" if ok else "535 bad credentials")
                    del user_pass
                elif cmd.startswith("MAIL FROM"):
                    sender = line.split(":", 1)[1].strip().split()[0].strip("<>")
                    rcpts = []
                    say("250 ok")
                elif cmd.startswith("RCPT TO"):
                    reply = self.rcpt_reply
                    if reply.startswith("250"):
                        rcpts.append(line.split(":", 1)[1].strip().strip("<>"))
                    say(reply)
                elif cmd == "DATA":
                    say("354 end with <CRLF>.<CRLF>")
                    chunks = []
                    while True:
                        data_line = f.readline()
                        if data_line in {b".\r\n", b""}:
                            break
                        chunks.append(data_line[1:] if data_line.startswith(b"..") else data_line)
                    if self.data_reply.startswith("250"):
                        self.inbox.append(
                            Received(sender, rcpts, message_from_bytes(b"".join(chunks)), user, encrypted)
                        )
                    say(self.data_reply)
                elif cmd == "QUIT":
                    say("221 bye")
                    return
                elif cmd in {"RSET", "NOOP"}:
                    say("250 ok")
                else:
                    say("502 not implemented")
        except OSError, ssl.SSLError:
            return
        finally:
            with contextlib.suppress(OSError):
                conn.close()
