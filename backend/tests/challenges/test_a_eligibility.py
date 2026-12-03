"""Stream A (M1.7) SEC-CH3/CH4/CH5 (contracts §3.4, §5.1, §7.6, §8.2; D93, D100; T-SEC-26, T-CONC): block, switch-off,
cooldown and pair cap return one byte-identical ``NOT_ELIGIBLE``; the cooldown boundary (2 in 7 days, lapse 7 days
after the second); the pair cap and its races proved by lock waits; blocks are global, private and never touch an
existing obligation."""

from __future__ import annotations

import threading
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from tests.challenges.a_support import (
    YAP,
    Member,
    World,
    accept,
    aworld,
    code,
    hold_open,
    in_thread,
    norm,
    post,
    prefs_put,
    setup,
    status_of,
    wait_for_lock_waiter,
)
from tests.challenges.test_f_challenges import propose
from yapbet.challenges import core, eligibility, lifecycle

pytestmark = pytest.mark.db
world = aworld
DAY = 86400


def _expire_one(w: World, proposer: Member, cid: UUID, opponent: Member) -> str:
    """Create a challenge and let it lapse unaccepted (EXPIRED, counts for SEC-CH4); returns its id."""
    r = post(proposer, w, cid, opponent, accept_in=1000, close_in=2000)
    assert r.status_code == 201, r.text
    w.advance_clock(1001)
    assert w.run_worker() >= 1
    chid: str = r.json()["data"]["challenge_id"]
    assert status_of(w, chid) == "EXPIRED"
    return chid


def test_block_switch_off_cooldown_and_pair_cap_are_one_byte_identical_refusal(world: World) -> None:
    w = world
    (alice, bob, carol, dave, erin, frank), cid = setup(w, 6)
    # carol blocks bob; dave accepts no challenges; erin: two expired challenges; frank: 3 OPEN from bob
    assert prefs_put(carol, cid, True, [w.member_id(cid, bob)]).status_code == 200
    assert prefs_put(dave, cid, False).status_code == 200
    _expire_one(w, bob, cid, erin)
    _expire_one(w, bob, cid, erin)
    for _ in range(3):
        assert post(bob, w, cid, frank).status_code == 201
    refused = {name: post(bob, w, cid, who) for name, who in (("block", carol), ("switch", dave), ("cooldown", erin),
                                                              ("cap", frank))}  # fmt: skip
    shapes = {name: norm(r) for name, r in refused.items()}
    for name, (status, data, _) in shapes.items():
        assert status == 403 and data["code"] == "NOT_ELIGIBLE", name
        assert data["detail"] == "This member is not accepting challenges right now.", name
        assert not data.get("params") and "errors" not in data, name
    # byte-identical: status, body and headers (except the request id and dates) equal across the four causes. The
    # RL-2 counters of the one proposer move between requests, so compare them apart
    reference = shapes["block"]
    for name, shape in shapes.items():
        assert shape[:2] == reference[:2], name
        h = {k: v for k, v in shape[2].items() if not k.startswith("ratelimit")}
        assert h == {k: v for k, v in reference[2].items() if not k.startswith("ratelimit")}, name
        assert set(shape[2]) == set(reference[2]), name
    assert (
        w.scalar("SELECT count(*) FROM challenge WHERE opponent_user_id IN (%s, %s)", carol.user_id, dave.user_id) == 0
    )
    # other pairs are unaffected: alice is not blocked by anyone
    assert post(bob, w, cid, alice).status_code == 201


def test_a_block_is_global_directional_private_and_liftable(world: World) -> None:
    w = world
    (_alice, bob, carol, dave, *_), cid = setup(w)
    other = w.community(dave, [bob, carol])  # a second community with the same people
    assert prefs_put(carol, cid, True, [w.member_id(cid, bob)]).status_code == 200
    assert code(post(bob, w, cid, carol)) == "NOT_ELIGIBLE"
    assert code(post(bob, w, other, carol)) == "NOT_ELIGIBLE"  # global (D93): the block holds in every community
    assert post(carol, w, cid, bob).status_code == 201  # directional: the blocker may challenge the blocked member
    assert post(dave, w, cid, carol).status_code == 201  # per user pair
    assert prefs_put(carol, cid, True, []).status_code == 200  # lifted
    assert post(bob, w, cid, carol).status_code == 201


def test_switch_off_refuses_new_challenges_and_back_on_allows_them(world: World) -> None:
    w = world
    (_alice, bob, carol, *_), cid = setup(w)
    assert prefs_put(carol, cid, False).status_code == 200
    assert code(post(bob, w, cid, carol)) == "NOT_ELIGIBLE"
    assert post(carol, w, cid, bob).status_code == 201  # switching off stops incoming challenges only
    assert prefs_put(carol, cid, True).status_code == 200
    assert post(bob, w, cid, carol).status_code == 201


def test_cooldown_boundary_two_in_seven_days_and_lapse_seven_days_after_the_second(world: World) -> None:
    w = world
    (_alice, bob, carol, dave, *_), cid = setup(w)
    _expire_one(w, bob, cid, carol)
    assert post(bob, w, cid, carol).status_code == 201  # one lapsed challenge: no cooldown yet
    w.advance_clock(DAY)  # the second challenge lapses a day after the first one ended
    w.advance_clock(1001)
    assert w.run_worker() >= 1
    ends = [r[0] for r in w.rows("SELECT ended_at FROM challenge WHERE status = 'EXPIRED' ORDER BY ended_at")]
    assert len(ends) == 2 and timedelta(0) < ends[1] - ends[0] < timedelta(days=7)
    assert code(post(bob, w, cid, carol)) == "NOT_ELIGIBLE"
    assert post(bob, w, cid, dave).status_code == 201  # another opponent: no cooldown
    w.advance_clock((ends[1] + timedelta(days=7) - w.now()).total_seconds() - 30)
    assert code(post(bob, w, cid, carol)) == "NOT_ELIGIBLE"  # 30 s before the lapse
    w.advance_clock(60)
    assert post(bob, w, cid, carol).status_code == 201  # 30 s after: 7 days from the second end have passed


def test_two_lapsed_challenges_more_than_seven_days_apart_do_not_trigger_the_cooldown(world: World) -> None:
    w = world
    (_alice, bob, carol, *_), cid = setup(w)
    _expire_one(w, bob, cid, carol)
    w.advance_clock(8 * DAY)
    _expire_one(w, bob, cid, carol)
    assert post(bob, w, cid, carol).status_code == 201


def test_cooldown_counts_the_pair_in_one_direction_only(world: World) -> None:
    w = world
    (_alice, bob, carol, *_), cid = setup(w)
    _expire_one(w, bob, cid, carol)
    _expire_one(w, bob, cid, carol)
    assert code(post(bob, w, cid, carol)) == "NOT_ELIGIBLE"
    assert post(carol, w, cid, bob).status_code == 201


def test_pair_cap_three_open_per_directed_pair_and_it_frees_on_accept_and_expiry(world: World) -> None:
    w = world
    (_alice, bob, carol, dave, *_), cid = setup(w)
    ids = [post(bob, w, cid, carol, accept_in=1000 + i).json()["data"]["challenge_id"] for i in range(3)]
    assert code(post(bob, w, cid, carol)) == "NOT_ELIGIBLE"  # the 4th OPEN of the pair
    assert post(carol, w, cid, bob).status_code == 201  # directional
    assert post(bob, w, cid, dave).status_code == 201  # per opponent
    assert accept(carol, ids[0], YAP, YAP).status_code == 200  # ACCEPTED is no longer OPEN
    assert post(bob, w, cid, carol).status_code == 201
    assert code(post(bob, w, cid, carol)) == "NOT_ELIGIBLE"
    w.advance_clock(1001)  # the three still OPEN pass their deadline; the worker has not run
    assert post(bob, w, cid, carol).status_code == 201  # a lapsed OPEN challenge does not count against the cap
    assert w.scalar("SELECT count(*) FROM challenge WHERE status = 'OPEN' AND proposer_user_id = %s", bob.user_id) >= 1


def test_existing_obligations_continue_between_blocked_members(world: World) -> None:
    """D93: a block (or the switch) set after creation never affects the challenge: accept, close, propose, confirm."""
    w = world
    (_alice, bob, carol, *_), cid = setup(w)
    open_one = post(bob, w, cid, carol, a=2 * YAP, c=2 * YAP).json()["data"]["challenge_id"]
    lapsing = post(bob, w, cid, carol, accept_in=1000).json()["data"]["challenge_id"]
    assert prefs_put(carol, cid, False, [w.member_id(cid, bob)]).status_code == 200
    assert code(post(bob, w, cid, carol)) == "NOT_ELIGIBLE"  # new challenges stop
    got = accept(carol, open_one, 2 * YAP, 2 * YAP)
    assert got.status_code == 200, got.text  # NOT_ELIGIBLE is never returned by acceptChallenge
    assert carol.get(f"/api/v1/challenges/{open_one}").json()["data"]["status"] == "ACCEPTED"
    w.advance_clock(7300)
    assert w.run_worker() >= 1  # H5 expiry of the other one and H7 closing of this one
    assert status_of(w, lapsing) == "EXPIRED" and status_of(w, open_one) == "CLOSED"
    assert propose(bob, open_one, "YES").status_code == 200
    done = carol.post(f"/api/v1/challenges/{open_one}/confirmation")
    assert done.status_code == 200 and done.json()["data"]["status"] == "SETTLED"
    assert w.balance(bob) == 100 * YAP + 2 * YAP and w.balance(carol) == 100 * YAP - 2 * YAP


# --- races -------------------------------------------------------------------------------------------------------------


def _creating(w: World, bob: Member, carol: Member) -> Any:
    return lambda tx: lifecycle.create(
        tx, w.ctx, community_id=w.cid, user_id=bob.user_id, opponent_member_id=UUID(w.member_id(w.cid, carol)),
        claim="A race for the third slot", yes_criteria="It happens.", source="The record", proposer_side="YES",
        a=YAP, c=YAP, accept_deadline=tx.now() + timedelta(hours=1), close_at=tx.now() + timedelta(hours=2),
    )  # fmt: skip


def test_the_third_and_fourth_open_challenge_of_a_pair_serialise_on_the_proposers_membership_row(world: World) -> None:
    w = world
    (_alice, bob, carol, *_), cid = setup(w)
    w.cid = cid  # type: ignore[attr-defined]
    for _ in range(2):
        assert post(bob, w, cid, carol).status_code == 201
    release, t, out = hold_open(w, _creating(w, bob, carol))  # the 3rd, uncommitted: holds the membership rows
    assert not isinstance(out[0], Exception), out
    th, res = in_thread(lambda: post(bob, w, cid, carol))  # the 4th
    wait_for_lock_waiter(w.db)  # proof: it waits on the first transaction's lock
    release.set()
    t.join()
    th.join()
    assert res[0].status_code == 403 and code(res[0]) == "NOT_ELIGIBLE"
    assert w.scalar("SELECT count(*) FROM challenge WHERE status = 'OPEN'") == 3


def test_n_creators_of_one_pair_never_exceed_three_open_and_never_deadlock(world: World) -> None:
    w = world
    (_alice, bob, carol, *_), cid = setup(w)
    n = 8
    clients = [w.second_client(bob) for _ in range(n)]
    barrier = threading.Barrier(n)
    out: list[Any] = [None] * n

    def go(i: int) -> None:
        barrier.wait(10)
        out[i] = post(clients[i], w, cid, carol)

    threads = [threading.Thread(target=go, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    statuses = sorted(r.status_code for r in out)
    assert statuses == [201] * 3 + [403] * 5, [r.text for r in out if r.status_code not in (201, 403)]
    assert all(code(r) == "NOT_ELIGIBLE" for r in out if r.status_code == 403)  # no 503 SERVICE_UNAVAILABLE (40P01)
    assert w.scalar("SELECT count(*) FROM challenge WHERE status = 'OPEN'") == 3
    assert w.balance(bob) == 100 * YAP - 3 * YAP


def test_a_creation_and_an_acceptance_by_the_same_members_wait_for_each_other_in_both_orders(world: World) -> None:
    w = world
    (_alice, bob, carol, *_), cid = setup(w)
    w.cid = cid  # type: ignore[attr-defined]
    first = post(bob, w, cid, carol).json()["data"]["challenge_id"]
    second = post(bob, w, cid, carol).json()["data"]["challenge_id"]
    # order 1: the creation holds the membership rows FOR NO KEY UPDATE; the acceptance (core.begin FOR SHARE) waits
    release, t, out = hold_open(w, _creating(w, bob, carol))
    assert not isinstance(out[0], Exception), out
    th, res = in_thread(lambda: accept(carol, first, YAP, YAP))
    wait_for_lock_waiter(w.db)
    release.set()
    t.join()
    th.join()
    assert res[0].status_code == 200 and status_of(w, first) == "ACCEPTED"
    # order 2: an acceptance holds the rows FOR SHARE; the creation waits (and then succeeds: only 2 OPEN remain)
    release, t, out = hold_open(w, lambda tx: lifecycle.accept(tx, w.ctx, challenge_id=UUID(second), user_id=carol.user_id,
                                                              f=YAP, terms_version=1, matched_stake=YAP))  # fmt: skip
    assert not isinstance(out[0], Exception), out
    th, res = in_thread(lambda: post(bob, w, cid, carol))
    wait_for_lock_waiter(w.db)
    release.set()
    t.join()
    th.join()
    assert res[0].status_code == 201 and status_of(w, second) == "ACCEPTED"
    assert w.scalar("SELECT count(*) FROM challenge WHERE status = 'OPEN'") == 2
    # a creation against core.begin of a third party's challenge on the same rows cannot deadlock either: no 40P01
    assert w.scalar("SELECT count(*) FROM job_item_failure") == 0
    _ = (core, eligibility)  # imported for the reader: the locks live there
