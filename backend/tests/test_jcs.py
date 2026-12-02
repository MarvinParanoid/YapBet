"""JCS after the M1.2 move to ``libs/canonical`` (M1.2 contract §9): byte-identical to the M1.1 backend module.

The M1.1 module ``yapbet/jcs.py`` is gone; the backend uses ``yapbet_canonical``. Compatibility evidence:

1. golden values recorded with the M1.1 module before the move (``jcs_m11_golden.json``): raw JCS bytes, the
   idempotency fingerprints of the M1.1 test requests and of harder bodies (integers, non-NFC text, UTF-16 key
   order, escapes), and audit entry hashes — the new code reproduces every one;
2. a frozen copy of the M1.1 algorithm (``_m11_canonicalize``, verbatim) agrees with the new code on thousands of
   seeded random values; an audit chain written with the M1.1 algorithm verifies with the new code and a chain
   written by the new code verifies with the M1.1 algorithm;
3. the canonical-format record vectors still reproduce with the library's strict record profile.
"""

from __future__ import annotations

import hashlib
import json
import random
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool
from yapbet_canonical import VerificationError, canonicalize, canonicalize_request_body, tagged_hash

from yapbet.audit import events
from yapbet.db.tx import transaction
from yapbet.platform.idempotency import fingerprint

VECTORS = Path(__file__).resolve().parents[2] / "docs" / "spec" / "vectors" / "crypto"
GOLDEN = json.loads((Path(__file__).with_name("jcs_m11_golden.json")).read_text(encoding="utf-8"))

# --- the M1.1 algorithm, frozen (verbatim from the removed yapbet/jcs.py at b2e87f3) ---------------------------

_ESCAPES = {'"': '\\"', "\\": "\\\\", "\b": "\\b", "\t": "\\t", "\n": "\\n", "\f": "\\f", "\r": "\\r"}


class _M11Error(ValueError):
    pass


def _m11_string(value: str) -> str:
    out = ['"']
    for ch in value:
        if ch in _ESCAPES:
            out.append(_ESCAPES[ch])
        elif ord(ch) < 0x20:
            out.append(f"\\u{ord(ch):04x}")
        elif 0xD800 <= ord(ch) <= 0xDFFF:
            raise _M11Error("unpaired surrogate")
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def _m11_encode(value: Any, out: list[str]) -> None:
    if value is None:
        out.append("null")
    elif value is True:
        out.append("true")
    elif value is False:
        out.append("false")
    elif isinstance(value, str):
        out.append(_m11_string(value))
    elif isinstance(value, int):
        if abs(value) > 2**53 - 1:
            raise _M11Error("integer outside the exact ECMAScript range")
        out.append(str(value))
    elif isinstance(value, float):
        raise _M11Error("non-integral numbers are not allowed")
    elif isinstance(value, list | tuple):
        out.append("[")
        for i, item in enumerate(value):
            if i:
                out.append(",")
            _m11_encode(item, out)
        out.append("]")
    elif isinstance(value, dict):
        out.append("{")
        keys = list(value)
        if any(not isinstance(k, str) for k in keys):
            raise _M11Error("object member names must be strings")
        for i, key in enumerate(sorted(keys, key=lambda k: k.encode("utf-16-be", errors="surrogatepass"))):
            if i:
                out.append(",")
            out.append(_m11_string(key))
            out.append(":")
            _m11_encode(value[key], out)
        out.append("}")
    else:
        raise _M11Error(f"unsupported type {type(value).__name__}")


def _m11_canonicalize(value: Any) -> bytes:
    out: list[str] = []
    _m11_encode(value, out)
    return "".join(out).encode("utf-8")


def _m11_tagged_hash(tag: str, message: bytes) -> bytes:
    raw = tag.encode("ascii")
    return hashlib.sha256(bytes([len(raw)]) + raw + message).digest()


# --- 1. golden values ---------------------------------------------------------------------------------------------


def test_the_frozen_m11_algorithm_is_the_recorded_one() -> None:
    for case in GOLDEN["jcs"]:
        assert _m11_canonicalize(case["value"]).hex() == case["jcs_hex"]


@pytest.mark.parametrize("case", GOLDEN["jcs"], ids=lambda c: repr(c["value"])[:30])
def test_raw_jcs_bytes_are_unchanged(case: dict[str, Any]) -> None:
    assert canonicalize_request_body(case["value"]).hex() == case["jcs_hex"]


@pytest.mark.parametrize("case", GOLDEN["fingerprints"], ids=lambda c: c["sha256"][:12])
def test_idempotency_fingerprints_are_byte_identical(case: dict[str, Any]) -> None:
    given = dict(case["input"])
    given["query"] = [tuple(q) for q in given["query"]]
    assert fingerprint(**given).hex() == case["sha256"]


def _audit_row(stored: dict[str, Any]) -> dict[str, Any]:
    row = dict(stored)
    row["at"] = datetime.fromisoformat(row["at"])
    for name in ("actor_id", "target_id", "community_id", "request_id"):
        row[name] = None if row[name] is None else UUID(row[name])
    for name in ("ip_hash", "prev_hash"):
        row[name] = None if row[name] is None else bytes.fromhex(row[name])
    return row


@pytest.mark.parametrize("case", GOLDEN["audit"], ids=lambda c: c["row"]["action"])
def test_audit_entry_hashes_are_byte_identical(case: dict[str, Any]) -> None:
    assert events.entry_hash(_audit_row(case["row"])).hex() == case["entry_hash"]


# --- 2. the frozen algorithm against the new code ----------------------------------------------------------------

_ALPHABET = ["a", "Z", "0", " ", '"', "\\", "\n", "\x01", "\x7f", "é", "é", "日", "｡", "\U0001f600", " "]


def _random_text(rng: random.Random, n: int) -> str:
    return "".join(rng.choice(_ALPHABET) for _ in range(rng.randrange(n)))


def _random_value(rng: random.Random, depth: int = 0) -> Any:  # noqa: PLR0911 - one return per JSON type
    pick = rng.randrange(8 if depth < 3 else 5)
    if pick == 0:
        return None
    if pick == 1:
        return rng.random() < 0.5
    if pick == 2:
        return rng.choice([0, 1, -1, 2**53 - 1, -(2**53 - 1), rng.randrange(-(10**12), 10**12)])
    if pick in (3, 4):
        return _random_text(rng, 6)
    if pick == 5:
        return [_random_value(rng, depth + 1) for _ in range(rng.randrange(4))]
    if pick == 6:
        return tuple(_random_value(rng, depth + 1) for _ in range(rng.randrange(3)))
    return {_random_text(rng, 4): _random_value(rng, depth + 1) for _ in range(rng.randrange(5))}


def test_new_code_equals_the_m11_algorithm_on_random_values() -> None:
    rng = random.Random(20261202)
    for _ in range(5000):
        value = _random_value(rng)
        assert canonicalize_request_body(value) == _m11_canonicalize(value), value


@pytest.mark.parametrize("value", [1.5, 2**53, -(2**53), float("nan"), {1: "a"}, b"bytes", "\ud800"])
def test_both_reject_the_same_values(value: object) -> None:
    with pytest.raises(_M11Error):
        _m11_canonicalize(value)
    with pytest.raises(VerificationError):
        canonicalize_request_body(value)


AUDIT_NAMES = (
    "seq", "at", "actor_kind", "actor_id", "action", "target_type", "target_id", "community_id", "request_id",
    "ip_hash", "user_agent_summary", "reason", "case_id", "details", "prev_hash", "entry_hash",
)  # fmt: skip


@pytest.mark.db
def test_an_m11_written_chain_verifies_with_the_new_code(app_pool: ConnectionPool) -> None:
    """Rows hashed with the frozen M1.1 algorithm (incl. non-ASCII and non-NFC text) verify with ``events.verify``."""
    prev = bytes(32)
    with app_pool.connection() as conn:
        for seq, case in enumerate(GOLDEN["audit"], start=1):
            row = {**_audit_row(case["row"]), "seq": seq, "prev_hash": prev}
            digest = _m11_tagged_hash(events.TAG, _m11_canonicalize(events.entry_record(row)))
            conn.execute(
                """INSERT INTO audit_event (seq, at, actor_kind, actor_id, action, target_type, target_id, community_id,
                          request_id, ip_hash, user_agent_summary, reason, case_id, details, prev_hash, entry_hash)
                   VALUES (%(seq)s, %(at)s, %(actor_kind)s, %(actor_id)s, %(action)s, %(target_type)s, %(target_id)s,
                          %(community_id)s, %(request_id)s, %(ip_hash)s, %(user_agent_summary)s, %(reason)s,
                          %(case_id)s, %(details)s, %(prev_hash)s, %(entry_hash)s)""",
                {**row, "details": Jsonb(row["details"]), "entry_hash": digest},
            )
            prev = digest
        assert events.verify(conn) is None


@pytest.mark.db
def test_a_chain_written_by_the_new_code_verifies_with_the_m11_algorithm(app_pool: ConnectionPool) -> None:
    with transaction(app_pool, strict_lock_order=True) as tx:
        events.append(tx, actor_kind="SYSTEM", action="WORKER_STARTED")
        events.append(
            tx, actor_kind="STAFF", actor_id=uuid4(), action="NOTE_ADDED", reason="Grüße — é 😀", details={"k": "日"}
        )
    with app_pool.connection() as conn:
        rows = [
            dict(zip(AUDIT_NAMES, r, strict=True))
            for r in conn.execute(
                """SELECT seq, at, actor_kind, actor_id, action, target_type, target_id, community_id, request_id,
                          ip_hash, user_agent_summary, reason, case_id, details, prev_hash, entry_hash
                     FROM audit_event ORDER BY seq"""
            ).fetchall()
        ]
    assert len(rows) == 2
    prev = bytes(32)
    for row in rows:
        assert bytes(row["prev_hash"]) == prev
        row["at"] = row["at"].astimezone(UTC)
        expected = _m11_tagged_hash(events.TAG, _m11_canonicalize(events.entry_record(row)))
        assert bytes(row["entry_hash"]) == expected
        prev = expected


# --- 3. record vectors and the tagged hash -------------------------------------------------------------------------


def test_tagged_hash_construction() -> None:
    assert tagged_hash("T", b"m") == hashlib.sha256(b"\x01Tm").digest()
    assert tagged_hash(events.TAG, b"x") == _m11_tagged_hash(events.TAG, b"x")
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
            assert canonicalize_request_body(case["input"]["record"]).decode() == expected["canonical"]
            if "hash" in expected and "tag" in expected:
                assert tagged_hash(expected["tag"], expected["canonical"].encode()).hex() == expected["hash"]
            checked += 1
    assert checked > 0
