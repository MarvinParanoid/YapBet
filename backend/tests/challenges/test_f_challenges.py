"""Stream F challenges through the API on real PostgreSQL (M1.3 contracts §3.2, §7.2, §7.3, §8.1, §11.3): the exact
figures of challenge C1, quotes and stale terms, expiry with the release of ``a``, silence, event voids and the
parties' refusals. Expected amounts are computed independently (``A = floor(a·F/c)`` in the test)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest

from tests.markets.world import DAY, YAP, Member, World, code, iso

pytestmark = pytest.mark.db


def challenge_body(
    w: World,
    cid: UUID,
    opponent: Member,
    *,
    a: int,
    c: int,
    accept_in: float = 3600,
    close_in: float = 7200,
    side: str = "YES",
    **extra: Any,
) -> dict[str, Any]:
    now = w.now()
    return {
        "opponent_member_id": w.member_id(cid, opponent),
        "claim": "The bus arrives before nine tomorrow.",
        "yes_criteria": "Timetable record shows arrival before 09:00.",
        "source": "City transit website",
        "proposer_side": side,
        "proposer_stake": str(a),
        "asked_stake": str(c),
        "accept_deadline": iso(now + timedelta(seconds=accept_in)),
        "close_at": iso(now + timedelta(seconds=close_in)),
        "prohibited_categories_confirmed": True,
        **extra,
    }


def create(w: World, proposer: Member, cid: UUID, opponent: Member, **kw: Any) -> dict[str, Any]:
    resp = proposer.post(f"/api/v1/communities/{cid}/challenges", challenge_body(w, cid, opponent, **kw))
    assert resp.status_code == 201, resp.text
    return dict(resp.json()["data"])


def accept(
    m: Member,
    chid: str,
    f: int,
    a_matched: int,
    version: int = 1,
    *,
    accept_arbiter: bool | None = None,
    **headers: Any,
) -> Any:
    body: dict[str, Any] = {"amount": str(f), "terms": {"terms_version": version, "matched_stake": str(a_matched)}}
    if accept_arbiter is not None:
        body["accept_arbiter"] = accept_arbiter
    return m.post(f"/api/v1/challenges/{chid}/acceptance", body)


def propose(m: Member, chid: str, outcome: str) -> Any:
    return m.post(
        f"/api/v1/challenges/{chid}/outcome-proposal",
        {"outcome": outcome, "evidence": [{"kind": "LINK", "url": "https://transit.example/log"}]},
    )


def test_challenge_c1_partial_acceptance_and_confirmed_yes(world: World) -> None:
    """§7.3 C1: Bob proposes YES a = 10 YAP, c = 20 YAP; Carol accepts F = 10 YAP → A = 5 YAP, 5 YAP released;
    Bob proposes YES after close, Carol confirms; Bob receives A + F = 15 YAP."""
    w = world
    alice, bob, carol = w.member("Alice"), w.member("Bob", fund=50 * YAP), w.member("Carol", fund=50 * YAP)
    cid = w.community(alice, [bob, carol])
    a, c, f = 10 * YAP, 20 * YAP, 10 * YAP
    matched = a * f // c  # independent: floor(a·F/c)
    assert matched == 5_000_000
    ch = create(w, bob, cid, carol, a=a, c=c)
    chid = ch["challenge_id"]
    assert ch["status"] == "OPEN" and ch["implied_probability"] == {"num": 1, "den": 3}
    quote = carol.get(f"/api/v1/challenges/{chid}/quote", amount=str(f))
    assert quote.status_code == 200
    assert quote.json()["data"] == {
        "amount": str(f),
        "matched_stake": str(matched),
        "released_to_proposer": str(a - matched),
        "opponent_max_loss": str(f),
        "opponent_gross_payout": str(matched + f),
        "opponent_net_gain": str(matched),
        "terms": {"terms_version": 1, "matched_stake": str(matched)},
    }
    ok = accept(carol, chid, f, matched)
    assert ok.status_code == 200, ok.text
    assert ok.json()["data"]["released_to_proposer"] == str(a - matched)
    w.advance_clock(7200)
    assert w.run_worker() == 1  # H7 close
    assert propose(bob, chid, "YES").status_code == 200
    confirmed = carol.post(f"/api/v1/challenges/{chid}/confirmation")
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["data"]["status"] == "SETTLED"
    assert confirmed.json()["data"]["proposal"]["response"] == "CONFIRMED"
    assert w.postings(challenge_id=UUID(chid)) == [
        ("CHALLENGE_LOCK", {"Bob": -10_000_000, "escrow": 10_000_000}),
        ("CHALLENGE_ACCEPT", {"Carol": -10_000_000, "escrow": 10_000_000}),
        ("CHALLENGE_RELEASE", {"escrow": -5_000_000, "Bob": 5_000_000}),
        ("SETTLEMENT", {"escrow": -15_000_000, "Bob": matched + f}),
    ]
    assert w.balance(bob) == 50 * YAP - a + (a - matched) + matched + f == 60 * YAP
    assert w.balance(carol) == 40 * YAP
    row = w.rows(
        """SELECT settlement_kind, outcome, total, winning_pool, losing_pool, residual, scored
                      FROM settlement WHERE challenge_id = %s""",
        chid,
    )
    assert row == [("WINNER", "YES", 15 * YAP, 5 * YAP, 10 * YAP, 0, False)]
    got = carol.get(f"/api/v1/challenges/{chid}/settlement").json()["data"]
    assert [(ln["member"]["cmid"], ln["staked"], ln["payout"], ln["outcome"]) for ln in got["lines"]] == [
        (w.cmid(cid, bob), "5000000", "15000000", "WON"),
        (w.cmid(cid, carol), "10000000", "0", "LOST"),
    ]
    types = [r[0] for r in w.rows("SELECT entry_type FROM log_entry WHERE community_id = %s ORDER BY idx", cid)][-5:]
    assert types == [
        "CHALLENGE_CREATED",
        "CHALLENGE_ACCEPTED",
        "CHALLENGE_CLOSED",
        "CHALLENGE_OUTCOME_PROPOSED",
        "CHALLENGE_SETTLED",
    ]
    assert w.scalar("SELECT count(*) FROM receipt WHERE source_id = %s", chid) == 2  # proposer and opponent


def test_acceptance_refusals_terms_and_expiry_release(world: World) -> None:
    w = world
    alice, bob, carol = w.member("Alice"), w.member("Bob", fund=50 * YAP), w.member("Carol", fund=3 * YAP)
    dave = w.member("Dave")
    cid = w.community(alice, [bob, carol, dave])
    ch = create(w, bob, cid, carol, a=1, c=3, accept_in=1000)
    chid = ch["challenge_id"]
    assert code(carol.get(f"/api/v1/challenges/{chid}/quote", amount="1")) == "TOO_SMALL"  # floor(1·1/3) = 0
    assert code(carol.get(f"/api/v1/challenges/{chid}/quote", amount="4")) == "VALIDATION_FAILED"  # F > c
    assert code(accept(bob, chid, 3, 1)) == "FORBIDDEN"  # the proposer
    assert code(accept(dave, chid, 3, 1)) == "NOT_PARTICIPANT"
    assert code(accept(carol, chid, 1, 1)) == "TOO_SMALL"
    stale = accept(carol, chid, 3, 2)
    assert stale.status_code == 409 and code(stale) == "TERMS_CHANGED"
    assert stale.json()["params"]["current_terms"] == {"terms_version": 1, "matched_stake": "1"}
    assert code(accept(carol, chid, 3, 1, version=2)) == "TERMS_CHANGED"
    big = create(w, bob, cid, carol, a=10 * YAP, c=10 * YAP, accept_in=1000)
    assert code(accept(carol, big["challenge_id"], 10 * YAP, 10 * YAP)) == "INSUFFICIENT_BALANCE"
    assert w.scalar("SELECT count(*) FROM posting WHERE kind = 'CHALLENGE_ACCEPT'") == 0
    w.advance_clock(1000)
    late = accept(carol, chid, 3, 1)
    assert late.status_code == 409 and code(late) == "CHALLENGE_EXPIRED"
    # the refused request's own advance expired the challenge and released a (H5); the worker does the other
    assert w.scalar("SELECT status FROM challenge WHERE id = %s", chid) == "EXPIRED"
    assert w.postings(challenge_id=UUID(chid)) == [
        ("CHALLENGE_LOCK", {"Bob": -1, "escrow": 1}),
        ("CHALLENGE_RELEASE", {"escrow": -1, "Bob": 1}),
    ]
    assert w.run_worker() == 1
    assert w.postings(challenge_id=UUID(big["challenge_id"]))[-1] == (
        "CHALLENGE_RELEASE",
        {"escrow": -10 * YAP, "Bob": 10 * YAP},
    )
    assert w.balance(bob) == 50 * YAP
    assert code(carol.get(f"/api/v1/challenges/{chid}/quote", amount="3")) == "INVALID_STATE"
    events = w.rows("SELECT payload FROM log_entry WHERE entry_type = 'CHALLENGE_EXPIRED' ORDER BY idx")
    assert len(events) == 2


def test_create_challenge_refusals(world: World) -> None:
    w = world
    alice, bob, carol = w.member("Alice"), w.member("Bob", fund=5 * YAP), w.member("Carol")
    outsider = w.member("Olga")
    cid = w.community(alice, [bob, carol], stake_cap=20 * YAP)
    off = w.community(alice, [bob, carol], challenges_enabled=False)
    url = f"/api/v1/communities/{cid}/challenges"
    assert outsider.post(url, challenge_body(w, cid, carol, a=YAP, c=YAP)).status_code == 404
    for change, pointer in (
        ({"opponent_member_id": w.member_id(cid, bob)}, "/opponent_member_id"),
        ({"opponent_member_id": str(uuid4())}, "/opponent_member_id"),
        (
            {"arbiter_member_id": w.member_id(cid, carol)},
            "/arbiter_member_id",
        ),  # M1.7: the arbiter must be a third member
        ({"probability": 100}, "/probability"),  # M1.7: 1-99 or null
        ({"claim": "short"}, "/claim"),
    ):
        resp = bob.post(url, {**challenge_body(w, cid, carol, a=YAP, c=YAP), **change})
        assert resp.status_code == 400 and resp.json()["errors"][0]["pointer"] == pointer, (change, resp.text)
    late = challenge_body(w, cid, carol, a=YAP, c=YAP, accept_in=7200, close_in=3600)
    assert bob.post(url, late).json()["errors"][0]["pointer"] == "/close_at"
    assert code(bob.post(url, challenge_body(w, cid, carol, a=21 * YAP, c=YAP))) == "OVER_STAKE_CAP"
    assert code(bob.post(url, challenge_body(w, cid, carol, a=6 * YAP, c=YAP))) == "INSUFFICIENT_BALANCE"
    disabled = bob.post(f"/api/v1/communities/{off}/challenges", challenge_body(w, off, carol, a=YAP, c=YAP))
    assert code(disabled) == "POLICY_DISALLOWS"
    assert w.scalar("SELECT count(*) FROM challenge") == 0
    key = uuid4()
    body = challenge_body(w, cid, carol, a=YAP, c=YAP)
    first = bob.post(url, body, key=key)
    assert first.status_code == 201 and bob.post(url, body, key=key).content == first.content
    assert w.scalar("SELECT count(*) FROM challenge") == 1
    view = carol.get(f"/api/v1/challenges/{first.json()['data']['challenge_id']}").json()["data"]
    assert view["actions"] == ["ACCEPT", "DECLINE"] and view["opponent"]["is_me"]  # M1.7: D101 required actions
    assert outsider.get(f"/api/v1/challenges/{first.json()['data']['challenge_id']}").status_code == 404


def test_outcome_proposal_rules_silence_and_event_void(world: World) -> None:
    w = world
    alice, bob, carol = w.member("Alice"), w.member("Bob", fund=50 * YAP), w.member("Carol", fund=50 * YAP)
    cid = w.community(alice, [bob, carol])
    silent = create(w, bob, cid, carol, a=4 * YAP, c=4 * YAP)["challenge_id"]
    void = create(w, bob, cid, carol, a=4 * YAP, c=2 * YAP, side="NO")["challenge_id"]
    late = create(w, bob, cid, carol, a=YAP, c=YAP)["challenge_id"]
    assert accept(carol, silent, 4 * YAP, 4 * YAP).status_code == 200
    assert accept(carol, void, 2 * YAP, 4 * YAP).status_code == 200
    assert accept(carol, late, YAP, YAP).status_code == 200
    early = propose(bob, silent, "YES")
    assert early.status_code == 409 and code(early) == "INVALID_STATE"
    assert (
        code(
            alice.post(
                f"/api/v1/challenges/{silent}/outcome-proposal",
                {"outcome": "YES", "evidence": [{"kind": "NOTE", "text": "x"}]},
            )
        )
        == "NOT_PARTICIPANT"
    )
    w.advance_clock(7200)
    assert propose(carol, silent, "NO").status_code == 200  # the opponent proposes; the proposer stays silent
    assert propose(bob, void, "INVALID").status_code == 200
    assert propose(bob, late, "YES").status_code == 200
    assert code(propose(bob, silent, "YES")) == "INVALID_STATE"
    assert code(carol.post(f"/api/v1/challenges/{silent}/confirmation")) == "FORBIDDEN"  # her own proposal
    assert code(alice.post(f"/api/v1/challenges/{silent}/confirmation")) == "NOT_PARTICIPANT"
    assert carol.post(f"/api/v1/challenges/{void}/confirmation").status_code == 200
    assert w.postings(challenge_id=UUID(void))[-1] == ("REFUND", {"escrow": -6 * YAP, "Bob": 4 * YAP, "Carol": 2 * YAP})
    assert w.rows(
        "SELECT settlement_kind, settlement_reason, winning_pool FROM settlement WHERE challenge_id = %s", void
    ) == [("EVENT_VOID", "INVALID", None)]
    w.advance_clock(DAY)
    window = carol.post(f"/api/v1/challenges/{late}/confirmation")
    assert window.status_code == 409 and code(window) == "DISPUTE_WINDOW_CLOSED"
    assert w.scalar("SELECT status FROM challenge WHERE id = %s", late) == "SETTLED"  # settled by that request
    assert w.run_worker() == 1  # H11: silence confirms the opponent's NO
    assert w.postings(challenge_id=UUID(silent))[-1] == ("SETTLEMENT", {"escrow": -8 * YAP, "Carol": 8 * YAP})
    view = bob.get(f"/api/v1/challenges/{silent}").json()["data"]
    assert view["proposal"]["response"] == "CONFIRMED_BY_SILENCE" and view["settlement_summary"]["outcome"] == "NO"
    assert w.balance(bob) == (50 - 4 + 1) * YAP  # lost 4 (silent), refunded (void), won 1 (late)
    assert w.balance(carol) == (50 + 4 - 1) * YAP


def test_confirmation_while_settlement_frozen_is_refused_and_settles_after_the_lift(world: World) -> None:
    from tests.markets.test_f_market_rules import _freeze, _lift  # noqa: PLC0415
    from yapbet.freeze import flags  # noqa: PLC0415

    w = world
    alice, bob, carol = w.member("Alice"), w.member("Bob", fund=10 * YAP), w.member("Carol", fund=10 * YAP)
    cid = w.community(alice, [bob, carol])
    chid = create(w, bob, cid, carol, a=2 * YAP, c=2 * YAP)["challenge_id"]
    assert accept(carol, chid, 2 * YAP, 2 * YAP).status_code == 200
    w.advance_clock(7200)
    assert propose(bob, chid, "YES").status_code == 200
    _freeze(w, flags.FreezeFlag.SETTLEMENT_FROZEN)
    key = uuid4()
    frozen = carol.post(f"/api/v1/challenges/{chid}/confirmation", key=key)
    assert frozen.status_code == 503 and code(frozen) == "SETTLEMENT_FROZEN"
    assert w.scalar("SELECT status FROM challenge WHERE id = %s", chid) == "PROPOSED"
    assert w.scalar("SELECT count(*) FROM settlement WHERE challenge_id = %s", chid) == 0
    _lift(w, flags.FreezeFlag.SETTLEMENT_FROZEN)
    assert carol.post(f"/api/v1/challenges/{chid}/confirmation", key=key).status_code == 200
    assert w.postings(challenge_id=UUID(chid))[-1] == ("SETTLEMENT", {"escrow": -4 * YAP, "Bob": 4 * YAP})
