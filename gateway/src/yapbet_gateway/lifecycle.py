"""Attempt lifecycle for one gateway-owned sender (M1.1 harness of state machines §11.3; DB tables come in M1.2).

    prepare   network identity + params -> fee policy (R-3) -> explicit nonce/fee/expiry -> offline signing ->
              read the signed FILE -> decode + verify every field -> journal (fsync)            => SIGNED
    broadcast identical journaled bytes only                                                    => BROADCAST/UNKNOWN
    confirm   own node: executed(sender, nonce) = our yap_tx_id                                 => FINAL
              final block T > expires_at_ms and nonce(sender) <= n, read at height >= it      => NOT_EXECUTED (F3)
              nonce consumed by a transaction that is not ours                                => HALTED
    recover   re-read the journal, confirm by identifiers, resubmit identical bytes

Never a proof: a CheckTx/mempool ``ERR_EXPIRED`` (R-4), a CLI "expired", exit 8, a timeout, the wall clock, an empty
index or a missing answer.
"""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

from .adapter import ChainAdapter
from .bech32m import AddressError, decode_address
from .errors import (
    BroadcastRefused,
    ChainUnavailable,
    NetworkMismatch,
    ObligationRejected,
    ParamsMismatch,
    SenderHalted,
    SignedTxMismatch,
)
from .fees import FeePolicy
from .hashing import TxIdentifiers
from .journal import Journal
from .model import ChainParams, NetworkIdentity, SubmitKind, SubmitOutcome
from .signing import Broadcaster, Signer, SignRequest
from .verifier import IntendedTx, verify_signed_tx


class IntentState(StrEnum):
    SIGNED = "SIGNED"
    BROADCAST = "BROADCAST"
    UNKNOWN = "UNKNOWN"
    FINAL = "FINAL"
    NOT_EXECUTED = "NOT_EXECUTED"
    HALTED = "HALTED"


NO_MORE_BROADCAST = {IntentState.FINAL, IntentState.NOT_EXECUTED, IntentState.HALTED}


@dataclass(frozen=True, slots=True)
class ExpectedNetwork:
    chain_id: str
    genesis_hash: str


@dataclass(frozen=True, slots=True)
class TransferObligation:
    obligation_id: str
    sender: str
    key_name: str
    recipient: str
    amount: int
    memo: bytes = b""


@dataclass(frozen=True, slots=True)
class NonExecutionProof:
    """F3: a final block with T > expires_at_ms and nonce(sender) <= n read at a height >= that block."""

    block_height: int
    block_time_ms: int
    expires_at_ms: int
    nonce: int
    sender_nonce: int
    account_height: int
    executed_answer_height: int


@dataclass(slots=True)
class Attempt:
    obligation_id: str
    key_name: str
    sender: str
    recipient: str
    amount: int
    memo: bytes
    nonce: int
    fee: int
    expires_at_ms: int
    chain_id: str
    creates_account: bool
    tx_bytes: bytes
    ids: TxIdentifiers
    verified_at_ms: int
    state: IntentState = IntentState.SIGNED
    broadcasts: int = 0
    last_outcome: SubmitOutcome | None = None
    proof: NonExecutionProof | None = None
    final_height: int | None = None
    note: str = ""
    history: list[str] = field(default_factory=list)

    @property
    def yap_tx_id(self) -> str:
        return self.ids.yap_tx_id

    @property
    def cometbft_tx_hash(self) -> str:
        return self.ids.cometbft_tx_hash

    def record(self) -> dict[str, Any]:
        return {
            "obligation_id": self.obligation_id,
            "key_name": self.key_name,
            "sender": self.sender,
            "recipient": self.recipient,
            "payload_type": "transfer",
            "amount": self.amount,
            "memo_hex": self.memo.hex(),
            "nonce": self.nonce,
            "fee": self.fee,
            "expires_at_ms": self.expires_at_ms,
            "chain_id": self.chain_id,
            "creates_account": self.creates_account,
            "tx_hex": self.tx_bytes.hex(),
            "yap_tx_id": self.ids.yap_tx_id,
            "cometbft_tx_hash": self.ids.cometbft_tx_hash,
            "verified_at_ms": self.verified_at_ms,
        }

    @classmethod
    def from_record(cls, d: dict[str, Any]) -> Attempt:
        tx = bytes.fromhex(d["tx_hex"])
        return cls(
            obligation_id=d["obligation_id"],
            key_name=d["key_name"],
            sender=d["sender"],
            recipient=d["recipient"],
            amount=int(d["amount"]),
            memo=bytes.fromhex(d["memo_hex"]),
            nonce=int(d["nonce"]),
            fee=int(d["fee"]),
            expires_at_ms=int(d["expires_at_ms"]),
            chain_id=d["chain_id"],
            creates_account=bool(d["creates_account"]),
            tx_bytes=tx,
            ids=TxIdentifiers.of(tx),
            verified_at_ms=int(d["verified_at_ms"]),
        )


def _outcome_record(o: SubmitOutcome | None) -> dict[str, Any] | None:
    if o is None:
        return None
    return {"kind": str(o.kind), "code": o.code, "code_name": o.code_name, "detail": o.detail[:300],
            "chain_mismatch": o.chain_mismatch}  # fmt: skip


class TransferLifecycle:
    def __init__(
        self,
        *,
        adapter: ChainAdapter,
        signer: Signer,
        broadcaster: Broadcaster,
        journal: Journal,
        pin_params: ChainParams,
        expected: ExpectedNetwork,
        fee_policy: FeePolicy,
        hrp: str,
        workdir: Path,
        ttl_ms: int = 600_000,
    ) -> None:
        if not signer.offline:
            raise ValueError("the gateway signs offline only")
        if ttl_ms > pin_params.max_tx_ttl_ms:
            raise ValueError("ttl above max_tx_ttl_ms")
        self.adapter = adapter
        self.signer = signer
        self.broadcaster = broadcaster
        self.journal = journal
        self.pin_params = pin_params
        self.expected = expected
        self.fee_policy = fee_policy
        self.hrp = hrp
        self.workdir = workdir
        self.ttl_ms = ttl_ms
        self.attempts: dict[str, Attempt] = {}
        self.halted: dict[str, str] = {}
        self._replay_journal()

    # ------------------------------------------------------------------ journal replay (application restart)

    def _replay_journal(self) -> None:
        for e in self.journal.entries():
            if e.kind == "attempt":
                a = Attempt.from_record(e.data)
                self.attempts[a.yap_tx_id] = a
            elif e.kind == "state":
                a = self.attempts[e.data["yap_tx_id"]]
                a.state = IntentState(e.data["state"])
                a.broadcasts = int(e.data.get("broadcasts", a.broadcasts))
                a.final_height = e.data.get("final_height")
                p = e.data.get("proof")
                a.proof = NonExecutionProof(**p) if p else None
                a.note = e.data.get("note", "")
            elif e.kind == "halt":
                self.halted[e.data["sender"]] = e.data["reason"]

    def _set_state(self, a: Attempt, state: IntentState, note: str = "") -> None:
        a.state = state
        a.note = note or a.note
        a.history.append(state)
        self.journal.append(
            "state",
            {
                "yap_tx_id": a.yap_tx_id,
                "state": str(state),
                "broadcasts": a.broadcasts,
                "final_height": a.final_height,
                "proof": asdict(a.proof) if a.proof else None,
                "outcome": _outcome_record(a.last_outcome),
                "note": a.note,
            },
        )

    def _halt(self, sender: str, reason: str) -> None:
        if sender not in self.halted:
            self.halted[sender] = reason
            self.journal.append("halt", {"sender": sender, "reason": reason})

    # ------------------------------------------------------------------ network identity

    def check_network(self) -> NetworkIdentity:
        """Chain id + genesis hash from configuration vs the own node; parameters vs the pin (before every signing)."""
        ident = self.adapter.network_identity()
        if ident.chain_id != self.expected.chain_id or ident.genesis_hash != self.expected.genesis_hash:
            raise NetworkMismatch(
                f"node reports chain {ident.chain_id} / genesis {ident.genesis_hash}; configured "
                f"{self.expected.chain_id} / {self.expected.genesis_hash}"
            )
        params = self.adapter.params()
        if params != self.pin_params:
            raise ParamsMismatch(f"node parameters {params} differ from the pin {self.pin_params}")
        return ident

    # ------------------------------------------------------------------ prepare (G1-G4)

    def could_execute(self, obligation_id: str) -> list[Attempt]:
        return [
            a
            for a in self.attempts.values()
            if a.obligation_id == obligation_id and a.state not in (IntentState.NOT_EXECUTED,)
        ]

    def prepare(
        self,
        ob: TransferObligation,
        *,
        nonce: int | None = None,
        fee: int | None = None,
        expires_at_ms: int | None = None,
    ) -> Attempt:
        if ob.sender in self.halted:
            raise SenderHalted(f"{ob.sender}: {self.halted[ob.sender]}")
        ident = self.check_network()
        p = self.pin_params
        if ob.amount < 1:
            raise ObligationRejected("amount must be at least 1 yip")
        try:
            if decode_address(ob.recipient, self.hrp) == decode_address(ob.sender, self.hrp):
                raise ObligationRejected("recipient equals sender")
        except AddressError as e:
            raise ObligationRejected(f"invalid address: {e}") from e
        if len(ob.memo) > p.max_memo_bytes:
            raise ObligationRejected(f"memo of {len(ob.memo)} bytes exceeds max_memo_bytes {p.max_memo_bytes}")
        live = self.could_execute(ob.obligation_id)
        if live:
            raise ObligationRejected(
                f"obligation {ob.obligation_id} has an attempt that could still execute ({live[0].yap_tx_id})"
            )
        creates = not self.adapter.account(ob.recipient).exists
        chosen_fee = self.fee_policy.select(creates) if fee is None else self.fee_policy.check(fee, creates)
        if nonce is None:
            nonce = self.adapter.account(ob.sender).nonce
            mine = [a.nonce + 1 for a in self.attempts.values() if a.sender == ob.sender and a.state not in
                    (IntentState.NOT_EXECUTED, IntentState.FINAL)]  # fmt: skip
            nonce = max([nonce, *mine])
        exp = ident.last_block_time_ms + self.ttl_ms if expires_at_ms is None else expires_at_ms
        if exp - ident.last_block_time_ms > p.max_tx_ttl_ms:
            raise ObligationRejected("expiry window would not be open at the node's latest block (max_tx_ttl_ms)")
        req = SignRequest(
            key_name=ob.key_name,
            sender=ob.sender,
            recipient=ob.recipient,
            amount=ob.amount,
            fee=chosen_fee,
            nonce=nonce,
            expires_at_ms=exp,
            memo=ob.memo,
            chain_id=self.expected.chain_id,
        )
        art = self.signer.sign_transfer(req, self.workdir)
        intended = IntendedTx(
            chain_id=req.chain_id,
            sender=req.sender,
            nonce=req.nonce,
            fee=req.fee,
            expires_at_ms=req.expires_at_ms,
            payload_type="transfer",
            amount=req.amount,
            recipient=req.recipient,
            memo=req.memo,
        )
        try:
            # the FILE's bytes, never stdout (R-5)
            verify_signed_tx(art.tx_bytes, intended, hrp=self.hrp, params=self.pin_params)
        except SignedTxMismatch:
            art.path.unlink(missing_ok=True)  # destroyed before it could reach the journal or a node
            self._halt(ob.sender, "verification_mismatch")
            raise
        a = Attempt(
            obligation_id=ob.obligation_id,
            key_name=ob.key_name,
            sender=ob.sender,
            recipient=ob.recipient,
            amount=ob.amount,
            memo=ob.memo,
            nonce=nonce,
            fee=chosen_fee,
            expires_at_ms=exp,
            chain_id=req.chain_id,
            creates_account=creates,
            tx_bytes=art.tx_bytes,
            ids=TxIdentifiers.of(art.tx_bytes),
            verified_at_ms=int(time.time() * 1000),
        )
        self.journal.append("attempt", a.record())  # fsync before any broadcast (G4)
        art.path.unlink(missing_ok=True)  # the journal holds the bytes now
        self.attempts[a.yap_tx_id] = a
        return a

    # ------------------------------------------------------------------ broadcast (G5)

    def broadcast(self, a: Attempt, via: Broadcaster | None = None) -> SubmitOutcome:
        if a.state in NO_MORE_BROADCAST:
            raise BroadcastRefused(f"attempt {a.yap_tx_id} is {a.state}")
        if a.sender in self.halted:
            raise BroadcastRefused(f"sender {a.sender} is halted")
        journaled = self.journal.attempt_bytes(a.yap_tx_id)
        if journaled is None or journaled != a.tx_bytes:
            raise BroadcastRefused("bytes are not journaled: never broadcast")
        out = (via or self.broadcaster).send(journaled)  # identical bytes only
        a.last_outcome = out
        if out.kind in (SubmitKind.ACCEPTED, SubmitKind.ALREADY_KNOWN):
            a.broadcasts += 1
            self._set_state(a, IntentState.BROADCAST, out.detail)
        elif out.kind is SubmitKind.DEFINITELY_NOT_SENT:
            # nothing left: the state does not move (a SIGNED attempt stays SIGNED)
            self._set_state(a, a.state if a.broadcasts else IntentState.SIGNED, "not sent: " + out.detail)
        else:
            # REJECTED (CheckTx: ERR_EXPIRED, ERR_NONCE, …) and UNKNOWN are never failures (R-4)
            a.broadcasts += 1
            self._set_state(a, IntentState.UNKNOWN, f"{out.kind}: {out.code_name or ''} {out.detail}".strip())
        return out

    # ------------------------------------------------------------------ confirm

    def _on_execution(self, a: Attempt, tx_id: str, height: int | None) -> IntentState:
        if tx_id == a.yap_tx_id:
            a.final_height = height
            self._set_state(a, IntentState.FINAL)
            return a.state
        sibling = self.attempts.get(tx_id)
        if sibling is not None and sibling.obligation_id == a.obligation_id:
            sibling.final_height = height
            if sibling.state is not IntentState.FINAL:
                self._set_state(sibling, IntentState.FINAL)
            self._set_state(a, IntentState.NOT_EXECUTED, f"nonce consumed by own attempt {tx_id}")
            return a.state
        self._halt(a.sender, f"foreign transaction {tx_id} on nonce {a.nonce}")
        self._set_state(a, IntentState.HALTED, f"superseded by foreign {tx_id}")
        return a.state

    def confirm(self, a: Attempt) -> IntentState:
        """Classify by the own node only. A missing answer changes nothing."""
        if a.state in (IntentState.FINAL, IntentState.HALTED, IntentState.NOT_EXECUTED):
            return a.state
        try:
            ex = self.adapter.executed(a.sender, a.nonce)
            if ex.exists and ex.yap_tx_id is not None:
                return self._on_execution(a, ex.yap_tx_id, ex.height)
            ident = self.check_network()
            acct = self.adapter.account(a.sender)
            if acct.nonce > a.nonce:  # the nonce is used: by us (answer raced) or by someone else
                ex2 = self.adapter.executed(a.sender, a.nonce)
                if ex2.exists and ex2.yap_tx_id is not None:
                    return self._on_execution(a, ex2.yap_tx_id, ex2.height)
                return a.state
            if ident.last_block_time_ms > a.expires_at_ms and acct.height >= ident.height:
                ex3 = self.adapter.executed(a.sender, a.nonce)
                if ex3.exists and ex3.yap_tx_id is not None:
                    return self._on_execution(a, ex3.yap_tx_id, ex3.height)
                if ex3.answered_height >= ident.height:
                    a.proof = NonExecutionProof(
                        block_height=ident.height,
                        block_time_ms=ident.last_block_time_ms,
                        expires_at_ms=a.expires_at_ms,
                        nonce=a.nonce,
                        sender_nonce=acct.nonce,
                        account_height=acct.height,
                        executed_answer_height=ex3.answered_height,
                    )
                    self._set_state(a, IntentState.NOT_EXECUTED, "proof F3")
        except ChainUnavailable:
            pass  # no answer is no information
        return a.state

    def proof(self, a: Attempt) -> NonExecutionProof | None:
        self.confirm(a)
        return a.proof if a.state is IntentState.NOT_EXECUTED else None

    # ------------------------------------------------------------------ replacement and recovery

    def replace(self, a: Attempt) -> Attempt:
        """After a non-execution proof only: re-sign the SAME obligation with the SAME nonce and a fresh window."""
        if a.state is not IntentState.NOT_EXECUTED or a.proof is None:
            raise ObligationRejected("replacement needs a non-execution proof")
        ob = TransferObligation(a.obligation_id, a.sender, a.key_name, a.recipient, a.amount, a.memo)
        return self.prepare(ob, nonce=a.nonce)

    def recover(self) -> list[tuple[Attempt, str]]:
        """After a restart: confirm every journaled attempt by its identifiers, resubmit identical bytes if pending."""
        actions: list[tuple[Attempt, str]] = []
        for a in list(self.attempts.values()):
            before = a.state
            st = self.confirm(a)
            if st in NO_MORE_BROADCAST:
                actions.append((a, f"{before}->{st}"))
                continue
            if a.sender in self.halted:
                actions.append((a, "halted"))
                continue
            out = self.broadcast(a)
            actions.append((a, f"resubmitted identical bytes: {out.kind}"))
        return actions
