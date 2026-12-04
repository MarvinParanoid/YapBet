"""EXPERIMENTAL (standalone migration PoC): the invariant sets of the design (sections 7.2 and 11).

* STANDALONE set: the repository's checks minus the chain checks, ACC-4 with the contra account, ``SA-1/2/4``.
* BACKED set: the repository's checks with ACC-2 amended by the migration clause, plus ``MIG-1..4`` once a
  ``MIGRATION`` mode row exists. The repository's ``QUERIES`` are not edited.
"""

from __future__ import annotations

from typing import Any

import psycopg

from yapbet.ledger import invariants as inv

BASE = {c.acc: c for c in inv.QUERIES}
CHAIN_ONLY = {"ACC-2", "ACC-4", "ACC-15", "ACC-16", "ACC-17", "ACC-18", "ACC-23", "ACC-24", "ACC-26"}

ACC4_SA = inv.Check("ACC-4", "Q4S", """SELECT id, kind, balance FROM ledger_account
 WHERE (kind NOT IN ('CHAIN_RESERVE','ISSUANCE') AND balance < 0) OR (kind IN ('CHAIN_RESERVE','ISSUANCE') AND balance > 0)""")
SA1 = inv.Check("SA-1", "SA1", """SELECT 'chain_tx' FROM chain_tx UNION ALL SELECT 'chain_network' FROM chain_network
 UNION ALL SELECT 'reserve_address' FROM reserve_address UNION ALL SELECT 'deposit' FROM deposit
 UNION ALL SELECT 'withdrawal' FROM withdrawal
 UNION ALL SELECT p.id::text FROM posting p JOIN entry e ON e.posting_id = p.id JOIN ledger_account a ON a.id = e.account_id
            WHERE a.kind IN ('CHAIN_RESERVE','NETWORK_FEES')""")
SA2 = inv.Check("SA-2", "SA2", """SELECT x.i::text, x.o::text FROM (SELECT coalesce(sum(balance) FILTER (WHERE kind = 'ISSUANCE'), 0) i,
        coalesce(sum(balance) FILTER (WHERE kind <> 'ISSUANCE'), 0) o FROM ledger_account) x WHERE -x.i <> x.o
 UNION ALL SELECT p.id::text, p.kind FROM posting p JOIN entry e ON e.posting_id = p.id JOIN ledger_account a ON a.id = e.account_id
            WHERE a.kind = 'ISSUANCE' AND p.kind NOT IN ('ISSUANCE_FUNDING','ISSUANCE_RETIREMENT')""")
SA4 = inv.Check("SA-4", "SA4", "SELECT count(*) FROM ledger_account WHERE kind = 'ISSUANCE' HAVING count(*) <> 1")

_orig = BASE["ACC-2"].sql
_marker = "   AND (p.kind NOT IN"
_head, _inner = _orig.split(_marker)
_inner = "(p.kind NOT IN" + _inner
ACC2_AMENDED = inv.Check("ACC-2", "Q2M", _head + "   AND ((p.kind <> 'MIGRATION_FUNDING' AND " + _inner + """)
        OR (p.kind = 'MIGRATION_FUNDING' AND NOT EXISTS (SELECT 1 FROM chain_tx t JOIN migration_funding_tx m ON m.yap_tx_id = t.yap_tx_id
                          WHERE t.yap_tx_id = p.yap_tx_id AND -e.amount = t.amount
                            AND t.recipient IN (SELECT address FROM reserve_address)
                            AND t.sender NOT IN (SELECT address FROM reserve_address))))""")

MIG = (
    inv.Check("MIG-1", "MIG1", """SELECT 'issuance balance' FROM ledger_account WHERE kind = 'ISSUANCE' AND balance <> 0
 UNION ALL SELECT p.id::text FROM posting p JOIN entry e ON e.posting_id = p.id JOIN ledger_account a ON a.id = e.account_id
            WHERE a.kind = 'ISSUANCE' AND p.kind NOT IN ('ISSUANCE_FUNDING','ISSUANCE_RETIREMENT','MIGRATION_FUNDING')"""),
    inv.Check("MIG-2", "MIG2", """SELECT m.seq::text FROM deployment_mode_event m WHERE m.kind = 'MIGRATION' AND m.funded_total <>
   (SELECT -coalesce(sum(e.amount), 0) FROM posting p JOIN entry e ON e.posting_id = p.id JOIN ledger_account a ON a.id = e.account_id
     WHERE p.kind = 'MIGRATION_FUNDING' AND a.kind = 'CHAIN_RESERVE')"""),
    inv.Check("MIG-3", "MIG3", """SELECT encode(m.yap_tx_id, 'hex') FROM migration_funding_tx m
 WHERE NOT EXISTS (SELECT 1 FROM posting p WHERE p.kind = 'MIGRATION_FUNDING' AND p.yap_tx_id = m.yap_tx_id)
    OR EXISTS (SELECT 1 FROM deposit d WHERE d.yap_tx_id = m.yap_tx_id)
 UNION ALL SELECT p.id::text FROM posting p WHERE p.kind = 'MIGRATION_FUNDING'
   AND NOT EXISTS (SELECT 1 FROM migration_funding_tx m WHERE m.yap_tx_id = p.yap_tx_id)"""),
    inv.Check("MIG-4", "MIG4", """SELECT p.id::text FROM posting p, deployment_mode_event m WHERE m.kind = 'MIGRATION'
   AND p.kind IN ('ISSUANCE_FUNDING','ISSUANCE_RETIREMENT') AND p.created_txid > m.cut_txid"""),
)


def check_set(mode: str, migrated: bool) -> list[inv.Check]:
    if mode == "STANDALONE":
        return [c for c in inv.QUERIES if c.acc not in CHAIN_ONLY] + [ACC4_SA, SA1, SA2, SA4]
    base = [ACC2_AMENDED if c.acc == "ACC-2" else c for c in inv.QUERIES]
    return base + (list(MIG) if migrated else [])


def run(conn: psycopg.Connection[Any], mode: str) -> dict[str, Any]:
    """All checks on one REPEATABLE READ snapshot; failures by id (empty dict = pass)."""
    migrated = bool(conn.execute("SELECT count(*) FROM deployment_mode_event WHERE kind = 'MIGRATION'").fetchone()[0])  # type: ignore[index]
    conn.rollback()
    with conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        out = {f.acc: f.as_json() for f in (inv.run_query(conn, c) for c in check_set(mode, migrated)) if f is not None}
        for acc, fn in (("ACC-10", lambda: inv.check_settlement_determinism(conn, None)),
                        ("AUDIT", lambda: inv.check_audit_chain(conn)), ("LOG", lambda: inv.check_community_logs(conn))):  # fmt: skip
            found = fn()
            if found is not None:
                out[acc] = found.as_json()
    return out


def ran(conn: psycopg.Connection[Any], mode: str) -> list[str]:
    migrated = bool(conn.execute("SELECT count(*) FROM deployment_mode_event WHERE kind = 'MIGRATION'").fetchone()[0])  # type: ignore[index]
    conn.rollback()
    return [c.acc for c in check_set(mode, migrated)] + ["ACC-10", "AUDIT", "LOG"]
