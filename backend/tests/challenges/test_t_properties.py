"""T-PROP-02 / T-PROP-03 for challenges (M1.7 integration contracts §10.1, acceptance criteria 3, 8, 11, 14): random
sequences of challenge actions through the API on real PostgreSQL, compared after every step with an independent model.

The model is written from the contract (§3.2 transitions, §3.3 deadlines, §4 arithmetic and payouts, §3.6 freezes, §7.6
eligibility), not from the production code: ``A = floor(a·F/c)`` is computed here in Python integers; payouts and
refunds are the contract's table; the expected error of every refused action is derived from the state and the time.

Actions: create (with and without an arbiter and probability, also refused ones), accept ``F`` (partial and full, with
and without ``accept_arbiter``), decline, withdraw, consent (one or both parties), propose, confirm, disagree, the
arbiter's CONFIRM/CHANGE/INVALID, clock moves (arbitrary and *to the next deadline*: accept deadline, close, the 14-day
H9 deadline, the dispute window, the 48 h and 72 h deadlines), worker runs (also duplicate ones), a settlement freeze
raised and lifted, deposits. After every step: ACC-1…ACC-26 (``violations``), double entry, the reserve identity.
After every synchronised step (the worker ran): every status, balance and escrow, ``next_due_at``, the postings of
every challenge (one lock, at most one accept, at most one release, at most one terminal posting), exactly one
``settlement`` row per ``SETTLED`` and none for any other terminal state, no non-terminal funded state without a time
exit (a due step may only be a frozen wait: H9, H11, H15 while ``settlement_frozen``).

At the end of an example the freeze is lifted and the clock alone must take every challenge to a terminal state with
zero escrow (no stranded escrow); every settlement is verified with the canonical library's own verifier. T-PROP-03
replays a random prefix of the keyed accepted requests: identical answers, nothing changes."""

from __future__ import annotations

import os
import traceback
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from hypothesis import HealthCheck, Phase, given, settings
from hypothesis import strategies as st

from tests.challenges.b_support import ledger, receipt_source, receipts_of
from tests.challenges.c_support import disagree
from tests.challenges.support import settled_row, verify_commitments
from tests.markets.test_f_market_rules import _freeze, _lift
from tests.markets.world import DAY, YAP, Member, World, iso
from tests.support.auth import login
from yapbet.freeze import flags
from yapbet.ledger import accounts
from yapbet.ledger.contracts import ReconcileResult
from yapbet.ledger.invariants import violations

pytestmark = pytest.mark.db

STATS: dict[str, int] = defaultdict(int)
SCALE = max(1, int(os.environ.get("YAPBET_HYPOTHESIS_SCALE", "1")))
EXAMPLES = 100 * SCALE  # examples per run; each is up to 36 actions and a full run to the end

TERMINAL = {"SETTLED", "DECLINED", "WITHDRAWN", "EXPIRED", "CANCELLED_MUTUAL"}
NO_PROPOSAL = timedelta(days=14)  # H9 after close_at (contract §3.3)
DECISION = timedelta(hours=72)  # H14 window with an accepted arbiter
AGREEMENT = timedelta(hours=48)  # H15 window without a decider
COOLDOWN = timedelta(days=7)
MAX_CREATES = 8  # per example, below the 10 per day of the rate limit (members are new in every example)
MARGIN = 3.0  # no deadline within this many seconds ahead when an action starts (the test clock flows in real time)


def matched(a: int, c: int, f: int) -> int:
    """``A = floor(a·F/c)`` in Python integers (the contract's arithmetic, never imported from production)."""
    return (a * f) // c


# --- the model ---------------------------------------------------------------------------------------------------------


@dataclass
class MC:
    """A challenge as the model knows it."""

    chid: str
    p: Member
    o: Member
    arb: Member | None
    side: str
    a: int
    c: int
    accept_deadline: datetime
    close_at: datetime
    status: str = "OPEN"
    f: int | None = None
    am: int | None = None
    arb_accepted: bool = False
    consents: set[UUID] = field(default_factory=set)
    prop_by: Member | None = None
    prop_outcome: str | None = None
    window_ends: datetime | None = None
    disputed: bool = False
    decider: Member | None = None
    dispute_deadline: datetime | None = None
    decided: bool = False
    path: str = ""  # how it ended: EXPIRED DECLINED WITHDRAWN CANCELLED CONFIRM H11 H9 H15 DECIDE
    final: str | None = None  # the outcome that settled it (YES NO INVALID or CANCELLED for a void)
    release_a: bool = False  # the whole of ``a`` went back from OPEN

    @property
    def no_proposal_deadline(self) -> datetime:
        return self.close_at + NO_PROPOSAL

    def due(self) -> datetime | None:
        """The one time exit of the state (contract §3.5)."""
        return {
            "OPEN": self.accept_deadline,
            "ACCEPTED": self.close_at,
            "CLOSED": self.no_proposal_deadline,
            "PROPOSED": self.window_ends,
            "DISPUTED": self.dispute_deadline,
        }.get(self.status)

    def escrow(self) -> int:
        if self.status in TERMINAL:
            return 0
        return self.a if self.status == "OPEN" else (self.am or 0) + (self.f or 0)

    def kinds(self) -> list[tuple[str, dict[str, int]]]:
        """The postings the contract §4 expects, in order, with account labels ``escrow`` and member names."""
        out: list[tuple[str, dict[str, int]]] = [("CHALLENGE_LOCK", {"escrow": self.a, self.p.name: -self.a})]
        if self.f is not None and self.am is not None:
            out.append(("CHALLENGE_ACCEPT", {"escrow": self.f, self.o.name: -self.f}))
            if self.a - self.am > 0:
                out.append(("CHALLENGE_RELEASE", {"escrow": -(self.a - self.am), self.p.name: self.a - self.am}))
        if self.release_a:
            out.append(("CHALLENGE_RELEASE", {"escrow": -self.a, self.p.name: self.a}))
        if self.path in ("CANCELLED", "H9", "H15") or (
            self.path in ("CONFIRM", "H11", "DECIDE") and self.final == "INVALID"
        ):
            assert self.am is not None and self.f is not None
            out.append(("REFUND", {"escrow": -(self.am + self.f), self.p.name: self.am, self.o.name: self.f}))
        elif self.path in ("CONFIRM", "H11", "DECIDE"):
            assert self.am is not None and self.f is not None
            winner = self.p if self.final == self.side else self.o
            out.append(("SETTLEMENT", {"escrow": -(self.am + self.f), winner.name: self.am + self.f}))
        return out


class FrozenWaitError(Exception):
    """The model's ``503 SETTLEMENT_FROZEN``."""


class Run:
    """The state shared by every Hypothesis example of one test: global money, the current example's people."""

    def __init__(self, w: World) -> None:
        self.w = w
        self.deposits = 0
        self.balances: dict[UUID, int] = defaultdict(int)
        self.frozen = False
        self.seq = 0
        self.window_s = DAY
        # per example
        self.people: list[Member] = []
        self.alice: Member
        self.cid: UUID
        self.chs: list[MC] = []
        self.creates = 0
        self.keyed: list[tuple[Member, str, dict[str, Any] | None, UUID, int, bytes, datetime]] = []

    # --- time -------------------------------------------------------------------------------------------------------------
    def now(self) -> datetime:
        return self.w.now()

    def guard(self) -> datetime:
        """Move the clock until no deadline lies within ``MARGIN`` seconds ahead; returns ``now``."""
        while True:
            now = self.now()
            near = [d for ch in self.chs if (d := ch.due()) is not None and 0 < (d - now).total_seconds() < MARGIN]
            if not near:
                return now
            self.clock(MARGIN + 1)

    def clock(self, seconds: float) -> None:
        self.w.advance_clock(seconds)
        if seconds >= 1800:  # sessions do not survive days; the people log in again
            for who in [self.alice, *self.people]:
                who.session = login(who.client, self.w.pool, who.user_id)

    # --- the model's time transitions (contract §3.2: H5, H7, H9, H11, H15) -------------------------------------------------
    def pay(self, ch: MC, outcome: str, path: str) -> None:
        assert ch.am is not None and ch.f is not None
        ch.status, ch.path, ch.final = "SETTLED", path, outcome
        if outcome in ("YES", "NO"):
            winner = ch.p if outcome == ch.side else ch.o
            self.balances[winner.user_id] += ch.am + ch.f
        else:  # INVALID and CANCELLED (voids) refund both stakes
            self.balances[ch.p.user_id] += ch.am
            self.balances[ch.o.user_id] += ch.f

    def advance(self, ch: MC, now: datetime, *, raise_frozen: bool = False) -> None:
        """Apply every due time transition; a settling step (H9, H11, H15) waits while frozen (``raise_frozen``:
        the model's request flow of ``confirm``)."""
        while True:
            if ch.status == "OPEN" and now >= ch.accept_deadline:
                ch.status, ch.path, ch.release_a = "EXPIRED", "EXPIRED", True
                self.balances[ch.p.user_id] += ch.a
                continue
            if ch.status == "ACCEPTED" and now >= ch.close_at:
                ch.status = "CLOSED"  # a single consent lapses
                continue
            due = ch.due()
            if ch.status in ("CLOSED", "PROPOSED", "DISPUTED") and due is not None and now >= due:
                if self.frozen:
                    if raise_frozen:
                        raise FrozenWaitError
                    return
                if ch.status == "CLOSED":
                    self.pay(ch, "CANCELLED", "H9")
                elif ch.status == "PROPOSED":
                    assert ch.prop_outcome is not None
                    self.pay(ch, ch.prop_outcome, "H11")
                else:
                    self.pay(ch, "CANCELLED", "H15")
                continue
            return

    def advance_all(self, now: datetime) -> None:
        for ch in self.chs:
            self.advance(ch, now)

    # --- the expected result of each action -------------------------------------------------------------------------------
    def eligible(self, p: Member, o: Member, now: datetime) -> bool:
        """SEC-CH5 (≤ 3 OPEN not past the deadline) and SEC-CH4 (two DECLINED/EXPIRED within 7 days → 7 days after the
        second); blocks do not exist in this scenario."""
        pair = [ch for ch in self.chs if ch.p is p and ch.o is o]
        if sum(1 for ch in pair if ch.status == "OPEN" and ch.accept_deadline > now) >= 3:
            return False
        ends = sorted(self.ended_at(ch) for ch in pair if ch.status in ("DECLINED", "EXPIRED"))
        return not any(
            ends[j] - ends[i] <= COOLDOWN and now < ends[j] + COOLDOWN for j in range(len(ends)) for i in range(j)
        )

    def ended_at(self, ch: MC) -> datetime:
        value = self.w.scalar("SELECT ended_at FROM challenge WHERE id = %s", UUID(ch.chid))
        assert isinstance(value, datetime), (ch.chid, ch.status)
        return value

    # --- requests ---------------------------------------------------------------------------------------------------------
    def post(self, who: Member, path: str, body: dict[str, Any] | None, send: Any) -> Any:
        key = uuid4()
        t = self.now()
        r = send(key)
        self.keyed.append((who, path, body, key, r.status_code, r.content, t))
        return r

    def check(self, *, sync: bool) -> None:
        w = self.w
        with w.pool.connection() as conn, conn.transaction():
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            assert violations(conn) == {}
            totals = accounts.ledger_totals(conn)
            cut = int(conn.execute("SELECT coalesce(max(height), 0) FROM chain_tx").fetchone()[0])  # type: ignore[index]
            mirror = accounts.mirror_at(conn, cut)
            for who in [self.alice, *self.people]:
                got = accounts.member_balances(conn, who.user_id).available
                if sync:
                    assert got == self.balances[who.user_id], who.name
        assert totals.mirror == totals.liabilities_and_operator_funds  # double entry (ACC-1)
        result = ReconcileResult.PASS if mirror == self.deposits == totals.mirror else ReconcileResult.SHORTFALL
        assert result is ReconcileResult.PASS, (mirror, self.deposits, totals.mirror)  # the reserve identity
        if sync:
            self.compare()
        STATS["checks"] += 1

    def compare(self) -> None:
        w = self.w
        now = self.now()
        for ch in self.chs:
            row = w.rows(
                "SELECT status, next_due_at, f, a_matched, arbiter_accepted FROM challenge WHERE id = %s",
                UUID(ch.chid),
            )[0]
            assert row[0] == ch.status, (ch.chid, row[0], ch.status)
            assert (row[2], row[3]) == (ch.f, ch.am)
            due = ch.due()
            assert row[1] == due, (ch.status, row[1], due)  # every non-terminal state has its one exit
            if ch.status in TERMINAL:
                assert row[1] is None
            else:
                assert row[1] is not None  # no funded state without a time exit
                if row[1] <= now:  # a due step that did not run is a frozen settling wait and nothing else
                    assert self.frozen and ch.status in ("CLOSED", "PROPOSED", "DISPUTED"), (ch.status, row[1])
                    STATS["frozen_waits_seen"] += 1
            escrow = w.scalar(
                "SELECT balance FROM ledger_account WHERE kind = 'CHALLENGE_ESCROW' AND challenge_id = %s",
                UUID(ch.chid),
            )
            assert escrow == ch.escrow(), (ch.status, escrow)
            n = w.scalar("SELECT count(*) FROM settlement WHERE challenge_id = %s", UUID(ch.chid))
            assert n == (1 if ch.status == "SETTLED" else 0), (ch.status, n)  # one settlement, never twice
            assert ledger(w, ch.chid) == ch.kinds(), (ch.status, ch.path)  # no duplicate release, refund or payout
        STATS["compares"] += 1


# --- the actions -----------------------------------------------------------------------------------------------------


AMOUNTS_A = [1, 7, 1_000, 1_000_001, 3 * YAP, 3 * YAP, 5 * YAP]
AMOUNTS_C = [1, 3, 7, 600_000, 3 * YAP + 1, 6 * YAP]


def do_walk(run: Run, op: tuple[Any, ...]) -> None:
    """Walk one challenge forward through the states with the natural action (or the clock) at each step, so that the
    random sequences reach ``DISPUTED``, the arbiter's decision and the settled states; every action is validated."""
    _, i, picks, outcome, decision = op
    for step in range(14):
        v = picks[step % len(picks)]
        ch = pick(run, i)
        if ch is None:
            return
        run.advance(ch, run.guard())
        STATS[f"walk_at_{ch.status}"] += 1
        match ch.status:
            case "OPEN":
                do_accept(run, ("accept", i, [4, 2, 0, 3][v % 4], v % 3 != 0, None if v % 2 else v + 10))
            case "ACCEPTED":
                if v % 4 == 0:
                    do_consent(run, ("consent", i, v % 2))
                else:
                    run.clock(max(0.0, (ch.close_at - run.now()).total_seconds()) + MARGIN + 1)
            case "CLOSED":
                do_propose(run, ("propose", i, v % 2, outcome))
            case "PROPOSED":
                other = 1 if ch.prop_by is ch.p else 0
                (do_confirm if v % 5 == 0 else do_disagree)(run, (None, i, other, outcome))
            case "DISPUTED":
                if ch.decider is not None and v % 6 != 0:
                    do_decide(run, ("decide", i, decision, "YES" if v % 2 else "NO"))
                else:
                    run.clock(max(0.0, (ch.dispute_deadline - run.now()).total_seconds()) + MARGIN + 1)  # type: ignore[operator]
            case _:
                return
        run.check(sync=False)


PAIRS = [(p, o) for p in range(4) for o in range(4) if p != o]
ops = st.one_of(
    *[
        st.tuples(
            st.just("create"),
            st.sampled_from(PAIRS),
            st.sampled_from(
                [None, None, 0, 0, 0, 1, 1, 1, 2, 3]
            ),  # others[0], others[1], then the two parties (refused)
            st.sampled_from(["YES", "NO"]),
            st.sampled_from(AMOUNTS_A),
            st.sampled_from(AMOUNTS_C),
            st.none() | st.integers(1, 99),
            st.sampled_from([1000, 3600, 90_000, 1000, 3600, 90_000, 1000, 3600, 90_000, 100]),
            st.sampled_from([0, 3600, 3 * DAY]),
        )
        for _ in range(3)
    ],
    *[
        st.tuples(
            st.just("walk"),
            st.integers(0, 40),
            st.lists(st.integers(0, 29), min_size=2, max_size=7),
            st.sampled_from(["YES", "NO", "INVALID"]),
            st.sampled_from(["CONFIRM", "CHANGE", "INVALID"]),
        )
        for _ in range(5)
    ],
    *[
        st.tuples(
            st.just("next"),
            st.integers(0, 40),
            st.integers(0, 5),
            st.sampled_from(["YES", "NO", "INVALID"]),
            st.sampled_from(["CONFIRM", "CHANGE", "INVALID"]),
        )
        for _ in range(6)
    ],
    *[
        st.tuples(
            st.just("accept"),
            st.integers(0, 40),
            st.sampled_from([1, 2, 3, 4, 0]),
            st.booleans(),
            st.none() | st.integers(1, 99),
        )
        for _ in range(1)
    ],
    st.tuples(st.sampled_from(["decline", "withdraw"]), st.integers(0, 40)),
    st.tuples(st.just("consent"), st.integers(0, 40), st.integers(0, 1)),
    st.tuples(
        st.sampled_from(["propose", "confirm", "disagree"]),
        st.integers(0, 40),
        st.integers(0, 1),
        st.sampled_from(["YES", "NO", "INVALID"]),
    ),
    st.tuples(
        st.just("decide"),
        st.integers(0, 40),
        st.sampled_from(["CONFIRM", "CHANGE", "INVALID"]),
        st.sampled_from(["YES", "NO"]),
    ),
    st.tuples(st.just("clock"), st.sampled_from([60, 1200, 3700, 2 * DAY + 5, 16 * DAY])),
    *[st.tuples(st.just("to_due"), st.integers(0, 40)) for _ in range(4)],
    st.tuples(st.just("worker"), st.integers(1, 2)),
    st.tuples(st.just("freeze"), st.booleans()),
    st.tuples(st.just("deposit"), st.integers(0, 3), st.integers(1, 20)),
)


def do_next(run: Run, op: tuple[Any, ...]) -> None:
    """The natural next action of a challenge in its current state (so that random sequences reach deep states)."""
    _, i, v, outcome, decision = op
    ch = pick(run, i)
    if ch is None:
        return
    run.advance(ch, run.guard())
    match ch.status:
        case "OPEN":
            act = ("accept", i, [4, 2, 1, 0, 3, 4][v], bool(v % 3), v * 7 + 1 if v % 2 else None)
            if v < 4:
                do_accept(run, act)
            else:
                do_exit(run, ("decline" if v == 4 else "withdraw", i))
        case "ACCEPTED":
            do_consent(run, ("consent", i, v % 2))
        case "CLOSED":
            do_propose(run, ("propose", i, v % 2, outcome))
        case "PROPOSED":
            other = 1 if ch.prop_by is ch.p else 0
            if v < 3:
                do_confirm(run, ("confirm", i, other, outcome))
            else:
                do_disagree(run, ("disagree", i, other, outcome))
        case "DISPUTED":
            do_decide(run, ("decide", i, decision, "YES" if v % 2 else "NO"))
        case _:
            return
    run.check(sync=False)


def pick(run: Run, i: int) -> MC | None:
    return run.chs[i % len(run.chs)] if run.chs else None


def _code(r: Any) -> str:
    return "OK" if r.status_code in (200, 201) else str(r.json()["code"])


def do_create(run: Run, op: tuple[Any, ...]) -> None:
    _, (pi, oi), ai, side, a, c, prob, accept_in, close_extra = op
    if run.creates >= MAX_CREATES:
        return
    run.creates += 1
    w = run.w
    run.guard()
    w.run_worker()  # the worker's tick precedes a creation: the cooldown counts the endings the database has recorded
    run.advance_all(run.now())
    p, o = run.people[pi], run.people[oi]
    others = [x for x in range(4) if x not in (pi, oi)]
    arb = None if ai is None else run.people[others[ai] if ai < 2 else (pi, oi)[ai - 2]]
    now = run.guard()
    accept_deadline = now + timedelta(seconds=accept_in)
    close_at = accept_deadline + timedelta(seconds=close_extra)
    # expected: validation (400) before eligibility (403) before the balance (422)
    if p is o or (arb is not None and arb in (p, o)) or accept_in < 15 * 60 + 5:
        expected = "VALIDATION_FAILED"
    elif not run.eligible(p, o, now):
        expected = "NOT_ELIGIBLE"
    elif run.balances[p.user_id] < a:
        expected = "INSUFFICIENT_BALANCE"
    else:
        expected = "OK"
    body: dict[str, Any] = {
        "opponent_member_id": w.member_id(run.cid, o),
        "claim": "The bus arrives before nine tomorrow.",
        "yes_criteria": "Timetable record shows arrival before 09:00.",
        "source": "City transit website",
        "proposer_side": side,
        "proposer_stake": str(a),
        "asked_stake": str(c),
        "accept_deadline": iso(accept_deadline),
        "close_at": iso(close_at),
        "prohibited_categories_confirmed": True,
    }
    if arb is not None:
        body["arbiter_member_id"] = w.member_id(run.cid, arb)
    if prob is not None:
        body["probability"] = prob
    path = f"/api/v1/communities/{run.cid}/challenges"
    r = run.post(p, path, body, lambda key: p.post(path, body, key=key))
    got = _code(r)
    assert got == expected, (op, got, expected, r.text)
    if got == "OK":
        chid = r.json()["data"]["challenge_id"]
        run.chs.append(MC(chid, p, o, arb, side, a, c, accept_deadline, close_at))
        run.balances[p.user_id] -= a
    STATS[f"create_{got}"] += 1


def do_accept(run: Run, op: tuple[Any, ...]) -> None:
    _, i, k, accept_arb, prob = op
    ch = pick(run, i)
    if ch is None:
        return
    now = run.guard()
    run.advance(ch, now)
    f = ch.c if k == 0 else max(1, ch.c * k // 4)
    a_m = matched(ch.a, ch.c, f)
    if ch.status == "EXPIRED" or (ch.status == "OPEN" and now >= ch.accept_deadline):
        expected = "CHALLENGE_EXPIRED"
    elif ch.status != "OPEN":
        expected = "INVALID_STATE"
    elif a_m < 1:
        expected = "TOO_SMALL"
    elif run.balances[ch.o.user_id] < f:
        expected = "INSUFFICIENT_BALANCE"
    else:
        expected = "OK"
    path = f"/api/v1/challenges/{ch.chid}/acceptance"
    body: dict[str, Any] = {"amount": str(f), "terms": {"terms_version": 1, "matched_stake": str(max(a_m, 1))}}
    if ch.arb is not None:
        body["accept_arbiter"] = accept_arb
    if prob is not None:
        body["probability"] = prob
    r = run.post(ch.o, path, body, lambda key: ch.o.post(path, body, key=key))
    got = _code(r)
    assert got == expected, (op, got, expected, r.text)
    if got == "OK":
        ch.status, ch.f, ch.am = "ACCEPTED", f, a_m
        ch.arb_accepted = ch.arb is not None and accept_arb
        run.balances[ch.o.user_id] -= f
        run.balances[ch.p.user_id] += ch.a - a_m
    STATS[f"accept_{got}"] += 1


def do_exit(run: Run, op: tuple[Any, ...]) -> None:
    kind, i = op
    ch = pick(run, i)
    if ch is None:
        return
    now = run.guard()
    run.advance(ch, now)
    who = ch.o if kind == "decline" else ch.p
    expected = "OK" if ch.status == "OPEN" and now < ch.accept_deadline else "INVALID_STATE"
    path = f"/api/v1/challenges/{ch.chid}/{'decline' if kind == 'decline' else 'withdrawal'}"
    r = run.post(who, path, None, lambda key: who.post(path, key=key))
    got = _code(r)
    assert got == expected, (op, got, expected, r.text)
    if got == "OK":
        ch.status = "DECLINED" if kind == "decline" else "WITHDRAWN"
        ch.path, ch.release_a = ch.status, True
        run.balances[ch.p.user_id] += ch.a
    STATS[f"{kind}_{got}"] += 1


def do_consent(run: Run, op: tuple[Any, ...]) -> None:
    _, i, who_i = op
    ch = pick(run, i)
    if ch is None:
        return
    who = ch.p if who_i == 0 else ch.o
    now = run.guard()
    run.advance(ch, now)
    if ch.status != "ACCEPTED":
        expected = "INVALID_STATE"
    elif run.frozen:
        expected = "SETTLEMENT_FROZEN"
    else:
        expected = "OK"
    path = f"/api/v1/challenges/{ch.chid}/cancel-consent"
    r = run.post(who, path, None, lambda key: who.post(path, key=key))
    got = _code(r)
    assert got == expected, (op, got, expected, r.text)
    if got == "OK":
        ch.consents.add(who.user_id)
        if len(ch.consents) == 2:
            assert ch.am is not None and ch.f is not None
            ch.status, ch.path = "CANCELLED_MUTUAL", "CANCELLED"
            run.balances[ch.p.user_id] += ch.am
            run.balances[ch.o.user_id] += ch.f
    STATS[f"consent_{got}"] += 1


def do_propose(run: Run, op: tuple[Any, ...]) -> None:
    _, i, who_i, outcome = op
    ch = pick(run, i)
    if ch is None:
        return
    who = ch.p if who_i == 0 else ch.o
    now = run.guard()
    run.advance(ch, now)
    expected = "OK" if ch.status == "CLOSED" and now < ch.no_proposal_deadline else "INVALID_STATE"
    path = f"/api/v1/challenges/{ch.chid}/outcome-proposal"
    body = {"outcome": outcome, "evidence": [{"kind": "LINK", "url": "https://transit.example/log"}]}
    before = run.now()
    r = run.post(who, path, body, lambda key: who.post(path, body, key=key))
    after = run.now()
    got = _code(r)
    assert got == expected, (op, got, expected, r.text)
    if got == "OK":
        ch.status, ch.prop_by, ch.prop_outcome = "PROPOSED", who, outcome
        ends = run.w.scalar("SELECT window_ends_at FROM resolution WHERE challenge_id = %s", UUID(ch.chid))
        window = timedelta(seconds=run.window_s)
        assert before + window <= ends <= after + window  # t + dispute_window_s (§3.3)
        ch.window_ends = ends
    STATS[f"propose_{got}"] += 1


def do_confirm(run: Run, op: tuple[Any, ...]) -> None:
    _, i, who_i, _ = op
    ch = pick(run, i)
    if ch is None:
        return
    who = ch.p if who_i == 0 else ch.o
    now = run.guard()
    run.advance(ch, now)  # the request's own advance (SKIP)
    had_proposal = ch.prop_by is not None
    try:
        run.advance(ch, now, raise_frozen=True)  # the handler's advance raises while a settling step waits
        if ch.prop_by is not None and ch.prop_by is who:
            expected = "FORBIDDEN"
        elif ch.status == "SETTLED" and had_proposal:
            expected = "DISPUTE_WINDOW_CLOSED"
        elif ch.status != "PROPOSED":
            expected = "INVALID_STATE"
        elif now >= (ch.window_ends or now):
            expected = "DISPUTE_WINDOW_CLOSED"
        elif run.frozen:
            expected = "SETTLEMENT_FROZEN"
        else:
            expected = "OK"
    except FrozenWaitError:
        expected = "SETTLEMENT_FROZEN"
    path = f"/api/v1/challenges/{ch.chid}/confirmation"
    r = run.post(who, path, None, lambda key: who.post(path, key=key))
    got = _code(r)
    assert got == expected, (op, got, expected, r.text)
    if got == "OK":
        assert ch.prop_outcome is not None
        run.pay(ch, ch.prop_outcome, "CONFIRM")
    STATS[f"confirm_{got}"] += 1


def do_disagree(run: Run, op: tuple[Any, ...]) -> None:
    _, i, who_i, _ = op
    ch = pick(run, i)
    if ch is None:
        return
    who = ch.p if who_i == 0 else ch.o
    now = run.guard()
    run.advance(ch, now)
    if ch.prop_by is not None and ch.prop_by is who:
        expected = "FORBIDDEN"
    elif ch.prop_by is not None and ch.disputed:
        expected = "INVALID_STATE"
    elif ch.status == "SETTLED" and ch.prop_by is not None:
        expected = "DISPUTE_WINDOW_CLOSED" if ch.path == "H11" else "INVALID_STATE"  # confirmed in time → wrong state
    elif ch.status != "PROPOSED":
        expected = "INVALID_STATE"
    elif now >= (ch.window_ends or now):
        expected = "DISPUTE_WINDOW_CLOSED"
    else:
        expected = "OK"
    path = f"/api/v1/challenges/{ch.chid}/disagreement"
    body = {"reason": "The record I checked says otherwise."}
    before = run.now()
    r = run.post(who, path, body, lambda key: disagree(who, ch.chid, body["reason"], key=key))
    after = run.now()
    got = _code(r)
    assert got == expected, (op, got, expected, r.text)
    if got == "OK":
        ch.status, ch.disputed = "DISPUTED", True
        ch.decider = ch.arb if ch.arb_accepted else None
        span = DECISION if ch.decider is not None else AGREEMENT
        col = "decider_deadline" if ch.decider is not None else "agreement_deadline"
        deadline = run.w.scalar(f"SELECT {col} FROM dispute WHERE challenge_id = %s", UUID(ch.chid))
        assert before + span <= deadline <= after + span  # 72 h with an arbiter, else 48 h (§3.3)
        ch.dispute_deadline = deadline
    STATS[f"disagree_{got}"] += 1


def do_decide(run: Run, op: tuple[Any, ...]) -> None:
    _, i, decision, outcome = op
    ch = pick(run, i)
    if ch is None:
        return
    who = ch.arb if ch.arb is not None else run.people[i % len(run.people)]
    now = run.guard()
    run.advance(ch, now)
    body_outcome = outcome if decision == "CHANGE" else None
    parties = (ch.p, ch.o)
    if not ch.disputed or ch.decider is not who or who in parties:
        expected = "NOT_PARTICIPANT"
    elif ch.status == "SETTLED":
        expected = "INVALID_STATE" if ch.decided else "DISPUTE_WINDOW_CLOSED"
    elif now >= (ch.dispute_deadline or now):
        expected = "DISPUTE_WINDOW_CLOSED"
    elif (decision == "CHANGE" and body_outcome == ch.prop_outcome) or (
        decision == "CONFIRM" and ch.prop_outcome == "INVALID"
    ):
        expected = "VALIDATION_FAILED"
    elif run.frozen:
        expected = "SETTLEMENT_FROZEN"
    else:
        expected = "OK"
    path = f"/api/v1/challenges/{ch.chid}/decision"
    body = {"decision": decision, "reason": "I compared both sources and the record decides it.",
            **({"outcome": body_outcome} if body_outcome else {})}  # fmt: skip
    r = run.post(who, path, body, lambda key: who.post(path, body, key=key))
    got = _code(r)
    assert got == expected, (op, got, expected, r.text)
    if got == "OK":
        final = {"CONFIRM": ch.prop_outcome, "CHANGE": body_outcome, "INVALID": "INVALID"}[decision]
        assert final is not None
        run.pay(ch, final, "DECIDE")
        ch.decided = True
    STATS[f"decide_{got}"] += 1


def do_worker(run: Run, n: int) -> None:
    w = run.w
    run.guard()
    for _ in range(n):
        w.run_worker()
    run.advance_all(run.now())
    run.check(sync=True)  # a duplicate run is the second iteration: it must change nothing the model does not know


def run_to_the_end(run: Run) -> None:
    """The freeze is lifted; the clock alone takes every challenge to a terminal state with zero escrow."""
    w = run.w
    if run.frozen:
        _lift(w, flags.FreezeFlag.SETTLEMENT_FROZEN)
        run.frozen = False
    for _ in range(40):
        pending = [ch for ch in run.chs if ch.status not in TERMINAL]
        if not pending:
            break
        due = max(d for ch in pending if (d := ch.due()) is not None)
        run.clock(max(0.0, (due - run.now()).total_seconds()) + MARGIN + 1)
        run.guard()
        w.run_worker()
        run.advance_all(run.now())
    assert all(ch.status in TERMINAL for ch in run.chs)
    run.check(sync=True)
    assert w.scalar("SELECT count(*) FROM challenge WHERE community_id = %s AND ended_at IS NULL", run.cid) == 0
    assert w.scalar("""SELECT coalesce(sum(a.balance), 0) FROM ledger_account a JOIN challenge c ON c.id = a.challenge_id
                        WHERE a.kind = 'CHALLENGE_ESCROW' AND c.community_id = %s""", run.cid) == 0  # fmt: skip
    assert w.run_worker() == 0  # a duplicate run after the end changes nothing
    for ch in run.chs:
        if ch.status == "SETTLED":
            verify_settlement(run, ch)


def verify_settlement(run: Run, ch: MC) -> None:
    """The settlement row and both commitments against the model (the library's own verifier)."""
    w = run.w
    assert ch.am is not None and ch.f is not None and ch.final is not None
    row = settled_row(w, ch.chid)
    if ch.path == "H9":
        deciding = ("CHALLENGE_CLOSED", UUID(ch.chid))
        want = ("EVENT_VOID", "CANCELLED", "RESOLVER_UNAVAILABLE")
    elif ch.path == "H15":
        d = w.scalar("SELECT id FROM dispute WHERE challenge_id = %s", UUID(ch.chid))
        deciding, want = ("CHALLENGE_DISPUTED", d), ("EVENT_VOID", "CANCELLED", "CHALLENGE_NO_AGREEMENT")
    else:
        if ch.path == "DECIDE":
            deciding = ("CHALLENGE_DISPUTED", w.scalar("SELECT id FROM dispute WHERE challenge_id = %s", UUID(ch.chid)))
        else:
            deciding = (
                "CHALLENGE_OUTCOME_PROPOSED",
                w.scalar("SELECT id FROM resolution WHERE challenge_id = %s", UUID(ch.chid)),
            )
        want = ("EVENT_VOID", "INVALID", None) if ch.final == "INVALID" else ("WINNER", ch.final, None)
    got = (row["kind"], row["reason"] if ch.final == "INVALID" else row["outcome"], row["void_cause"])
    assert got == want, (ch.path, got, want)
    payload = verify_commitments(w, run.cid, ch.chid, deciding[0], deciding[1])
    refund = ch.final in ("INVALID", "CANCELLED")
    winner_p = ch.final == ch.side
    assert (int(payload["payout_proposer"]), int(payload["payout_opponent"])) == (
        (ch.am, ch.f) if refund else ((ch.am + ch.f, 0) if winner_p else (0, ch.am + ch.f))
    )
    assert payload["decided_by"] == {"CONFIRM": "PARTIES", "H11": "PARTIES", "H9": "NONE", "H15": "NONE",
                                     "DECIDE": "ARBITER"}[ch.path]  # fmt: skip
    # both parties hold their own settlement receipt, once
    settled = [r for r in receipts_of(w, ch.chid) if r["source_id"] == receipt_source(ch.chid, "settled")]
    assert sorted(r["user_id"] for r in settled) == sorted([ch.p.user_id, ch.o.user_id])
    STATS["verified"] += 1


# --- the example -----------------------------------------------------------------------------------------------------


HANDLERS = {"create": do_create, "accept": do_accept, "decline": do_exit, "withdraw": do_exit, "consent": do_consent,
            "propose": do_propose, "confirm": do_confirm, "disagree": do_disagree, "decide": do_decide}  # fmt: skip


@settings(
    max_examples=EXAMPLES,
    deadline=None,
    phases=[Phase.explicit, Phase.reuse, Phase.generate],
    suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow, HealthCheck.data_too_large],
)
@given(data=st.data())
def test_t_prop_02_03_random_challenge_actions_keep_every_invariant(world: World, data: st.DataObject) -> None:
    try:
        _example(world, data)
    except Exception:
        traceback.print_exc()  # an example against shared database state cannot always be replayed by Hypothesis
        raise


def _example(world: World, data: st.DataObject) -> None:
    w = world
    run: Run = getattr(world, "_t_run", None) or Run(w)
    world._t_run = run  # type: ignore[attr-defined]
    run.seq += 1
    n = run.seq
    run.chs, run.creates, run.keyed = [], 0, []
    run.window_s = data.draw(st.sampled_from([DAY, 2 * DAY]), label="dispute window")  # type: ignore[attr-defined]
    run.alice = w.member(f"A{n}")
    run.people = [w.member(f"{x}{n}") for x in "BCDE"]
    run.cid = w.community(run.alice, run.people, stake_cap=100 * YAP, dispute_window_s=run.window_s)  # type: ignore[attr-defined]
    for who, amount in zip(run.people, data.draw(st.lists(st.integers(10, 70), min_size=4, max_size=4),
                                                 label="opening deposits (YAP/2)"), strict=True):  # fmt: skip
        if amount:
            w.fund(who, amount * YAP // 2)
            run.balances[who.user_id] += amount * YAP // 2
            run.deposits += amount * YAP // 2
    steps = data.draw(st.lists(ops, min_size=8, max_size=36), label="steps")
    for op in steps:
        kind = op[0]
        if kind in HANDLERS:
            HANDLERS[kind](run, op)
            run.check(sync=False)
        elif kind == "walk":
            do_walk(run, op)
        elif kind == "next":
            do_next(run, op)
        elif kind == "deposit":
            who = run.people[op[1]]
            w.fund(who, op[2] * YAP // 2)
            run.balances[who.user_id] += op[2] * YAP // 2
            run.deposits += op[2] * YAP // 2
            run.check(sync=False)
        elif kind == "clock":
            run.clock(op[1])
            run.check(sync=False)
        elif kind == "to_due":
            ch = pick(run, op[1])
            due = None if ch is None else ch.due()
            if due is not None:
                run.clock(max(0.0, (due - run.now()).total_seconds()) + MARGIN + 1)
            run.check(sync=False)
        elif kind == "worker":
            do_worker(run, op[1])
        elif kind == "freeze":
            run.guard()
            if op[1] and not run.frozen:
                # The model settles a due transition at its due time; the database applies it at the next touch or
                # worker pass (lazily). The production worker polls every few seconds, so it has run before a freeze
                # is raised: bring the database to the model's state first, or a freeze that lands between a due
                # time and the next touch would leave the database (correctly) waiting while the model had paid.
                w.run_worker()
                run.advance_all(run.now())
                _freeze(w, flags.FreezeFlag.SETTLEMENT_FROZEN)
                run.frozen = True
            elif not op[1] and run.frozen:
                _lift(w, flags.FreezeFlag.SETTLEMENT_FROZEN)
                run.frozen = False
            run.check(sync=False)
    # T-PROP-03: with the freeze lifted and the worker run, replay a random prefix of the keyed accepted requests that
    # are still inside the 24 h idempotency retention: identical answers, nothing changes
    if run.frozen:
        _lift(w, flags.FreezeFlag.SETTLEMENT_FROZEN)
        run.frozen = False
    run.guard()
    w.run_worker()
    run.advance_all(run.now())
    run.check(sync=True)
    now = run.now()
    mine = [k for k in run.keyed if 200 <= k[4] < 300 and (now - k[6]) < timedelta(hours=23)]
    prefix = data.draw(st.integers(0, len(mine)), label="replay prefix")
    counts = "SELECT (SELECT count(*) FROM posting), (SELECT count(*) FROM receipt), (SELECT count(*) FROM log_entry), (SELECT count(*) FROM settlement), (SELECT count(*) FROM dispute), (SELECT count(*) FROM challenge_cancel_consent), (SELECT count(*) FROM challenge), (SELECT md5(string_agg(status || coalesce(next_due_at::text, ''), ',' ORDER BY id)) FROM challenge)"
    snapshot = w.rows(counts)
    for who, path, body, key, status, content, _t in mine[:prefix]:
        run.guard()
        again = who.post(path, body, key=key)
        assert (again.status_code, again.content) == (status, content), path
        STATS["replays"] += 1
    assert w.rows(counts) == snapshot  # a replayed prefix is a no-op
    run_to_the_end(run)
    STATS["examples"] += 1
    w.advance_clock(60)


def test_zz_report_property_statistics() -> None:
    """Prints the counters of the stateful run (``-s``); asserts that the interesting paths were exercised."""
    print("T-PROP-02/03 challenge statistics:", dict(sorted(STATS.items())))
    if STATS.get("examples"):
        for key in ("create_OK", "accept_OK", "verified", "replays", "compares"):
            assert STATS[key] > 0, key
