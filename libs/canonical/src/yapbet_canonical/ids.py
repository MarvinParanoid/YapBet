"""Identifiers: member and account ids, key ids, anchor keys (canonical formats §3.2, §3.4, §5.12)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import re

from .hashing import TAG_ANCHOR_KEY, TAG_KEY_ID, tagged_hash

_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
ALGORITHM_ED25519 = 0x00
"""Algorithm byte of Ed25519 in ``key_id`` (§3.4)."""


def uuid16(uuid_text: str) -> bytes:
    """The 16 bytes of a UUID in network order, from its lower-case text form (§2.1)."""
    if not _UUID.fullmatch(uuid_text):
        raise ValueError(f"not a lower-case UUID: {uuid_text!r}")
    return bytes.fromhex(uuid_text.replace("-", ""))


def base32_lower(data: bytes) -> str:
    """RFC 4648 base32, lower case, without padding."""
    return base64.b32encode(data).decode("ascii").lower().rstrip("=")


def _member_id(k_member: bytes, msg: bytes) -> str:
    if len(k_member) != 32:
        raise ValueError("k_member must be 32 bytes")
    return base32_lower(hmac.new(k_member, msg, hashlib.sha256).digest()[:16])


def derive_cmid(k_member: bytes, community_id: str, user_id: str) -> str:
    """``cmid = base32(HMAC-SHA-256(k_member, "yapbet/v1/cmid" || uuid16(community) || uuid16(user))[0..16))``."""
    return _member_id(k_member, b"yapbet/v1/cmid" + uuid16(community_id) + uuid16(user_id))


def derive_pmid(k_member: bytes, market_id: str, user_id: str) -> str:
    """``pmid = base32(HMAC-SHA-256(k_member, "yapbet/v1/pmid" || uuid16(market) || uuid16(user))[0..16))``."""
    return _member_id(k_member, b"yapbet/v1/pmid" + uuid16(market_id) + uuid16(user_id))


def derive_account(k_member: bytes, user_id: str) -> str:
    """``account = base32(HMAC-SHA-256(k_member, "yapbet/v1/acct" || uuid16(user))[0..16))``."""
    return _member_id(k_member, b"yapbet/v1/acct" + uuid16(user_id))


def key_id(public_key: bytes) -> str:
    """``key_id = hex(H("YAPBET/v1/key-id", 0x00 || public_key))`` for a 32-byte Ed25519 public key (§3.4)."""
    if len(public_key) != 32:
        raise ValueError("Ed25519 public key must be 32 bytes")
    return tagged_hash(TAG_KEY_ID, bytes([ALGORITHM_ED25519]) + public_key).hex()


def anchor_key(community_id: str) -> bytes:
    """``anchor_key = H("YAPBET/v1/anchor-key", uuid16(community_id))`` (§5.12)."""
    return tagged_hash(TAG_ANCHOR_KEY, uuid16(community_id))
