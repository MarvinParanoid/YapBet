"""Tagged hashing and record hashes (canonical formats §4.1-§4.3)."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping

from .encoding import canonicalize
from .errors import ErrorCode, fail

TAG_LOG_PAYLOAD = "YAPBET/v1/log-payload"
TAG_KEY_ID = "YAPBET/v1/key-id"
TAG_ANCHOR_KEY = "YAPBET/v1/anchor-key"
TAG_DUMMY_LEAF = "YAPBET/v1/dummy-leaf"
TAG_SIGNATURE = "YAPBET/v1/signature"
ZERO_HASH = "0" * 64
"""``prev_hash`` of log entry 0 and of the first audit entry: 64 zeros."""

_SCHEMA_ID = re.compile(r"yapbet\.([a-z][a-z-]*)/([1-9][0-9]*)")


def sha256(data: bytes) -> bytes:
    """Plain SHA-256 (FIPS 180-4) via ``hashlib``."""
    return hashlib.sha256(data).digest()


def tagged_hash(tag: str, msg: bytes) -> bytes:
    """``H(tag, msg) = SHA-256(u8(len(tag)) || tag || msg)`` with an ASCII tag of 1...255 bytes (§4.1)."""
    t = tag.encode("ascii")
    if not 0 < len(t) < 256:
        raise ValueError("tag must be 1...255 ASCII bytes")
    return hashlib.sha256(bytes([len(t)]) + t + msg).digest()


SETTLEMENT_INPUT_TAG = "YAPBET/v1/settlement-input"
CHALLENGE_SETTLEMENT_INPUT_TAG = "YAPBET/v1/challenge-settlement-input"


def _hash32(value: bytes, name: str) -> bytes:
    if len(value) != 32:
        raise ValueError(f"{name} must be a 32-byte hash")
    return value


def settlement_input_commitment(checkpoint_hash: bytes, resolution_hash: bytes) -> bytes:
    """Input commitment of a market settlement (§5.6a, M1.3 definition):
    ``H("YAPBET/v1/settlement-input", checkpoint_hash ‖ resolution_hash)`` (C3, C4)."""
    msg = _hash32(checkpoint_hash, "checkpoint_hash") + _hash32(resolution_hash, "resolution_hash")
    return tagged_hash(SETTLEMENT_INPUT_TAG, msg)


def challenge_settlement_input_commitment(terms_hash: bytes, outcome_entry_hash: bytes) -> bytes:
    """Input commitment of a challenge settlement (§5.8a, M1.3 definition):
    ``H("YAPBET/v1/challenge-settlement-input", terms_hash ‖ entry_hash)`` where ``entry_hash`` is the log entry that
    fixed the settled outcome (``CHALLENGE_OUTCOME_PROPOSED`` in M1.3)."""
    msg = _hash32(terms_hash, "terms_hash") + _hash32(outcome_entry_hash, "outcome_entry_hash")
    return tagged_hash(CHALLENGE_SETTLEMENT_INPUT_TAG, msg)


_HEX32 = re.compile(r"[0-9a-f]{64}")
SETTLEMENT_COMMITMENT_KINDS = ("MARKET", "CHALLENGE")


def _hex32(value: object, name: str) -> bytes:
    if not isinstance(value, str) or not _HEX32.fullmatch(value):
        raise fail(ErrorCode.E_BAD_VALUE, f"{name}: 64 lower-case hex digits (32 bytes) required")
    return bytes.fromhex(value)


def verify_settlement_commitment(kind: object, first_hash: object, second_hash: object, commitment: object) -> bytes:
    """Check a claimed settlement ``input_commitment`` (§5.6a market, §5.8a challenge) against its two inputs.

    ``first_hash``/``second_hash`` are ``checkpoint_hash``/``resolution_hash`` (MARKET) or ``terms_hash``/
    ``entry_hash`` of ``CHALLENGE_OUTCOME_PROPOSED`` (CHALLENGE), each 64 lower-case hex digits (32 raw bytes in the
    message, in this order). A kind other than MARKET/CHALLENGE or a malformed hash raises ``E_BAD_VALUE``; a
    commitment that differs from the recomputed tagged hash raises ``E_HASH_MISMATCH``. Returns the commitment.
    """
    if kind not in SETTLEMENT_COMMITMENT_KINDS:
        raise fail(ErrorCode.E_BAD_VALUE, f"kind {kind!r}")
    a, b = _hex32(first_hash, "first_hash"), _hex32(second_hash, "second_hash")
    claimed = _hex32(commitment, "commitment")
    fn = settlement_input_commitment if kind == "MARKET" else challenge_settlement_input_commitment
    got = fn(a, b)
    if got != claimed:
        raise fail(ErrorCode.E_HASH_MISMATCH, f"{kind} input_commitment")
    return got


def tag_for_schema(schema: str) -> str:
    """Tag of a record type: ``"yapbet.<name>/<n>"`` -> ``"YAPBET/v<n>/<name>"`` (§4.2).

    A string that is not a schema id raises ``E_SCHEMA_MISMATCH``.
    """
    m = _SCHEMA_ID.fullmatch(schema)
    if not m:
        raise fail(ErrorCode.E_SCHEMA_MISMATCH, schema)
    return f"YAPBET/v{m[2]}/{m[1]}"


def record_hash(record: Mapping[str, object]) -> bytes:
    """``record_hash(r) = H(tag(r.schema), JCS(r))`` over the complete record (§4.3).

    Only the value profile is checked here; use :func:`yapbet_canonical.records.check_record` (or
    :func:`yapbet_canonical.records.hash_record`) to validate the structure against an expected schema first.
    """
    schema = record.get("schema")
    if not isinstance(schema, str):
        raise fail(ErrorCode.E_SCHEMA_MISMATCH, "record without schema")
    return tagged_hash(tag_for_schema(schema), canonicalize(dict(record)))


def payload_hash(payload: Mapping[str, object]) -> bytes:
    """``H("YAPBET/v1/log-payload", JCS(payload))`` of a log payload (§6.1)."""
    return tagged_hash(TAG_LOG_PAYLOAD, canonicalize(dict(payload)))
