"""Every case of every vector file in docs/spec/vectors/crypto/: positives reproduce every expected output,
negatives fail with exactly the expected §12 code."""

from __future__ import annotations

import time
from collections import Counter
from typing import Any

import pytest
from conftest import VECTORS_DIR, load_vector_files
from vector_runner import OPERATOR_ID, OPS, run_case

from yapbet_canonical import parse_json

EXPECTED_FILES = {
    # file: (positive, negative), from docs/spec/vectors/crypto/README.md
    "encoding.json": (19, 12),
    "records.json": (22, 11),
    "receipts.json": (12, 17),
    "log.json": (7, 18),
    "merkle.json": (18, 10),
    "padding.json": (13, 9),
    "settlement.json": (5, 10),
    "settlement-commitments.json": (4, 21),
    "keys.json": (10, 8),
    "export.json": (1, 7),
    "anchor.json": (10, 26),
    "reserve.json": (4, 11),
    "account.json": (6, 17),
    "addresses.json": (2, 10),
}
TOTAL_POSITIVE, TOTAL_NEGATIVE = 133, 187

_FILES = load_vector_files()
_CASES = [
    pytest.param(name, case, id=f"{name.removesuffix('.json')}:{case['id']}")
    for name, data in _FILES.items()
    for case in data["cases"]
]


@pytest.mark.parametrize(("file_name", "case"), _CASES)
def test_vector_case(file_name: str, case: dict[str, Any]) -> None:
    _, mismatch = run_case(case, _FILES[file_name]["context"])
    assert mismatch is None, mismatch


def test_vector_inventory_and_totals(capsys: pytest.CaptureFixture[str]) -> None:
    """All 14 files are present and the totals match the README (133 positive, 187 negative)."""
    assert sorted(_FILES) == sorted(EXPECTED_FILES), f"vector files in {VECTORS_DIR} changed"
    counts: Counter[tuple[str, bool]] = Counter()
    failures: list[str] = []
    start = time.perf_counter()
    for name, data in _FILES.items():
        for case in data["cases"]:
            assert case["op"] in OPS, f"unknown op {case['op']}"
            outcome, mismatch = run_case(case, data["context"])
            if mismatch:
                failures.append(f"{name} {mismatch}")
            counts[(name, case["expected"]["result"] == "OK")] += 1
            assert outcome.ok == (case["expected"]["result"] == "OK")
    elapsed = time.perf_counter() - start
    assert not failures, failures
    for name, (pos, neg) in EXPECTED_FILES.items():
        assert (counts[(name, True)], counts[(name, False)]) == (pos, neg), name
    pos_total = sum(c for (_, ok), c in counts.items() if ok)
    neg_total = sum(c for (_, ok), c in counts.items() if not ok)
    assert (pos_total, neg_total) == (TOTAL_POSITIVE, TOTAL_NEGATIVE)
    with capsys.disabled():
        print(
            f"\nvectors: {pos_total} positive verified, {neg_total} negative rejected with the expected code "
            f"({len(_FILES)} files, {elapsed * 1000:.0f} ms)"
        )


def test_settlement_commitment_inputs_are_the_record_vectors() -> None:
    """SCM-01/02/03 commit to the C3/C4 and terms hashes published in records.json (REC-07, -08, -09, -14)."""
    rec = {
        c["id"]: c["expected"]["hash"]
        for c in _FILES["records.json"]["cases"]
        if c["op"] == "record_hash" and c["expected"]["result"] == "OK"
    }
    scm = {c["id"]: c["input"] for c in _FILES["settlement-commitments.json"]["cases"]}
    assert (scm["SCM-01"]["first_hash"], scm["SCM-01"]["second_hash"]) == (rec["REC-08"], rec["REC-09"])
    assert scm["SCM-02"]["first_hash"] == rec["REC-14"]
    assert scm["SCM-03"]["first_hash"] == rec["REC-07"]


def test_operator_id_matches_vectors() -> None:
    assert _FILES["keys.json"]["context"]["operator_id"] == OPERATOR_ID


def test_vector_files_contain_no_numbers() -> None:
    """The vector files themselves are in the profile (README: they contain no JSON numbers)."""
    for f in sorted(VECTORS_DIR.glob("*.json")):
        parse_json(f.read_bytes())
