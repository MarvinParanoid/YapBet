# ruff: noqa: F811
"""M1.7 stream B: the exits that need a party — decline (H3), withdraw (H4) and mutual cancel (H6) — through the API on
PostgreSQL 18: postings, log entries, receipts, refusals, idempotency, the freeze rule of D92, races (decline vs accept
vs withdraw vs expiry, consent vs close, both consents at once) and the exact microsecond boundaries. Expected figures are
computed in the tests (contracts §4: ``A = floor(a·F/c)`` recomputed, CH-E05, CH-E06 and CH-E08 inputs)."""

from __future__ import annotations

import threading
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest

from tests.challenges.b_support import (
    accepted,
    at,
    bw,  # noqa: F401 - the fixture
    cancel_consent,
    decline,
    freeze_error,
    ledger,
    log_entries,
    matched,
    problem,
    receipt_source,
    receipts_of,
    status_of,
    verified,
    withdraw,
)
from tests.challenges.support import advance_to, create, due, freeze_settlement, lift_settlement, pair
from tests.communities.b_support import wait_for_lock_waiter
from tests.markets.a_support import hold_open, in_thread
from tests.markets.world import YAP, World
from yapbet.challenges import core, exits, lifecycle
from yapbet.errors import InvalidState

pytestmark = pytest.mark.db

A, C = 400_000, 100_000  # CH-E05 / CH-E06: decline and withdraw release a in full
E08 = (100_000, 70_000, 40_000)  # CH-E08: A = 57 142, released at acceptance 42 858


def _open(w: World, p: Any, *, a: int = A, c: int = C, **kw: Any) -> str:
    return str(create(w, p.proposer, p.cid, p.opponent, a=a, c=c, **kw)["challenge_id"])


def _settlement_rows(w: World, chid: str) -> int:
    return int(w.scalar("SELECT count(*) FROM settlement WHERE challenge_id = %s", UUID(chid)))


def _escrow(w: World, chid: str) -> int:
    return int(
        w.scalar("SELECT balance FROM ledger_account WHERE kind = 'CHALLENGE_ESCROW' AND challenge_id = %s", UUID(chid))
    )


# --- H3 decline, H4 withdraw -------------------------------------------------------------------------------------------


@pytest.mark.parametrize("who", ["decline", "withdraw"])
def test_decline_and_withdraw_release_a(bw: World, who: str) -> None:
    w = bw
    p = pair(w)
    chid = _open(w, p)
    assert w.balance(p.proposer) == 100 * YAP - A and _escrow(w, chid) == A
    actor, status, entry_type, other_receipt = {
        "decline": (p.opponent, "DECLINED", "CHALLENGE_DECLINED", "released"),
        "withdraw": (p.proposer, "WITHDRAWN", "CHALLENGE_WITHDRAWN", None),
    }[who]
    resp = (decline if who == "decline" else withdraw)(actor, chid)
    assert resp.status_code == 200, resp.text
    view = resp.json()["data"]
    assert view["status"] == status and "reason" not in view  # silent: no reason asked, stored or shown (SEC-CH2)
    assert ledger(w, chid) == [
        ("CHALLENGE_LOCK", {"Bob": -A, "escrow": A}),
        ("CHALLENGE_RELEASE", {"escrow": -A, "Bob": A}),
    ]
    assert w.balance(p.proposer) == 100 * YAP and w.balance(p.opponent) == 100 * YAP and _escrow(w, chid) == 0
    assert _settlement_rows(w, chid) == 0
    row = w.rows("SELECT ended_at, next_due_at, f, a_matched FROM challenge WHERE id = %s", UUID(chid))[0]
    assert row[0] is not None and row[1] is None and row[2] is None and row[3] is None
    assert [e for e in log_entries(w, chid) if e[0] != "CHALLENGE_CREATED"] == [
        (entry_type, {"challenge_id": chid, "released": str(A)})
    ]
    # receipts (contracts §7.2): the action's receipt, plus the proposer's release receipt of a decline
    got = {r["source_id"]: r for r in receipts_of(w, chid) if r["record"]["recipient"] != ""}
    idx = w.rows("SELECT idx FROM log_entry WHERE entry_type = %s", entry_type)[0][0]
    if who == "decline":
        assert {receipt_source(chid, "decline"), receipt_source(chid, "released")} <= set(got)
        assert got[receipt_source(chid, "decline")]["user_id"] == p.opponent.user_id
        assert got[receipt_source(chid, "released")]["user_id"] == p.proposer.user_id
        mine = [got[receipt_source(chid, "decline")], got[receipt_source(chid, "released")]]
    else:
        assert receipt_source(chid, "withdraw") in got and other_receipt is None
        mine = [got[receipt_source(chid, "withdraw")]]
    for r in mine:
        assert int(r["record"]["log_entry"]["index"]) == idx == int(r["record"]["head"]["index"])
        assert r["record"]["party_probability"] is None
    member = {p.opponent.user_id: p.opponent, p.proposer.user_id: p.proposer}
    for r in mine:
        verified(w, member[r["user_id"]], r["id"], p.cid, chid)


def test_exit_refusals_replay_and_wrong_parties(bw: World) -> None:
    w = bw
    p = pair(w)
    stranger = w.member("Stranger", fund=YAP)  # not a member of the community
    chid = _open(w, p)
    problem(decline(p.proposer, chid), 403, "FORBIDDEN")  # the proposer cannot decline their own challenge
    problem(withdraw(p.opponent, chid), 403, "FORBIDDEN")  # the opponent cannot withdraw
    problem(decline(p.third, chid), 403, "NOT_PARTICIPANT")
    problem(withdraw(p.third, chid), 403, "NOT_PARTICIPANT")
    problem(cancel_consent(p.proposer, chid), 409, "INVALID_STATE")  # OPEN: nothing to cancel
    assert decline(stranger, chid).status_code == 404 and withdraw(stranger, chid).status_code == 404
    assert status_of(w, chid) == "OPEN" and len(ledger(w, chid)) == 1
    key = uuid4()
    first = decline(p.opponent, chid, key=key)
    assert first.status_code == 200
    again = decline(p.opponent, chid, key=key)  # same key: the stored response, nothing re-applied
    assert again.status_code == 200 and again.headers["Idempotent-Replayed"] == "true" and again.json() == first.json()
    problem(decline(p.opponent, chid), 409, "INVALID_STATE")  # a new key: the state is final
    problem(withdraw(p.proposer, chid), 409, "INVALID_STATE")
    assert len(ledger(w, chid)) == 2 and len(log_entries(w, chid, "CHALLENGE_DECLINED")) == 1
    assert len([r for r in receipts_of(w, chid) if r["source_id"] == receipt_source(chid, "decline")]) == 1


def test_decline_after_accept_and_after_withdraw_is_refused(bw: World) -> None:
    w = bw
    p = pair(w)
    s = accepted(p, a=1_000_000, c=600_000, f=250_000)
    problem(decline(p.opponent, s.chid), 409, "INVALID_STATE")
    problem(withdraw(p.proposer, s.chid), 409, "INVALID_STATE")
    other = _open(w, p)
    assert withdraw(p.proposer, other).status_code == 200
    problem(decline(p.opponent, other), 409, "INVALID_STATE")
    assert [k for k, _ in ledger(w, other)] == ["CHALLENGE_LOCK", "CHALLENGE_RELEASE"]
    assert [k for k, _ in ledger(w, s.chid)] == ["CHALLENGE_LOCK", "CHALLENGE_ACCEPT", "CHALLENGE_RELEASE"]


def test_decline_and_withdraw_continue_during_a_settlement_freeze(bw: World) -> None:
    w = bw
    p = pair(w)
    freeze_settlement(w)
    a, b = _open(w, p), _open(w, p)
    assert decline(p.opponent, a).status_code == 200 and withdraw(p.proposer, b).status_code == 200
    assert (status_of(w, a), status_of(w, b)) == ("DECLINED", "WITHDRAWN")
    assert w.balance(p.proposer) == 100 * YAP
    lift_settlement(w)


def test_exact_microsecond_boundary_of_the_accept_deadline(bw: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """Decline/withdraw accepted iff ``t < accept_deadline``; at exactly ``D`` the time transition wins (TIME-3)."""
    w = bw
    p = pair(w)
    one = timedelta(microseconds=1)
    first, second = _open(w, p), _open(w, p)
    deadline = w.scalar("SELECT accept_deadline FROM challenge WHERE id = %s", UUID(first))
    with monkeypatch.context() as mp:
        at(deadline - one)(mp)
        with w.tx() as tx:
            ch = exits.decline(tx, w.ctx, challenge_id=UUID(first), user_id=p.opponent.user_id)
        assert ch.status == "DECLINED"
    deadline_2 = w.scalar("SELECT accept_deadline FROM challenge WHERE id = %s", UUID(second))
    with monkeypatch.context() as mp:
        at(deadline_2)(mp)
        with pytest.raises(InvalidState), w.tx() as tx:
            exits.withdraw(tx, w.ctx, challenge_id=UUID(second), user_id=p.proposer.user_id)
        assert status_of(w, second) == "OPEN"  # the refused request's own transaction rolled back
        with w.tx() as tx:  # the request's separate advance commits the transition
            core.advance_by_id(tx, w.ctx, UUID(second), frozen=core.Frozen.SKIP)
    assert status_of(w, second) == "EXPIRED"
    assert [k for k, _ in ledger(w, second)] == ["CHALLENGE_LOCK", "CHALLENGE_RELEASE"]  # released once, by expiry


def test_expiry_wins_at_the_deadline_end_to_end(bw: World) -> None:
    w = bw
    p = pair(w)
    chid = _open(w, p, accept_in=3600, close_in=7200)
    deadline = w.scalar("SELECT accept_deadline FROM challenge WHERE id = %s", UUID(chid))
    advance_to(w, deadline, -5)
    probe = _open(w, p)  # still open just before the deadline: a decline of another challenge is accepted
    assert decline(p.opponent, probe).status_code == 200
    advance_to(w, deadline, 5)
    problem(decline(p.opponent, chid), 409, "INVALID_STATE")  # the request's advance expired it
    assert status_of(w, chid) == "EXPIRED"  # and that transition committed although the request was refused
    problem(withdraw(p.proposer, chid), 409, "INVALID_STATE")
    assert [k for k, _ in ledger(w, chid)] == ["CHALLENGE_LOCK", "CHALLENGE_RELEASE"]
    assert w.balance(p.proposer) == 100 * YAP


# --- races ----------------------------------------------------------------------------------------------------------------


def _accept(p: Any, chid: str) -> Any:
    from tests.challenges.support import accept  # noqa: PLC0415

    return accept(p.opponent, chid, 50_000, matched(A, C, 50_000))


def test_decline_vs_accept_in_both_orders(bw: World) -> None:
    w = bw
    p = pair(w)
    first, second = _open(w, p), _open(w, p)
    # order 1: the decline holds the challenge lock and commits first → the accept is refused
    release, t, out = hold_open(
        w, lambda tx: exits.decline(tx, w.ctx, challenge_id=UUID(first), user_id=p.opponent.user_id)
    )
    assert not isinstance(out[0], Exception), out
    th, res = in_thread(lambda: _accept(p, first))
    wait_for_lock_waiter(w.db)
    release.set()
    t.join()
    th.join()
    problem(res[0], 409, "INVALID_STATE")
    assert status_of(w, first) == "DECLINED" and [k for k, _ in ledger(w, first)] == [
        "CHALLENGE_LOCK",
        "CHALLENGE_RELEASE",
    ]
    # order 2: the accept commits first → the decline and the withdrawal are refused
    release, t, out = hold_open(
        w,
        lambda tx: lifecycle.accept(
            tx,
            w.ctx,
            challenge_id=UUID(second),
            user_id=p.opponent.user_id,
            f=50_000,
            terms_version=1,
            matched_stake=matched(A, C, 50_000),
        ),
    )
    assert not isinstance(out[0], Exception), out
    th, res = in_thread(lambda: decline(p.opponent, second))
    th2, res2 = in_thread(lambda: withdraw(p.proposer, second))
    wait_for_lock_waiter(w.db)
    release.set()
    t.join()
    th.join()
    th2.join()
    problem(res[0], 409, "INVALID_STATE")
    problem(res2[0], 409, "INVALID_STATE")
    assert status_of(w, second) == "ACCEPTED"
    assert sum(1 for k, _ in ledger(w, second) if k == "CHALLENGE_RELEASE") == 1  # the acceptance's own release


@pytest.mark.parametrize("_round", range(3))  # one world per round: two declines of one pair in a row start SEC-CH4
def test_accept_decline_withdraw_in_parallel_one_winner(bw: World, _round: int) -> None:
    w = bw
    p = pair(w)
    chid = _open(w, p)
    barrier = threading.Barrier(3)
    results: dict[str, Any] = {}

    def run(name: str, fn: Any, barrier: threading.Barrier = barrier, results: dict[str, Any] = results) -> None:
        barrier.wait()
        results[name] = fn()

    threads = [
        threading.Thread(target=run, args=("accept", lambda chid=chid: _accept(p, chid))),
        threading.Thread(target=run, args=("decline", lambda chid=chid: decline(p.opponent, chid))),
        threading.Thread(target=run, args=("withdraw", lambda chid=chid: withdraw(p.proposer, chid))),
    ]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    winners = [n for n, r in results.items() if r.status_code == 200]
    assert len(winners) == 1, {n: r.status_code for n, r in results.items()}
    losers = [r for n, r in results.items() if n not in winners]
    assert all(r.status_code == 409 and r.json()["code"] == "INVALID_STATE" for r in losers)
    assert status_of(w, chid) == {"accept": "ACCEPTED", "decline": "DECLINED", "withdraw": "WITHDRAWN"}[winners[0]]
    releases = [k for k, _ in ledger(w, chid) if k == "CHALLENGE_RELEASE"]
    assert len(releases) == 1  # a − A at acceptance, or a at decline/withdraw: never both, never twice
    assert w.scalar("SELECT balance FROM ledger_account WHERE kind = 'CHALLENGE_ESCROW' AND challenge_id = %s",
                    UUID(chid)) == (A_ESCROW if winners[0] == "accept" else 0)  # fmt: skip


A_ESCROW = matched(A, C, 50_000) + 50_000


def test_decline_vs_expiry_and_duplicate_worker_runs(bw: World) -> None:
    w = bw
    p = pair(w)
    chid = _open(w, p)
    deadline = w.scalar("SELECT accept_deadline FROM challenge WHERE id = %s", UUID(chid))
    advance_to(w, deadline, 5)
    barrier = threading.Barrier(3)
    out: dict[str, Any] = {}

    def go(name: str, fn: Any) -> None:
        barrier.wait()
        out[name] = fn()

    ths = [
        threading.Thread(target=go, args=("decline", lambda: decline(p.opponent, chid))),
        threading.Thread(target=go, args=("w1", w.run_worker)),
        threading.Thread(target=go, args=("w2", w.run_worker)),
    ]
    for t in ths:
        t.start()
    for t in ths:
        t.join()
    problem(out["decline"], 409, "INVALID_STATE")
    assert status_of(w, chid) == "EXPIRED" and out["w1"] + out["w2"] <= 1
    assert [k for k, _ in ledger(w, chid)] == ["CHALLENGE_LOCK", "CHALLENGE_RELEASE"]
    assert len(log_entries(w, chid, "CHALLENGE_EXPIRED")) == 1
    assert w.run_worker() == 0


# --- H6 mutual cancel ----------------------------------------------------------------------------------------------------


def _e08(w: World, p: Any, **kw: Any) -> Any:
    a, c, f = E08
    return accepted(p, a=a, c=c, f=f, **kw)


def test_ch_e08_mutual_cancel_refunds_a_and_f_without_a_settlement_row(bw: World) -> None:
    w = bw
    p = pair(w)
    s = _e08(w, p)
    a, c, f = E08
    assert s.a_matched == matched(a, c, f) == 57_142 and a - s.a_matched == 42_858
    first = cancel_consent(p.opponent, s.chid)
    assert first.status_code == 200 and first.json()["data"]["status"] == "ACCEPTED"
    # one consent: recorded, nothing else — no posting, no log entry
    assert w.rows("SELECT user_id FROM challenge_cancel_consent WHERE challenge_id = %s", UUID(s.chid)) == [
        (p.opponent.user_id,)
    ]
    assert [k for k, _ in ledger(w, s.chid)] == ["CHALLENGE_LOCK", "CHALLENGE_ACCEPT", "CHALLENGE_RELEASE"]
    assert log_entries(w, s.chid, "CHALLENGE_CANCELLED") == []
    # canonical formats §5.3 requires a log entry on a challenge receipt, so the first consent has no receipt (reported)
    assert [r for r in receipts_of(w, s.chid) if r["source_id"] == receipt_source(s.chid, "cancel-consent")] == []
    # the same party again (new key): idempotent success, nothing added
    again = cancel_consent(p.opponent, s.chid)
    assert again.status_code == 200 and again.json()["data"]["status"] == "ACCEPTED"
    assert w.scalar("SELECT count(*) FROM challenge_cancel_consent WHERE challenge_id = %s", UUID(s.chid)) == 1
    done = cancel_consent(p.proposer, s.chid)
    assert done.status_code == 200 and done.json()["data"]["status"] == "CANCELLED_MUTUAL"
    assert ledger(w, s.chid)[-1] == ("REFUND", {"escrow": -(57_142 + 40_000), "Bob": 57_142, "Carol": 40_000})
    assert len(ledger(w, s.chid)) == 4
    assert _escrow(w, s.chid) == 0 and _settlement_rows(w, s.chid) == 0  # no settlement row
    assert w.balance(p.proposer) == 100 * YAP and w.balance(p.opponent) == 100 * YAP  # everything back
    row = w.rows("SELECT status, ended_at, next_due_at FROM challenge WHERE id = %s", UUID(s.chid))[0]
    assert row[0] == "CANCELLED_MUTUAL" and row[1] is not None and row[2] is None
    cancelled = log_entries(w, s.chid, "CHALLENGE_CANCELLED")
    assert cancelled == [
        ("CHALLENGE_CANCELLED", {"challenge_id": s.chid, "refund_proposer": "57142", "refund_opponent": "40000"})
    ]
    idx = w.rows("SELECT idx FROM log_entry WHERE entry_type = 'CHALLENGE_CANCELLED'")[0][0]
    rs = {(r["user_id"], r["source_id"]): r for r in receipts_of(w, s.chid)}
    assert (p.proposer.user_id, receipt_source(s.chid, "cancel-consent")) in rs  # the completing consent
    assert (p.proposer.user_id, receipt_source(s.chid, "settled")) in rs  # both parties' refund receipts
    assert (p.opponent.user_id, receipt_source(s.chid, "settled")) in rs
    for key in ((p.proposer.user_id, receipt_source(s.chid, "cancel-consent")),
                (p.proposer.user_id, receipt_source(s.chid, "settled")),
                (p.opponent.user_id, receipt_source(s.chid, "settled"))):  # fmt: skip
        assert int(rs[key]["record"]["log_entry"]["index"]) == idx
        verified(w, p.proposer if key[0] == p.proposer.user_id else p.opponent, rs[key]["id"], p.cid, s.chid)
    # terminal: a later consent or exit is refused and changes nothing
    problem(cancel_consent(p.proposer, s.chid), 409, "INVALID_STATE")
    assert len(ledger(w, s.chid)) == 4


def test_mutual_cancel_both_orders_and_a_third_member(bw: World) -> None:
    w = bw
    p = pair(w)
    s = _e08(w, p)
    problem(cancel_consent(p.third, s.chid), 403, "NOT_PARTICIPANT")
    assert cancel_consent(p.proposer, s.chid).status_code == 200
    assert cancel_consent(p.opponent, s.chid).json()["data"]["status"] == "CANCELLED_MUTUAL"
    assert w.scalar("SELECT count(*) FROM challenge_cancel_consent WHERE challenge_id = %s", UUID(s.chid)) == 2


def test_a_single_consent_lapses_at_close_and_the_challenge_goes_on(bw: World) -> None:
    w = bw
    p = pair(w)
    s = _e08(w, p, close_in=7200)
    assert cancel_consent(p.proposer, s.chid).status_code == 200
    w.advance_clock(7200 + 1)
    problem(cancel_consent(p.opponent, s.chid), 409, "INVALID_STATE")  # the request's advance closed it first
    assert status_of(w, s.chid) == "CLOSED"
    # the consent stays recorded but is ignored; nothing was refunded, the challenge continues to H9
    assert w.scalar("SELECT count(*) FROM challenge_cancel_consent WHERE challenge_id = %s", UUID(s.chid)) == 1
    assert [k for k, _ in ledger(w, s.chid)] == ["CHALLENGE_LOCK", "CHALLENGE_ACCEPT", "CHALLENGE_RELEASE"]
    assert log_entries(w, s.chid, "CHALLENGE_CANCELLED") == []
    problem(cancel_consent(p.proposer, s.chid), 409, "INVALID_STATE")
    w.advance_clock(14 * 86400)
    assert w.run_worker() == 1
    assert ledger(w, s.chid)[-1][0] == "REFUND" and status_of(w, s.chid) == "SETTLED"  # H9, a settlement row exists
    assert _settlement_rows(w, s.chid) == 1


def test_consent_vs_close_at_the_exact_microsecond(bw: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """T-CONC-17: the second consent at ``close_at − 1 µs`` cancels; at ``close_at`` the close wins and nothing refunds."""
    w = bw
    p = pair(w)
    one = timedelta(microseconds=1)
    first, second = _e08(w, p), _e08(w, p)
    close_at = w.scalar("SELECT close_at FROM challenge WHERE id = %s", UUID(first.chid))
    close_2 = w.scalar("SELECT close_at FROM challenge WHERE id = %s", UUID(second.chid))
    for chid in (first.chid, second.chid):
        assert cancel_consent(p.proposer, chid).status_code == 200
    with monkeypatch.context() as mp:
        at(close_at - one)(mp)
        with w.tx() as tx:
            ch = exits.consent_to_cancel(tx, w.ctx, challenge_id=UUID(first.chid), user_id=p.opponent.user_id)
        assert ch.status == "CANCELLED_MUTUAL"
    with monkeypatch.context() as mp:
        at(close_2)(mp)
        with pytest.raises(InvalidState), w.tx() as tx:
            exits.consent_to_cancel(tx, w.ctx, challenge_id=UUID(second.chid), user_id=p.opponent.user_id)
        with w.tx() as tx:
            core.advance_by_id(tx, w.ctx, UUID(second.chid), frozen=core.Frozen.SKIP)
    assert status_of(w, first.chid) == "CANCELLED_MUTUAL" and status_of(w, second.chid) == "CLOSED"
    assert ledger(w, first.chid)[-1][0] == "REFUND" and ledger(w, second.chid)[-1][0] == "CHALLENGE_RELEASE"
    assert w.scalar("SELECT count(*) FROM challenge_cancel_consent WHERE challenge_id = %s", UUID(second.chid)) == 1


def test_consent_vs_close_end_to_end_margins(bw: World) -> None:
    w = bw
    p = pair(w)
    s = _e08(w, p, close_in=7200)
    close_at = w.scalar("SELECT close_at FROM challenge WHERE id = %s", UUID(s.chid))
    assert cancel_consent(p.proposer, s.chid).status_code == 200
    advance_to(w, close_at, -5)
    assert cancel_consent(p.opponent, s.chid).json()["data"]["status"] == "CANCELLED_MUTUAL"
    assert due(w, s.chid) is None


def test_both_consents_at_once_one_refund_one_entry(bw: World) -> None:
    w = bw
    p = pair(w)
    for _ in range(3):
        s = _e08(w, p)
        barrier = threading.Barrier(4)
        out: list[Any] = []

        def go(m: Any, chid: str = s.chid, barrier: threading.Barrier = barrier, out: list[Any] = out) -> None:
            barrier.wait()
            out.append(cancel_consent(m, chid))

        ths = [threading.Thread(target=go, args=(m,)) for m in (p.proposer, p.opponent, p.proposer, p.opponent)]
        for t in ths:
            t.start()
        for t in ths:
            t.join()
        # the repeat of a party after completion meets a terminal challenge: INVALID_STATE; at least both consents succeed
        assert sorted(r.status_code for r in out)[:2] == [200, 200] and {r.status_code for r in out} <= {200, 409}
        assert all(r.json()["code"] == "INVALID_STATE" for r in out if r.status_code == 409)
        assert status_of(w, s.chid) == "CANCELLED_MUTUAL"
        assert [k for k, _ in ledger(w, s.chid)].count("REFUND") == 1
        assert len(log_entries(w, s.chid, "CHALLENGE_CANCELLED")) == 1
        assert w.scalar("SELECT count(*) FROM challenge_cancel_consent WHERE challenge_id = %s", UUID(s.chid)) == 2
        assert w.balance(p.proposer) == 100 * YAP and w.balance(p.opponent) == 100 * YAP


def test_consent_is_refused_while_settlement_frozen_and_nothing_is_recorded(bw: World) -> None:
    """D92: refused with 503, also the first consent; a consent recorded before the freeze stays and the completing one
    is refused until the lift."""
    w = bw
    p = pair(w)
    s = _e08(w, p)
    freeze_settlement(w)
    freeze_error(cancel_consent(p.proposer, s.chid))
    assert w.scalar("SELECT count(*) FROM challenge_cancel_consent WHERE challenge_id = %s", UUID(s.chid)) == 0
    assert w.rows("SELECT count(*) FROM receipt WHERE source_id = %s", receipt_source(s.chid, "cancel-consent")) == [
        (0,)
    ]
    lift_settlement(w)
    assert cancel_consent(p.proposer, s.chid).status_code == 200  # recorded before the next freeze
    freeze_settlement(w)
    freeze_error(cancel_consent(p.opponent, s.chid))
    freeze_error(cancel_consent(p.proposer, s.chid))  # even the repeat of the recorded one: the operation is refused
    assert status_of(w, s.chid) == "ACCEPTED" and len(ledger(w, s.chid)) == 3
    assert w.scalar("SELECT count(*) FROM challenge_cancel_consent WHERE challenge_id = %s", UUID(s.chid)) == 1
    lift_settlement(w)
    assert cancel_consent(p.opponent, s.chid).json()["data"]["status"] == "CANCELLED_MUTUAL"


def test_consent_vs_settlement_freeze_race_is_decided_by_the_flag_under_the_lock(bw: World) -> None:
    w = bw
    p = pair(w)
    s = _e08(w, p)
    release, t, out = hold_open(
        w, lambda tx: exits.consent_to_cancel(tx, w.ctx, challenge_id=UUID(s.chid), user_id=p.proposer.user_id)
    )
    assert not isinstance(out[0], Exception), out
    th, res = in_thread(lambda: cancel_consent(p.opponent, s.chid))
    wait_for_lock_waiter(w.db)
    release.set()
    t.join()
    th.join()
    assert res[0].status_code == 200 and res[0].json()["data"]["status"] == "CANCELLED_MUTUAL"
