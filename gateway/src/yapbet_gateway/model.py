"""Value types of the node-facing port. Every chain answer carries the height it was answered at (F14)."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum

from .hashing import TxIdentifiers

TX_CODES: dict[int, str] = {
    0: "OK",
    1: "ERR_DECODE",
    2: "ERR_TOO_LARGE",
    3: "ERR_VERSION",
    4: "ERR_CHAIN_ID",
    5: "ERR_SIGNATURE",
    6: "ERR_FEE",
    7: "ERR_MEMO",
    8: "ERR_EXPIRED",
    9: "ERR_TTL_TOO_LONG",
    10: "ERR_NONCE",
    11: "ERR_INSUFFICIENT_FUNDS",
    12: "ERR_PAYLOAD",
    13: "ERR_OVERFLOW",
    14: "ERR_UNSUPPORTED",
    20: "ERR_ATTESTATION",
    28: "ERR_CREATION_FEE",
}
CODE_BY_NAME = {v: k for k, v in TX_CODES.items()}


def code_name(code: int) -> str:
    return TX_CODES.get(code, f"CODE_{code}")


@dataclass(frozen=True, slots=True)
class NetworkIdentity:
    chain_id: str
    genesis_hash: str
    height: int
    last_block_time_ms: int


@dataclass(frozen=True, slots=True)
class ChainParams:
    min_fee: int
    account_creation_fee: int
    max_memo_bytes: int
    max_tx_ttl_ms: int
    max_tx_bytes: int


@dataclass(frozen=True, slots=True)
class AccountState:
    address: str
    exists: bool
    balance: int
    nonce: int
    height: int


@dataclass(frozen=True, slots=True)
class BlockTx:
    tx_bytes: bytes
    ids: TxIdentifiers
    index: int
    code: int

    @property
    def code_name(self) -> str:
        return code_name(self.code)


@dataclass(frozen=True, slots=True)
class Block:
    """A final block of the own node. ``hash`` is the CometBFT block id (64 lower-case hex): the watcher stores it as
    ``chain_network.cursor_block_hash`` with the cursor, so a later run can tell the block it continues from."""

    height: int
    time_ms: int
    txs: tuple[BlockTx, ...]
    hash: str


@dataclass(frozen=True, slots=True)
class Execution:
    """``/executed/<sender>/<nonce>``: the single successful transaction for that pair, if any (F4)."""

    sender: str
    nonce: int
    exists: bool
    yap_tx_id: str | None
    height: int | None
    index: int | None
    answered_height: int


@dataclass(frozen=True, slots=True)
class Inclusion:
    height: int
    index: int
    code: int
    code_name: str


@dataclass(frozen=True, slots=True)
class TxInclusions:
    """``/tx/<yap_tx_id>``: every finalized inclusion with its code; executed only for code 0 (F5)."""

    yap_tx_id: str
    inclusions: tuple[Inclusion, ...]
    executed: bool
    answered_height: int


@dataclass(frozen=True, slots=True)
class CometTxResult:
    """CometBFT ``/tx?hash=``: looked up by ``cometbft_tx_hash`` only."""

    cometbft_tx_hash: str
    height: int
    index: int
    code: int


class SubmitKind(StrEnum):
    ACCEPTED = "accepted"  # admitted to the mempool: not final
    ALREADY_KNOWN = "already_known"  # the node already had (or executed) these bytes: not an error
    REJECTED = "rejected"  # CheckTx rejected: NOT a statement about execution (R-4)
    DEFINITELY_NOT_SENT = "definitely_not_sent"  # nothing left this process (connection failed, chain mismatch)
    UNKNOWN = "unknown"  # the request may have arrived; the answer was lost: never "failed"


@dataclass(frozen=True, slots=True)
class SubmitOutcome:
    kind: SubmitKind
    code: int | None = None
    code_name: str | None = None
    detail: str = ""
    chain_mismatch: bool = False
    executed_height: int | None = None  # set when the node said the bytes are already final (identical resend)
    raw: dict[str, object] = field(default_factory=dict, compare=False, repr=False)
