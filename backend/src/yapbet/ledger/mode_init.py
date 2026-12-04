"""``yapbet-admin init-mode``: stamp a deployment with its mode, once (docs/spec/standalone-contract.md §1).

Runs as the owner role (``deployment_mode_event`` has no other writer). It refuses unless the ledger is **zero** (no
posting, no entry, every balance 0, no chain row; STANDALONE also no chain-kind account) and no mode is recorded yet,
so a database with data can never be stamped and a mode can never be replaced (the database repeats both rules:
``deployment_mode_event_zero_ledger`` and the append-only guard). The mode row and the singleton accounts of the mode
are written in one transaction, so a singleton never exists before its mode. A STANDALONE deployment needs an issuance
cap (yip, positive); a BACKED one has none.
"""

from __future__ import annotations

import secrets
from typing import Any
from uuid import uuid4

import psycopg
from psycopg.types.json import Jsonb

from yapbet.db import deployment
from yapbet.errors import InvalidState, ValidationFailed
from yapbet.ledger.posting import BIGINT_MAX, create_account, singleton_kinds

CHAIN_TABLES = (
    "chain_network",
    "reserve_address",
    "chain_tx",
    "deposit",
    "withdrawal",
    "chain_obligation",
    "chain_intent",
    "chain_intent_attempt",
)


def ledger_facts(conn: psycopg.Connection[Any], mode: deployment.Mode | None = None) -> dict[str, int]:
    """The facts a mode can be stamped on: all must be zero. Recorded in ``provenance_detail``.

    For ``STANDALONE`` the facts include ``chain_kind_accounts``: a database that has any chain-kind account (even at
    balance 0, as a pre-0012 ``bootstrap-ledger`` leaves) cannot become STANDALONE, because SA-1 would then freeze it
    permanently. Remedy: initialise it as YAPCHAIN_BACKED, or start from a fresh database (production starts fresh)."""
    facts: dict[str, int] = {}
    queries = [
        ("postings", "SELECT count(*) FROM posting"),
        ("entries", "SELECT count(*) FROM entry"),
        ("nonzero_balances", "SELECT count(*) FROM ledger_account WHERE balance <> 0"),
        *((f"{t}_rows", f"SELECT count(*) FROM {t}") for t in CHAIN_TABLES),  # fixed names
    ]
    if mode is deployment.Mode.STANDALONE:
        queries.append(
            (
                "chain_kind_accounts",
                "SELECT count(*) FROM ledger_account WHERE kind IN ('CHAIN_RESERVE','NETWORK_FEES','SUSPENSE_DEPOSIT')",
            )
        )  # = deployment.CHAIN_ACCOUNT_KINDS
    for name, query in queries:
        row = conn.execute(query).fetchone()
        assert row is not None
        facts[name] = int(row[0])
    return facts


def init_mode(
    conn: psycopg.Connection[Any],
    *,
    mode: deployment.Mode,
    operator_id: str,
    issuance_cap: int | None,
    tool_version: str,
) -> deployment.ModeRecord:
    """Write the one ``INIT`` row and the singleton accounts of ``mode`` (owner connection, own transaction)."""
    mode = deployment.Mode(mode)
    if mode is deployment.Mode.STANDALONE:
        if issuance_cap is None or not 1 <= issuance_cap <= BIGINT_MAX:
            raise ValidationFailed("a STANDALONE deployment needs an issuance cap of 1 or more yip (no default)")
    elif issuance_cap is not None:
        raise ValidationFailed("a YAPCHAIN_BACKED deployment has no issuance cap")
    if not 1 <= len(operator_id) <= 200:
        raise ValidationFailed("the operator id is 1-200 characters")
    with conn.transaction():
        existing = deployment.read(conn)
        if existing is not None:
            raise InvalidState(
                f"this deployment is already initialised as {existing.mode.value}; a mode is never changed",
                params={"mode": existing.mode.value},
            )
        facts = ledger_facts(conn, mode)
        if any(facts.values()):
            raise InvalidState(
                "a mode can be initialised only on a zero ledger without chain rows"
                + (" and, for STANDALONE, without chain-kind accounts" if mode is deployment.Mode.STANDALONE else ""),
                params={"facts": {k: v for k, v in facts.items() if v}},
            )
        conn.execute(
            """INSERT INTO deployment_mode_event (seq, kind, mode, operator_id, economy_id, issuance_cap, provenance,
                      provenance_detail)
               VALUES (1, 'INIT', %s, %s, %s, %s, 'ADMIN_INIT', %s)""",
            (
                mode.value,
                operator_id,
                uuid4(),
                issuance_cap,
                Jsonb({"tool": "yapbet-admin init-mode", "version": tool_version, "ledger_facts": facts,
                       "nonce": secrets.token_hex(8)}),
            ),
        )  # fmt: skip
        for kind in sorted(singleton_kinds(conn, mode)):
            create_account(conn, kind)
        record = deployment.require(conn)
    return record
