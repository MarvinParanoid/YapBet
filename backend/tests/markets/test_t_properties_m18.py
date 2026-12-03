# ruff: noqa: PLR0911, PLR0912, SIM102, RUF059
"""T-PROP-02 / T-PROP-03 extended with the M1.8 actions (M1.8 integration contracts §3, §4, §10.1 stream D).

Random sequences of actions on **markets** (propose, fallback propose, dispute, join, reviewer decision, vote, tally by the
clock, admin cancel, moderation removal) and **challenges** (create, accept, propose, confirm, disagree, arbiter decision,
arbiter refusal, H13 nomination and nominee decision, removal), staff community closure (the cascade), clock moves across
every deadline (``resolve_by + 72 h`` fallback, ``+ 144 h`` void, 72 h reviewer, 48 h vote, 48 h agreement, 72 h decider),
worker runs (also duplicate ones) and a ``settlement_frozen`` raised and lifted, through the API on real PostgreSQL.

The **model** is written from the contract, in Python integers, never from the production code: payouts and refunds come
from the independent reference of accounting §5.2 (``test_b_properties.reference``) and the contract's posting table §4.1;
the electorate, the plurality and the deadlines are re-derived here. The model learns only the *recorded instants* that
the application chooses (``window_ends_at``, ``decider_deadline``, ``vote_ends_at``, ``agreement_deadline``) from the
database, after checking that each lies exactly where the contract puts it relative to the model's own clock. Before each
action the worker has run (the production worker polls every few seconds) so that the request meets the state a member
would meet; the request path's own ``advance`` is covered by the race tests of streams A and B.

After every step: ACC-1…ACC-26 (``violations``), double entry, the reserve identity. After every synchronised step (the
worker ran): every status, balance, escrow and ``next_due_at`` equals the model, **no funded non-terminal item lacks a time
exit and a due step that did not run is only a frozen settling wait**, one ``settlement`` row per settled item, one terminal
posting and no double refund. At the end of an example the freeze is lifted and the clock alone must take every item to a
terminal state with zero escrow (also after a community closure), and a duplicate worker run changes nothing. T-PROP-03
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

from tests.challenges.b8_support import close_community, nominate, remove_challenge, remove_market, staff_member
from tests.challenges.test_f_challenges import accept as accept_challenge
from tests.challenges.test_f_challenges import challenge_body
from tests.challenges.test_f_challenges import propose as propose_challenge
from tests.markets.test_b_predictions import make_market, predict
from tests.markets.test_b_properties import reference
from tests.markets.test_f_market_rules import _freeze, _lift
from tests.markets.world import DAY, YAP, Member, World
from tests.support.auth import login
from yapbet.freeze import flags
from yapbet.ledger import accounts
from yapbet.ledger.contracts import ReconcileResult
from yapbet.ledger.invariants import violations

pytestmark = pytest.mark.db

STATS: dict[str, int] = defaultdict(int)
SCALE = max(1, int(os.environ.get("YAPBET_HYPOTHESIS_SCALE", "1")))
EXAMPLES = 50 * SCALE

H = timedelta(hours=1)
MARGIN = 3.0  # no deadline within this many seconds ahead when an action starts (the test clock flows in real time)
M_TERMINAL = {"SETTLED"}
C_TERMINAL = {"SETTLED", "EXPIRED"}
H9 = timedelta(days=14)  # challenge: no proposal after close_at
COMBOS = [(3 * YAP, 3 * YAP, 3 * YAP), (1_000_000, 600_000, 250_000), (5 * YAP, 6 * YAP, 2 * YAP + 1)]
EVIDENCE = [{"kind": "NOTE", "text": "Recorded by the property run."}]


def code(r: Any) -> str:
    return "OK" if r.status_code in (200, 201) else str(r.json().get("code"))


# --- the model ---------------------------------------------------------------------------------------------------------


@dataclass
class MM:
    """A market as the model knows it."""

    mid: UUID
    creator: Member
    resolver: Member
    reviewer: Member | None
    close_at: datetime
    resolve_by: datetime
    status: str = "OPEN"
    stakes: list[tuple[int, UUID, str, int]] = field(default_factory=list)  # (seq, user, side, amount)
    prop_by: Member | None = None
    prop: str | None = None
    window_ends: datetime | None = None
    claimants: set[UUID] = field(default_factory=set)
    step: str | None = None  # None (no decider), REVIEWER, VOTE
    dl: datetime | None = None
    votes: dict[UUID, str] = field(default_factory=dict)
    path: str = ""
    final: str | None = None
    hidden: bool = False

    @property
    def fallback_at(self) -> datetime:
        return self.resolve_by + timedelta(hours=72)

    @property
    def void_at(self) -> datetime:
        return self.resolve_by + timedelta(hours=144)

    def due(self) -> datetime | None:
        return {"OPEN": self.close_at, "CLOSED": self.void_at, "PROPOSED": self.window_ends,
                "DISPUTED": self.dl if self.step else None}.get(self.status)  # fmt: skip

    def total(self) -> int:
        return sum(a for *_, a in self.stakes)

    def escrow(self) -> int:
        return 0 if self.status in M_TERMINAL else self.total()

    def side_of(self, user: UUID) -> str | None:
        return next((s for _, u, s, _a in self.stakes if u == user), None)


@dataclass
class MC:
    """A challenge as the model knows it."""

    chid: str
    p: Member
    o: Member
    arb: Member | None
    a: int
    c: int
    f: int
    accept_deadline: datetime
    close_at: datetime
    status: str = "OPEN"
    am: int = 0
    prop_by: Member | None = None
    prop: str | None = None
    window_ends: datetime | None = None
    step: str | None = None  # ARBITER, AGREE, NOMINEE
    dl: datetime | None = None
    noms: dict[UUID, Member] = field(default_factory=dict)
    refused: bool = False
    nominee: Member | None = None
    path: str = ""
    final: str | None = None
    side: str = "YES"
    hidden: bool = False

    def due(self) -> datetime | None:
        return {"OPEN": self.accept_deadline, "ACCEPTED": self.close_at, "CLOSED": self.close_at + H9,
                "PROPOSED": self.window_ends, "DISPUTED": self.dl}.get(self.status)  # fmt: skip

    def escrow(self) -> int:
        if self.status in C_TERMINAL:
            return 0
        return self.a if self.status == "OPEN" else self.am + self.f


class Run:
    """State shared by every example: global money, the current example's people, items and the model clock."""

    def __init__(self, w: World) -> None:
        self.w = w
        self.deposits = 0
        self.balances: dict[UUID, int] = defaultdict(int)
        self.frozen = False
        self.seq = 0
        self.alice: Member
        self.people: list[Member] = []
        self.cid: UUID
        self.mms: list[MM] = []
        self.cms: list[MC] = []
        self.closed = False
        self.staff: Member
        self.keyed: list[tuple[Member, str, Any, UUID, int, bytes, datetime]] = []

    # --- time -------------------------------------------------------------------------------------------------------------
    def now(self) -> datetime:
        return self.w.now()

    def guard(self) -> datetime:
        while True:
            now = self.now()
            ds = [d for x in (*self.mms, *self.cms) if x.status not in (M_TERMINAL | C_TERMINAL) for d in self.edges(x)]
            if not any(0 < (d - now).total_seconds() < MARGIN for d in ds):
                return now
            self.clock(MARGIN + 1)

    @staticmethod
    def edges(x: MM | MC) -> list[datetime]:
        out = [d for d in (x.due(),) if d is not None]
        if isinstance(x, MM):
            out += [x.fallback_at, x.void_at]
            if x.window_ends is not None:
                out.append(x.window_ends)
        return out

    def clock(self, seconds: float) -> None:
        self.w.advance_clock(seconds)
        if seconds >= 1800:  # sessions do not survive days; the people log in again
            for who in [self.alice, *self.people, *([self.staff] if self.closed else [])]:
                who.session = login(who.client, self.w.pool, who.user_id)

    # --- requests -------------------------------------------------------------------------------------------------------------
    def post(self, who: Member, path: str, body: Any = None) -> Any:
        key = uuid4()
        t = self.now()
        r = who.post(path, body, key=key)
        self.keyed.append((who, path, body, key, r.status_code, r.content, t))
        if r.status_code in (200, 201):  # T-PROP-03 at once: the same key answers byte-identically, nothing changes
            again = who.post(path, body, key=key)
            assert (again.status_code, again.content) == (r.status_code, r.content), path
            STATS["replays"] += 1
        return r

    def sync_worker(self, runs: int = 1) -> datetime:
        """Move the clock off every deadline, run the worker, and bring the model to the same instant."""
        self.guard()
        for _ in range(runs):
            self.w.run_worker()
        now = self.now()
        self.advance_all(now)
        return now

    # --- the model's time transitions (contract §3.2) ----------------------------------------------------------------------------
    def advance_all(self, now: datetime) -> None:
        for mm in self.mms:
            self.m_advance(mm, now)
        for cm in self.cms:
            self.c_advance(cm, now)

    def m_settle(self, mm: MM, outcome: str, path: str) -> None:
        pay = reference([(s, str(u), side, a) for s, u, side, a in mm.stakes], outcome)
        for u, amount in pay.items():
            self.balances[UUID(u)] += amount
        assert sum(pay.values()) == mm.total()  # conservation
        mm.status, mm.path, mm.final = "SETTLED", path, outcome
        STATS[f"m_{path}"] += 1

    def m_void(self, mm: MM, path: str) -> None:
        self.m_settle(mm, "CANCELLED", path)

    def electorate(self, mm: MM) -> list[UUID]:
        barred = {mm.resolver.user_id, *mm.claimants, *(u for _, u, _s, _a in mm.stakes)}
        if mm.prop_by is not None:
            barred.add(mm.prop_by.user_id)
        return [m.user_id for m in [self.alice, *self.people] if m.user_id not in barred]

    def learn(self, mm: MM, column: str, base: datetime, hours: float) -> datetime:
        """The recorded instant of an opening: where the contract puts it relative to the model's clock."""
        value = self.w.scalar(f"SELECT {column} FROM dispute WHERE market_id = %s", mm.mid)
        assert isinstance(value, datetime), column
        opened = value - timedelta(hours=hours)
        assert base - timedelta(seconds=1) <= opened <= self.now() + timedelta(seconds=1), (column, opened, base)
        return value

    def waiting(self, mm: MM, now: datetime) -> bool:
        """A settling step is due and waits for the lift (frozen): a request whose own ``advance`` raises (openDispute, join,
        decide, cancel) is then refused with ``SETTLEMENT_FROZEN``; one that skips it (propose, vote, removal) goes on."""
        if not self.frozen or mm.status == "SETTLED":
            return False
        if self.closed:
            return True
        if mm.status == "CLOSED":
            return now >= mm.void_at
        if mm.status == "PROPOSED":
            return mm.window_ends is not None and now >= mm.window_ends
        if mm.status == "DISPUTED":
            if mm.step is None:
                return True
            return mm.dl is not None and now >= mm.dl and (mm.step == "VOTE" or len(self.electorate(mm)) < 2)
        return False

    def m_advance(self, mm: MM, now: datetime) -> None:
        while mm.status != "SETTLED":
            if self.closed:  # CC wins over every other due transition (settling: waits while frozen)
                if not self.frozen:
                    self.m_void(mm, "CC")
                return
            if mm.status == "OPEN" and now >= mm.close_at:
                mm.status = "CLOSED"
                continue
            if mm.status == "CLOSED" and now >= mm.void_at:
                if not self.frozen:
                    self.m_void(mm, "M10")
                return
            if mm.status == "PROPOSED" and mm.window_ends is not None and now >= mm.window_ends:
                if not self.frozen:
                    assert mm.prop is not None
                    self.m_settle(mm, mm.prop, "M12")
                return
            if mm.status == "DISPUTED":
                if mm.step is None:  # no decider: M16 at once
                    if not self.frozen:
                        self.m_void(mm, "M16")
                    return
                assert mm.dl is not None
                if now < mm.dl:
                    return
                if mm.step == "REVIEWER":
                    if len(self.electorate(mm)) >= 2:  # M14a: the vote opens (not settling: continues while frozen)
                        mm.step, mm.votes = "VOTE", {}
                        mm.dl = self.learn(mm, "vote_ends_at", mm.dl, 48)
                        STATS["m_vote_opened"] += 1
                        continue
                    if not self.frozen:
                        self.m_void(mm, "M16")
                    return
                if self.frozen:  # M15 waits
                    return
                tally: dict[str, int] = defaultdict(int)
                for v in mm.votes.values():
                    tally[v] += 1
                top = sorted(tally.items(), key=lambda kv: -kv[1])
                winner = top[0][0] if top and (len(top) == 1 or top[0][1] > top[1][1]) else "INVALID"
                self.m_settle(mm, winner, "M15")
                return
            return

    def c_pay(self, cm: MC, outcome: str, path: str) -> None:
        if outcome in ("YES", "NO"):
            winner = cm.p if outcome == cm.side else cm.o
            self.balances[winner.user_id] += cm.am + cm.f
        else:
            self.balances[cm.p.user_id] += cm.am
            self.balances[cm.o.user_id] += cm.f
        cm.status, cm.path, cm.final = "SETTLED", path, outcome
        STATS[f"c_{path}"] += 1

    def c_advance(self, cm: MC, now: datetime) -> None:
        while cm.status not in C_TERMINAL:
            if self.closed and cm.status != "OPEN":
                if not self.frozen:
                    self.c_pay(cm, "CANCELLED", "CC")
                return
            if self.closed and cm.status == "OPEN":  # released at once (CH-E12 path): a settlement row, proposer line
                if not self.frozen:
                    self.balances[cm.p.user_id] += cm.a
                    cm.status, cm.path, cm.final = "SETTLED", "CC", "CANCELLED"
                    STATS["c_CC"] += 1
                return
            if cm.status == "OPEN" and now >= cm.accept_deadline:
                self.balances[cm.p.user_id] += cm.a
                cm.status, cm.path = "EXPIRED", "H5"
                STATS["c_H5"] += 1
                return
            if cm.status == "ACCEPTED" and now >= cm.close_at:
                cm.status = "CLOSED"
                continue
            due = cm.due()
            if cm.status in ("CLOSED", "PROPOSED", "DISPUTED") and due is not None and now >= due:
                if not self.frozen:
                    if cm.status == "CLOSED":
                        self.c_pay(cm, "CANCELLED", "H9")
                    elif cm.status == "PROPOSED":
                        assert cm.prop is not None
                        self.c_pay(cm, cm.prop, "H11")
                    else:
                        self.c_pay(cm, "CANCELLED", "H15")
                return
            return

    # --- checks -----------------------------------------------------------------------------------------------------------------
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
        assert totals.mirror == totals.liabilities_and_operator_funds  # double entry
        result = ReconcileResult.PASS if mirror == self.deposits == totals.mirror else ReconcileResult.SHORTFALL
        assert result is ReconcileResult.PASS, (mirror, self.deposits, totals.mirror)  # the reserve identity
        if sync:
            self.compare()
        STATS["checks"] += 1

    def progress(self, got: dict[str, Any]) -> None:
        """The closure's progress against the model: never complete while an obligation remains (D110, D117)."""
        pm = sum(1 for m in self.mms if m.status not in M_TERMINAL)
        pc = sum(1 for c in self.cms if c.status not in C_TERMINAL)
        escrow = sum(x.escrow() for x in (*self.mms, *self.cms))
        assert (got["pending_markets"], got["pending_challenges"]) == (pm, pc), (got, pm, pc)
        assert got["financially_complete"] == (pm + pc == 0 and escrow == 0), (got, escrow)
        assert got["waiting_for_freeze"] == (self.frozen and pm + pc > 0), got
        STATS["closure_progress_checked"] += 1

    def compare(self) -> None:
        w, now = self.w, self.now()
        if self.closed:
            r = self.staff.client.get(f"/api/v1/staff/communities/{self.cid}/closure")
            assert r.status_code == 200, r.text
            self.progress(r.json()["data"]["progress"])
        for mm in self.mms:
            row = w.rows("SELECT status, next_due_at FROM market WHERE id = %s", mm.mid)[0]
            assert row[0] == mm.status, (mm.mid, row[0], mm.status, mm.step)
            if mm.status == "SETTLED":
                assert row[1] is None
            else:
                assert row[1] is not None  # no funded non-terminal market without a time exit
                if mm.step is not None or mm.status != "DISPUTED":
                    assert row[1] == mm.due(), (mm.status, mm.step, row[1], mm.due())
                if row[1] <= now:  # a due step that did not run is a frozen settling wait and nothing else
                    settling = mm.status in ("CLOSED", "PROPOSED", "DISPUTED") or self.closed
                    assert self.frozen and settling, (mm.status, mm.step, row[1])
                    STATS["m_frozen_waits_seen"] += 1
            escrow = w.scalar(
                "SELECT balance FROM ledger_account WHERE kind = 'MARKET_ESCROW' AND market_id = %s", mm.mid
            )
            assert escrow == mm.escrow(), (mm.status, escrow, mm.escrow())
            n = w.scalar("SELECT count(*) FROM settlement WHERE market_id = %s", mm.mid)
            assert n == (1 if mm.status == "SETTLED" else 0), (mm.status, n)  # one settlement per settled item
            terminal = [p for p in w.postings(market_id=mm.mid) if p[0] in ("SETTLEMENT", "REFUND")]
            if mm.status == "SETTLED" and mm.total() > 0:
                assert len(terminal) == 1, terminal  # one terminal posting, never a double refund
                kind, entries = terminal[0]
                assert entries.pop("escrow") == -mm.total()
                pay = reference([(s, str(u), side, a) for s, u, side, a in mm.stakes], mm.final or "")
                names = {m.user_id: m.name for m in w.members.values()}
                assert entries == {names[UUID(u)]: a for u, a in pay.items() if a}, (mm.path, mm.final)
            else:
                assert terminal == []
        for cm in self.cms:
            row = w.rows("SELECT status, next_due_at FROM challenge WHERE id = %s", UUID(cm.chid))[0]
            assert row[0] == cm.status, (cm.chid, row[0], cm.status, cm.step)
            if cm.status in C_TERMINAL:
                assert row[1] is None
            else:
                assert row[1] is not None and row[1] == cm.due(), (cm.status, cm.step, row[1], cm.due())
                if row[1] <= now:
                    settling = cm.status in ("CLOSED", "PROPOSED", "DISPUTED") or self.closed
                    assert self.frozen and settling, (cm.status, cm.step, row[1])
                    STATS["c_frozen_waits_seen"] += 1
            escrow = w.scalar("SELECT balance FROM ledger_account WHERE kind = 'CHALLENGE_ESCROW' AND challenge_id = %s",
                              UUID(cm.chid))  # fmt: skip
            assert escrow == cm.escrow(), (cm.status, escrow)
            n = w.scalar("SELECT count(*) FROM settlement WHERE challenge_id = %s", UUID(cm.chid))
            assert n == (1 if cm.status == "SETTLED" else 0), (cm.status, cm.path, n)
            lines = [p for p in w.postings(challenge_id=UUID(cm.chid)) if p[0] in ("SETTLEMENT", "REFUND")]
            assert len(lines) == (1 if cm.status == "SETTLED" else 0), (cm.path, lines)  # one terminal posting
        STATS["compares"] += 1


# --- market actions ------------------------------------------------------------------------------------------------------------


def pick(items: list[Any], i: int) -> Any:
    return items[i % len(items)] if items else None


def m_new(run: Run, op: tuple[Any, ...]) -> None:
    _, resolver_alt, reviewer, vis, close_choice, seeds = op
    if len(run.mms) >= 5 or run.closed:
        return
    people = run.people  # B..G
    creator = people[0]
    resolver = run.alice if resolver_alt else people[0]
    rev = None if not reviewer else people[1]
    close_in = [1200.0, 3600.0, 7200.0][close_choice % 3]
    run.guard()
    m = make_market(run.w, creator, run.cid, visibility=("NAMES_HIDDEN" if vis else "OPEN"), resolver=resolver,
                    reviewer=rev, close_in=close_in)  # fmt: skip
    run.mms.append(MM(m.id, creator, resolver, rev, m.close_at, m.resolve_by))
    STATS["m_created"] += 1
    for k, (who_i, side_i, amount_i) in enumerate(seeds):  # a funded market: the opening stakes
        m_predict(run, ("p", len(run.mms) - 1, who_i, side_i, amount_i + k))
    run.check(sync=False)


def m_predict(run: Run, op: tuple[Any, ...]) -> None:
    _, i, who_i, side_i, amount_i = op
    mm: MM | None = pick(run.mms, i)
    if mm is None or run.closed:
        return
    barred = {mm.resolver.user_id, run.alice.user_id, *(mm.reviewer.user_id for _ in [0] if mm.reviewer)}
    who = pick([p for p in run.people if p.user_id not in barred], who_i)
    if who is None:
        return
    now = run.sync_worker()
    side = mm.side_of(who.user_id) or ("YES" if side_i % 2 else "NO")
    amount = (1 + amount_i % 20) * YAP
    held = sum(a for _, u, _s, a in mm.stakes if u == who.user_id)
    if mm.status != "OPEN" or run.balances[who.user_id] < amount or held + amount > 100 * YAP:
        return
    r = predict(who, mm.mid, side, amount)
    assert r.status_code == 201, r.text
    mm.stakes.append((len(mm.stakes) + 1, who.user_id, side, amount))
    run.balances[who.user_id] -= amount
    assert now < mm.close_at
    STATS["m_predict"] += 1
    run.check(sync=False)


def expect(r: Any, legal: bool, frozen_block: bool, what: str) -> bool:
    """The response must be the model's: 2xx when legal and not frozen, 503 ``SETTLEMENT_FROZEN`` when only the freeze
    blocks it, a 4xx otherwise. Returns whether the action took effect."""
    if legal and not frozen_block:
        assert r.status_code in (200, 201), (what, r.status_code, r.text)
        STATS[f"{what}_ok"] += 1
        return True
    if legal and frozen_block:
        assert r.status_code == 503 and r.json().get("code") == "SETTLEMENT_FROZEN", (what, r.status_code, r.text)
        STATS[f"{what}_frozen"] += 1
        return False
    assert 400 <= r.status_code < 500 or r.status_code == 503, (what, r.status_code, r.text)
    STATS[f"{what}_refused"] += 1
    return False


def m_act(run: Run, i: int, action: str, who_i: int, arg: int, *, probe: bool = True) -> None:
    mm: MM | None = pick(run.mms, i)
    if mm is None or run.closed:
        return
    now = run.sync_worker()
    w = run.w
    base = f"/api/v1/markets/{mm.mid}"
    stakers = [p for p in run.people if mm.side_of(p.user_id)]
    who_pool = [run.alice, *run.people]
    if action == "cancel":
        legal = mm.status in ("OPEN", "CLOSED")
        if not legal and not probe:
            return
        r = run.post(run.alice, f"{base}/cancellation", {"reason": "The question cannot be resolved."})
        if expect(r, legal, run.frozen, "m_cancel"):
            run.m_void(mm, "M7")
    elif action == "remove":
        legal = not mm.hidden  # an ended market is only hidden (HIDE, no YAP); a second removal is refused
        funded = mm.status in ("OPEN", "CLOSED", "PROPOSED", "DISPUTED")
        if not legal and not probe:
            return
        r = remove_market(staff_member(w, "MODERATOR"), str(mm.mid), "It breaks the house rules.")
        if expect(r, legal, run.frozen and funded, "m_remove"):
            mm.hidden = True
            if funded:
                run.m_void(mm, "M8")
    elif action == "propose":
        fallback = who_i % 2 == 1 and mm.resolver is not run.alice
        who = run.alice if fallback else mm.resolver
        outcome = ["YES", "NO", "INVALID"][arg % 3]
        legal = mm.status == "CLOSED" and now < mm.void_at and (not fallback or now >= mm.fallback_at)
        if not legal and not probe:
            return
        r = run.post(who, f"{base}/resolution", {"outcome": outcome, "evidence": EVIDENCE})
        if expect(r, legal, False, "m_propose_fallback" if fallback else "m_propose"):
            mm.status, mm.prop_by, mm.prop = "PROPOSED", who, outcome
            ends = w.scalar("SELECT window_ends_at FROM resolution WHERE market_id = %s", mm.mid)
            assert abs((ends - (now + timedelta(seconds=DAY))).total_seconds()) < 5  # t + dispute window (24 h)
            mm.window_ends = ends
    elif action == "dispute":
        who = pick(stakers, who_i) or pick(who_pool, who_i)
        in_window = mm.window_ends is not None and now < mm.window_ends
        is_staker = mm.side_of(who.user_id) is not None
        join = mm.status == "DISPUTED"
        legal = (
            mm.status in ("PROPOSED", "DISPUTED") and in_window and is_staker and mm.prop_by is not who
            and who.user_id not in mm.claimants
        )  # fmt: skip
        if not legal and not probe:
            return
        r = run.post(
            who, f"{base}/disputes", {"ground": "WRONG_OUTCOME", "reason": "The official source says otherwise."}
        )
        if expect(r, legal, run.waiting(mm, now), "m_join" if join else "m_dispute"):
            mm.claimants.add(who.user_id)
            if join:
                return
            mm.status = "DISPUTED"
            if mm.reviewer is not None:  # eligible by construction: never stakes, never resolver, proposer or claimant
                mm.step = "REVIEWER"
                mm.dl = run.learn(mm, "decider_deadline", now, 72)
            elif len(run.electorate(mm)) >= 2:
                mm.step = "VOTE"
                mm.dl = run.learn(mm, "vote_ends_at", now, 48)
                STATS["m_vote_opened"] += 1
            else:
                mm.step = None  # no decider: the next advance voids (M16)
    elif action == "decide":
        who = mm.reviewer or pick(who_pool, who_i)
        kind = ["CONFIRM", "CHANGE", "INVALID"][arg % 3]
        legal = (mm.status == "DISPUTED" and mm.step == "REVIEWER" and who is mm.reviewer and mm.dl is not None
                 and now < mm.dl and not (kind == "CONFIRM" and mm.prop == "INVALID"))  # fmt: skip
        changed = "NO" if mm.prop == "YES" else "YES"
        if not legal and not probe:
            return
        body = {
            "decision": kind,
            "reason": "I compared both sources.",
            **({"outcome": changed} if kind == "CHANGE" else {}),
        }
        r = run.post(who, f"{base}/dispute/decision", body)
        if expect(r, legal, run.frozen, "m_decide"):
            final = {"CONFIRM": mm.prop, "CHANGE": changed, "INVALID": "INVALID"}[kind]
            assert final is not None
            run.m_settle(mm, final, "M14")
    elif action == "vote":
        voters = [m for m in who_pool if m.user_id in run.electorate(mm) and m.user_id not in mm.votes]
        who = pick(voters, who_i) if not probe and voters else pick(who_pool, who_i)
        v = ["YES", "NO", "INVALID"][arg % 3]
        legal = (mm.status == "DISPUTED" and mm.step == "VOTE" and mm.dl is not None and now < mm.dl
                 and who.user_id in run.electorate(mm) and who.user_id not in mm.votes)  # fmt: skip
        if not legal and not probe:
            return
        r = run.post(who, f"{base}/dispute/votes", {"vote": v})
        if expect(r, legal, False, "m_vote"):  # a vote moves no YAP: it continues while frozen
            mm.votes[who.user_id] = v
    run.check(sync=False)


def m_walk(run: Run, op: tuple[Any, ...]) -> None:
    """Natural next action of one market at each step (so that random sequences reach the vote, the tally and the voids)."""
    _, i, picks, outcome = op
    for step in range(10):
        mm: MM | None = pick(run.mms, i)
        if mm is None or run.closed:
            return
        v = picks[step % len(picks)]
        run.sync_worker()
        STATS[f"mwalk_at_{mm.status}"] += 1
        match mm.status:
            case "OPEN":
                m_predict(run, ("p", i, v, v // 2, v + step))
                if v % 5 == 0:
                    run.clock(max(0.0, (mm.close_at - run.now()).total_seconds()) + MARGIN + 1)
            case "CLOSED":
                fallback = v % 3 == 0 and mm.resolver is not run.alice  # the owner proposes after resolve_by + 72 h
                if v % 4 == 0 or fallback:
                    run.clock(max(0.0, (mm.fallback_at - run.now()).total_seconds()) + MARGIN + 1)
                m_act(run, i, "propose", 1 if fallback else v * 2, outcome, probe=False)
            case "PROPOSED":
                m_act(run, i, "dispute", v, v)
                if v % 2 == 0:  # a second participant joins the open dispute (M13)
                    m_act(run, i, "dispute", v + 1, v)
            case "DISPUTED":
                if mm.step == "REVIEWER" and v % 3 != 0:
                    m_act(run, i, "decide", v, outcome, probe=False)
                elif mm.step == "VOTE":
                    for k in range(1 + v % 4):
                        m_act(run, i, "vote", v + k, v + k, probe=False)
                    if mm.dl is not None:
                        run.clock(max(0.0, (mm.dl - run.now()).total_seconds()) + MARGIN + 1)
                elif mm.dl is not None:
                    run.clock(max(0.0, (mm.dl - run.now()).total_seconds()) + MARGIN + 1)
            case _:
                return


# --- challenge actions ------------------------------------------------------------------------------------------------------


def c_new(run: Run, op: tuple[Any, ...]) -> None:
    _, pi, oi, arb_i, combo, accept_now, accept_arb = op
    if len(run.cms) >= 4 or run.closed:
        return
    people = run.people
    p, o = people[pi % len(people)], people[oi % len(people)]
    if p is o:
        return
    arb = None if arb_i % 3 == 0 else pick([x for x in [run.alice, *people] if x not in (p, o)], arb_i)
    a, c, f = COMBOS[combo % len(COMBOS)]
    if run.balances[p.user_id] < a or run.balances[o.user_id] < f:
        return
    run.sync_worker()
    extra: dict[str, Any] = {} if arb is None else {"arbiter_member_id": run.w.member_id(run.cid, arb)}
    resp = p.post(f"/api/v1/communities/{run.cid}/challenges", challenge_body(run.w, run.cid, o, a=a, c=c, **extra))
    if resp.status_code != 201:  # SEC-CH4/5 limits (pair cooldown, open limit) are not modelled: not applicable
        STATS["c_create_refused"] += 1
        return
    data = resp.json()["data"]
    now = run.now()
    cm = MC(str(data["challenge_id"]), p, o, arb, a, c, f, now + timedelta(seconds=3600), now + timedelta(seconds=7200))
    cm.accept_deadline = datetime.fromisoformat(str(data["accept_deadline"]).replace("Z", "+00:00"))
    cm.close_at = datetime.fromisoformat(str(data["close_at"]).replace("Z", "+00:00"))
    run.balances[p.user_id] -= a
    run.cms.append(cm)
    STATS["c_created"] += 1
    if accept_now:
        c_accept(run, ("accept", len(run.cms) - 1, accept_arb))
    run.check(sync=False)


def c_accept(run: Run, op: tuple[Any, ...]) -> None:
    _, i, accept_arb = op
    cm: MC | None = pick(run.cms, i)
    if cm is None or run.closed:
        return
    now = run.sync_worker()
    if cm.status != "OPEN" or now >= cm.accept_deadline or run.balances[cm.o.user_id] < cm.f:
        return
    am = (cm.a * cm.f) // cm.c  # A = floor(a·F/c), Python integers
    if am < 1:
        return
    r = accept_challenge(cm.o, cm.chid, cm.f, am, accept_arbiter=(bool(accept_arb) if cm.arb else None))
    assert r.status_code == 200, r.text
    cm.am, cm.status = am, "ACCEPTED"
    if cm.arb is not None and not accept_arb:
        cm.arb = None  # the opponent did not accept the named arbiter: a no-arbiter challenge
    run.balances[cm.o.user_id] -= cm.f
    run.balances[cm.p.user_id] += cm.a - am  # the unmatched part of ``a`` is released at the acceptance
    STATS["c_accepted"] += 1
    run.check(sync=False)


def c_learn(run: Run, cm: MC, column: str, base: datetime, hours: float) -> datetime:
    value = run.w.scalar(f"SELECT {column} FROM dispute WHERE challenge_id = %s", UUID(cm.chid))
    assert isinstance(value, datetime), column
    opened = value - timedelta(hours=hours)
    assert base - timedelta(seconds=1) <= opened <= run.now() + timedelta(seconds=1), (column, opened, base)
    return value


def c_act(run: Run, i: int, action: str, who_i: int, arg: int, *, probe: bool = True) -> None:
    cm: MC | None = pick(run.cms, i)
    if cm is None or run.closed:
        return
    now = run.sync_worker()
    w = run.w
    base = f"/api/v1/challenges/{cm.chid}"
    both = [cm.p, cm.o]
    if action == "propose":
        who = both[who_i % 2]
        outcome = ["YES", "NO", "INVALID"][arg % 3]
        legal = cm.status == "CLOSED" and now < cm.close_at + H9
        if not legal and not probe:
            return
        r = propose_challenge(who, cm.chid, outcome)
        if expect(r, legal, False, "c_propose"):
            cm.status, cm.prop_by, cm.prop = "PROPOSED", who, outcome
            ends = w.scalar("SELECT window_ends_at FROM resolution WHERE challenge_id = %s", UUID(cm.chid))
            assert abs((ends - (now + timedelta(seconds=DAY))).total_seconds()) < 5
            cm.window_ends = ends
    elif action == "confirm":
        who = both[who_i % 2]
        legal = (
            cm.status == "PROPOSED" and cm.prop_by is not who and cm.window_ends is not None and now < cm.window_ends
        )
        if not legal and not probe:
            return
        r = run.post(who, f"{base}/confirmation")
        if expect(r, legal, run.frozen, "c_confirm"):
            assert cm.prop is not None
            run.c_pay(cm, cm.prop, "H10")
    elif action == "disagree":
        who = both[who_i % 2]
        legal = (
            cm.status == "PROPOSED" and cm.prop_by is not who and cm.window_ends is not None and now < cm.window_ends
        )
        if not legal and not probe:
            return
        r = run.post(who, f"{base}/disagreement", {"reason": "The record says otherwise."})
        if expect(r, legal, False, "c_disagree"):
            cm.status = "DISPUTED"
            if cm.arb is not None:
                cm.step, cm.dl = "ARBITER", c_learn(run, cm, "decider_deadline", now, 72)
            else:
                cm.step, cm.dl = "AGREE", c_learn(run, cm, "agreement_deadline", now, 48)
    elif action == "refuse":
        who = cm.arb or pick([run.alice, *run.people], who_i)
        legal = cm.status == "DISPUTED" and cm.step == "ARBITER" and who is cm.arb and cm.dl is not None and now < cm.dl
        if not legal and not probe:
            return
        r = run.post(who, f"{base}/arbitration-refusal")
        if expect(r, legal, False, "c_refusal"):  # moves no YAP, continues while frozen
            cm.step, cm.refused = "AGREE", True
            cm.dl = c_learn(run, cm, "agreement_deadline", now, 48)
    elif action == "nominate":
        who = both[who_i % 2]
        everyone = [run.alice, *run.people]
        fit = [x for x in everyone if x not in (cm.p, cm.o) and not (cm.refused and x is cm.arb)]
        nominee = pick(fit if not probe and fit else everyone, arg)  # a walk names an eligible nominee
        eligible = nominee not in (cm.p, cm.o) and not (cm.refused and nominee is cm.arb)
        legal = cm.status == "DISPUTED" and cm.step == "AGREE" and cm.dl is not None and now < cm.dl and eligible
        if not legal and not probe:
            return
        r = nominate(who, cm.chid, w.member_id(run.cid, nominee))
        if expect(r, legal, False, "c_nominate"):
            cm.noms[who.user_id] = nominee
            other = cm.o if who is cm.p else cm.p
            if cm.noms.get(other.user_id) is nominee:  # H13: two matching nominations assign the decider
                cm.step, cm.nominee = "NOMINEE", nominee
                cm.dl = c_learn(run, cm, "decider_deadline", now, 72)
                STATS["c_h13_assigned"] += 1
    elif action == "decide":
        decider = cm.nominee if cm.step == "NOMINEE" else cm.arb
        who = decider or pick([run.alice, *run.people], who_i)
        kind = ["CONFIRM", "CHANGE", "INVALID"][arg % 3]
        legal = (cm.status == "DISPUTED" and cm.step in ("ARBITER", "NOMINEE") and who is decider and cm.dl is not None
                 and now < cm.dl and not (kind == "CONFIRM" and cm.prop == "INVALID"))  # fmt: skip
        changed = "NO" if cm.prop == "YES" else "YES"
        if not legal and not probe:
            return
        body = {"decision": kind, "reason": "I compared both sources and the record decides it.",
                **({"outcome": changed} if kind == "CHANGE" else {})}  # fmt: skip
        r = run.post(who, f"{base}/decision", body)
        if expect(r, legal, run.frozen, "c_decide"):
            final = {"CONFIRM": cm.prop, "CHANGE": changed, "INVALID": "INVALID"}[kind]
            assert final is not None
            run.c_pay(cm, final, "DECIDE")
    elif action == "remove":
        legal = not cm.hidden
        funded = cm.status not in C_TERMINAL
        if not legal and not probe:
            return
        r = remove_challenge(staff_member(w, "MODERATOR"), cm.chid, "It breaks the house rules.")
        if expect(r, legal, run.frozen and funded, "c_remove"):
            cm.hidden = True
            if cm.status == "OPEN":
                run.balances[cm.p.user_id] += cm.a
                cm.status, cm.path, cm.final = "SETTLED", "M8", "CANCELLED"
            elif funded:
                run.c_pay(cm, "CANCELLED", "M8")
    run.check(sync=False)


def c_walk(run: Run, op: tuple[Any, ...]) -> None:
    _, i, picks, outcome = op
    for step in range(10):
        cm: MC | None = pick(run.cms, i)
        if cm is None or run.closed:
            return
        v = picks[step % len(picks)]
        run.sync_worker()
        STATS[f"cwalk_at_{cm.status}"] += 1
        wait = lambda t: run.clock(max(0.0, (t - run.now()).total_seconds()) + MARGIN + 1)  # noqa: E731
        match cm.status:
            case "OPEN":
                c_accept(run, ("accept", i, v % 3 != 0))
                if cm.status == "OPEN":
                    return
            case "ACCEPTED":
                wait(cm.close_at)
            case "CLOSED":
                c_act(run, i, "propose", v, outcome, probe=False)
            case "PROPOSED":
                c_act(run, i, "confirm" if v % 5 == 0 else "disagree", v + 1, v, probe=False)
            case "DISPUTED":
                if cm.step == "ARBITER":
                    if v % 3 == 0:
                        c_act(run, i, "refuse", v, v, probe=False)
                    elif v % 3 == 1:
                        c_act(run, i, "decide", v, outcome, probe=False)
                    elif cm.dl is not None:
                        wait(cm.dl)
                elif cm.step == "AGREE":
                    nominee = v % 7
                    c_act(run, i, "nominate", 0, nominee, probe=False)
                    if v % 4 != 0:
                        c_act(run, i, "nominate", 1, nominee if v % 2 else nominee + 1, probe=False)
                    elif cm.dl is not None:
                        wait(cm.dl)
                elif cm.step == "NOMINEE":
                    if v % 3 != 0:
                        c_act(run, i, "decide", v, outcome, probe=False)
                    elif cm.dl is not None:
                        wait(cm.dl)
            case _:
                return


# --- the example -------------------------------------------------------------------------------------------------------------


def do_close(run: Run) -> None:
    if run.closed:
        return
    run.sync_worker()
    data = close_community(run.w, run.cid)
    run.closed = True
    STATS["closure"] += 1
    run.staff = staff_member(run.w, "OPERATOR")
    run.progress(data["progress"])
    run.advance_all(run.now())
    run.check(sync=False)


def do_worker(run: Run, n: int) -> None:
    run.sync_worker(n)  # a duplicate run is the second iteration: it must change nothing the model does not know
    run.check(sync=True)


def do_freeze(run: Run, on: bool) -> None:
    w = run.w
    if on and not run.frozen:
        run.sync_worker()  # bring the database to the model's state first (the worker polls every few seconds)
        _freeze(w, flags.FreezeFlag.SETTLEMENT_FROZEN)
        run.frozen = True
    elif not on and run.frozen:
        _lift(w, flags.FreezeFlag.SETTLEMENT_FROZEN)
        run.frozen = False
    run.check(sync=False)


def to_due(run: Run, kind: int, i: int) -> None:
    items = run.mms if kind % 2 == 0 else run.cms
    x = pick(items, i)
    if x is None:
        return
    edges = [d for d in run.edges(x) if d > run.now()]
    if edges:
        run.clock(max(0.0, (min(edges) - run.now()).total_seconds()) + MARGIN + 1)
    run.check(sync=False)


idx = st.integers(0, 7)
ops = st.one_of(
    st.tuples(
        st.just("mnew"),
        st.booleans(),
        st.booleans(),
        st.booleans(),
        st.integers(0, 2),
        st.lists(st.tuples(idx, st.integers(0, 1), st.integers(0, 40)), min_size=2, max_size=5),
    ),
    st.tuples(st.just("mpred"), idx, idx, idx, st.integers(0, 40)),
    *[st.tuples(st.just("mwalk"), idx, st.lists(st.integers(0, 60), min_size=3, max_size=6), st.integers(0, 2))] * 8,
    st.tuples(
        st.just("mact"),
        idx,
        st.sampled_from(["cancel", "remove", "propose", "dispute", "decide", "vote"]),
        idx,
        st.integers(0, 5),
    ),
    st.tuples(st.just("cnew"), idx, idx, idx, st.integers(0, 2), st.booleans(), st.booleans()),
    st.tuples(st.just("caccept"), idx, st.booleans()),
    *[st.tuples(st.just("cwalk"), idx, st.lists(st.integers(0, 60), min_size=3, max_size=6), st.integers(0, 2))] * 5,
    st.tuples(
        st.just("cact"),
        idx,
        st.sampled_from(["propose", "confirm", "disagree", "refuse", "nominate", "decide", "remove"]),
        idx,
        st.integers(0, 5),
    ),
    st.tuples(st.just("clock"), st.sampled_from([5.0, 120.0, 3600.0, 7 * 3600.0, 80 * 3600.0, 200 * 3600.0])),
    st.tuples(st.just("to_due"), idx, idx),
    st.tuples(st.just("worker"), st.integers(1, 2)),
    st.tuples(st.just("freeze"), st.booleans()),
    st.tuples(st.just("close")),
)


@settings(
    max_examples=EXAMPLES,
    deadline=None,
    derandomize=True,  # reproducible runs: the coverage assertions below hold for the fixed example set
    phases=[Phase.explicit, Phase.reuse, Phase.generate],
    suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow, HealthCheck.data_too_large],
)
@given(data=st.data())
def test_t_prop_02_03_m18_random_actions_keep_every_invariant(world: World, data: st.DataObject) -> None:
    try:
        _example(world, data)
    except Exception:
        traceback.print_exc()  # an example against shared database state cannot always be replayed by Hypothesis
        raise


def _example(world: World, data: st.DataObject) -> None:
    w = world
    run: Run = getattr(world, "_m18_run", None) or Run(w)
    world._m18_run = run  # type: ignore[attr-defined]
    run.seq += 1
    n = run.seq
    run.mms, run.cms, run.closed, run.keyed = [], [], False, []
    run.alice = w.member(f"A{n}")
    run.people = [w.member(f"{x}{n}") for x in "BCDEFG"]
    run.cid = w.community(run.alice, run.people, stake_cap=100 * YAP, dispute_window_s=DAY)
    for who in run.people:
        w.fund(who, 300 * YAP)
        run.balances[who.user_id] += 300 * YAP
        run.deposits += 300 * YAP
    for op in data.draw(st.lists(ops, min_size=12, max_size=30), label="steps"):
        kind = op[0]
        if kind == "mnew":
            m_new(run, op)
        elif kind == "mpred":
            m_predict(run, op)
        elif kind == "mwalk":
            m_walk(run, op)
        elif kind == "mact":
            m_act(run, op[1], op[2], op[3], op[4])
        elif kind == "cnew":
            c_new(run, op)
        elif kind == "caccept":
            c_accept(run, op)
        elif kind == "cwalk":
            c_walk(run, op)
        elif kind == "cact":
            c_act(run, op[1], op[2], op[3], op[4])
        elif kind == "clock":
            run.clock(op[1])
            run.check(sync=False)
        elif kind == "to_due":
            to_due(run, op[1], op[2])
        elif kind == "worker":
            do_worker(run, op[1])
        elif kind == "freeze":
            do_freeze(run, op[1])
        elif kind == "close":
            if data.draw(st.integers(0, 5), label="closure now?") == 0:  # closures are rarer: they end the example
                do_close(run)
    # T-PROP-03: lift the freeze, settle what is due, replay a random prefix of the keyed accepted requests that are
    # still inside the 24 h idempotency retention: identical answers, nothing changes
    do_freeze(run, False)
    run.sync_worker()
    run.check(sync=True)
    now = run.now()
    mine = [k for k in run.keyed if 200 <= k[4] < 300 and (now - k[6]) < timedelta(hours=23)]
    prefix = min(data.draw(st.integers(0, 40), label="replay prefix"), len(mine))  # a draw independent of the state
    counts = (
        "SELECT (SELECT count(*) FROM posting), (SELECT count(*) FROM receipt), (SELECT count(*) FROM log_entry),"
        " (SELECT count(*) FROM settlement), (SELECT count(*) FROM dispute), (SELECT count(*) FROM dispute_vote),"
        " (SELECT count(*) FROM challenge_decider_nomination),"
        " (SELECT md5(string_agg(status || coalesce(next_due_at::text, ''), ',' ORDER BY id)) FROM market),"
        " (SELECT md5(string_agg(status || coalesce(next_due_at::text, ''), ',' ORDER BY id)) FROM challenge)"
    )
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


def run_to_the_end(run: Run) -> None:
    """The freeze is lifted; the clock alone takes every item to a terminal state with zero escrow."""
    w = run.w
    for _ in range(40):
        pending = [x for x in (*run.mms, *run.cms) if x.status not in (M_TERMINAL | C_TERMINAL)]
        if not pending:
            break
        dues = [d for x in pending for d in run.edges(x)]
        target = max(dues) if dues else run.now()
        run.clock(max(0.0, (target - run.now()).total_seconds()) + MARGIN + 1)
        run.sync_worker()
    assert all(x.status in (M_TERMINAL | C_TERMINAL) for x in (*run.mms, *run.cms))
    run.check(sync=True)
    assert w.scalar("SELECT count(*) FROM market WHERE community_id = %s AND status NOT IN ('SETTLED', 'REJECTED')",
                    run.cid) == 0  # fmt: skip
    assert w.scalar("SELECT count(*) FROM challenge WHERE community_id = %s AND ended_at IS NULL", run.cid) == 0
    assert w.scalar(
        """SELECT coalesce(sum(a.balance), 0) FROM ledger_account a
             LEFT JOIN market m ON m.id = a.market_id LEFT JOIN challenge c ON c.id = a.challenge_id
            WHERE a.kind IN ('MARKET_ESCROW', 'CHALLENGE_ESCROW') AND (m.community_id = %s OR c.community_id = %s)""",
        run.cid, run.cid,
    ) == 0  # no stranded escrow  # fmt: skip
    assert w.run_worker() == 0  # a duplicate run after the end changes nothing
    for mm in run.mms:
        if mm.status == "SETTLED":
            STATS[f"m_final_{mm.final}"] += 1
    run.check(sync=True)


def test_zz_report_property_statistics() -> None:
    """Prints the counters of the stateful run (``-s``); asserts that the M1.8 paths were exercised (the example set is
    derandomized, so these counts do not vary from run to run)."""
    print("T-PROP-02/03 M1.8 statistics:", dict(sorted(STATS.items())))
    if STATS.get("examples"):
        for key in (
            "m_created", "m_predict", "replays", "compares", "closure_progress_checked", "m_propose_ok", "m_dispute_ok",
            "m_join_ok", "m_decide_ok", "m_vote_ok", "m_vote_opened", "m_M15", "m_M16", "m_M10", "m_CC", "m_frozen_waits_seen",
            "c_created", "c_accepted", "c_propose_ok", "c_disagree_ok", "c_nominate_ok", "c_h13_assigned", "c_H15",
            "c_confirm_ok", "c_remove_frozen", "c_frozen_waits_seen",
        ):  # fmt: skip
            assert STATS[key] > 0, key
