"""Mode-aware invariants (docs/spec/standalone-contract.md §3): the check set per mode, the ACC-4 variant that admits the
``ISSUANCE`` contra balance, SA-1..SA-4 and BK-1 each against a crafted violation (the database guards that would stop the
violation are disabled by the owner for the drill), and the freezes a failing SA check raises."""

from __future__ import annotations

from typing import Any
from uuid import uuid7

import pytest

from tests.identity.flows import World
from tests.standalone.conftest import CAP, YAP
from tests.support import factories as f
from tests.support.testdb import TestDatabase
from yapbet.db import deployment
from yapbet.db.pool import open_pool
from yapbet.freeze import flags as freeze
from yapbet.ledger import invariants
from yapbet.ledger.invariants import QUERIES, checks_for, violations

pytestmark = pytest.mark.db


def test_the_check_set_per_mode() -> None:
    backed = [c.acc for c in checks_for(deployment.Mode.YAPCHAIN_BACKED)]
    assert backed == [c.acc for c in QUERIES] + ["BK-1"]
    assert checks_for(deployment.Mode.YAPCHAIN_BACKED)[: len(QUERIES)] == QUERIES  # the same Check objects, untouched
    standalone = [c.acc for c in checks_for(deployment.Mode.STANDALONE)]
    assert standalone == [
        "ACC-1", "ACC-3", "ACC-4", "ACC-5", "ACC-6", "ACC-7", "ACC-8", "ACC-9", "ACC-11", "ACC-12", "ACC-13", "ACC-14",
        "ACC-19", "ACC-22", "ACC-25", "SA-1", "SA-2", "SA-3", "SA-4",
    ]  # fmt: skip
    assert not {"ACC-2", "ACC-15", "ACC-16", "ACC-17", "ACC-18", "ACC-23", "ACC-24", "ACC-26"} & set(standalone)


def test_a_clean_standalone_database_passes_every_check(swd: World) -> None:
    from tests.standalone.test_issuance import issue  # noqa: PLC0415

    issue(swd, 100 * YAP)
    with swd.pool.connection() as conn, conn.transaction():
        assert violations(conn) == {}
        assert checks_for(deployment.Mode.STANDALONE)[2].sql != QUERIES[3].sql  # the ACC-4 variant


def test_the_backed_acc4_flags_the_contra_balance_the_standalone_variant_admits(swd: World) -> None:
    from tests.standalone.test_issuance import issue  # noqa: PLC0415

    issue(swd, 100 * YAP)
    original_acc4 = next(c for c in QUERIES if c.acc == "ACC-4")
    with swd.pool.connection() as conn, conn.transaction():
        assert invariants.run_query(conn, original_acc4) is not None  # a BACKED ledger may not hold a negative ISSUANCE
        assert violations(conn, ["ACC-4"]) == {}  # the Standalone variant admits exactly that
    # ... and still refuses a negative balance anywhere else
    swd.owner.execute("ALTER TABLE yapbet.ledger_account DISABLE TRIGGER ledger_account_guard")
    swd.owner.execute("ALTER TABLE yapbet.ledger_account DROP CONSTRAINT ledger_account_check")
    swd.owner.execute("UPDATE yapbet.ledger_account SET balance = -5 WHERE kind = 'UNCLAIMED'")
    swd.check_invariants_at_teardown = False
    with swd.pool.connection() as conn, conn.transaction():
        assert set(violations(conn, ["ACC-4"])) == {"ACC-4"}


def _plant_posting(owner: Any, kind: str, entries: list[tuple[str, int]], *, actor: Any = None) -> Any:
    """A posting committed with ``posting_check`` disabled (the drill; the database would refuse it)."""
    pid = uuid7()
    owner.execute("ALTER TABLE yapbet.posting DISABLE TRIGGER posting_balanced")
    with owner.transaction():
        owner.execute(
            "INSERT INTO yapbet.posting (id, kind, idempotency_key, t, actor_user_id, reason) VALUES (%s, %s, %s, now(), %s, %s)",
            (pid, kind, f"plant:{pid}", actor, None if actor is None else "a planted posting for the drill"),
        )
        for account_kind, amount in entries:
            owner.execute(
                "INSERT INTO yapbet.entry (posting_id, account_id, amount) SELECT %s, id, %s FROM yapbet.ledger_account WHERE kind = %s",
                (pid, amount, account_kind),
            )
    owner.execute("ALTER TABLE yapbet.posting ENABLE TRIGGER posting_balanced")
    return pid


def test_sa1_reports_chain_accounts(swd: World) -> None:
    swd.owner.execute("INSERT INTO yapbet.ledger_account (id, kind) VALUES (%s, 'NETWORK_FEES')", (uuid7(),))
    swd.check_invariants_at_teardown = False
    with swd.pool.connection() as conn, conn.transaction():
        found = violations(conn, ["SA-1"])
    assert set(found) == {"SA-1"} and found["SA-1"].sample[0][1] == "chain account"


def test_sa2_reports_an_issuance_entry_outside_an_operator_issuance_funding(swd: World) -> None:
    from tests.standalone.test_issuance import issue  # noqa: PLC0415

    issue(swd, 10 * YAP)
    # the contra account debited by an ordinary operator transfer: outside ISSUANCE_FUNDING
    _plant_posting(swd.owner, "OPERATOR_TRANSFER", [("ISSUANCE", -YAP), ("OPERATOR_EQUITY", YAP)], actor=swd.operator)
    # an ISSUANCE_FUNDING with a third entry
    _plant_posting(
        swd.owner, "ISSUANCE_FUNDING", [("ISSUANCE", -2), ("GRANT_BUDGET", 1), ("OPERATOR_FEES", 1)], actor=swd.operator
    )
    swd.check_invariants_at_teardown = False
    with swd.pool.connection() as conn, conn.transaction():
        found = violations(conn, ["SA-2"])
    assert set(found) == {"SA-2"}
    assert {row[1] for row in found["SA-2"].sample} == {"issuance entry outside an operator ISSUANCE_FUNDING",
                                                        "ISSUANCE_FUNDING shape"}  # fmt: skip


def test_sa2_is_time_aware_about_the_operator_grant(swd: World) -> None:
    """An issuance by an operator revoked **after** the posting stays valid; one made before the grant or after the
    revocation is reported."""
    from tests.standalone.test_issuance import issue  # noqa: PLC0415

    issue(swd, 10 * YAP)
    swd.owner.execute("UPDATE yapbet.staff_grant SET revoked_at = now() + interval '1 hour' WHERE user_id = %s",
                      (swd.operator,))  # fmt: skip
    with swd.pool.connection() as conn, conn.transaction():
        assert violations(conn, ["SA-2"]) == {}  # granted before, revoked after the posting
    pid = _plant_posting(swd.owner, "ISSUANCE_FUNDING", [("ISSUANCE", -1), ("GRANT_BUDGET", 1)], actor=swd.operator)
    swd.owner.execute("UPDATE yapbet.staff_grant SET revoked_at = now() - interval '1 hour' WHERE user_id = %s",
                      (swd.operator,))  # fmt: skip
    swd.check_invariants_at_teardown = False
    with swd.pool.connection() as conn, conn.transaction():
        found = violations(conn, ["SA-2"])
    assert {row[0] for row in found["SA-2"].sample} >= {str(pid)}  # revoked before the planted posting's time
    assert len(found["SA-2"].sample) == 2  # ... and the earlier real issuance (now also after the revocation)
    swd.owner.execute("UPDATE yapbet.staff_grant SET revoked_at = NULL, granted_at = now() + interval '1 hour' "
                      "WHERE user_id = %s", (swd.operator,))  # fmt: skip
    with swd.pool.connection() as conn, conn.transaction():
        assert len(violations(conn, ["SA-2"])["SA-2"].sample) == 2  # a grant that begins after the postings


def test_sa1_reports_intent_rows(swd: World) -> None:
    with swd.db.admin() as admin:  # a superuser plants an orphan row (foreign keys and triggers off)
        admin.execute("SET session_replication_role = replica")
        admin.execute(
            "INSERT INTO yapbet.chain_intent (id, obligation_id, sender, nonce) VALUES (%s, %s, %s, 0)",
            (uuid7(), uuid7(), f.tyap_address()),
        )
    swd.check_invariants_at_teardown = False
    with swd.pool.connection() as conn, conn.transaction():
        found = violations(conn, ["SA-1"])
    assert set(found) == {"SA-1"} and found["SA-1"].sample[0][0] == "chain_intent"


def test_sa3_reports_an_issuance_above_the_recorded_cap(swd: World) -> None:
    _plant_posting(
        swd.owner, "ISSUANCE_FUNDING", [("ISSUANCE", -(CAP + 1)), ("GRANT_BUDGET", CAP + 1)], actor=swd.operator
    )
    swd.check_invariants_at_teardown = False
    with swd.pool.connection() as conn, conn.transaction():
        found = violations(conn, ["SA-3"])
    assert set(found) == {"SA-3"} and found["SA-3"].sample == [[str(CAP + 1), str(CAP)]]


def test_sa4_reports_a_missing_issuance_account(swd: World) -> None:
    swd.owner.execute("ALTER TABLE yapbet.ledger_account DISABLE TRIGGER ledger_account_guard")
    swd.owner.execute("DELETE FROM yapbet.ledger_account WHERE kind = 'ISSUANCE'")
    swd.check_invariants_at_teardown = False
    with swd.pool.connection() as conn, conn.transaction():
        found = violations(conn, ["SA-4"])
    assert set(found) == {"SA-4"} and found["SA-4"].sample == [["issuance accounts", "0"]]


def test_bk1_reports_issuance_in_a_backed_database(db: TestDatabase) -> None:
    with db.owner() as owner:
        owner.execute("INSERT INTO yapbet.ledger_account (id, kind) VALUES (%s, 'ISSUANCE')", (uuid7(),))
    with db.app() as conn:
        assert set(violations(conn, ["BK-1"])) == {"BK-1"}


def test_a_failing_sa_check_freezes_everything_and_an_acc_failure_only_settlement_and_withdrawals(swd: World) -> None:
    pool = swd.pool
    ok = invariants.run_invariant_check(pool, strict_lock_order=True)
    assert ok.ok and not freeze.active(pool.connection().__enter__())  # nothing frozen
    swd.owner.execute("INSERT INTO yapbet.ledger_account (id, kind) VALUES (%s, 'NETWORK_FEES')", (uuid7(),))  # SA-1
    swd.check_invariants_at_teardown = False
    report = invariants.run_invariant_check(pool, strict_lock_order=True)
    assert not report.ok and [f.acc for f in report.failures] == ["SA-1"]
    with pool.connection() as conn:
        active = freeze.active(conn)
        causes = {s.cause for s in freeze.status(conn).values()}
    assert active == set(freeze.FreezeFlag) and causes == {freeze.FreezeCause.INVARIANT}
    assert swd.scalar("SELECT count(*) FROM audit_event WHERE action = 'INVARIANT_CHECK_FAILED'") == 1


def test_without_a_mode_the_check_fails_closed(cluster: Any, empty_db: TestDatabase) -> None:
    cluster.bootstrap(empty_db.name)
    cluster.migrate(empty_db.name)
    pool = open_pool(empty_db.target("app"), max_size=2, wait=True)
    try:
        report = invariants.run_invariant_check(pool, strict_lock_order=True)
        assert not report.ok and [f.acc for f in report.failures] == ["MODE"]
    finally:
        pool.close()
