"""Withdrawal lifecycle of the application (state machines §11.2, WD-1…WD-6, ACC-17, ACC-23; M1.2 Agent B).

Real PostgreSQL; the gateway and the watcher are stood in by the owner (``standin.py``) and bypass no trigger.
Test ids ``W-…``; vector/case ids named in the docstrings.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from tests.support import factories as f
from tests.support.testdb import TestDatabase
from tests.transfers.withdrawals.standin import CREATION_FEE, MIN_FEE, GatewayStandIn
from yapbet.errors import (
    AddressInvalid,
    FeeChanged,
    Forbidden,
    GuardRejected,
    InsufficientBalance,
    InvalidState,
    LedgerRejected,
    WithdrawalAlreadyFinal,
    WithdrawalBelowFee,
    WithdrawalLimitExceeded,
    WithdrawalsPaused,
)
from yapbet.ledger.contracts import AccountKind, CancelReason, ReviewDecision, TransferPurpose
from yapbet.ledger.posting import ensure_singleton_accounts, find_account
from yapbet.transfers import obligations
from yapbet.transfers.withdrawals import service, worker

pytestmark = pytest.mark.db
YAP = 1_000_000


@dataclass
class W:
    db: TestDatabase
    pool: ConnectionPool
    reserve: f.Reserve
    owner: Any
    gw: GatewayStandIn
    member: UUID
    staff: UUID
    address: str
    address_id: UUID

    def bal(self, kind: AccountKind, owner_id: UUID | None = None) -> int:
        with self.pool.connection() as c:
            acct = find_account(c, kind, owner_id)
            if acct is None:
                return 0
            row = c.execute("SELECT balance FROM ledger_account WHERE id = %s", (acct,)).fetchone()
            assert row is not None
            return int(row[0])

    def ob(self, wid: UUID) -> obligations.Obligation:
        with self.pool.connection() as c:
            ob = obligations.find_for_withdrawal(c, wid)
        assert ob is not None
        return ob

    def kinds(self, wid: UUID) -> list[str]:
        with self.pool.connection() as c:
            return [r[0] for r in c.execute("SELECT kind FROM posting WHERE withdrawal_id = %s ORDER BY t", (wid,))]

    def entries(self, key: str) -> dict[tuple[str, Any], int]:
        """``{(account kind, owner): amount}`` of the posting with ``key``."""
        with self.pool.connection() as c:
            rows = c.execute(
                """SELECT a.kind, coalesce(a.user_id, a.withdrawal_id), e.amount FROM posting p
                   JOIN entry e ON e.posting_id = p.id JOIN ledger_account a ON a.id = e.account_id
                   WHERE p.idempotency_key = %s""",
                (key,),
            ).fetchall()
        return {(r[0], r[1]): int(r[2]) for r in rows}

    def request(self, gross: int = 10 * YAP, *, exists: bool = True, **kw: Any) -> service.Withdrawal:
        return service.request(self.pool, user_id=self.member, address_id=self.address_id, gross=gross,
                               address_exists=exists, strict=True, **kw)  # fmt: skip

    def approved(self, gross: int = 10 * YAP, **kw: Any) -> service.Withdrawal:
        w = self.request(gross, **kw)
        return service.approve(self.pool, w.id, strict=True)


def invariants(w: W) -> None:
    with w.pool.connection() as c:
        assert c.execute("SELECT coalesce(sum(balance), 0) FROM ledger_account").fetchone() == (0,)
        assert c.execute(
            """SELECT count(*) FROM ledger_account a WHERE a.balance <>
               (SELECT coalesce(sum(e.amount), 0) FROM entry e WHERE e.account_id = a.id)"""
        ).fetchone() == (0,)


@pytest.fixture
def w(db: TestDatabase, app_pool: ConnectionPool) -> Iterator[W]:
    with db.owner() as owner:
        reserve = f.setup_chain(owner)
    with app_pool.connection() as conn:
        ensure_singleton_accounts(conn)
        member = f.create_user(conn)
        staff = f.create_staff(conn)
        conn.commit()
    with db.owner() as owner, app_pool.connection() as conn:
        from yapbet.db.tx import LockTracker, Tx  # noqa: PLC0415

        with conn.transaction():
            dep = f.credit_member_deposit(Tx(conn, LockTracker(strict=True)), owner, reserve, member, 100 * YAP)
    address = f.tyap_address()
    aid = service.register_address(app_pool, user_id=member, address=address, strict=True)
    owner = db.owner()
    owner.execute(
        """UPDATE yapbet.withdrawal_address SET status = 'VERIFIED', verified_at = now(), verified_by_yap_tx_id = %s
           WHERE id = %s""",
        (dep.yap_tx_id, aid),
    )
    try:
        yield W(db, app_pool, reserve, owner, GatewayStandIn(owner), member, staff, address, aid)
    finally:
        owner.close()


# --- request ----------------------------------------------------------------------------------------------------------


def test_w01_request_moves_gross_to_pending_with_the_fee_quote(w: W) -> None:
    """WD-1, WD-2, P10 (LED-06): gross member → pending in the request transaction; fee_reserved = min_fee, or
    min_fee + account_creation_fee for an address that does not exist (LED-07)."""
    a = w.request(10 * YAP)
    assert (a.status, a.fee_reserved, a.net) == ("REQUESTED", MIN_FEE, 10 * YAP - MIN_FEE)
    b = w.request(5 * YAP, exists=False)
    assert (b.fee_reserved, b.net) == (MIN_FEE + CREATION_FEE, 3_999_000)
    assert w.bal(AccountKind.MEMBER, w.member) == 85 * YAP
    assert w.bal(AccountKind.PENDING_WITHDRAWAL, a.id) == 10 * YAP
    assert w.entries(f"withdrawal:{a.id}:request") == {
        ("MEMBER", w.member): -10 * YAP, ("PENDING_WITHDRAWAL", a.id): 10 * YAP}  # fmt: skip
    invariants(w)


def test_w02_request_refusals(w: W) -> None:
    """INSUFFICIENT_BALANCE (ACC-4), WITHDRAWAL_BELOW_FEE (LED-09: net ≥ 1 yip), FEE_CHANGED, the 24 h limit (SEC-W6),
    WITHDRAWALS_PAUSED (WD-5), a revoked address; nothing is written by a refused request."""
    with pytest.raises(InsufficientBalance):
        w.request(101 * YAP)
    with pytest.raises(WithdrawalBelowFee):
        w.request(MIN_FEE)
    assert w.request(MIN_FEE + 1).net == 1  # exactly 1 yip
    with pytest.raises(FeeChanged):
        w.request(YAP, echoed_fee=MIN_FEE + CREATION_FEE)
    w.owner.execute(
        """INSERT INTO yapbet.system_flag (name, active, reason, cause, set_by)
           VALUES ('withdrawals_frozen', true, 'test', 'MANUAL', 'test')"""
    )
    with pytest.raises(WithdrawalsPaused):
        w.request(YAP)
    w.owner.execute("UPDATE yapbet.system_flag SET active = false WHERE name = 'withdrawals_frozen'")
    with w.pool.connection() as c:
        assert c.execute("SELECT count(*) FROM withdrawal").fetchone() == (1,)
    service.revoke_address(w.pool, user_id=w.member, address_id=w.address_id, strict=True)
    with pytest.raises(AddressInvalid):
        w.request(YAP)


def test_w03_daily_limit(w: W, db: TestDatabase) -> None:
    """SEC-W6: 1 000 YAP per rolling 24 h, counted under the member's account lock."""
    with db.owner() as owner, w.pool.connection() as conn:
        from yapbet.db.tx import LockTracker, Tx  # noqa: PLC0415

        with conn.transaction():
            f.credit_member_deposit(Tx(conn, LockTracker(strict=True)), owner, w.reserve, w.member, 2_000 * YAP)
    w.request(600 * YAP)
    with pytest.raises(WithdrawalLimitExceeded):
        w.request(401 * YAP)
    w.request(400 * YAP)


def test_w04_concurrent_requests_never_overdraw(w: W) -> None:
    """T-CONC-22 shape: two requests of 60 YAP against 100 YAP race on the member's account lock; exactly one
    succeeds, the other is INSUFFICIENT_BALANCE; never a negative balance."""
    barrier = threading.Barrier(2)
    out: list[str] = []

    def go() -> None:
        barrier.wait()
        try:
            w.request(60 * YAP)
            out.append("ok")
        except InsufficientBalance:
            out.append("insufficient")

    ts = [threading.Thread(target=go) for _ in range(2)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert sorted(out) == ["insufficient", "ok"]
    assert w.bal(AccountKind.MEMBER, w.member) == 40 * YAP
    invariants(w)


def test_w05_unverified_address_cools_off(w: W, db: TestDatabase) -> None:
    """SEC-W4 / LED-10: an unverified address → COOLING_OFF until registration + 24 h; approval refused before; the
    member's cancel releases in full (no obligation ever existed)."""
    addr = f.tyap_address()
    aid = service.register_address(w.pool, user_id=w.member, address=addr, strict=True)
    x = service.request(w.pool, user_id=w.member, address_id=aid, gross=5 * YAP, address_exists=True, strict=True)
    assert x.status == "COOLING_OFF" and x.cooling_off_until is not None
    with pytest.raises(InvalidState, match="cooling-off"):
        service.approve(w.pool, x.id, strict=True)
    assert worker.approve_due(w.pool, strict=True) == 0
    r = service.cancel(w.pool, x.id, reason=CancelReason.MEMBER_CANCELLED, actor_user_id=w.member, strict=True)
    assert r.released and r.withdrawal.status == "REJECTED" and r.withdrawal.reject_reason == "MEMBER_CANCELLED"
    assert w.kinds(x.id) == ["WITHDRAWAL_REQUEST", "WITHDRAWAL_REJECT"]
    y = service.request(w.pool, user_id=w.member, address_id=aid, gross=5 * YAP, address_exists=True, strict=True)
    db.set_clock_offset(24 * 3600 + 1)
    assert worker.approve_due(w.pool, strict=True) == 1
    with w.pool.connection() as c:
        assert service.get(c, y.id).status == "APPROVED"
    invariants(w)


# --- review and approval --------------------------------------------------------------------------------------------


def test_w06_staff_review(w: W) -> None:
    """SEC-W7 / revision 0004: approval is refused without an approving decision; the member cannot review their own
    withdrawal; a rejection ends it REJECTED/STAFF_REJECTED in the same statement and releases."""
    a = w.request(5 * YAP, review_required=True)
    with pytest.raises(InvalidState, match="review"):
        service.approve(w.pool, a.id, strict=True)
    assert worker.approve_due(w.pool, strict=True) == 0
    with pytest.raises(Forbidden):
        service.decide_review(w.pool, a.id, staff_user_id=w.member, decision=ReviewDecision.APPROVED, strict=True)
    d = service.decide_review(w.pool, a.id, staff_user_id=w.staff, decision=ReviewDecision.APPROVED, strict=True)
    assert (d.review_decision, d.reviewed_by_user_id) == ("APPROVED", w.staff)
    with pytest.raises(InvalidState, match="once"):
        service.decide_review(w.pool, a.id, staff_user_id=w.staff, decision=ReviewDecision.REJECTED, strict=True)
    assert service.approve(w.pool, a.id, strict=True).status == "APPROVED"
    b = w.request(5 * YAP)
    service.require_review(w.pool, b.id, strict=True)
    r = service.decide_review(w.pool, b.id, staff_user_id=w.staff, decision=ReviewDecision.REJECTED, strict=True)
    assert (r.status, r.reject_reason) == ("REJECTED", "STAFF_REJECTED")
    assert w.kinds(b.id) == ["WITHDRAWAL_REQUEST", "WITHDRAWAL_REJECT"]
    with w.pool.connection() as c, pytest.raises(psycopg.errors.CheckViolation):  # a required review stays
        c.execute("UPDATE withdrawal SET review_required = false WHERE id = %s", (a.id,))
    invariants(w)


def test_w07_approval_creates_the_obligation_with_fixed_terms(w: W) -> None:
    """Approval → obligation (sender = hot, recipient = address, amount = net, max_fee = fee_reserved, random memo
    without personal data); idempotent; refused while frozen (read under the withdrawal lock)."""
    a = w.approved(10 * YAP)
    ob = w.ob(a.id)
    assert (ob.kind, ob.sender, ob.recipient, ob.amount, ob.max_fee) == (
        "WITHDRAWAL", w.reserve.hot, w.address, a.net, a.fee_reserved)  # fmt: skip
    assert ob.key == f"obligation:WITHDRAWAL:{a.id}" and ob.memo == b""  # empty memo (canonical formats §5.11)
    assert service.approve(w.pool, a.id, strict=True).status == "APPROVED"
    b = w.request(YAP)
    w.owner.execute(
        """INSERT INTO yapbet.system_flag (name, active, reason, cause, set_by)
           VALUES ('withdrawals_frozen', true, 'test', 'MANUAL', 'test')"""
    )
    with pytest.raises(WithdrawalsPaused):
        service.approve(w.pool, b.id, strict=True)
    with w.pool.connection() as c, c.transaction(), pytest.raises(psycopg.errors.InsufficientPrivilege):  # immutable
        c.execute("UPDATE chain_obligation SET amount = 1 WHERE id = %s", (ob.id,))


# --- cancellation ----------------------------------------------------------------------------------------------------


def test_w08_cancel_approved_never_signed_releases_at_once(w: W) -> None:
    """LED-20, T-CONC-28 (cancel first): obligation CANCELLED (NEVER_SIGNED), withdrawal REJECTED,
    WITHDRAWAL_REJECT; the entries equal the vector."""
    a = w.approved(10 * YAP)
    r = service.cancel(w.pool, a.id, reason=CancelReason.MEMBER_CANCELLED, actor_user_id=w.member, strict=True)
    assert r.released and w.ob(a.id).cancel_state == "CANCELLED"
    assert w.entries(f"withdrawal:{a.id}:reject") == {
        ("PENDING_WITHDRAWAL", a.id): -10 * YAP, ("MEMBER", w.member): 10 * YAP}  # fmt: skip
    with pytest.raises(InvalidState):
        service.cancel(w.pool, a.id, reason=CancelReason.MEMBER_CANCELLED, actor_user_id=w.member, strict=True)
    with pytest.raises(Forbidden):
        service.cancel(w.pool, w.approved(YAP).id, reason=CancelReason.MEMBER_CANCELLED, actor_user_id=w.staff,
                       strict=True)  # fmt: skip
    invariants(w)


def test_w09_signed_attempt_blocks_release_until_proof(w: W) -> None:
    """LED-21, T-CONC-33, WD-4, ACC-23: staff rejects an UNKNOWN withdrawal → CANCEL_PENDING_PROOF; neither the
    service nor a direct write can release (DB refuses CANCELLED and WITHDRAWAL_REJECT); after the proof the worker
    releases once; the cancelled intent's nonce is then re-bound."""
    a = w.approved(10 * YAP)
    s = w.gw.sign(w.ob(a.id).id)
    w.gw.status(s, "BROADCAST", "UNKNOWN")
    assert worker.run_once(w.pool, strict=True).sent == 1
    r = service.cancel(w.pool, a.id, reason=CancelReason.STAFF_REJECTED, actor_user_id=w.staff, strict=True)
    assert not r.released and r.withdrawal.status == "CANCEL_PENDING_PROOF"
    assert w.ob(a.id).cancel_state == "CANCEL_REQUESTED"
    assert worker.run_once(w.pool, strict=True).released == 0
    with w.pool.connection() as c, pytest.raises(psycopg.errors.CheckViolation, match="ACC-23"), c.transaction():
        c.execute("UPDATE chain_obligation SET cancel_state = 'CANCELLED', cancelled_at = now() WHERE id = %s",
                  (w.ob(a.id).id,))  # fmt: skip
    from yapbet.db.tx import transaction  # noqa: PLC0415
    from yapbet.ledger import naming  # noqa: PLC0415
    from yapbet.ledger.contracts import PostingKind  # noqa: PLC0415
    from yapbet.ledger.posting import Entry, post  # noqa: PLC0415

    with pytest.raises((LedgerRejected, GuardRejected)):  # a release posting while an attempt may execute
        from yapbet.db.errors import translate_db_errors  # noqa: PLC0415

        with translate_db_errors(), transaction(w.pool, strict_lock_order=True) as tx:
            pend = find_account(tx, AccountKind.PENDING_WITHDRAWAL, a.id)
            mem = find_account(tx, AccountKind.MEMBER, w.member)
            assert pend is not None and mem is not None
            post(tx, PostingKind.WITHDRAWAL_REJECT, naming.withdrawal(a.id, "reject"),
                 [Entry(pend, -10 * YAP), Entry(mem, 10 * YAP)], user_id=w.member, withdrawal_id=a.id)  # fmt: skip
    assert w.bal(AccountKind.PENDING_WITHDRAWAL, a.id) == 10 * YAP
    w.gw.prove(s)
    assert worker.run_once(w.pool, strict=True).released == 1
    with w.pool.connection() as c:
        x = service.get(c, a.id)
    assert (x.status, x.reject_reason, x.cancel_reason) == ("REJECTED", "STAFF_REJECTED", "STAFF_REJECTED")
    assert w.bal(AccountKind.MEMBER, w.member) == 100 * YAP
    w.gw.status(s, "CANCELLED")  # the gateway frees the nonce once the obligation is CANCELLED
    b = w.approved(YAP)
    s2 = w.gw.sign(w.ob(b.id).id)  # owner stand-in allocates next_nonce; the real gateway re-binds (gateway tests)
    assert s2.nonce == 1
    invariants(w)


def test_w10_cancel_too_late_completes_as_final(w: W) -> None:
    """LED-22, T-CONC-31: a cancel after signing only requests; the attempt executes → FINAL despite the request
    (cancel_requested_at kept, the member is told); a cancel after execution is WITHDRAWAL_ALREADY_FINAL."""
    a = w.approved(10 * YAP)
    s = w.gw.sign(w.ob(a.id).id)
    w.gw.status(s, "BROADCAST")
    service.cancel(w.pool, a.id, reason=CancelReason.MEMBER_CANCELLED, actor_user_id=w.member, strict=True)
    w.gw.execute(s)
    with pytest.raises(WithdrawalAlreadyFinal):
        service.cancel(w.pool, a.id, reason=CancelReason.MEMBER_CANCELLED, actor_user_id=w.member, strict=True)
    rep = worker.run_once(w.pool, strict=True)
    assert (rep.finalized, rep.released) == (1, 0)
    with w.pool.connection() as c:
        x = service.get(c, a.id)
    assert x.status == "FINAL" and x.cancel_reason == "MEMBER_CANCELLED" and x.cancel_requested_at is not None
    assert w.kinds(a.id) == ["WITHDRAWAL_REQUEST", "WITHDRAWAL_FINAL"]
    b = w.approved(YAP)
    s2 = w.gw.sign(w.ob(b.id).id)
    w.gw.execute(s2)
    with pytest.raises(WithdrawalAlreadyFinal):
        service.cancel(w.pool, b.id, reason=CancelReason.MEMBER_CANCELLED, actor_user_id=w.member, strict=True)
    invariants(w)


def test_w11_revoking_an_address_cancels_its_open_withdrawals(w: W) -> None:
    """SEC-W5: REQUESTED → REJECTED/ADDRESS_REVOKED (released); a signed one → CANCEL_PENDING_PROOF."""
    a = w.request(YAP)
    b = w.approved(2 * YAP)
    s = w.gw.sign(w.ob(b.id).id)
    service.revoke_address(w.pool, user_id=w.member, address_id=w.address_id, strict=True)
    with w.pool.connection() as c:
        assert (service.get(c, a.id).status, service.get(c, a.id).reject_reason) == ("REJECTED", "ADDRESS_REVOKED")
        assert service.get(c, b.id).status == "CANCEL_PENDING_PROOF"
    assert s.nonce == 0


# --- finalisation ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("exists_at_request", "signed_fee", "member_back"),
    [(True, MIN_FEE, 0), (False, MIN_FEE + CREATION_FEE, 0), (False, MIN_FEE, CREATION_FEE)],
    ids=["LED-06-existing", "LED-07-surcharge", "LED-08-created-before-signing"],
)
def test_w12_final_posting_uses_the_executed_fee(w: W, exists_at_request: bool, signed_fee: int,
                                                 member_back: int) -> None:  # fmt: skip
    """WD-3 (P11, P12, P12a): pending −gross, chain_reserve +net, network_fees +fee executed, member +(unused
    surcharge); keyed withdrawal:{id}:final; double confirmation → one posting (ACC-17)."""
    gross = 5 * YAP
    a = w.approved(gross, exists=exists_at_request)
    s = w.gw.sign(w.ob(a.id).id, fee=signed_fee)
    w.gw.status(s, "BROADCAST")
    w.gw.execute(s)
    assert worker.finalize(w.pool, a.id, strict=True) is True
    assert worker.finalize(w.pool, a.id, strict=True) is False
    assert worker.run_once(w.pool, strict=True).finalized == 0
    want = {("PENDING_WITHDRAWAL", a.id): -gross, ("CHAIN_RESERVE", None): a.net, ("NETWORK_FEES", None): signed_fee}
    if member_back:
        want[("MEMBER", w.member)] = member_back
    assert w.entries(f"withdrawal:{a.id}:final") == want
    assert w.kinds(a.id) == ["WITHDRAWAL_REQUEST", "WITHDRAWAL_FINAL"]
    with w.pool.connection() as c:
        assert service.get(c, a.id).status == "FINAL"
    invariants(w)


def test_w13_replacement_after_proof_pays_once(w: W) -> None:
    """LED-11, T-CHAIN-05: attempt 1 proven not executed, attempt 2 with the same nonce executes: one payout naming
    attempt 2's transaction; the database refuses a second attempt before the proof."""
    a = w.approved(10 * YAP)
    s1 = w.gw.sign(w.ob(a.id).id)
    w.gw.status(s1, "BROADCAST", "UNKNOWN")
    with pytest.raises(psycopg.errors.CheckViolation, match="proven"):
        w.gw.resign(s1)
    w.gw.prove(s1)
    s2 = w.gw.resign(s1)
    assert s2.nonce == s1.nonce
    w.gw.status(s2, "BROADCAST")
    txid = w.gw.execute(s2)
    assert worker.run_once(w.pool, strict=True).finalized == 1
    with w.pool.connection() as c:
        row = c.execute("SELECT yap_tx_id FROM posting WHERE idempotency_key = %s", (f"withdrawal:{a.id}:final",))
        assert bytes(row.fetchone()[0]) == txid  # type: ignore[index]
    invariants(w)


def test_w14_fee_waiver_of_a_closing_account(w: W) -> None:
    """WD-6, P22 (LED-17): the whole balance of a CLOSING account to a never-funded address: FEE_WAIVER reserves the
    fee from operator_fees, net = gross; at FINAL the executed fee goes to network_fees (nothing left over here)."""
    with w.db.owner() as owner:
        yt = f.record_chain_tx(owner, sender=f.tyap_address(), recipient=w.reserve.hot, amount=3 * YAP)
        with owner.transaction():
            owner.execute("INSERT INTO yapbet.deposit (id, yap_tx_id, purpose, status) VALUES (gen_random_uuid(), %s, "
                          "'OPERATOR_FEES', 'CREDITED')", (yt,))  # fmt: skip
            dep = owner.execute("SELECT id FROM yapbet.deposit WHERE yap_tx_id = %s", (yt,)).fetchone()[0]
            pid = owner.execute(
                """INSERT INTO yapbet.posting (id, kind, idempotency_key, t, deposit_id, yap_tx_id)
                   VALUES (gen_random_uuid(), 'OPERATOR_FUNDING', %s, now(), %s, %s) RETURNING id""",
                (f"deposit:{yt.hex()}", dep, yt),
            ).fetchone()[0]
            for kind, amount in (("CHAIN_RESERVE", -3 * YAP), ("OPERATOR_FEES", 3 * YAP)):
                owner.execute("INSERT INTO yapbet.entry (posting_id, account_id, amount) SELECT %s, id, %s FROM "
                              "yapbet.ledger_account WHERE kind = %s", (pid, amount, kind))  # fmt: skip
        owner.execute("INSERT INTO yapbet.deletion_request (user_id, requested_at) VALUES (%s, now())", (w.member,))
    a = w.request(100 * YAP, exists=False, fee_waived=True)
    assert (a.net, a.fee_reserved, a.fee_waived) == (100 * YAP, MIN_FEE + CREATION_FEE, True)
    assert w.bal(AccountKind.PENDING_WITHDRAWAL, a.id) == 100 * YAP + MIN_FEE + CREATION_FEE
    a = service.approve(w.pool, a.id, strict=True)
    s = w.gw.sign(w.ob(a.id).id, fee=MIN_FEE + CREATION_FEE)
    w.gw.execute(s)
    assert worker.run_once(w.pool, strict=True).finalized == 1
    assert w.entries(f"withdrawal:{a.id}:final") == {
        ("PENDING_WITHDRAWAL", a.id): -(100 * YAP + MIN_FEE + CREATION_FEE), ("CHAIN_RESERVE", None): 100 * YAP,
        ("NETWORK_FEES", None): MIN_FEE + CREATION_FEE}  # fmt: skip
    assert w.bal(AccountKind.OPERATOR_FEES) == 3 * YAP - MIN_FEE - CREATION_FEE
    invariants(w)


def test_w15_obligation_api(w: W) -> None:
    """Contract §6.3: create is idempotent on the key and refuses other terms; a reserve transfer from the cold
    address is signed offline; RESERVE_TRANSFER_FEE at FINAL (P16, LED-23)."""
    from yapbet.db.tx import transaction  # noqa: PLC0415
    from yapbet.errors import InternalError  # noqa: PLC0415

    a = w.approved(YAP)
    ob = w.ob(a.id)
    with transaction(w.pool, strict_lock_order=True) as tx:
        same = obligations.create(tx, ob.kind, sender=ob.sender, recipient=ob.recipient, op=ob.op, amount=ob.amount,
                                  max_fee=ob.max_fee, memo=ob.memo, key=ob.key, withdrawal_id=a.id)  # fmt: skip
        assert same == ob.id
        with pytest.raises(InternalError):
            obligations.create(tx, ob.kind, sender=ob.sender, recipient=ob.recipient, op=ob.op, amount=ob.amount + 1,
                               max_fee=ob.max_fee, memo=ob.memo, key=ob.key, withdrawal_id=a.id)  # fmt: skip
    with transaction(w.pool, strict_lock_order=True) as tx:
        tid = obligations.create_reserve_transfer(tx, purpose=TransferPurpose.TOP_UP_HOT, sender=w.reserve.cold,
                                                  recipient=w.reserve.hot, amount=100 * YAP, max_fee=MIN_FEE,
                                                  staff_user_id=w.staff)  # fmt: skip
    with w.pool.connection() as c:
        top = obligations.get(c, tid)
    assert top.signed_offline and top.transfer_purpose == "TOP_UP_HOT"
    with pytest.raises(InsufficientBalance):  # operator_fees is empty: the fee cannot be posted yet
        s = w.gw.sign(tid)
        w.gw.execute(s)
        worker.post_reserve_transfer_fee(w.pool, tid, strict=True)


# --- the independent ledger vectors (contract §11: B replays LED-06…11, LED-20…22) ---------------------------------

VECTORS = Path(__file__).resolve().parents[4] / "docs" / "spec" / "vectors" / "economics" / "ledger-flows.json"
_WD_KINDS = ("WITHDRAWAL_REQUEST", "WITHDRAWAL_FINAL", "WITHDRAWAL_REJECT")


def _vector(case_id: str) -> dict[str, Any]:
    case: dict[str, Any] = next(
        c for c in json.loads(VECTORS.read_text(encoding="utf-8"))["cases"] if c["id"] == case_id
    )
    return case


@pytest.mark.parametrize("case_id", ["LED-06", "LED-07", "LED-08", "LED-09", "LED-10", "LED-11", "LED-20", "LED-21",
                                     "LED-22"])  # fmt: skip
def test_w16_ledger_vectors_entry_by_entry(w: W, case_id: str) -> None:
    """Each vector's withdrawal postings (request, final, reject) are produced by THESE services in the vector's
    scenario and equal the vector entry by entry (account names mapped to this member and withdrawal), and its
    refused releases (``rejected``) are refused."""
    case = _vector(case_id)
    want = [p for s in case["steps"] for p in s["postings"] if p["kind"] in _WD_KINDS]
    req = next(p for p in want if p["kind"] == "WITHDRAWAL_REQUEST")
    wname = req["key"].split(":")[1]
    gross = next(e["amount"] for e in req["entries"] if e["account"].startswith("pending_withdrawal:"))
    states = [s["state"] for s in case["steps"]]
    fee_signed = next((s["fee_signed"] for s in states if "fee_signed" in s), MIN_FEE)
    title = next(s["title"] for s in case["steps"] if "fee reserved" in s["title"] or "request" in s["title"])
    exists = "fee reserved 1001000" not in title
    for s in case["steps"]:  # refusals of the request itself (LED-09: net 0)
        for r in s.get("rejected", []):
            if r["kind"] == "WITHDRAWAL_REQUEST":
                with pytest.raises(WithdrawalBelowFee):
                    w.request(int(r["gross"]))
    if case_id == "LED-10":  # unverified address: cooling-off, member cancel
        addr = service.register_address(w.pool, user_id=w.member, address=f.tyap_address(), strict=True)
        x = service.request(w.pool, user_id=w.member, address_id=addr, gross=gross, address_exists=True, strict=True)
        assert x.status == "COOLING_OFF"
        service.cancel(w.pool, x.id, reason=CancelReason.MEMBER_CANCELLED, actor_user_id=w.member, strict=True)
    else:
        x = w.approved(gross, exists=exists)
        ob = w.ob(x.id).id
        if case_id == "LED-20":
            service.cancel(w.pool, x.id, reason=CancelReason.MEMBER_CANCELLED, actor_user_id=w.member, strict=True)
        else:
            s1 = w.gw.sign(ob, fee=fee_signed)
            if case_id in ("LED-11", "LED-21"):
                w.gw.status(s1, "BROADCAST", "UNKNOWN")
            else:
                w.gw.status(s1, "BROADCAST")
            if case_id == "LED-21":
                r = service.cancel(w.pool, x.id, reason=CancelReason.STAFF_REJECTED, actor_user_id=w.staff, strict=True)
                assert not r.released and worker.run_once(w.pool, strict=True).released == 0  # AMBIGUOUS_OBLIGATION
                w.gw.prove(s1)
                assert worker.run_once(w.pool, strict=True).released == 1
            else:
                if case_id == "LED-22":
                    service.cancel(w.pool, x.id, reason=CancelReason.MEMBER_CANCELLED, actor_user_id=w.member,
                                   strict=True)  # fmt: skip
                final = s1
                if case_id == "LED-11":
                    w.gw.prove(s1)
                    final = w.gw.resign(s1, fee=fee_signed)
                    assert final.nonce == s1.nonce == 0
                w.gw.execute(final)
                assert worker.run_once(w.pool, strict=True).finalized == 1
    names = {"chain_reserve": ("CHAIN_RESERVE", None), "network_fees": ("NETWORK_FEES", None),
             "member:alice": ("MEMBER", w.member), f"pending_withdrawal:{wname}": ("PENDING_WITHDRAWAL", x.id)}  # fmt: skip
    assert w.kinds(x.id) == [p["kind"] for p in want]
    for p in want:
        step = p["key"].rsplit(":", 1)[1]
        mapped = {names[e["account"]]: e["amount"] for e in p["entries"]}
        assert w.entries(f"withdrawal:{x.id}:{step}") == mapped, (case_id, p["key"])
    invariants(w)
