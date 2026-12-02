"""Fixtures of stream C's deposit tests: a migrated database with the chain network, the reserve, the singleton
accounts and an operator; the owner connection stands in for the gateway (chain facts, intents, attempts); A's
invariant queries (accounting §7) run at teardown."""

from __future__ import annotations

import secrets
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

import pytest
from psycopg_pool import ConnectionPool

from tests.support import factories as f
from tests.support.testdb import TestDatabase
from yapbet.config import load_settings
from yapbet.db.tx import transaction
from yapbet.ledger.accounts import bootstrap_singletons
from yapbet.ledger.invariants import violations
from yapbet.transfers.deposits import sealing
from yapbet.transfers.deposits.attribution import FundingConfig
from yapbet.transfers.deposits.ingest import IngestReport, run_once
from yapbet.transfers.deposits.sealing import DepositCodeSealer
from yapbet.transfers.receipts import ReceiptIssuer

FAUCET = f.tyap_address()
FUNDING = FundingConfig(
    funding_addresses=frozenset({FAUCET}),
    grant_memo=b"yapbet-grant-budget",
    fee_float_memo=b"yapbet-fee-float",
    equity_memo=b"yapbet-equity",
)


@dataclass
class World:
    db: TestDatabase
    pool: ConnectionPool
    reserve: f.Reserve
    owner: Any
    operator: UUID
    sealer: DepositCodeSealer | None = None  # M1.5: deposit codes are sealed (SEC-DC2)
    receipts: ReceiptIssuer | None = None  # M1.5: deposit receipts at CREDITED (canonical formats §5.11)
    check_invariants: bool = True

    def tx(self) -> Any:
        return transaction(self.pool, strict_lock_order=True)

    def scalar(self, query: str, *params: Any) -> Any:
        with self.pool.connection() as conn:
            row = conn.execute(query, params).fetchone()  # type: ignore[arg-type]
        return None if row is None else row[0]

    def rows(self, query: str, *params: Any) -> list[tuple[Any, ...]]:
        with self.pool.connection() as conn:
            return conn.execute(query, params).fetchall()  # type: ignore[arg-type]

    def balance(self, kind: str, user_id: UUID | None = None) -> int:
        if user_id is None:
            return int(self.scalar("SELECT balance FROM ledger_account WHERE kind = %s", kind) or 0)
        return int(
            self.scalar("SELECT balance FROM ledger_account WHERE kind = %s AND user_id = %s", kind, user_id) or 0
        )

    def user(self, status: str = "ACTIVE") -> UUID:
        with self.tx() as tx:
            return f.create_user(tx, status=status)

    def code(self, user_id: UUID) -> str:
        from yapbet.transfers.deposits import codes  # noqa: PLC0415

        with self.tx() as tx:
            code = codes.ensure_code(tx, user_id, sealer=self.sealer).code
        assert code is not None
        return code

    def arrive(self, amount: int, *, memo: bytes = b"", sender: str | None = None, to: str | None = None,
               height: int | None = None) -> bytes:  # fmt: skip
        """An executed inbound transfer recorded by the 'gateway' (owner)."""
        return f.record_chain_tx(
            self.owner, sender=sender or f.tyap_address(), recipient=to or self.reserve.hot, amount=amount, memo=memo,
            height=height,
        )  # fmt: skip

    def ingest(self) -> IngestReport:
        return run_once(self.pool, FUNDING, strict_lock_order=True, sealer=self.sealer, receipts=self.receipts)

    def deposit(self, yap_tx_id: bytes) -> tuple[Any, ...] | None:
        rows = self.rows(
            "SELECT id, status, purpose, user_id, deposit_code_id FROM deposit WHERE yap_tx_id = %s", yap_tx_id
        )
        return rows[0] if rows else None

    def postings(self, yap_tx_id: bytes) -> list[tuple[Any, ...]]:
        return self.rows("SELECT kind, idempotency_key FROM posting WHERE yap_tx_id = %s", yap_tx_id)

    def entries(self, key: str) -> dict[str, int]:
        rows = self.rows(
            """SELECT a.kind, a.user_id, e.amount FROM entry e JOIN posting p ON p.id = e.posting_id
                 JOIN ledger_account a ON a.id = e.account_id WHERE p.idempotency_key = %s""",
            key,
        )
        return {(f"{k}:{u}" if u else k): int(m) for k, u, m in rows}


@pytest.fixture
def world(db: TestDatabase, app_pool: ConnectionPool) -> Iterator[World]:
    owner = db.owner()
    reserve = f.setup_chain(owner)
    with transaction(app_pool, strict_lock_order=True) as tx:
        bootstrap_singletons(tx)
        operator = f.create_staff(tx)
    settings = load_settings(db.env())
    w = World(db, app_pool, reserve, owner, operator, sealing.from_settings(settings),
              ReceiptIssuer.from_settings(settings, db.cluster.log_signer()))  # fmt: skip
    try:
        yield w
        if w.check_invariants:
            with app_pool.connection() as conn, conn.transaction():
                conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                found = violations(conn)
            assert found == {}, f"invariant violations at teardown: {found}"
    finally:
        owner.close()


# --- the gateway's part, written by the owner (tests only) -------------------------------------------------------


def gateway_attempt(w: World, obligation_id: UUID, *, nonce: int | None = None) -> tuple[UUID, bytes]:
    """Intent (SIGNED) + one attempt for an obligation, as stream B's G1–G3 write them. Returns (intent, tx id)."""
    ob = w.owner.execute(
        """SELECT sender, op, recipient, amount, max_fee, memo FROM yapbet.chain_obligation WHERE id = %s""",
        (obligation_id,),
    ).fetchone()
    sender, op, recipient, amount, max_fee, memo = ob
    n = (
        nonce
        if nonce is not None
        else w.owner.execute("SELECT next_nonce FROM yapbet.reserve_address WHERE address = %s", (sender,)).fetchone()[
            0
        ]
    )
    raw = secrets.token_bytes(200)
    import hashlib  # noqa: PLC0415

    yap_tx_id = hashlib.sha256(b"\x0bYAP/txid/v1" + raw).digest()
    iid = uuid4()
    with w.owner.transaction():
        w.owner.execute("INSERT INTO yapbet.chain_intent (id, obligation_id, sender, nonce) VALUES (%s, %s, %s, %s)",
                        (iid, obligation_id, sender, n))  # fmt: skip
        w.owner.execute(
            """INSERT INTO yapbet.chain_intent_attempt (id, intent_id, attempt_no, yap_tx_id, cometbft_tx_hash,
                      signed_bytes, chain_id, fee, expires_at_ms, tx_sender, tx_nonce, tx_op, tx_recipient, tx_amount,
                      tx_memo, verified_at)
               VALUES (%s, %s, 1, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, clock_timestamp())""",
            (uuid4(), iid, yap_tx_id, hashlib.sha256(raw).digest(), raw, f.CHAIN_ID, max_fee, 1_900_000_000_000,
             sender, n, op, recipient, amount, memo),
        )  # fmt: skip
        w.owner.execute("UPDATE yapbet.chain_intent SET status = 'SIGNED' WHERE id = %s", (iid,))
        w.owner.execute("UPDATE yapbet.reserve_address SET next_nonce = %s WHERE address = %s", (n + 1, sender))
    return iid, yap_tx_id


def gateway_execute(w: World, intent_id: UUID, yap_tx_id: bytes) -> None:
    """The watcher records the executed attempt and sets its intent FINAL (one transaction)."""
    row = w.owner.execute(
        """SELECT x.tx_sender, x.tx_recipient, x.tx_amount, x.fee, x.tx_nonce, x.tx_memo
             FROM yapbet.chain_intent_attempt x WHERE x.yap_tx_id = %s""",
        (yap_tx_id,),
    ).fetchone()
    sender, recipient, amount, fee, nonce, memo = row
    height = w.owner.execute("SELECT coalesce(max(height), 0) + 1 FROM yapbet.chain_tx").fetchone()[0]
    with w.owner.transaction():
        w.owner.execute(
            """INSERT INTO yapbet.chain_tx (yap_tx_id, cometbft_tx_hash, height, tx_index, block_time_ms, op, sender,
                      recipient, amount, fee, nonce, memo)
               VALUES (%s, %s, %s, 0, 1700000000000, 'TRANSFER', %s, %s, %s, %s, %s, %s)""",
            (yap_tx_id, secrets.token_bytes(32), height, sender, recipient, amount, fee, nonce, memo),
        )
        w.owner.execute(
            "UPDATE yapbet.chain_intent SET status = 'FINAL', final_yap_tx_id = %s WHERE id = %s",
            (yap_tx_id, intent_id),
        )


def gateway_prove_not_executed(w: World, intent_id: UUID) -> None:
    """A non-execution proof for every attempt; intent BROADCAST → NOT_EXECUTED (stream B's service)."""
    with w.owner.transaction():
        w.owner.execute("UPDATE yapbet.chain_intent SET status = 'BROADCAST' WHERE id = %s", (intent_id,))
        w.owner.execute(
            """UPDATE yapbet.chain_intent_attempt SET proof_height = 99, proof_block_time_ms = 1900000000001,
                      proof_nonce = (SELECT nonce FROM yapbet.chain_intent WHERE id = %s), proven_at = clock_timestamp()
                WHERE intent_id = %s""",
            (intent_id, intent_id),
        )
        w.owner.execute("UPDATE yapbet.chain_intent SET status = 'NOT_EXECUTED' WHERE id = %s", (intent_id,))
