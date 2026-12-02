"""C1: a deterministic in-process YapChain v2 model implementing :class:`ChainAdapter`.

Modelled (protocol.md §6): strict decoding, stateless checks S1–S11 (signature: the fake signer's), the admission
window by CONSENSUS time ``[expires_at_ms − max_tx_ttl_ms, expires_at_ms]``, sequential nonces, failed transactions
not consuming the nonce, ``min_fee``, the account-creation surcharge (T8), memo limit, history queries
``/executed`` and ``/tx`` and the CometBFT hash index. Blocks are produced only when the test says so
(``produce_block`` / ``heartbeat``): consensus time is controlled by the test, never the wall clock.

Fault injection: lost responses, refused connections, a lost mempool on restart, chain stall, duplicate delivery,
a CheckTx clock running ahead of consensus time (F2: ``ERR_EXPIRED`` at admission before any final block passes
the expiry) and a byzantine proposer that includes failing transactions (F5).

A fake success is never a real-chain success: ``is_real`` is False.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field

from .bech32m import decode_address, encode_address
from .decoder import BurnPayload, DecodedTx, DecodeError, TransferPayload, decode_signed_tx
from .errors import ChainUnavailable
from .hashing import TxIdentifiers
from .model import (
    CODE_BY_NAME,
    AccountState,
    Block,
    BlockTx,
    ChainParams,
    CometTxResult,
    Execution,
    Inclusion,
    NetworkIdentity,
    SubmitKind,
    SubmitOutcome,
    TxInclusions,
    code_name,
)
from .testing.fake_signer import fake_signature

U64_MAX = 2**64 - 1


def _block_hash(prev: str, height: int, txs: list[BlockTx] | tuple[BlockTx, ...]) -> str:
    """A deterministic stand-in for the CometBFT block id (chains the previous one; fake chain only)."""
    h = hashlib.sha256(f"fake-block:{prev}:{height}:".encode())
    for t in txs:
        h.update(bytes.fromhex(t.ids.yap_tx_id))
    return h.hexdigest()


@dataclass(slots=True)
class _Account:
    balance: int
    nonce: int


@dataclass(slots=True)
class Faults:
    refuse_connections: bool = False  # submit: definitely not sent; reads: ChainUnavailable
    reads_unavailable: bool = False  # the own node does not answer queries (paused); other nodes still admit
    drop_responses: int = 0  # next N submits: admitted, but the answer is lost (UNKNOWN)
    stalled: bool = False  # no blocks (quorum loss)
    checktx_clock_ahead_ms: int = 0  # CheckTx judges at last_block_time + this (F2)
    byzantine_include_failing: bool = False  # proposer includes failing txs (failed inclusions, F5)
    duplicate_delivery: bool = False  # every submit is delivered twice


@dataclass(slots=True)
class _Exec:
    yap_tx_id: str
    height: int
    index: int


@dataclass(slots=True)
class FakeChain:
    chain_id: str
    chain_params: ChainParams
    hrp: str
    genesis_accounts: dict[str, int]
    genesis_time_ms: int = 1_796_000_000_000
    heartbeat_ms: int = 300_000
    faults: Faults = field(default_factory=Faults)
    genesis_hash: str = ""
    _state: dict[bytes, _Account] = field(default_factory=dict)
    _blocks: list[Block] = field(default_factory=list)
    _mempool: list[bytes] = field(default_factory=list)
    _cache: set[str] = field(default_factory=set)
    _executed: dict[tuple[bytes, int], _Exec] = field(default_factory=dict)
    _inclusions: dict[str, list[Inclusion]] = field(default_factory=dict)
    _by_hash: dict[str, CometTxResult] = field(default_factory=dict)
    submissions: int = 0

    def __post_init__(self) -> None:
        g = json.dumps(
            {"chain_id": self.chain_id, "accounts": self.genesis_accounts, "time": self.genesis_time_ms},
            sort_keys=True,
        )
        self.genesis_hash = hashlib.sha256(b"fake-genesis:" + g.encode()).hexdigest()
        for addr, bal in self.genesis_accounts.items():
            self._state[decode_address(addr, self.hrp)] = _Account(balance=bal, nonce=0)
        self._blocks.append(Block(height=1, time_ms=self.genesis_time_ms, txs=(), hash=_block_hash("", 1, ())))

    # ------------------------------------------------------------------ ChainAdapter

    @property
    def name(self) -> str:
        return "fake"

    @property
    def is_real(self) -> bool:
        return False

    def _reachable(self) -> None:
        if self.faults.refuse_connections or self.faults.reads_unavailable:
            raise ChainUnavailable("fake chain: own node not answering (injected)")

    @property
    def height(self) -> int:
        return self._blocks[-1].height

    @property
    def last_block_time_ms(self) -> int:
        return self._blocks[-1].time_ms

    def network_identity(self) -> NetworkIdentity:
        self._reachable()
        return NetworkIdentity(self.chain_id, self.genesis_hash, self.height, self.last_block_time_ms)

    def params(self) -> ChainParams:
        self._reachable()
        return self.chain_params

    def account(self, address: str) -> AccountState:
        self._reachable()
        a = self._state.get(decode_address(address, self.hrp))
        return AccountState(
            address=address,
            exists=a is not None,
            balance=a.balance if a else 0,
            nonce=a.nonce if a else 0,
            height=self.height,
        )

    def block(self, height: int) -> Block | None:
        self._reachable()
        if 1 <= height <= self.height:
            return self._blocks[height - 1]
        return None

    def executed(self, sender: str, nonce: int) -> Execution:
        self._reachable()
        e = self._executed.get((decode_address(sender, self.hrp), nonce))
        return Execution(
            sender=sender,
            nonce=nonce,
            exists=e is not None,
            yap_tx_id=e.yap_tx_id if e else None,
            height=e.height if e else None,
            index=e.index if e else None,
            answered_height=self.height,
        )

    def tx_inclusions(self, yap_tx_id: str) -> TxInclusions:
        self._reachable()
        inc = tuple(self._inclusions.get(yap_tx_id, ()))
        return TxInclusions(yap_tx_id, inc, any(i.code == 0 for i in inc), self.height)

    def tx_by_cometbft_hash(self, cometbft_tx_hash: str) -> CometTxResult | None:
        self._reachable()
        return self._by_hash.get(cometbft_tx_hash.lower())

    def submit(self, tx_bytes: bytes) -> SubmitOutcome:
        if self.faults.refuse_connections:
            return SubmitOutcome(SubmitKind.DEFINITELY_NOT_SENT, detail="connection refused (injected)")
        self.submissions += 1
        out = self._admit(tx_bytes)
        if self.faults.duplicate_delivery:
            self._admit(tx_bytes)  # the second delivery must be harmless
        if self.faults.drop_responses > 0:
            self.faults.drop_responses -= 1
            return SubmitOutcome(SubmitKind.UNKNOWN, detail="response lost (injected)")
        return out

    # ------------------------------------------------------------------ test controls

    def produce_block(self, time_ms: int | None = None, *, advance_ms: int = 1000) -> Block | None:
        """Commit the mempool (honest proposer: only transactions that succeed at the block's time)."""
        if self.faults.stalled:
            return None
        t = time_ms if time_ms is not None else self.last_block_time_ms + advance_ms
        t = max(t, self.last_block_time_ms + 1)
        height = self.height + 1
        txs: list[BlockTx] = []
        remaining: list[bytes] = []
        for raw in self._mempool:
            code = self._execute(raw, t, apply=False)
            if code != 0 and not self.faults.byzantine_include_failing:
                remaining.append(raw)
                continue
            code = self._execute(raw, t, apply=True, height=height, index=len(txs))
            ids = TxIdentifiers.of(raw)
            txs.append(BlockTx(tx_bytes=raw, ids=ids, index=len(txs), code=code))
            self._inclusions.setdefault(ids.yap_tx_id, []).append(
                Inclusion(height=height, index=len(txs) - 1, code=code, code_name=code_name(code))
            )
            self._by_hash[ids.cometbft_tx_hash] = CometTxResult(ids.cometbft_tx_hash, height, len(txs) - 1, code)
        block = Block(height=height, time_ms=t, txs=tuple(txs), hash=_block_hash(self._blocks[-1].hash, height, txs))
        self._blocks.append(block)
        # CometBFT recheck: what no longer passes CheckTx at the new state is evicted.
        self._mempool = [raw for raw in remaining if self._check(raw) == 0]
        return block

    def heartbeat(self) -> Block | None:
        """An empty block one heartbeat after the last one (an idle chain's only block)."""
        return self.produce_block(self.last_block_time_ms + self.heartbeat_ms)

    def restart(self, *, lose_mempool: bool = True) -> None:
        if lose_mempool:
            self._mempool.clear()
            self._cache.clear()

    def mempool(self) -> list[bytes]:
        return list(self._mempool)

    def inject_foreign(self, tx_bytes: bytes) -> SubmitOutcome:
        """Out-of-band transaction (e.g. on a gateway nonce): admitted like any other."""
        return self._admit(tx_bytes)

    def fund(self, address: str, amount: int) -> None:
        aid = decode_address(address, self.hrp)
        a = self._state.setdefault(aid, _Account(0, 0))
        a.balance += amount

    def address_of(self, account_id: bytes) -> str:
        return encode_address(self.hrp, account_id)

    # ------------------------------------------------------------------ rules

    def _admit(self, raw: bytes) -> SubmitOutcome:
        ids = TxIdentifiers.of(raw)
        if ids.cometbft_tx_hash in self._cache:
            return SubmitOutcome(SubmitKind.ALREADY_KNOWN, detail="tx already exists in cache")
        code = self._check(raw)
        if code != 0:
            return SubmitOutcome(SubmitKind.REJECTED, code=code, code_name=code_name(code), detail="CheckTx")
        self._mempool.append(raw)
        self._cache.add(ids.cometbft_tx_hash)
        return SubmitOutcome(SubmitKind.ACCEPTED, code=0, code_name="OK")

    def _check(self, raw: bytes) -> int:
        """CheckTx against the mempool state (committed state + admitted mempool txs) at the admission clock."""
        t = self.last_block_time_ms + self.faults.checktx_clock_ahead_ms
        saved = {k: _Account(v.balance, v.nonce) for k, v in self._state.items()}
        try:
            for m in self._mempool:
                self._execute(m, t, apply=True, record=False)
            return self._execute(raw, t, apply=False)
        finally:
            self._state = saved

    def _stateless(self, raw: bytes) -> tuple[int, DecodedTx | None]:
        p = self.chain_params
        if len(raw) > p.max_tx_bytes:
            return CODE_BY_NAME["ERR_TOO_LARGE"], None
        try:
            tx = decode_signed_tx(raw)
        except DecodeError:
            return CODE_BY_NAME["ERR_DECODE"], None
        if tx.version != 2:
            return CODE_BY_NAME["ERR_VERSION"], tx
        if tx.chain_id != self.chain_id:
            return CODE_BY_NAME["ERR_CHAIN_ID"], tx
        if len(tx.memo) > p.max_memo_bytes:
            return CODE_BY_NAME["ERR_MEMO"], tx
        if tx.fee < p.min_fee:
            return CODE_BY_NAME["ERR_FEE"], tx
        if tx.expires_at_ms < 1:
            return CODE_BY_NAME["ERR_EXPIRED"], tx
        pl = tx.payload
        if isinstance(pl, TransferPayload) and (pl.amount < 1 or pl.to_account_id == tx.sender_account_id):
            return CODE_BY_NAME["ERR_PAYLOAD"], tx
        if isinstance(pl, BurnPayload) and pl.amount < 1:
            return CODE_BY_NAME["ERR_PAYLOAD"], tx
        if tx.signature != fake_signature(tx.sender_pubkey, tx.body_bytes):
            return CODE_BY_NAME["ERR_SIGNATURE"], tx
        if not isinstance(pl, TransferPayload | BurnPayload):
            return CODE_BY_NAME["ERR_UNSUPPORTED"], tx
        return 0, tx

    def _execute(self, raw: bytes, t: int, *, apply: bool, height: int = 0, index: int = 0, record: bool = True) -> int:
        code, tx = self._stateless(raw)
        if code != 0 or tx is None:
            return code
        p = self.chain_params
        if t > tx.expires_at_ms:
            return CODE_BY_NAME["ERR_EXPIRED"]
        if tx.expires_at_ms - t > p.max_tx_ttl_ms:
            return CODE_BY_NAME["ERR_TTL_TOO_LONG"]
        sender = self._state.get(tx.sender_account_id)
        nonce = sender.nonce if sender else 0
        if tx.nonce != nonce:
            return CODE_BY_NAME["ERR_NONCE"]
        if tx.nonce >= U64_MAX:
            return CODE_BY_NAME["ERR_OVERFLOW"]
        pl = tx.payload
        if not isinstance(pl, TransferPayload | BurnPayload):
            return CODE_BY_NAME["ERR_UNSUPPORTED"]
        if pl.amount + tx.fee > U64_MAX:
            return CODE_BY_NAME["ERR_OVERFLOW"]
        if sender is None or sender.balance < pl.amount + tx.fee:
            return CODE_BY_NAME["ERR_INSUFFICIENT_FUNDS"]
        creates = isinstance(pl, TransferPayload) and pl.to_account_id not in self._state
        if creates and tx.fee < p.min_fee + p.account_creation_fee:
            return CODE_BY_NAME["ERR_CREATION_FEE"]
        if apply:
            sender.balance -= pl.amount + tx.fee
            sender.nonce += 1
            if isinstance(pl, TransferPayload):
                self._state.setdefault(pl.to_account_id, _Account(0, 0)).balance += pl.amount
            if record:
                self._executed[(tx.sender_account_id, tx.nonce)] = _Exec(tx.ids.yap_tx_id, height, index)
        return 0
