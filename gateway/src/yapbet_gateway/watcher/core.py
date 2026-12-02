"""``chain_watcher`` (state machines §10, §11.3; accounting §3.5, §9.4; M1.2 contract §6–§7).

Follows final blocks on YapBet's **own** node from the durable cursor (``chain_network.cursor_height``) and records
observations only:

* every transaction of a block that touches the reserve set R (sender or recipient) and **executed** (result code
  0 in ``block_results``, confirmed by ABCI ``/tx/<yap_tx_id>`` = executed with that inclusion, and for a sender in R
  by ``/executed/<sender>/<nonce>`` naming this ``tx_id``) becomes one ``chain_tx`` row with both identifiers,
  sender, recipient, amount, fee, nonce, memo, height, index and block time — never from an explorer (F3–F14);
* an inclusion with a non-zero code is logged, never recorded and never credited (F5; DDL ``chain_tx`` comment);
* an own attempt that executed sets its intent ``FINAL`` (``final_yap_tx_id``) by compare-and-set, in the block's
  transaction — the only writer of ``FINAL`` (contract §6.2);
* an executed transaction **from** R that is no attempt of an intent is *foreign* (ACC-18): recorded (a fact) and
  reported, so the service runs an event reconciliation at once, which classifies it ``SHORTFALL`` and raises the
  freezes; inbound transfers from unknown senders are ordinary arrivals (suspense by ``chain_ingest``);
* the cursor moves to the block in the same transaction (monotonic trigger, compare-and-set): a block is recorded
  completely or not at all; re-reading a block (restart, a second instance) inserts nothing twice
  (``ON CONFLICT DO NOTHING`` on the primary key and the unique keys; the existing row must be the same fact).

Fail closed (the cursor does not advance, :class:`WatcherStop`): an amount or fee beyond ``BIGINT`` (accounting
§3.5, T-CHAIN-14), node answers that disagree about an execution, an executed transaction from R that cannot be
represented (not a transfer or burn), an executed transaction the strict decoder rejects, or a recorded fact that
differs from the block. Network identity is checked before anything is written (T-CHAIN-10).

No lock is held across a node call (database design §8.1): the block and its verifications are read first, then one
short transaction locks the cursor row, re-checks that the block is still the next one and writes.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from enum import StrEnum

import psycopg

from yapbet_gateway.adapter import ChainAdapter
from yapbet_gateway.bech32m import encode_address
from yapbet_gateway.db import Connection, transaction
from yapbet_gateway.decoder import BurnPayload, DecodedTx, DecodeError, TransferPayload, decode_signed_tx
from yapbet_gateway.errors import GatewayError, NetworkMismatch
from yapbet_gateway.model import Block, BlockTx

log = logging.getLogger("yapbet_gateway.watcher")

BIGINT_MAX = 2**63 - 1
FINALISABLE = ("SIGNED", "BROADCAST", "UNKNOWN")  # chain_intent_guard: → FINAL only from these


class WatcherStop(GatewayError):
    """The watcher stops at a block (cursor unchanged) and alerts; a person must look at it."""

    def __init__(self, height: int, reason: str, detail: str = "") -> None:
        super().__init__(f"watcher stopped at block {height}: {reason} {detail}".strip())
        self.height = height
        self.reason = reason


class Direction(StrEnum):
    INBOUND = "INBOUND"  # outside R -> R
    OUTBOUND = "OUTBOUND"  # R -> outside R (or a burn from R)
    INTERNAL = "INTERNAL"  # R -> R


@dataclass(frozen=True, slots=True)
class Observed:
    """One executed reserve transaction of a block, as recorded."""

    yap_tx_id: str
    cometbft_tx_hash: str
    height: int
    index: int
    block_time_ms: int
    op: str
    sender: str
    recipient: str | None
    amount: int
    fee: int
    nonce: int
    memo: bytes
    direction: Direction
    funding_source: bool  # sender is a configured operator funding address (the faucet)


@dataclass(frozen=True, slots=True)
class FailedInclusion:
    yap_tx_id: str
    height: int
    index: int
    code: int
    code_name: str
    touches_reserve: bool


@dataclass
class BlockReport:
    height: int
    block_hash: str | None = None  # CometBFT block id; stored as chain_network.cursor_block_hash with the cursor
    recorded: list[Observed] = field(default_factory=list)  # newly inserted
    already: list[str] = field(default_factory=list)  # already recorded (re-read)
    failed: list[FailedInclusion] = field(default_factory=list)
    finalised: list[str] = field(default_factory=list)  # intent ids set FINAL here
    foreign: list[Observed] = field(default_factory=list)  # executed from R, no own attempt
    skipped: bool = False  # another instance recorded the block first


@dataclass
class WatchReport:
    from_height: int
    to_height: int
    blocks: list[BlockReport] = field(default_factory=list)

    @property
    def reserve_activity(self) -> bool:
        return any(b.recorded for b in self.blocks)

    @property
    def foreign(self) -> list[Observed]:
        return [o for b in self.blocks for o in b.foreign]


@dataclass(frozen=True, slots=True)
class Network:
    chain_id: str
    genesis_hash: bytes
    hrp: str
    cursor_height: int
    cursor_block_hash: bytes | None = None


def read_network(conn: Connection) -> Network:
    with transaction(conn):
        row = conn.execute(
            "SELECT chain_id, genesis_hash, address_hrp, cursor_height, cursor_block_hash FROM chain_network"
        ).fetchone()
    if row is None:
        raise GatewayError("chain_network is not configured (deployment bootstrap)")
    return Network(str(row[0]), bytes(row[1]), str(row[2]), int(row[3]), None if row[4] is None else bytes(row[4]))


def reserve_roles(conn: Connection) -> dict[str, str]:
    """Every address of R (retired ones included) and its role."""
    with transaction(conn):
        return {str(a): str(r) for a, r in conn.execute("SELECT address, role FROM reserve_address").fetchall()}


def check_network(adapter: ChainAdapter, network: Network) -> int:
    """Refuse a node of another network (chain id or genesis hash, T-CHAIN-10); returns the node's height."""
    ident = adapter.network_identity()
    if ident.chain_id != network.chain_id or bytes.fromhex(ident.genesis_hash) != network.genesis_hash:
        raise NetworkMismatch(
            f"own node reports {ident.chain_id}/{ident.genesis_hash}, configured {network.chain_id}/"
            f"{network.genesis_hash.hex()}"
        )
    return ident.height


class Watcher:
    def __init__(
        self,
        conn: Connection,
        adapter: ChainAdapter,
        *,
        funding_addresses: frozenset[str] = frozenset(),
        max_blocks_per_run: int = 1000,
    ) -> None:
        self.conn = conn
        self.adapter = adapter
        self.funding_addresses = funding_addresses
        self.max_blocks_per_run = max_blocks_per_run

    # ------------------------------------------------------------------ classification (no database writes)

    def _decode(self, height: int, btx: BlockTx) -> DecodedTx | None:
        try:
            return decode_signed_tx(btx.tx_bytes)
        except DecodeError as e:
            if btx.code == 0:
                raise WatcherStop(height, "UNDECODABLE_EXECUTED_TX", f"{btx.ids.yap_tx_id}: {e}") from e
            return None

    def classify_block(self, block: Block, roles: dict[str, str], hrp: str) -> BlockReport:
        """Executed reserve transactions of ``block``, verified against the node (no writes)."""
        report = BlockReport(height=block.height, block_hash=block.hash or None)
        for btx in block.txs:
            tx = self._decode(block.height, btx)
            if tx is None:
                continue
            sender = encode_address(hrp, tx.sender_account_id)
            recipient = (
                encode_address(hrp, tx.payload.to_account_id) if isinstance(tx.payload, TransferPayload) else None
            )
            touches = sender in roles or (recipient is not None and recipient in roles)
            if btx.code != 0:
                report.failed.append(
                    FailedInclusion(btx.ids.yap_tx_id, block.height, btx.index, btx.code, btx.code_name, touches)
                )
                if touches:
                    log.warning(
                        "failed inclusion touching the reserve (not recorded, not credited): %s at %d/%d code %s",
                        btx.ids.yap_tx_id,
                        block.height,
                        btx.index,
                        btx.code_name,
                    )
                continue
            if not touches:
                continue
            if not isinstance(tx.payload, TransferPayload | BurnPayload):
                raise WatcherStop(block.height, "UNREPRESENTABLE_RESERVE_TX", btx.ids.yap_tx_id)
            amount = tx.payload.amount
            if amount > BIGINT_MAX or tx.fee > BIGINT_MAX or tx.nonce > BIGINT_MAX:
                raise WatcherStop(block.height, "AMOUNT_BEYOND_BIGINT", btx.ids.yap_tx_id)
            self._verify_execution(block.height, btx, sender, tx.nonce, sender in roles)
            if sender in roles:
                direction = Direction.INTERNAL if recipient is not None and recipient in roles else Direction.OUTBOUND
            else:
                direction = Direction.INBOUND
            report.recorded.append(
                Observed(
                    yap_tx_id=btx.ids.yap_tx_id,
                    cometbft_tx_hash=btx.ids.cometbft_tx_hash,
                    height=block.height,
                    index=btx.index,
                    block_time_ms=block.time_ms,
                    op="TRANSFER" if recipient is not None else "BURN",
                    sender=sender,
                    recipient=recipient,
                    amount=amount,
                    fee=tx.fee,
                    nonce=tx.nonce,
                    memo=tx.memo,
                    direction=direction,
                    funding_source=sender in self.funding_addresses,
                )
            )
        return report

    def _verify_execution(self, height: int, btx: BlockTx, sender: str, nonce: int, from_reserve: bool) -> None:
        inc = self.adapter.tx_inclusions(btx.ids.yap_tx_id)
        here = [i for i in inc.inclusions if i.height == height and i.index == btx.index]
        if not inc.executed or not here or here[0].code != 0:
            raise WatcherStop(height, "EXECUTION_NOT_CONFIRMED", f"/tx/{btx.ids.yap_tx_id} disagrees with the block")
        if from_reserve:
            ex = self.adapter.executed(sender, nonce)
            if not ex.exists or ex.yap_tx_id != btx.ids.yap_tx_id or ex.height != height:
                raise WatcherStop(height, "EXECUTION_NOT_CONFIRMED", f"/executed/{sender}/{nonce} disagrees")

    # ------------------------------------------------------------------ recording (one transaction per block)

    def _insert(self, o: Observed) -> bool:
        row = self.conn.execute(
            """INSERT INTO chain_tx (yap_tx_id, cometbft_tx_hash, height, tx_index, block_time_ms, op, sender,
                      recipient, amount, fee, nonce, memo)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT DO NOTHING RETURNING yap_tx_id""",
            (
                bytes.fromhex(o.yap_tx_id),
                bytes.fromhex(o.cometbft_tx_hash),
                o.height,
                o.index,
                o.block_time_ms,
                o.op,
                o.sender,
                o.recipient,
                o.amount,
                o.fee,
                o.nonce,
                o.memo,
            ),
        ).fetchone()
        if row is not None:
            return True
        same = self.conn.execute(
            """SELECT 1 FROM chain_tx WHERE yap_tx_id = %s AND cometbft_tx_hash = %s AND height = %s
                  AND tx_index = %s AND sender = %s AND recipient IS NOT DISTINCT FROM %s AND amount = %s
                  AND fee = %s AND nonce = %s AND memo = %s""",
            (
                bytes.fromhex(o.yap_tx_id),
                bytes.fromhex(o.cometbft_tx_hash),
                o.height,
                o.index,
                o.sender,
                o.recipient,
                o.amount,
                o.fee,
                o.nonce,
                o.memo,
            ),
        ).fetchone()
        if same is None:
            raise WatcherStop(o.height, "RECORDED_FACT_DIFFERS", o.yap_tx_id)
        return False

    def _finalise(self, o: Observed) -> str | None:
        """Set the intent whose attempt this is ``FINAL`` (compare-and-set). Returns its id, or None if the
        transaction is no attempt of an intent (foreign) or the intent cannot be final (an anomaly)."""
        tid = bytes.fromhex(o.yap_tx_id)
        for _ in range(5):
            row = self.conn.execute(
                """SELECT i.id, i.status FROM chain_intent_attempt x JOIN chain_intent i ON i.id = x.intent_id
                    WHERE x.yap_tx_id = %s AND i.sender = %s AND i.nonce = %s""",
                (tid, o.sender, o.nonce),
            ).fetchone()
            if row is None:
                return None
            intent_id, status = row[0], str(row[1])
            if status == "FINAL":
                return str(intent_id)
            if status not in FINALISABLE:
                log.critical("own attempt %s executed but its intent %s is %s", o.yap_tx_id, intent_id, status)
                return None
            cur = self.conn.execute(
                """UPDATE chain_intent SET status = 'FINAL', final_yap_tx_id = %s, updated_at = clock_timestamp()
                    WHERE id = %s AND status = %s""",
                (tid, intent_id, status),
            )
            if cur.rowcount == 1:
                return str(intent_id)
        raise WatcherStop(o.height, "INTENT_CAS_CONTENTION", o.yap_tx_id)

    def record_block(self, report: BlockReport) -> BlockReport:
        """Write one classified block and move the cursor to it, atomically."""
        h = report.height
        with transaction(self.conn):
            cur = self.conn.execute("SELECT cursor_height FROM chain_network WHERE id = 1 FOR UPDATE").fetchone()
            if cur is None:  # pragma: no cover - a singleton / aggregate row always exists
                raise GatewayError("unexpected empty answer from the database")
            if int(cur[0]) >= h:
                report.skipped = True  # another instance recorded it first
                return report
            if int(cur[0]) != h - 1:
                raise WatcherStop(h, "CURSOR_GAP", f"cursor at {cur[0]}")
            inserted: list[Observed] = []
            for o in report.recorded:
                if self._insert(o):
                    inserted.append(o)
                else:
                    report.already.append(o.yap_tx_id)
                if o.direction is not Direction.INBOUND:
                    intent = self._finalise(o)
                    if intent is None:
                        report.foreign.append(o)
                    else:
                        report.finalised.append(intent)
            self.conn.execute(
                """UPDATE chain_network SET cursor_height = %s, cursor_block_hash = %s,
                          cursor_updated_at = clock_timestamp()
                    WHERE id = 1 AND cursor_height = %s""",
                (h, None if report.block_hash is None else bytes.fromhex(report.block_hash), h - 1),
            )
        report.recorded = inserted
        for o in report.foreign:
            log.critical(
                "foreign transaction from reserve address %s: %s (nonce %d, %d yip + fee %d) at height %d",
                o.sender,
                o.yap_tx_id,
                o.nonce,
                o.amount,
                o.fee,
                o.height,
            )
        return report

    # ------------------------------------------------------------------ the loop step

    def run_once(self, *, up_to: int | None = None) -> WatchReport:
        """Record every final block after the cursor up to the node's height (or ``up_to``), oldest first."""
        network = read_network(self.conn)
        node_height = check_network(self.adapter, network)
        target = min(node_height, up_to) if up_to is not None else node_height
        target = min(target, network.cursor_height + self.max_blocks_per_run)
        report = WatchReport(from_height=network.cursor_height + 1, to_height=target)
        roles = reserve_roles(self.conn)
        if network.cursor_block_hash is not None and network.cursor_height < node_height:
            at_cursor = self.adapter.block(network.cursor_height)
            if at_cursor is not None and at_cursor.hash and bytes.fromhex(at_cursor.hash) != network.cursor_block_hash:
                raise WatcherStop(network.cursor_height, "CURSOR_BLOCK_MISMATCH",
                                  f"node has {at_cursor.hash}, recorded {network.cursor_block_hash.hex()}")  # fmt: skip
        h = network.cursor_height + 1
        while h <= target:
            block = self.adapter.block(h)
            if block is None:
                break  # not available yet on the own node
            if block.height != h:
                raise WatcherStop(h, "BLOCK_HEIGHT_MISMATCH", f"node returned {block.height}")
            classified = self.classify_block(block, roles, network.hrp)
            try:
                done = self.record_block(classified)
            except psycopg.errors.CheckViolation as e:  # a chain guard refused: stop, do not skip
                raise WatcherStop(h, "DATABASE_REFUSED", str(e).splitlines()[0]) from e
            report.blocks.append(done)
            h += 1
        return report
