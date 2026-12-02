"""JSON canonicalisation (RFC 8785, JCS) and the tagged hash of canonical-formats §2.4 and §4.1.

The canonical-format profile has no JSON numbers, so JCS reduces to: UTF-8, no whitespace, object members sorted by
UTF-16 code units, strings escaped as ECMAScript ``JSON.stringify`` does. The backend also canonicalises request
bodies for idempotency fingerprints (api.md §5 ID-2), which may contain integers; integers are serialised as
decimal digits (exact for |n| < 2^53, as in ECMAScript). Non-integral numbers are rejected: no API request field is
a float (api.md §1.3).

TODO(M1.x): replace with the shared ``libs/canonical`` package once it exists and the backend may depend on it.
"""

from __future__ import annotations

import hashlib
from typing import Any

_ESCAPES = {'"': '\\"', "\\": "\\\\", "\b": "\\b", "\t": "\\t", "\n": "\\n", "\f": "\\f", "\r": "\\r"}
_MAX_SAFE_INTEGER = 2**53 - 1


class CanonicalizationError(ValueError):
    """The value cannot be canonicalised under this profile."""


def _string(value: str) -> str:
    out = ['"']
    for ch in value:
        if ch in _ESCAPES:
            out.append(_ESCAPES[ch])
        elif ord(ch) < 0x20:
            out.append(f"\\u{ord(ch):04x}")
        elif 0xD800 <= ord(ch) <= 0xDFFF:
            raise CanonicalizationError("unpaired surrogate")
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def _utf16_key(name: str) -> bytes:
    return name.encode("utf-16-be", errors="surrogatepass")


def _encode(value: Any, out: list[str]) -> None:
    if value is None:
        out.append("null")
    elif value is True:
        out.append("true")
    elif value is False:
        out.append("false")
    elif isinstance(value, str):
        out.append(_string(value))
    elif isinstance(value, int):
        if abs(value) > _MAX_SAFE_INTEGER:
            raise CanonicalizationError("integer outside the exact ECMAScript range")
        out.append(str(value))
    elif isinstance(value, float):
        raise CanonicalizationError("non-integral numbers are not allowed")
    elif isinstance(value, list | tuple):
        out.append("[")
        for i, item in enumerate(value):
            if i:
                out.append(",")
            _encode(item, out)
        out.append("]")
    elif isinstance(value, dict):
        out.append("{")
        keys = list(value)
        if any(not isinstance(k, str) for k in keys):
            raise CanonicalizationError("object member names must be strings")
        for i, key in enumerate(sorted(keys, key=_utf16_key)):
            if i:
                out.append(",")
            out.append(_string(key))
            out.append(":")
            _encode(value[key], out)
        out.append("}")
    else:
        raise CanonicalizationError(f"unsupported type {type(value).__name__}")


def canonicalize(value: Any) -> bytes:
    out: list[str] = []
    _encode(value, out)
    return "".join(out).encode("utf-8")


def tagged_hash(tag: str, message: bytes) -> bytes:
    """``H(tag, msg) = SHA-256(u8(len(tag)) || tag || msg)`` (canonical-formats §4.1)."""
    raw = tag.encode("ascii")
    if not 1 <= len(raw) <= 255:
        raise ValueError("tag must be 1..255 ASCII bytes")
    return hashlib.sha256(bytes([len(raw)]) + raw + message).digest()
