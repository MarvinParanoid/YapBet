"""Stream B (M1.5): community settings, policy versions, roles, ownership transfer, leaving, removal, closure (D60),
staff community actions, the community log with the M1.5 entry types, ``listSignedHeads`` and the daily heads job —
through the API on a real PostgreSQL 18 (M1.5 contracts §3, §8 DEC-2, §10 B; auth §7.2 rows 3–12, SEC-ST5;
api.md OC-1/OC-2; T-SEC-52, T-CONC-07, T-CONC-39).

Uses stream F's test world (``tests.markets.world``: members with real sessions, communities written as
``createCommunity``/``acceptInvitation`` leave them, markets, the worker's ``advance_due``)."""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from psycopg_pool import ConnectionPool
from yapbet_canonical import KeyTimeline
from yapbet_canonical.verify.log import verify_log

from tests.challenges.test_f_challenges import challenge_body
from tests.communities.b_support import (
    etag,
    send,
    wait_for_lock_waiter,
)
from tests.identity.flows import problem
from tests.markets.world import (
    DAY,
    YAP,
    Member,
    World,
    make_world,
    market_body,
)
from tests.support import factories as f
from tests.support.auth import login
from tests.support.testdb import TestDatabase
from yapbet.challenges import lifecycle as challenges
from yapbet.communities import governance, service
from yapbet.evidence import heads_job, ids, log
from yapbet.markets import lifecycle as markets

pytestmark = pytest.mark.db


@pytest.fixture
def world(db: TestDatabase, app_pool: ConnectionPool) -> Iterator[World]:
    """Stream F's world (``tests.markets.world``)."""
    yield from make_world(db, app_pool)


def _types(w: World, cid: UUID) -> list[str]:
    return [str(r[0]) for r in w.rows("SELECT entry_type FROM log_entry WHERE community_id = %s ORDER BY idx", cid)]


def _audit(w: World, cid: UUID) -> list[str]:
    return [str(r[0]) for r in w.rows("SELECT action FROM audit_event WHERE community_id = %s ORDER BY seq", cid)]


def _market(w: World, m: Member, cid: UUID, **kw: Any) -> dict[str, Any]:
    r = m.post(f"/api/v1/communities/{cid}/markets", market_body(w, cid, **kw))
    assert r.status_code == 201, r.text
    return dict(r.json()["data"])


def _role(w: World, m: Member, cid: UUID, target: Member, role: str) -> Any:
    return send(m, "PUT", f"/api/v1/communities/{cid}/members/{w.member_id(cid, target)}/role", {"role": role},
                if_match=etag(m, cid))  # fmt: skip


def _ctx(w: World) -> service.LogContext:
    return service.LogContext(w.signer, w.settings.member_id_key, w.settings.operator_id)


def _verify(w: World, cid: UUID) -> int:
    """The whole community log verifies against its signed heads and the registered key (canonical formats §10.2)."""
    with w.pool.connection() as conn:
        items = log.items(conn, cid, limit=1000)
        heads = [log.latest_head(conn, cid)]
        activated = conn.execute("SELECT activated_at FROM signing_key").fetchone()
    assert heads[0] is not None and activated is not None
    timeline = KeyTimeline(w.signer.key_id, w.signer.public_key.hex(), log.format_timestamp(activated[0]))
    result = verify_log(items, heads, timeline, community_id=str(cid), operator_id=w.settings.operator_id)
    return int(result.verified_to)


# --- updateCommunity: policy versions, house rules, If-Match (C2; OC-1, OC-2) ---------------------------------------


def test_update_versions_the_policy_and_house_rules_under_if_match(world: World) -> None:
    w = world
    alice, bob, carol = w.member("Alice"), w.member("Bob"), w.member("Carol")
    cid = w.community(alice, [bob, carol])
    url = f"/api/v1/communities/{cid}"
    assert _role(w, alice, cid, bob, "ADMIN").status_code == 200  # an admin may edit (rows 3–4)
    v2 = etag(alice, cid)
    assert v2 == '"v2"'
    problem(send(carol, "PATCH", url, {"name": "Renamed"}, if_match=v2), 403, "FORBIDDEN")  # a member may not
    problem(send(bob, "PATCH", url, {"name": "Renamed"}), 428, "PRECONDITION_REQUIRED")
    problem(send(bob, "PATCH", url, {"name": "Renamed"}, if_match="v2"), 400, "VALIDATION_FAILED")
    problem(send(bob, "PATCH", url, {}, if_match=v2), 400, "VALIDATION_FAILED")  # minProperties 1
    problem(send(bob, "PATCH", url, {"policy": {"min_stake": "30000000"}}, if_match=v2), 400,
            "VALIDATION_FAILED")  # min_stake above the current stake_cap (checked under the lock)  # fmt: skip
    body = {"policy": {"min_stake": "20000", "members_may_invite": True, "default_visibility": "NAMES_HIDDEN"},
            "house_rules": ["Be kind", "No spam"], "description": "Weekly games"}  # fmt: skip
    r = send(bob, "PATCH", url, body, if_match=v2)
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert r.headers["ETag"] == '"v3"' and data["version"] == 3
    assert data["policy"]["version"] == 2 and data["policy"]["min_stake"] == "20000"
    assert data["policy"]["members_may_invite"] is True and data["policy"]["default_visibility"] == "NAMES_HIDDEN"
    assert data["house_rules"] == ["Be kind", "No spam"] and data["house_rules_version"] == 2
    stale = problem(send(alice, "PATCH", url, {"name": "Other"}, if_match=v2), 412, "VERSION_CONFLICT")
    assert stale["params"]["current_version"] == 3
    # a request without a difference changes nothing (no version, no entry)
    same = send(alice, "PATCH", url, {"description": "Weekly games"}, if_match='"v3"')
    assert same.status_code == 200 and same.json()["data"]["version"] == 3
    # facts: v1 untouched, v2 appended; POLICY_CHANGED by Bob's cmid with the v2 record
    assert w.scalar("SELECT count(*) FROM community_policy WHERE community_id = %s", cid) == 2
    assert w.scalar("SELECT min_stake FROM community_policy WHERE community_id = %s AND version = 1", cid) == YAP
    changed = [it for it in log.items(w.pool.connection().__enter__(), cid) if it["entry"]["type"] == "POLICY_CHANGED"]
    assert len(changed) == 1
    payload = changed[0]["payload"]
    assert payload["changed_by"] == w.cmid(cid, bob) and payload["policy"]["policy_version"] == "2"
    assert _audit(w, cid)[-1] == "COMMUNITY_UPDATED"
    # a market created now records the version in force (REQ-C7); the new policy defaults to NAMES_HIDDEN, which needs
    # four active members (422 NAMES_HIDDEN_NEEDS_4_MEMBERS), so this small community asks for OPEN explicitly
    problem(alice.post(f"/api/v1/communities/{cid}/markets", market_body(w, cid)), 422, "NAMES_HIDDEN_NEEDS_4_MEMBERS")
    market = _market(w, alice, cid, visibility="OPEN")
    assert w.scalar("SELECT policy_version FROM market WHERE id = %s", market["market_id"]) == 2
    assert _verify(w, cid) == len(_types(w, cid)) - 1


# --- roles, transfer, leave, remove (T-SEC-52; REQ-C5, REQ-C6; rows 7–11) --------------------------------------------


def test_roles_transfer_leave_and_remove_follow_the_matrix(world: World) -> None:
    w = world
    alice, bob, carol, dave = w.member("Alice"), w.member("Bob"), w.member("Carol"), w.member("Dave")
    cid = w.community(alice, [bob, carol, dave])
    base = f"/api/v1/communities/{cid}"
    problem(_role(w, bob, cid, carol, "ADMIN"), 403, "FORBIDDEN")  # row 7: members never
    r = _role(w, alice, cid, bob, "ADMIN")
    assert r.status_code == 200 and r.json()["data"]["role"] == "ADMIN"
    assert r.json()["data"]["member"]["cmid"] == w.cmid(cid, bob) and "user_id" not in r.text
    assert _role(w, alice, cid, bob, "ADMIN").json()["data"]["role"] == "ADMIN"  # unchanged: no new version
    assert etag(alice, cid) == '"v2"'
    problem(_role(w, bob, cid, carol, "ADMIN"), 403, "FORBIDDEN")  # row 7: admins never
    problem(_role(w, alice, cid, alice, "ADMIN"), 409, "INVALID_STATE")  # the owner changes only by transfer
    transfer = f"{base}/ownership-transfer"
    problem(send(bob, "POST", transfer, {"new_owner_member_id": w.member_id(cid, bob)}, if_match=etag(bob, cid)),
            403, "FORBIDDEN")  # fmt: skip
    problem(send(alice, "POST", transfer, {"new_owner_member_id": w.member_id(cid, carol)},
                 if_match=etag(alice, cid)), 409, "INVALID_STATE")  # not an admin  # fmt: skip
    problem(send(alice, "POST", transfer, {"new_owner_member_id": str(uuid4())}, if_match=etag(alice, cid)), 404,
            "NOT_FOUND")  # fmt: skip
    w.advance_clock(11 * 60)  # the authentication is no longer recent (SEC-UP1)
    problem(send(alice, "POST", transfer, {"new_owner_member_id": w.member_id(cid, bob)}, if_match=etag(alice, cid)),
            403, "STEP_UP_REQUIRED")  # fmt: skip
    alice = w.second_client(alice)  # a fresh sign-in counts as the step-up
    r = send(alice, "POST", transfer, {"new_owner_member_id": w.member_id(cid, bob)}, if_match=etag(alice, cid))
    assert r.status_code == 200, r.text
    assert r.json()["data"]["my_membership"]["role"] == "ADMIN" and r.headers["ETag"] == '"v3"'
    assert w.scalar("SELECT count(*) FROM membership WHERE community_id = %s AND role = 'OWNER'", cid) == 1
    assert w.scalar("SELECT user_id FROM membership WHERE community_id = %s AND role = 'OWNER'", cid) == bob.user_id
    problem(bob.post(f"{base}/leave"), 409, "OWNER_MUST_TRANSFER")  # row 11 c6
    # row 9 c5: an admin removes members only
    problem(send(alice, "POST", f"{base}/members/{w.member_id(cid, bob)}/removal", {"reason": "x"},
                 if_match=etag(alice, cid)), 403, "FORBIDDEN")  # fmt: skip
    assert _role(w, bob, cid, dave, "ADMIN").status_code == 200
    problem(send(alice, "POST", f"{base}/members/{w.member_id(cid, dave)}/removal", {"reason": "x"},
                 if_match=etag(alice, cid)), 403, "FORBIDDEN")  # fmt: skip
    problem(send(carol, "POST", f"{base}/members/{w.member_id(cid, dave)}/removal", {"reason": "x"},
                 if_match=etag(carol, cid)), 403, "FORBIDDEN")  # fmt: skip
    problem(send(alice, "POST", f"{base}/members/{w.member_id(cid, alice)}/removal", {"reason": "x"},
                 if_match=etag(alice, cid)), 409, "INVALID_STATE")  # removing oneself is a leave  # fmt: skip
    problem(send(alice, "POST", f"{base}/members/{w.member_id(cid, carol)}/removal", {"reason": "spam"}), 428,
            "PRECONDITION_REQUIRED")  # fmt: skip
    r = send(
        alice,
        "POST",
        f"{base}/members/{w.member_id(cid, carol)}/removal",
        {"reason": "spam"},
        if_match=etag(alice, cid),
    )
    assert r.status_code == 200 and r.json()["data"]["member"]["status"] == "REMOVED", r.text
    assert r.json()["data"]["left_at"] is not None
    v = etag(dave, cid)
    r = dave.post(f"{base}/leave")
    assert r.status_code == 200 and r.json()["data"]["member"]["status"] == "LEFT"
    assert etag(bob, cid) == v  # leaving is not a version change (OC-1)
    # T-SEC-23: departed members lose access on their next request
    for gone in (carol, dave):
        problem(gone.get(base), 404, "NOT_FOUND")
        problem(gone.get(f"{base}/log/entries"), 404, "NOT_FOUND")
    problem(send(alice, "POST", f"{base}/members/{w.member_id(cid, carol)}/removal", {"reason": "x"},
                 if_match=etag(alice, cid)), 409, "INVALID_STATE")  # already removed  # fmt: skip
    # SEC-I6: LEFT may rejoin, REMOVED may not
    code = bob.post(f"{base}/invitations", {"max_uses": 5}).json()["data"]["code"]
    assert dave.post(f"/api/v1/invitations/{code}/join", {"house_rules_version": 1}).status_code == 201
    problem(carol.post(f"/api/v1/invitations/{code}/join", {"house_rules_version": 1}), 403,
            "REMOVED_FROM_COMMUNITY")  # fmt: skip
    assert _types(w, cid)[-8:] == ["ROLE_CHANGED", "ROLE_CHANGED", "ROLE_CHANGED", "ROLE_CHANGED", "MEMBER_REMOVED",
                                   "MEMBER_LEFT", "INVITATION_CREATED", "MEMBER_JOINED"]  # fmt: skip
    actions = _audit(w, cid)
    for action in ("ROLE_CHANGED", "OWNERSHIP_TRANSFERRED", "MEMBER_REMOVED", "MEMBER_LEFT"):
        assert action in actions
    with w.pool.connection() as conn:
        entries = {it["entry"]["type"]: it["payload"] for it in log.items(conn, cid, limit=100)}
    assert entries["MEMBER_REMOVED"] == {"member": w.cmid(cid, carol), "removed_by": w.cmid(cid, alice)}
    assert _verify(w, cid) == len(_types(w, cid)) - 1


def test_leave_and_removal_keep_positions_and_they_settle(world: World) -> None:
    """REQ-C6: a departed member's open positions stay and settle normally; no YAP moves at leave or removal."""
    w = world
    alice, bob, carol = w.member("Alice"), w.member("Bob", fund=100 * YAP), w.member("Carol", fund=100 * YAP)
    dave = w.member("Dave")
    cid = w.community(alice, [bob, carol, dave])
    mid = _market(w, alice, cid)["market_id"]
    assert (
        bob.post(
            f"/api/v1/markets/{mid}/predictions", {"side": "YES", "stake": str(30 * YAP), "influence_declaration": "NO"}
        ).status_code
        == 201
    )
    assert (
        carol.post(
            f"/api/v1/markets/{mid}/predictions", {"side": "NO", "stake": str(20 * YAP), "influence_declaration": "NO"}
        ).status_code
        == 201
    )
    before = w.rows("SELECT id, balance FROM ledger_account ORDER BY id")
    assert bob.post(f"/api/v1/communities/{cid}/leave").status_code == 200
    r = send(
        alice,
        "POST",
        f"/api/v1/communities/{cid}/members/{w.member_id(cid, carol)}/removal",
        {"reason": "x"},
        if_match=etag(alice, cid),
    )
    assert r.status_code == 200, r.text
    assert w.rows("SELECT id, balance FROM ledger_account ORDER BY id") == before  # nothing moved
    problem(bob.get(f"/api/v1/markets/{mid}"), 404, "NOT_FOUND")  # T-SEC-23
    assert w.scalar("SELECT count(*) FROM market_position WHERE market_id = %s", mid) == 2
    w.advance_clock(21 * 60)
    assert w.run_worker() >= 1
    resolver = w.second_client(alice)
    r = resolver.post(f"/api/v1/markets/{mid}/resolution", {"outcome": "YES",
                                                             "evidence": [{"kind": "NOTE", "text": "Done."}]})  # fmt: skip
    assert r.status_code == 201, r.text
    w.advance_clock(DAY + 1)
    assert w.run_worker() == 1
    assert w.scalar("SELECT status FROM market WHERE id = %s", mid) == "SETTLED"
    assert w.balance(bob) == 120 * YAP and w.balance(carol) == 80 * YAP


# --- closure (D60, DEC-2) -----------------------------------------------------------------------------------------


def test_closure_is_refused_while_anything_is_open_and_then_closes_the_community(world: World) -> None:
    w = world
    alice, bob = w.member("Alice"), w.member("Bob")
    cid = w.community(alice, [bob])
    url = f"/api/v1/communities/{cid}/closure"
    name = alice.get(f"/api/v1/communities/{cid}").json()["data"]["name"]
    code = alice.post(f"/api/v1/communities/{cid}/invitations", {"max_uses": 3}).json()["data"]["code"]
    mid = _market(w, alice, cid)["market_id"]
    body = problem(send(alice, "POST", url, {"confirm_name": name}, if_match=etag(alice, cid)), 409, "INVALID_STATE")
    assert body["params"] == {}  # ProblemParams has no member for the counts (they are in the audit-free detail)
    problem(send(bob, "POST", url, {"confirm_name": name}, if_match=etag(bob, cid)), 403, "FORBIDDEN")
    problem(send(alice, "POST", url, {"confirm_name": "Wrong"}, if_match=etag(alice, cid)), 400, "VALIDATION_FAILED")
    problem(send(alice, "POST", url, {"confirm_name": name}), 428, "PRECONDITION_REQUIRED")
    # the market settles (no stakes): nothing is open any more
    w.advance_clock(21 * 60)
    w.run_worker()
    problem(send(alice, "POST", url, {"confirm_name": name}, if_match=etag(alice, cid)), 403, "STEP_UP_REQUIRED")
    alice = w.second_client(alice)
    r = alice.post(f"/api/v1/markets/{mid}/resolution", {"outcome": "YES", "evidence": [{"kind": "NOTE", "text": "x"}]})
    assert r.status_code == 201, r.text
    w.advance_clock(DAY + 1)
    assert w.run_worker() == 1
    alice = w.second_client(alice)
    key = uuid4()
    r = send(alice, "POST", url, {"confirm_name": name, "reason": "done"}, key=key, if_match=etag(alice, cid))
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["community"]["status"] == "CLOSED" and data["community"]["closed_at"] is not None
    assert data["community"]["read_only_until"] > data["community"]["closed_at"]  # PRV-CC2
    assert (data["voided_markets"], data["voided_challenges"]) == (0, 0) and r.headers["ETag"] == '"v2"'
    replay = send(alice, "POST", url, {"confirm_name": name, "reason": "done"}, key=key, if_match='"v1"')
    assert replay.status_code == 200 and replay.content == r.content  # the stored answer (ID-4)
    # after the closure: no creation path works (D60), invitations are revoked (PRV-CC1), members still read
    problem(alice.post(f"/api/v1/communities/{cid}/markets", market_body(w, cid)), 409, "COMMUNITY_CLOSED")
    problem(alice.post(f"/api/v1/communities/{cid}/invitations", {}), 409, "COMMUNITY_CLOSED")
    outsider = w.member("Erin")
    assert problem(outsider.post(f"/api/v1/invitations/{code}/join", {"house_rules_version": 1}), 410,
                   "INVITATION_UNAVAILABLE")["params"]["reason"] == "COMMUNITY_CLOSED"  # fmt: skip
    assert w.scalar("SELECT count(*) FROM invitation WHERE community_id = %s AND revoked_at IS NULL", cid) == 0
    problem(send(alice, "PATCH", f"/api/v1/communities/{cid}", {"name": "Again"}, if_match='"v2"'), 409,
            "COMMUNITY_CLOSED")  # fmt: skip
    problem(send(alice, "POST", url, {"confirm_name": name}, if_match='"v2"'), 409, "COMMUNITY_CLOSED")
    assert bob.get(f"/api/v1/communities/{cid}").json()["data"]["status"] == "CLOSED"
    assert alice.post(f"/api/v1/communities/{cid}/leave").status_code == 200  # c6: closed → the owner may leave
    assert "COMMUNITY_CLOSED" in _types(w, cid) and "COMMUNITY_CLOSED" in _audit(w, cid)
    assert _verify(w, cid) == len(_types(w, cid)) - 1


def _held(w: World, fn: Any) -> tuple[threading.Event, threading.Thread, list[Any]]:
    """Run ``fn(tx)`` in a transaction on its own thread and keep it open (locks held) until the event is set."""
    release, ready, out = threading.Event(), threading.Event(), []

    def run() -> None:
        try:
            with w.tx() as tx:
                out.append(fn(tx))
                ready.set()
                release.wait(20)
        except Exception as exc:
            out.append(exc)
            ready.set()

    t = threading.Thread(target=run)
    t.start()
    assert ready.wait(20)
    return release, t, out


def _in_thread(fn: Any) -> tuple[threading.Thread, list[Any]]:
    out: list[Any] = []
    t = threading.Thread(target=lambda: out.append(fn()))
    t.start()
    return t, out


def test_closure_against_market_and_challenge_creation_in_both_orders(world: World) -> None:
    """DEC-2 (owner-required): closure takes the community row FOR UPDATE and re-checks open items; creation takes
    it FOR SHARE and refuses when closed — whichever commits first wins, the other sees its effect (never both)."""
    w = world
    alice, bob = w.member("Alice", fund=100 * YAP), w.member("Bob", fund=100 * YAP)
    ctx = _ctx(w)

    def close_tx(cid: UUID) -> Any:
        name = w.scalar("SELECT name FROM community WHERE id = %s", cid)
        return lambda tx: governance.close(tx, ctx, community_id=cid, user_id=alice.user_id, expected_version=1,
                                           confirm_name=name)  # fmt: skip

    for kind in ("market", "challenge"):
        # order 1: the closure holds the lock and commits first → the creation waits, then gets COMMUNITY_CLOSED
        cid = w.community(alice, [bob])
        release, t, out = _held(w, close_tx(cid))
        path = f"/api/v1/communities/{cid}/{kind}s"
        body = market_body(w, cid) if kind == "market" else challenge_body(w, cid, bob, a=YAP, c=YAP)
        creator, results = _in_thread(lambda p=path, b=body: alice.post(p, b))
        wait_for_lock_waiter(w.db)
        release.set()
        t.join()
        creator.join()
        assert not isinstance(out[0], Exception), out
        problem(results[0], 409, "COMMUNITY_CLOSED")
        assert w.scalar(f"SELECT count(*) FROM {kind} WHERE community_id = %s", cid) == 0
        assert w.scalar("SELECT closed_at IS NOT NULL FROM community WHERE id = %s", cid) is True

        # order 2: the creation holds the lock (FOR SHARE) and commits first → the closure waits, then is refused
        cid = w.community(alice, [bob])
        if kind == "market":
            mb = market_body(w, cid)

            def create(tx: Any, c: UUID = cid, b: dict[str, Any] = mb) -> Any:
                return markets.create(tx, w.ctx, community_id=c, user_id=alice.user_id, question=b["question"],
                                      yes_criteria=b["yes_criteria"], source=b["source"],
                                      close_at=datetime.fromisoformat(b["close_at"]),
                                      resolve_by=datetime.fromisoformat(b["resolve_by"]), ambiguity_rule="INVALID",
                                      resolver_member_id=None, reviewer_member_id=None)  # fmt: skip
        else:

            def create(tx: Any, c: UUID = cid, b: dict[str, Any] | None = None) -> Any:
                now = tx.now()
                return challenges.create(tx, w.ctx, community_id=c, user_id=alice.user_id,
                                         opponent_member_id=UUID(w.member_id(c, bob)), claim="It rains",
                                         yes_criteria="Rain", source="Weather", proposer_side="YES", a=YAP, c=YAP,
                                         accept_deadline=now + timedelta(hours=1),
                                         close_at=now + timedelta(days=1))  # fmt: skip

        release, t, out = _held(w, create)
        assert not isinstance(out[0], Exception), out
        closer, results = _in_thread(lambda c=cid: governance_close_api(w, alice, c))
        wait_for_lock_waiter(w.db)
        release.set()
        t.join()
        closer.join()
        body = problem(results[0], 409, "INVALID_STATE")
        assert body["params"] == {}
        assert w.scalar("SELECT closed_at FROM community WHERE id = %s", cid) is None
        assert w.scalar(f"SELECT count(*) FROM {kind} WHERE community_id = %s", cid) == 1


def governance_close_api(w: World, m: Member, cid: UUID) -> Any:
    name = w.scalar("SELECT name FROM community WHERE id = %s", cid)
    return send(m, "POST", f"/api/v1/communities/{cid}/closure", {"confirm_name": name}, if_match='"v1"')


def test_policy_change_against_market_creation_records_one_existing_version(world: World) -> None:
    """T-CONC-07: a policy change holding the community lock (If-Match v1) makes a concurrent market creation wait;
    the market records v2. In the other order the market records v1 and the change still commits v2."""
    w = world
    alice, bob = w.member("Alice"), w.member("Bob")
    ctx = _ctx(w)
    cid = w.community(alice, [bob])
    release, t, out = _held(w, lambda tx: governance.update(tx, ctx, community_id=cid, user_id=alice.user_id,
                                                            expected_version=1,
                                                            changes={"policy": {"min_stake": 2 * YAP}}))  # fmt: skip
    creator, results = _in_thread(lambda: bob.post(f"/api/v1/communities/{cid}/markets", market_body(w, cid)))
    wait_for_lock_waiter(w.db)
    release.set()
    t.join()
    creator.join()
    assert results[0].status_code == 201, results[0].text
    assert w.scalar("SELECT policy_version FROM market WHERE id = %s", results[0].json()["data"]["market_id"]) == 2
    # the other order: the creation holds FOR SHARE; the change (FOR UPDATE) waits and commits v3 afterwards
    b = market_body(w, cid)
    release, t, out = _held(w, lambda tx: markets.create(
        tx, w.ctx, community_id=cid, user_id=alice.user_id, question=b["question"], yes_criteria=b["yes_criteria"],
        source=b["source"], close_at=datetime.fromisoformat(b["close_at"]),
        resolve_by=datetime.fromisoformat(b["resolve_by"]), ambiguity_rule="INVALID", resolver_member_id=None,
        reviewer_member_id=None))  # fmt: skip
    assert not isinstance(out[0], Exception), out
    changer, results = _in_thread(lambda: send(alice, "PATCH", f"/api/v1/communities/{cid}",
                                               {"policy": {"min_stake": str(3 * YAP)}}, if_match='"v2"'))  # fmt: skip
    wait_for_lock_waiter(w.db)
    release.set()
    t.join()
    changer.join()
    assert results[0].status_code == 200 and results[0].json()["data"]["policy"]["version"] == 3, results[0].text
    assert w.scalar("SELECT policy_version FROM market WHERE id = %s", out[0][0].id) == 2
    assert w.scalar("SELECT version FROM community WHERE id = %s", cid) == 3


def test_ownership_transfer_races_leave_remove_and_role_change_of_the_target(world: World) -> None:
    """T-CONC-39: whatever interleaving, exactly one active owner and no orphaned community."""
    w = world
    for race in ("leave", "remove", "demote"):
        alice, bob, carol = w.member("Alice"), w.member("Bob"), w.member("Carol")
        cid = w.community(alice, [bob, carol])
        assert _role(w, alice, cid, bob, "ADMIN").status_code == 200
        v = etag(alice, cid)
        transfer = w.second_client(alice)
        barrier = threading.Barrier(2)
        results: dict[str, Any] = {}

        def go_transfer(  # noqa: PLR0917 - loop variables bound as defaults
            c: UUID = cid,
            m: Member = transfer,
            tag: str = v,
            barrier: Any = barrier,
            results: dict[str, Any] = results,
            bob: Member = bob,
        ) -> None:
            barrier.wait()
            results["transfer"] = send(m, "POST", f"/api/v1/communities/{c}/ownership-transfer",
                                       {"new_owner_member_id": w.member_id(c, bob)}, if_match=tag)  # fmt: skip

        def go_other(  # noqa: PLR0917 - loop variables bound as defaults
            c: UUID = cid,
            r: str = race,
            tag: str = v,
            barrier: Any = barrier,
            results: dict[str, Any] = results,
            bob: Member = bob,
            alice: Member = alice,
        ) -> None:
            barrier.wait()
            if r == "leave":
                results["other"] = bob.post(f"/api/v1/communities/{c}/leave")
            elif r == "remove":
                results["other"] = send(alice, "POST", f"/api/v1/communities/{c}/members/{w.member_id(c, bob)}/removal",
                                        {"reason": "x"}, if_match=tag)  # fmt: skip
            else:
                results["other"] = send(alice, "PUT", f"/api/v1/communities/{c}/members/{w.member_id(c, bob)}/role",
                                        {"role": "MEMBER"}, if_match=tag)  # fmt: skip

        threads = [threading.Thread(target=go_transfer), threading.Thread(target=go_other)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        owners = w.rows("SELECT user_id FROM membership WHERE community_id = %s AND role = 'OWNER' AND status = 'ACTIVE'",
                        cid)  # fmt: skip
        assert len(owners) == 1, (race, owners)
        statuses = sorted([results["transfer"].status_code, results["other"].status_code])
        if results["transfer"].status_code == 200:
            assert owners[0][0] == bob.user_id
            # the other action ran second: Bob is now the owner (leave refused), Alice no longer may (403) or the
            # version moved on (412)
            assert results["other"].status_code in (403, 409, 412), (race, results["other"].text)
        else:
            assert owners[0][0] == alice.user_id
            assert results["transfer"].status_code in (409, 412), (race, results["transfer"].text)
            assert results["other"].status_code == 200
        assert statuses.count(200) == 1


# --- staff community actions (SEC-ST5; rows 6 and 9) ---------------------------------------------------------------


def _staff(w: World, role: str) -> Member:
    with w.tx() as tx:
        uid = f.create_staff(tx, role=role)
    client = TestClient(w.app, raise_server_exceptions=False)
    return Member(role, uid, client, login(client, w.pool, uid))


def test_staff_remove_member_and_revoke_invitation(world: World) -> None:
    w = world
    alice, bob, carol = w.member("Alice"), w.member("Bob"), w.member("Carol")
    cid = w.community(alice, [bob, carol])
    operator, moderator = _staff(w, "OPERATOR"), _staff(w, "MODERATOR")
    code = alice.post(f"/api/v1/communities/{cid}/invitations", {"max_uses": 2}).json()["data"]["code"]
    iid = w.scalar("SELECT id FROM invitation WHERE community_id = %s", cid)
    removal = f"/api/v1/staff/communities/{cid}/members/{w.member_id(cid, bob)}/removal"
    revoke = f"/api/v1/staff/communities/{cid}/invitations/{iid}/revocation"
    # members never reach staff routes; the moderator may remove (row 9) but not revoke (row 6)
    problem(alice.post(removal, {"reason": "x"}), 404, "NOT_FOUND")
    problem(send(moderator, "POST", revoke, {"reason": "spam invitation"}), 404, "NOT_FOUND")
    problem(send(operator, "POST", f"/api/v1/staff/communities/{cid}/members/{uuid4()}/removal", {"reason": "x"}),
            404, "NOT_FOUND")  # fmt: skip
    problem(send(operator, "POST", removal, {}), 400, "VALIDATION_FAILED")  # the reason is mandatory
    owner_removal = f"/api/v1/staff/communities/{cid}/members/{w.member_id(cid, alice)}/removal"
    problem(send(moderator, "POST", owner_removal, {"reason": "x"}), 409, "INVALID_STATE")
    report = uuid4()
    r = send(moderator, "POST", removal, {"reason": "harassment in comments", "report_id": str(report)})
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["action"] == "REMOVED" and data["target"] == {"type": "USER", "id": str(bob.user_id)}
    entry = [it for it in log.items(w.pool.connection().__enter__(), cid, limit=100)
             if it["entry"]["type"] == "MODERATION_ACTION"]  # fmt: skip
    assert data["log_index"] == int(entry[0]["entry"]["index"])
    assert entry[0]["payload"] == {"case_id": str(report), "target_type": "MEMBER", "target_id": w.cmid(cid, bob),
                                   "action": "REMOVE", "reason_code": "STAFF_REMOVAL"}  # fmt: skip
    row = w.rows("SELECT actor_kind, reason, case_id FROM audit_event WHERE action = 'STAFF_MEMBER_REMOVED'")
    assert row == [("STAFF", "harassment in comments", str(report))]
    problem(bob.get(f"/api/v1/communities/{cid}"), 404, "NOT_FOUND")
    problem(send(moderator, "POST", removal, {"reason": "again"}), 409, "INVALID_STATE")
    # staff step-up: older than 5 minutes → refused (SEC-ST3)
    w.advance_clock(6 * 60)
    problem(send(operator, "POST", revoke, {"reason": "spam invitation"}), 403, "STEP_UP_REQUIRED")
    operator = _staff(w, "OPERATOR")
    problem(send(operator, "POST", revoke), 400, "VALIDATION_FAILED")  # SEC-ST5: the staff reason is mandatory
    problem(send(operator, "POST", revoke, {}), 400, "VALIDATION_FAILED")
    problem(send(operator, "POST", revoke, {"reason": ""}), 400, "VALIDATION_FAILED")
    revoked = {"reason": "spam invitation", "case_id": "SUP-3"}
    problem(send(operator, "POST", revoke, revoked, key=False), 400, "IDEMPOTENCY_KEY_REQUIRED")  # a POST (api §5.1)
    # the former DELETE form is not mounted: no alias around the reason and the key
    gone = send(operator, "DELETE", f"/api/v1/staff/communities/{cid}/invitations/{iid}", revoked)
    assert gone.status_code in (404, 405), gone.text
    key = uuid4()
    first = send(operator, "POST", revoke, revoked, key=key)
    assert first.status_code == 204 and not first.content
    replay = send(operator, "POST", revoke, revoked, key=key)
    assert replay.status_code == 204 and replay.headers["Idempotent-Replayed"] == "true"
    assert send(operator, "POST", revoke, revoked).status_code == 204  # already revoked: nothing more is written
    rows = w.rows("SELECT reason, case_id, details FROM audit_event WHERE action = 'STAFF_INVITATION_REVOKED'")
    assert [(r[0], r[1]) for r in rows] == [("spam invitation", "SUP-3")]
    # the community log names the action as staff moderation (MODERATION_ACTION, target INVITATION), not a member's
    # INVITATION_REVOKED, and carries no staff identity; the audit event links to the entry
    with w.pool.connection() as conn:
        items = log.items(conn, cid, limit=100)
    staff_entry = [it for it in items if it["entry"]["type"] == "MODERATION_ACTION"
                   and it["payload"]["target_type"] == "INVITATION"]  # fmt: skip
    assert len(staff_entry) == 1
    payload = staff_entry[0]["payload"]
    assert payload == {"case_id": rows[0][2]["log_case_id"], "target_type": "INVITATION", "target_id": str(iid),
                       "action": "REMOVE", "reason_code": "STAFF_REVOCATION"}  # fmt: skip
    assert rows[0][2]["log_index"] == staff_entry[0]["entry"]["index"]
    assert not [it for it in items if it["entry"]["type"] == "INVITATION_REVOKED"]
    staff_cmid = ids.cmid(w.settings.member_id_key, cid, operator.user_id)
    served = alice.get(f"/api/v1/communities/{cid}/log/entries", limit=100)  # what a member reads (listLogEntries)
    assert served.status_code == 200, served.text
    for text in (json.dumps(items), served.text):
        assert '"target_type":"INVITATION"' in text.replace(" ", "")
        for secret in (str(operator.user_id), staff_cmid, "spam invitation", "SUP-3"):
            assert secret not in text, secret
    erin = w.member("Erin")
    assert problem(erin.post(f"/api/v1/invitations/{code}/join", {"house_rules_version": 1}), 410,
                   "INVITATION_UNAVAILABLE")["params"]["reason"] == "REVOKED"  # fmt: skip
    assert _verify(w, cid) == len(_types(w, cid)) - 1


# --- signed heads: listSignedHeads and the daily job (J4, J5) ------------------------------------------------------


def test_list_signed_heads_newest_first_with_cursors_members_only(world: World) -> None:
    w = world
    alice, bob, mallory = w.member("Alice"), w.member("Bob"), w.member("Mallory")
    cid = w.community(alice, [bob])
    for _ in range(3):
        alice.post(f"/api/v1/communities/{cid}/invitations", {})
    url = f"/api/v1/communities/{cid}/log/heads"
    first = bob.get(url, limit=2)
    assert first.status_code == 200, first.text
    page = first.json()
    assert [h["index"] for h in page["data"]] == [5, 4] and page["next_cursor"]
    rest = bob.get(url, limit=10, cursor=page["next_cursor"]).json()
    assert [h["index"] for h in rest["data"]] == [3, 2, 1, 0] and rest["next_cursor"] is None
    for head in page["data"] + rest["data"]:
        assert w.signer.verify({"record": head["record"], "key_id": head["key_id"], "signature": head["signature"]})
        assert head["record"]["index"] == str(head["index"]) and head["record"]["entry_hash"] == head["entry_hash"]
    latest = bob.get(f"/api/v1/communities/{cid}/log/heads/latest").json()["data"]
    assert latest == page["data"][0]
    hidden = problem(mallory.get(url), 404, "NOT_FOUND")
    missing = problem(mallory.get(f"/api/v1/communities/{uuid4()}/log/heads"), 404, "NOT_FOUND")
    assert {k: v for k, v in hidden.items() if k not in ("request_id", "server_time", "instance")} == {
        k: v for k, v in missing.items() if k not in ("request_id", "server_time", "instance")}  # fmt: skip
    problem(mallory.get(url, cursor=page["next_cursor"]), 404, "NOT_FOUND")  # membership before the cursor
    problem(bob.get(url, cursor="AAAA"), 400, "INVALID_CURSOR")


def test_heads_job_finds_and_fills_gaps_and_alerts_on_invalid_heads(world: World, caplog: Any) -> None:
    w = world
    alice, bob = w.member("Alice"), w.member("Bob")
    cid = w.community(alice, [bob])
    other = w.community(bob, [alice])
    assert alice.post(f"/api/v1/communities/{cid}/invitations", {}).status_code == 201
    healthy = heads_job.run(w.pool, w.signer)
    assert healthy.ok and healthy.communities == 2 and healthy.entries == 7 and healthy.signed == []
    # a lost head (a restore, a manual intervention): only the owner role can delete a fact row
    good = w.scalar("SELECT signature FROM signed_head WHERE community_id = %s AND idx = 0", other)
    w.owner.execute("ALTER TABLE yapbet.signed_head DISABLE TRIGGER USER")
    w.owner.execute("DELETE FROM yapbet.signed_head WHERE community_id = %s AND idx = 1", (cid,))
    w.owner.execute("UPDATE yapbet.signed_head SET signature = %s WHERE community_id = %s AND idx = 0",
                    (bytes(64), other))  # fmt: skip
    w.owner.execute("ALTER TABLE yapbet.signed_head ENABLE TRIGGER USER")
    with caplog.at_level(logging.ERROR, logger="yapbet.evidence.heads_job"):
        found = heads_job.run(w.pool, w.signer)  # without the CR-B1 filler: report and alert only
    assert found.missing == [(cid, 1)] and found.invalid == [(other, 0)] and found.signed == []
    events = [r.__dict__.get("event") for r in caplog.records]
    assert "signed_heads.gap" in events and "signed_heads.invalid" in events
    filled = heads_job.run(w.pool, w.signer, sign_missing=log.sign_missing_head)
    assert filled.signed == [(cid, 1)]
    again = heads_job.run(w.pool, w.signer, sign_missing=log.sign_missing_head)
    assert again.missing == [] and again.signed == [] and again.invalid == [(other, 0)]  # never "repaired"
    heads = alice.get(f"/api/v1/communities/{cid}/log/heads").json()["data"]
    assert [h["index"] for h in heads] == [3, 2, 1, 0]
    assert all(w.signer.verify({k: h[k] for k in ("record", "key_id", "signature")}) for h in heads)
    assert _verify(w, cid) == 3
    w.owner.execute("ALTER TABLE yapbet.signed_head DISABLE TRIGGER USER")  # undo the tampering for the teardown
    w.owner.execute("UPDATE yapbet.signed_head SET signature = %s WHERE community_id = %s AND idx = 0", (good, other))
    w.owner.execute("ALTER TABLE yapbet.signed_head ENABLE TRIGGER USER")


def test_update_role_and_removal_are_hidden_from_non_members(world: World) -> None:
    w = world
    alice, bob, mallory = w.member("Alice"), w.member("Bob"), w.member("Mallory")
    cid = w.community(alice, [bob])
    unknown = uuid4()
    for method, path, body in (
        ("PATCH", "/api/v1/communities/{}", {"name": "x"}),
        ("POST", "/api/v1/communities/{}/closure", {"confirm_name": "x"}),
        ("POST", "/api/v1/communities/{}/ownership-transfer", {"new_owner_member_id": str(uuid4())}),
        ("POST", "/api/v1/communities/{}/leave", None),
        ("PUT", "/api/v1/communities/{}/members/" + w.member_id(cid, bob) + "/role", {"role": "ADMIN"}),
        ("POST", "/api/v1/communities/{}/members/" + w.member_id(cid, bob) + "/removal", {"reason": "x"}),
        ("GET", "/api/v1/communities/{}/invitations", None),
    ):
        hidden = problem(send(mallory, method, path.format(cid), body), 404, "NOT_FOUND")
        missing = problem(send(mallory, method, path.format(unknown), body), 404, "NOT_FOUND")
        assert {k: v for k, v in hidden.items() if k not in ("request_id", "server_time", "instance")} == {
            k: v for k, v in missing.items() if k not in ("request_id", "server_time", "instance")}  # fmt: skip
    assert service.find_member(w.pool.connection().__enter__(), w.settings.member_id_key, cid,
                               UUID(w.member_id(cid, bob))) is not None  # fmt: skip
