"""Strict parsing, the value profile and JCS (canonical formats §2)."""

from __future__ import annotations

import hashlib
import json
import unicodedata
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from yapbet_canonical import (
    ErrorCode,
    VerificationError,
    canonicalize,
    challenge_settlement_input_commitment,
    check_profile,
    parse_canonical_value,
    parse_json,
    settlement_input_commitment,
)


def _code(fn: Any, *args: Any) -> ErrorCode:
    with pytest.raises(VerificationError) as ei:
        fn(*args)
    return ei.value.code


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ('{"a":1}', ErrorCode.E_JSON_NUMBER),
        ('{"a":-0.5}', ErrorCode.E_JSON_NUMBER),
        ('{"a":NaN}', ErrorCode.E_JSON_NUMBER),
        ('{"a":Infinity}', ErrorCode.E_JSON_NUMBER),
        ('{"a":"1","a":"2"}', ErrorCode.E_DUPLICATE_KEY),
        ('{"a":{"b":null,"b":null}}', ErrorCode.E_DUPLICATE_KEY),
        ('{"a":"1"} x', ErrorCode.E_JSON_SYNTAX),
        ('{"a":"1",}', ErrorCode.E_JSON_SYNTAX),
        ("", ErrorCode.E_JSON_SYNTAX),
        ("﻿{}", ErrorCode.E_JSON_SYNTAX),
        ('{"a":"\x01"}', ErrorCode.E_JSON_SYNTAX),
    ],
)
def test_parse_json_rejects(text: str, code: ErrorCode) -> None:
    assert _code(parse_json, text) == code


def test_parse_json_bytes_must_be_utf8() -> None:
    assert _code(parse_json, b'{"a":"\xff"}') == ErrorCode.E_JSON_SYNTAX
    assert parse_json('{"a":"é"}'.encode()) == {"a": "é"}


def test_lone_surrogate_survives_parse_and_fails_profile() -> None:
    v = parse_json('{"q":"\\ud800"}')
    assert _code(check_profile, v) == ErrorCode.E_INVALID_UNICODE
    assert _code(parse_canonical_value, '{"q":"\\udc00"}') == ErrorCode.E_INVALID_UNICODE


def test_profile_rejects_numbers_non_nfc_and_foreign_types() -> None:
    assert _code(check_profile, {"a": 1}) == ErrorCode.E_JSON_NUMBER
    assert _code(check_profile, [1.5]) == ErrorCode.E_JSON_NUMBER
    assert _code(check_profile, {"q": "Café"}) == ErrorCode.E_NOT_NFC
    assert _code(check_profile, {"Café": "x"}) == ErrorCode.E_NOT_NFC
    assert _code(check_profile, (1, 2)) == ErrorCode.E_BAD_VALUE
    check_profile({"a": [True, False, None, "x"]})


def test_jcs_sorts_by_utf16_code_units() -> None:
    # U+FF61 sorts after U+1F600 (surrogate pair d83d de00), vector ENC-01
    assert canonicalize({"｡": "1", "\U0001f600": "2", "a": "3"}) == ('{"a":"3","\U0001f600":"2","｡":"1"}'.encode())


def test_jcs_escaping() -> None:
    assert canonicalize({"e": '"\\\b\t\n\f\r\x01\x1f\x7f/'}) == b'{"e":"\\"\\\\\\b\\t\\n\\f\\r\\u0001\\u001f\x7f/"}'


# --------------------------------------------------------------------------------------------------------------
# Property tests: round trip, idempotence, independence of member order, agreement with a restricted oracle
# --------------------------------------------------------------------------------------------------------------
_scalar_text = st.text(alphabet=st.characters(codec="utf-8"), max_size=12).map(
    lambda s: unicodedata.normalize("NFC", s)
)
_values: st.SearchStrategy[Any] = st.recursive(
    st.none() | st.booleans() | _scalar_text,
    lambda children: st.lists(children, max_size=4) | st.dictionaries(_scalar_text, children, max_size=4),
    max_leaves=20,
)


def _oracle(v: Any) -> Any:
    if isinstance(v, dict):
        return {k: _oracle(v[k]) for k in sorted(v, key=lambda k: k.encode("utf-16-be"))}
    if isinstance(v, list):
        return [_oracle(x) for x in v]
    return v


@given(_values)
def test_canonical_round_trip(value: Any) -> None:
    c = canonicalize(value)
    back = parse_canonical_value(c)
    assert back == value
    assert canonicalize(back) == c


@given(st.dictionaries(_scalar_text, _scalar_text, max_size=6))
def test_member_order_is_irrelevant(d: dict[str, str]) -> None:
    rev = dict(reversed(list(d.items())))
    assert canonicalize(d) == canonicalize(rev)


@given(_values)
def test_matches_restricted_jcs_oracle(value: Any) -> None:
    # Without numbers, JCS = UTF-16-sorted members, no whitespace, JSON.stringify string escaping.
    expected = json.dumps(_oracle(value), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    assert canonicalize(value) == expected


def test_settlement_input_commitments_are_tagged_hashes_of_two_hashes() -> None:
    """M1.3 definitions (canonical formats §5.6a, §5.8a): tagged, length-checked, order-sensitive."""
    a, b = hashlib.sha256(b"a").digest(), hashlib.sha256(b"b").digest()

    def h(tag: str, msg: bytes) -> bytes:
        return hashlib.sha256(bytes([len(tag)]) + tag.encode() + msg).digest()

    assert settlement_input_commitment(a, b) == h("YAPBET/v1/settlement-input", a + b)
    assert challenge_settlement_input_commitment(a, b) == h("YAPBET/v1/challenge-settlement-input", a + b)
    assert settlement_input_commitment(a, b) != settlement_input_commitment(b, a)
    assert settlement_input_commitment(a, b) != challenge_settlement_input_commitment(a, b)
    assert settlement_input_commitment(a, b) != hashlib.sha256(a + b).digest()
    with pytest.raises(ValueError, match="32-byte"):
        settlement_input_commitment(a[:31], b)
