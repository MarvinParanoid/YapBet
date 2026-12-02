"""SQL of the gateway service (role ``yapbet_gateway``; grants and triggers: ddl.sql §10, §19).

What the gateway writes: ``chain_intent`` (insert; status by compare-and-set, never ``FINAL``),
``chain_intent_attempt`` (insert; proof columns once), ``reserve_address.next_nonce`` (monotonic, under ``FOR
UPDATE``), ``system_flag`` (raise only), ``worker_heartbeat``. Locks (contract §7): ``gateway_lock_obligation(id)``
first, then the sender's ``reserve_address`` row. Every function runs inside the caller's transaction
(:func:`yapbet_gateway.db.transaction`).
"""

# ruff: noqa: S608 - queries interpolate only the module's own column-list constants, never input

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from yapbet_gateway.db import Connection
from yapbet_gateway.schema import (
    PROTECTIVE_TRANSFERS,
    ChainOp,
    FreezeCause,
    FreezeFlag,
    IntentStatus,
    ObligationCancelState,
    ObligationKind,
    TransferPurpose,
)

OPEN_STATUSES = (IntentStatus.SIGNED, IntentStatus.BROADCAST, IntentStatus.UNKNOWN)
_OB_COLS = (
    "id, key, kind, sender, op, recipient, amount, max_fee, memo, withdrawal_id, deposit_id, anchor_id, "
    "transfer_purpose, signed_offline, created_by_user_id, cancel_state, created_at"
)
_AT_COLS = (
    "id, intent_id, attempt_no, yap_tx_id, cometbft_tx_hash, signed_bytes, chain_id, fee, expires_at_ms, "
    "tx_sender, tx_nonce, tx_op, tx_recipient, tx_amount, tx_memo, proof_height, proof_block_time_ms, proof_nonce"
)


@dataclass(frozen=True, slots=True)
class ObligationRow:
    id: UUID
    key: str
    kind: ObligationKind
    sender: str
    op: ChainOp
    recipient: str | None
    amount: int
    max_fee: int
    memo: bytes
    withdrawal_id: UUID | None
    deposit_id: UUID | None
    anchor_id: UUID | None
    transfer_purpose: TransferPurpose | None
    signed_offline: bool
    created_by_user_id: UUID | None
    cancel_state: ObligationCancelState
    created_at: Any

    @property
    def protective(self) -> bool:
        """Signing allowed while ``withdrawals_frozen`` (sweep to cold, key migration; accounting §9.5)."""
        return self.kind is ObligationKind.RESERVE_TRANSFER and self.transfer_purpose in PROTECTIVE_TRANSFERS

    def record(self) -> dict[str, Any]:
        return {
            "id": str(self.id),
            "key": self.key,
            "kind": str(self.kind),
            "sender": self.sender,
            "op": str(self.op),
            "recipient": self.recipient,
            "amount": self.amount,
            "max_fee": self.max_fee,
            "memo_hex": self.memo.hex(),
            "withdrawal_id": None if self.withdrawal_id is None else str(self.withdrawal_id),
            "deposit_id": None if self.deposit_id is None else str(self.deposit_id),
            "anchor_id": None if self.anchor_id is None else str(self.anchor_id),
            "transfer_purpose": None if self.transfer_purpose is None else str(self.transfer_purpose),
            "signed_offline": self.signed_offline,
            "created_by_user_id": None if self.created_by_user_id is None else str(self.created_by_user_id),
        }


def _ob(r: tuple[Any, ...]) -> ObligationRow:
    return ObligationRow(
        id=UUID(str(r[0])),
        key=r[1],
        kind=ObligationKind(r[2]),
        sender=r[3],
        op=ChainOp(r[4]),
        recipient=r[5],
        amount=int(r[6]),
        max_fee=int(r[7]),
        memo=bytes(r[8]),
        withdrawal_id=r[9],
        deposit_id=r[10],
        anchor_id=r[11],
        transfer_purpose=None if r[12] is None else TransferPurpose(r[12]),
        signed_offline=bool(r[13]),
        created_by_user_id=r[14],
        cancel_state=ObligationCancelState(r[15]),
        created_at=r[16],
    )


@dataclass(frozen=True, slots=True)
class AttemptRow:
    id: UUID
    intent_id: UUID
    attempt_no: int
    yap_tx_id: bytes
    cometbft_tx_hash: bytes
    signed_bytes: bytes
    chain_id: str
    fee: int
    expires_at_ms: int
    tx_sender: str
    tx_nonce: int
    tx_op: str
    tx_recipient: str | None
    tx_amount: int
    tx_memo: bytes
    proof_height: int | None
    proof_block_time_ms: int | None
    proof_nonce: int | None

    @property
    def yap_tx_id_hex(self) -> str:
        return self.yap_tx_id.hex()

    @property
    def proven(self) -> bool:
        return self.proof_height is not None


def _at(r: tuple[Any, ...]) -> AttemptRow:
    return AttemptRow(
        id=UUID(str(r[0])),
        intent_id=UUID(str(r[1])),
        attempt_no=int(r[2]),
        yap_tx_id=bytes(r[3]),
        cometbft_tx_hash=bytes(r[4]),
        signed_bytes=bytes(r[5]),
        chain_id=r[6],
        fee=int(r[7]),
        expires_at_ms=int(r[8]),
        tx_sender=r[9],
        tx_nonce=int(r[10]),
        tx_op=r[11],
        tx_recipient=r[12],
        tx_amount=int(r[13]),
        tx_memo=bytes(r[14]),
        proof_height=r[15],
        proof_block_time_ms=r[16],
        proof_nonce=r[17],
    )


@dataclass(slots=True)
class IntentRow:
    id: UUID
    obligation_id: UUID
    sender: str
    nonce: int
    status: IntentStatus
    attempts: list[AttemptRow] = field(default_factory=list)

    @property
    def current(self) -> AttemptRow | None:
        """The attempt that may still execute (at most one: a new one needs every earlier one proven)."""
        live = [a for a in self.attempts if not a.proven]
        return live[-1] if live else None

    @property
    def own_tx_ids(self) -> set[str]:
        return {a.yap_tx_id_hex for a in self.attempts}


# --- reads --------------------------------------------------------------------------------------------------------


def obligation(conn: Connection, obligation_id: UUID) -> ObligationRow | None:
    row = conn.execute(f"SELECT {_OB_COLS} FROM chain_obligation WHERE id = %s", (obligation_id,)).fetchone()
    return None if row is None else _ob(row)


def lock_obligation(conn: Connection, obligation_id: UUID) -> ObligationRow | None:
    """The lock of record (``gateway_lock_obligation``: ``SELECT … FOR UPDATE`` as the owner)."""
    row = conn.execute(f"SELECT {_OB_COLS} FROM gateway_lock_obligation(%s)", (obligation_id,)).fetchone()
    return None if row is None else _ob(row)


def withdrawals_frozen(conn: Connection) -> bool:
    row = conn.execute("SELECT active FROM system_flag WHERE name = %s", (FreezeFlag.WITHDRAWALS_FROZEN,)).fetchone()
    return bool(row and row[0])


def ready_obligations(conn: Connection, senders: set[str]) -> list[ObligationRow]:
    """Live obligations without an intent whose sender the gateway holds a key for (not offline-signed)."""
    rows = conn.execute(
        f"""SELECT {_OB_COLS} FROM chain_obligation o
            WHERE o.cancel_state = 'NONE' AND NOT o.signed_offline AND o.sender = ANY(%s)
              AND NOT EXISTS (SELECT 1 FROM chain_intent i WHERE i.obligation_id = o.id)
            ORDER BY o.created_at, o.id""",
        (sorted(senders),),
    ).fetchall()
    return [_ob(r) for r in rows]


def _intents(conn: Connection, where: str, params: tuple[Any, ...]) -> list[IntentRow]:
    rows = conn.execute(
        f"SELECT id, obligation_id, sender, nonce, status FROM chain_intent WHERE {where} ORDER BY sender, nonce",
        params,
    ).fetchall()
    out = [IntentRow(UUID(str(r[0])), UUID(str(r[1])), r[2], int(r[3]), IntentStatus(r[4])) for r in rows]
    if out:
        by_id = {i.id: i for i in out}
        for a in conn.execute(
            f"SELECT {_AT_COLS} FROM chain_intent_attempt WHERE intent_id = ANY(%s) ORDER BY intent_id, attempt_no",
            ([i.id for i in out],),
        ).fetchall():
            at = _at(a)
            by_id[at.intent_id].attempts.append(at)
    return out


def intents_with_status(conn: Connection, statuses: tuple[IntentStatus, ...]) -> list[IntentRow]:
    return _intents(conn, "status = ANY(%s)", ([str(s) for s in statuses],))


def intent_of(conn: Connection, obligation_id: UUID) -> IntentRow | None:
    found = _intents(conn, "obligation_id = %s", (obligation_id,))
    return found[0] if found else None


def intent(conn: Connection, intent_id: UUID) -> IntentRow | None:
    found = _intents(conn, "id = %s", (intent_id,))
    return found[0] if found else None


def all_attempts(conn: Connection) -> list[AttemptRow]:
    return [_at(r) for r in conn.execute(f"SELECT {_AT_COLS} FROM chain_intent_attempt ORDER BY signed_at, id")]


def attempt(conn: Connection, attempt_id: UUID) -> AttemptRow | None:
    row = conn.execute(f"SELECT {_AT_COLS} FROM chain_intent_attempt WHERE id = %s", (attempt_id,)).fetchone()
    return None if row is None else _at(row)


def halted_senders(conn: Connection) -> dict[str, str]:
    return {r[0]: r[1] for r in conn.execute("SELECT sender, halted_reason FROM chain_intent WHERE status = 'HALTED'")}


def hot_addresses(conn: Connection) -> list[str]:
    return [r[0] for r in conn.execute("SELECT address FROM reserve_address WHERE role = 'HOT' AND retired_at IS NULL")]


def withdrawal_record(conn: Connection, withdrawal_id: UUID) -> dict[str, Any] | None:
    """What a restore needs to re-create the withdrawal and its request posting (accounting §9.6 step 2)."""
    row = conn.execute(
        """SELECT w.id, w.user_id, w.address_id, w.address, w.gross, w.fee_reserved, w.net, w.fee_waived,
                  w.requested_at, w.approved_at, w.review_required, w.review_decision, w.reviewed_by_user_id,
                  w.reviewed_at, a.label
           FROM withdrawal w JOIN withdrawal_address a ON a.id = w.address_id WHERE w.id = %s""",
        (withdrawal_id,),
    ).fetchone()
    if row is None:
        return None
    keys = ("id", "user_id", "address_id", "address", "gross", "fee_reserved", "net", "fee_waived",
            "requested_at", "approved_at", "review_required", "review_decision", "reviewed_by_user_id",
            "reviewed_at", "address_label")  # fmt: skip
    out: dict[str, Any] = {}
    for k, v in zip(keys, row, strict=True):
        out[k] = v if v is None or isinstance(v, bool | int | str) else str(v)
    return out


# --- writes (inside the caller's transaction) ---------------------------------------------------------------------


def allocate_nonce(conn: Connection, sender: str) -> tuple[int, bool]:
    """Lock the sender's allocator row and choose the nonce: the lowest nonce of a ``CANCELLED`` intent that no live
    intent holds (re-binding, T-CHAIN-24), else ``next_nonce``. Returns ``(nonce, rebound)``; :func:`bind_intent`
    inserts the intent and advances ``next_nonce`` in the same transaction (the caller holds the obligation lock)."""
    row = conn.execute(
        "SELECT next_nonce, nonce_baseline FROM reserve_address WHERE address = %s FOR UPDATE", (sender,)
    ).fetchone()
    if row is None:
        raise LookupError(f"{sender} is not a reserve address")
    rebind = conn.execute(
        """SELECT min(c.nonce) FROM chain_intent c WHERE c.sender = %s AND c.status = 'CANCELLED' AND c.nonce >= %s
             AND NOT EXISTS (SELECT 1 FROM chain_intent d WHERE d.sender = c.sender AND d.nonce = c.nonce
                               AND d.status <> 'CANCELLED')""",
        (sender, int(row[1])),
    ).fetchone()
    if rebind is not None and rebind[0] is not None:
        return int(rebind[0]), True
    return int(row[0]), False


def bind_intent(conn: Connection, intent_id: UUID, obligation_id: UUID, sender: str, nonce: int, rebound: bool) -> None:
    """Insert the intent (``PLANNED``; ``chain_intent_guard`` checks the nonce) and, for a fresh nonce, advance the
    allocator. Committed only together with the first attempt (``chain_intent_has_attempt``)."""
    conn.execute(
        "INSERT INTO chain_intent (id, obligation_id, sender, nonce) VALUES (%s, %s, %s, %s)",
        (intent_id, obligation_id, sender, nonce),
    )
    if not rebound:
        conn.execute("UPDATE reserve_address SET next_nonce = %s WHERE address = %s", (nonce + 1, sender))


@dataclass(frozen=True, slots=True)
class DecodedFields:
    """Fields decoded from the signed bytes by the read-only verification decoder (R-3, R-5)."""

    chain_id: str
    sender: str
    nonce: int
    fee: int
    expires_at_ms: int
    op: ChainOp
    recipient: str | None
    amount: int
    memo: bytes


def insert_attempt(
    conn: Connection, attempt_id: UUID, intent_id: UUID, attempt_no: int, tx_bytes: bytes, yap_tx_id: bytes,
    cometbft_tx_hash: bytes, d: DecodedFields,
) -> None:  # fmt: skip
    conn.execute(
        """INSERT INTO chain_intent_attempt (id, intent_id, attempt_no, yap_tx_id, cometbft_tx_hash,
                  signed_bytes, chain_id, fee, expires_at_ms, tx_sender, tx_nonce, tx_op, tx_recipient, tx_amount,
                  tx_memo, verified_at)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, clock_timestamp())""",
        (attempt_id, intent_id, attempt_no, yap_tx_id, cometbft_tx_hash, tx_bytes, d.chain_id, d.fee, d.expires_at_ms,
         d.sender, d.nonce, str(d.op), d.recipient, d.amount, d.memo),
    )  # fmt: skip


def cas_status(conn: Connection, intent_id: UUID, expected: IntentStatus, new: IntentStatus) -> bool:
    """Compare-and-set (contract §6.2): ``False`` when another actor moved the intent first."""
    cur = conn.execute(
        "UPDATE chain_intent SET status = %s, updated_at = clock_timestamp() WHERE id = %s AND status = %s",
        (str(new), intent_id, str(expected)),
    )
    return cur.rowcount == 1


def record_proof(conn: Connection, attempt_id: UUID, height: int, block_time_ms: int, sender_nonce: int) -> bool:
    cur = conn.execute(
        """UPDATE chain_intent_attempt SET proof_height = %s, proof_block_time_ms = %s, proof_nonce = %s,
                  proven_at = clock_timestamp()
           WHERE id = %s AND proof_height IS NULL""",
        (height, block_time_ms, sender_nonce, attempt_id),
    )
    return cur.rowcount == 1


def halt_intent(conn: Connection, intent_id: UUID, reason: str) -> bool:
    cur = conn.execute(
        """UPDATE chain_intent SET status = 'HALTED', halted_reason = %s, updated_at = clock_timestamp()
           WHERE id = %s AND status = ANY(%s)""",
        (reason[:2000], intent_id, [str(s) for s in (*OPEN_STATUSES, IntentStatus.NOT_EXECUTED)]),
    )
    return cur.rowcount == 1


def raise_freeze(conn: Connection, reason: str, *, set_by: str = "yapbet-gateway") -> None:
    """Raise ``withdrawals_frozen`` (cause ``RESERVE_SHORTFALL``: a foreign transaction from R); an already active
    flag keeps its cause (``system_flag_guard``). Its own transaction, holding no other domain lock (contract §7)."""
    conn.execute(
        """INSERT INTO system_flag (name, active, reason, cause, set_by) VALUES (%s, true, %s, %s, %s)
           ON CONFLICT (name) DO UPDATE SET active = true, reason = EXCLUDED.reason, cause = EXCLUDED.cause,
                  set_at = clock_timestamp(), set_by = EXCLUDED.set_by
           WHERE NOT system_flag.active""",
        (FreezeFlag.WITHDRAWALS_FROZEN, reason[:2000], FreezeCause.RESERVE_SHORTFALL, set_by),
    )


def heartbeat(conn: Connection, worker_id: str) -> None:
    conn.execute(
        """INSERT INTO worker_heartbeat (worker_id, started_at, beat_at)
           VALUES (%s, clock_timestamp(), clock_timestamp())
           ON CONFLICT (worker_id) DO UPDATE SET beat_at = EXCLUDED.beat_at""",
        (worker_id,),
    )
