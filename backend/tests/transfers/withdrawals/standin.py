"""Gateway and watcher stand-in for the backend's withdrawal tests (Agent B).

The owner (``yapbet_migrator``) writes what the gateway role would: an intent with its first attempt (G1–G3 in one
transaction), status moves, a non-execution proof, and — standing in for the watcher — the executed ``chain_tx`` and
``FINAL``. The owner bypasses no trigger (``obligation_signing_guard``, ``chain_intent_guard``,
``chain_attempt_guard``, the attempt CHECKs all apply); the real gateway is tested in ``gateway/tests/service``.
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

MIN_FEE = 1_000
CREATION_FEE = 1_000_000


def tx_ids(tx: bytes) -> tuple[bytes, bytes]:
    """(yap_tx_id, cometbft_tx_hash) as the attempt CHECKs derive them (pinned interface R-1, R-2)."""
    tag = b"YAP/txid/v1"
    return hashlib.sha256(bytes([len(tag)]) + tag + tx).digest(), hashlib.sha256(tx).digest()


@dataclass(frozen=True)
class Signed:
    intent_id: UUID
    attempt_id: UUID
    yap_tx_id: bytes
    nonce: int
    fee: int
    expires_at_ms: int


class GatewayStandIn:
    def __init__(self, owner: Any) -> None:
        self.owner = owner

    def _ob(self, obligation_id: UUID) -> tuple[Any, ...]:
        row = self.owner.execute(
            "SELECT sender, op, recipient, amount, max_fee, memo FROM yapbet.chain_obligation WHERE id = %s",
            (obligation_id,),
        ).fetchone()
        assert row is not None
        return tuple(row)

    def _attempt(self, intent_id: UUID, attempt_no: int, *, nonce: int, ob: tuple[Any, ...], fee: int,
                 expires_at_ms: int) -> tuple[UUID, bytes]:  # fmt: skip
        sender, op, recipient, amount, _max_fee, memo = ob
        tx = secrets.token_bytes(120)  # opaque signed bytes: the database checks only their identifiers
        yap_tx_id, comet = tx_ids(tx)
        aid = uuid4()
        self.owner.execute(
            """INSERT INTO yapbet.chain_intent_attempt (id, intent_id, attempt_no, yap_tx_id, cometbft_tx_hash,
                      signed_bytes, chain_id, fee, expires_at_ms, tx_sender, tx_nonce, tx_op, tx_recipient, tx_amount,
                      tx_memo, verified_at)
               SELECT %s, %s, %s, %s, %s, %s, chain_id, %s, %s, %s, %s, %s, %s, %s, %s, now() FROM yapbet.chain_network""",
            (aid, intent_id, attempt_no, yap_tx_id, comet, tx, fee, expires_at_ms, sender, nonce, op, recipient, amount,
             bytes(memo)),
        )  # fmt: skip
        return aid, yap_tx_id

    def sign(self, obligation_id: UUID, *, fee: int = MIN_FEE, expires_at_ms: int = 1_800_000_000_000) -> Signed:
        """G1–G3: allocate the sender's next nonce, insert intent + attempt, SIGNED (one transaction)."""
        ob = self._ob(obligation_id)
        with self.owner.transaction():
            n = int(
                self.owner.execute(
                    "SELECT next_nonce FROM yapbet.reserve_address WHERE address = %s FOR UPDATE", (ob[0],)
                ).fetchone()[0]
            )
            iid = uuid4()
            self.owner.execute(
                "INSERT INTO yapbet.chain_intent (id, obligation_id, sender, nonce) VALUES (%s, %s, %s, %s)",
                (iid, obligation_id, ob[0], n),
            )
            self.owner.execute("UPDATE yapbet.reserve_address SET next_nonce = %s WHERE address = %s", (n + 1, ob[0]))
            aid, txid = self._attempt(iid, 1, nonce=n, ob=ob, fee=fee, expires_at_ms=expires_at_ms)
            self.owner.execute("UPDATE yapbet.chain_intent SET status = 'SIGNED' WHERE id = %s", (iid,))
        return Signed(iid, aid, txid, n, fee, expires_at_ms)

    def resign(self, s: Signed, *, fee: int = MIN_FEE, expires_at_ms: int | None = None) -> Signed:
        """After a proof: attempt k + 1 with the SAME nonce; NOT_EXECUTED → SIGNED."""
        ob_id = self.owner.execute(
            "SELECT obligation_id FROM yapbet.chain_intent WHERE id = %s", (s.intent_id,)
        ).fetchone()[0]
        ob = self._ob(ob_id)
        no = int(self.owner.execute("SELECT max(attempt_no) FROM yapbet.chain_intent_attempt WHERE intent_id = %s",
                                    (s.intent_id,)).fetchone()[0]) + 1  # fmt: skip
        exp = expires_at_ms or s.expires_at_ms + 600_000
        with self.owner.transaction():
            aid, txid = self._attempt(s.intent_id, no, nonce=s.nonce, ob=ob, fee=fee, expires_at_ms=exp)
            self.owner.execute("UPDATE yapbet.chain_intent SET status = 'SIGNED' WHERE id = %s AND status = 'NOT_EXECUTED'",
                               (s.intent_id,))  # fmt: skip
        return Signed(s.intent_id, aid, txid, s.nonce, fee, exp)

    def status(self, s: Signed, *path: str) -> None:
        for new in path:
            self.owner.execute("UPDATE yapbet.chain_intent SET status = %s WHERE id = %s", (new, s.intent_id))

    def prove(self, s: Signed, *, height: int = 50) -> None:
        """F3 recorded: block time after the expiry, nonce(sender) = n; intent → NOT_EXECUTED."""
        with self.owner.transaction():
            self.owner.execute(
                """UPDATE yapbet.chain_intent_attempt SET proof_height = %s, proof_block_time_ms = %s, proof_nonce = %s,
                          proven_at = now() WHERE id = %s""",
                (height, s.expires_at_ms + 1, s.nonce, s.attempt_id),
            )
            st = self.owner.execute("SELECT status FROM yapbet.chain_intent WHERE id = %s", (s.intent_id,)).fetchone()[
                0
            ]
            if st == "SIGNED":
                self.status(s, "BROADCAST")
            self.status(s, "NOT_EXECUTED")

    def execute(self, s: Signed, *, height: int | None = None) -> bytes:
        """The watcher: the executed block transaction (chain_tx) and FINAL, in one transaction."""
        if height is None:
            height = int(self.owner.execute("SELECT coalesce(max(height), 0) + 1 FROM yapbet.chain_tx").fetchone()[0])
        sender, op, recipient, amount, _max_fee, memo = self._ob(
            self.owner.execute(
                "SELECT obligation_id FROM yapbet.chain_intent WHERE id = %s", (s.intent_id,)
            ).fetchone()[0]
        )
        with self.owner.transaction():
            self.owner.execute(
                """INSERT INTO yapbet.chain_tx (yap_tx_id, cometbft_tx_hash, height, tx_index, block_time_ms, op, sender,
                          recipient, amount, fee, nonce, memo) VALUES (%s, %s, %s, 0, %s, %s, %s, %s, %s, %s, %s, %s)""",
                (s.yap_tx_id, secrets.token_bytes(32), height, 1_700_000_000_000 + height, op, sender, recipient,
                 amount, s.fee, s.nonce, bytes(memo)),
            )  # fmt: skip
            self.owner.execute(
                "UPDATE yapbet.chain_intent SET status = 'FINAL', final_yap_tx_id = %s WHERE id = %s",
                (s.yap_tx_id, s.intent_id),
            )
        return s.yap_tx_id
