"""Stream A's services on PostgreSQL 18: their refusals, their idempotency, and the database backstops behind them."""

from __future__ import annotations

from uuid import UUID, uuid4, uuid7

import pytest

from tests.ledger import fixtures as fx
from tests.ledger.conftest import World
from tests.support import factories as f
from yapbet.db.errors import translate_db_errors
from yapbet.errors import (
    ExposureFrozen,
    Forbidden,
    GrantUnavailable,
    GuardRejected,
    InsufficientBalance,
    InvalidState,
    LedgerRejected,
    PostingInvalid,
    SettlementFrozen,
    ValidationFailed,
)
from yapbet.ledger import accounts, boundary, corrections, escrow, grants, naming, operator, unclaimed
from yapbet.ledger.contracts import AccountKind, GrantRefusalReason, GrantStatus, ObligationKind, PostingKind
from yapbet.ledger.posting import Entry, post

pytestmark = pytest.mark.db

REASON = "operator decision recorded for the test"


def fund(w: World, purpose: str, amount: int) -> UUID:
    """An operator funding arrival (C's deposit row) posted by ``boundary.post_deposit_funding``."""
    tid = w.chain.inbound("faucet", "hot", amount)
    with w.tx() as tx:
        did = fx.deposit(tx, tid, purpose=purpose, status="CREDITED")
        result = boundary.post_deposit_funding(tx, did)
    assert result.created
    return did


def member(w: World, amount: int = 0) -> tuple[UUID, UUID]:
    with w.tx() as tx:
        uid = f.create_user(tx)
        if amount:
            f.credit_member_deposit(tx, w.owner, w.reserve, uid, amount)
        acc = tx.execute("SELECT id FROM ledger_account WHERE kind = 'MEMBER' AND user_id = %s", (uid,)).fetchone()[0]
    return uid, acc


def freeze(w: World, flag: str) -> None:
    w.owner.execute(
        "INSERT INTO yapbet.system_flag (name, active, reason, cause, set_by) VALUES (%s, true, 'test', 'MANUAL', 'test')",
        (flag,),
    )


def postings(w: World) -> int:
    return int(w.scalar("SELECT count(*) FROM posting"))


# --- accounts --------------------------------------------------------------------------------------------------


def test_bootstrap_and_member_accounts_are_idempotent(world: World) -> None:
    with world.tx() as tx:
        again = accounts.bootstrap_singletons(tx)
        uid = f.create_user(tx, with_account=False)
        first = accounts.open_member_account(tx, uid)
        assert accounts.open_member_account(tx, uid) == first
    assert again == world.accounts and len(again) == 7
    assert world.scalar("SELECT count(*) FROM ledger_account WHERE balance <> 0") == 0
    assert world.balance(first) == 0


def test_member_balances(world: World) -> None:
    alice, acc = member(world, 1_000_000)
    with world.tx() as tx:
        creator = f.create_user(tx)
        cid = fx.community(tx, creator)
        fx.join(tx, cid, alice)
        mid = fx.market(tx, cid, creator)
        pid, _ = fx.prediction(tx, mid, cid, alice, "YES", 100_000)
        chid = fx.challenge(tx, cid, alice, creator, a=50_000, c=50_000)
    with world.tx() as tx:
        escrow.stake(tx, market_id=mid, community_id=cid, user_id=alice, prediction_id=pid, amount=100_000)
    with world.tx() as tx:
        escrow.challenge_lock(tx, challenge_id=chid, community_id=cid, proposer_id=alice, a=50_000)
    with world.tx() as tx:
        wd = fx.withdrawal(tx, alice, f.tyap_address(), gross=200_000, fee_reserved=1_000)
        post(tx, PostingKind.WITHDRAWAL_REQUEST, naming.withdrawal(wd.id, "request"),
             [Entry(acc, -200_000), Entry(wd.pending, 200_000)], user_id=alice, withdrawal_id=wd.id)  # fmt: skip
    with world.pool.connection() as conn:
        b = accounts.member_balances(conn, alice)
    assert (b.available, b.locked, b.withdrawals_in_progress, b.holdings) == (650_000, 150_000, 200_000, 1_000_000)


# --- funding, fees, operator transfers, reserve loss --------------------------------------------------------------


def test_deposit_funding_is_keyed_and_backed_by_the_chain_fact(world: World) -> None:
    did = fund(world, "OPERATOR_FEES", 2_000_000)
    with world.tx() as tx:
        assert not boundary.post_deposit_funding(tx, did).created  # retry: the existing posting
    assert world.balance(world.accounts[AccountKind.OPERATOR_FEES]) == 2_000_000
    _, _ = member(world, 1_000)
    member_deposit = world.scalar("SELECT id FROM deposit WHERE purpose = 'MEMBER'")
    with pytest.raises(InvalidState), world.tx() as tx:
        boundary.post_deposit_funding(tx, member_deposit)
    tid = world.chain.inbound("faucet", "hot", 7_000)
    with pytest.raises(LedgerRejected, match="funding differs"), translate_db_errors(), world.tx() as tx:
        d2 = fx.deposit(tx, tid, purpose="GRANT_BUDGET", status="CREDITED")
        post(tx, PostingKind.GRANT_BUDGET_FUNDING, naming.deposit_arrival(tid),
             [Entry(world.accounts[AccountKind.CHAIN_RESERVE], -7_001), Entry(world.accounts[AccountKind.GRANT_BUDGET], 7_001)],
             deposit_id=d2, yap_tx_id=tid)  # fmt: skip


def test_operator_transfer(world: World) -> None:
    fund(world, "OPERATOR_EQUITY", 5_000_000)
    tid = uuid7()
    with world.tx() as tx:
        result = operator.operator_transfer(tx, source=AccountKind.OPERATOR_EQUITY, target=AccountKind.OPERATOR_FEES,
                                            amount=1_500_000, actor_user_id=world.operator, reason=REASON,
                                            transfer_id=tid)  # fmt: skip
    with world.tx() as tx:  # retry with the same id: nothing new
        again = operator.operator_transfer(tx, source=AccountKind.OPERATOR_EQUITY, target=AccountKind.OPERATOR_FEES,
                                           amount=1_500_000, actor_user_id=world.operator, reason=REASON,
                                           transfer_id=tid)  # fmt: skip
    assert result.created and not again.created and again.id == result.id
    assert world.balance(world.accounts[AccountKind.OPERATOR_FEES]) == 1_500_000
    assert world.scalar("SELECT count(*) FROM audit_event WHERE action = 'LEDGER_OPERATOR_TRANSFER'") == 1
    alice, _ = member(world)
    refusals: list[tuple[type[Exception], dict[str, object]]] = [
        (ValidationFailed, {"target": AccountKind.UNCLAIMED}),  # unclaimed is never touched (L17)
        (ValidationFailed, {"target": AccountKind.MEMBER}),
        (ValidationFailed, {"target": AccountKind.OPERATOR_EQUITY}),  # same account
        (ValidationFailed, {"reason": "short"}),
        (ValidationFailed, {"amount": 0}),
        (Forbidden, {"actor_user_id": alice}),
        (InsufficientBalance, {"amount": 10_000_000}),
    ]
    for exc, override in refusals:
        args: dict[str, object] = {"source": AccountKind.OPERATOR_EQUITY, "target": AccountKind.GRANT_BUDGET,
                                   "amount": 1_000, "actor_user_id": world.operator, "reason": REASON, **override}  # fmt: skip
        with pytest.raises(exc), world.tx() as tx:
            operator.operator_transfer(tx, **args)  # type: ignore[arg-type]
    # the database refuses the same shape even without the service: an operator transfer into unclaimed
    with pytest.raises(LedgerRejected, match="invalid shape"), translate_db_errors(), world.tx() as tx:
        post(tx, PostingKind.OPERATOR_TRANSFER, "operator-transfer:raw",
             [Entry(world.accounts[AccountKind.OPERATOR_EQUITY], -1), Entry(world.accounts[AccountKind.UNCLAIMED], 1)],
             actor_user_id=world.operator, reason=REASON)  # fmt: skip


def _transfer(w: World, frm: str, to: str, *, amount: int, fee: int, execute: bool = True) -> UUID:
    with w.tx() as tx:
        oid = fx.obligation(tx, kind="RESERVE_TRANSFER", key=naming.obligation(ObligationKind.RESERVE_TRANSFER, str(uuid7())),
                            sender=w.chain.address(frm), recipient=w.chain.address(to), amount=amount, max_fee=fee,
                            transfer_purpose="SWEEP_TO_COLD", created_by=w.operator)  # fmt: skip
    att = w.chain.sign(oid, fee=fee)
    if execute:
        w.chain.execute(att, amount=amount)
    return oid


def test_obligation_fees(world: World) -> None:
    member(world, 10_000_000)
    oid = _transfer(world, "hot", "cold", amount=5_000_000, fee=1_001_000)
    with pytest.raises(InsufficientBalance), world.tx() as tx:  # the float is empty
        boundary.post_obligation_fee(tx, oid)
    fund(world, "OPERATOR_FEES", 2_000_000)
    with world.tx() as tx:
        first = boundary.post_obligation_fee(tx, oid)
    with world.tx() as tx:
        assert not boundary.post_obligation_fee(tx, oid).created
    assert first.created and world.balance(world.accounts[AccountKind.NETWORK_FEES]) == 1_001_000
    assert world.balance(world.accounts[AccountKind.OPERATOR_FEES]) == 999_000
    pending = _transfer(world, "hot", "cold", amount=1_000_000, fee=1_000, execute=False)
    with pytest.raises(InvalidState, match="not executed"), world.tx() as tx:
        boundary.post_obligation_fee(tx, pending)


def test_reserve_loss_only_for_a_foreign_transaction(world: World) -> None:
    fund(world, "OPERATOR_EQUITY", 3_000_000)
    fund(world, "OPERATOR_FEES", 1_000_000)
    member(world, 10_000_000)
    # an own, executed transaction (nonce 0) is not a loss: the database refuses it (a loss is a foreign transaction)
    oid = _transfer(world, "hot", "cold", amount=100_000, fee=1_000)
    own = bytes(world.scalar("SELECT final_yap_tx_id FROM chain_intent WHERE obligation_id = %s", (oid,)))
    with pytest.raises(LedgerRejected, match="foreign outbound"), translate_db_errors(), world.tx() as tx:
        operator.record_reserve_loss(tx, yap_tx_id=own, debit=AccountKind.OPERATOR_EQUITY,
                                     actor_user_id=world.operator, reason=REASON)  # fmt: skip
    with world.tx() as tx:
        boundary.post_obligation_fee(tx, oid)
    burn = world.chain.record(sender="hot", recipient=None, amount=5, fee=1_000, nonce=1)
    stranger, _ = member(world)
    with pytest.raises(Forbidden), world.tx() as tx:
        operator.record_reserve_loss(tx, yap_tx_id=burn, debit=AccountKind.OPERATOR_EQUITY, actor_user_id=stranger,
                                     reason=REASON)  # fmt: skip
    with pytest.raises(ValidationFailed), world.tx() as tx:
        operator.record_reserve_loss(tx, yap_tx_id=burn, debit=AccountKind.MEMBER, actor_user_id=world.operator,
                                     reason=REASON)  # fmt: skip
    with world.tx() as tx:  # a foreign Burn: fee + burned amount to network_fees, no chain_reserve entry
        loss = operator.record_reserve_loss(tx, yap_tx_id=burn, debit=AccountKind.OPERATOR_EQUITY,
                                            actor_user_id=world.operator, reason=REASON)  # fmt: skip
    with world.pool.connection() as conn:
        entries = conn.execute("SELECT count(*) FROM entry WHERE posting_id = %s", (loss.id,)).fetchone()
    assert entries == (2,) and world.balance(world.accounts[AccountKind.NETWORK_FEES]) == 2_005
    assert world.scalar("SELECT count(*) FROM audit_event WHERE action = 'LEDGER_RESERVE_LOSS'") == 1
    big = world.chain.record(sender="hot", recipient="thief", amount=5_000_000, fee=1_000, nonce=2)
    with pytest.raises(InsufficientBalance), world.tx() as tx:  # insolvency: operator funds cannot cover it
        operator.record_reserve_loss(tx, yap_tx_id=big, debit=AccountKind.OPERATOR_EQUITY,
                                     actor_user_id=world.operator, reason=REASON)  # fmt: skip
    world.check_invariants_at_teardown = False  # the uncovered theft stays unrecorded on purpose (ACC-18)


# --- corrections --------------------------------------------------------------------------------------------------


def test_corrections_are_credit_only_from_equity(world: World) -> None:
    fund(world, "OPERATOR_EQUITY", 1_000_000)
    bob, bob_acc = member(world)
    cid = uuid7()
    args = {"user_id": bob, "reason": "a proven bug underpaid this member", "incident_ref": "INC-7",
            "created_by_user_id": world.operator}  # fmt: skip
    with world.tx() as tx:
        first = corrections.create_correction(tx, amount=250_000, correction_id=cid, **args)  # type: ignore[arg-type]
    with world.tx() as tx:
        again = corrections.create_correction(tx, amount=250_000, correction_id=cid, **args)  # type: ignore[arg-type]
    assert first.created and not again.created and world.balance(bob_acc) == 250_000
    assert world.scalar("SELECT count(*) FROM audit_event WHERE action = 'LEDGER_CORRECTION'") == 1
    with world.tx() as tx:
        other_op = f.create_staff(tx)
    refusals: list[tuple[type[Exception], dict[str, object]]] = [
        (ValidationFailed, {"amount": -5}),  # never a debit
        (ValidationFailed, {"amount": 10, "reason": "too short"}),
        (ValidationFailed, {"amount": 10, "approved_by_user_id": world.operator}),  # approver = creator
        (Forbidden, {"amount": 10, "created_by_user_id": bob}),
        (InsufficientBalance, {"amount": 750_001}),
    ]
    for exc, override in refusals:
        with pytest.raises(exc), world.tx() as tx:
            corrections.create_correction(tx, **{"amount": 1, **args, **override})  # type: ignore[arg-type]
    with world.tx() as tx:  # approved by a second operator
        corrections.create_correction(tx, amount=10, approved_by_user_id=other_op, **args)  # type: ignore[arg-type]
    with pytest.raises(InsufficientBalance), translate_db_errors(), world.tx() as tx:  # the balance CHECK backstop
        c2 = uuid7()
        tx.execute(
            """INSERT INTO correction (id, user_id, amount, reason, incident_ref, created_by_user_id, t)
               VALUES (%s, %s, 900000, 'more than operator equity holds', 'INC-8', %s, yb_now())""",
            (c2, bob, world.operator),
        )
        post(tx, PostingKind.CORRECTION, naming.correction(c2),
             [Entry(world.accounts[AccountKind.OPERATOR_EQUITY], -900_000), Entry(bob_acc, 900_000)],
             user_id=bob, correction_id=c2)  # fmt: skip
    with pytest.raises(LedgerRejected, match="differs from the correction"), translate_db_errors(), world.tx() as tx:
        c3 = uuid7()
        tx.execute(
            """INSERT INTO correction (id, user_id, amount, reason, incident_ref, created_by_user_id, t)
               VALUES (%s, %s, 1000, 'the posting must equal the correction row', 'INC-9', %s, yb_now())""",
            (c3, bob, world.operator),
        )
        post(tx, PostingKind.CORRECTION, naming.correction(c3),
             [Entry(world.accounts[AccountKind.OPERATOR_EQUITY], -2_000), Entry(bob_acc, 2_000)],
             user_id=bob, correction_id=c3)  # fmt: skip


# --- escrow ---------------------------------------------------------------------------------------------------------


def test_escrow_primitives_respect_freezes_and_conservation(world: World) -> None:
    alice, _ = member(world, 1_000_000)
    with world.tx() as tx:
        creator = f.create_user(tx)
        cid = fx.community(tx, creator)
        fx.join(tx, cid, alice)
        mid = fx.market(tx, cid, creator)
        pid, _ = fx.prediction(tx, mid, cid, alice, "YES", 100_000)
        chid = fx.challenge(tx, cid, alice, creator, a=40_000, c=40_000)
    with world.tx() as tx:
        escrow.challenge_lock(tx, challenge_id=chid, community_id=cid, proposer_id=alice, a=40_000)
    freeze(world, "exposure_frozen")
    with pytest.raises(ExposureFrozen), world.tx() as tx:
        escrow.stake(tx, market_id=mid, community_id=cid, user_id=alice, prediction_id=pid, amount=100_000)
    # the commit-time backstop (a request that read the flag before it was raised): posting_check refuses the stake
    escrow_acc = world.scalar("SELECT id FROM ledger_account WHERE market_id = %s", (mid,))
    alice_acc = world.scalar("SELECT id FROM ledger_account WHERE kind = 'MEMBER' AND user_id = %s", (alice,))
    with pytest.raises(ExposureFrozen), translate_db_errors(), world.tx() as tx:
        post(tx, PostingKind.STAKE, naming.stake(pid), [Entry(alice_acc, -100_000), Entry(escrow_acc, 100_000)],
             community_id=cid, market_id=mid, prediction_id=pid, user_id=alice)  # fmt: skip
    with world.tx() as tx:  # a release of an unmatched stake continues during the freeze (§9.5)
        tx.execute("UPDATE challenge SET status = 'WITHDRAWN', ended_at = now(), next_due_at = NULL WHERE id = %s",
                   (chid,))  # fmt: skip
        escrow.challenge_release(tx, challenge_id=chid, community_id=cid, proposer_id=alice, amount=40_000)
    world.owner.execute("UPDATE yapbet.system_flag SET active = false")
    with world.tx() as tx:
        escrow.stake(tx, market_id=mid, community_id=cid, user_id=alice, prediction_id=pid, amount=100_000)
    with pytest.raises(PostingInvalid, match="differ from the escrow"), world.tx() as tx:
        escrow.settle_escrow(tx, PostingKind.REFUND, community_id=cid, market_id=mid, payouts={alice: 99_999})
    freeze(world, "settlement_frozen")
    with pytest.raises(SettlementFrozen), world.tx() as tx:
        escrow.settle_escrow(tx, PostingKind.REFUND, community_id=cid, market_id=mid, payouts={alice: 100_000})
    world.owner.execute("UPDATE yapbet.system_flag SET active = false")
    with pytest.raises(InsufficientBalance), world.tx() as tx:
        pid2, _ = fx.prediction(tx, mid, cid, alice, "YES", 2_000_000)
        escrow.stake(tx, market_id=mid, community_id=cid, user_id=alice, prediction_id=pid2, amount=2_000_000)


# --- unclaimed --------------------------------------------------------------------------------------------------------


def test_unclaimed_sweep_and_claim(world: World) -> None:
    dave, dave_acc = member(world, 300_000)
    with pytest.raises(InvalidState), world.tx() as tx:  # no deletion request: nothing moves to unclaimed
        unclaimed.sweep_forfeit(tx, dave)
    with world.tx() as tx:
        fx.deletion_request(tx, dave)
    with pytest.raises(InvalidState), world.tx() as tx:  # CLOSING, remainder WITHDRAW: still nothing
        unclaimed.sweep_forfeit(tx, dave)
    # the database refuses the sweep without an acknowledged FORFEIT, even without the service
    with pytest.raises(LedgerRejected, match="FORFEIT"), translate_db_errors(), world.tx() as tx:
        post(tx, PostingKind.UNCLAIMED_SWEEP, naming.unclaimed_sweep(dave),
             [Entry(dave_acc, -300_000), Entry(world.accounts[AccountKind.UNCLAIMED], 300_000)], user_id=dave)  # fmt: skip
    with world.tx() as tx:
        fx.start_forfeit_grace(tx, dave)
    with world.tx() as tx:
        swept = unclaimed.sweep_forfeit(tx, dave)
    with world.tx() as tx:
        again = unclaimed.sweep_forfeit(tx, dave)
    assert swept is not None and again is not None and again.id == swept.id and not again.created
    assert world.balance(world.accounts[AccountKind.UNCLAIMED]) == 300_000 and world.balance(dave_acc) == 0
    erin, erin_acc = member(world)
    claim = uuid7()
    with pytest.raises(Forbidden), world.tx() as tx:
        unclaimed.grant_unclaimed_claim(tx, claim_id=claim, user_id=erin, amount=1, actor_user_id=erin, reason=REASON)
    with pytest.raises(InsufficientBalance), world.tx() as tx:
        unclaimed.grant_unclaimed_claim(tx, claim_id=claim, user_id=erin, amount=300_001, actor_user_id=world.operator,
                                        reason=REASON)  # fmt: skip
    freeze(world, "exposure_frozen")
    with pytest.raises(ExposureFrozen), world.tx() as tx:
        unclaimed.grant_unclaimed_claim(tx, claim_id=claim, user_id=erin, amount=1, actor_user_id=world.operator,
                                        reason=REASON)  # fmt: skip
    world.owner.execute("UPDATE yapbet.system_flag SET active = false")
    with world.tx() as tx:  # UNCLAIMED_CLAIM: a claim granted by the owner under D26′
        unclaimed.grant_unclaimed_claim(tx, claim_id=claim, user_id=erin, amount=300_000, actor_user_id=world.operator,
                                        reason=REASON)  # fmt: skip
    assert world.balance(erin_acc) == 300_000
    assert (
        world.scalar("SELECT kind FROM posting WHERE idempotency_key = %s", (naming.unclaimed_claim(claim),))
        == "UNCLAIMED_CLAIM"
    )


# --- grants -----------------------------------------------------------------------------------------------------------


def _claim(w: World, user: UUID, inviter: UUID) -> grants.GrantOutcome:
    with w.tx() as tx:
        return grants.claim_welcome_grant(tx, user_id=user, invitation_id=uuid4(), inviter_user_id=inviter)


def test_grants_eligibility_pause_and_final_refusals(world: World) -> None:
    fund(world, "GRANT_BUDGET", 1_000_000_000)
    inviter, _ = member(world)
    with world.tx() as tx:
        grants.publish_grant_policy(tx, created_by_user_id=world.operator, per_inviter_cap=1)
    a, a_acc = member(world)
    with pytest.raises(GrantUnavailable) as caught:
        _claim(world, inviter, inviter)  # one's own inviter
    assert caught.value.params["reason"] == "NOT_ELIGIBLE"
    closing, _ = member(world)
    with world.tx() as tx:
        fx.deletion_request(tx, closing)
    with pytest.raises(GrantUnavailable):
        _claim(world, closing, inviter)
    assert world.scalar("SELECT count(*) FROM welcome_grant") == 0
    with world.tx() as tx:  # paused: a temporary refusal, credited on a later claim once unpaused
        grants.publish_grant_policy(tx, created_by_user_id=world.operator, per_inviter_cap=1, paused=True)
    paused = _claim(world, a, inviter)
    assert paused.status is GrantStatus.REFUSED and paused.refusal_reason is GrantRefusalReason.PAUSED
    with world.tx() as tx:
        grants.publish_grant_policy(tx, created_by_user_id=world.operator, per_inviter_cap=1)
    credited = _claim(world, a, inviter)
    assert credited.status is GrantStatus.CREDITED and credited.grant_id == paused.grant_id
    assert world.balance(a_acc) == 100_000_000
    b, _ = member(world)
    capped = _claim(world, b, inviter)
    assert capped.refusal_reason is GrantRefusalReason.INVITER_CAP
    with world.tx() as tx:  # a higher cap later does not reopen a final refusal
        grants.publish_grant_policy(tx, created_by_user_id=world.operator, per_inviter_cap=5)
    assert _claim(world, b, inviter).status is GrantStatus.REFUSED
    c, _ = member(world)
    freeze(world, "exposure_frozen")
    with pytest.raises(ExposureFrozen):
        _claim(world, c, inviter)
    assert world.scalar("SELECT count(*) FROM welcome_grant WHERE user_id = %s", (c,)) == 0


def test_grant_caps_and_budget_are_enforced_by_the_database(world: World) -> None:
    fund(world, "GRANT_BUDGET", 150_000_000)
    with world.tx() as tx:
        grants.publish_grant_policy(tx, created_by_user_id=world.operator, daily_cap=1)
    inviter, _ = member(world)
    first, _ = member(world)
    assert _claim(world, first, inviter).status is GrantStatus.CREDITED
    second, second_acc = member(world)
    # without the service: a second CREDITED grant on the same UTC day is refused by welcome_grant_caps
    with pytest.raises(GuardRejected, match="daily cap"), translate_db_errors(), world.tx() as tx:
        tx.execute(
            """INSERT INTO welcome_grant (id, user_id, invitation_id, inviter_user_id, policy_version, amount, status, t,
                      credited_at) VALUES (%s, %s, %s, %s, 1, 100000000, 'CREDITED', yb_now(), yb_now())""",
            (uuid7(), second, uuid4(), inviter),
        )
    world.db.set_clock_offset(fx.noon_utc_offset(days=1))
    # the budget (50 YAP left) cannot be overdrawn: the balance CHECK refuses the posting
    with pytest.raises(InsufficientBalance), translate_db_errors(), world.tx() as tx:
        gid = uuid7()
        tx.execute(
            """INSERT INTO welcome_grant (id, user_id, invitation_id, inviter_user_id, policy_version, amount, status, t,
                      credited_at) VALUES (%s, %s, %s, %s, 1, 100000000, 'CREDITED', yb_now(), yb_now())""",
            (gid, second, uuid4(), inviter),
        )
        post(tx, PostingKind.GRANT, naming.grant(second),
             [Entry(world.accounts[AccountKind.GRANT_BUDGET], -100_000_000), Entry(second_acc, 100_000_000)],
             user_id=second, grant_id=gid)  # fmt: skip
    refused = _claim(world, second, inviter)
    assert refused.refusal_reason is GrantRefusalReason.BUDGET_EXHAUSTED
    # a credited grant is immutable
    with pytest.raises(GuardRejected), translate_db_errors(), world.tx() as tx:
        tx.execute("UPDATE welcome_grant SET amount = 1 WHERE user_id = %s", (first,))
    # a refused grant without a later claim stays refused; status ⇔ posting at commit
    with pytest.raises(GuardRejected, match="disagrees"), translate_db_errors(), world.tx() as tx:
        tx.execute("UPDATE welcome_grant SET status = 'CREDITED', refusal_reason = NULL, credited_at = yb_now() WHERE user_id = %s",
                   (second,))  # fmt: skip
