"""Stream A (M1.6) races on PostgreSQL 18 (D69, D67, §7.1 item 4): consent vs draft change vs decline/withdrawal vs
expiry, approval vs approval and vs request expiry, parallel held submissions against the 3-pending limit, duplicate
creation requests. Every race holds the first actor's transaction open and proves the second one waits on a lock
(``pg_stat_activity``, ``wait_for_lock_waiter``) before releasing — both orders where the order matters."""

from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

import pytest

from tests.communities.b_support import wait_for_lock_waiter
from tests.markets.a_support import (
    Staff,
    consent,
    decide,
    draft_hash,
    held,
    hold_open,
    in_thread,
    problem,
    setup,
    subject_market,
)
from tests.markets.world import World, market_body
from yapbet.errors import InvalidState
from yapbet.markets import core, declarations, lifecycle, review_requests

pytestmark = pytest.mark.db


def _revise(w: World, mid: str, user: UUID) -> Any:
    return lambda tx: lifecycle.revise_draft(tx, w.ctx, market_id=UUID(mid), user_id=user,
                                             question="Will the release ship by Monday?", yes_criteria="Tagged",
                                             source="Git")  # fmt: skip


def test_consent_vs_draft_change_in_both_orders(world: World) -> None:
    w = world
    (alice, bob, carol, _dave), cid = setup(w)
    # order 1: the draft change holds the market lock and commits first → the consent (old hash) is DRAFT_CHANGED
    mid = subject_market(w, cid, alice, bob)["market_id"]
    seen = draft_hash(w, mid)
    release, t, out = hold_open(w, _revise(w, mid, alice.user_id))
    assert not isinstance(out[0], Exception), out
    th, res = in_thread(lambda: consent(bob, mid, seen))
    wait_for_lock_waiter(w.db)
    release.set()
    t.join()
    th.join()
    problem(res[0], 409, "INVALID_STATE", "DRAFT_CHANGED")
    assert w.scalar("SELECT status FROM market WHERE id = %s", UUID(mid)) == "PENDING_CONSENT"
    # order 2: the consent holds the lock and commits first → the draft change is refused (no draft after a decision)
    mid = subject_market(w, cid, alice, carol)["market_id"]
    h = bytes.fromhex(draft_hash(w, mid))
    release, t, out = hold_open(w, lambda tx: lifecycle.consent(tx, w.ctx, market_id=UUID(mid), user_id=carol.user_id,
                                                                 draft_hash=h))  # fmt: skip
    assert not isinstance(out[0], Exception), out
    th, res = in_thread(lambda: _run(w, _revise(w, mid, alice.user_id)))
    wait_for_lock_waiter(w.db)
    release.set()
    t.join()
    th.join()
    assert isinstance(res[0], InvalidState) and res[0].params == {"reason": "ALREADY_DECIDED"}
    assert w.scalar("SELECT status FROM market WHERE id = %s", UUID(mid)) == "OPEN"
    assert w.scalar("SELECT count(*) FROM market_draft WHERE market_id = %s", UUID(mid)) == 1


def _run(w: World, fn: Any) -> Any:
    with w.tx() as tx:
        return fn(tx)


def test_consent_vs_expiry_in_both_orders(world: World) -> None:
    w = world
    (alice, bob, carol, _dave), cid = setup(w)
    first = subject_market(w, cid, alice, bob)["market_id"]
    second = subject_market(w, cid, alice, carol)["market_id"]
    deadline = w.scalar("SELECT consent_deadline FROM market WHERE id = %s", UUID(first))
    # order 1, just before the deadline: the consent holds the lock; the worker's advance waits and finds it OPEN
    w.advance_clock((deadline - w.now()).total_seconds() - 5)
    h = bytes.fromhex(draft_hash(w, first))
    release, t, out = hold_open(w, lambda tx: lifecycle.consent(tx, w.ctx, market_id=UUID(first), user_id=bob.user_id,
                                                                 draft_hash=h))  # fmt: skip
    assert not isinstance(out[0], Exception), out
    th, res = in_thread(lambda: _run(w, lambda tx: core.advance_by_id(tx, w.ctx, UUID(first), frozen=core.Frozen.SKIP)))
    wait_for_lock_waiter(w.db)
    release.set()
    t.join()
    th.join()
    assert res[0].status == "OPEN"
    # order 2, at the deadline: the expiry holds the lock; the consent waits, then CONSENT_EXPIRED (no opening after
    # expiry; the 0009 guard would refuse it too)
    w.advance_clock(10)
    release, t, out = hold_open(w, lambda tx: core.advance_by_id(tx, w.ctx, UUID(second), frozen=core.Frozen.SKIP))
    assert out[0].status == "REJECTED", out
    th, res = in_thread(lambda: consent(carol, second, draft_hash(w, second)))
    wait_for_lock_waiter(w.db)
    release.set()
    t.join()
    th.join()
    problem(res[0], 409, "INVALID_STATE", "CONSENT_EXPIRED")
    assert w.rows("SELECT status, opened_at FROM market WHERE id = %s", UUID(second)) == [("REJECTED", None)]


def _consenting(w: World, mid: str, user: UUID, h: bytes) -> Any:
    return lambda tx: lifecycle.consent(tx, w.ctx, market_id=UUID(mid), user_id=user, draft_hash=h)


def _posting(m: Any, path: str) -> Any:
    return lambda: m.post(path)


def test_consent_vs_decline_and_withdrawal_exactly_one_wins(world: World) -> None:
    w = world
    (alice, bob, carol, _dave), cid = setup(w)
    for subject, loser in ((bob, "consent-decline"), (carol, "withdrawal")):
        mid = subject_market(w, cid, alice, subject)["market_id"]
        h = bytes.fromhex(draft_hash(w, mid))
        release, t, _ = hold_open(w, _consenting(w, mid, subject.user_id, h))
        actor = subject if loser == "consent-decline" else alice
        th, res = in_thread(_posting(actor, f"/api/v1/markets/{mid}/{loser}"))
        wait_for_lock_waiter(w.db)
        release.set()
        t.join()
        th.join()
        problem(res[0], 409, "INVALID_STATE", "ALREADY_DECIDED")
        assert w.scalar("SELECT status FROM market WHERE id = %s", UUID(mid)) == "OPEN"


def test_two_approvals_race_one_market(world: World) -> None:
    w = world
    (alice, *_), cid = setup(w)
    rr = held(alice, w, cid)
    first, second = Staff(w), Staff(w, "MODERATOR")
    release, t, out = hold_open(w, lambda tx: review_requests.decide(
        tx, w.ctx, request_id=UUID(rr["review_request_id"]), staff_user_id=first.user_id, decision="APPROVE",
        staff_note="first", rejection_category=None, author_message=None))  # fmt: skip
    assert not isinstance(out[0], Exception), out
    th, res = in_thread(lambda: decide(second, rr["review_request_id"], "APPROVE", "second"))
    wait_for_lock_waiter(w.db)
    release.set()
    t.join()
    th.join()
    problem(res[0], 409, "INVALID_STATE", "ALREADY_DECIDED")
    assert w.scalar("SELECT count(*) FROM market WHERE community_id = %s", cid) == 1
    assert w.rows("SELECT reason FROM audit_event WHERE action = 'STAFF_REVIEW_REQUEST_APPROVED' AND target_id = %s",
                  UUID(rr["review_request_id"])) == [("first",)]  # fmt: skip


def test_approval_vs_request_expiry_in_both_orders(world: World) -> None:
    w = world
    (alice, bob, *_), cid = setup(w)
    a = held(alice, w, cid)
    b = held(bob, w, cid)
    staff = Staff(w)
    # order 1, before the expiry: the approval holds the request lock; the expiry waits and finds it decided
    release, t, out = hold_open(w, lambda tx: review_requests.decide(
        tx, w.ctx, request_id=UUID(a["review_request_id"]), staff_user_id=staff.user_id, decision="APPROVE",
        staff_note="ok", rejection_category=None, author_message=None))  # fmt: skip
    assert not isinstance(out[0], Exception), out
    w.advance_clock(72 * 3600)  # the expiry is due once the approval's transaction is gone
    th, res = in_thread(lambda: _run(w, lambda tx: review_requests.expire_one(tx, UUID(a["review_request_id"]))))
    wait_for_lock_waiter(w.db)
    release.set()
    t.join()
    th.join()
    assert res[0] is False
    assert w.scalar("SELECT status FROM review_request WHERE id = %s", UUID(a["review_request_id"])) == "APPROVED"
    # order 2, after it: the expiry holds the lock; the approval waits, then ALREADY_DECIDED, no market
    release, t, out = hold_open(w, lambda tx: review_requests.expire_one(tx, UUID(b["review_request_id"])))
    assert out[0] is True
    staff = Staff(w)
    th, res = in_thread(lambda: decide(staff, b["review_request_id"], "APPROVE"))
    wait_for_lock_waiter(w.db)
    release.set()
    t.join()
    th.join()
    problem(res[0], 409, "INVALID_STATE", "ALREADY_DECIDED")
    assert w.scalar("SELECT count(*) FROM market WHERE created_by_user_id = %s", bob.user_id) == 0


def test_parallel_held_submissions_respect_the_three_pending_limit(world: World) -> None:
    w = world
    (alice, *_), cid = setup(w, 2)
    held(alice, w, cid)
    held(alice, w, cid)
    body = market_body(w, cid, close_in=3 * 86400, question="Will Ivan be fired this year?")
    # the first submission holds the member's rate-counter rows (taken before anything else): the second waits
    release, t, out = hold_open(w, lambda tx: _submit_held(w, tx, alice.user_id, cid, body))
    assert not isinstance(out[0], Exception), out
    th, res = in_thread(lambda: alice.post(f"/api/v1/communities/{cid}/markets", body))
    wait_for_lock_waiter(w.db)
    release.set()
    t.join()
    th.join()
    problem(res[0], 400, "VALIDATION_FAILED")
    assert w.scalar("SELECT count(*) FROM review_request WHERE status = 'PENDING' AND submitter_user_id = %s",
                    alice.user_id) == 3  # fmt: skip


def _submit_held(w: World, tx: Any, user: UUID, cid: UUID, body: dict[str, Any]) -> Any:
    from datetime import datetime  # noqa: PLC0415

    from yapbet.platform import limits  # noqa: PLC0415

    rl = w.app.state.rate_limits
    limits.consume(tx, [
        rl.limit("market_create.user_community_day", f"market_create:user_community:{user}:{cid}"),
        rl.limit("market_create.user_day", f"market_create:user:{user}"),
    ])  # fmt: skip
    inp = lifecycle.MarketInput(body["question"], body["yes_criteria"], body["source"],
                                datetime.fromisoformat(body["close_at"]), datetime.fromisoformat(body["resolve_by"]),
                                body["ambiguity_rule"], influence=declarations.Value.NO)  # fmt: skip
    out = lifecycle.submit(tx, w.ctx, community_id=cid, user_id=user, inp=inp)
    assert isinstance(out, lifecycle.Held)
    return review_requests.hold(tx, out)


def test_duplicate_creation_requests_create_one_market(world: World) -> None:
    w = world
    (alice, bob, *_), cid = setup(w)
    key = uuid4()
    body = market_body(w, cid, close_in=3 * 86400, subject_member_id=w.member_id(cid, bob))
    threads = [in_thread(lambda: alice.post(f"/api/v1/communities/{cid}/markets", body, key=key)) for _ in range(4)]
    for th, _ in threads:
        th.join()
    statuses = sorted(r[0].status_code for _, r in threads)
    assert set(statuses) <= {201, 409} and 201 in statuses, statuses
    assert w.scalar("SELECT count(*) FROM market WHERE community_id = %s", cid) == 1
    assert w.scalar("SELECT count(*) FROM market_draft d JOIN market m ON m.id = d.market_id WHERE m.community_id = %s",
                    cid) == 1  # fmt: skip
