"""The pure classification against the reconciliation fields of the ledger vectors (LED-16, LED-25, LED-01/03 shape)
and the classification rules of accounting §9.4 step 5. No database, no chain."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from yapbet_gateway.reconcile import AddressObs, Cause, Cut, OwnAttempt, RecordedTx, Snapshot, classify
from yapbet_gateway.schema import ReconcileResult

VECTORS = Path(__file__).resolve().parents[3] / "docs" / "spec" / "vectors" / "economics" / "ledger-flows.json"
HOT, COLD, ANCHOR = "hot", "cold", "anchor"


def _steps(case: str) -> list[dict[str, Any]]:
    data = json.loads(VECTORS.read_text(encoding="utf-8"))
    return next(c for c in data["cases"] if c["id"] == case)["steps"]


def _cut(h: int, hot: int, hot_nonce: int, *, cold: int = 0, anchor: int = 0) -> Cut:
    return Cut(h, 0, (AddressObs(HOT, "HOT", hot, hot_nonce, True, h), AddressObs(COLD, "COLD", cold, 0, cold > 0, h),
                      AddressObs(ANCHOR, "ANCHOR", anchor, 0, anchor > 0, h)), 1)  # fmt: skip


def _snap(c: int, mirror: int, hot_recorded: int, unposted: tuple[RecordedTx, ...] = (),
          attempts: tuple[OwnAttempt, ...] = ()) -> Snapshot:  # fmt: skip
    return Snapshot(c, mirror, {HOT: hot_recorded, COLD: 0, ANCHOR: 0}, unposted, attempts)


def _expect(step: dict[str, Any], got: Any) -> None:
    r = step["reserve_after"]
    assert got.result.value == r["reconciliation"], step["title"]
    assert got.chain_balance == r["on_chain_total"]
    assert got.mirror_balance == r["mirror"]
    assert got.explained_low == r["explained_low"]
    assert got.explained_high == r["explained_high"]


def test_led16_foreign_transaction_from_hot_is_a_shortfall_then_pass_after_the_loss() -> None:
    s = _steps("LED-16")
    _expect(s[0], classify(_cut(102, 15_000_000, 0), _snap(102, 15_000_000, 0)))
    theft = RecordedTx("aa" * 32, 103, "TRANSFER", HOT, "thief", 2_000_000, 1000, 0, True, False, own=False)
    got = classify(_cut(103, 12_999_000, 1), _snap(103, 15_000_000, 1, (theft,)))
    _expect(s[1], got)
    assert Cause.FOREIGN_TX in got.causes and [f["tx_id"] for f in got.failures if f["type"] == "foreign"]
    # RESERVE_LOSS posted: the transaction has its posting; mirror = on chain
    _expect(s[2], classify(_cut(103, 12_999_000, 1), _snap(103, 12_999_000, 1)))


def test_led25_bounds_above_the_cursor_surplus_and_an_unexplained_nonce() -> None:
    s = _steps("LED-25")
    _expect(s[0], classify(_cut(102, 30_000_000, 0), _snap(102, 30_000_000, 0)))
    # withdrawal 10 YAP: attempt 1 (fee 1 001 000) proven, attempt 2 (fee 1 000) broadcast; no ledger move at the cut
    w25 = (OwnAttempt(HOT, 0, "TRANSFER", 8_999_000, 1000, False),)
    _expect(s[1], classify(_cut(102, 30_000_000, 0), _snap(102, 30_000_000, 0, attempts=w25)))
    # H above the cursor: nonce(hot) advanced at our intent's nonce
    got = classify(_cut(103, 21_000_000, 1), _snap(102, 30_000_000, 0, attempts=w25))
    _expect(s[2], got)
    assert Cause.CURSOR_BELOW_CUT in got.causes and Cause.UNOBSERVED_NONCES in got.causes
    # the watcher records it (intent FINAL), posting not written yet: exact effect
    tx = RecordedTx("bb" * 32, 103, "TRANSFER", HOT, "user", 8_999_000, 1000, 0, True, False, own=True)
    _expect(s[3], classify(_cut(103, 21_000_000, 1), _snap(103, 30_000_000, 1, (tx,))))
    _expect(s[4], classify(_cut(103, 21_000_000, 1), _snap(103, 21_000_000, 1)))
    # an inbound transfer below the cursor the watcher missed: SURPLUS
    _expect(s[5], classify(_cut(104, 23_000_000, 1), _snap(104, 21_000_000, 1)))
    _expect(s[6], classify(_cut(104, 23_000_000, 1), _snap(104, 23_000_000, 1)))
    # above the cursor, nonce advanced with no own intent: SHORTFALL before the watcher records it
    got = classify(_cut(105, 19_999_000, 2), _snap(104, 23_000_000, 1))
    _expect(s[7], got)
    assert [f for f in got.failures if f["type"] == "unexplained_nonce"] == [
        {"type": "unexplained_nonce", "address": HOT, "nonce": 1}
    ]
    _expect(s[8], classify(_cut(105, 19_999_000, 2), _snap(105, 19_999_000, 2)))


def test_internal_transfer_without_obligation_is_foreign_and_unposted_internal_is_its_fee() -> None:
    own = RecordedTx("cc" * 32, 9, "TRANSFER", HOT, COLD, 400_000_000, 1_001_000, 0, True, True, own=True)
    got = classify(_cut(9, 98_999_000, 1, cold=400_000_000), _snap(9, 500_000_000, 1, (own,)))
    assert (got.result, got.explained_low, got.explained_high) == (
        ReconcileResult.INCONCLUSIVE,
        498_999_000,
        498_999_000,
    )
    foreign = RecordedTx("dd" * 32, 9, "TRANSFER", HOT, COLD, 400_000_000, 1000, 0, True, True, own=False)
    got = classify(_cut(9, 99_999_000, 1, cold=400_000_000), _snap(9, 500_000_000, 1, (foreign,)))
    assert got.result is ReconcileResult.SHORTFALL and Cause.FOREIGN_TX in got.causes


@pytest.mark.parametrize(
    ("chain", "mirror", "cursor", "nonce", "expected"),
    [
        (10, 10, 5, 0, ReconcileResult.PASS),
        (9, 10, 5, 0, ReconcileResult.SHORTFALL),
        (11, 10, 5, 0, ReconcileResult.SURPLUS),
        (11, 10, 4, 0, ReconcileResult.INCONCLUSIVE),  # inbound above the cursor may explain it
        (9, 10, 4, 0, ReconcileResult.SHORTFALL),  # nothing above the cursor can lower the explained low
    ],
)
def test_classification_order(chain: int, mirror: int, cursor: int, nonce: int, expected: ReconcileResult) -> None:
    got = classify(_cut(5, chain, nonce), _snap(cursor, mirror, 0))
    assert got.result is expected
    assert got.ok is {ReconcileResult.PASS: True, ReconcileResult.INCONCLUSIVE: None}.get(expected, False)


def test_stalled_chain_is_never_a_pass_and_nonce_behind_records_is_inconclusive() -> None:
    assert classify(_cut(5, 10, 0), _snap(5, 10, 0), stale=True).result is ReconcileResult.INCONCLUSIVE
    behind = classify(_cut(5, 10, 0), _snap(5, 10, 1))
    assert behind.result is ReconcileResult.INCONCLUSIVE and Cause.NONCE_BEHIND_RECORDS in behind.causes


def test_pending_attempts_with_unconsumed_nonces_contribute_nothing() -> None:
    pending = (OwnAttempt(HOT, 3, "TRANSFER", 5_000_000, 1000, False),)
    got = classify(_cut(5, 10, 3), _snap(5, 10, 3, attempts=pending))
    assert got.result is ReconcileResult.PASS
