"""Freezes on the application side (yapbet.freeze.flags; accounting §7, §9.5; M1.2 contract §8): the operation table,
raise semantics, operator lift only after a passing run, and the database backstops (exposure postings at commit;
the signing guard is tested in gateway/tests/reconcile)."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from uuid import UUID, uuid4

import pytest
from psycopg_pool import ConnectionPool

from tests.support import factories as f
from tests.support.testdb import TestDatabase
from yapbet.db.errors import translate_db_errors
from yapbet.db.tx import transaction
from yapbet.errors import ExposureFrozen, Forbidden, InvalidState, SettlementFrozen, WithdrawalsPaused
from yapbet.freeze import flags
from yapbet.freeze.flags import FreezeCause, FreezeFlag, Operation
from yapbet.ledger import contracts, naming
from yapbet.ledger.accounts import bootstrap_singletons
from yapbet.ledger.contracts import AccountKind, PostingKind
from yapbet.ledger.posting import Entry, create_account, find_account, post

pytestmark = pytest.mark.db


def test_enumerations_mirror_the_ledger_contracts() -> None:
    assert {x.value for x in FreezeFlag} == {x.value for x in contracts.FreezeFlag}
    assert {x.value for x in FreezeCause} == {x.value for x in contracts.FreezeCause}
    assert set(flags.BLOCKING_FLAG) == set(Operation)


@pytest.mark.parametrize(
    ("operation", "flag", "error"),
    [
        (Operation.WITHDRAWAL_REQUEST, FreezeFlag.WITHDRAWALS_FROZEN, WithdrawalsPaused),
        (Operation.WITHDRAWAL_APPROVAL, FreezeFlag.WITHDRAWALS_FROZEN, WithdrawalsPaused),
        (Operation.WITHDRAWAL_SIGNING, FreezeFlag.WITHDRAWALS_FROZEN, WithdrawalsPaused),
        (Operation.DEPOSIT_RETURN, FreezeFlag.WITHDRAWALS_FROZEN, WithdrawalsPaused),
        (Operation.ANCHOR, FreezeFlag.WITHDRAWALS_FROZEN, WithdrawalsPaused),
        (Operation.TOP_UP_HOT, FreezeFlag.WITHDRAWALS_FROZEN, WithdrawalsPaused),
        (Operation.FEE_WAIVER, FreezeFlag.WITHDRAWALS_FROZEN, WithdrawalsPaused),
        (Operation.STAKE, FreezeFlag.EXPOSURE_FROZEN, ExposureFrozen),
        (Operation.CHALLENGE_LOCK, FreezeFlag.EXPOSURE_FROZEN, ExposureFrozen),
        (Operation.CHALLENGE_ACCEPT, FreezeFlag.EXPOSURE_FROZEN, ExposureFrozen),
        (Operation.GRANT, FreezeFlag.EXPOSURE_FROZEN, ExposureFrozen),
        (Operation.UNCLAIMED_CLAIM, FreezeFlag.EXPOSURE_FROZEN, ExposureFrozen),
        (Operation.SETTLEMENT, FreezeFlag.SETTLEMENT_FROZEN, SettlementFrozen),
        (Operation.REFUND, FreezeFlag.SETTLEMENT_FROZEN, SettlementFrozen),
    ],
)
def test_operation_table(db: TestDatabase, operation: Operation, flag: FreezeFlag, error: type[Exception]) -> None:
    with db.app() as conn:
        flags.check(conn, operation)  # nothing active
        flags.raise_freeze(conn, set(FreezeFlag) - {flag}, cause=FreezeCause.MANUAL, reason="other", set_by="t")
        flags.check(conn, operation)  # the other two flags do not block it
        flags.raise_freeze(conn, {flag}, cause=FreezeCause.MANUAL, reason="ops pause", set_by="t")
        with pytest.raises(error) as e:
            flags.check(conn, operation)
        assert e.value.params["flag"] == flag.value


@pytest.mark.parametrize(
    "operation",
    [Operation.DEPOSIT_INGEST, Operation.SUSPENSE_ATTRIBUTION, Operation.FINALISATION, Operation.CANCELLATION_RELEASE,
     Operation.CHALLENGE_RELEASE, Operation.SWEEP_TO_COLD, Operation.KEY_MIGRATION],
)  # fmt: skip
def test_operations_that_continue_while_everything_is_frozen(db: TestDatabase, operation: Operation) -> None:
    with db.app() as conn:
        flags.raise_freeze(conn, flags.ALL_FLAGS, cause=FreezeCause.INVARIANT, reason="Q9", set_by="invariant")
        flags.check(conn, operation)


def test_withdrawals_paused_reason_names_the_cause(db: TestDatabase) -> None:
    with db.app() as conn:
        flags.raise_freeze(conn, {FreezeFlag.WITHDRAWALS_FROZEN}, cause=FreezeCause.MANUAL, reason="x", set_by="t")
        with pytest.raises(WithdrawalsPaused) as e:
            flags.check(conn, Operation.WITHDRAWAL_REQUEST)
        assert e.value.params["reason"] == "OPERATOR_PAUSE"
    with db.owner() as owner:
        owner.execute("UPDATE yapbet.system_flag SET cause = 'RESERVE_SHORTFALL'")
    with db.app() as conn, pytest.raises(WithdrawalsPaused) as e:
        flags.check(conn, Operation.WITHDRAWAL_REQUEST)
    assert e.value.params["reason"] == "RECONCILIATION_FAILED"


def test_raise_never_weakens_and_replaces_only_a_stalled_cause(db: TestDatabase) -> None:
    with db.owner() as owner:  # the gateway's escalation (stands in for the gateway role)
        owner.execute(
            """INSERT INTO yapbet.system_flag (name, active, reason, cause, set_by)
               VALUES ('withdrawals_frozen', true, 'stalled', 'RECONCILE_STALLED', 'gateway'),
                      ('exposure_frozen', true, 'short', 'RESERVE_SHORTFALL', 'gateway')"""
        )
    with db.app() as conn:
        out = flags.raise_freeze(conn, flags.INVARIANT_FLAGS, cause=FreezeCause.INVARIANT, reason="Q1", set_by="inv")
        assert out[FreezeFlag.WITHDRAWALS_FROZEN].cause is FreezeCause.INVARIANT  # stalled → operator cause
        assert out[FreezeFlag.SETTLEMENT_FROZEN].cause is FreezeCause.INVARIANT
        state = flags.status(conn)
        assert state[FreezeFlag.EXPOSURE_FROZEN].cause is FreezeCause.RESERVE_SHORTFALL  # untouched
        assert flags.active(conn) == flags.ALL_FLAGS
        with pytest.raises(Forbidden):  # reserve causes are the gateway's
            flags.raise_freeze(conn, {FreezeFlag.SETTLEMENT_FROZEN}, cause=FreezeCause.RESERVE_SHORTFALL,
                               reason="x", set_by="app")  # fmt: skip


def _run(db: TestDatabase, kind: str, *, result: str | None, ok: bool | None, ago_s: int = 0) -> None:
    """A finished check run (owner stands in for the invariant job / the gateway)."""
    with db.owner() as owner:
        owner.execute(
            """INSERT INTO yapbet.invariant_check_run (id, kind, started_at, finished_at, ok, result, cut_height,
                      chain_balance, mirror_balance, explained_low, explained_high, run_trigger)
               VALUES (%s, %s, clock_timestamp() - make_interval(secs => %s), clock_timestamp(), %s, %s,
                       %s, %s, %s, %s, %s, 'SCHEDULED')""",
            (uuid4(), kind, ago_s, ok, result, *((1, 0, 0, 0, 0) if kind == "RESERVE" else (None,) * 5)),
        )


@pytest.fixture
def operator(db: TestDatabase) -> Iterator[UUID]:
    with db.app() as conn:
        yield f.create_staff(conn)


def test_lift_only_by_an_operator_after_a_passing_run_started_after_the_freeze(
    db: TestDatabase, operator: UUID
) -> None:
    with db.app() as conn:
        flags.raise_freeze(conn, {FreezeFlag.WITHDRAWALS_FROZEN}, cause=FreezeCause.MANUAL, reason="x", set_by="t")
        member = f.create_user(conn)
        with pytest.raises(Forbidden):
            flags.lift(conn, FreezeFlag.WITHDRAWALS_FROZEN, actor_user_id=member, reason="no")
        with pytest.raises(InvalidState) as e:  # no reserve run at all
            flags.lift(conn, FreezeFlag.WITHDRAWALS_FROZEN, actor_user_id=operator, reason="no run")
        assert e.value.params["why"] == ["NO_RESERVE_PASS_AFTER_FREEZE"]
    _run(db, "RESERVE", result="PASS", ok=True, ago_s=3600)  # started before the freeze: does not count
    with db.app() as conn, pytest.raises(InvalidState):
        flags.lift(conn, FreezeFlag.WITHDRAWALS_FROZEN, actor_user_id=operator, reason="old pass")
    _run(db, "RESERVE", result="INCONCLUSIVE", ok=None)  # the latest run must be the PASS
    with db.app() as conn, pytest.raises(InvalidState):
        flags.lift(conn, FreezeFlag.WITHDRAWALS_FROZEN, actor_user_id=operator, reason="not pass")
    _run(db, "RESERVE", result="PASS", ok=True)
    with db.app() as conn:
        lifted = flags.lift(conn, FreezeFlag.WITHDRAWALS_FROZEN, actor_user_id=operator, reason="checked")
        assert not lifted.active and lifted.set_by == f"operator:{operator}"
        assert flags.active(conn) == frozenset()
        with pytest.raises(InvalidState):  # not active any more
            flags.lift(conn, FreezeFlag.WITHDRAWALS_FROZEN, actor_user_id=operator, reason="again")


def test_invariant_freeze_also_needs_a_passing_invariant_run(db: TestDatabase, operator: UUID) -> None:
    with db.app() as conn:
        flags.raise_freeze(conn, flags.INVARIANT_FLAGS, cause=FreezeCause.INVARIANT, reason="Q9", set_by="inv")
    _run(db, "RESERVE", result="PASS", ok=True)
    with db.app() as conn, pytest.raises(InvalidState) as e:
        flags.lift(conn, FreezeFlag.SETTLEMENT_FROZEN, actor_user_id=operator, reason="r")
    assert e.value.params["why"] == ["NO_INVARIANT_PASS_AFTER_FREEZE"]
    with db.app() as conn:  # the app writes INVARIANT runs (stream A's job)
        conn.execute(
            """INSERT INTO invariant_check_run (id, kind, started_at, finished_at, ok, run_trigger)
               VALUES (%s, 'INVARIANT', clock_timestamp(), clock_timestamp(), true, 'MANUAL')""",
            (uuid4(),),
        )
        flags.lift(conn, FreezeFlag.SETTLEMENT_FROZEN, actor_user_id=operator, reason="both runs pass")


def test_a_failed_latest_invariant_run_blocks_every_lift(db: TestDatabase, operator: UUID) -> None:
    with db.app() as conn:
        flags.raise_freeze(conn, {FreezeFlag.EXPOSURE_FROZEN}, cause=FreezeCause.MANUAL, reason="x", set_by="t")
        conn.execute(
            """INSERT INTO invariant_check_run (id, kind, started_at, finished_at, ok, run_trigger)
               VALUES (%s, 'INVARIANT', clock_timestamp(), clock_timestamp(), false, 'MANUAL')""",
            (uuid4(),),
        )
    _run(db, "RESERVE", result="PASS", ok=True)
    with db.app() as conn, pytest.raises(InvalidState) as e:
        flags.lift(conn, FreezeFlag.EXPOSURE_FROZEN, actor_user_id=operator, reason="r")
    assert e.value.params["why"] == ["LATEST_INVARIANT_RUN_FAILED"]


def test_the_app_cannot_write_reserve_runs(db: TestDatabase) -> None:
    """check_run_writer_guard: RESERVE runs are the gateway's."""
    import psycopg  # noqa: PLC0415

    with db.app() as conn, pytest.raises(psycopg.errors.InsufficientPrivilege):
        conn.execute(
            """INSERT INTO invariant_check_run (id, kind, started_at, finished_at, ok, result, cut_height,
                      chain_balance, mirror_balance, explained_low, explained_high, run_trigger)
               VALUES (%s, 'RESERVE', now(), now(), true, 'PASS', 1, 0, 0, 0, 0, 'MANUAL')""",
            (uuid4(),),
        )


# --- the database backstop of the exposure freeze: a GRANT posting is rejected at commit -------------------------


@pytest.fixture
def funded_budget(db: TestDatabase, app_pool: ConnectionPool) -> Iterator[dict[str, Any]]:
    """A grant budget funded on chain (GRANT_BUDGET_FUNDING through chain_ingest) and a grant policy."""
    from yapbet.transfers.deposits.attribution import FundingConfig  # noqa: PLC0415
    from yapbet.transfers.deposits.ingest import run_once  # noqa: PLC0415

    faucet = f.tyap_address()
    with db.owner() as owner:
        reserve = f.setup_chain(owner)
        f.record_chain_tx(owner, sender=faucet, recipient=reserve.hot, amount=500_000_000, memo=b"grants")
    with transaction(app_pool, strict_lock_order=True) as tx:
        bootstrap_singletons(tx)
        staff = f.create_staff(tx)
        tx.execute(
            """INSERT INTO grant_policy (version, grant_amount, per_inviter_cap, daily_cap, created_by_user_id)
               VALUES (1, 100000000, 20, 20, %s)""",
            (staff,),
        )
    run_once(app_pool, FundingConfig(frozenset({faucet}), grant_memo=b"grants"), strict_lock_order=True)
    yield {"pool": app_pool, "inviter": staff}


def _grant(pool: ConnectionPool, inviter: UUID) -> None:
    with translate_db_errors(), transaction(pool, strict_lock_order=True) as tx:
        user = f.create_user(tx)
        member = create_account(tx, AccountKind.MEMBER, user)
        budget = find_account(tx, AccountKind.GRANT_BUDGET)
        assert budget is not None
        gid = uuid4()
        tx.execute(
            """INSERT INTO welcome_grant (id, user_id, invitation_id, inviter_user_id, policy_version, amount, status,
                      t, credited_at)
               VALUES (%s, %s, %s, %s, 1, 100000000, 'CREDITED', now(), now())""",
            (gid, user, uuid4(), inviter),
        )
        post(tx, PostingKind.GRANT, naming.grant(user), [Entry(budget, -100_000_000), Entry(member, 100_000_000)],
             user_id=user, grant_id=gid)  # fmt: skip


def test_exposure_freeze_rejects_a_grant_posting_at_commit(db: TestDatabase, funded_budget: dict[str, Any]) -> None:
    pool, inviter = funded_budget["pool"], funded_budget["inviter"]
    _grant(pool, inviter)  # not frozen: credited
    with db.app() as conn:
        flags.raise_freeze(conn, {FreezeFlag.EXPOSURE_FROZEN}, cause=FreezeCause.MANUAL, reason="x", set_by="t")
    with pytest.raises(ExposureFrozen):
        _grant(pool, inviter)  # the service would have checked first; the commit-time backstop refuses it anyway
    with db.app() as conn:
        assert conn.execute("SELECT count(*) FROM welcome_grant").fetchone() == (1,)
        assert conn.execute("SELECT balance FROM ledger_account WHERE kind = 'GRANT_BUDGET'").fetchone() == (
            400_000_000,
        )
