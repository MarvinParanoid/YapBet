"""Stream A (M1.7) H2 through the API on real PostgreSQL (contracts §3.2, §3.4, §4, §8.2, §8.5; T-ECO-03, T-CONC):
``A = floor(a·F/c)`` against independently computed reference cases (the figures are literals of the contract's table,
each computed outside the application), the release of exactly ``a − A``, ``TOO_SMALL`` before ``TERMS_CHANGED``,
``accept_arbiter``, the opponent's private probability, ``exposure_frozen``, roles, the deadline boundary and the races
with expiry, with a second acceptance and with the proposer's balance."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest

from tests.challenges.a_support import (
    YAP,
    World,
    accept,
    aworld,
    code,
    hold_open,
    in_thread,
    matched,
    post,
    problem,
    receipt_of,
    setup,
    status_of,
    wait_for_lock_waiter,
)
from tests.markets.test_f_market_rules import _freeze, _lift
from yapbet.challenges import core, lifecycle
from yapbet.freeze import flags

pytestmark = pytest.mark.db
world = aworld

# (case, a, c, F, A, a - A): literals from the M1.7 contract §4 table (computed independently of the application)
CASES = [
    ("CH-E01", 1_000_000, 600_000, 600_000, 1_000_000, 0),
    ("CH-E02", 1_000_000, 600_000, 250_000, 416_666, 583_334),
    ("CH-E08", 100_000, 70_000, 40_000, 57_142, 42_858),
    ("CH-E09", 25_000_000, 10_000_000, 9_999_999, 24_999_997, 3),
    ("CH-E10", 300_000, 300_000, 300_000, 300_000, 0),
    ("CH-E11", 300_000, 200_000, 100_000, 150_000, 150_000),
    # CH-E14 (a = 3·10¹² > the 10 000 YAP stake cap of the schema) is not creatable through a community; this case keeps
    # a·F > 2⁶³ inside the cap: 9 000 000 001 · 7 000 000 011 = 63 000 000 106 000 000 011 > 9.22·10¹⁸ (computed by hand)
    ("M17-6", 9_000_000_001, 9_000_000_003, 7_000_000_011, 7_000_000_009, 1_999_999_992),
    ("M17-1", 7, 3, 2, 4, 3),
    ("M17-2", 1_000_001, 3, 3, 1_000_001, 0),
    ("M17-3", 10_000_000, 3_000_000, 1_000_000, 3_333_333, 6_666_667),
    ("M17-4", 1, 1, 1, 1, 0),
]


@pytest.mark.parametrize(("case", "a", "c", "f", "a_m", "release"), CASES, ids=[c[0] for c in CASES])
def test_reference_cases_match_in_full_with_the_exact_release(  # noqa: PLR0917
    world: World, case: str, a: int, c: int, f: int, a_m: int, release: int
) -> None:
    w = world
    assert matched(a, c, f) == a_m and a - a_m == release, case  # the test's own arithmetic agrees with the literals
    (_alice, bob, carol, *_), cid = setup(w, fund=10**11, stake_cap=10**10)
    chid = post(bob, w, cid, carol, a=a, c=c).json()["data"]["challenge_id"]
    quote = carol.get(f"/api/v1/challenges/{chid}/quote", amount=str(f)).json()["data"]
    assert quote == {
        "amount": str(f),
        "matched_stake": str(a_m),
        "released_to_proposer": str(release),
        "opponent_max_loss": str(f),
        "opponent_gross_payout": str(a_m + f),
        "opponent_net_gain": str(a_m),
        "terms": {"terms_version": 1, "matched_stake": str(a_m)},
    }
    resp = accept(carol, chid, f, a_m)
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert (data["status"], data["accepted_amount"], data["matched_stake"], data["released_to_proposer"]) == (
        "ACCEPTED", str(f), str(a_m), str(release)
    )  # fmt: skip
    assert data["terms_version"] == 1
    row = w.rows("SELECT f, a_matched, next_due_at = close_at FROM challenge WHERE id = %s", UUID(chid))
    assert row == [(f, a_m, True)]
    expected = [
        ("CHALLENGE_LOCK", {"Bob": -a, "escrow": a}),
        ("CHALLENGE_ACCEPT", {"Carol": -f, "escrow": f}),
    ]
    if release:
        expected.append(("CHALLENGE_RELEASE", {"escrow": -release, "Bob": release}))
    assert w.postings(challenge_id=UUID(chid)) == expected
    assert (
        w.scalar("SELECT balance FROM ledger_account WHERE kind = 'CHALLENGE_ESCROW' AND challenge_id = %s", UUID(chid))
        == a_m + f
    )  # the escrow holds exactly A + F
    assert w.balance(bob) == 10**11 - a_m and w.balance(carol) == 10**11 - f
    entry = w.rows("SELECT payload FROM log_entry WHERE entry_type = 'CHALLENGE_ACCEPTED'")
    assert len(entry) == 1
    from yapbet_canonical import parse_canonical_value  # noqa: PLC0415

    assert parse_canonical_value(bytes(entry[0][0])) == {
        "challenge_id": chid, "accepted": str(f), "matched": str(a_m), "released": str(release),
    }  # fmt: skip


def test_too_small_comes_before_terms_changed_and_never_moves_money(world: World) -> None:
    w = world
    (_alice, bob, carol, *_), cid = setup(w)
    chid = post(bob, w, cid, carol, a=1, c=3).json()["data"]["challenge_id"]  # M17-5: floor(1·1/3) = 0
    assert matched(1, 3, 1) == 0
    small = carol.get(f"/api/v1/challenges/{chid}/quote", amount="1")
    assert small.status_code == 422 and code(small) == "TOO_SMALL"
    for echo in (1, 2):
        refused = accept(carol, chid, 1, echo)
        assert refused.status_code == 422 and code(refused) == "TOO_SMALL", echo
    stale = accept(carol, chid, 3, 2)  # F = c: A = 1; the echo is stale
    problem(stale, 409, "TERMS_CHANGED")
    assert stale.json()["params"]["current_terms"] == {"terms_version": 1, "matched_stake": "1"}
    assert code(accept(carol, chid, 3, 1, version=2)) == "TERMS_CHANGED"
    assert code(accept(carol, chid, 4, 1)) == "VALIDATION_FAILED"  # F > c
    assert accept(carol, chid, 3, 1).status_code == 200
    assert w.postings(challenge_id=UUID(chid))[-1] == ("CHALLENGE_ACCEPT", {"Carol": -3, "escrow": 3})


def test_accept_arbiter_is_required_iff_an_arbiter_is_named(world: World) -> None:
    w = world
    (_alice, bob, carol, dave, erin), cid = setup(w)
    named = post(bob, w, cid, carol, arbiter_member_id=w.member_id(cid, dave)).json()["data"]["challenge_id"]
    plain = post(bob, w, cid, carol).json()["data"]["challenge_id"]
    url = "/api/v1/challenges/{}/acceptance"
    terms = {"amount": str(YAP), "terms": {"terms_version": 1, "matched_stake": str(YAP)}}
    for chid, extra, pointer, kind in (
        (named, {}, "/accept_arbiter", "REQUIRED"),
        (named, {"accept_arbiter": None}, "/accept_arbiter", "REQUIRED"),
        (plain, {"accept_arbiter": True}, "/accept_arbiter", "NOT_ALLOWED"),
        (plain, {"accept_arbiter": False}, "/accept_arbiter", "NOT_ALLOWED"),
    ):
        r = carol.post(url.format(chid), {**terms, **extra})
        err = r.json()["errors"][0]
        assert r.status_code == 400 and (err["pointer"], err["code"]) == (pointer, kind), (extra, r.text)
    assert code(carol.post(url.format(named), {**terms, "accept_arbiter": "yes"})) == "VALIDATION_FAILED"
    assert status_of(w, named) == status_of(w, plain) == "OPEN"
    yes = carol.post(url.format(named), {**terms, "accept_arbiter": True})
    assert yes.status_code == 200 and yes.json()["data"]["arbiter_accepted"] is True
    assert yes.json()["data"]["arbiter"]["cmid"] == w.cmid(cid, dave)
    # declining the arbiter is not a terms change: terms_version stays 1, the challenge continues without an arbiter
    other = post(bob, w, cid, carol, arbiter_member_id=w.member_id(cid, erin)).json()["data"]["challenge_id"]
    no = carol.post(url.format(other), {**terms, "accept_arbiter": False})
    assert no.status_code == 200 and no.json()["data"]["arbiter_accepted"] is False
    assert no.json()["data"]["terms_version"] == 1 and no.json()["data"]["status"] == "ACCEPTED"
    assert w.rows("SELECT arbiter_user_id, arbiter_accepted FROM challenge WHERE id = %s", UUID(other)) == [
        (erin.user_id, False)
    ]
    plain_ok = carol.post(url.format(plain), terms)
    assert plain_ok.status_code == 200 and "arbiter_accepted" not in plain_ok.json()["data"]


def test_the_arbiter_is_neither_asked_nor_notified_and_cannot_accept(world: World) -> None:
    w = world
    (alice, bob, carol, dave, _erin), cid = setup(w)
    chid = post(bob, w, cid, carol, arbiter_member_id=w.member_id(cid, dave)).json()["data"]["challenge_id"]
    terms = {"amount": str(YAP), "terms": {"terms_version": 1, "matched_stake": str(YAP)}, "accept_arbiter": True}
    for who, expected in ((dave, "NOT_PARTICIPANT"), (alice, "NOT_PARTICIPANT"), (bob, "FORBIDDEN")):
        r = who.post(f"/api/v1/challenges/{chid}/acceptance", terms)
        assert r.status_code == 403 and code(r) == expected, who.name
    assert status_of(w, chid) == "OPEN"
    assert dave.get(f"/api/v1/challenges/{chid}").json()["data"]["actions"] == []  # the arbiter has nothing to do yet
    assert w.scalar("SELECT count(*) FROM receipt WHERE user_id = %s", dave.user_id) == 0
    assert w.scalar("SELECT count(*) FROM notification WHERE user_id = %s", dave.user_id) == 0
    outsider = w.member("Olga")
    assert outsider.post(f"/api/v1/challenges/{chid}/acceptance", terms).status_code == 404


def test_the_opponents_probability_is_private_and_on_their_own_receipt_only(world: World) -> None:
    w = world
    (alice, bob, carol, *_), cid = setup(w)
    chid = post(bob, w, cid, carol, probability=30).json()["data"]["challenge_id"]
    terms = {"amount": str(YAP), "terms": {"terms_version": 1, "matched_stake": str(YAP)}, "probability": 70}
    ok = carol.post(f"/api/v1/challenges/{chid}/acceptance", terms)
    assert ok.status_code == 200 and ok.json()["data"]["my_probability"] == 70
    assert w.rows("SELECT proposer_probability, opponent_probability FROM challenge WHERE id = %s", UUID(chid)) == [
        (30, 70)
    ]
    assert receipt_of(w, carol, chid)["party_probability"] == "70"
    assert receipt_of(w, bob, chid)["party_probability"] == "30"  # the proposer's own, from the creation
    assert bob.get(f"/api/v1/challenges/{chid}").json()["data"]["my_probability"] == 30  # never the other's
    assert carol.get(f"/api/v1/challenges/{chid}").json()["data"]["my_probability"] == 70
    assert "my_probability" not in alice.get(f"/api/v1/challenges/{chid}").json()["data"]
    assert "probab" not in " ".join(
        str(bytes(r[0])) for r in w.rows("SELECT payload FROM log_entry WHERE entry_type = 'CHALLENGE_ACCEPTED'")
    )
    bad = carol.post(f"/api/v1/challenges/{chid}/acceptance", {**terms, "probability": 100})
    assert bad.status_code == 400 and bad.json()["errors"][0]["pointer"] == "/probability"


def test_state_deadline_and_balance_refusals(world: World) -> None:
    w = world
    (_alice, bob, carol, *_), cid = setup(w)
    poor = w.member("Pat", fund=YAP)
    w.join(cid, poor)
    chid = post(bob, w, cid, poor, a=5 * YAP, c=5 * YAP, accept_in=1000).json()["data"]["challenge_id"]
    r = accept(poor, chid, 5 * YAP, 5 * YAP)
    assert r.status_code == 422 and code(r) == "INSUFFICIENT_BALANCE" and r.json()["params"]["available"] == str(YAP)
    assert w.scalar("SELECT count(*) FROM posting WHERE kind = 'CHALLENGE_ACCEPT'") == 0
    chid2 = post(bob, w, cid, carol, accept_in=1000).json()["data"]["challenge_id"]
    assert accept(carol, chid2, YAP, YAP).status_code == 200
    again = accept(carol, chid2, YAP, YAP)  # not OPEN any more
    assert again.status_code == 409 and code(again) == "INVALID_STATE"
    # the deadline: seconds before it the acceptance wins, from it on CHALLENGE_EXPIRED (D98 semantics, TIME-3)
    third = post(bob, w, cid, carol, accept_in=1000).json()["data"]["challenge_id"]
    fourth = post(bob, w, cid, carol, accept_in=1000).json()["data"]["challenge_id"]
    deadline = w.scalar("SELECT accept_deadline FROM challenge WHERE id = %s", UUID(third))
    w.advance_clock((deadline - w.now()).total_seconds() - 5)
    assert accept(carol, third, YAP, YAP).status_code == 200
    w.advance_clock(10)
    late = accept(carol, fourth, YAP, YAP)
    assert late.status_code == 409 and code(late) == "CHALLENGE_EXPIRED"
    assert status_of(w, fourth) == "EXPIRED"  # the refused request's own advance committed H5 and released a
    assert [k for k, _ in w.postings(challenge_id=UUID(fourth))] == ["CHALLENGE_LOCK", "CHALLENGE_RELEASE"]


def test_exposure_frozen_refuses_acceptance_nothing_committed(world: World) -> None:
    w = world
    (_alice, bob, carol, *_), cid = setup(w)
    chid = post(bob, w, cid, carol).json()["data"]["challenge_id"]
    _freeze(w, flags.FreezeFlag.EXPOSURE_FROZEN)
    r = accept(carol, chid, YAP, YAP)
    problem(r, 503, "RESERVE_FROZEN")
    assert (
        status_of(w, chid) == "OPEN" and w.scalar("SELECT count(*) FROM posting WHERE kind = 'CHALLENGE_ACCEPT'") == 0
    )
    assert w.balance(carol) == 100 * YAP
    view = carol.get(f"/api/v1/challenges/{chid}").json()["data"]
    assert "ACCEPT" not in view["actions"] and "DECLINE" in view["actions"]  # D101: ACCEPT omitted while frozen
    _lift(w, flags.FreezeFlag.EXPOSURE_FROZEN)
    assert accept(carol, chid, YAP, YAP).status_code == 200


def test_acceptance_never_rechecks_the_proposers_balance(world: World) -> None:
    """The proposer's balance is not re-checked at H2 (contracts §3.4, T-CONC-13): the whole balance sits in escrow."""
    w = world
    people, cid = setup(w)
    bob, carol = people[1], people[2]
    chid = post(bob, w, cid, carol, a=100 * YAP, c=100 * YAP).json()["data"]["challenge_id"]  # bob's whole balance
    assert w.balance(bob) == 0
    ok = accept(carol, chid, 50 * YAP, 50 * YAP)  # A = 50 YAP
    assert ok.status_code == 200 and w.balance(bob) == 50 * YAP  # a − A = 50 YAP released
    assert w.balance(carol) == 50 * YAP


def test_accept_vs_a_concurrent_balance_change_of_the_proposer_both_commit(world: World) -> None:
    w = world
    people, cid = setup(w)
    bob, carol = people[1], people[2]
    chid = post(bob, w, cid, carol, a=10 * YAP, c=10 * YAP).json()["data"]["challenge_id"]
    # bob's other creation holds his membership row and his account; the acceptance queues behind it, then both commit
    release, t, out = hold_open(
        w,
        lambda tx: lifecycle.create(
            tx, w.ctx, community_id=cid, user_id=bob.user_id, opponent_member_id=UUID(w.member_id(cid, people[3])),
            claim="Another stake of the proposer", yes_criteria="It happens.", source="The record",
            proposer_side="NO", a=7 * YAP, c=7 * YAP, accept_deadline=tx.now() + core.MIN_ACCEPT_WINDOW * 2,
            close_at=tx.now() + core.MIN_ACCEPT_WINDOW * 4,
        ),
    )  # fmt: skip
    assert not isinstance(out[0], Exception), out
    th, res = in_thread(lambda: accept(carol, chid, 10 * YAP, 10 * YAP))
    wait_for_lock_waiter(w.db)  # the acceptance waits on the creation's locks
    release.set()
    t.join()
    th.join()
    assert res[0].status_code == 200, res[0].text
    assert w.balance(bob) == 100 * YAP - 10 * YAP - 7 * YAP
    assert w.balance(carol) == 90 * YAP


def test_accept_vs_expiry_exactly_one_wins_in_both_orders(world: World) -> None:
    w = world
    (_alice, bob, carol, *_), cid = setup(w)
    one = post(bob, w, cid, carol, accept_in=1000).json()["data"]["challenge_id"]
    two = post(bob, w, cid, carol, accept_in=1000).json()["data"]["challenge_id"]
    deadline = w.scalar("SELECT accept_deadline FROM challenge WHERE id = %s", UUID(one))
    # order 1, seconds before the deadline: the acceptance holds the lock; the worker's advance waits and finds it ACCEPTED
    w.advance_clock((deadline - w.now()).total_seconds() - 5)
    release, t, out = hold_open(
        w, lambda tx: lifecycle.accept(tx, w.ctx, challenge_id=UUID(one), user_id=carol.user_id, f=YAP,
                                       terms_version=1, matched_stake=YAP),
    )  # fmt: skip
    assert not isinstance(out[0], Exception), out
    th, res = in_thread(lambda: _adv(w, one))
    wait_for_lock_waiter(w.db)
    release.set()
    t.join()
    th.join()
    assert res[0].status == "ACCEPTED"
    # order 2, after the deadline: the expiry holds the lock; the acceptance waits, then CHALLENGE_EXPIRED
    w.advance_clock(10)
    release, t, out = hold_open(w, lambda tx: core.advance_by_id(tx, w.ctx, UUID(two), frozen=core.Frozen.SKIP))
    assert out[0].status == "EXPIRED", out
    th, res = in_thread(lambda: accept(carol, two, YAP, YAP))
    wait_for_lock_waiter(w.db)
    release.set()
    t.join()
    th.join()
    assert res[0].status_code == 409 and code(res[0]) == "CHALLENGE_EXPIRED"
    releases = w.scalar(
        "SELECT count(*) FROM posting WHERE kind = 'CHALLENGE_RELEASE' AND challenge_id = %s", UUID(two)
    )
    assert releases == 1  # at most one release (…:release)
    assert (
        w.scalar("SELECT count(*) FROM posting WHERE kind = 'CHALLENGE_ACCEPT' AND challenge_id = %s", UUID(two)) == 0
    )


def _adv(w: World, chid: str) -> Any:
    with w.tx() as tx:
        return core.advance_by_id(tx, w.ctx, UUID(chid), frozen=core.Frozen.SKIP)


def test_two_acceptances_race_one_wins_the_other_gets_invalid_state(world: World) -> None:
    w = world
    (_alice, bob, carol, *_), cid = setup(w)
    chid = post(bob, w, cid, carol).json()["data"]["challenge_id"]
    tab = w.second_client(carol)
    release, t, out = hold_open(
        w, lambda tx: lifecycle.accept(tx, w.ctx, challenge_id=UUID(chid), user_id=carol.user_id, f=YAP,
                                       terms_version=1, matched_stake=YAP),
    )  # fmt: skip
    assert not isinstance(out[0], Exception), out
    th, res = in_thread(lambda: accept(tab, chid, YAP, YAP))
    wait_for_lock_waiter(w.db)
    release.set()
    t.join()
    th.join()
    assert res[0].status_code == 409 and code(res[0]) == "INVALID_STATE"
    assert w.scalar("SELECT count(*) FROM posting WHERE kind = 'CHALLENGE_ACCEPT'") == 1


def test_accept_at_d_minus_one_microsecond_wins_and_at_d_the_expiry_wins(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T-CONC-06 at the exact instants (contracts §3.3, TIME-3): the request's clock is pinned to ``D − 1 µs`` and to
    ``D`` (``Tx.now``), so the single comparison ``t < accept_deadline`` is exercised at its boundary, not within seconds.
    At ``D − 1 µs`` the acceptance is applied; at ``D`` the time transition wins and the acceptance is refused with
    ``CHALLENGE_EXPIRED`` (and ``a`` is released exactly once)."""
    from datetime import timedelta  # noqa: PLC0415

    from yapbet.db.tx import Tx  # noqa: PLC0415
    from yapbet.resolution.errors import ChallengeExpired  # noqa: PLC0415

    w = world
    (_alice, bob, carol, *_), cid = setup(w)
    before = post(bob, w, cid, carol, accept_in=1000).json()["data"]["challenge_id"]
    at = post(bob, w, cid, carol, accept_in=1000).json()["data"]["challenge_id"]
    for chid, offset, wins in ((before, timedelta(microseconds=-1), True), (at, timedelta(0), False)):
        deadline = w.scalar("SELECT accept_deadline FROM challenge WHERE id = %s", UUID(chid))
        monkeypatch.setattr(Tx, "now", lambda self, instant=deadline + offset: instant)
        try:
            with w.tx() as tx:
                core.advance_by_id(tx, w.ctx, UUID(chid), frozen=core.Frozen.SKIP)
            expected = "OPEN" if wins else "EXPIRED"
            assert status_of(w, chid) == expected
            if wins:
                with w.tx() as tx:
                    lifecycle.accept(tx, w.ctx, challenge_id=UUID(chid), user_id=carol.user_id, f=YAP,
                                     terms_version=1, matched_stake=YAP)  # fmt: skip
                assert status_of(w, chid) == "ACCEPTED"
            else:
                with pytest.raises(ChallengeExpired), w.tx() as tx:
                    lifecycle.accept(tx, w.ctx, challenge_id=UUID(chid), user_id=carol.user_id, f=YAP,
                                     terms_version=1, matched_stake=YAP)  # fmt: skip
        finally:
            monkeypatch.undo()
    assert [k for k, _ in w.postings(challenge_id=UUID(at))] == ["CHALLENGE_LOCK", "CHALLENGE_RELEASE"]
    assert [k for k, _ in w.postings(challenge_id=UUID(before))] == ["CHALLENGE_LOCK", "CHALLENGE_ACCEPT"]
    assert w.balance(bob) == 100 * YAP - 1 * YAP and w.balance(carol) == 100 * YAP - YAP
