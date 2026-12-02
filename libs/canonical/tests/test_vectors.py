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
    "log.json": (5, 16),
    "merkle.json": (18, 10),
    "padding.json": (13, 9),
    "settlement.json": (5, 10),
    "keys.json": (10, 8),
    "export.json": (1, 7),
    "anchor.json": (10, 26),
    "reserve.json": (4, 11),
    "account.json": (6, 17),
    "addresses.json": (2, 10),
}
TOTAL_POSITIVE, TOTAL_NEGATIVE = 127, 164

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
    """All 13 files are present and the totals match the README (127 positive, 164 negative)."""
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


def test_operator_id_matches_vectors() -> None:
    assert _FILES["keys.json"]["context"]["operator_id"] == OPERATOR_ID


def test_vector_files_contain_no_numbers() -> None:
    """The vector files themselves are in the profile (README: they contain no JSON numbers)."""
    for f in sorted(VECTORS_DIR.glob("*.json")):
        parse_json(f.read_bytes())
