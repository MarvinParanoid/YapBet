"""The application log-signing key (canonical formats §3.4, §4.4, §4.5; auth SEC-K1, SEC-K4; M1.3 contracts §5).

**Not a YapChain key.** This Ed25519 key signs YapBet *records* only — community-log heads, receipts and the other
signed records of canonical formats §3.4. It never signs, authorises or derives a YapChain transaction, controls no
address and holds no YAP. YapChain keys (reserve, anchor) are held by the chain gateway process alone, in encrypted
YapChain keystores; the backend never reads them (REQ-B8, D16, ``tests/test_boundaries.py``).

This module is the **only** backend module allowed to hold private-key material (import-linter: the only importer
of ``cryptography``; the narrowed module-name rule allows exactly this file). Encoding, hashing, signed bytes and
verification come from ``yapbet_canonical`` (``signed_bytes``, ``record_hash``, ``verify_record_signature``).

Key file (secret, SEC-K1: ``0400``/``0600`` in production, never in git, never logged): one line

    yapbet-log-signing-ed25519-seed-v1:<64 lower-case hex digits>

The label makes the file self-describing and prevents a YapChain keystore (a JSON document) or any other secret from
being loaded as the log-signing key by mistake. Test keys are generated at test time (``tests/support``); no key
file exists in the repository. The public part is registered once per deployment as a ``signing_key`` row by the
owner-role admin step ``yapbet-admin register-log-key`` (:func:`register_public_key`).
"""

from __future__ import annotations

import re
import secrets
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, LiteralString, Protocol

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from psycopg import Cursor
from psycopg.rows import TupleRow
from yapbet_canonical import key_id as derive_key_id
from yapbet_canonical import record_hash, signed_bytes, verify_record_signature

from yapbet.config import ConfigError, check_secret_file
from yapbet.logging import register_secret

KEY_FILE_LABEL = "yapbet-log-signing-ed25519-seed-v1:"
_LINE = re.compile(r"^yapbet-log-signing-ed25519-seed-v1:([0-9a-f]{64})$")


class Executor(Protocol):
    def execute(self, query: LiteralString, params: Any = None) -> Cursor[TupleRow]: ...


@dataclass(frozen=True)
class LogSigner:
    """The loaded application log-signing key: signs record hashes into envelopes (§4.4, §4.5)."""

    _private: Ed25519PrivateKey = field(repr=False)
    public_key: bytes
    key_id: str

    @classmethod
    def from_seed(cls, seed: bytes) -> LogSigner:
        if len(seed) != 32:
            raise ConfigError("the log-signing seed is 32 bytes")
        private = Ed25519PrivateKey.from_private_bytes(seed)
        public = private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        return cls(private, public, derive_key_id(public))

    def sign_hash(self, record_hash_bytes: bytes) -> str:
        """Hex signature over ``signed_bytes(key_id, record_hash)`` (§4.4)."""
        return self._private.sign(signed_bytes(self.key_id, record_hash_bytes)).hex()

    def envelope(self, record: Mapping[str, object]) -> dict[str, Any]:
        """``{record, key_id, signature}`` of a complete, already validated record (§4.5)."""
        rec = dict(record)
        return {"record": rec, "key_id": self.key_id, "signature": self.sign_hash(record_hash(rec))}

    def verify(self, envelope: Mapping[str, Any]) -> bool:
        """Self-check with the canonical verifier (used by tests and the startup probe)."""
        return bool(
            envelope.get("key_id") == self.key_id
            and verify_record_signature(
                self.public_key, self.key_id, str(envelope["signature"]), record_hash(dict(envelope["record"]))
            )
        )


def format_key_file(seed: bytes) -> str:
    """The file content for ``seed`` (tooling and tests write keys with this; nothing in git)."""
    if len(seed) != 32:
        raise ValueError("the log-signing seed is 32 bytes")
    return f"{KEY_FILE_LABEL}{seed.hex()}\n"


def generate_key_file(path: Path) -> LogSigner:
    """Create a new random key file (mode ``0600``, refuses to overwrite) and return its signer."""
    seed = secrets.token_bytes(32)
    with path.open("x", encoding="utf-8") as fh:
        path.chmod(0o600)
        fh.write(format_key_file(seed))
    return LogSigner.from_seed(seed)


def load_signer(path: Path, *, strict: bool) -> LogSigner:
    """Load the key file (``strict``: the SEC-K1 permission checks of production)."""
    if strict:
        check_secret_file(path)
    try:
        text = path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"log-signing key file {path} is missing or unreadable") from exc
    match = _LINE.fullmatch(text)
    if match is None:
        # never echo the content: it may be another secret (a YapChain keystore is JSON and is refused here)
        raise ConfigError(f"{path} is not a YapBet log-signing key file ({KEY_FILE_LABEL}<64 hex>)")
    register_secret(match[1])
    return LogSigner.from_seed(bytes.fromhex(match[1]))


def register_public_key(owner: Executor, signer: LogSigner, *, activated_at: datetime | None = None) -> bool:
    """Owner-role deployment step: insert the ``signing_key`` row (root key, ``LOG_SIGNING``, ``ED25519``).
    Idempotent; returns ``True`` if the row was inserted. Rotation (§3.5) is out of scope in M1.3."""
    row = owner.execute(
        """INSERT INTO signing_key (key_id, purpose, algorithm, public_key, activated_at)
           VALUES (%s, 'LOG_SIGNING', 'ED25519', %s, coalesce(%s, yb_now()))
           ON CONFLICT (key_id) DO NOTHING RETURNING key_id""",
        (signer.key_id, signer.public_key, activated_at),
    ).fetchone()
    return row is not None
