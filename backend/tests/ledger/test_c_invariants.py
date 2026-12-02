"""Stream C (M1.5 K5, defect D-6; T-SEC-18, T-SEC-56): ``invariant_check`` verifies the audit hash chain and every
community log. Deliberate tampering in a test database — an altered, deleted or forged audit row, an altered log
entry, head or signature — is detected, the run fails with the accounting §7 consequences (run row, settlement and
withdrawal freezes with cause ``INVARIANT``, the ``INVARIANT_CHECK_FAILED`` audit event, the critical
``InvariantCheckFailed`` alert), and the freeze can be lifted only by an operator after a later passing run.

The tampering is done by the table owner with the append-only trigger disabled: outside the application's threat
model, exactly what the hash chains exist to reveal."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from uuid import UUID, uuid7

import pytest
from yapbet_canonical import canonicalize, parse_canonical_value

from tests.identity.flows import *  # noqa: F403
from tests.identity.flows import World, problem
from tests.transfers import c_support as c
from yapbet.ledger import invariants

pytestmark = pytest.mark.db


@contextmanager
def _tampering(world: World, table: str, trigger: str | None) -> Iterator[Any]:
    with world.db.owner() as owner:
        if trigger:
            owner.execute(f"ALTER TABLE yapbet.{table} DISABLE TRIGGER {trigger}")
        try:
            yield owner
        finally:
            if trigger:
                owner.execute(f"ALTER TABLE yapbet.{table} ENABLE TRIGGER {trigger}")


def _audit_rows(world: World, n: int = 4) -> None:
    for i in range(n):  # wallet actions of a member: each writes one audit event
        m = world.sign_up(f"Audited {i}")
        world.add_address(m)


def _community(world: World) -> UUID:
    """A community with a few log entries and their signed heads (creation, invitation, join)."""
    alice = world.sign_up("Alice")
    cid = world.create_community(alice)
    bob = world.sign_up("Bob")
    assert world.join(bob, world.invite(alice, cid)).status_code == 201
    assert int(world.scalar("SELECT next_idx FROM log_head WHERE community_id = %s", (cid,))) >= 2
    return cid


def _run(world: World) -> invariants.RunReport:
    return invariants.run_invariant_check(world.pool, strict_lock_order=True)


def _failed(report: invariants.RunReport, acc: str) -> invariants.Failure:
    found = {f.acc: f for f in report.failures}
    assert not report.ok and acc in found, report.failures
    return found[acc]


def test_intact_chains_pass(world: World) -> None:
    _audit_rows(world)
    _community(world)
    report = _run(world)
    assert report.ok and report.failures == []


def test_altered_audit_row_fails_the_run_freezes_and_alerts_until_a_later_pass(world: World,
                                                                               caplog: pytest.LogCaptureFixture) -> None:  # fmt: skip
    _audit_rows(world)
    assert _run(world).ok
    seq = int(
        world.scalar("SELECT seq FROM audit_event WHERE action = 'WITHDRAWAL_ADDRESS_ADDED' ORDER BY seq LIMIT 1")
    )
    original = world.scalar("SELECT reason FROM audit_event WHERE seq = %s", (seq,))
    with _tampering(world, "audit_event", "audit_event_append_only") as owner:
        owner.execute("UPDATE yapbet.audit_event SET reason = 'nothing happened' WHERE seq = %s", (seq,))
    caplog.set_level(logging.INFO)
    report = _run(world)
    failure = _failed(report, "AUDIT")
    assert failure.sample == [[str(seq), "CHAIN_BROKEN"]]
    with world.pool.connection() as conn:
        flags = {r[0]: (r[1], r[2]) for r in conn.execute("SELECT name, active, cause FROM system_flag").fetchall()}
    assert flags == {"settlement_frozen": (True, "INVARIANT"), "withdrawals_frozen": (True, "INVARIANT")}
    assert world.scalar("SELECT details FROM audit_event WHERE action = 'INVARIANT_CHECK_FAILED'") == {
        "failed": ["AUDIT"]}  # fmt: skip
    assert any(getattr(r, "event", None) == "InvariantCheckFailed" and r.levelno == logging.CRITICAL
               for r in caplog.records)  # fmt: skip
    # the freeze holds: the operator cannot lift it without a later passing run (accounting §7 step 4)
    op = c.staff_member(world)
    world.owner.execute(
        """INSERT INTO yapbet.invariant_check_run (id, kind, started_at, finished_at, ok, failures, cut_height,
                  chain_balance, mirror_balance, result, explained_low, explained_high, run_trigger)
           VALUES (%s, 'RESERVE', clock_timestamp(), clock_timestamp(), true, '[]', 7, 0, 0, 'PASS', 0, 0, 'EVENT')""",
        (uuid7(),),
    )
    scope = {"scope": ["WITHDRAWALS", "SETTLEMENT"], "reason": "after the incident"}
    problem(op.post("/api/v1/staff/wallet/unfreeze", scope), 409, "INVALID_STATE")
    assert not _run(world).ok  # still broken: still frozen
    with _tampering(world, "audit_event", "audit_event_append_only") as owner:  # the backup restores the row
        owner.execute("UPDATE yapbet.audit_event SET reason = %s WHERE seq = %s", (original, seq))
    assert _run(world).ok
    assert world.scalar("SELECT count(*) FROM system_flag WHERE active") == 2  # never lifted automatically
    r = op.post("/api/v1/staff/wallet/unfreeze", scope)
    assert r.status_code == 200, r.text
    assert world.scalar("SELECT count(*) FROM system_flag WHERE active") == 0


def test_deleted_audit_rows_are_detected_also_the_first_one(world: World) -> None:
    _audit_rows(world)
    with _tampering(world, "audit_event", "audit_event_append_only") as owner:
        owner.execute("DELETE FROM yapbet.audit_event WHERE seq = 3")
    assert _failed(_run(world), "AUDIT").sample[0] == ["4", "CHAIN_BROKEN"]
    world.check_invariants_at_teardown = False


def test_a_pruned_prefix_needs_its_checkpoint(world: World) -> None:
    _audit_rows(world)
    first = world.scalar("SELECT entry_hash FROM audit_event WHERE seq = 1")
    with _tampering(world, "audit_event", "audit_event_append_only") as owner:
        owner.execute("DELETE FROM yapbet.audit_event WHERE seq = 1")
    assert _failed(_run(world), "AUDIT").sample == [["2", "START_WITHOUT_CHECKPOINT"]]
    with world.db.owner() as owner:  # SEC-AL5: a pruning records what the pruned prefix ended with
        owner.execute("INSERT INTO yapbet.audit_checkpoint (pruned_until_seq, entry_hash) VALUES (1, %s)", (first,))
    assert _run(world).ok  # a legitimately pruned prefix verifies from its checkpoint


def test_forged_audit_row_is_detected(world: World) -> None:
    _audit_rows(world, 2)
    last = world.scalar("SELECT max(seq) FROM audit_event")
    prev = world.scalar("SELECT entry_hash FROM audit_event WHERE seq = %s", (last,))
    with world.db.owner() as owner:  # an INSERT is allowed for the owner; the hash cannot be right without the chain
        owner.execute(
            """INSERT INTO yapbet.audit_event (seq, actor_kind, action, prev_hash, entry_hash)
               VALUES (%s, 'SYSTEM', 'STAFF_WALLET_UNFROZEN', %s, %s)""",
            (last + 1, prev, b"\x01" * 32),
        )
    assert _failed(_run(world), "AUDIT").sample == [[str(last + 1), "CHAIN_BROKEN"]]
    world.check_invariants_at_teardown = False


@pytest.mark.parametrize("tamper", ["payload", "head_hash", "next_idx", "signature", "head_deleted", "prev_hash"])
def test_tampered_community_log_is_detected(world: World, tamper: str) -> None:
    cid = _community(world)
    assert _run(world).ok
    payload = parse_canonical_value(bytes(world.scalar(
        "SELECT payload FROM log_entry WHERE community_id = %s AND idx = 0", (cid,))))  # fmt: skip
    assert isinstance(payload, dict)
    forged = canonicalize({**payload, "community_id": str(uuid7())} if "community_id" in payload else
                          {k: (v[:-1] + ("0" if v[-1] != "0" else "1") if isinstance(v, str) else v)
                           for k, v in payload.items()})  # fmt: skip
    statements = {
        "payload": ("log_entry", "UPDATE yapbet.log_entry SET payload = %s WHERE community_id = %s AND idx = 0"),
        "head_hash": ("log_head", "UPDATE yapbet.log_head SET head_hash = decode(repeat('ab', 32), 'hex') "
                      "WHERE community_id = %s"),
        "next_idx": ("log_head", "UPDATE yapbet.log_head SET next_idx = next_idx + 1 WHERE community_id = %s"),
        "signature": ("signed_head", "UPDATE yapbet.signed_head SET signature = decode(repeat('cd', 64), 'hex') "
                      "WHERE community_id = %s AND idx = 1"),
        "head_deleted": ("signed_head", "DELETE FROM yapbet.signed_head WHERE community_id = %s AND idx = 1"),
        "prev_hash": ("log_entry", "UPDATE yapbet.log_entry SET prev_hash = decode(repeat('ef', 32), 'hex') "
                      "WHERE community_id = %s AND idx = 1"),
    }  # fmt: skip
    table, sql = statements[tamper]
    with world.db.admin() as admin:  # superuser: the fact tables' guards are bypassed for the test only
        admin.execute("SET session_replication_role = replica")
        changed = admin.execute(sql, (forged, cid) if tamper == "payload" else (cid,)).rowcount
    assert changed == 1, (table, tamper)
    world.check_invariants_at_teardown = False
    report = _run(world)
    failure = _failed(report, "LOG")
    assert failure.sample[0][0] == str(cid)
    expected = {
        "payload": {"E_BAD_VALUE", "E_CHAIN_LINK", "E_CONTEXT_MISMATCH"},  # schema, link or context: never silent
        "head_hash": {"LOG_HEAD_MISMATCH"},
        "next_idx": {"LOG_HEAD_MISMATCH"},
        "signature": {"E_SIGNATURE_INVALID"},
        "head_deleted": {"HEAD_MISSING"},
        "prev_hash": {"E_CHAIN_LINK"},
    }
    assert failure.sample[0][1] in expected[tamper], failure.sample
    assert world.scalar("SELECT active FROM system_flag WHERE name = 'settlement_frozen'") is True
