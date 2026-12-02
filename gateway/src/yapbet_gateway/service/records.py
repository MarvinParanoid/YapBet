"""Journal records of the gateway service (G4; accounting §9.6 step 2).

An ``attempt`` line carries everything a restore needs to re-create what the database may have lost: the exact
signed bytes and both identifiers (checked by :class:`yapbet_gateway.journal.Journal` on every read), the attempt's
decoded fields, the intent's sender and nonce, the obligation terms and, for a withdrawal, the withdrawal record with
its amounts. A ``state`` line with a ``proof`` records a non-execution proof (so a re-imported later attempt finds
its predecessor proven); a ``halt`` line stops signing for a sender until an ``unhalt`` line (an audited operator
clearance) follows it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from yapbet_gateway.journal import Journal
from yapbet_gateway.schema import ChainOp
from yapbet_gateway.service.store import AttemptRow, DecodedFields, IntentRow, ObligationRow

RECORD_VERSION = 2


def attempt_record(
    a: AttemptRow, it: IntentRow, ob: ObligationRow, withdrawal: dict[str, Any] | None
) -> dict[str, Any]:
    return {
        "v": RECORD_VERSION,
        "tx_hex": a.signed_bytes.hex(),
        "yap_tx_id": a.yap_tx_id.hex(),
        "cometbft_tx_hash": a.cometbft_tx_hash.hex(),
        "attempt": {
            "id": str(a.id),
            "attempt_no": a.attempt_no,
            "chain_id": a.chain_id,
            "fee": a.fee,
            "expires_at_ms": a.expires_at_ms,
            "tx_sender": a.tx_sender,
            "tx_nonce": a.tx_nonce,
            "tx_op": a.tx_op,
            "tx_recipient": a.tx_recipient,
            "tx_amount": a.tx_amount,
            "tx_memo_hex": a.tx_memo.hex(),
        },
        "intent": {"id": str(it.id), "sender": it.sender, "nonce": it.nonce},
        "obligation": ob.record(),
        "withdrawal": withdrawal,
    }


@dataclass(frozen=True, slots=True)
class JournaledAttempt:
    """A v2 ``attempt`` line, parsed."""

    data: dict[str, Any]

    @property
    def yap_tx_id(self) -> str:
        return str(self.data["yap_tx_id"])

    @property
    def tx_bytes(self) -> bytes:
        return bytes.fromhex(self.data["tx_hex"])

    @property
    def sender(self) -> str:
        return str(self.data["intent"]["sender"])

    @property
    def nonce(self) -> int:
        return int(self.data["intent"]["nonce"])

    @property
    def attempt_no(self) -> int:
        return int(self.data["attempt"]["attempt_no"])

    @property
    def attempt_id(self) -> UUID:
        return UUID(self.data["attempt"]["id"])

    @property
    def intent_id(self) -> UUID:
        return UUID(self.data["intent"]["id"])

    @property
    def obligation(self) -> dict[str, Any]:
        ob: dict[str, Any] = self.data["obligation"]
        return ob

    @property
    def withdrawal(self) -> dict[str, Any] | None:
        w: dict[str, Any] | None = self.data.get("withdrawal")
        return w

    def decoded(self) -> DecodedFields:
        a = self.data["attempt"]
        return DecodedFields(
            chain_id=a["chain_id"],
            sender=a["tx_sender"],
            nonce=int(a["tx_nonce"]),
            fee=int(a["fee"]),
            expires_at_ms=int(a["expires_at_ms"]),
            op=ChainOp(a["tx_op"]),
            recipient=a["tx_recipient"],
            amount=int(a["tx_amount"]),
            memo=bytes.fromhex(a["tx_memo_hex"]),
        )


def journaled_attempts(journal: Journal) -> list[JournaledAttempt]:
    """Every v2 attempt line (M1.1 harness lines without ``v`` are ignored by the service)."""
    return [JournaledAttempt(d) for d in journal.attempts() if d.get("v") == RECORD_VERSION]


def journaled_proofs(journal: Journal) -> dict[str, dict[str, int]]:
    """``yap_tx_id`` → proof ``{height, block_time_ms, nonce}`` from ``state`` lines."""
    out: dict[str, dict[str, int]] = {}
    for e in journal.entries():
        if e.kind == "state" and isinstance(e.data.get("proof"), dict) and "yap_tx_id" in e.data:
            out[str(e.data["yap_tx_id"])] = {k: int(v) for k, v in e.data["proof"].items()}
    return out


def journaled_halts(journal: Journal) -> dict[str, str]:
    """Senders halted by the journal: a ``halt`` line halts, a later ``unhalt`` line (``yapbet-gateway clear-halt``,
    an audited operator decision after the cause was resolved) clears the halts recorded before it."""
    out: dict[str, str] = {}
    for e in journal.entries():
        if e.kind == "halt":
            out[str(e.data["sender"])] = str(e.data["reason"])
        elif e.kind == "unhalt":
            out.pop(str(e.data["sender"]), None)
    return out
