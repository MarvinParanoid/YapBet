"""T-CONC for challenges, stream D (M1.7 integration contracts §3.4, §5, §10.1; acceptance criteria 8, 9, 14): what the
streams' own race tests do not cover. Races use the first actor's lock with *proof of waiting* (``pg_stat_activity``)
where the order matters and barriers elsewhere; every one ends with the invariants (``assert_invariants``), a **zero
deadlock counter** of the database (``pg_stat_database.deadlocks``: no ``40P01``) and the settlement rules (one
settlement row, one terminal posting, commitments recomputed with the library's verifier).

* the exact microsecond boundary ``D − 1 µs`` / ``D`` of every deadline of the lifecycle (TIME-3) through the services;
* two workers, a decision and the passed deadline at once (``SKIP LOCKED`` proof: the workers skip a locked challenge and
  never wait), and the same as a barrier race;
* consent vs close vs freeze (T-CONC-17 and its freeze variant);
* duplicate identical requests (one idempotency key, two connections) of every operation: one effect;
* accept vs the proposer's balance changing (T-CONC-13);
* a soak mixing challenges and markets: concurrent members, a worker thread and a moving clock; no ``5xx``, no deadlock,
  invariants clean, every challenge ends terminal with zero escrow."""

from __future__ import annotations

import random
import threading
import time
from collections import Counter
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest

from tests.challenges.b_support import cancel_consent, decline, ledger, withdraw
from tests.challenges.c_support import decide, disagree, held_challenge, start, wait_for_waiters
from tests.challenges.support import (
    YAP,
    Pair,
    accept,
    accepted,
    closed,
    create,
    freeze_settlement,
    lift_settlement,
    matched,
    pair,
    propose,
    settled_row,
    verify_commitments,
)
from tests.challenges.test_f_challenges import challenge_body
from tests.markets.world import DAY, Member, World, code
from tests.privacy import scenario as s
from tests.support.auth import login
from yapbet.challenges import core, exits, lifecycle, outcome
from yapbet.challenges import disputes as disputes_module
from yapbet.db.tx import Tx
from yapbet.errors import InvalidState
from yapbet.resolution import proposals
from yapbet.resolution.errors import ChallengeExpired, DisputeWindowClosed

pytestmark = pytest.mark.db

A, C, F = 1_000_000, 600_000, 250_000  # CH-E02: A = 416 666
AM = A * F // C
POT = AM + F
ONE = timedelta(microseconds=1)


def deadlocks(w: World) -> int:
    return int(w.scalar("SELECT deadlocks FROM pg_stat_database WHERE datname = current_database()"))


def terminal_postings(w: World, chid: str) -> int:
    return sum(k in ("REFUND", "SETTLEMENT") for k, _ in ledger(w, chid))


def escrow(w: World, chid: str) -> int:
    return int(w.scalar("SELECT balance FROM ledger_account WHERE kind = 'CHALLENGE_ESCROW' AND challenge_id = %s",
                        UUID(chid)))  # fmt: skip


def status_of(w: World, chid: str) -> str:
    return str(w.scalar("SELECT status FROM challenge WHERE id = %s", UUID(chid)))


# --- the exact boundary of every deadline ----------------------------------------------------------------------------------


def _accept(w: World, p: Pair, chid: str) -> Any:
    return lambda tx: lifecycle.accept(
        tx, w.ctx, challenge_id=UUID(chid), user_id=p.opponent.user_id, f=F, terms_version=1, matched_stake=AM
    )


def _note() -> list[proposals.EvidenceIn]:
    return [proposals.EvidenceIn("NOTE", "The record shows it.")]


# kind -> (builder, deadline SQL, action(w, p, chid) -> callable(tx), error at the deadline, status after success,
#          status after the time transition)
def _cases() -> dict[str, tuple[Any, str, Any, type[Exception] | None, str, str]]:
    def open_(w: World, p: Pair) -> str:
        return str(create(w, p.proposer, p.cid, p.opponent, a=A, c=C)["challenge_id"])

    def accepted_(w: World, p: Pair) -> str:
        return accepted(p, a=A, c=C, f=F).chid

    def closed_(w: World, p: Pair) -> str:
        return closed(p, a=A, c=C, f=F).chid

    def proposed_(w: World, p: Pair) -> str:
        chid = closed(p, a=A, c=C, f=F).chid
        assert propose(p.proposer, chid, "YES").status_code == 200
        return chid

    def disputed_(w: World, p: Pair, arbiter: bool = True) -> str:
        chid = closed(p, a=A, c=C, f=F, arbiter=p.third if arbiter else None).chid
        assert propose(p.proposer, chid, "YES").status_code == 200
        assert disagree(p.opponent, chid).status_code == 200
        return chid

    return {
        "accept_deadline": (open_, "SELECT accept_deadline FROM challenge WHERE id = %s", _accept,
                            ChallengeExpired, "ACCEPTED", "EXPIRED"),
        "close_at": (accepted_, "SELECT close_at FROM challenge WHERE id = %s",
                     lambda w, p, c: lambda tx: exits.consent_to_cancel(tx, w.ctx, challenge_id=UUID(c),
                                                                        user_id=p.proposer.user_id),
                     InvalidState, "ACCEPTED", "CLOSED"),
        "h9_deadline": (closed_, "SELECT close_at + interval '14 days' FROM challenge WHERE id = %s",
                        lambda w, p, c: lambda tx: outcome.propose(tx, w.ctx, challenge_id=UUID(c),
                                                                   user_id=p.proposer.user_id, outcome="YES",
                                                                   evidence=_note()),
                        InvalidState, "PROPOSED", "SETTLED"),
        "window_ends_at (confirm)": (proposed_, "SELECT window_ends_at FROM resolution WHERE challenge_id = %s",
                                     lambda w, p, c: lambda tx: outcome.confirm(tx, w.ctx, challenge_id=UUID(c),
                                                                                user_id=p.opponent.user_id),
                                     DisputeWindowClosed, "SETTLED", "SETTLED"),
        "window_ends_at (disagree)": (proposed_, "SELECT window_ends_at FROM resolution WHERE challenge_id = %s",
                                      lambda w, p, c: lambda tx: disputes_module.disagree(
                                          tx, w.ctx, challenge_id=UUID(c), user_id=p.opponent.user_id,
                                          reason="The record I checked says otherwise.", evidence=[]),
                                      DisputeWindowClosed, "DISPUTED", "SETTLED"),
        "decider_deadline": (disputed_, "SELECT decider_deadline FROM dispute WHERE challenge_id = %s",
                             lambda w, p, c: lambda tx: disputes_module.decide(
                                 tx, w.ctx, challenge_id=UUID(c), user_id=p.third.user_id, decision="CONFIRM",
                                 outcome=None, reason="The record decides it."),
                             DisputeWindowClosed, "SETTLED", "SETTLED"),
        "agreement_deadline": (lambda w, p: disputed_(w, p, False),
                               "SELECT agreement_deadline FROM dispute WHERE challenge_id = %s",
                               None, None, "DISPUTED", "SETTLED"),
    }  # fmt: skip


CASES = _cases()


@pytest.mark.parametrize("kind", list(CASES))
def test_every_deadline_at_d_minus_one_microsecond_and_at_d(
    world: World, kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``t < D`` accepts the action, ``t ≥ D`` lets the time transition win (TIME-3) — at the exact microsecond. The
    refused request changes nothing; the request's own ``advance`` then applies the transition once."""
    w = world
    build, deadline_sql, action, error, after_ok, after_time = CASES[kind]
    p = pair(w)
    before_id, at_id = build(w, p), build(w, p)  # two identical states, one for each side of the boundary
    for chid, offset, ok in ((before_id, -ONE, True), (at_id, timedelta(0), False)):
        key = UUID(chid)
        deadline: datetime = w.scalar(deadline_sql, key)
        with monkeypatch.context() as mp:
            mp.setattr(Tx, "now", lambda _self, instant=deadline + offset: instant)
            if action is None:  # no action ends this deadline: only the time transition (H15 without a decider)
                with w.tx() as tx:
                    core.advance_by_id(tx, w.ctx, key, frozen=core.Frozen.SKIP)
                assert status_of(w, chid) == ("DISPUTED" if ok else "SETTLED")
                continue
            if ok:
                with w.tx() as tx:
                    action(w, p, chid)(tx)
                assert status_of(w, chid) == after_ok
            else:
                with pytest.raises(error), w.tx() as tx:  # type: ignore[call-overload]
                    action(w, p, chid)(tx)
                assert status_of(w, chid) in {"OPEN", "ACCEPTED", "CLOSED", "PROPOSED", "DISPUTED"}  # rolled back
                with w.tx() as tx:  # the request's own advance commits the transition
                    core.advance_by_id(tx, w.ctx, key, frozen=core.Frozen.SKIP)
                assert status_of(w, chid) == after_time
        if status_of(w, chid) in ("SETTLED", "EXPIRED"):
            assert escrow(w, chid) == 0 and terminal_postings(w, chid) <= 1
    assert w.run_worker() == 0  # the transition happened once; nothing else is due
    if kind == "accept_deadline":
        assert [k for k, _ in ledger(w, at_id)] == ["CHALLENGE_LOCK", "CHALLENGE_RELEASE"]
        assert [k for k, _ in ledger(w, before_id)] == ["CHALLENGE_LOCK", "CHALLENGE_ACCEPT", "CHALLENGE_RELEASE"]
    if kind == "window_ends_at (confirm)":  # silence settles exactly what the confirmation would have
        assert settled_row(w, at_id)["outcome"] == settled_row(w, before_id)["outcome"] == "YES"
        assert w.balance(p.proposer) == 100 * YAP + 2 * F  # two winning pots of the same size


# --- two workers, a decision and the deadline --------------------------------------------------------------------------------


def test_workers_skip_a_locked_challenge_the_request_settles_it_once(world: World) -> None:
    """The decider deadline has passed; a transaction holds the challenge; the arbiter's decision queues behind it (proof
    of waiting) while two worker runs *skip* the locked row (``SKIP LOCKED``: no waiting, no second settlement); after the
    release the request's own ``advance`` voids the dispute and refuses the decision."""
    w = world
    p = pair(w)
    chid = closed(p, a=A, c=C, f=F, arbiter=p.third).chid
    assert propose(p.proposer, chid, "YES").status_code == 200
    assert disagree(p.opponent, chid).status_code == 200
    dispute = w.scalar("SELECT id FROM dispute WHERE challenge_id = %s", UUID(chid))
    w.advance_clock(72 * 3600 + 60)
    arbiter = w.second_client(p.third)
    before = deadlocks(w)
    with held_challenge(w, chid):
        finish = start([lambda: decide(arbiter, chid, "CONFIRM")])
        wait_for_waiters(w.db, 1)
        assert w.run_worker() == 0 and w.run_worker() == 0  # both workers skip the locked row
        assert status_of(w, chid) == "DISPUTED"
    (late,) = finish()
    assert (late.status_code, code(late)) == (409, "DISPUTE_WINDOW_CLOSED")
    row = settled_row(w, chid)
    assert (row["outcome"], row["void_cause"]) == ("CANCELLED", "CHALLENGE_NO_AGREEMENT")
    verify_commitments(w, p.cid, chid, "CHALLENGE_DISPUTED", dispute)
    assert terminal_postings(w, chid) == 1 and escrow(w, chid) == 0
    assert w.run_worker() == 0 and deadlocks(w) == before


def test_two_workers_a_decision_and_a_confirmation_race_the_deadline_settle_once(world: World) -> None:
    """Barrier race (four rounds) on a dispute whose decider deadline has just passed: two workers, the arbiter's decision and the
    opponent's confirmation attempt at the same instant. Whoever wins, there is one settlement (the void), one terminal
    posting, both stakes refunded, and no deadlock."""
    w = world
    p = pair(w)
    before = deadlocks(w)
    for _ in range(4):
        for m in (p.proposer, p.opponent, p.third):  # sessions do not survive the days of the earlier rounds
            m.session = login(m.client, w.pool, m.user_id)
        chid = closed(p, a=A, c=C, f=F, arbiter=p.third).chid
        assert propose(p.proposer, chid, "YES").status_code == 200
        assert disagree(p.opponent, chid).status_code == 200
        w.advance_clock(72 * 3600 + 60)  # the decider deadline has just passed, nothing has run yet
        assert status_of(w, chid) == "DISPUTED"
        arbiter, opponent = w.second_client(p.third), w.second_client(p.opponent)
        barrier = threading.Barrier(4)
        out: dict[str, Any] = {}

        def run(name: str, fn: Any, barrier: threading.Barrier = barrier, out: dict[str, Any] = out) -> None:
            barrier.wait()
            out[name] = fn()

        threads = [
            threading.Thread(target=run, args=("w1", w.run_worker)),
            threading.Thread(target=run, args=("w2", w.run_worker)),
            threading.Thread(target=run, args=("decide", lambda c=chid, a=arbiter: decide(a, c, "CONFIRM"))),
            threading.Thread(
                target=run, args=("confirm", lambda c=chid, o=opponent: o.post(f"/api/v1/challenges/{c}/confirmation"))
            ),
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        assert status_of(w, chid) == "SETTLED"
        assert (out["decide"].status_code, code(out["decide"])) == (409, "DISPUTE_WINDOW_CLOSED")
        assert out["confirm"].status_code == 409 and code(out["confirm"]) in ("INVALID_STATE", "DISPUTE_WINDOW_CLOSED")
        assert out["w1"] + out["w2"] <= 1  # the void was applied by at most one of the two workers (or by a request)
        assert w.scalar("SELECT count(*) FROM settlement WHERE challenge_id = %s", UUID(chid)) == 1
        assert terminal_postings(w, chid) == 1 and escrow(w, chid) == 0
        assert settled_row(w, chid)["void_cause"] == "CHALLENGE_NO_AGREEMENT"
    assert (w.balance(p.proposer), w.balance(p.opponent)) == (100 * YAP, 100 * YAP)  # all four voids refunded exactly
    assert deadlocks(w) == before


# --- consent vs close vs freeze ----------------------------------------------------------------------------------------------


def test_consent_vs_close_vs_freeze_in_the_possible_orders(world: World) -> None:
    w = world
    p = pair(w)
    tab = {n: (w.second_client(p.proposer), w.second_client(p.opponent)) for n in "abc"}
    before = deadlocks(w)

    # a: both consents queue; the freeze is raised while they wait: both refused, nothing recorded (D92)
    chid = accepted(p, a=A, c=C, f=F).chid
    with held_challenge(w, chid):
        finish = start([lambda: cancel_consent(tab["a"][0], chid), lambda: cancel_consent(tab["a"][1], chid)])
        wait_for_waiters(w.db, 2)
        freeze_settlement(w)
    results = finish()
    assert [(r.status_code, code(r)) for r in results] == [(503, "SETTLEMENT_FROZEN")] * 2
    assert status_of(w, chid) == "ACCEPTED"
    assert w.scalar("SELECT count(*) FROM challenge_cancel_consent WHERE challenge_id = %s", UUID(chid)) == 0
    lift_settlement(w)

    # b: they queue; close_at passes *and* the freeze is raised while they wait: the close wins (the state check
    # precedes the freeze), nothing is refunded, the consent lapses
    with held_challenge(w, chid):
        finish = start([lambda: cancel_consent(tab["b"][0], chid), lambda: cancel_consent(tab["b"][1], chid)])
        wait_for_waiters(w.db, 2)
        w.advance_clock(7200 + 30)
        freeze_settlement(w)
    results = finish()
    assert [(r.status_code, code(r)) for r in results] == [(409, "INVALID_STATE")] * 2
    assert status_of(w, chid) == "CLOSED" and escrow(w, chid) == POT
    assert w.scalar("SELECT count(*) FROM challenge_cancel_consent WHERE challenge_id = %s", UUID(chid)) == 0
    lift_settlement(w)

    # c: one consent recorded; the second queues and the freeze arrives: refused, the first stays; after the lift the
    # second completes the cancel exactly once
    second = accepted(p, a=A, c=C, f=F).chid
    assert cancel_consent(tab["c"][0], second).status_code == 200
    with held_challenge(w, second):
        finish = start([lambda: cancel_consent(tab["c"][1], second)])
        wait_for_waiters(w.db, 1)
        freeze_settlement(w)
    (frozen,) = finish()
    assert (frozen.status_code, code(frozen)) == (503, "SETTLEMENT_FROZEN")
    assert w.scalar("SELECT count(*) FROM challenge_cancel_consent WHERE challenge_id = %s", UUID(second)) == 1
    lift_settlement(w)
    assert cancel_consent(w.second_client(p.opponent), second).status_code == 200
    assert status_of(w, second) == "CANCELLED_MUTUAL" and escrow(w, second) == 0
    assert [k for k, _ in ledger(w, second)].count("REFUND") == 1
    assert w.scalar("SELECT count(*) FROM settlement WHERE challenge_id = %s", UUID(second)) == 0
    assert deadlocks(w) == before


# --- duplicate identical requests ---------------------------------------------------------------------------------------------


def _dup_cases() -> dict[str, Any]:
    return {
        "create": "create", "accept": "accept", "decline": "decline", "withdraw": "withdraw",
        "consent (completing)": "consent", "propose": "propose", "confirm": "confirm", "disagree": "disagree",
        "decide": "decide",
    }  # fmt: skip


@pytest.mark.parametrize("op", list(_dup_cases()))
def test_duplicate_identical_requests_have_one_effect(world: World, op: str) -> None:  # noqa: PLR0912 - one branch per operation
    """One ``Idempotency-Key``, two connections, one barrier: each answer is the one effect's stored response or
    ``IDEMPOTENCY_IN_PROGRESS``; at least one succeeds; the effect (a posting, a row, a settlement) exists once."""
    w = world
    p = pair(w)
    kind = _dup_cases()[op]
    path: str
    body: dict[str, Any] | None
    who: Member
    chid = ""
    if kind == "create":
        who, body = p.proposer, challenge_body(w, p.cid, p.opponent, a=A, c=C)
        path = f"/api/v1/communities/{p.cid}/challenges"
    else:
        if kind in ("accept", "decline", "withdraw"):
            chid = str(create(w, p.proposer, p.cid, p.opponent, a=A, c=C)["challenge_id"])
        elif kind == "consent":
            chid = accepted(p, a=A, c=C, f=F).chid
            assert cancel_consent(p.proposer, chid).status_code == 200
        elif kind == "propose":
            chid = closed(p, a=A, c=C, f=F).chid
        else:
            chid = closed(p, a=A, c=C, f=F, arbiter=p.third).chid
            assert propose(p.proposer, chid, "YES").status_code == 200
            if kind == "decide":
                assert disagree(p.opponent, chid).status_code == 200
        who, path, body = {
            "accept": (p.opponent, f"/api/v1/challenges/{chid}/acceptance",
                       {"amount": str(F), "terms": {"terms_version": 1, "matched_stake": str(AM)}}),
            "decline": (p.opponent, f"/api/v1/challenges/{chid}/decline", None),
            "withdraw": (p.proposer, f"/api/v1/challenges/{chid}/withdrawal", None),
            "consent": (p.opponent, f"/api/v1/challenges/{chid}/cancel-consent", None),
            "propose": (p.proposer, f"/api/v1/challenges/{chid}/outcome-proposal",
                        {"outcome": "YES", "evidence": [{"kind": "NOTE", "text": "n"}]}),
            "confirm": (p.opponent, f"/api/v1/challenges/{chid}/confirmation", None),
            "disagree": (p.opponent, f"/api/v1/challenges/{chid}/disagreement", {"reason": "The record differs."}),
            "decide": (p.third, f"/api/v1/challenges/{chid}/decision", {"decision": "CONFIRM", "reason": "Decided."}),
        }[kind]  # fmt: skip
    key = uuid4()
    tabs = [w.second_client(who), w.second_client(who)]
    barrier = threading.Barrier(2)
    out: list[Any] = [None, None]
    before = deadlocks(w)

    def run(i: int) -> None:
        barrier.wait()
        out[i] = tabs[i].post(path, body, key=key)

    threads = [threading.Thread(target=run, args=(i,)) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    for r in out:
        assert r.status_code in (200, 201) or (r.status_code == 409 and code(r) == "IDEMPOTENCY_IN_PROGRESS"), r.text
    good = [r for r in out if r.status_code in (200, 201)]
    assert good and all(r.content == good[0].content for r in good)  # a replay is the stored response, byte for byte
    # the effect exists once
    if kind == "create":
        assert w.scalar("SELECT count(*) FROM challenge") == 1
        assert w.scalar("SELECT count(*) FROM posting WHERE kind = 'CHALLENGE_LOCK'") == 1
    elif kind == "accept":
        assert [k for k, _ in ledger(w, chid)] == ["CHALLENGE_LOCK", "CHALLENGE_ACCEPT", "CHALLENGE_RELEASE"]
    elif kind in ("decline", "withdraw"):
        assert [k for k, _ in ledger(w, chid)] == ["CHALLENGE_LOCK", "CHALLENGE_RELEASE"]
    elif kind == "consent":
        assert [k for k, _ in ledger(w, chid)].count("REFUND") == 1 and status_of(w, chid) == "CANCELLED_MUTUAL"
    elif kind == "propose":
        assert w.scalar("SELECT count(*) FROM resolution WHERE challenge_id = %s", UUID(chid)) == 1
    elif kind == "confirm":
        assert terminal_postings(w, chid) == 1 and w.scalar("SELECT count(*) FROM settlement") == 1
    elif kind == "disagree":
        assert w.scalar("SELECT count(*) FROM dispute WHERE challenge_id = %s", UUID(chid)) == 1
    else:
        assert terminal_postings(w, chid) == 1 and w.scalar("SELECT count(*) FROM dispute_verdict") == 1
    assert deadlocks(w) == before


# --- T-CONC-13: accept vs the proposer's balance changing -------------------------------------------------------------------


def test_accept_vs_the_proposers_balance_changing_both_commit(world: World) -> None:
    """Acceptance never checks (or locks the balance of) the proposer; the proposer meanwhile spends the rest of the
    balance on another challenge. Whatever the order: both commit, nothing goes negative, escrow is exact."""
    w = world
    for _ in range(3):
        o, bob = w.member(f"O{uuid4().hex[:5]}", fund=100 * YAP), w.member(f"B{uuid4().hex[:5]}", fund=2 * A)
        carol = w.member(f"C{uuid4().hex[:5]}", fund=100 * YAP)
        cid = w.community(o, [bob, carol])
        first = str(create(w, bob, cid, carol, a=A, c=C)["challenge_id"])  # locks A of the 2A balance
        barrier = threading.Barrier(2)
        out: dict[str, Any] = {}

        def run(name: str, fn: Any, barrier: threading.Barrier = barrier, out: dict[str, Any] = out) -> None:
            barrier.wait()
            out[name] = fn()

        bob2, carol2 = w.second_client(bob), w.second_client(carol)
        # Bob locks everything he has now (A) in a second challenge while Carol accepts the first
        threads = [
            threading.Thread(target=run, args=("accept", lambda c2=carol2, f1=first: accept(c2, f1, F, AM))),
            threading.Thread(target=run, args=("create", lambda b2=bob2, cm=cid, ca=carol: b2.post(
                f"/api/v1/communities/{cm}/challenges", challenge_body(w, cm, ca, a=A, c=C)))),
        ]  # fmt: skip
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        assert out["accept"].status_code == 200, out["accept"].text  # never refused for the proposer's balance
        assert out["create"].status_code == 201, out["create"].text  # A was left: the second lock succeeds
        assert w.balance(bob) == 2 * A - A - A + (A - AM)  # the release of A − AM at acceptance
        assert w.balance(bob) >= 0 and w.balance(carol) == 100 * YAP - F
        assert escrow(w, first) == AM + F
        w.assert_invariants()


# --- the soak: challenges and markets, concurrent, zero deadlocks --------------------------------------------------------------


SOAK_SECONDS = 14.0
ALLOWED = {200, 201, 202, 400, 401, 403, 404, 409, 422, 429}  # a refusal is fine; a 500 or 503 is a defect


def test_soak_challenges_and_markets_zero_deadlocks_invariants_clean(world: World) -> None:
    w = world
    owner = w.member("SoakOwner")
    people = [w.member(f"Soak{i}", fund=400 * YAP) for i in range(6)]
    cid = w.community(owner, people, stake_cap=50 * YAP)
    markets = [s.open_market(w, owner, cid, close_in=10 * 3600) for _ in range(2)]
    before = deadlocks(w)
    stop = threading.Event()
    bad: list[str] = []
    counts: Counter[str] = Counter()
    lock = threading.Lock()

    def note(m: Member, resp: Any, what: str) -> Any:
        with lock:
            counts[f"{what}:{resp.status_code}"] += 1
            if resp.status_code in (400, 403, 422):  # why: the refusals are expected ones, never a hidden defect
                counts[
                    f"  {what} {resp.status_code} {resp.json().get('code')} {resp.json().get('errors') or ''}"[:110]
                ] += 1
            if resp.status_code == 401:  # the session did not survive the hours the clock moved: log in again
                m.session = login(m.client, w.pool, m.user_id)
            if resp.status_code not in ALLOWED:
                bad.append(f"{what} -> {resp.status_code} {resp.text[:200]}")
        return resp

    def member_loop(m: Member, seed: int) -> None:  # noqa: PLR0912 - one branch per operation
        rng = random.Random(seed)
        me = w.second_client(m)
        m = me  # the member this thread acts as (its own client and session)
        mine: list[str] = []
        while not stop.is_set():
            other = rng.choice([x for x in people if x.user_id != m.user_id])
            pick = rng.random()
            try:
                if pick < 0.12:
                    r = note(m, me.post(f"/api/v1/communities/{cid}/challenges", challenge_body(
                        w, cid, other, a=rng.choice([YAP, 3 * YAP, 7]), c=rng.choice([YAP, 2 * YAP, 3]),
                        accept_in=rng.choice([3600, 5400]), close_in=rng.choice([8000, 20000]),
                        **({"arbiter_member_id": w.member_id(cid, rng.choice([x for x in people if x.user_id not in (m.user_id, other.user_id)]))}
                           if rng.random() < 0.4 else {}))), "create")  # fmt: skip
                    if r.status_code == 201:
                        mine.append(r.json()["data"]["challenge_id"])
                elif pick < 0.22:
                    mp = rng.choice(markets)
                    note(m, s.predict(me, mp, rng.choice(["YES", "NO"]), rng.choice([YAP, 2 * YAP])), "predict")
                else:
                    rows = w.rows("SELECT id, status, proposer_user_id, opponent_user_id, arbiter_user_id, a, c FROM challenge"
                                  " WHERE status NOT IN ('SETTLED','DECLINED','WITHDRAWN','EXPIRED','CANCELLED_MUTUAL')")  # fmt: skip
                    if not rows:
                        continue
                    chid, status, pu, ou, au, a_, c = rng.choice(rows)
                    chid = str(chid)
                    if status == "OPEN" and ou == m.user_id and rng.random() < 0.8:
                        f = rng.randint(1, int(c))
                        am = max(
                            1, matched(int(a_), int(c), f)
                        )  # the independent echo of A (a TOO_SMALL one is refused)
                        note(m, me.post(f"/api/v1/challenges/{chid}/acceptance", {
                            "amount": str(f), "terms": {"terms_version": 1, "matched_stake": str(am)},
                            **({"accept_arbiter": rng.random() < 0.5} if au is not None else {})}), "accept")  # fmt: skip
                    elif status == "OPEN" and pu == m.user_id:
                        note(m, withdraw(me, chid), "withdraw")
                    elif status == "OPEN" and ou == m.user_id:
                        note(m, decline(me, chid), "decline")
                    elif status == "ACCEPTED" and m.user_id in (pu, ou) and rng.random() < 0.15:
                        note(m, cancel_consent(me, chid), "consent")
                    elif status == "CLOSED" and m.user_id in (pu, ou):
                        note(m, propose(me, chid, rng.choice(["YES", "NO", "INVALID"])), "propose")
                    elif status == "PROPOSED" and m.user_id in (pu, ou):
                        if rng.random() < 0.7:
                            note(m, me.post(f"/api/v1/challenges/{chid}/confirmation"), "confirm")
                        else:
                            note(m, disagree(me, chid), "disagree")
                    elif status == "DISPUTED" and m.user_id == au:
                        note(m, decide(me, chid, rng.choice(["CONFIRM", "INVALID"])), "decide")
                    else:
                        note(m, me.get(f"/api/v1/challenges/{chid}"), "read")
            except Exception as exc:  # a crash of the test client is a finding too
                with lock:
                    bad.append(f"exception {exc!r}")
                return
            time.sleep(0.005)

    def worker_loop() -> None:
        while not stop.is_set():
            try:
                w.run_worker()
            except Exception as exc:
                with lock:
                    bad.append(f"worker {exc!r}")
                return
            time.sleep(0.05)

    def clock_loop() -> None:
        while not stop.is_set():
            w.advance_clock(900)
            time.sleep(0.12)

    threads = [threading.Thread(target=member_loop, args=(m, 100 + i)) for i, m in enumerate(people)]
    threads += [threading.Thread(target=worker_loop), threading.Thread(target=worker_loop),
                threading.Thread(target=clock_loop)]  # fmt: skip
    for t in threads:
        t.start()
    time.sleep(SOAK_SECONDS)
    stop.set()
    for t in threads:
        t.join(60)
    assert not any(t.is_alive() for t in threads)
    assert bad == [], bad[:5]
    assert deadlocks(w) == before  # zero 40P01
    # the clock alone ends everything, with every invariant, no stranded escrow
    for _ in range(8):
        w.advance_clock(20 * DAY)
        w.run_worker()
    assert w.scalar("SELECT count(*) FROM challenge WHERE ended_at IS NULL") == 0
    assert w.scalar("SELECT coalesce(sum(balance), 0) FROM ledger_account WHERE kind = 'CHALLENGE_ESCROW'") == 0
    assert w.scalar("SELECT count(*) FROM challenge") >= 10 and counts["create:201"] > 0
    w.assert_invariants()
    for chid, st in w.rows("SELECT id, status FROM challenge"):
        n = w.scalar("SELECT count(*) FROM settlement WHERE challenge_id = %s", chid)
        assert n == (1 if st == "SETTLED" else 0)
        assert terminal_postings(w, str(chid)) <= 1
    print("soak:", dict(sorted(counts.items())))
