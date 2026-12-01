"""YapChain protocol v2 facts used by the simulator, and a minimal model of Transfer execution.

Confirmed constants (YapChain repository, commit df26e31, `docs/protocol.md` v2 and `docs/economics.md` §8,
network `yapchain-testnet-2`). The values are DECIDED for the testnet only; mainnet economics are OPEN there.

The `Chain` class models only what settlement research needs: balances, next-expected nonces, the validity
window, the minimum fee, the account-creation surcharge and the `executed(sender, nonce)` history lookup. It is
not a consensus implementation and omits signatures, encoding, issuance and attestations.
"""

from __future__ import annotations

from dataclasses import dataclass, field

YIP_PER_YAP = 1_000_000          # economics.md §2
U64_MAX = 2**64 - 1              # protocol.md §1


@dataclass(frozen=True)
class ChainParams:
    min_fee: int = 1_000                 # yip (0.001 YAP)            economics.md §8
    fee_burn_bps: int = 5_000            # 50 % of the ordinary part   economics.md §8
    account_creation_fee: int = 1_000_000  # yip (1 YAP), burned        economics.md §8, protocol.md §6.5
    max_memo_bytes: int = 128            # economics.md §8
    max_tx_ttl_ms: int = 3_600_000       # validity window, 1 h        economics.md §8, protocol.md §6.4


TESTNET2 = ChainParams()


def required_fee(creates_account: bool, p: ChainParams = TESTNET2) -> int:
    """Smallest valid signed fee (protocol.md §6.3 S6/T8)."""
    return p.min_fee + (p.account_creation_fee if creates_account else 0)


def fee_split(fee: int, creates_account: bool, p: ChainParams = TESTNET2) -> tuple[int, int]:
    """(burned, treasury) for a successful tx, protocol.md §6.5."""
    creation = p.account_creation_fee if creates_account else 0
    ordinary = fee - creation
    if ordinary < p.min_fee:
        raise ValueError("fee below minimum")
    ordinary_burn = ordinary * p.fee_burn_bps // 10_000
    return creation + ordinary_burn, ordinary - ordinary_burn


# Result codes (subset of protocol.md §13 semantics; names only).
OK = "OK"
ERR_EXPIRED = "ERR_EXPIRED"
ERR_NOT_YET_VALID = "ERR_TTL_TOO_LONG"
ERR_NONCE = "ERR_NONCE"
ERR_FUNDS = "ERR_INSUFFICIENT_FUNDS"
ERR_FEE = "ERR_FEE"
ERR_CREATION_FEE = "ERR_CREATION_FEE"
ERR_PAYLOAD = "ERR_PAYLOAD"


@dataclass(frozen=True)
class Transfer:
    tx_id: str
    sender: str
    nonce: int
    fee: int
    to: str
    amount: int
    expires_at_ms: int


@dataclass
class Chain:
    """Executes Transfers with protocol v2 validity rules relevant to settlement."""

    params: ChainParams = TESTNET2
    balances: dict[str, int] = field(default_factory=dict)
    nonces: dict[str, int] = field(default_factory=dict)
    executed: dict[tuple[str, int], str] = field(default_factory=dict)   # (sender, nonce) -> tx_id
    results: dict[str, list[str]] = field(default_factory=dict)          # tx_id -> codes of each inclusion
    time_ms: int = 0
    burned: int = 0
    treasury: int = 0

    def exists(self, addr: str) -> bool:
        return addr in self.balances

    def credit_genesis(self, addr: str, amount: int) -> None:
        if amount > 0:
            self.balances[addr] = self.balances.get(addr, 0) + amount
            self.nonces.setdefault(addr, 0)

    def total(self) -> int:
        return sum(self.balances.values())

    def check(self, tx: Transfer) -> str:
        p = self.params
        if tx.amount < 1 or tx.to == tx.sender:
            return ERR_PAYLOAD                                   # S8
        if tx.fee < p.min_fee:
            return ERR_FEE                                       # S6
        if self.time_ms > tx.expires_at_ms:
            return ERR_EXPIRED                                   # T1
        if tx.expires_at_ms - self.time_ms > p.max_tx_ttl_ms:
            return ERR_NOT_YET_VALID                             # T2
        if tx.nonce != self.nonces.get(tx.sender, 0):
            return ERR_NONCE                                     # T3
        if tx.amount + tx.fee > U64_MAX:
            return "ERR_OVERFLOW"                                # T5
        if self.balances.get(tx.sender, 0) < tx.amount + tx.fee:
            return ERR_FUNDS                                     # T6
        creates = not self.exists(tx.to)
        if creates and tx.fee < p.min_fee + p.account_creation_fee:
            return ERR_CREATION_FEE                              # T8
        return OK

    def execute(self, tx: Transfer) -> str:
        code = self.check(tx)
        self.results.setdefault(tx.tx_id, []).append(code)
        if code != OK:
            return code                                          # failed tx changes nothing (§6.3)
        creates = not self.exists(tx.to)
        burn, treas = fee_split(tx.fee, creates, self.params)
        self.balances[tx.sender] -= tx.amount + tx.fee
        self.balances[tx.to] = self.balances.get(tx.to, 0) + tx.amount
        self.nonces.setdefault(tx.to, 0)
        self.nonces[tx.sender] = self.nonces.get(tx.sender, 0) + 1
        self.executed[(tx.sender, tx.nonce)] = tx.tx_id
        self.burned += burn
        self.treasury += treas
        return code
