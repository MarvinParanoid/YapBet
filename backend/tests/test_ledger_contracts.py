"""M1.2 contract §3–§7: every enum of yapbet.ledger.contracts equals its DDL domain or CHECK list (live catalog)."""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Any
from uuid import UUID

import psycopg
import pytest

from tests.support.testdb import TestDatabase
from yapbet.ledger import contracts as c
from yapbet.ledger import naming

pytestmark = pytest.mark.db

_LITERAL = re.compile(r"'((?:[^']|'')*)'::")

DOMAINS: dict[str, type[StrEnum]] = {
    "account_kind": c.AccountKind,
    "posting_kind": c.PostingKind,
    "deposit_status": c.DepositStatus,
    "withdrawal_status": c.WithdrawalStatus,
    "intent_status": c.IntentStatus,
    "obligation_cancel_state": c.ObligationCancelState,
    "obligation_exec_state": c.ObligationExecState,
    "reconcile_result": c.ReconcileResult,
    "address_status": c.AddressStatus,
    "grant_status": c.GrantStatus,
}
# (table, column) -> enum, for inline CHECK lists
CHECKS: dict[tuple[str, str], type[StrEnum]] = {
    ("deposit", "purpose"): c.DepositPurpose,
    ("withdrawal", "review_decision"): c.ReviewDecision,
    ("chain_obligation", "kind"): c.ObligationKind,
    ("chain_obligation", "transfer_purpose"): c.TransferPurpose,
    ("chain_obligation", "op"): c.ChainOp,
    ("chain_obligation", "cancel_reason"): c.CancelReason,
    ("chain_tx", "op"): c.ChainOp,
    ("chain_intent_attempt", "tx_op"): c.ChainOp,
    ("reserve_address", "role"): c.ReserveRole,
    ("invariant_check_run", "kind"): c.CheckRunKind,
    ("system_flag", "name"): c.FreezeFlag,
    ("system_flag", "cause"): c.FreezeCause,
    ("welcome_grant", "refusal_reason"): c.GrantRefusalReason,
}


def _domain_values(conn: psycopg.Connection[Any], name: str) -> set[str]:
    rows = conn.execute(
        """SELECT pg_get_constraintdef(con.oid) FROM pg_constraint con JOIN pg_type t ON t.oid = con.contypid
             JOIN pg_namespace n ON n.oid = t.typnamespace WHERE n.nspname = 'yapbet' AND t.typname = %s""",
        (name,),
    ).fetchall()
    assert len(rows) == 1, name
    return {v.replace("''", "'") for v in _LITERAL.findall(rows[0][0])}


def _check_values(conn: psycopg.Connection[Any], table: str, column: str) -> set[str]:
    """Literals of the single-column CHECK on ``table.column`` (the value list)."""
    rows = conn.execute(
        """SELECT pg_get_constraintdef(con.oid) FROM pg_constraint con
             JOIN pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = con.conkey[1]
            WHERE con.conrelid = ('yapbet.' || %s)::regclass AND con.contype = 'c'
              AND array_length(con.conkey, 1) = 1 AND a.attname = %s""",
        (table, column),
    ).fetchall()
    lists = [{v.replace("''", "'") for v in _LITERAL.findall(r[0])} for r in rows]
    lists = [values for values in lists if len(values) > 1]
    assert len(lists) == 1, (table, column, rows)
    return lists[0]


@pytest.mark.parametrize("domain", sorted(DOMAINS))
def test_enum_equals_ddl_domain(db: TestDatabase, domain: str) -> None:
    with db.admin() as conn:
        assert {m.value for m in DOMAINS[domain]} == _domain_values(conn, domain)


@pytest.mark.parametrize(("table", "column"), sorted(CHECKS))
def test_enum_equals_ddl_check_list(db: TestDatabase, table: str, column: str) -> None:
    with db.admin() as conn:
        assert {m.value for m in CHECKS[(table, column)]} == _check_values(conn, table, column)


def test_withdrawal_reasons_equal_ddl(db: TestDatabase) -> None:
    with db.admin() as conn:
        for column in ("reject_reason", "cancel_reason"):
            assert {r.value for r in c.WITHDRAWAL_CANCEL_REASONS} == _check_values(conn, "withdrawal", column)


def test_singletons_and_owner_columns_equal_ddl(db: TestDatabase) -> None:
    with db.admin() as conn:
        (indexdef,) = conn.execute(
            "SELECT indexdef FROM pg_indexes WHERE schemaname = 'yapbet' AND indexname = 'ledger_account_singleton_uq'"
        ).fetchone()
        assert set(_LITERAL.findall(indexdef)) == {k.value for k in c.SINGLETON_ACCOUNT_KINDS}
        for kind, column in c.ACCOUNT_OWNER_COLUMN.items():
            indexdef = conn.execute(
                """SELECT indexdef FROM pg_indexes WHERE schemaname = 'yapbet' AND tablename = 'ledger_account'
                    AND indexdef LIKE %s""",
                (f"%({column})%'{kind.value}'%",),
            ).fetchone()
            assert indexdef is not None, kind
    assert set(c.AccountKind) == c.SINGLETON_ACCOUNT_KINDS | set(c.ACCOUNT_OWNER_COLUMN)


def test_kind_sets_match_the_posting_checks(db: TestDatabase) -> None:
    """MEMBER_DEBIT_KINDS = Q22's list; CHAIN_TX_KINDS = the posting CHECK that requires yap_tx_id."""
    with db.admin() as conn:
        defs = [
            r[0]
            for r in conn.execute(
                "SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conrelid = 'yapbet.posting'::regclass"
            ).fetchall()
        ]
        (proc,) = conn.execute("SELECT prosrc FROM pg_proc WHERE proname = 'posting_check'").fetchone()
    requires_tx = [d for d in defs if "<= (yap_tx_id IS NOT NULL)" in d]
    assert len(requires_tx) == 1
    assert set(_LITERAL.findall(requires_tx[0])) == {k.value for k in c.CHAIN_TX_KINDS}
    frozen = re.search(
        r"p\.kind IN \(([^)]*)\)\s+AND EXISTS \(SELECT 1 FROM system_flag WHERE name = 'exposure_frozen'", proc
    )
    assert frozen is not None
    assert set(re.findall(r"'([A-Z_]+)'", frozen.group(1))) == {k.value for k in c.EXPOSURE_KINDS}
    assert {k.value for k in c.MEMBER_DEBIT_KINDS} == {
        "STAKE",
        "CHALLENGE_LOCK",
        "CHALLENGE_ACCEPT",
        "WITHDRAWAL_REQUEST",
        "UNCLAIMED_SWEEP",
    }  # accounting §4.2 / Q22 (application-checked, no DDL list)


def test_keys_follow_accounting_4_3() -> None:
    tx = bytes(range(32))
    hex_id = tx.hex()
    assert naming.deposit_arrival(tx) == f"deposit:{hex_id}"
    assert naming.deposit_attribution(tx) == f"deposit:{hex_id}:attribute"
    assert naming.deposit_return(tx) == f"deposit:{hex_id}:return"
    assert naming.reserve_loss(tx) == f"loss:{hex_id}"
    u = UUID("018f0000-0000-7000-8000-000000000001")
    assert naming.withdrawal(u, "request") == f"withdrawal:{u}:request"
    assert naming.withdrawal(u, "fee-waiver") == f"withdrawal:{u}:fee-waiver"
    assert naming.challenge(u, "release") == f"challenge:{u}:release"
    assert naming.grant(u) == f"grant:{u}"
    assert naming.withdrawal_obligation(u) == f"obligation:WITHDRAWAL:{u}"
    assert naming.deposit_return_obligation(tx) == f"obligation:DEPOSIT_RETURN:{hex_id}:1"
    for bad in (
        lambda: naming.withdrawal(u, "done"),
        lambda: naming.challenge(u, "x"),
        lambda: naming.deposit_arrival(b"x"),
    ):
        with pytest.raises(ValueError, match=r"."):
            bad()
