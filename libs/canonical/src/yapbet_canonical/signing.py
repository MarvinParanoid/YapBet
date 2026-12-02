"""Signed bytes, Ed25519 verification and envelopes (canonical formats §4.4, §4.5).

Ed25519 (RFC 8032, pure, no pre-hash, no context) comes from ``cryptography``. :class:`TestSigner` exists for
tests and tools only: production signing keys and their storage are not part of this library.
"""

from __future__ import annotations

from collections.abc import Mapping

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from .encoding import Record
from .hashing import TAG_SIGNATURE, record_hash
from .ids import key_id as derive_key_id

_SIG_TAG = TAG_SIGNATURE.encode("ascii")
SIGNED_BYTES_LENGTH = 84


def signed_bytes(key_id: str | bytes, record_hash_bytes: bytes) -> bytes:
    """``u8(19) || "YAPBET/v1/signature" || key_id (32 bytes) || record_hash (32 bytes)`` = 84 bytes."""
    kid = bytes.fromhex(key_id) if isinstance(key_id, str) else key_id
    if len(kid) != 32 or len(record_hash_bytes) != 32:
        raise ValueError("key_id and record_hash must be 32 bytes each")
    return bytes([len(_SIG_TAG)]) + _SIG_TAG + kid + record_hash_bytes


def ed25519_verify(public_key: bytes, signature: bytes, message: bytes) -> bool:
    """RFC 8032 Ed25519 verification (``cryptography``/OpenSSL; rejects non-canonical ``S``)."""
    try:
        Ed25519PublicKey.from_public_bytes(public_key).verify(signature, message)
    except InvalidSignature, ValueError:
        return False
    return True


def verify_record_signature(public_key: bytes, key_id: str, signature: str, record_hash_bytes: bytes) -> bool:
    """Verify a hex ``signature`` by ``key_id`` over ``signed_bytes(key_id, record_hash)``."""
    try:
        sig = bytes.fromhex(signature)
        msg = signed_bytes(key_id, record_hash_bytes)
    except ValueError:
        return False
    return ed25519_verify(public_key, sig, msg)


class TestSigner:
    """An Ed25519 signing key for **tests and tools only** (vectors, fixtures). Never for production keys."""

    __test__ = False  # not a pytest test class

    def __init__(self, seed: bytes) -> None:
        if len(seed) != 32:
            raise ValueError("Ed25519 seed must be 32 bytes")
        self._private = Ed25519PrivateKey.from_private_bytes(seed)
        self.public_key: bytes = self._private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        self.key_id: str = derive_key_id(self.public_key)

    def sign_hash(self, record_hash_bytes: bytes, as_key_id: str | None = None) -> str:
        """Hex signature over ``signed_bytes(key_id, record_hash)`` (``as_key_id`` only for negative tests)."""
        return self._private.sign(signed_bytes(as_key_id or self.key_id, record_hash_bytes)).hex()

    def envelope(self, record: Mapping[str, object], as_key_id: str | None = None) -> Record:
        """Signed envelope ``{record, key_id, signature}`` of a record (§4.5)."""
        rec = dict(record)
        return {
            "record": rec,
            "key_id": as_key_id or self.key_id,
            "signature": self.sign_hash(record_hash(rec), as_key_id),
        }
