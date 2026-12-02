"""YapBet canonical formats (docs/spec/canonical-formats.md): encoding, hashing, ids, signatures, Merkle trees,
anchor memos, record validation and the verification procedures of §10.

Pure library: no I/O, no database, no network, no key storage. Signing (:class:`TestSigner`) is for tests and
tools only.
"""

from __future__ import annotations

from .address import ADDRESS_HRP, encode_address, parse_address, yapchain_account_id
from .anchor import AnchorMemo, decode_anchor_memo, encode_anchor_memo, period_end
from .encoding import (
    MAX_SAFE_INTEGER,
    JsonValue,
    Record,
    canonicalize,
    canonicalize_request_body,
    check_profile,
    check_request_body_profile,
    parse_canonical_value,
    parse_json,
)
from .errors import ErrorCode, Outcome, VerificationError, run_check
from .hashing import (
    CHALLENGE_SETTLEMENT_INPUT_TAG,
    SETTLEMENT_INPUT_TAG,
    ZERO_HASH,
    challenge_settlement_input_commitment,
    payload_hash,
    record_hash,
    settlement_input_commitment,
    sha256,
    tag_for_schema,
    tagged_hash,
    verify_settlement_commitment,
)
from .ids import anchor_key, derive_account, derive_cmid, derive_pmid, key_id, uuid16
from .keys import KeyTimeline, TimelineKey
from .merkle import (
    PaddedTree,
    build_padded_tree,
    dummy_item_hashes,
    inclusion_path,
    is_padded_size,
    merkle_root,
    padded_item_hashes,
    padded_size,
    verify_inclusion_path,
)
from .records import (
    SCHEMA_IDS,
    build_log_item,
    build_payload,
    build_record,
    check_envelope,
    check_record,
    decode_record,
    encode_record,
    entry_hash,
    hash_record,
    validate_record,
)
from .settlement import SettlementSummary, compute_settlement
from .signing import TestSigner, ed25519_verify, signed_bytes, verify_record_signature

__version__ = "0.1.0"

__all__ = [
    "ADDRESS_HRP",
    "CHALLENGE_SETTLEMENT_INPUT_TAG",
    "MAX_SAFE_INTEGER",
    "SCHEMA_IDS",
    "SETTLEMENT_INPUT_TAG",
    "ZERO_HASH",
    "AnchorMemo",
    "ErrorCode",
    "JsonValue",
    "KeyTimeline",
    "Outcome",
    "PaddedTree",
    "Record",
    "SettlementSummary",
    "TestSigner",
    "TimelineKey",
    "VerificationError",
    "anchor_key",
    "build_log_item",
    "build_padded_tree",
    "build_payload",
    "build_record",
    "canonicalize",
    "canonicalize_request_body",
    "challenge_settlement_input_commitment",
    "check_envelope",
    "check_profile",
    "check_record",
    "check_request_body_profile",
    "compute_settlement",
    "decode_anchor_memo",
    "decode_record",
    "derive_account",
    "derive_cmid",
    "derive_pmid",
    "dummy_item_hashes",
    "ed25519_verify",
    "encode_address",
    "encode_anchor_memo",
    "encode_record",
    "entry_hash",
    "hash_record",
    "inclusion_path",
    "is_padded_size",
    "key_id",
    "merkle_root",
    "padded_item_hashes",
    "padded_size",
    "parse_address",
    "parse_canonical_value",
    "parse_json",
    "payload_hash",
    "period_end",
    "record_hash",
    "run_check",
    "settlement_input_commitment",
    "sha256",
    "signed_bytes",
    "tag_for_schema",
    "tagged_hash",
    "uuid16",
    "validate_record",
    "verify_inclusion_path",
    "verify_record_signature",
    "verify_settlement_commitment",
    "yapchain_account_id",
]
