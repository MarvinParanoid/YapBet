"""PF-01 / PF-02 (revision 0013; M1.9 contracts §2): the creator's participant exclusions — validation, enforcement of
stakes and forecasts (zero-stake included), visibility (creator and the excluded member only), dispute-voter
ineligibility, the database backstop. Comments stay allowed."""

from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from tests.markets.a_support import create, problem
from tests.markets.test_b_predictions import forecast, predict
from tests.markets.world import YAP, Member, World
from yapbet.markets import core, decider, exclusions, lifecycle
from yapbet.markets.lifecycle import MarketInput

pytestmark = pytest.mark.db


def six(w: World) -> tuple[list[Member], UUID]:
    people = [w.member(n, fund=100 * YAP) for n in ("Alice", "Bob", "Carol", "Dave", "Erin", "Frank")]
    return people, w.community(people[0], people[1:])


def market(w: World, cid: UUID, creator: Member, excluded: list[Member], **extra: Any) -> dict[str, Any]:
    r = create(creator, w, cid, excluded_member_ids=[w.member_id(cid, m) for m in excluded], **extra)
    assert r.status_code == 201, r.text
    data: dict[str, Any] = r.json()["data"]
    return data


def get(m: Member, mid: str) -> dict[str, Any]:
    r = m.get(f"/api/v1/markets/{mid}")
    assert r.status_code == 200, r.text
    data: dict[str, Any] = r.json()["data"]
    return data


@pytest.mark.parametrize("visibility", ["OPEN", "NAMES_HIDDEN"])
def test_visibility_creator_and_the_excluded_member_only(world: World, visibility: str) -> None:
    w = world
    (alice, bob, carol, dave, _e, _f), cid = six(w)
    data = market(w, cid, alice, [bob, carol], visibility=visibility)
    mid = data["market_id"]
    mine = get(alice, mid)["participation"]
    assert mine["you_are_excluded"] is False
    assert sorted(r["member_id"] for r in mine["excluded_members"]) == sorted(
        [w.member_id(cid, bob), w.member_id(cid, carol)]
    )
    for who in (bob, carol):  # the excluded member learns only about themselves
        assert get(who, mid)["participation"] == {"you_are_excluded": True}
    assert get(dave, mid)["participation"] == {"you_are_excluded": False}  # nothing about anyone else, not a count
    assert "PREDICT" not in get(bob, mid)["actions"] and "COMMENT" in get(bob, mid)["actions"]
    assert "PREDICT" in get(dave, mid)["actions"]
    # the existence of the market is not hidden from the excluded member (PF-04): it is in the feed
    feed = bob.get(f"/api/v1/communities/{cid}/markets", view="OPEN").json()["data"]
    assert mid in {x["market_id"] for x in feed}
    # nothing about exclusions anywhere else in the view served to a third member
    assert "excluded" not in str(get(dave, mid)).replace("you_are_excluded", "")


def test_excluded_members_cannot_stake_or_forecast_zero_stake_included(world: World) -> None:
    w = world
    (alice, bob, carol, dave, _e, _f), cid = six(w)
    mid = market(w, cid, alice, [bob, carol])["market_id"]
    reason = {"reason": "EXCLUDED_BY_CREATOR"}
    r = predict(bob, mid, "YES", YAP, probability=70)
    assert r.status_code == 403 and r.json()["code"] == "NOT_ELIGIBLE" and r.json()["params"] == reason, r.text
    r = forecast(carol, mid, 40)  # a zero-stake first forecast
    assert r.status_code == 403 and r.json()["code"] == "NOT_ELIGIBLE" and r.json()["params"] == reason, r.text
    assert forecast(bob, mid, None).status_code in (400, 403)
    assert w.scalar("SELECT count(*) FROM prediction WHERE market_id = %s", UUID(mid)) == 0
    assert w.scalar("SELECT count(*) FROM forecast_revision WHERE market_id = %s", UUID(mid)) == 0
    assert w.scalar("SELECT count(*) FROM market_pseudonym WHERE market_id = %s", UUID(mid)) == 0  # nothing leaked
    # comments stay allowed; everyone else takes part normally
    assert bob.post(f"/api/v1/markets/{mid}/comments", {"text": "Interesting question."}).status_code == 201
    assert predict(dave, mid, "YES", YAP, probability=60).status_code == 201
    assert forecast(w.members["Erin"], mid, 55).status_code == 201  # a zero-stake forecast of a non-excluded member


def test_the_creator_resolver_and_reviewer_cannot_be_excluded_and_input_is_validated(world: World) -> None:
    w = world
    (alice, bob, carol, dave, _e, _f), cid = six(w)
    ids = {n: w.member_id(cid, m) for n, m in (("alice", alice), ("bob", bob), ("carol", carol), ("dave", dave))}

    def attempt(excluded: list[str], **extra: Any) -> Any:
        return create(alice, w, cid, excluded_member_ids=excluded, **extra)

    for excluded, extra, pointer, code in (
        ([ids["alice"]], {}, "/excluded_member_ids/0", "MUST_DIFFER"),  # the creator
        ([ids["bob"]], {"resolver_member_id": ids["bob"]}, "/excluded_member_ids/0", "MUST_DIFFER"),
        ([ids["carol"]], {"reviewer_member_id": ids["carol"], "resolver_member_id": ids["bob"]},
         "/excluded_member_ids/0", "MUST_DIFFER"),
        ([ids["dave"], ids["dave"]], {}, "/excluded_member_ids/1", "DUPLICATE"),
        ([str(uuid4())], {}, "/excluded_member_ids/0", "NOT_A_MEMBER"),
    ):  # fmt: skip
        body = problem(attempt(excluded, **extra), 400, "VALIDATION_FAILED")
        assert (body["errors"][0]["pointer"], body["errors"][0]["code"]) == (pointer, code), body
    assert attempt([ids["bob"]] * 21).status_code == 400
    assert attempt([]).status_code == 201  # no exclusions is the default
    assert w.scalar("SELECT count(*) FROM market_exclusion") == 0


def test_excluded_members_are_not_eligible_dispute_voters_and_the_payload_round_trips(world: World) -> None:
    w = world
    (alice, bob, carol, dave, erin, _f), cid = six(w)
    data = market(w, cid, alice, [bob])
    with w.pool.connection() as conn:
        m = core.get(conn, UUID(data["market_id"]))
        assert m is not None
        electorate = decider.electorate(conn, m, proposer=alice.user_id, claimants=[])
        assert bob.user_id not in electorate and {carol.user_id, dave.user_id, erin.user_id} <= set(electorate)
        assert exclusions.is_excluded(conn, m.id, bob.user_id) and not exclusions.is_excluded(conn, m.id, carol.user_id)
    inp = MarketInput.from_payload(
        {**_payload(), "excluded_member_ids": [str(w.member_id(cid, bob))]}  # the held-submission payload
    )
    assert inp.excluded_member_ids == (UUID(str(w.member_id(cid, bob))),)
    assert MarketInput.from_payload(inp.payload()).excluded_member_ids == inp.excluded_member_ids
    assert lifecycle.MarketInput.from_payload({k: v for k, v in inp.payload().items() if k != "excluded_member_ids"}
                                              ).excluded_member_ids == ()  # payloads from before 0013  # fmt: skip


def _payload() -> dict[str, Any]:
    return {
        "question": "Will the release ship by Friday?", "yes_criteria": "Tagged", "source": "Git",
        "close_at": "2027-01-01T00:00:00.000000Z", "resolve_by": "2027-01-02T00:00:00.000000Z",
        "ambiguity_rule": "INVALID", "visibility": "OPEN", "influence_declaration": "NO",
    }  # fmt: skip


def test_the_database_refuses_what_the_application_already_refuses(world: World) -> None:
    w = world
    (alice, bob, carol, _d, _e, _f), cid = six(w)
    mid = UUID(market(w, cid, alice, [bob])["market_id"])
    # backstop 1: a position or forecast of an excluded member (raw insert, bypassing the application)
    with pytest.raises(psycopg.errors.CheckViolation, match="excluded"), w.tx() as tx:
        tx.execute(
            """INSERT INTO forecast_revision (id, market_id, community_id, user_id, seq, t, probability, stake_free)
               VALUES (gen_random_uuid(), %s, %s, %s, 1, yb_now(), 50, true)""",
            (mid, cid, bob.user_id),
        )
    # backstop 2: no exclusion after a position or forecast exists; never the creator, resolver or reviewer
    assert predict(carol, mid, "YES", YAP, probability=50).status_code == 201
    with pytest.raises(psycopg.errors.CheckViolation, match="exclusion not allowed"), w.tx() as tx:
        exclusions.record(tx, market_id=mid, community_id=cid, user_ids=[w.members["Dave"].user_id], t=tx.now())
    other = UUID(market(w, cid, alice, [])["market_id"])
    with pytest.raises(psycopg.errors.CheckViolation, match="exclusion not allowed"), w.tx() as tx:
        exclusions.record(tx, market_id=other, community_id=cid, user_ids=[alice.user_id], t=tx.now())
    # the table is insert-only
    with pytest.raises(psycopg.Error), w.tx() as tx:
        tx.execute("DELETE FROM market_exclusion WHERE market_id = %s", (mid,))
