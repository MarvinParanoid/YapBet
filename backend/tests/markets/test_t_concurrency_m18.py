"""T-CONC for M1.8 (contracts §3.8, §5.1, §10.1 stream D): the races the streams' own tests do not cover, on real PostgreSQL
with several connections, each ending with the invariants (``assert_invariants``), a **zero deadlock counter**
(``pg_stat_database.deadlocks``: no ``40P01``) and the settlement rules (one ``settlement`` row, one terminal posting, exact
refunds).

* vote vs tally vs two workers at ``vote_ends_at``: the cast is refused, the tally counts what was recorded, once;
* reviewer decision vs M14a vs two workers at ``decider_deadline``: the decision is refused, the vote opens, nothing settles;
* the report-decision path (community → report row → remover) against the closure cascade, a member action and two
  workers at once: the market ends in exactly one void, whichever lock came first;
* the closure cascade against member actions and the worker on markets and challenges of every state;
* a soak with markets, challenges, reports, removals and a closure under concurrent members, workers and a moving
  clock: no ``5xx``, zero ``40P01``, invariants clean, every item terminal with zero escrow."""

from __future__ import annotations

import random
import threading
import time
from collections import Counter
from typing import Any
from uuid import UUID

import pytest

from tests.challenges.b8_support import nominate, remove_challenge, remove_market
from tests.challenges.c_support import decide as ch_decide
from tests.challenges.c_support import disagree
from tests.challenges.test_f_challenges import accept as ch_accept
from tests.challenges.test_f_challenges import challenge_body
from tests.challenges.test_f_challenges import propose as ch_propose
from tests.markets.a18_support import dispute, propose, vote
from tests.markets.a_support import Staff
from tests.markets.s0_support import YAP, Cast, advance_to, cast, close_market, make_market, place, refresh
from tests.markets.world import DAY, Member, World, code
from tests.moderation.support import decide as decide_report
from tests.moderation.support import report
from tests.support.auth import login

pytestmark = pytest.mark.db

SOAK_SECONDS = 14.0
ALLOWED = {200, 201, 202, 400, 401, 403, 404, 409, 422, 429}  # a refusal is fine; a 500 or 503 is a defect


def deadlocks(w: World) -> int:
    return int(w.scalar("SELECT deadlocks FROM pg_stat_database WHERE datname = current_database()"))


def terminal_postings(w: World, market_id: Any) -> int:
    return int(
        w.scalar("SELECT count(*) FROM posting WHERE market_id = %s AND kind IN ('SETTLEMENT', 'REFUND')", market_id)
    )


def barrier_race(jobs: dict[str, Any]) -> dict[str, Any]:
    """Run every job in its own thread released by one barrier; returns each job's result."""
    barrier = threading.Barrier(len(jobs))
    out: dict[str, Any] = {}

    def run(name: str, fn: Any) -> None:
        barrier.wait()
        out[name] = fn()

    threads = [threading.Thread(target=run, args=(n, f)) for n, f in jobs.items()]
    for t in threads:
        t.start()
    for t in threads:
        t.join(40)
    assert not any(t.is_alive() for t in threads)
    return out


def open_voting(w: World, c: Cast) -> Any:
    """Bob YES 30 and Carol NO 20; Alice proposes NO, Bob disputes; no reviewer: the vote opens (Dave, Erin, Frank)."""
    m = make_market(w, c.alice, c.cid)
    place(m, c.bob, "YES", 30 * YAP)
    place(m, c.carol, "NO", 20 * YAP)
    m = close_market(w, m)
    assert propose(c.alice, m, "NO").status_code == 201
    assert dispute(c.bob, m).status_code == 201
    assert w.scalar("SELECT status FROM dispute WHERE market_id = %s", m.id) == "VOTING"
    return refresh(w, m)


def test_vote_vs_tally_vs_two_workers_at_the_deadline_settle_once(world: World) -> None:
    """Barrier race (three rounds): the vote has just closed (nothing has run yet); a late cast, another late cast and two
    workers start together. Whoever takes the lock first runs the tally; the casts are refused; one settlement, the
    plurality of the *recorded* vote (Dave YES alone → YES), one terminal posting, no deadlock."""
    w = world
    before = deadlocks(w)
    for _ in range(3):
        c = cast(w)
        m = open_voting(w, c)
        assert vote(c.dave, m, "YES").status_code == 201  # recorded before the close
        d = w.scalar("SELECT vote_ends_at FROM dispute WHERE market_id = %s", m.id)
        advance_to(w, d, 2)  # the vote has closed by two seconds; no worker has run
        assert w.scalar("SELECT status FROM market WHERE id = %s", m.id) == "DISPUTED"
        erin, frank = w.second_client(c.erin), w.second_client(c.frank)
        out = barrier_race({
            "w1": w.run_worker, "w2": w.run_worker,
            "erin": lambda m=m, e=erin: vote(e, m, "NO"), "frank": lambda m=m, f=frank: vote(f, m, "NO"),
        })  # fmt: skip
        for name in ("erin", "frank"):
            assert out[name].status_code == 409 and code(out[name]) == "INVALID_STATE", (name, out[name].text)
        assert w.scalar("SELECT status FROM market WHERE id = %s", m.id) == "SETTLED"
        assert w.scalar("SELECT count(*) FROM settlement WHERE market_id = %s", m.id) == 1
        assert terminal_postings(w, m.id) == 1
        assert (
            w.scalar(
                "SELECT count(*) FROM dispute_vote WHERE dispute_id = (SELECT id FROM dispute WHERE market_id = %s)",
                m.id,
            )
            == 1
        )
        # independent figures: plurality YES, Bob (YES 30) takes the 50 pool; Carol 0
        assert (w.balance(c.bob), w.balance(c.carol)) == (120 * YAP, 80 * YAP)
        assert out["w1"] + out["w2"] <= 1
    w.assert_invariants()
    assert deadlocks(w) == before


def test_reviewer_decision_vs_the_reviewers_deadline_vs_two_workers(world: World) -> None:
    """At ``decider_deadline`` (72 h): the reviewer's decision and two workers start together. M14a wins at the instant:
    the decision is refused, the vote opens (≥ 2 eligible), nothing settles, nothing is refunded, no deadlock."""
    w = world
    before = deadlocks(w)
    for _ in range(3):
        c = cast(w)
        m = make_market(w, c.alice, c.cid, reviewer=c.erin)
        place(m, c.bob, "YES", 30 * YAP)
        place(m, c.carol, "NO", 20 * YAP)
        m = close_market(w, m)
        assert propose(c.alice, m, "NO").status_code == 201
        assert dispute(c.bob, m).status_code == 201
        d = w.scalar("SELECT decider_deadline FROM dispute WHERE market_id = %s", m.id)
        advance_to(w, d, 2)
        reviewer = w.second_client(c.erin)
        out = barrier_race({
            "w1": w.run_worker, "w2": w.run_worker,
            "decide": lambda m=m, r=reviewer: r.post(f"/api/v1/markets/{m.id}/dispute/decision",
                                                     {"decision": "CONFIRM", "reason": "The source confirms."}),
        })  # fmt: skip
        assert out["decide"].status_code == 409, out["decide"].text
        assert w.scalar("SELECT status FROM market WHERE id = %s", m.id) == "DISPUTED"
        assert w.scalar("SELECT status FROM dispute WHERE market_id = %s", m.id) == "VOTING"
        assert w.scalar("SELECT count(*) FROM settlement WHERE market_id = %s", m.id) == 0
        assert terminal_postings(w, m.id) == 0
        assert (
            w.scalar(
                "SELECT count(*) FROM dispute_verdict WHERE dispute_id = (SELECT id FROM dispute WHERE market_id = %s)",
                m.id,
            )
            == 0
        )
    w.assert_invariants()
    assert deadlocks(w) == before


def test_report_decision_vs_closure_vs_member_action_vs_workers_end_in_one_void(world: World) -> None:
    """Lock order community → report row → remover (§5.1) against the closure's community ``FOR UPDATE``, a member's
    prediction, an admin cancel and two workers, all at once (four rounds). The market ends in exactly one void whichever
    came first (``MODERATION_REMOVED``, ``COMMUNITY_CLOSED`` or ``ADMIN_CANCELLED``), refunded exactly, no deadlock."""
    w = world
    before = deadlocks(w)
    causes: Counter[str] = Counter()
    for _ in range(4):
        c = cast(w)
        m = make_market(w, c.bob, c.cid, resolver=c.alice)
        place(m, c.carol, "YES", 30 * YAP)
        place(m, c.dave, "NO", 20 * YAP)
        rid = report(c.erin, c.cid, "MARKET", m.id, "PROHIBITED_TOPIC").json()["data"]["report_id"]
        s1, s2 = Staff(w, "MODERATOR"), Staff(w, "OPERATOR")
        frank, alice = w.second_client(c.frank), w.second_client(c.alice)
        stake = {"side": "YES", "stake": str(YAP), "influence_declaration": "NO"}
        out = barrier_race({
            "report": lambda s=s1, r=rid: decide_report(s, r, "MARK_ACTIONED", "removed as prohibited"),
            "close": lambda s=s2, i=c.cid: s.post(f"/api/v1/staff/communities/{i}/closure", {"reason": "Rules."}),
            "predict": lambda m=m, f=frank, b=stake: f.post(f"/api/v1/markets/{m.id}/predictions", b),
            "cancel": lambda m=m, a=alice: a.post(f"/api/v1/markets/{m.id}/cancellation", {"reason": "Unresolvable."}),
            "w1": w.run_worker, "w2": w.run_worker,
        })  # fmt: skip
        assert out["close"].status_code == 200, out["close"].text
        for name in ("report", "cancel", "predict"):
            assert out[name].status_code < 500 and out[name].status_code != 503, (name, out[name].text)
        for _round in range(
            3
        ):  # the cascade finishes whatever the race left (a closed community is voided by the clock)
            w.run_worker()
        assert w.scalar("SELECT status FROM market WHERE id = %s", m.id) == "SETTLED"
        assert w.scalar("SELECT count(*) FROM settlement WHERE market_id = %s", m.id) == 1
        assert terminal_postings(w, m.id) == 1
        cause = str(w.scalar("SELECT void_cause FROM settlement WHERE market_id = %s", m.id))
        assert cause in ("MODERATION_REMOVED", "COMMUNITY_CLOSED", "ADMIN_CANCELLED"), cause
        causes[cause] += 1
        staked = int(w.scalar("SELECT coalesce(sum(stake), 0) FROM prediction WHERE market_id = %s", m.id))
        refunds = int(w.scalar("SELECT coalesce(sum(e.amount), 0) FROM entry e JOIN posting p ON p.id = e.posting_id"
                               " JOIN ledger_account a ON a.id = e.account_id WHERE p.market_id = %s"
                               " AND p.kind = 'REFUND' AND a.kind = 'MEMBER'", m.id))  # fmt: skip
        assert refunds == staked >= 50 * YAP  # every stake went back to its owner, nothing else
        assert w.scalar("SELECT balance FROM ledger_account WHERE kind = 'MARKET_ESCROW' AND market_id = %s", m.id) == 0
        assert w.scalar("SELECT count(*) FROM report WHERE id = %s AND status IN ('OPEN', 'ACTIONED')", UUID(rid)) == 1
    w.assert_invariants()
    assert deadlocks(w) == before
    print("race winners:", dict(causes))


def test_closure_cascade_vs_member_actions_vs_worker_on_every_state(world: World) -> None:
    """A community holding a market and a challenge in every funded state is closed while members keep acting and two
    workers run: every item ends voided once with exact refunds; nothing is reported complete early."""
    from tests.challenges.b8_support import STATES, close_community  # noqa: PLC0415
    from tests.challenges.support import pair  # noqa: PLC0415

    w = world
    before = deadlocks(w)
    p = pair(w)
    # most advanced first: the builders of the closed states move the clock and expect nothing else to be due
    built = {name: STATES[name][0](w, p) for name in reversed(list(STATES))}
    chids = list(built.values())
    m_open = make_market(w, p.owner, p.cid, close_in=30 * 3600)
    place(m_open, p.proposer, "YES", 7 * YAP)
    place(m_open, p.opponent, "NO", 5 * YAP)
    third, proposer = w.second_client(p.third), w.second_client(p.proposer)
    stake = {"side": "YES", "stake": str(YAP), "influence_declaration": "NO"}
    out = barrier_race({
        "close": lambda: close_community(w, p.cid),
        "w1": w.run_worker, "w2": w.run_worker,
        "predict": lambda: third.post(f"/api/v1/markets/{m_open.id}/predictions", stake),
        "propose": lambda: ch_propose(proposer, built["CLOSED"], "YES"),
    })  # fmt: skip
    prog = out["close"]["progress"]  # whatever the race left, the answer is never "complete" while obligations remain
    assert prog["financially_complete"] == (
        prog["pending_markets"] + prog["pending_challenges"] == 0 and prog["escrows_holding"] == 0
    )
    for _round in range(4):
        w.run_worker()
    for chid in chids:
        status = w.scalar("SELECT status FROM challenge WHERE id = %s", chid)
        assert status in ("SETTLED", "EXPIRED"), (chid, status)
        assert w.scalar("SELECT count(*) FROM settlement WHERE challenge_id = %s", UUID(chid)) <= 1
        assert (
            w.scalar(
                "SELECT balance FROM ledger_account WHERE kind = 'CHALLENGE_ESCROW' AND challenge_id = %s", UUID(chid)
            )
            == 0
        )
    assert w.scalar("SELECT status FROM market WHERE id = %s", m_open.id) == "SETTLED"
    assert terminal_postings(w, m_open.id) == 1
    w.assert_invariants()
    assert deadlocks(w) == before
    done = Staff(w, "OPERATOR").get(f"/api/v1/staff/communities/{p.cid}/closure").json()["data"]["progress"]
    assert done["financially_complete"] is True and done["pending_markets"] == 0 and done["pending_challenges"] == 0


# --- the soak ----------------------------------------------------------------------------------------------------------------


def test_soak_markets_challenges_reports_and_closure_zero_deadlocks(world: World) -> None:
    w = world
    owner = w.member("SoakOwner")
    people = [w.member(f"Soak{i}", fund=600 * YAP) for i in range(8)]
    cid = w.community(owner, people, stake_cap=50 * YAP)
    owner2 = w.member("SoakOwner2")
    others = [w.member(f"Other{i}", fund=300 * YAP) for i in range(5)]
    cid2 = w.community(owner2, others, stake_cap=50 * YAP)  # never closed: removals and reports only
    staff = [Staff(w, "MODERATOR"), Staff(w, "OPERATOR")]
    before = deadlocks(w)
    stop = threading.Event()
    bad: list[str] = []
    counts: Counter[str] = Counter()
    lock = threading.Lock()

    def note(m: Any, resp: Any, what: str) -> Any:
        with lock:
            counts[f"{what}:{resp.status_code}"] += 1
            if resp.status_code == 401:  # the session did not survive the hours the clock moved
                m.session = login(m.client, w.pool, m.user_id)
            if resp.status_code not in ALLOWED:
                bad.append(f"{what} -> {resp.status_code} {resp.text[:200]}")
        return resp

    def market_ops(m: Member, me: Any, rng: random.Random, community: UUID, group: list[Member]) -> None:
        pick = rng.random()
        if pick < 0.10:
            who, resolver = rng.sample(group, 2)
            reviewer = rng.choice([None, *[x for x in group if x not in (who, resolver)][:1]])
            make_market(w, who, community, resolver=resolver, close_in=rng.choice([1200.0, 4000.0]), reviewer=reviewer)
            with lock:
                counts["market_made"] += 1
            return
        # an item the member can act on: the resolver of a closed market, a participant of a proposed one, a bystander of a
        # disputed one (the electorate), the reviewer; otherwise any open market (a stake, a refusal)
        u = m.user_id
        rows = w.rows(
            """SELECT mk.id, mk.status, mk.reviewer_user_id FROM market mk
                WHERE mk.community_id = %s AND mk.status NOT IN ('SETTLED', 'REJECTED')
                  AND (mk.status = 'OPEN'
                    OR (mk.status = 'CLOSED' AND mk.resolver_user_id = %s)
                    OR (mk.status = 'PROPOSED' AND EXISTS (SELECT 1 FROM market_position p
                                                            WHERE p.market_id = mk.id AND p.user_id = %s))
                    OR (mk.status = 'DISPUTED' AND (mk.reviewer_user_id = %s OR NOT EXISTS (
                          SELECT 1 FROM market_position p WHERE p.market_id = mk.id AND p.user_id = %s))))""",
            community, u, u, u, u,
        )  # fmt: skip
        if not rows:
            return
        mid, status, reviewer = rng.choice(rows)
        url = f"/api/v1/markets/{mid}"
        if status == "OPEN":
            side = rng.choice(["YES", "NO"])
            note(m, me.post(f"{url}/predictions", {"side": side, "stake": str(rng.choice([YAP, 2 * YAP])),
                                                   "influence_declaration": "NO"}), "m_predict")  # fmt: skip
            if rng.random() < 0.05:
                note(m, me.post(f"{url}/cancellation", {"reason": "Unresolvable."}), "m_cancel")
        elif status == "CLOSED":
            note(m, me.post(f"{url}/resolution", {"outcome": rng.choice(["YES", "NO", "INVALID"]),
                                                  "evidence": [{"kind": "NOTE", "text": "x"}]}), "m_propose")  # fmt: skip
        elif status == "PROPOSED":
            note(m, me.post(f"{url}/disputes", {"ground": "WRONG_OUTCOME", "reason": "The source says otherwise."}),
                 "m_dispute")  # fmt: skip
        elif status == "DISPUTED":
            if reviewer == m.user_id:
                note(m, me.post(f"{url}/dispute/decision", {"decision": "INVALID", "reason": "Unclear."}), "m_decide")
            else:
                note(m, me.post(f"{url}/dispute/votes", {"vote": rng.choice(["YES", "NO", "INVALID"])}), "m_vote")

    def challenge_ops(m: Member, me: Any, rng: random.Random, community: UUID, group: list[Member]) -> None:
        pick = rng.random()
        if pick < 0.10:
            other = rng.choice([x for x in group if x.user_id != m.user_id])
            extra = {}
            if rng.random() < 0.4:
                arb = rng.choice([x for x in group if x.user_id not in (m.user_id, other.user_id)])
                extra = {"arbiter_member_id": w.member_id(community, arb)}
            note(m, me.post(f"/api/v1/communities/{community}/challenges", challenge_body(
                w, community, other, a=rng.choice([YAP, 3 * YAP]), c=rng.choice([YAP, 2 * YAP]),
                accept_in=3600, close_in=rng.choice([8000, 20000]), **extra)), "c_create")  # fmt: skip
            return
        rows = w.rows("SELECT id, status, proposer_user_id, opponent_user_id, arbiter_user_id, a, c FROM challenge"
                      " WHERE community_id = %s AND status NOT IN ('SETTLED','DECLINED','WITHDRAWN','EXPIRED',"
                      "'CANCELLED_MUTUAL')", community)  # fmt: skip
        if not rows:
            return
        chid, status, pu, ou, au, a_, c_ = rng.choice(rows)
        chid = str(chid)
        if status == "OPEN" and ou == m.user_id:
            f = rng.randint(1, int(c_))
            am = max(1, int(a_) * f // int(c_))
            note(m, ch_accept(me, chid, f, am, accept_arbiter=(rng.random() < 0.5) if au is not None else None),
                 "c_accept")  # fmt: skip
        elif status == "CLOSED" and m.user_id in (pu, ou):
            note(m, ch_propose(me, chid, rng.choice(["YES", "NO", "INVALID"])), "c_propose")
        elif status == "PROPOSED" and m.user_id in (pu, ou):
            note(m, me.post(f"/api/v1/challenges/{chid}/confirmation") if rng.random() < 0.4 else disagree(me, chid),
                 "c_confirm_or_disagree")  # fmt: skip
        elif status == "DISPUTED":
            if m.user_id == au:
                if rng.random() < 0.5:
                    note(m, me.post(f"/api/v1/challenges/{chid}/arbitration-refusal"), "c_refuse")
                else:
                    note(m, ch_decide(me, chid, rng.choice(["CONFIRM", "INVALID"])), "c_decide")
            elif m.user_id in (pu, ou):
                nominee = rng.choice([x for x in group if x.user_id not in (pu, ou)])
                note(m, nominate(me, chid, w.member_id(community, nominee)), "c_nominate")
            else:
                note(m, ch_decide(me, chid, rng.choice(["CONFIRM", "INVALID"])), "c_decide_nominee")

    def member_loop(m: Member, seed: int, community: UUID, group: list[Member]) -> None:
        rng = random.Random(seed)
        me = w.second_client(m)
        m = me
        while not stop.is_set():
            try:
                (market_ops if rng.random() < 0.6 else challenge_ops)(m, me, rng, community, group)
                if rng.random() < 0.15:  # a report on a random market or challenge
                    rows = w.rows("SELECT id FROM market WHERE community_id = %s ORDER BY random() LIMIT 1", community)
                    if rows:
                        note(m, report(me, community, "MARKET", rows[0][0], "SPAM"), "report")
            except Exception as exc:  # a crash of the test client is a finding too
                with lock:
                    bad.append(f"exception {exc!r}")
                return
            time.sleep(0.005)

    def staff_loop(s: Staff, seed: int) -> None:
        rng = random.Random(seed)
        while not stop.is_set():
            try:
                rows = w.rows("SELECT id FROM report WHERE status = 'OPEN' ORDER BY random() LIMIT 1")
                if rows and rng.random() < 0.6:
                    r = decide_report(s, rows[0][0], rng.choice(["MARK_ACTIONED", "DISMISS"]), "reviewed by staff")
                    note(s, r, "report_decision")
                elif rng.random() < 0.3:
                    ms = w.rows(
                        "SELECT id FROM market WHERE status NOT IN ('SETTLED', 'REJECTED') ORDER BY random() LIMIT 1"
                    )
                    if ms:
                        note(s, remove_market(s, str(ms[0][0])), "staff_remove_market")
                else:
                    cs = w.rows("SELECT id FROM challenge WHERE ended_at IS NULL ORDER BY random() LIMIT 1")
                    if cs:
                        note(s, remove_challenge(s, str(cs[0][0])), "staff_remove_challenge")
            except Exception as exc:
                with lock:
                    bad.append(f"staff {exc!r}")
                return
            time.sleep(0.02)

    clock_pause = threading.Lock()

    def closer() -> None:
        time.sleep(SOAK_SECONDS / 2)
        with clock_pause:  # a fresh step-up is a five-minute window of the database clock: hold the clock still
            staff[1].session = login(staff[1].client, w.pool, staff[1].user_id)
            r = staff[1].post(f"/api/v1/staff/communities/{cid}/closure", {"reason": "Prohibited content."})
            note(staff[1], r, "closure")

    def worker_loop() -> None:
        while not stop.is_set():
            try:
                w.run_worker()
            except Exception as exc:
                with lock:
                    bad.append(f"worker {exc!r}")
                return
            time.sleep(0.03)

    def clock_loop() -> None:
        while not stop.is_set():
            with clock_pause:
                w.advance_clock(3 * 3600)
                for s in staff:
                    s.session = login(s.client, w.pool, s.user_id)
            time.sleep(0.12)

    threads = [threading.Thread(target=member_loop, args=(m, 10 + i, cid, people)) for i, m in enumerate(people)]
    threads += [threading.Thread(target=member_loop, args=(m, 50 + i, cid2, others)) for i, m in enumerate(others)]
    threads += [threading.Thread(target=staff_loop, args=(s, 90 + i)) for i, s in enumerate(staff)]
    threads += [threading.Thread(target=worker_loop), threading.Thread(target=worker_loop),
                threading.Thread(target=clock_loop), threading.Thread(target=closer)]  # fmt: skip
    for t in threads:
        t.start()
    time.sleep(SOAK_SECONDS)
    stop.set()
    for t in threads:
        t.join(60)
    assert not any(t.is_alive() for t in threads)
    assert bad == [], bad[:5]
    assert deadlocks(w) == before  # zero 40P01
    for _ in range(12):  # the clock alone ends everything, with the closure's cascade among it
        w.advance_clock(20 * DAY)
        w.run_worker()
    assert w.scalar("SELECT count(*) FROM market WHERE status NOT IN ('SETTLED', 'REJECTED')") == 0
    assert w.scalar("SELECT count(*) FROM challenge WHERE ended_at IS NULL") == 0
    assert w.scalar("SELECT coalesce(sum(balance), 0) FROM ledger_account"
                    " WHERE kind IN ('MARKET_ESCROW', 'CHALLENGE_ESCROW')") == 0  # fmt: skip
    assert w.scalar("SELECT count(*) FROM market") >= 5 and counts["m_predict:201"] > 0
    w.assert_invariants()
    for mid, st in w.rows("SELECT id, status FROM market"):
        assert w.scalar("SELECT count(*) FROM settlement WHERE market_id = %s", mid) == (1 if st == "SETTLED" else 0)
        assert terminal_postings(w, mid) <= 1
    for chid, st in w.rows("SELECT id, status FROM challenge"):
        assert w.scalar("SELECT count(*) FROM settlement WHERE challenge_id = %s", chid) == (
            1 if st == "SETTLED" else 0
        )
    assert deadlocks(w) == before
    prog = Staff(w, "OPERATOR").get(f"/api/v1/staff/communities/{cid}/closure")
    if prog.status_code == 200:  # the closure fired: it is complete once nothing is pending
        assert prog.json()["data"]["progress"]["financially_complete"] is True
    print("soak:", dict(sorted(counts.items())))
