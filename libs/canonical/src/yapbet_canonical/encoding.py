"""Canonical encoding: strict JSON parsing, the value profile and JCS (canonical formats §2).

The canonical bytes of a value are ``JCS(value)`` per RFC 8785, produced by the ``rfc8785`` package. Around it
this module enforces the YapBet profile: only objects, arrays, strings, ``true``, ``false`` and ``null`` (no number
token anywhere, ``E_JSON_NUMBER``); strings and member names are Unicode scalar values (``E_INVALID_UNICODE``)
in NFC (``E_NOT_NFC``); duplicate member names are rejected at parse time (``E_DUPLICATE_KEY``).
"""

from __future__ import annotations

import json
import unicodedata
from collections.abc import Iterable
from typing import Any, NoReturn, cast

import rfc8785

from .errors import ErrorCode, VerificationError, fail

type JsonValue = bool | str | list[JsonValue] | dict[str, JsonValue] | None
"""A JSON value of the profile (§2.1). Integers are decimal strings; there are no numbers."""

type Record = dict[str, Any]
"""A record that passed structure validation (§2.3). Field access is checked by the validator, not by mypy."""


def _object_pairs(pairs: Iterable[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise fail(ErrorCode.E_DUPLICATE_KEY, k)
        out[k] = v
    return out


def _number(token: str) -> NoReturn:
    raise fail(ErrorCode.E_JSON_NUMBER, token)


def parse_json(text: str | bytes) -> JsonValue:
    """Parse JSON text strictly (§2.6) without applying the profile checks.

    Rejects duplicate member names (``E_DUPLICATE_KEY``), every number token including ``NaN``/``Infinity``
    (``E_JSON_NUMBER``), trailing data and any other syntax error (``E_JSON_SYNTAX``). Escaped unpaired
    surrogates stay visible in the result so that :func:`check_profile` can reject them. ``bytes`` must be
    UTF-8 without a byte order mark.
    """
    if isinstance(text, bytes):
        try:
            text = text.decode("utf-8")
        except UnicodeDecodeError:
            raise fail(ErrorCode.E_JSON_SYNTAX, "not UTF-8") from None
    try:
        value: JsonValue = json.loads(
            text,
            object_pairs_hook=_object_pairs,
            parse_int=_number,
            parse_float=_number,
            parse_constant=_number,
        )
    except VerificationError:
        raise
    except (ValueError, RecursionError) as e:
        raise fail(ErrorCode.E_JSON_SYNTAX, str(e)) from None
    return value


def _check_str(s: str, path: str) -> None:
    try:
        s.encode("utf-8")
    except UnicodeEncodeError:
        raise fail(ErrorCode.E_INVALID_UNICODE, path) from None
    if not unicodedata.is_normalized("NFC", s):
        raise fail(ErrorCode.E_NOT_NFC, path)


def check_profile(value: object, path: str = "$") -> None:
    """Check the value profile (§2.1, §2.2) over an already parsed value.

    Allowed: ``dict`` with ``str`` keys, ``list``, ``str``, ``bool`` and ``None``. A Python ``int`` or ``float``
    is a number token (``E_JSON_NUMBER``); any other type is ``E_BAD_VALUE``. Strings and member names must be
    valid Unicode (``E_INVALID_UNICODE``) in NFC (``E_NOT_NFC``).
    """
    if value is None or isinstance(value, bool):
        return
    if isinstance(value, (int, float)):
        raise fail(ErrorCode.E_JSON_NUMBER, path)
    if isinstance(value, str):
        _check_str(value, path)
        return
    if isinstance(value, list):
        for i, x in enumerate(value):
            check_profile(x, f"{path}[{i}]")
        return
    if isinstance(value, dict):
        for k, x in value.items():
            if not isinstance(k, str):
                raise fail(ErrorCode.E_BAD_VALUE, f"{path}.<key>")
            _check_str(k, f"{path}.<key>")
            check_profile(x, f"{path}.{k}")
        return
    raise fail(ErrorCode.E_BAD_VALUE, path)


def canonicalize(value: object) -> bytes:
    """``JCS(value)`` (RFC 8785, via ``rfc8785``) after the profile checks of :func:`check_profile`."""
    check_profile(value)
    return rfc8785.dumps(cast(Any, value))


def parse_canonical_value(text: str | bytes) -> JsonValue:
    """Strict parse plus profile checks: the first two stages of every procedure (§2.6, §10)."""
    value = parse_json(text)
    check_profile(value)
    return value
