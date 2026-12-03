"""Stream A (M1.7) H1 through the API on real PostgreSQL (contracts §3.2, §7.1, §8.2, §10.1): creation with the optional
arbiter and the private probability, the terms record and ``CHALLENGE_CREATED`` committing the arbiter, the 15-minute
window (D98), every refusal of §8.2, ``exposure_frozen``, idempotent replay, the daily rate limit with RL-2 headers and
the privacy of probabilities (D94)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from yapbet_canonical import build_record, parse_canonical_value, record_hash

from tests.challenges.a_support import YAP, World, aworld, body, code, log_count, post, problem, receipt_of, setup
from tests.markets.test_f_market_rules import _freeze, _lift
from yapbet.challenges import eligibility
from yapbet.freeze import flags
from yapbet.platform import screening
from yapbet.resolution.common import fmt

pytestmark = pytest.mark.db
world = aworld


def _keys(value: Any) -> set[str]:
    """Every dict key anywhere in ``value``."""
    if isinstance(value, dict):
        return set(value) | {k for v in value.values() for k in _keys(v)}
    if isinstance(value, list):
        return {k for v in value for k in _keys(v)}
    return set()


def test_create_with_arbiter_and_probability_commits_the_arbiter_and_keeps_the_probability_private(
    world: World,
) -> None:
    w = world
    (alice, bob, carol, dave, _erin), cid = setup(w)
    resp = post(bob, w, cid, carol, a=10 * YAP, c=20 * YAP, probability=40, arbiter_member_id=w.member_id(cid, dave))
    assert resp.status_code == 201, resp.text
    data = resp.json()["data"]
    chid = data["challenge_id"]
    assert data["status"] == "OPEN" and data["my_probability"] == 40
    assert data["arbiter"]["cmid"] == w.cmid(cid, dave) and "arbiter_accepted" not in data
    row = w.rows(
        """SELECT arbiter_user_id, proposer_probability, opponent_probability, screening_version, terms_version,
                  next_due_at = accept_deadline, arbiter_accepted FROM challenge WHERE id = %s""",
        UUID(chid),
    )
    assert row == [(dave.user_id, 40, None, screening.CURRENT_VERSION, 1, True, None)]
    # the log entry commits the arbiter (its cmid) and nothing private
    entries = w.rows("SELECT payload FROM log_entry WHERE community_id = %s AND entry_type = 'CHALLENGE_CREATED'", cid)
    assert len(entries) == 1
    payload = parse_canonical_value(bytes(entries[0][0]))
    assert payload["arbiter"] == w.cmid(cid, dave) and payload["proposer"] == w.cmid(cid, bob)
    assert not any("probab" in k for k in _keys(payload))
    # the terms record (§5.8) re-derived from the stored row hashes to the logged terms_hash: the arbiter is in it
    r = w.rows(
        """SELECT claim, yes_means, source_text, a, c, accept_deadline, close_at, created_at, terms_salt, policy_version
             FROM challenge WHERE id = %s""",
        UUID(chid),
    )[0]
    terms = build_record(
        "yapbet.challenge-terms/1",
        community_id=str(cid),
        challenge_id=chid,
        terms_version="1",
        proposer=w.cmid(cid, bob),
        opponent=w.cmid(cid, carol),
        arbiter=w.cmid(cid, dave),
        claim=r[0],
        yes_means=r[1],
        source=r[2],
        language="en",
        proposer_side="YES",
        a=str(r[3]),
        c=str(r[4]),
        accept_deadline=fmt(r[5]),
        close_at=fmt(r[6]),
        dispute_window_seconds="86400",
        policy_version=str(r[9]),
        created_at=fmt(r[7]),
        salt=bytes(r[8]).hex(),
    )
    assert record_hash(terms).hex() == payload["terms_hash"]
    # the proposer's receipt carries the proposer's own probability; nobody else holds a receipt
    assert receipt_of(w, bob, chid)["party_probability"] == "40"  # canonical probability: a decimal string
    assert w.scalar("SELECT count(*) FROM receipt WHERE source_id = %s", UUID(chid)) == 1
    # who sees what: the arbiter is public, the probability is the proposer's alone (D94)
    for viewer in (carol, dave, alice):
        seen = viewer.get(f"/api/v1/challenges/{chid}")
        assert seen.status_code == 200, viewer.name
        mine = seen.json()["data"].get("my_probability", "absent")
        assert mine == (None if viewer is carol else "absent"), viewer.name  # the opponent's own: none recorded
        assert seen.json()["data"]["arbiter"]["cmid"] == w.cmid(cid, dave)
        assert viewer.get(f"/api/v1/communities/{cid}/challenges").json()["data"][0].get("my_probability") is None
    assert bob.get(f"/api/v1/challenges/{chid}").json()["data"]["my_probability"] == 40
    all_payloads = [parse_canonical_value(bytes(p[0])) for p in w.rows("SELECT payload FROM log_entry")]
    assert not any("probab" in k for p in all_payloads for k in _keys(p))


def test_create_without_arbiter_or_probability(world: World) -> None:
    w = world
    (_alice, bob, carol, *_), cid = setup(w)
    resp = post(bob, w, cid, carol)
    data = resp.json()["data"]
    assert resp.status_code == 201 and data["arbiter"] is None and data["my_probability"] is None
    assert "arbiter_accepted" not in data
    payload = parse_canonical_value(
        bytes(w.rows("SELECT payload FROM log_entry WHERE entry_type = 'CHALLENGE_CREATED'")[0][0])
    )
    assert payload["arbiter"] is None
    assert receipt_of(w, bob, data["challenge_id"])["party_probability"] is None
    assert list(carol.get(f"/api/v1/challenges/{data['challenge_id']}").json()["data"]["actions"]) == [
        "ACCEPT",
        "DECLINE",
    ]
    assert bob.get(f"/api/v1/challenges/{data['challenge_id']}").json()["data"]["actions"] == ["WITHDRAW"]


def test_arbiter_must_be_an_active_third_member(world: World) -> None:
    w = world
    (alice, bob, carol, dave, _erin), cid = setup(w)
    outsider = w.member("Olga")
    for who, pointer, kind in (
        (str(uuid4()), "/arbiter_member_id", "NOT_A_MEMBER"),
        (w.member_id(cid, bob), "/arbiter_member_id", "MUST_DIFFER"),  # the proposer
        (w.member_id(cid, carol), "/arbiter_member_id", "MUST_DIFFER"),  # the opponent
    ):
        resp = post(bob, w, cid, carol, arbiter_member_id=who)
        err = resp.json()["errors"][0]
        assert resp.status_code == 400 and (err["pointer"], err["code"]) == (pointer, kind), resp.text
    other = w.community(outsider, [])
    assert post(bob, w, cid, carol, arbiter_member_id=w.member_id(other, outsider)).status_code == 400
    w.owner.execute(
        "UPDATE yapbet.membership SET status = 'LEFT', left_at = now() WHERE community_id = %s AND user_id = %s",
        (cid, dave.user_id),
    )
    gone = post(bob, w, cid, carol, arbiter_member_id=w.member_id(cid, dave))
    assert gone.status_code == 400 and gone.json()["errors"][0]["code"] == "NOT_A_MEMBER"
    assert w.scalar("SELECT count(*) FROM challenge") == 0
    assert post(bob, w, cid, carol, arbiter_member_id=w.member_id(cid, alice)).status_code == 201


def test_minimum_accept_window_of_15_minutes_and_the_other_dates(world: World) -> None:
    w = world
    (_alice, bob, carol, *_), cid = setup(w)
    short = post(bob, w, cid, carol, accept_in=14 * 60 + 59, close_in=3600)
    err = short.json()["errors"][0]
    assert short.status_code == 400 and (err["pointer"], err["code"]) == ("/accept_deadline", "TOO_EARLY")
    assert post(bob, w, cid, carol, accept_in=15 * 60 + 5, close_in=3600).status_code == 201
    before = post(bob, w, cid, carol, accept_in=3600, close_in=3000)
    assert before.status_code == 400 and before.json()["errors"][0]["pointer"] == "/close_at"
    assert before.json()["errors"][0]["code"] == "TOO_EARLY"
    late = post(bob, w, cid, carol, accept_in=3600, close_in=366 * 86400)
    assert late.status_code == 400 and late.json()["errors"][0]["code"] == "TOO_LATE"
    edge = post(bob, w, cid, carol, accept_in=3600, close_in=364 * 86400)
    assert edge.status_code == 201
    assert w.scalar("SELECT count(*) FROM challenge") == 2


def test_the_window_comparison_is_exact_at_the_boundary_instant() -> None:
    """D98: exactly 15 minutes is valid, one microsecond less is ``TOO_EARLY``; ``close_at`` limits likewise."""
    now = datetime(2026, 12, 3, 12, 0, 0, tzinfo=UTC)
    edge = now + timedelta(minutes=15)
    eligibility.validate_times(now, edge, edge)
    eligibility.validate_times(now, edge, now + timedelta(days=365))
    with pytest.raises(Exception) as early:
        eligibility.validate_times(now, edge - timedelta(microseconds=1), edge)
    assert early.value.errors[0]["pointer"] == "/accept_deadline"  # type: ignore[attr-defined]
    with pytest.raises(Exception) as before:
        eligibility.validate_times(now, edge, edge - timedelta(microseconds=1))
    assert before.value.errors[0]["code"] == "TOO_EARLY"  # type: ignore[attr-defined]
    with pytest.raises(Exception) as far:
        eligibility.validate_times(now, edge, now + timedelta(days=365, microseconds=1))
    assert far.value.errors[0]["code"] == "TOO_LATE"  # type: ignore[attr-defined]


def test_refusals_of_money_policy_and_input_commit_nothing(world: World) -> None:
    w = world
    (_alice, bob, carol, *_), cid = setup(w, stake_cap=20 * YAP)
    poor = w.member("Pat", fund=3 * YAP)
    w.join(cid, poor)
    off = w.community(w.member("Olaf"), [bob, carol], challenges_enabled=False)
    assert code(post(bob, w, cid, carol, a=21 * YAP)) == "OVER_STAKE_CAP"
    assert code(post(bob, w, cid, carol, c=21 * YAP)) == "OVER_STAKE_CAP"
    assert code(post(poor, w, cid, carol, a=4 * YAP)) == "INSUFFICIENT_BALANCE"
    assert code(post(bob, w, off, carol)) == "POLICY_DISALLOWS"
    for bad in (0, 100, -1, "40", 40.5, True):
        r = post(bob, w, cid, carol, probability=bad)
        assert r.status_code == 400 and r.json()["errors"][0]["pointer"] == "/probability", (bad, r.text)
    assert w.scalar("SELECT count(*) FROM challenge") == 0
    assert w.scalar("SELECT count(*) FROM posting WHERE kind = 'CHALLENGE_LOCK'") == 0
    assert w.scalar("SELECT count(*) FROM log_entry WHERE entry_type = 'CHALLENGE_CREATED'") == 0
    assert post(bob, w, cid, carol, probability=1).status_code == 201
    assert post(bob, w, cid, carol, probability=99).status_code == 201


def test_exposure_frozen_refuses_creation_and_commits_nothing(world: World) -> None:
    w = world
    (_alice, bob, carol, *_), cid = setup(w)
    _freeze(w, flags.FreezeFlag.EXPOSURE_FROZEN)
    logged = log_count(w, cid)
    refused = post(bob, w, cid, carol)
    problem(refused, 503, "RESERVE_FROZEN")
    assert w.scalar("SELECT count(*) FROM challenge") == 0 and log_count(w, cid) == logged
    assert w.scalar("SELECT count(*) FROM receipt WHERE community_id = %s", cid) == 0
    assert w.balance(bob) == 100 * YAP
    _lift(w, flags.FreezeFlag.EXPOSURE_FROZEN)
    assert post(bob, w, cid, carol).status_code == 201


def test_idempotent_replay_and_key_reuse(world: World) -> None:
    w = world
    (_alice, bob, carol, *_), cid = setup(w)
    key = uuid4()
    first = post(bob, w, cid, carol, key=key, accept_in=2000)
    # the body carries absolute times computed at request time: replay the identical body
    payload = body(w, cid, carol, accept_in=2000)
    k2 = uuid4()
    one = bob.post(f"/api/v1/communities/{cid}/challenges", payload, key=k2)
    two = bob.post(f"/api/v1/communities/{cid}/challenges", payload, key=k2)
    assert one.status_code == two.status_code == 201 and one.content == two.content
    assert two.headers["idempotent-replayed"] == "true"
    other = bob.post(f"/api/v1/communities/{cid}/challenges", {**payload, "asked_stake": str(2 * YAP)}, key=k2)
    assert other.status_code == 422 and code(other) == "IDEMPOTENCY_KEY_REUSED"
    assert first.status_code == 201
    assert w.scalar("SELECT count(*) FROM challenge") == 2  # one per distinct key
    assert w.scalar("SELECT count(*) FROM posting WHERE kind = 'CHALLENGE_LOCK'") == 2


def test_daily_creation_cap_is_429_with_rl2_headers_and_applies_nothing(world: World) -> None:
    w = world
    people, cid = setup(w, 5)
    bob, others = people[1], [*people[2:], people[0]]
    for i in range(10):  # 4 opponents x 3 OPEN each leaves room for 10 within the pair cap
        assert post(bob, w, cid, others[i % 4]).status_code == 201, i
    refused = post(bob, w, cid, others[3])
    assert refused.status_code == 429 and code(refused) == "RATE_LIMITED"
    assert int(refused.headers["retry-after"]) >= 1
    assert "ratelimit" in refused.headers and "ratelimit-policy" in refused.headers
    assert refused.json()["params"]["retry_after_seconds"] >= 1
    assert w.scalar("SELECT count(*) FROM challenge") == 10
    assert w.balance(bob) == 100 * YAP - 10 * YAP
    # another proposer is unaffected (the key is the proposer)
    assert post(others[0], w, cid, people[1]).status_code == 201
    w.advance_clock(86400 + 1)
    assert post(bob, w, cid, others[0]).status_code == 201  # a new window
