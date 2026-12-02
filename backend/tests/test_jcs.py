"""JCS profile (canonical-formats §2.4) and the tagged hash (§4.1)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from yapbet.jcs import CanonicalizationError, canonicalize, tagged_hash

VECTORS = Path(__file__).resolve().parents[2] / "docs" / "spec" / "vectors" / "crypto"


def test_sorting_by_utf16_code_units() -> None:
    # U+FF61 sorts after U+1F600 in UTF-16 (vector ENC-01's point), unlike code-point order
    assert canonicalize({"｡": "a", "\U0001f600": "b"}) == '{"\U0001f600":"b","｡":"a"}'.encode()


def test_string_escapes_follow_ecmascript() -> None:
    assert canonicalize('a"\\\b\t\n\f\r\x01\x1f/é') == b'"a\\"\\\\\\b\\t\\n\\f\\r\\u0001\\u001f/\xc3\xa9"'


def test_no_whitespace_and_nested_values() -> None:
    assert canonicalize({"b": [True, None, {"d": "x", "c": 1}], "a": False}) == (
        b'{"a":false,"b":[true,null,{"c":1,"d":"x"}]}'
    )


@pytest.mark.parametrize("value", [1.5, 2**53, float("nan"), {1: "a"}, b"bytes", "\ud800"])
def test_rejected_values(value: object) -> None:
    with pytest.raises(CanonicalizationError):
        canonicalize(value)


def test_tagged_hash_construction() -> None:
    assert tagged_hash("T", b"m") == hashlib.sha256(b"\x01Tm").digest()
    with pytest.raises(ValueError):
        tagged_hash("", b"")


def test_record_vectors_reproduce() -> None:
    """Every record vector with a canonical form and a tag reproduces byte-for-byte (crypto vectors records.json)."""
    data = json.loads((VECTORS / "records.json").read_text(encoding="utf-8"))
    checked = 0
    for case in data["cases"]:
        expected = case.get("expected", {})
        if "canonical" in expected and "record" in case.get("input", {}):
            assert canonicalize(case["input"]["record"]).decode() == expected["canonical"], case.get("name")
            if "hash" in expected and "tag" in expected:
                assert tagged_hash(expected["tag"], expected["canonical"].encode()).hex() == expected["hash"]
            checked += 1
    assert checked > 0
