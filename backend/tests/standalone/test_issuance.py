"""Standalone issuance (docs/spec/standalone-contract.md §2, decisions D120 and D121): internal currency into the grant
budget only, under an immutable cap enforced by the database; operator, reason, audit, freeze rules; the concurrency of
two operators racing past the cap; the posting seal (chain postings refused in STANDALONE, issuance refused in BACKED);
the grant flow without account receipts."""

from __future__ import annotations

import threading
from typing import Any
from uuid import UUID, uuid7

import pytest

from tests.identity.flows import World
from tests.ledger import fixtures as fx
from tests.standalone.conftest import CAP, YAP
from tests.support import factories as f
from tests.support.testdb import TestDatabase
from yapbet.db.errors import translate_db_errors
from yapbet.db.tx import transaction
from yapbet.errors import (
    Forbidden,
    InvalidState,
    LedgerRejected,
    NotAvailableInMode,
    SettlementFrozen,
    ValidationFailed,
)
from yapbet.freeze import flags as freeze
from yapbet.ledger import issuance, operator
from yapbet.ledger.contracts import AccountKind, PostingKind
from yapbet.ledger.invariants import violations
from yapbet.ledger.posting import Entry, find_account, post

pytestmark = pytest.mark.db

REASON = "alpha issuance into the grant budget (test)"


def issue(world: World, amount: int, **kw: Any) -> issuance.IssuanceResult:
    with transaction(world.pool, strict_lock_order=True) as tx:
        return issuance.issue_internal_currency(
            tx, amount=amount, actor_user_id=kw.pop("actor", world.operator), reason=kw.pop("reason", REASON), **kw
        )


def balance(world: World, kind: AccountKind) -> int:
    return int(world.scalar("SELECT balance FROM ledger_account WHERE kind = %s", (kind.value,)))


def test_issuance_moves_internal_currency_from_the_contra_account_into_the_grant_budget(swd: World) -> None:
    done = issue(swd, 1_000 * YAP)
    assert (done.issued, done.issued_total, done.remaining_cap) == (1_000 * YAP, 1_000 * YAP, CAP - 1_000 * YAP)
    assert done.grant_budget_balance == 1_000 * YAP and done.created
    assert balance(swd, AccountKind.ISSUANCE) == -1_000 * YAP
    assert balance(swd, AccountKind.GRANT_BUDGET) == 1_000 * YAP
    row = swd.scalar("SELECT kind FROM posting WHERE id = %s", (done.posting_id,))
    assert row == "ISSUANCE_FUNDING"
    assert swd.scalar("SELECT count(*) FROM entry WHERE posting_id = %s", (done.posting_id,)) == 2
    event = swd.scalar("SELECT details FROM audit_event WHERE action = 'LEDGER_ISSUANCE'")
    assert event == {"amount": str(1_000 * YAP), "issued_total": str(1_000 * YAP), "cap": str(CAP)}
    # (the teardown verifies ACC-* and SA-1..SA-4 on this database)


def test_a_retry_with_the_same_id_changes_nothing(swd: World) -> None:
    iid = uuid7()
    first = issue(swd, 5 * YAP, issuance_id=iid)
    again = issue(swd, 5 * YAP, issuance_id=iid)
    assert again.posting_id == first.posting_id and not again.created
    assert balance(swd, AccountKind.GRANT_BUDGET) == 5 * YAP
    assert swd.scalar("SELECT count(*) FROM audit_event WHERE action = 'LEDGER_ISSUANCE'") == 1


def test_only_an_active_operator_with_a_reason_and_a_positive_amount_may_issue(swd: World) -> None:
    with transaction(swd.pool, strict_lock_order=True) as tx:
        moderator = f.create_staff(tx, role="MODERATOR")
        member = f.create_user(tx)
    for actor in (moderator, member):
        with pytest.raises(Forbidden):
            issue(swd, YAP, actor=actor)
    for amount in (0, -1, 2**63):
        with pytest.raises(ValidationFailed):
            issue(swd, amount)
    for reason in ("", "too short", "x" * 2001):
        with pytest.raises(ValidationFailed):
            issue(swd, YAP, reason=reason)
    assert balance(swd, AccountKind.ISSUANCE) == 0


def test_the_cap_is_exact_and_immutable(swd: World) -> None:
    issue(swd, CAP - 10)
    with pytest.raises(InvalidState) as caught:
        issue(swd, 11)
    assert caught.value.params == {"reason": "ISSUANCE_CAP_EXCEEDED"}
    done = issue(swd, 10)  # exactly the cap
    assert done.remaining_cap == 0 and balance(swd, AccountKind.ISSUANCE) == -CAP
    with pytest.raises(InvalidState):
        issue(swd, 1)
    # the cap is in the append-only mode record: nobody can raise it
    for stmt in ("UPDATE yapbet.deployment_mode_event SET issuance_cap = issuance_cap * 2",
                 "DELETE FROM yapbet.deployment_mode_event"):  # fmt: skip
        with pytest.raises(Exception, match=r"never updated|never deleted|not allowed"):
            swd.owner.execute(stmt)


def test_the_database_enforces_the_cap_for_a_service_that_forgot_to_check(swd: World) -> None:
    """A direct posting by the application role (bypassing ``issuance.py``) beyond the cap is refused at commit."""
    with swd.pool.connection() as conn:
        iss = find_account(conn, AccountKind.ISSUANCE)  # a read-only lookup
    assert iss is not None
    budget = swd.accounts[AccountKind.GRANT_BUDGET]
    with (
        pytest.raises(LedgerRejected, match="exceed the cap"),
        translate_db_errors(),
        transaction(swd.pool, strict_lock_order=True) as tx,
    ):
        post(tx, PostingKind.ISSUANCE_FUNDING, "direct:over", [Entry(iss, -(CAP + 1)), Entry(budget, CAP + 1)],
             actor_user_id=swd.operator, reason=REASON)  # fmt: skip
    with transaction(swd.pool, strict_lock_order=True) as tx:  # exactly the cap is fine
        post(tx, PostingKind.ISSUANCE_FUNDING, "direct:cap", [Entry(iss, -CAP), Entry(budget, CAP)],
             actor_user_id=swd.operator, reason=REASON)  # fmt: skip
    with (
        pytest.raises(LedgerRejected, match="exceed the cap"),
        translate_db_errors(),
        transaction(swd.pool, strict_lock_order=True) as tx,
    ):
        post(tx, PostingKind.ISSUANCE_FUNDING, "direct:one-more", [Entry(iss, -1), Entry(budget, 1)],
             actor_user_id=swd.operator, reason=REASON)  # fmt: skip


def test_two_operators_racing_past_the_cap_cannot_both_succeed(swd: World) -> None:
    with transaction(swd.pool, strict_lock_order=True) as tx:
        second = f.create_staff(tx)
    outcomes: list[str] = []
    barrier = threading.Barrier(2)

    def run(actor: UUID) -> None:
        barrier.wait()
        try:
            with translate_db_errors(), transaction(swd.pool, strict_lock_order=True) as tx:
                issuance.issue_internal_currency(tx, amount=CAP * 6 // 10, actor_user_id=actor, reason=REASON)
            outcomes.append("ok")
        except (InvalidState, LedgerRejected) as exc:
            outcomes.append(type(exc).__name__)

    threads = [threading.Thread(target=run, args=(a,)) for a in (swd.operator, second)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(outcomes)[0] == "InvalidState" or "LedgerRejected" in outcomes
    assert outcomes.count("ok") == 1
    assert balance(swd, AccountKind.ISSUANCE) == -(CAP * 6 // 10)


def test_a_failing_ledger_issues_nothing_more_but_a_manual_freeze_does_not_stop_the_owner(swd: World) -> None:
    with transaction(swd.pool, strict_lock_order=True) as tx:
        freeze.raise_freeze(tx, {freeze.FreezeFlag.SETTLEMENT_FROZEN}, cause=freeze.FreezeCause.MANUAL, reason="drill",
                            set_by="test")  # fmt: skip
    assert issue(swd, YAP).created  # a manual freeze: the owner's remedy stays available
    swd.owner.execute("UPDATE yapbet.system_flag SET cause = 'INVARIANT' WHERE name = 'settlement_frozen'")
    with pytest.raises(SettlementFrozen) as caught:
        issue(swd, YAP)
    assert caught.value.params["cause"] == "INVARIANT"
    assert balance(swd, AccountKind.ISSUANCE) == -YAP
    swd.owner.execute("UPDATE yapbet.system_flag SET active = false WHERE name = 'settlement_frozen'")


def test_issuance_does_not_exist_in_a_backed_deployment(db: TestDatabase) -> None:
    """Service: ``NOT_AVAILABLE_IN_MODE``; database backstop: a posting of the kind (with an ISSUANCE account planted by
    the owner) is refused by ``posting_check``."""
    from yapbet.db.pool import open_pool  # noqa: PLC0415
    from yapbet.ledger.posting import create_account, ensure_singleton_accounts  # noqa: PLC0415

    pool = open_pool(db.target("app"), max_size=2, wait=True)
    try:
        with transaction(pool, strict_lock_order=True) as tx:
            accounts = ensure_singleton_accounts(tx)
            op = f.create_staff(tx)
        with pytest.raises(NotAvailableInMode) as caught, transaction(pool, strict_lock_order=True) as tx:
            issuance.issue_internal_currency(tx, amount=YAP, actor_user_id=op, reason=REASON)
        assert caught.value.params == {"reason": "NOT_AVAILABLE_IN_MODE", "mode": "YAPCHAIN_BACKED",
                                       "capability": "issuance"}  # fmt: skip
        with transaction(pool, strict_lock_order=True) as tx:
            iss = create_account(tx, AccountKind.ISSUANCE)
        with pytest.raises(LedgerRejected, match="no issuance in a YAPCHAIN_BACKED"), translate_db_errors(), \
                transaction(pool, strict_lock_order=True) as tx:  # fmt: skip
            post(tx, PostingKind.ISSUANCE_FUNDING, "backed:issue", [Entry(iss, -1), Entry(accounts[AccountKind.GRANT_BUDGET], 1)],
                 actor_user_id=op, reason=REASON)  # fmt: skip
        with db.app() as conn:  # BK-1 sees the planted account
            found = violations(conn, ["BK-1"])
        assert set(found) == {"BK-1"}
    finally:
        pool.close()


def test_chain_postings_do_not_exist_in_a_standalone_deployment(swd: World) -> None:
    """A chain fact planted by the owner (the gateway's table) cannot reach the ledger: the seal refuses the funding
    posting, and SA-1 reports the stray chain rows."""
    issue(swd, 10 * YAP)
    with transaction(swd.pool, strict_lock_order=True) as tx:  # equity to debit (the funding shape of a deposit)
        operator.operator_transfer(tx, source=AccountKind.GRANT_BUDGET, target=AccountKind.OPERATOR_EQUITY,
                                   amount=5 * YAP, actor_user_id=swd.operator, reason=REASON)  # fmt: skip
    reserve_hot = f.tyap_address()
    # a chain_tx normally needs a reserve address (none can exist here): the owner disables that guard for the drill
    swd.owner.execute("ALTER TABLE yapbet.chain_tx DISABLE TRIGGER chain_tx_guard")
    swd.owner.execute("ALTER TABLE yapbet.deposit DISABLE TRIGGER deposit_guard")
    yap_tx = f.record_chain_tx(swd.owner, sender=f.tyap_address(), recipient=reserve_hot, amount=YAP)
    with transaction(swd.pool, strict_lock_order=True) as tx:
        did = fx.deposit(tx, yap_tx, purpose="GRANT_BUDGET", status="SEEN")
    with pytest.raises(LedgerRejected, match="chain postings do not exist in a STANDALONE"), \
            translate_db_errors(), transaction(swd.pool, strict_lock_order=True) as tx:  # fmt: skip
        accounts = {k: find_account(tx, k) for k in (AccountKind.GRANT_BUDGET, AccountKind.OPERATOR_EQUITY)}
        # the shape a deposit funding would have; a STANDALONE deployment has no reserve, so use the equity account
        post(tx, PostingKind.GRANT_BUDGET_FUNDING, "fake:funding",
             [Entry(accounts[AccountKind.OPERATOR_EQUITY], -1), Entry(accounts[AccountKind.GRANT_BUDGET], 1)],
             deposit_id=did, yap_tx_id=yap_tx)  # fmt: skip
    swd.check_invariants_at_teardown = False
    found = violations(swd.owner, ["SA-1"])
    assert set(found) == {"SA-1"} and found["SA-1"].count >= 2  # the chain_tx and the deposit row


def test_record_reserve_loss_is_refused_without_a_reserve(swd: World) -> None:
    with pytest.raises(NotAvailableInMode), transaction(swd.pool, strict_lock_order=True) as tx:
        operator.record_reserve_loss(tx, yap_tx_id=b"\x00" * 32, debit=AccountKind.OPERATOR_EQUITY,
                                     actor_user_id=swd.operator, reason=REASON)  # fmt: skip


def test_corrections_name_the_standalone_way_to_fund_equity(swd: World) -> None:
    from yapbet.errors import InsufficientBalance  # noqa: PLC0415
    from yapbet.ledger import corrections  # noqa: PLC0415

    with transaction(swd.pool, strict_lock_order=True) as tx:
        member = f.create_user(tx)
    with (
        pytest.raises(InsufficientBalance, match="OPERATOR_TRANSFER"),
        transaction(swd.pool, strict_lock_order=True) as tx,
    ):
        corrections.create_correction(tx, user_id=member, amount=YAP, reason="x" * 30, incident_ref="INC-1",
                                      created_by_user_id=swd.operator)  # fmt: skip


def test_equity_is_funded_from_the_grant_budget_by_an_operator_transfer(swd: World) -> None:
    issue(swd, 100 * YAP)
    with transaction(swd.pool, strict_lock_order=True) as tx:
        operator.operator_transfer(tx, source=AccountKind.GRANT_BUDGET, target=AccountKind.OPERATOR_EQUITY,
                                   amount=40 * YAP, actor_user_id=swd.operator, reason=REASON)  # fmt: skip
    assert balance(swd, AccountKind.OPERATOR_EQUITY) == 40 * YAP and balance(swd, AccountKind.GRANT_BUDGET) == 60 * YAP


def test_an_issuance_funding_with_a_wrong_shape_is_refused_at_commit(swd: World) -> None:
    """The shape of the new kind is enforced by the database: ``ISSUANCE → GRANT_BUDGET`` and nothing else."""
    with swd.pool.connection() as conn:
        iss, budget = find_account(conn, AccountKind.ISSUANCE), swd.accounts[AccountKind.GRANT_BUDGET]
    equity, fees = swd.accounts[AccountKind.OPERATOR_EQUITY], swd.accounts[AccountKind.OPERATOR_FEES]
    with transaction(swd.pool, strict_lock_order=True) as tx:  # something to debit in the wrong shapes
        post(tx, PostingKind.ISSUANCE_FUNDING, "shape:seed", [Entry(iss, -50), Entry(budget, 50)],
             actor_user_id=swd.operator, reason=REASON)  # fmt: skip
    with transaction(swd.pool, strict_lock_order=True) as tx:
        operator.operator_transfer(tx, source=AccountKind.GRANT_BUDGET, target=AccountKind.OPERATOR_EQUITY, amount=20,
                                   actor_user_id=swd.operator, reason=REASON)  # fmt: skip
    wrong = {
        "to equity, not the budget": [Entry(iss, -1), Entry(equity, 1)],
        "from the budget": [Entry(budget, -1), Entry(fees, 1)],
        "from equity into the issuance account": [Entry(equity, -1), Entry(iss, 1)],
        "a third entry": [Entry(iss, -2), Entry(budget, 1), Entry(fees, 1)],
    }
    for label, entries in wrong.items():
        with pytest.raises(LedgerRejected, match="invalid shape"), translate_db_errors(), \
                transaction(swd.pool, strict_lock_order=True) as tx:  # fmt: skip
            post(tx, PostingKind.ISSUANCE_FUNDING, f"shape:{label}", entries, actor_user_id=swd.operator,
                 reason=REASON)  # fmt: skip
    assert balance(swd, AccountKind.ISSUANCE) == -50


def _direct_issuance(world: World, actor: UUID, key: str) -> None:
    """A direct ``ISSUANCE_FUNDING`` posting by the application role (what a buggy or hostile service could do)."""
    with world.pool.connection() as conn:
        iss = find_account(conn, AccountKind.ISSUANCE)
    assert iss is not None
    budget = world.accounts[AccountKind.GRANT_BUDGET]
    with transaction(world.pool, strict_lock_order=True) as tx:
        post(tx, PostingKind.ISSUANCE_FUNDING, key, [Entry(iss, -5), Entry(budget, 5)], actor_user_id=actor,
             reason=REASON)  # fmt: skip


def test_the_database_requires_an_operator_grant_valid_at_the_posting_time(swd: World) -> None:
    """The actor of an ``ISSUANCE_FUNDING`` holds an OPERATOR ``staff_grant`` granted and not yet revoked at the posting
    time (like ``correction_operator_check``, but time-aware)."""
    with transaction(swd.pool, strict_lock_order=True) as tx:
        member = f.create_user(tx)  # no staff grant at all
        moderator = f.create_staff(tx, role="MODERATOR")  # the wrong role
        ex_operator = f.create_staff(tx)
        future = f.create_staff(tx)
        tx.execute("UPDATE staff_grant SET revoked_at = yb_now() WHERE user_id = %s", (ex_operator,))
    swd.owner.execute("UPDATE yapbet.staff_grant SET granted_at = now() + interval '1 hour' WHERE user_id = %s",
                      (future,))  # fmt: skip
    for label, actor in (("member", member), ("moderator", moderator), ("revoked", ex_operator), ("future", future)):
        with (
            pytest.raises(LedgerRejected, match="no OPERATOR grant valid at the posting time"),
            translate_db_errors(),
        ):
            _direct_issuance(swd, actor, f"op:{label}")
    assert balance(swd, AccountKind.ISSUANCE) == 0
    _direct_issuance(swd, swd.operator, "op:active")  # the active operator is accepted
    assert balance(swd, AccountKind.ISSUANCE) == -5
