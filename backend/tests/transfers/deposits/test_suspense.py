"""Suspense deposits: staff attribution, returns through stream B's obligation API, cancellation, finalisation
(state machines §11.1, §11.3; accounting §4.3, §9.3; vectors LED-02, LED-03, LED-24; T-CONC-27, T-CONC-34)."""

from __future__ import annotations

import threading
from uuid import UUID

import pytest

from tests.support import factories as f
from tests.transfers.deposits.conftest import (
    World,
    gateway_attempt,
    gateway_execute,
    gateway_prove_not_executed,
)
from yapbet.errors import Forbidden, InvalidState, WithdrawalsPaused, YapbetError
from yapbet.freeze import flags
from yapbet.ledger import naming
from yapbet.transfers.deposits import suspense

pytestmark = pytest.mark.db


def _suspense(world: World, amount: int = 5_000_000) -> tuple[UUID, bytes]:
    tx = world.arrive(amount)
    world.ingest()
    dep = world.deposit(tx)
    assert dep is not None and dep[1] == "SUSPENSE"
    return dep[0], tx


def test_staff_attribution_credits_once(world: World) -> None:
    """LED-02: SUSPENSE → CREDITED with DEPOSIT_CREDIT suspense → member; a second attribution is refused."""
    did, tx = _suspense(world)
    bob = world.user()
    suspense.attribute(world.pool, did, user_id=bob, staff_user_id=world.operator)
    assert world.deposit(tx)[1:4] == ("CREDITED", "MEMBER", bob)  # type: ignore[index]
    key = naming.deposit_attribution(tx)
    assert world.entries(key) == {"SUSPENSE_DEPOSIT": -5_000_000, f"MEMBER:{bob}": 5_000_000}
    assert world.scalar("SELECT attributed_by_user_id FROM deposit WHERE id = %s", did) == world.operator
    with pytest.raises(InvalidState):
        suspense.attribute(world.pool, did, user_id=bob, staff_user_id=world.operator)
    assert world.balance("MEMBER", bob) == 5_000_000 and world.balance("SUSPENSE_DEPOSIT") == 0
    assert world.scalar("SELECT count(*) FROM audit_event WHERE action = 'STAFF_DEPOSIT_ATTRIBUTED'") == 1


def test_attribution_needs_an_operator_and_a_live_account(world: World) -> None:
    did, _ = _suspense(world)
    member = world.user()
    with pytest.raises(Forbidden):
        suspense.attribute(world.pool, did, user_id=member, staff_user_id=member)


def test_return_is_finalised_from_the_executed_transaction(world: World) -> None:
    """LED-03: return 4 999 000 + fee 1 000; at FINAL: RETURNED and DEPOSIT_RETURN; 1 000 yip dust cannot be
    returned (NET_TOO_SMALL) and stays in suspense."""
    did, tx = _suspense(world)
    dust, _ = _suspense(world, 1_000)
    oid = suspense.request_return(world.pool, did, staff_user_id=world.operator)
    terms = world.rows("SELECT key, recipient, amount, max_fee, sender FROM chain_obligation WHERE id = %s", oid)[0]
    sender = world.scalar("SELECT sender FROM chain_tx WHERE yap_tx_id = %s", tx)
    assert terms == (naming.deposit_return_obligation(tx, 1), sender, 4_999_000, 1_000, world.reserve.hot)
    with pytest.raises(InvalidState) as e:
        suspense.request_return(world.pool, dust, staff_user_id=world.operator)
    assert e.value.params["reason"] == "NET_TOO_SMALL"
    with pytest.raises(InvalidState):  # one open return per deposit
        suspense.request_return(world.pool, did, staff_user_id=world.operator)
    intent, ret_tx = gateway_attempt(world, oid)
    assert world.ingest().returns_finalised == 0  # signed, not executed: no ledger move (accounting §9.3)
    gateway_execute(world, intent, ret_tx)
    assert world.ingest().returns_finalised == 1
    assert world.deposit(tx)[1] == "RETURNED"  # type: ignore[index]
    assert world.entries(naming.deposit_return(tx)) == {
        "SUSPENSE_DEPOSIT": -5_000_000, "CHAIN_RESERVE": 4_999_000, "NETWORK_FEES": 1_000}  # fmt: skip
    assert world.balance("SUSPENSE_DEPOSIT") == 1_000  # the dust
    assert world.ingest().returns_finalised == 0  # once


def test_return_cancel_before_signing_releases_at_once(world: World) -> None:
    did, tx = _suspense(world)
    suspense.request_return(world.pool, did, staff_user_id=world.operator)
    assert suspense.cancel_return(world.pool, did, staff_user_id=world.operator).value == "CANCELLED"
    bob = world.user()
    suspense.attribute(world.pool, did, user_id=bob, staff_user_id=world.operator)  # allowed after CANCELLED
    assert world.balance("MEMBER", bob) == 5_000_000
    # a new return after a cancellation would get the next key
    assert world.scalar("SELECT key FROM chain_obligation") == naming.deposit_return_obligation(tx, 1)


def test_return_cancel_with_a_signed_attempt_waits_for_the_proof(world: World) -> None:
    """LED-24 / T-CONC-34: CANCEL_REQUESTED blocks attribution until the proof; then CANCELLED and the attribution
    succeeds once."""
    did, tx = _suspense(world)
    oid = suspense.request_return(world.pool, did, staff_user_id=world.operator)
    intent, _ = gateway_attempt(world, oid)
    assert suspense.cancel_return(world.pool, did, staff_user_id=world.operator).value == "CANCEL_REQUESTED"
    bob = world.user()
    with pytest.raises(InvalidState) as e:
        suspense.attribute(world.pool, did, user_id=bob, staff_user_id=world.operator)
    assert e.value.params["reason"] == "AMBIGUOUS_OBLIGATION"
    assert world.ingest().cancellations_completed == 0  # no proof yet
    gateway_prove_not_executed(world, intent)
    assert world.ingest().cancellations_completed == 1
    assert world.scalar("SELECT cancel_state FROM chain_obligation WHERE id = %s", oid) == "CANCELLED"
    suspense.attribute(world.pool, did, user_id=bob, staff_user_id=world.operator)
    assert world.deposit(tx)[1] == "CREDITED" and world.balance("MEMBER", bob) == 5_000_000  # type: ignore[index]


def test_return_that_executes_despite_the_cancel_is_final(world: World) -> None:
    """T-CONC-34 other branch: the return executes: RETURNED; the attribution is rejected for good."""
    did, tx = _suspense(world)
    oid = suspense.request_return(world.pool, did, staff_user_id=world.operator)
    intent, ret = gateway_attempt(world, oid)
    suspense.cancel_return(world.pool, did, staff_user_id=world.operator)
    gateway_execute(world, intent, ret)
    world.ingest()
    assert world.deposit(tx)[1] == "RETURNED"  # type: ignore[index]
    with pytest.raises(InvalidState):
        suspense.attribute(world.pool, did, user_id=world.user(), staff_user_id=world.operator)


def test_attribution_and_return_race_one_wins(world: World) -> None:
    """T-CONC-27: the deposit row lock serialises them; the loser gets INVALID_STATE; the DB rejects an attribution
    while a return is open."""
    for _ in range(5):
        did, _ = _suspense(world)
        bob = world.user()
        barrier = threading.Barrier(2)
        results: dict[str, BaseException | None] = {}

        def run(
            name: str, fn: object, barrier: threading.Barrier = barrier, results: dict[str, object] = results
        ) -> None:
            barrier.wait()
            try:
                fn()  # type: ignore[operator]
                results[name] = None
            except YapbetError as e:
                results[name] = e

        a = threading.Thread(target=run, args=("attr", lambda d=did, b=bob: suspense.attribute(
            world.pool, d, user_id=b, staff_user_id=world.operator)))  # fmt: skip
        r = threading.Thread(target=run, args=("ret", lambda d=did: suspense.request_return(
            world.pool, d, staff_user_id=world.operator)))  # fmt: skip
        a.start(), r.start()
        a.join(), r.join()
        winners = [k for k, v in results.items() if v is None]
        assert len(winners) == 1, results
        loser = next(v for v in results.values() if v is not None)
        assert isinstance(loser, InvalidState)
        status = world.scalar("SELECT status FROM deposit WHERE id = %s", did)
        has_return = world.scalar("SELECT count(*) FROM chain_obligation WHERE deposit_id = %s", did)
        assert (status, has_return) in (("CREDITED", 0), ("SUSPENSE", 1))


def test_returns_are_frozen_with_withdrawals(world: World) -> None:
    did, _ = _suspense(world)
    with world.tx() as tx:
        flags.raise_freeze(tx, {flags.FreezeFlag.WITHDRAWALS_FROZEN}, cause=flags.FreezeCause.MANUAL,
                           reason="ops", set_by="test")  # fmt: skip
    with pytest.raises(WithdrawalsPaused):
        suspense.request_return(world.pool, did, staff_user_id=world.operator)
    bob = world.user()
    suspense.attribute(world.pool, did, user_id=bob, staff_user_id=world.operator)  # continues while frozen


def test_attribution_to_a_deleted_account_is_refused(world: World) -> None:
    did, _ = _suspense(world)
    gone = world.user()
    with world.db.owner() as owner:
        owner.execute(
            "UPDATE yapbet.app_user SET status = 'DELETED', erased_at = now(), email = NULL, display_name = NULL "
            "WHERE id = %s",
            (gone,),
        )
    with pytest.raises(InvalidState):
        suspense.attribute(world.pool, did, user_id=gone, staff_user_id=world.operator)
    assert f.CHAIN_ID
