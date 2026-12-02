"""Concurrency, retries, rollback and lock order of the ledger services on PostgreSQL 18.

* T-CONC-11 exactly as specified: A holds the member's account lock, B holds another item's lock and blocks on the
  same account; A commits; B fails ``INSUFFICIENT_BALANCE`` after the lock — and with the application check
  bypassed, on ``CHECK (balance >= 0)`` (23514). Plus free-running races for the last yip.
* Grants under parallel claims: the daily cap, the per-inviter cap and the budget hold exactly; one grant per user.
* Idempotent retries (sequential and concurrent), rollback of a failed transaction, and the lock levels each service
  records (one ``LEDGER_ACCOUNTS`` acquisition per transaction, audit after it).
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any
from uuid import UUID, uuid4, uuid7

import pytest

from tests.ledger import fixtures as fx
from tests.ledger.conftest import World
from tests.support import factories as f
from yapbet.db.errors import translate_db_errors
from yapbet.db.tx import LockLevel, LockOrderViolation
from yapbet.errors import InsufficientBalance
from yapbet.ledger import boundary, corrections, escrow, grants, operator
from yapbet.ledger.contracts import AccountKind, GrantRefusalReason, GrantStatus, PostingKind
from yapbet.ledger.posting import Entry, post

pytestmark = pytest.mark.db


def run_parallel(n: int, work: Callable[[int], Any]) -> list[Any]:
    """Run ``work(i)`` in ``n`` threads released together; results (or the exception) by index."""
    barrier = threading.Barrier(n)
    results: list[Any] = [None] * n

    def body(i: int) -> None:
        barrier.wait()
        try:
            results[i] = work(i)
        except Exception as exc:
            results[i] = exc

    threads = [threading.Thread(target=body, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    return results


def funded_member(w: World, amount: int) -> tuple[UUID, UUID]:
    with w.tx() as tx:
        uid = f.create_user(tx)
        f.credit_member_deposit(tx, w.owner, w.reserve, uid, amount)
        acc = tx.execute("SELECT id FROM ledger_account WHERE kind = 'MEMBER' AND user_id = %s", (uid,)).fetchone()[0]
    return uid, acc


def market_in_new_community(w: World, *members: UUID) -> tuple[UUID, UUID]:
    with w.tx() as tx:
        creator = f.create_user(tx)
        cid = fx.community(tx, creator)
        for m in members:
            fx.join(tx, cid, m)
        mid = fx.market(tx, cid, creator)
    return cid, mid


def waiting_on_a_lock(w: World) -> int:
    with w.db.admin() as conn:
        row = conn.execute(
            "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'"
        ).fetchone()
    return int(row[0])


@pytest.mark.parametrize("bypass_check", [False, True], ids=["service-check", "database-backstop"])
def test_t_conc_11_cross_community_double_spend(world: World, bypass_check: bool) -> None:
    u1, u1_acc = funded_member(world, 100_000)
    cid_a, m1 = market_in_new_community(world, u1)
    cid_b, m2 = market_in_new_community(world, u1)
    a_locked, release = threading.Event(), threading.Event()
    outcome: dict[str, Any] = {}

    def a() -> None:
        with world.tx() as tx:
            tx.lock(LockLevel.ITEM, "SELECT 1 FROM market WHERE id = %s FOR UPDATE", (m1,), key=str(m1))
            pid, _ = fx.prediction(tx, m1, cid_a, u1, "YES", 100_000)
            escrow.stake(tx, market_id=m1, community_id=cid_a, user_id=u1, prediction_id=pid, amount=100_000)
            a_locked.set()  # paused after the account lock (still holding it)
            assert release.wait(30)
        outcome["a"] = "committed"

    def b() -> None:
        assert a_locked.wait(30)
        try:
            with translate_db_errors(), world.tx() as tx:
                tx.lock(LockLevel.ITEM, "SELECT 1 FROM market WHERE id = %s FOR UPDATE", (m2,), key=str(m2))
                pid, _ = fx.prediction(tx, m2, cid_b, u1, "YES", 100_000)
                if bypass_check:  # test-only: the application check disabled, the database decides
                    escrow_acc = tx.execute("SELECT id FROM ledger_account WHERE market_id = %s", (m2,)).fetchone()[0]
                    post(tx, PostingKind.STAKE, f"stake:{pid}", [Entry(u1_acc, -100_000), Entry(escrow_acc, 100_000)],
                         community_id=cid_b, market_id=m2, prediction_id=pid, user_id=u1)  # fmt: skip
                else:
                    escrow.stake(tx, market_id=m2, community_id=cid_b, user_id=u1, prediction_id=pid, amount=100_000)
            outcome["b"] = "committed"
        except Exception as exc:
            outcome["b"] = exc

    ta, tb = threading.Thread(target=a), threading.Thread(target=b)
    ta.start()
    tb.start()
    deadline = time.monotonic() + 10
    while waiting_on_a_lock(world) == 0:  # B holds M2 and waits for u1's account
        assert time.monotonic() < deadline, "B never blocked on the account lock"
        time.sleep(0.02)
    release.set()
    ta.join(30)
    tb.join(30)
    assert outcome["a"] == "committed"
    assert isinstance(outcome["b"], InsufficientBalance), outcome["b"]
    if bypass_check:
        cause = outcome["b"].__cause__
        assert cause is not None and cause.sqlstate == "23514"  # type: ignore[attr-defined]
    assert world.balance(u1_acc) == 0
    assert world.scalar("SELECT count(*) FROM prediction WHERE market_id = %s", (m2,)) == 0  # B rolled back whole


def test_racing_for_the_last_yip(world: World) -> None:
    """Free-running races: 2k stakes of 10 000 yip against 10 000·k yip available; exactly k win, never negative."""
    for k in (1, 3):
        uid, acc = funded_member(world, 10_000 * k)
        markets = [market_in_new_community(world, uid) for _ in range(2 * k)]

        def stake(i: int, uid: UUID = uid, markets: list[tuple[UUID, UUID]] = markets) -> str:
            cid, mid = markets[i]
            with translate_db_errors(), world.tx() as tx:
                pid, _ = fx.prediction(tx, mid, cid, uid, "NO", 10_000)
                escrow.stake(tx, market_id=mid, community_id=cid, user_id=uid, prediction_id=pid, amount=10_000)
            return "ok"

        results = run_parallel(2 * k, stake)
        assert results.count("ok") == k, results
        assert all(isinstance(r, InsufficientBalance) for r in results if r != "ok")
        assert world.balance(acc) == 0


def _grant_setup(w: World, *, budget: int, daily_cap: int = 20, per_inviter_cap: int = 20) -> None:
    tid = w.chain.inbound("faucet", "hot", budget)
    with w.tx() as tx:
        boundary.post_deposit_funding(tx, fx.deposit(tx, tid, purpose="GRANT_BUDGET", status="CREDITED"))
        grants.publish_grant_policy(tx, created_by_user_id=w.operator, daily_cap=daily_cap,
                                    per_inviter_cap=per_inviter_cap)  # fmt: skip
    w.db.set_clock_offset(fx.noon_utc_offset())


def _users(w: World, n: int) -> list[UUID]:
    with w.tx() as tx:
        return [f.create_user(tx) for _ in range(n)]


def _claim(w: World, user: UUID, inviter: UUID) -> grants.GrantOutcome:
    with translate_db_errors(), w.tx() as tx:
        return grants.claim_welcome_grant(tx, user_id=user, invitation_id=uuid4(), inviter_user_id=inviter)


def test_parallel_grants_respect_the_daily_cap(world: World) -> None:
    _grant_setup(world, budget=10_000_000_000)
    inviters, invitees = _users(world, 3), _users(world, 30)
    results = run_parallel(30, lambda i: _claim(world, invitees[i], inviters[i % 3]))
    statuses = [r.status for r in results]
    assert statuses.count(GrantStatus.CREDITED) == 20, results
    assert {r.refusal_reason for r in results if r.status is GrantStatus.REFUSED} == {GrantRefusalReason.DAILY_CAP}
    assert world.balance(world.accounts[AccountKind.GRANT_BUDGET]) == 10_000_000_000 - 20 * 100_000_000


def test_parallel_grants_respect_the_inviter_cap(world: World) -> None:
    _grant_setup(world, budget=10_000_000_000, daily_cap=100)
    (inviter,), invitees = _users(world, 1), _users(world, 25)
    results = run_parallel(25, lambda i: _claim(world, invitees[i], inviter))
    assert [r.status for r in results].count(GrantStatus.CREDITED) == 20
    assert {r.refusal_reason for r in results if r.status is GrantStatus.REFUSED} == {GrantRefusalReason.INVITER_CAP}


def test_parallel_grants_never_overdraw_the_budget(world: World) -> None:
    _grant_setup(world, budget=500_000_000)  # five grants
    inviters, invitees = _users(world, 2), _users(world, 12)
    results = run_parallel(12, lambda i: _claim(world, invitees[i], inviters[i % 2]))
    assert [r.status for r in results].count(GrantStatus.CREDITED) == 5
    assert {r.refusal_reason for r in results if r.status is GrantStatus.REFUSED} == {
        GrantRefusalReason.BUDGET_EXHAUSTED
    }
    assert world.balance(world.accounts[AccountKind.GRANT_BUDGET]) == 0
    # budget topped up on chain: the temporary refusals are credited on a later claim
    _grant_setup(world, budget=700_000_000)
    later = [
        _claim(world, invitees[i], inviters[i % 2]) for i, r in enumerate(results) if r.status is GrantStatus.REFUSED
    ]
    assert all(r.status is GrantStatus.CREDITED for r in later)


def test_parallel_claims_of_one_user_credit_once(world: World) -> None:
    _grant_setup(world, budget=1_000_000_000)
    inviter, user = _users(world, 2)
    results = run_parallel(8, lambda _i: _claim(world, user, inviter))
    assert len({r.grant_id for r in results}) == 1 and all(r.status is GrantStatus.CREDITED for r in results)
    assert sum(r.changed for r in results) == 1
    assert world.scalar("SELECT count(*) FROM posting WHERE kind = 'GRANT'") == 1


def test_concurrent_retries_of_one_correction_post_once(world: World) -> None:
    tid = world.chain.inbound("faucet", "hot", 1_000_000)
    with world.tx() as tx:
        boundary.post_deposit_funding(tx, fx.deposit(tx, tid, purpose="OPERATOR_EQUITY", status="CREDITED"))
        bob = f.create_user(tx)
    cid = uuid7()

    def retry(_i: int) -> bool:
        with translate_db_errors(), world.tx() as tx:
            return corrections.create_correction(
                tx, user_id=bob, amount=100_000, reason="a proven bug underpaid this member", incident_ref="INC-1",
                created_by_user_id=world.operator, correction_id=cid,
            ).created  # fmt: skip

    results = run_parallel(6, retry)
    assert results.count(True) == 1 and results.count(False) == 5, results
    assert world.scalar("SELECT count(*) FROM posting WHERE kind = 'CORRECTION'") == 1
    assert world.balance(world.accounts[AccountKind.OPERATOR_EQUITY]) == 900_000


def test_a_failed_transaction_leaves_nothing(world: World) -> None:
    tid = world.chain.inbound("faucet", "hot", 1_000_000)
    with world.tx() as tx:
        boundary.post_deposit_funding(tx, fx.deposit(tx, tid, purpose="OPERATOR_EQUITY", status="CREDITED"))
        bob = f.create_user(tx)
    before = (world.scalar("SELECT count(*) FROM posting"), world.balance(world.accounts[AccountKind.OPERATOR_EQUITY]))

    class BoomError(Exception):
        pass

    with pytest.raises(BoomError), world.tx() as tx:
        corrections.create_correction(tx, user_id=bob, amount=1_000, reason="a proven bug underpaid this member",
                                      incident_ref="INC-2", created_by_user_id=world.operator)  # fmt: skip
        raise BoomError
    assert (
        world.scalar("SELECT count(*) FROM posting"),
        world.balance(world.accounts[AccountKind.OPERATOR_EQUITY]),
    ) == before
    assert world.scalar("SELECT count(*) FROM correction") == 0
    assert world.scalar("SELECT count(*) FROM audit_event") == 0


def test_lock_levels_recorded_by_the_services(world: World) -> None:
    tid = world.chain.inbound("faucet", "hot", 5_000_000)
    with world.tx() as tx:
        d1 = fx.deposit(tx, tid, purpose="OPERATOR_EQUITY", status="CREDITED")
        boundary.post_deposit_funding(tx, d1)
        assert [lvl for lvl, _ in tx.locks.acquired] == [LockLevel.LEDGER_ACCOUNTS]
    with world.tx() as tx:  # ledger locks, then the audit chain (state machines §8.1 step 5a)
        operator.operator_transfer(tx, source=AccountKind.OPERATOR_EQUITY, target=AccountKind.OPERATOR_FEES,
                                   amount=1_000, actor_user_id=world.operator, reason="a reason long enough here")  # fmt: skip
        assert [lvl for lvl, _ in tx.locks.acquired] == [LockLevel.LEDGER_ACCOUNTS, LockLevel.AUDIT_CHAIN]
    proposer, _ = funded_member(world, 1_000_000)
    opponent, _ = funded_member(world, 1_000_000)
    cid, _ = market_in_new_community(world, proposer, opponent)
    with world.tx() as tx:
        chid = fx.challenge(tx, cid, proposer, opponent, a=1_000_000, c=600_000)
    with world.tx() as tx:
        escrow.challenge_lock(tx, challenge_id=chid, community_id=cid, proposer_id=proposer, a=1_000_000)
    with world.tx() as tx:  # accept + release: two postings, one LEDGER_ACCOUNTS acquisition over the union
        tx.lock(LockLevel.ITEM, "SELECT 1 FROM challenge WHERE id = %s FOR UPDATE", (chid,), key=str(chid))
        tx.execute("UPDATE challenge SET status = 'ACCEPTED', f = 250000, a_matched = 416666, accepted_at = now() WHERE id = %s",
                   (chid,))  # fmt: skip
        escrow.challenge_accept(tx, challenge_id=chid, community_id=cid, opponent_id=opponent, proposer_id=proposer,
                                f=250_000, release=583_334)  # fmt: skip
        assert [lvl for lvl, _ in tx.locks.acquired] == [LockLevel.ITEM, LockLevel.LEDGER_ACCOUNTS]
    with pytest.raises(LockOrderViolation), world.tx() as tx:  # a ledger lock after the audit chain
        tx.lock(LockLevel.AUDIT_CHAIN, "SELECT pg_advisory_xact_lock(1)")
        boundary.post_deposit_funding(tx, d1)
    tid2, tid3 = world.chain.inbound("faucet", "hot", 1_000), world.chain.inbound("faucet", "hot", 1_000)
    with world.tx() as tx:
        d2 = fx.deposit(tx, tid2, purpose="OPERATOR_FEES", status="CREDITED")
        boundary.post_deposit_funding(tx, d2)
    with world.tx() as tx:
        boundary.post_deposit_funding(tx, fx.deposit(tx, tid3, purpose="GRANT_BUDGET", status="CREDITED"))
    with pytest.raises(LockOrderViolation), world.tx() as tx:  # a second LEDGER_ACCOUNTS call with a new account
        boundary.post_deposit_funding(tx, d2)  # re-reads (chain_reserve, operator_fees)
        operator.operator_transfer(tx, source=AccountKind.OPERATOR_EQUITY, target=AccountKind.GRANT_BUDGET,
                                   amount=1, actor_user_id=world.operator, reason="a reason long enough here")  # fmt: skip
