# ruff: noqa: F811
"""M1.7 stream B: crash and restart (contracts §5.3, T-CRASH): every transition is one database transaction, so a crash at any
named failpoint leaves nothing, and the restart ends in exactly one terminal posting — never a second settlement, refund
or release, never a receipt without its effect. The failpoints (``failpoints.py``; test environment only) sit between the
release posting and the log entry (H3/H4/H5), between the refund and the status update of a mutual cancel (H6) and between
the settlement and the status/log entry (H9, H11, H15); the gap between the settlement's posting and its row is a
wrapper around the ledger's ``settle_escrow``. One test kills a real ``yapbet-worker`` with SIGKILL."""

from __future__ import annotations

import signal
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from tests.challenges.b_support import (
    accepted,
    bw,  # noqa: F401 - the fixture
    cancel_consent,
    closed,
    ledger,
    receipts_of,
    status_of,
)
from tests.challenges.support import create, disagree_stand_in, pair, propose
from tests.markets.world import DAY, YAP, World
from tests.support import procs
from yapbet import failpoints
from yapbet.challenges import exits
from yapbet.failpoints import FailpointError
from yapbet.ledger import settlement

pytestmark = pytest.mark.db

A, C, F = 1_000_000, 600_000, 250_000
TERMINAL = ("CHALLENGE_RELEASE", "REFUND", "SETTLEMENT")


@pytest.fixture
def failpoint() -> Iterator[Any]:
    def arm(spec: str) -> None:
        failpoints.configure(spec, enabled=True)

    yield arm
    failpoints.configure("", enabled=False)


def _state(w: World, chid: str) -> dict[str, Any]:
    return {
        "status": status_of(w, chid),
        "postings": [k for k, _ in ledger(w, chid)],
        "settlements": w.scalar("SELECT count(*) FROM settlement WHERE challenge_id = %s", UUID(chid)),
        "settled_entries": w.scalar(
            "SELECT count(*) FROM log_entry WHERE entry_type = 'CHALLENGE_SETTLED' AND source_id = %s", UUID(chid)
        ),
        "log": w.scalar("SELECT count(*) FROM log_entry"),
        "receipts": len(receipts_of(w, chid)),
        "balances": (w.balance(w.members["Bob"]), w.balance(w.members["Carol"])),
    }


def _terminal_postings(w: World, chid: str) -> int:
    return sum(1 for k, _ in ledger(w, chid) if k in ("REFUND", "SETTLEMENT")) + sum(
        1 for k, _ in ledger(w, chid) if k == "CHALLENGE_RELEASE"
    )


def test_crash_between_the_release_posting_and_the_log_entry_h3_h4(bw: World, failpoint: Any) -> None:
    w = bw
    p = pair(w)
    for who, actor, fn in (("decline", p.opponent, exits.decline), ("withdraw", p.proposer, exits.withdraw)):
        chid = str(create(w, p.proposer, p.cid, p.opponent, a=A, c=C)["challenge_id"])
        before = _state(w, chid)
        failpoint("challenge.release.after_posting=raise")
        with pytest.raises(FailpointError), w.tx() as tx:
            fn(tx, w.ctx, challenge_id=UUID(chid), user_id=actor.user_id)
        assert _state(w, chid) == before and before["status"] == "OPEN", who  # nothing survived the crash
        failpoint("")
        with w.tx() as tx:
            fn(tx, w.ctx, challenge_id=UUID(chid), user_id=actor.user_id)  # the restarted request
        assert _terminal_postings(w, chid) == 1 and status_of(w, chid) in ("DECLINED", "WITHDRAWN")
    assert w.balance(p.proposer) == 100 * YAP


def test_crash_between_the_release_and_the_log_entry_of_an_expiry_h5(bw: World, failpoint: Any) -> None:
    w = bw
    p = pair(w)
    chid = str(create(w, p.proposer, p.cid, p.opponent, a=A, c=C)["challenge_id"])
    before = _state(w, chid)
    w.advance_clock(3600 + 1)
    failpoint("challenge.expire.after_release=raise")
    with pytest.raises(FailpointError):
        w.run_worker()
    assert _state(w, chid) == before  # no release, no entry, no receipt
    failpoint("")
    assert w.run_worker() == 1 and w.run_worker() == 0
    assert _terminal_postings(w, chid) == 1 and status_of(w, chid) == "EXPIRED"
    assert len(receipts_of(w, chid)) == 2  # creation + the release receipt, once


def test_crash_between_the_refund_and_the_status_of_a_mutual_cancel_h6(bw: World, failpoint: Any) -> None:
    w = bw
    p = pair(w)
    s = accepted(p, a=100_000, c=70_000, f=40_000)
    assert cancel_consent(p.proposer, s.chid).status_code == 200
    before = _state(w, s.chid)
    failpoint("challenge.cancel.after_refund=raise")
    with pytest.raises(FailpointError), w.tx() as tx:
        exits.consent_to_cancel(tx, w.ctx, challenge_id=UUID(s.chid), user_id=p.opponent.user_id)
    assert _state(w, s.chid) == before and "REFUND" not in before["postings"]  # the second consent rolled back too
    assert w.scalar("SELECT count(*) FROM challenge_cancel_consent WHERE challenge_id = %s", UUID(s.chid)) == 1
    failpoint("")
    assert cancel_consent(p.opponent, s.chid).json()["data"]["status"] == "CANCELLED_MUTUAL"
    assert [k for k, _ in ledger(w, s.chid)].count("REFUND") == 1
    assert cancel_consent(p.opponent, s.chid).status_code == 409  # a repeat: terminal, nothing new
    assert [k for k, _ in ledger(w, s.chid)].count("REFUND") == 1


def _h9(w: World, p: Any) -> tuple[str, str, Any]:
    s = closed(p, a=A, c=C, f=F)
    w.advance_clock(14 * DAY)
    return s.chid, "H9", None


def _h11(w: World, p: Any) -> tuple[str, str, Any]:
    s = closed(p, a=A, c=C, f=F)
    assert propose(p.proposer, s.chid, "NO").status_code == 200
    w.advance_clock(2 * DAY)
    return s.chid, "H11", None


def _h15(w: World, p: Any) -> tuple[str, str, Any]:
    s = closed(p, a=A, c=C, f=F)
    assert propose(p.proposer, s.chid, "YES").status_code == 200
    disagree_stand_in(p, s.chid, disputer=p.opponent, decider=p.third)
    w.advance_clock(3 * DAY + 60)
    return s.chid, "H15", None


@pytest.mark.parametrize("path", [_h9, _h11, _h15], ids=["H9", "H11", "H15"])
def test_crash_around_the_settlement_leaves_exactly_one_terminal_posting(
    bw: World, failpoint: Any, path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = bw
    p = pair(w)
    chid, _name, _ = path(w, p)
    before = _state(w, chid)
    assert before["status"] != "SETTLED"
    # (1) after the settlement posting and row, before the status update and the CHALLENGE_SETTLED entry
    failpoint("challenge.settle.after_settlement=raise")
    with pytest.raises(FailpointError):
        w.run_worker()
    failpoint("")
    assert _state(w, chid) == before
    # (2) between the posting and the settlement row (a wrapper around the ledger's settle_escrow)
    real = settlement.settle_escrow

    def crash_after_posting(*a: Any, **kw: Any) -> Any:
        real(*a, **kw)
        raise FailpointError("after the settlement posting")

    with monkeypatch.context() as mp:
        mp.setattr(settlement, "settle_escrow", crash_after_posting)
        with pytest.raises(FailpointError):
            w.run_worker()
    assert _state(w, chid) == before
    # the restart settles once; a second and third run change nothing
    assert w.run_worker() == 1
    after = _state(w, chid)
    assert after["status"] == "SETTLED" and after["settlements"] == 1 and after["settled_entries"] == 1
    assert [k for k in after["postings"] if k in ("REFUND", "SETTLEMENT")] != [] and (
        sum(1 for k in after["postings"] if k in ("REFUND", "SETTLEMENT")) == 1
    )
    assert sum(1 for r in receipts_of(w, chid) if r["record"]["kind"] == "CHALLENGE") == before["receipts"] + 2
    assert w.run_worker() == 0 and w.run_worker() == 0
    assert _state(w, chid) == after
    assert w.balance(p.proposer) + w.balance(p.opponent) == 200 * YAP


def test_a_frozen_settlement_that_crashes_still_settles_once_after_the_lift(bw: World, failpoint: Any) -> None:
    from tests.challenges.support import freeze_settlement, lift_settlement  # noqa: PLC0415

    w = bw
    p = pair(w)
    chid, _, _ = _h9(w, p)
    freeze_settlement(w)
    assert w.run_worker() == 0 and status_of(w, chid) == "CLOSED"  # waits
    lift_settlement(w)
    failpoint("challenge.settle.after_settlement=raise")
    with pytest.raises(FailpointError):
        w.run_worker()
    failpoint("")
    assert w.run_worker() == 1 and w.run_worker() == 0
    assert sum(1 for k, _ in ledger(w, chid) if k == "REFUND") == 1


@pytest.mark.slow
def test_sigkill_of_the_real_worker_during_a_settlement_then_restart(bw: World, logdir: Path) -> None:
    from tests.test_processes import FAST_WORKER  # noqa: PLC0415

    w = bw
    p = pair(w)
    chid, _, _ = _h9(w, p)
    before = _state(w, chid)
    started: list[procs.Proc] = []
    try:
        w1 = procs.spawn(
            "yapbet-worker",
            w.db.env(
                **FAST_WORKER, YAPBET_WORKER_ID="b-killed", YAPBET_FAILPOINTS="challenge.settle.after_settlement=kill"
            ),
            logdir / "w1.log",
        )
        started.append(w1)
        assert w1.popen.wait(timeout=30) == -signal.SIGKILL
        assert _state(w, chid) == before  # SIGKILL after the settlement posting and row: nothing committed
        w2 = procs.spawn("yapbet-worker", w.db.env(**FAST_WORKER, YAPBET_WORKER_ID="b-restarted"), logdir / "w2.log")
        started.append(w2)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and status_of(w, chid) != "SETTLED":
            time.sleep(0.1)
        assert status_of(w, chid) == "SETTLED"
        time.sleep(1.0)  # further worker passes change nothing
        after = _state(w, chid)
        assert after["settlements"] == 1 and after["settled_entries"] == 1
        assert sum(1 for k in after["postings"] if k == "REFUND") == 1
    finally:
        for proc in started:
            procs.stop(proc)
