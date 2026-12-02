"""The ledger side of a reconciliation, read in one ``REPEATABLE READ READ ONLY`` snapshot (accounting §9.4 step 3–4).

The gateway role may ``SELECT`` the ledger and chain tables (ddl.sql §19 (e)); it never imports the application, so
the ledger-side queries are its own copies of accounting §7:

* ``Q20(H)`` — the asset mirror ``−(chain_reserve + network_fees)`` of the postings whose chain transaction has
  ``height ≤ H`` (stream A's ``yapbet.ledger.accounts.mirror_at`` is the same query on the application side);
* ``Q21(a, h)`` — ``nonce_baseline + #recorded transactions from a with height ≤ h``;
* the recorded transactions without a posting up to ``min(H, C)``, with whether each is the final transaction of
  an own intent (otherwise, from R, foreign) and whether it is a DEP-4 deposit waiting for the second node;
* the attempts of open own intents (``SIGNED``, ``BROADCAST``, ``UNKNOWN``): the only transactions that may explain
  a nonce advance above the cursor.
"""

from __future__ import annotations

from dataclasses import dataclass

from yapbet_gateway.db import Connection
from yapbet_gateway.errors import GatewayError

from .classify import OwnAttempt, RecordedTx, Snapshot

Q20_MIRROR_AT = """
SELECT -coalesce(sum(e.amount), 0)
  FROM entry e JOIN ledger_account a ON a.id = e.account_id
  JOIN posting p ON p.id = e.posting_id JOIN chain_tx t ON t.yap_tx_id = p.yap_tx_id
 WHERE a.kind IN ('CHAIN_RESERVE','NETWORK_FEES') AND t.height <= %s"""

Q21_EXPECTED_NONCES = """
SELECT r.address, r.nonce_baseline + (SELECT count(*) FROM chain_tx t WHERE t.sender = r.address AND t.height <= %s)
  FROM reserve_address r"""

UNPOSTED = """
SELECT t.yap_tx_id, t.height, t.op, t.sender, t.recipient, t.amount, t.fee, t.nonce,
       EXISTS (SELECT 1 FROM reserve_address r WHERE r.address = t.sender),
       EXISTS (SELECT 1 FROM reserve_address r WHERE r.address = t.recipient),
       EXISTS (SELECT 1 FROM chain_intent i WHERE i.final_yap_tx_id = t.yap_tx_id),
       EXISTS (SELECT 1 FROM deposit d WHERE d.yap_tx_id = t.yap_tx_id AND d.status = 'SEEN')
  FROM chain_tx t
 WHERE t.height <= %s AND NOT EXISTS (SELECT 1 FROM posting p WHERE p.yap_tx_id = t.yap_tx_id)
 ORDER BY t.height, t.tx_index"""

OPEN_ATTEMPTS = """
SELECT i.sender, i.nonce, o.op, o.amount, x.fee, EXISTS (SELECT 1 FROM reserve_address r WHERE r.address = o.recipient)
  FROM chain_intent i JOIN chain_obligation o ON o.id = i.obligation_id
  JOIN chain_intent_attempt x ON x.intent_id = i.id
 WHERE i.status IN ('SIGNED','BROADCAST','UNKNOWN')"""


@dataclass(frozen=True, slots=True)
class LedgerTotals:
    """Current balances (not as of H): the mirror and liabilities + operator funds (ACC-1 cross-check, info)."""

    mirror_now: int
    liabilities_and_operator_funds: int


def cursor_height(conn: Connection) -> int:
    row = conn.execute("SELECT cursor_height FROM chain_network").fetchone()
    if row is None:  # pragma: no cover - a singleton / aggregate row always exists
        raise GatewayError("unexpected empty answer from the database")
    return int(row[0])


def unposted(conn: Connection, up_to: int) -> list[RecordedTx]:
    return [
        RecordedTx(
            yap_tx_id=bytes(r[0]).hex(),
            height=int(r[1]),
            op=str(r[2]),
            sender=str(r[3]),
            recipient=r[4],
            amount=int(r[5]),
            fee=int(r[6]),
            nonce=int(r[7]),
            from_reserve=bool(r[8]),
            to_reserve=bool(r[9]),
            own=bool(r[10]),
            waiting_second_node=bool(r[11]),
        )
        for r in conn.execute(UNPOSTED, (up_to,)).fetchall()
    ]


def totals(conn: Connection) -> LedgerTotals:
    row = conn.execute(
        """SELECT -coalesce(sum(balance) FILTER (WHERE kind IN ('CHAIN_RESERVE','NETWORK_FEES')), 0),
                  coalesce(sum(balance) FILTER (WHERE kind NOT IN ('CHAIN_RESERVE','NETWORK_FEES')), 0)
             FROM ledger_account"""
    ).fetchone()
    if row is None:  # pragma: no cover - a singleton / aggregate row always exists
        raise GatewayError("unexpected empty answer from the database")
    return LedgerTotals(int(row[0]), int(row[1]))


def read_snapshot(conn: Connection, cut_height: int) -> tuple[Snapshot, LedgerTotals]:
    """One ``REPEATABLE READ READ ONLY`` transaction: every figure is of the same database state."""
    with conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        c = cursor_height(conn)
        upto = min(cut_height, c)
        mirror_row = conn.execute(Q20_MIRROR_AT, (cut_height,)).fetchone()
        if mirror_row is None:  # pragma: no cover - a singleton / aggregate row always exists
            raise GatewayError("unexpected empty answer from the database")
        expected = {str(a): int(n) for a, n in conn.execute(Q21_EXPECTED_NONCES, (upto,)).fetchall()}
        attempts = tuple(
            OwnAttempt(str(r[0]), int(r[1]), str(r[2]), int(r[3]), int(r[4]), bool(r[5]))
            for r in conn.execute(OPEN_ATTEMPTS).fetchall()
        )
        snap = Snapshot(c, int(mirror_row[0]), expected, tuple(unposted(conn, upto)), attempts)
        return snap, totals(conn)


def ingested_up_to(conn: Connection, height: int) -> bool:
    """The watcher reached ``height`` and every recorded transaction up to it has its posting (step 3) or is a deposit
    the application ingested ``SEEN``, waiting for the second node (DEP-4; counted as unposted by the classification,
    never as missing ingestion)."""
    with conn.transaction():
        c = cursor_height(conn)
        if c < height:
            return False
        row = conn.execute(
            """SELECT 1 FROM chain_tx t WHERE t.height <= %s
                 AND NOT EXISTS (SELECT 1 FROM posting p WHERE p.yap_tx_id = t.yap_tx_id)
                 AND NOT EXISTS (SELECT 1 FROM deposit d WHERE d.yap_tx_id = t.yap_tx_id AND d.status = 'SEEN')
               LIMIT 1""",
            (height,),
        ).fetchone()
        return row is None
