"""D56 (owner, 2026-12-02): retryable welcome-grant refusals.

A grant refused because grants are paused, the daily cap is reached or the budget is temporarily exhausted — or a
claim that failed for a transient technical reason — stays claimable later. A per-inviter-cap refusal is final. A
successful grant is never issued twice. A deferred claim is not a liability: no posting, no reserved balance, no
change to the grant budget. Every retry re-evaluates eligibility, caps, budget and the freeze state atomically.
"""

from __future__ import annotations

from uuid import UUID, uuid4

import pytest

from tests.ledger import fixtures as fx
from tests.ledger.conftest import World
from tests.ledger.test_ledger_services import freeze, fund, member
from yapbet.errors import ExposureFrozen
from yapbet.ledger import grants
from yapbet.ledger.contracts import AccountKind, GrantRefusalReason, GrantStatus

pytestmark = pytest.mark.db

AMOUNT = 100_000_000  # 100 YAP (grant policy v1)


def _claim(w: World, user: UUID, inviter: UUID) -> grants.GrantOutcome:
    with w.tx() as tx:
        return grants.claim_welcome_grant(tx, user_id=user, invitation_id=uuid4(), inviter_user_id=inviter)


def _postings_for(w: World, user: UUID) -> int:
    return int(w.scalar("SELECT count(*) FROM posting WHERE kind = 'GRANT' AND user_id = %s", (user,)))


def _assert_no_liability(w: World, user: UUID, user_acc: UUID, budget_before: int) -> None:
    """A deferred claim creates no posting, no member balance and no reservation of budget."""
    assert _postings_for(w, user) == 0
    assert w.balance(user_acc) == 0
    assert w.balance(w.accounts[AccountKind.GRANT_BUDGET]) == budget_before


def test_d56_daily_cap_refusal_is_credited_on_a_later_eligible_day(world: World) -> None:
    fund(world, "GRANT_BUDGET", 10 * AMOUNT)
    with world.tx() as tx:
        grants.publish_grant_policy(tx, created_by_user_id=world.operator, daily_cap=1)
    inviter, _ = member(world)
    first, _ = member(world)
    assert _claim(world, first, inviter).status is GrantStatus.CREDITED
    second, second_acc = member(world)
    budget = world.balance(world.accounts[AccountKind.GRANT_BUDGET])
    refused = _claim(world, second, inviter)
    assert refused.status is GrantStatus.REFUSED and refused.refusal_reason is GrantRefusalReason.DAILY_CAP
    _assert_no_liability(world, second, second_acc, budget)
    again = _claim(world, second, inviter)  # same day: still refused, same row, nothing posted
    assert again.status is GrantStatus.REFUSED and again.grant_id == refused.grant_id
    _assert_no_liability(world, second, second_acc, budget)
    world.db.set_clock_offset(fx.noon_utc_offset(days=1))  # the next UTC day (controlled test clock)
    credited = _claim(world, second, inviter)
    assert credited.status is GrantStatus.CREDITED and credited.grant_id == refused.grant_id
    assert world.balance(second_acc) == AMOUNT and _postings_for(world, second) == 1


def test_d56_budget_exhaustion_is_credited_after_the_budget_is_funded(world: World) -> None:
    fund(world, "GRANT_BUDGET", AMOUNT // 2)  # less than one grant
    with world.tx() as tx:
        grants.publish_grant_policy(tx, created_by_user_id=world.operator)
    inviter, _ = member(world)
    user, user_acc = member(world)
    budget = world.balance(world.accounts[AccountKind.GRANT_BUDGET])
    refused = _claim(world, user, inviter)
    assert refused.refusal_reason is GrantRefusalReason.BUDGET_EXHAUSTED
    _assert_no_liability(world, user, user_acc, budget)
    fund(world, "GRANT_BUDGET", AMOUNT)  # real funding arrives (GRANT_BUDGET_FUNDING)
    credited = _claim(world, user, inviter)
    assert credited.status is GrantStatus.CREDITED and credited.grant_id == refused.grant_id
    assert world.balance(user_acc) == AMOUNT
    assert world.balance(world.accounts[AccountKind.GRANT_BUDGET]) == budget + AMOUNT - AMOUNT


def test_d56_transient_failure_leaves_nothing_and_a_retry_credits_once(world: World) -> None:
    fund(world, "GRANT_BUDGET", 5 * AMOUNT)
    with world.tx() as tx:
        grants.publish_grant_policy(tx, created_by_user_id=world.operator)
    inviter, _ = member(world)
    user, user_acc = member(world)
    budget = world.balance(world.accounts[AccountKind.GRANT_BUDGET])

    class TransientError(Exception):
        pass

    with pytest.raises(TransientError), world.tx() as tx:  # the claim's work is done, then the transaction fails
        outcome = grants.claim_welcome_grant(tx, user_id=user, invitation_id=uuid4(), inviter_user_id=inviter)
        assert outcome.status is GrantStatus.CREDITED
        raise TransientError("connection lost before commit")
    assert world.scalar("SELECT count(*) FROM welcome_grant WHERE user_id = %s", (user,)) == 0
    _assert_no_liability(world, user, user_acc, budget)
    credited = _claim(world, user, inviter)
    assert credited.status is GrantStatus.CREDITED
    assert world.balance(user_acc) == AMOUNT and _postings_for(world, user) == 1


def test_d56_retry_reevaluates_the_freeze_and_a_credited_grant_is_never_issued_twice(world: World) -> None:
    fund(world, "GRANT_BUDGET", 5 * AMOUNT)
    with world.tx() as tx:
        grants.publish_grant_policy(tx, created_by_user_id=world.operator, paused=True)
    inviter, _ = member(world)
    user, user_acc = member(world)
    assert _claim(world, user, inviter).refusal_reason is GrantRefusalReason.PAUSED
    with world.tx() as tx:
        grants.publish_grant_policy(tx, created_by_user_id=world.operator)
    freeze(world, "exposure_frozen")  # unpaused, but frozen: the retry is re-evaluated and refused
    with pytest.raises(ExposureFrozen):
        _claim(world, user, inviter)
    assert world.balance(user_acc) == 0 and _postings_for(world, user) == 0
    world.owner.execute("UPDATE yapbet.system_flag SET active = false")
    credited = _claim(world, user, inviter)
    assert credited.status is GrantStatus.CREDITED
    for _ in range(3):  # idempotent: further claims return the same decision unchanged
        again = _claim(world, user, inviter)
        assert again.status is GrantStatus.CREDITED and again.grant_id == credited.grant_id and not again.changed
    assert world.balance(user_acc) == AMOUNT and _postings_for(world, user) == 1


def test_d56_inviter_cap_refusal_stays_final(world: World) -> None:
    fund(world, "GRANT_BUDGET", 5 * AMOUNT)
    with world.tx() as tx:
        grants.publish_grant_policy(tx, created_by_user_id=world.operator, per_inviter_cap=1)
    inviter, _ = member(world)
    first, _ = member(world)
    assert _claim(world, first, inviter).status is GrantStatus.CREDITED
    second, second_acc = member(world)
    refused = _claim(world, second, inviter)
    assert refused.refusal_reason is GrantRefusalReason.INVITER_CAP
    world.db.set_clock_offset(fx.noon_utc_offset(days=1))
    with world.tx() as tx:
        grants.publish_grant_policy(tx, created_by_user_id=world.operator, per_inviter_cap=5)
    still = _claim(world, second, inviter)
    assert still.status is GrantStatus.REFUSED and still.refusal_reason is GrantRefusalReason.INVITER_CAP
    assert world.balance(second_acc) == 0 and _postings_for(world, second) == 0
