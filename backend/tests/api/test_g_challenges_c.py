"""Stream C at the HTTP edge (M1.7 integration contracts §7.1, §8.1–§8.3; OpenAPI ``proposeChallengeOutcome``,
``confirmChallengeOutcome``, ``disputeChallengeOutcome``, ``decideChallenge``): route ownership, the request envelope
(session, CSRF, ``Idempotency-Key``), the permission matrix by role and state, body validation, and one flow through the
API from creation to the arbiter's decision. Every response is checked against the OpenAPI document by the shared
contract hook."""

from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.routing import APIRoute

from tests.challenges.c_support import (
    c_world,  # noqa: F401 - the fixture ``world`` of stream C
    decide,
    disagree,
    outsider,
    staff_member,
)
from tests.challenges.support import accept, closed, create, pair, propose
from tests.markets.world import YAP, Member, World, code
from yapbet.api.routes import challenge_outcome

pytestmark = pytest.mark.db

OPERATIONS = {
    ("POST", "/api/v1/challenges/{challenge_id}/outcome-proposal"): "proposeChallengeOutcome",
    ("POST", "/api/v1/challenges/{challenge_id}/confirmation"): "confirmChallengeOutcome",
    ("POST", "/api/v1/challenges/{challenge_id}/disagreement"): "disputeChallengeOutcome",
    ("POST", "/api/v1/challenges/{challenge_id}/decision"): "decideChallenge",
}


def _confirm(m: Member, chid: str) -> Any:
    return m.post(f"/api/v1/challenges/{chid}/confirmation")


def test_the_outcome_router_owns_exactly_the_four_operations() -> None:
    routes = {(m, r.path) for r in challenge_outcome.router.routes if isinstance(r, APIRoute) for m in r.methods}
    assert routes == set(OPERATIONS)


def test_h13_is_mounted_and_an_unknown_nominee_is_refused_without_a_record(world: World) -> None:
    """``nominateChallengeDecider`` (M1.8, mounted by the integration): a nominee who is no member of the community is a
    field error (the same answer as for any ineligible member) and nothing is recorded."""
    w = world
    p = pair(w)
    s = closed(p, a=300_000, c=300_000, f=300_000)
    assert propose(p.proposer, s.chid, "YES").status_code == 200
    assert disagree(p.opponent, s.chid).status_code == 200
    r = p.proposer.post(f"/api/v1/challenges/{s.chid}/decider-nomination", {"nominee_member_id": str(uuid4())})
    assert r.status_code == 400 and r.json()["code"] == "VALIDATION_FAILED"
    assert w.scalar("SELECT count(*) FROM challenge_decider_nomination") == 0


@pytest.mark.parametrize("path", ["outcome-proposal", "confirmation", "disagreement", "decision"])
def test_request_envelope_session_csrf_key_and_ids(world: World, path: str) -> None:
    w = world
    p = pair(w)
    s = closed(p, a=300_000, c=300_000, f=300_000)
    url = f"/api/v1/challenges/{s.chid}/{path}"
    body: dict[str, Any] = {
        "outcome-proposal": {"outcome": "YES", "evidence": [{"kind": "LINK", "url": "https://x.example/a"}]},
        "confirmation": None,
        "disagreement": {"reason": "no"},
        "decision": {"decision": "CONFIRM", "reason": "ok"},
    }[path]
    kwargs: dict[str, Any] = {} if body is None else {"json": body}
    anonymous = w.second_client(p.proposer).client.__class__(w.app, raise_server_exceptions=False)
    assert anonymous.post(url, **kwargs).status_code == 401
    assert p.proposer.client.post(url, **kwargs).status_code == 403  # no Origin/CSRF: CSRF_FAILED
    headers = p.proposer.session.write_headers()  # CSRF but no Idempotency-Key
    no_key = p.proposer.client.post(url, headers=headers, **kwargs)
    assert (no_key.status_code, code(no_key)) == (400, "IDEMPOTENCY_KEY_REQUIRED")
    assert p.proposer.post("/api/v1/challenges/not-a-uuid/" + path, body).status_code == 404
    assert p.proposer.post(f"/api/v1/challenges/{uuid4()}/{path}", body).status_code == 404
    assert status_of(w, s.chid) == "CLOSED"


def status_of(w: World, chid: str) -> str:
    return str(w.scalar("SELECT status FROM challenge WHERE id = %s", chid))


def test_bodies_are_validated_before_state_and_never_partly_applied(world: World) -> None:
    w = world
    p = pair(w)
    s = closed(p, a=300_000, c=300_000, f=300_000)
    base = f"/api/v1/challenges/{s.chid}"

    def refused(path: str, body: Any, pointer: str | None = None) -> None:
        r = p.proposer.post(f"{base}/{path}", body)
        assert (r.status_code, code(r)) == (400, "VALIDATION_FAILED"), (path, body, r.text)
        if pointer is not None:
            assert r.json()["errors"][0]["pointer"] == pointer

    refused(
        "outcome-proposal", {"outcome": "MAYBE", "evidence": [{"kind": "LINK", "url": "https://a.example"}]}, "/outcome"
    )
    refused("outcome-proposal", {"outcome": "YES", "evidence": []})
    refused("outcome-proposal", {"outcome": "YES"})
    refused("outcome-proposal", {"outcome": "YES", "evidence": [{"kind": "LINK", "url": "javascript:alert(1)"}]})
    refused("outcome-proposal", {"outcome": "YES", "evidence": [{"kind": "NOTE", "text": "n"}], "note": "x"}, "/note")
    refused("disagreement", {"reason": 5}, "/reason")
    refused("disagreement", {"reason": "r", "evidence": "x"}, "/evidence")
    refused("decision", {"decision": "CONFIRM", "reason": None}, "/reason")
    refused("decision", {"decision": 1, "reason": "r"}, "/decision")
    raw = p.proposer.client.post(
        f"{base}/disagreement", content=b"{not json", headers=p.proposer.session.write_headers(key=uuid4())
    )
    assert raw.status_code in (400, 415), raw.text
    assert status_of(w, s.chid) == "CLOSED" and w.scalar("SELECT count(*) FROM resolution") == 0


# --- the permission matrix by role and state --------------------------------------------------------------------------

PARTIES = ("proposer", "opponent")


def _matrix() -> dict[tuple[str, str, str], tuple[int, str]]:
    """``(state, operation, role) → (status, code)`` of every *refused* combination (the permitted ones are exercised
    by the operation tests). Roles: proposer, opponent, arbiter (accepted), member (a third active member), outsider
    and staff (never a member of the community)."""
    out: dict[tuple[str, str, str], tuple[int, str]] = {}
    for state in ("CLOSED", "PROPOSED", "DISPUTED", "SETTLED"):
        for op in ("propose", "confirm", "disagree", "decide"):
            for role in ("outsider", "staff"):
                out[(state, op, role)] = (404, "NOT_FOUND")
            for role in ("arbiter", "member"):
                out[(state, op, role)] = (403, "NOT_PARTICIPANT")  # party-only actions; decide is the arbiter's
            for role in PARTIES:
                out[(state, op, role)] = (403, "NOT_PARTICIPANT") if op == "decide" else (409, "INVALID_STATE")
    # the proposer never confirms or disagrees with their own proposal (checked after the proposal exists)
    for state in ("PROPOSED", "DISPUTED", "SETTLED"):
        out[(state, "confirm", "proposer")] = (403, "FORBIDDEN")
        out[(state, "disagree", "proposer")] = (403, "FORBIDDEN")
    # permitted: CLOSED propose (both parties), PROPOSED confirm and disagree (opponent), DISPUTED decide (arbiter)
    for key in (("CLOSED", "propose", "proposer"), ("CLOSED", "propose", "opponent"), ("PROPOSED", "confirm", "opponent"),
                ("PROPOSED", "disagree", "opponent"), ("DISPUTED", "decide", "arbiter")):  # fmt: skip
        del out[key]
    # after a settlement: the confirmation window is over (DISPUTE_WINDOW_CLOSED), a decision is a wrong state
    out[("SETTLED", "confirm", "opponent")] = (409, "DISPUTE_WINDOW_CLOSED")
    out[("SETTLED", "decide", "arbiter")] = (409, "INVALID_STATE")
    # a dispute exists: the arbiter's own state-free refusals stay NOT_PARTICIPANT for party-only operations
    out[("DISPUTED", "decide", "opponent")] = (403, "NOT_PARTICIPANT")
    # no dispute before DISPUTED: nobody is the decider (also the named arbiter)
    for state in ("CLOSED", "PROPOSED"):
        out[(state, "decide", "arbiter")] = (403, "NOT_PARTICIPANT")
    return out


def test_permission_matrix_by_role_and_state(world: World) -> None:
    w = world
    p = pair(w)
    # one challenge per state, all with the same accepted arbiter (Dave)
    states: dict[str, str] = {}
    closed_ch = closed(p, a=300_000, c=300_000, f=300_000, arbiter=p.third)
    proposed_ch = closed(p, a=300_000, c=300_000, f=300_000, arbiter=p.third)
    disputed_ch = closed(p, a=300_000, c=300_000, f=300_000, arbiter=p.third)
    settled_ch = closed(p, a=300_000, c=300_000, f=300_000, arbiter=p.third)
    for ch in (proposed_ch, disputed_ch, settled_ch):
        assert propose(p.proposer, ch.chid, "YES").status_code == 200
    for ch in (disputed_ch, settled_ch):
        assert disagree(p.opponent, ch.chid).status_code == 200
    assert decide(p.third, settled_ch.chid, "CONFIRM").status_code == 200
    states = {
        "CLOSED": closed_ch.chid,
        "PROPOSED": proposed_ch.chid,
        "DISPUTED": disputed_ch.chid,
        "SETTLED": settled_ch.chid,
    }
    actors: dict[str, Member] = {  # after the states: the clock moves while they are built (staff sessions are short)
        "proposer": p.proposer,
        "opponent": p.opponent,
        "arbiter": p.third,
        "member": p.owner,
        "outsider": outsider(w),
        "staff": staff_member(w),
    }
    calls = {
        "propose": lambda m, chid: propose(m, chid, "NO"),
        "confirm": _confirm,
        "disagree": disagree,
        "decide": lambda m, chid: decide(m, chid, "CONFIRM"),
    }
    for (state, op, role), (http, problem) in _matrix().items():
        r = calls[op](actors[role], states[state])
        assert (r.status_code, code(r)) == (http, problem), (state, op, role, r.text)
    for state, chid in states.items():  # refusals changed nothing
        assert (
            status_of(w, chid)
            == {"CLOSED": "CLOSED", "PROPOSED": "PROPOSED", "DISPUTED": "DISPUTED", "SETTLED": "SETTLED"}[state]
        )
    assert w.scalar("SELECT count(*) FROM settlement") == 1 and w.scalar("SELECT count(*) FROM dispute") == 2


# --- one flow through the API -----------------------------------------------------------------------------------------


def test_flow_from_creation_to_the_arbiters_change(world: World) -> None:
    """Create, accept (partial), close, propose, disagree, the arbiter changes the outcome: every view agrees."""
    w = world
    p = pair(w)
    a, c, f = 10 * YAP, 20 * YAP, 10 * YAP
    matched = a * f // c  # independent reference: floor(a·F/c)
    ch = create(w, p.proposer, p.cid, p.opponent, a=a, c=c, arbiter_member_id=w.member_id(p.cid, p.third))
    chid = ch["challenge_id"]
    assert accept(p.opponent, chid, f, matched, accept_arbiter=True).status_code == 200
    w.advance_clock(7200 + 1)
    assert w.run_worker() == 1
    bob, carol, dave = w.second_client(p.proposer), w.second_client(p.opponent), w.second_client(p.third)
    assert propose(bob, chid, "YES").status_code == 200
    assert carol.get(f"/api/v1/challenges/{chid}").json()["data"]["actions"] == ["CONFIRM", "DISAGREE"]
    assert disagree(carol, chid, "Not what the timetable says.").status_code == 200
    assert dave.get(f"/api/v1/challenges/{chid}").json()["data"]["actions"] == ["DECIDE", "DECLINE_ARBITRATION"]  # D118
    done = decide(dave, chid, "CHANGE", "The record shows NO.", outcome="NO")
    assert done.status_code == 200
    data = done.json()["data"]
    assert data["status"] == "SETTLED" and data["actions"] == []
    assert data["dispute"]["decision"]["decided_by_kind"] == "ARBITER"
    result = bob.get(f"/api/v1/challenges/{chid}/settlement").json()["data"]
    pot = matched + f
    assert [(ln["member"]["cmid"], ln["staked"], ln["payout"], ln["net"], ln["outcome"]) for ln in result["lines"]] == [
        (w.cmid(p.cid, p.proposer), str(matched), "0", str(-matched), "LOST"),
        (w.cmid(p.cid, p.opponent), str(f), str(pot), str(matched), "WON"),
    ]
    assert result["summary"]["outcome"] == "NO" and result["summary"]["void_cause"] is None
    w.assert_invariants()
    assert UUID(chid)
