"""The invariant job (accounting §7; contract §5): every query returns nothing on a correct state and detects a
deliberately broken one; failures are recorded with the freezes in one transaction (T-CRASH-11).

Broken states are built in the test database as the owner — with the guarding trigger disabled (or the CHECK
dropped) where the database would refuse the write, exactly as T-CRASH-11 prescribes; where no guard exists (the
invariant is only checked by the job) the state is built through ordinary writes.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from uuid import UUID, uuid7

import psycopg
import pytest
from yapbet_canonical import compute_settlement

from tests.ledger import fixtures as fx
from tests.ledger.conftest import World
from tests.ledger.test_ledger_shapes import Refs, build_refs
from tests.support import factories as f
from yapbet.db.tx import Tx
from yapbet.ledger import boundary, escrow, naming
from yapbet.ledger.contracts import AccountKind, PostingKind
from yapbet.ledger.invariants import QUERIES, run_invariant_check, violations
from yapbet.ledger.posting import Entry, post

pytestmark = pytest.mark.db

REASON = "an operator decision with a reason (test)"


@contextmanager
def owner_with(w: World, *disabled: tuple[str, str]) -> Iterator[Any]:
    """An owner transaction with the named ``(table, trigger)`` pairs disabled for its duration."""
    o = w.owner
    for table, trigger in disabled:
        o.execute(f"ALTER TABLE yapbet.{table} DISABLE TRIGGER {trigger}")
    try:
        with o.transaction():
            yield o
    finally:
        for table, trigger in disabled:
            o.execute(f"ALTER TABLE yapbet.{table} ENABLE TRIGGER {trigger}")


def raw_posting(o: Any, kind: str, entries: list[tuple[UUID, int]], **refs: Any) -> UUID:
    pid = uuid7()
    cols = ", ".join(["id", "kind", "idempotency_key", "t", *refs])
    marks = ", ".join(["%s", "%s", "%s", "now()"] + ["%s"] * len(refs))
    o.execute(f"INSERT INTO yapbet.posting ({cols}) VALUES ({marks})", (pid, kind, f"broken:{pid}", *refs.values()))
    for acc, amount in entries:
        o.execute("INSERT INTO yapbet.entry (posting_id, account_id, amount) VALUES (%s, %s, %s)", (pid, acc, amount))
    return pid


def found(w: World, acc: str | None = None) -> dict[str, Any]:
    with w.pool.connection() as conn, conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        return violations(conn, None if acc is None else [acc])


@pytest.fixture
def base(world: World) -> Refs:
    """A correct state touching every table the queries read; no violation anywhere."""
    refs = build_refs(world)
    assert found(world) == {}
    world.check_invariants_at_teardown = False  # every test here breaks the ledger on purpose
    return refs


def acct(w: World, kind: AccountKind) -> UUID:
    return w.accounts[kind]


def _break_acc1(w: World, r: Refs) -> None:
    with owner_with(w, ("ledger_account", "ledger_account_guard")) as o:
        o.execute("UPDATE yapbet.ledger_account SET balance = balance + 1 WHERE id = %s", (r.alice_acc,))


def _break_acc2(w: World, r: Refs) -> None:
    with owner_with(w, ("posting", "posting_balanced")) as o:
        raw_posting(o, "OPERATOR_TRANSFER", [(acct(w, AccountKind.CHAIN_RESERVE), -1), (acct(w, AccountKind.OPERATOR_EQUITY), 1)],
                    actor_user_id=w.operator, reason=REASON)  # fmt: skip


def _break_acc3(w: World, r: Refs) -> None:
    with owner_with(w, ("posting", "posting_balanced")) as o:
        raw_posting(o, "OPERATOR_TRANSFER", [(acct(w, AccountKind.OPERATOR_EQUITY), -1)], actor_user_id=w.operator,
                    reason=REASON)  # fmt: skip


def _break_acc4(w: World, r: Refs) -> None:
    o = w.owner
    names = [
        row[0]
        for row in o.execute(
            """SELECT conname FROM pg_constraint WHERE conrelid = 'yapbet.ledger_account'::regclass AND contype = 'c'
                  AND pg_get_constraintdef(oid) LIKE '%balance%'"""
        ).fetchall()
    ]
    with owner_with(w, ("ledger_account", "ledger_account_guard")):
        for name in names:
            o.execute(f'ALTER TABLE yapbet.ledger_account DROP CONSTRAINT "{name}"')
        o.execute(
            "UPDATE yapbet.ledger_account SET balance = balance - 5 WHERE id = %s",
            (acct(w, AccountKind.OPERATOR_FEES),),
        )
        o.execute(
            "UPDATE yapbet.ledger_account SET balance = balance + 5 WHERE id = %s",
            (acct(w, AccountKind.OPERATOR_EQUITY),),
        )


def _break_acc5(w: World, r: Refs) -> None:
    with w.tx() as tx:  # a stake without its STAKE posting
        fx.prediction(tx, r.market, r.community, r.alice, "YES", 10_000)


def _break_acc6(w: World, r: Refs) -> None:
    with owner_with(w, ("market", "market_terminal_check")) as o:
        o.execute("UPDATE yapbet.market SET status = 'SETTLED', ended_at = now(), next_due_at = NULL WHERE id = %s",
                  (r.market,))  # fmt: skip


def _refund(tx: Tx, r: Refs, amount: int, key: str) -> UUID:
    escrow_acc = tx.execute("SELECT id FROM ledger_account WHERE market_id = %s", (r.market,)).fetchone()[0]
    return post(tx, PostingKind.REFUND, key, [Entry(escrow_acc, -amount), Entry(r.alice_acc, amount)],
                community_id=r.community, market_id=r.market).id  # fmt: skip


def _break_acc7(w: World, r: Refs) -> None:
    # revision 0005 refuses a second terminal posting per market (posting_market_settle_uq): the violating fixture
    # drops that index in this test's own database (owner), as other breakers disable a trigger
    w.owner.execute("DROP INDEX yapbet.posting_market_settle_uq")
    with w.tx() as tx:
        _refund(tx, r, 5_000, f"settle:{r.market}")
    with w.tx() as tx:
        _refund(tx, r, 5_000, f"settle:{r.market}:again")


def _break_acc8(w: World, r: Refs) -> None:
    with w.tx() as tx:
        pid = _refund(tx, r, 10_000, naming.settle_market(r.market))
        sid = uuid7()
        tx.execute(
            """INSERT INTO settlement (id, community_id, market_id, settlement_kind, settlement_reason, outcome, scored,
                      total, eligible_total, late_refund_total, residual, posting_id, input_commitment,
                      output_commitment, t)
               VALUES (%s, %s, %s, 'EVENT_VOID', 'INVALID', 'INVALID', false, 10000, 10000, 0, 0, %s, %s, %s, now())""",
            (sid, r.community, r.market, pid, b"\x01" * 32, b"\x02" * 32),
        )
        tx.execute(
            """INSERT INTO settlement_line (settlement_id, user_id, stake_total, eligible_stake, payout, amount)
               VALUES (%s, %s, 10000, 10000, 9999, 9999)""",
            (sid, r.alice),
        )
        tx.execute("UPDATE market SET status = 'SETTLED', ended_at = now(), next_due_at = NULL WHERE id = %s",
                   (r.market,))  # fmt: skip


def _break_acc9(w: World, r: Refs) -> None:
    with owner_with(w, ("ledger_account", "ledger_account_guard")) as o:
        o.execute("UPDATE yapbet.ledger_account SET balance = balance + 1 WHERE id = %s", (r.alice_acc,))
        o.execute("UPDATE yapbet.ledger_account SET balance = balance - 1 WHERE id = %s",
                  (acct(w, AccountKind.OPERATOR_EQUITY),))  # fmt: skip


def _break_acc10(w: World, r: Refs) -> None:
    """A settlement whose stored lines and posting agree with each other (Q8 passes) but not with ``settle()``:
    the residual yip went to the later first prediction."""
    with w.tx() as tx:
        creator = f.create_user(tx)
        cid = fx.community(tx, creator)
        mid = fx.market(tx, cid, creator)
    users = []
    for side, stake in (("YES", 10_000), ("YES", 10_000), ("NO", 10_001)):
        with w.tx() as tx, w.db.owner() as owner:
            u = f.create_user(tx)
            f.credit_member_deposit(tx, owner, w.reserve, u, 100_000)
            fx.join(tx, cid, u)
            pid, _ = fx.prediction(tx, mid, cid, u, side, stake)
        with w.tx() as tx:
            escrow.stake(tx, market_id=mid, community_id=cid, user_id=u, prediction_id=pid, amount=stake)
        users.append(u)
    with w.tx() as tx:
        summary, lines = compute_settlement(fx.market_leaves(tx, mid), "YES", None)
        assert [ln["residual_share"] for ln in lines] == ["1", "0", "0"]
        lines[0].update(payout="15000", amount="15000", residual_share="0")
        lines[1].update(payout="15001", amount="15001", residual_share="1")
        payouts = {UUID(ln["participant"]): int(ln["amount"]) for ln in lines if int(ln["amount"])}
        res = escrow.settle_escrow(tx, PostingKind.SETTLEMENT, community_id=cid, market_id=mid, payouts=payouts)
        fx.settle_market_rows(tx, market_id=mid, community_id=cid, outcome="YES", summary=summary, lines=lines,
                              posting_id=res.id)  # fmt: skip
    assert "ACC-8" not in found(w), "the tampered settlement is internally consistent"


def _break_acc11(w: World, r: Refs) -> None:
    with w.tx() as tx:
        pid, _ = fx.prediction(tx, r.market, r.community, r.alice, "YES", 10_000, late=True)
    with w.tx() as tx:
        escrow.stake(
            tx, market_id=r.market, community_id=r.community, user_id=r.alice, prediction_id=pid, amount=10_000
        )


def _break_acc12(w: World, r: Refs) -> None:
    w.owner.execute("ALTER TABLE yapbet.correction ADD COLUMN extra numeric")


def _break_acc13(w: World, r: Refs) -> None:
    with w.tx() as tx:  # an operator transfer by a member who is not OPERATOR staff (the service would refuse)
        post(tx, PostingKind.OPERATOR_TRANSFER, "operator-transfer:not-staff",
             [Entry(acct(w, AccountKind.OPERATOR_EQUITY), -1), Entry(acct(w, AccountKind.OPERATOR_FEES), 1)],
             actor_user_id=r.alice, reason=REASON)  # fmt: skip


def _break_acc14(w: World, r: Refs) -> None:
    with w.tx() as tx:
        tx.execute(
            "UPDATE challenge SET status = 'ACCEPTED', f = 5000, a_matched = 5000, accepted_at = now() WHERE id = %s",
            (r.challenge,),
        )
        escrow.challenge_accept(tx, challenge_id=r.challenge, community_id=r.community, opponent_id=r.alice,
                                proposer_id=r.alice, f=4_000, release=5_000)  # fmt: skip


def _break_acc15(w: World, r: Refs) -> None:
    w.chain.set_cursor(w.chain.heights + 2)  # the unposted spare transaction is now below the ingestion grace


def _break_acc16(w: World, r: Refs) -> None:
    with owner_with(w, ("deposit", "deposit_status_check")) as o:
        o.execute(
            "UPDATE yapbet.deposit SET status = 'CREDITED', user_id = %s WHERE id = %s", (r.alice, r.seen_deposit)
        )


def _break_acc17(w: World, r: Refs) -> None:
    with owner_with(w, ("withdrawal", "withdrawal_status_check")) as o:
        address_id = o.execute("SELECT address_id FROM yapbet.withdrawal WHERE id = %s", (r.withdrawal,)).fetchone()[0]
        address = o.execute("SELECT address FROM yapbet.withdrawal WHERE id = %s", (r.withdrawal,)).fetchone()[0]
        o.execute(
            """INSERT INTO yapbet.withdrawal (id, user_id, address_id, address, gross, fee_reserved, net, requested_at)
               VALUES (%s, %s, %s, %s, 5000, 1000, 4000, now())""",
            (uuid7(), r.alice, address_id, address),
        )


def _break_acc18(w: World, r: Refs) -> None:
    w.chain.record(sender="hot", recipient="thief", amount=1_000, nonce=0)


def _break_acc19(w: World, r: Refs) -> None:
    with owner_with(w, ("welcome_grant", "welcome_grant_status_check")) as o:
        o.execute(
            """UPDATE yapbet.welcome_grant SET status = 'CREDITED', refusal_reason = NULL, credited_at = now()
                WHERE id = %s""",
            (r.grant,),
        )


def _break_acc22(w: World, r: Refs) -> None:
    with owner_with(w, ("posting", "posting_balanced")) as o:
        raw_posting(o, "CORRECTION", [(r.alice_acc, -1), (acct(w, AccountKind.OPERATOR_EQUITY), 1)], user_id=r.alice,
                    correction_id=r.correction)  # fmt: skip


def _break_acc23(w: World, r: Refs) -> None:
    with owner_with(w, ("chain_intent", "chain_intent_has_attempt")) as o:
        nonce = o.execute("SELECT next_nonce FROM yapbet.reserve_address WHERE role = 'HOT'").fetchone()[0]
        o.execute("INSERT INTO yapbet.chain_intent (id, obligation_id, sender, nonce) VALUES (%s, %s, %s, %s)",
                  (uuid7(), r.withdrawal_obligation, w.reserve.hot, nonce))  # fmt: skip


def _break_acc24(w: World, r: Refs) -> None:
    tid = w.chain.record(sender="hot", recipient="cold", amount=1_000_000, nonce=0)
    with owner_with(w, ("posting", "posting_balanced")) as o:
        raw_posting(o, "RESERVE_LOSS", [(acct(w, AccountKind.OPERATOR_EQUITY), -1_000), (acct(w, AccountKind.NETWORK_FEES), 1_000)],
                    yap_tx_id=tid, actor_user_id=w.operator, reason=REASON)  # fmt: skip


def _break_acc25(w: World, r: Refs) -> None:
    budget_tx = w.chain.inbound("faucet", "hot", 1_000_000_000)
    with w.tx() as tx:
        boundary.post_deposit_funding(tx, fx.deposit(tx, budget_tx, purpose="GRANT_BUDGET", status="CREDITED"))
        tx.execute(
            """INSERT INTO grant_policy (version, grant_amount, per_inviter_cap, daily_cap, created_by_user_id)
               VALUES (2, 100000000, 20, 1, %s)""",
            (w.operator,),
        )
        inviter = f.create_user(tx)
    for _ in range(2):
        with w.tx() as tx:
            u = f.create_user(tx)
        with owner_with(w, ("welcome_grant", "welcome_grant_caps")) as o:
            gid = uuid7()
            o.execute(
                """INSERT INTO yapbet.welcome_grant (id, user_id, invitation_id, inviter_user_id, policy_version, amount,
                          status, t, credited_at) VALUES (%s, %s, %s, %s, 2, 100000000, 'CREDITED', now(), now())""",
                (gid, u, uuid7(), inviter),
            )
            member = o.execute(
                "SELECT id FROM yapbet.ledger_account WHERE kind = 'MEMBER' AND user_id = %s", (u,)
            ).fetchone()[0]
            raw_posting(o, "GRANT", [(acct(w, AccountKind.GRANT_BUDGET), -100_000_000), (member, 100_000_000)],
                        user_id=u, grant_id=gid)  # fmt: skip


def _break_acc26(w: World, r: Refs) -> None:
    with owner_with(w, ("posting", "posting_balanced"), ("withdrawal", "withdrawal_status_check")) as o:
        pending = o.execute(
            "SELECT id FROM yapbet.ledger_account WHERE withdrawal_id = %s", (r.withdrawal,)
        ).fetchone()[0]
        raw_posting(o, "FEE_WAIVER", [(acct(w, AccountKind.OPERATOR_EQUITY), -1_000), (pending, 1_000)],
                    user_id=r.alice, withdrawal_id=r.withdrawal)  # fmt: skip


BREAKERS = {
    "ACC-1": _break_acc1, "ACC-2": _break_acc2, "ACC-3": _break_acc3, "ACC-4": _break_acc4, "ACC-5": _break_acc5,
    "ACC-6": _break_acc6, "ACC-7": _break_acc7, "ACC-8": _break_acc8, "ACC-9": _break_acc9, "ACC-10": _break_acc10,
    "ACC-11": _break_acc11, "ACC-12": _break_acc12, "ACC-13": _break_acc13, "ACC-14": _break_acc14,
    "ACC-15": _break_acc15, "ACC-16": _break_acc16, "ACC-17": _break_acc17, "ACC-18": _break_acc18,
    "ACC-19": _break_acc19, "ACC-22": _break_acc22, "ACC-23": _break_acc23, "ACC-24": _break_acc24,
    "ACC-25": _break_acc25, "ACC-26": _break_acc26,
}  # fmt: skip


def test_every_query_has_a_breaking_test() -> None:
    assert {c.acc for c in QUERIES} | {"ACC-10"} == set(BREAKERS)
    assert [c.query for c in QUERIES] == [f"Q{n}" for n in (1, 2, 3, 4, 5, 6, 7, 8, 9, 11, 12, 13, 14, 15, 16, 17, 18,
                                                             19, 22, 23, 24, 25, 26)]  # fmt: skip


@pytest.mark.parametrize("acc", sorted(BREAKERS, key=lambda a: int(a.split("-")[1])))
def test_each_invariant_detects_its_broken_state(world: World, base: Refs, acc: str) -> None:
    BREAKERS[acc](world, base)
    result = found(world)
    assert acc in result, f"{acc} not detected; found {sorted(result)}"
    assert result[acc].count >= 1 and len(result[acc].sample) >= 1


def test_a_failed_run_records_and_freezes_in_one_transaction(world: World, base: Refs) -> None:
    _break_acc18(world, base)
    report = run_invariant_check(world.pool, strict_lock_order=True)
    assert not report.ok and [x.acc for x in report.failures] == ["ACC-18"]
    with world.pool.connection() as conn:
        ok, failures = conn.execute(
            "SELECT ok, failures FROM invariant_check_run WHERE id = %s", (report.run_id,)
        ).fetchone()
        flags = conn.execute("SELECT name, active, cause FROM system_flag ORDER BY name").fetchall()
        audit = conn.execute("SELECT action, target_id FROM audit_event").fetchall()
    assert ok is False and failures[0]["id"] == "ACC-18" and failures[0]["query"] == "Q18" and failures[0]["count"] == 1
    assert flags == [("settlement_frozen", True, "INVARIANT"), ("withdrawals_frozen", True, "INVARIANT")]
    assert audit == [("INVARIANT_CHECK_FAILED", report.run_id)]


def test_a_passing_run_records_ok_and_raises_nothing(world: World) -> None:
    build_refs(world)
    report = run_invariant_check(world.pool, strict_lock_order=True)
    assert report.ok and report.failures == []
    assert world.scalar("SELECT ok FROM invariant_check_run WHERE kind = 'INVARIANT'") is True
    assert world.scalar("SELECT count(*) FROM system_flag") == 0


def test_an_active_reserve_freeze_keeps_its_cause(world: World, base: Refs) -> None:
    world.owner.execute(
        """INSERT INTO yapbet.system_flag (name, active, reason, cause, set_by)
           VALUES ('withdrawals_frozen', true, 'reconcile shortfall', 'RESERVE_SHORTFALL', 'gateway')"""
    )
    _break_acc18(world, base)
    assert not run_invariant_check(world.pool, strict_lock_order=True).ok
    with world.pool.connection() as conn:
        flags = dict(conn.execute("SELECT name, cause FROM system_flag WHERE active").fetchall())
    assert flags == {"withdrawals_frozen": "RESERVE_SHORTFALL", "settlement_frozen": "INVARIANT"}


def test_t_crash_11_no_partial_state_when_the_run_dies(world: World, base: Refs) -> None:
    """T-CRASH-11: the run dies after the run row and the first flag, before its commit → nothing is left; the next
    run reports the violation with the run row and both flags together."""
    _break_acc18(world, base)

    class KilledError(Exception):
        pass

    def dies_midway(tx: Tx, reason: str) -> None:
        tx.execute(
            """INSERT INTO system_flag (name, active, reason, cause, set_by)
               VALUES ('settlement_frozen', true, %s, 'INVARIANT', 'invariant_check')""",
            (reason,),
        )
        raise KilledError

    with pytest.raises(KilledError):
        run_invariant_check(world.pool, strict_lock_order=True, raise_freeze=dies_midway)
    assert world.scalar("SELECT count(*) FROM invariant_check_run") == 0
    assert world.scalar("SELECT count(*) FROM system_flag") == 0
    report = run_invariant_check(world.pool, strict_lock_order=True)
    assert not report.ok
    assert world.scalar("SELECT count(*) FROM invariant_check_run WHERE NOT ok") == 1
    assert world.scalar("SELECT count(*) FROM system_flag WHERE active AND cause = 'INVARIANT'") == 2


def test_a_check_that_errors_is_a_failed_run(world: World, base: Refs) -> None:
    world.owner.execute("REVOKE SELECT ON yapbet.deletion_request FROM yapbet_app")
    report = run_invariant_check(world.pool, strict_lock_order=True)
    assert not report.ok and report.failures[0].acc == "JOB"
    assert report.failures[0].sample == [["InsufficientPrivilege", "42501"]]
    assert world.scalar("SELECT count(*) FROM system_flag WHERE active") == 2


def test_the_snapshot_is_repeatable_read_and_read_only(world: World, base: Refs) -> None:
    with world.pool.connection() as conn, conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        assert conn.execute("SHOW transaction_isolation").fetchone() == ("repeatable read",)
        with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
            conn.execute("INSERT INTO invariant_check_run (id, started_at, finished_at, ok, run_trigger) VALUES (%s, now(), now(), true, 'MANUAL')",
                         (uuid7(),))  # fmt: skip
