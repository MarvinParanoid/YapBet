"""Test fixtures of stream A: minimal items (communities, markets, predictions, challenges, settlements), wallet fact
rows (deposits, withdrawals, obligations) and a gateway stand-in (intents, attempts, executed transactions, proofs).

Items and wallet rows are inserted directly by the test (``app`` connection or ``Tx``) — there are no market,
challenge, withdrawal or deposit features in stream A; the rows satisfy every CHECK and trigger. Chain facts are
written by ``owner`` (``TestDatabase.owner()``) standing in for the gateway role; no trigger is bypassed.
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4, uuid7

from tests.support import factories as f
from yapbet.ledger.escrow import open_challenge_escrow, open_market_escrow
from yapbet.ledger.posting import create_account

# --- items ---------------------------------------------------------------------------------------------------------


def community(app: Any, owner_user: UUID, *, name: str = "test community") -> UUID:
    cid = uuid7()
    app.execute(
        "INSERT INTO community (id, name, language, created_by_user_id) VALUES (%s, %s, 'en', %s)",
        (cid, name, owner_user),
    )
    app.execute(
        """INSERT INTO community_policy (community_id, version, min_stake, stake_cap, dispute_window_s, created_by_user_id)
           VALUES (%s, 1, 10000, 10000000000, 86400, %s)""",
        (cid, owner_user),
    )
    app.execute("INSERT INTO membership (community_id, user_id, role) VALUES (%s, %s, 'OWNER')", (cid, owner_user))
    return cid


def join(app: Any, community_id: UUID, user_id: UUID) -> None:
    app.execute(
        "INSERT INTO membership (community_id, user_id) VALUES (%s, %s) ON CONFLICT DO NOTHING", (community_id, user_id)
    )


def market(app: Any, community_id: UUID, creator: UUID) -> UUID:
    """An ``OPEN`` market (resolver = creator) with its escrow account."""
    mid = uuid7()
    app.execute(
        """INSERT INTO market (id, community_id, policy_version, created_by_user_id, resolver_user_id, visibility,
                               ambiguity_rule, status, close_at, resolve_by, opened_at, last_event_at, created_at,
                               next_due_at)
           VALUES (%s, %s, 1, %s, %s, 'OPEN', 'INVALID', 'OPEN', now() + interval '1 day', now() + interval '2 days',
                   now(), now(), now(), now() + interval '1 day')""",
        (mid, community_id, creator, creator),
    )
    open_market_escrow(app, mid, community_id)
    return mid


def prediction(  # noqa: PLR0917 - positional like the prediction row
    app: Any, market_id: UUID, community_id: UUID, user_id: UUID, side: str, stake: int, *, late: bool = False
) -> tuple[UUID, int]:
    """A prediction row (next ``seq``; the member's position on first use). Returns (prediction id, seq).
    ``late`` dates it after the market's close (a deliberately broken row for the ACC-11 test)."""
    row = app.execute("SELECT last_seq + 1 FROM market WHERE id = %s", (market_id,)).fetchone()
    seq = int(row[0])
    has_position = app.execute(
        "SELECT 1 FROM market_position WHERE market_id = %s AND user_id = %s", (market_id, user_id)
    ).fetchone()
    if has_position is None:
        n = app.execute("SELECT count(*) + 1 FROM market_position WHERE market_id = %s", (market_id,)).fetchone()
        app.execute(  # revision 0009 a: the pseudonym row first (a fixture label; the service draws a random one)
            """INSERT INTO market_pseudonym (market_id, user_id, community_id, label, pmid, created_at)
               VALUES (%s, %s, %s, %s, %s, now())""",
            (market_id, user_id, community_id, 100_000 + int(n[0]), secrets.token_hex(8)),
        )
        app.execute(
            """INSERT INTO market_position (market_id, user_id, community_id, side, first_seq, created_at)
               VALUES (%s, %s, %s, %s, %s, now())""",
            (market_id, user_id, community_id, side, seq),
        )
    pid = uuid7()
    app.execute(
        """INSERT INTO prediction (id, market_id, community_id, user_id, seq, t, side, stake)
           VALUES (%s, %s, %s, %s, %s, now() + %s * interval '3 days', %s, %s)""",
        (pid, market_id, community_id, user_id, seq, int(late), side, stake),
    )
    app.execute("UPDATE market SET last_seq = %s, last_event_at = now() WHERE id = %s", (seq, market_id))
    return pid, seq


def settle_market_rows(
    app: Any,
    *,
    market_id: UUID,
    community_id: UUID,
    outcome: str,
    summary: Any,
    lines: list[dict[str, str]],
    posting_id: UUID | None,
    void_cause: str | None = None,
) -> UUID:
    """The settlement row and lines (from ``compute_settlement``) and the market's ``SETTLED`` transition."""
    sid = uuid7()
    app.execute(
        """INSERT INTO settlement (id, community_id, market_id, settlement_kind, settlement_reason, outcome, void_cause,
                                   scored, total, eligible_total, late_refund_total, winning_pool, losing_pool, residual,
                                   posting_id, input_commitment, output_commitment, t)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now())""",
        (sid, community_id, market_id, summary.kind, summary.reason, outcome, void_cause, summary.scored,
         int(summary.total), int(summary.eligible_total), int(summary.late_refund_total),
         None if summary.winning_pool is None else int(summary.winning_pool),
         None if summary.losing_pool is None else int(summary.losing_pool), int(summary.residual), posting_id,
         secrets.token_bytes(32), secrets.token_bytes(32)),
    )  # fmt: skip
    for ln in lines:
        app.execute(
            """INSERT INTO settlement_line (settlement_id, user_id, side, stake_total, eligible_stake, payout,
                                            residual_share, late_refund, amount)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
            (sid, UUID(ln["participant"]), ln["side"], int(ln["stake_total"]), int(ln["eligible_stake"]),
             int(ln["payout"]), int(ln["residual_share"]), int(ln["late_refund"]), int(ln["amount"])),
        )  # fmt: skip
    app.execute(
        "UPDATE market SET status = 'SETTLED', ended_at = now(), next_due_at = NULL, last_event_at = now() WHERE id = %s",
        (market_id,),
    )
    return sid


def market_leaves(app: Any, market_id: UUID) -> list[dict[str, Any]]:
    """The market's predictions as ``compute_settlement`` leaves (the reference port, independent of the ledger)."""
    return [
        {"seq": int(s), "kind": "PREDICTION", "participant": str(u), "side": side, "stake": int(st), "accepted_at": t}
        for s, u, side, st, t in app.execute(
            "SELECT seq, user_id, side, stake, t FROM prediction WHERE market_id = %s ORDER BY seq", (market_id,)
        ).fetchall()
    ]


def challenge(
    app: Any, community_id: UUID, proposer: UUID, opponent: UUID, *, a: int, c: int, side: str = "YES"
) -> UUID:
    """An ``OPEN`` challenge with its escrow account."""
    chid = uuid7()
    app.execute(
        """INSERT INTO challenge (id, community_id, policy_version, proposer_user_id, opponent_user_id, claim, yes_means,
                                  source_text, proposer_side, a, c, accept_deadline, close_at, last_event_at, created_at,
                                  next_due_at)
           VALUES (%s, %s, 1, %s, %s, 'claim', 'yes means yes', 'source', %s, %s, %s, now() + interval '1 day',
                   now() + interval '2 days', now(), now(), now() + interval '1 day')""",
        (chid, community_id, proposer, opponent, side, a, c),
    )
    open_challenge_escrow(app, chid, community_id)
    return chid


# --- chain stand-in -----------------------------------------------------------------------------------------------


def txid(signed: bytes) -> bytes:
    """``H_tag("YAP/txid/v1", bytes)`` as the attempt CHECK computes it (pinned interface R-1)."""
    return hashlib.sha256(b"\x0b" + b"YAP/txid/v1" + signed).digest()


@dataclass
class Attempt:
    id: UUID
    intent_id: UUID
    no: int
    yap_tx_id: bytes
    cometbft: bytes
    fee: int
    expires_at_ms: int


@dataclass
class Chain:
    """Gateway stand-in on the owner connection (autocommit): records chain facts, intents and attempts."""

    owner: Any
    reserve: f.Reserve
    heights: int = 100
    external: dict[str, str] = field(default_factory=dict)
    ext_nonce: dict[str, int] = field(default_factory=dict)

    def address(self, name: str) -> str:
        if name in ("hot", "cold", "anchor"):
            return str(getattr(self.reserve, name))
        if name not in self.external:
            self.external[name] = f.tyap_address()
        return self.external[name]

    def next_height(self, height: int | None) -> int:
        """``height`` if given (vector heights), else the next free height (factories record blocks too)."""
        top = int(self.owner.execute("SELECT coalesce(max(height), 0) FROM yapbet.chain_tx").fetchone()[0])
        self.heights = max(self.heights + 1, top + 1, height or 0)
        return self.heights

    def record(
        self,
        *,
        sender: str,
        recipient: str | None,
        amount: int,
        fee: int = f.MIN_FEE,
        nonce: int | None = None,
        height: int | None = None,
        yap_tx_id: bytes | None = None,
        cometbft: bytes | None = None,
        memo: bytes = b"",
    ) -> bytes:
        """One executed transaction (``chain_tx``) as the watcher records it."""
        s = self.address(sender)
        if nonce is None:
            nonce = self.ext_nonce.get(s, 0)
            self.ext_nonce[s] = nonce + 1
        h = self.next_height(height)
        tid = yap_tx_id or secrets.token_bytes(32)
        self.owner.execute(
            """INSERT INTO yapbet.chain_tx (yap_tx_id, cometbft_tx_hash, height, tx_index, block_time_ms, op, sender,
                      recipient, amount, fee, nonce, memo)
               VALUES (%s, %s, %s, 0, %s, %s, %s, %s, %s, %s, %s, %s)""",
            (tid, cometbft or secrets.token_bytes(32), h, 1_700_000_000_000 + h * 1000,
             "TRANSFER" if recipient is not None else "BURN", s,
             None if recipient is None else self.address(recipient), amount, fee, nonce, memo),
        )  # fmt: skip
        return tid

    def inbound(self, sender: str, recipient: str, amount: int, height: int | None = None) -> bytes:
        return self.record(sender=sender, recipient=recipient, amount=amount, height=height)

    def sign(self, obligation_id: UUID, *, fee: int, broadcast: bool = True) -> Attempt:
        """G1–G3 (+ G5): the intent (next nonce of the sender) with attempt 1, or a further attempt after a proof."""
        o = self.owner
        with o.transaction():
            ob = o.execute(
                "SELECT sender, op, recipient, amount, memo FROM yapbet.chain_obligation WHERE id = %s",
                (obligation_id,),
            ).fetchone()
            sender = ob[0]
            intent = o.execute(
                "SELECT id, nonce, status FROM yapbet.chain_intent WHERE obligation_id = %s", (obligation_id,)
            ).fetchone()
            if intent is None:
                nonce = int(
                    o.execute(
                        "SELECT next_nonce FROM yapbet.reserve_address WHERE address = %s FOR UPDATE", (sender,)
                    ).fetchone()[0]
                )
                intent_id = uuid7()
                o.execute(
                    "INSERT INTO yapbet.chain_intent (id, obligation_id, sender, nonce) VALUES (%s, %s, %s, %s)",
                    (intent_id, obligation_id, sender, nonce),
                )
                o.execute("UPDATE yapbet.reserve_address SET next_nonce = %s WHERE address = %s", (nonce + 1, sender))
                no = 1
            else:
                intent_id, nonce = intent[0], int(intent[1])
                no = int(
                    o.execute(
                        "SELECT coalesce(max(attempt_no), 0) + 1 FROM yapbet.chain_intent_attempt WHERE intent_id = %s",
                        (intent_id,),
                    ).fetchone()[0]
                )
            signed = secrets.token_bytes(96)
            att = Attempt(uuid7(), intent_id, no, txid(signed), hashlib.sha256(signed).digest(), fee,
                          1_700_000_000_000 + no * 3_600_000)  # fmt: skip
            o.execute(
                """INSERT INTO yapbet.chain_intent_attempt (id, intent_id, attempt_no, yap_tx_id, cometbft_tx_hash,
                          signed_bytes, chain_id, fee, expires_at_ms, tx_sender, tx_nonce, tx_op, tx_recipient,
                          tx_amount, tx_memo, verified_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now())""",
                (att.id, intent_id, no, att.yap_tx_id, att.cometbft, signed, f.CHAIN_ID, fee, att.expires_at_ms,
                 sender, nonce, ob[1], ob[2], ob[3], ob[4]),
            )  # fmt: skip
            o.execute(
                "UPDATE yapbet.chain_intent SET status = 'SIGNED', updated_at = now() WHERE id = %s", (intent_id,)
            )
            if broadcast:
                o.execute("UPDATE yapbet.chain_intent SET status = 'BROADCAST' WHERE id = %s", (intent_id,))
        return att

    def set_intent(self, intent_id: UUID, status: str) -> None:
        self.owner.execute("UPDATE yapbet.chain_intent SET status = %s, updated_at = now() WHERE id = %s",
                           (status, intent_id))  # fmt: skip

    def prove_not_executed(self, att: Attempt) -> None:
        """A non-execution proof for the attempt and the intent ``NOT_EXECUTED`` (via ``UNKNOWN`` if broadcast)."""
        o = self.owner
        with o.transaction():
            o.execute(
                """UPDATE yapbet.chain_intent_attempt SET proof_height = %s, proof_block_time_ms = %s,
                          proof_nonce = (SELECT nonce FROM yapbet.chain_intent WHERE id = %s), proven_at = now()
                    WHERE id = %s""",
                (self.next_height(None), att.expires_at_ms + 1, att.intent_id, att.id),
            )
            status = o.execute("SELECT status FROM yapbet.chain_intent WHERE id = %s", (att.intent_id,)).fetchone()[0]
            if status == "BROADCAST":
                o.execute("UPDATE yapbet.chain_intent SET status = 'UNKNOWN' WHERE id = %s", (att.intent_id,))
            o.execute("UPDATE yapbet.chain_intent SET status = 'NOT_EXECUTED' WHERE id = %s", (att.intent_id,))

    def execute(self, att: Attempt, *, amount: int, height: int | None = None) -> bytes:
        """The attempt executed in a final block: ``chain_tx`` and the intent ``FINAL`` (watcher, one transaction)."""
        o = self.owner
        with o.transaction():
            sender, nonce, op_, recipient, memo = o.execute(
                """SELECT i.sender, i.nonce, o.op, o.recipient, o.memo FROM yapbet.chain_intent i
                     JOIN yapbet.chain_obligation o ON o.id = i.obligation_id WHERE i.id = %s""",
                (att.intent_id,),
            ).fetchone()
            h = self.next_height(height)
            o.execute(
                """INSERT INTO yapbet.chain_tx (yap_tx_id, cometbft_tx_hash, height, tx_index, block_time_ms, op,
                          sender, recipient, amount, fee, nonce, memo)
                   VALUES (%s, %s, %s, 0, %s, %s, %s, %s, %s, %s, %s, %s)""",
                (att.yap_tx_id, att.cometbft, h, 1_700_000_000_000 + h * 1000, op_, sender, recipient, amount,
                 att.fee, nonce, memo),
            )  # fmt: skip
            o.execute(
                "UPDATE yapbet.chain_intent SET status = 'FINAL', final_yap_tx_id = %s, updated_at = now() WHERE id = %s",
                (att.yap_tx_id, att.intent_id),
            )
        return att.yap_tx_id

    def set_cursor(self, height: int) -> None:
        self.owner.execute(
            "UPDATE yapbet.chain_network SET cursor_height = greatest(cursor_height, %s), cursor_updated_at = now()",
            (height,),
        )


# --- wallet fact rows (stand-ins for streams B and C) -------------------------------------------------------------


def deposit(app: Any, yap_tx_id: bytes, *, purpose: str = "MEMBER", status: str, user_id: UUID | None = None) -> UUID:
    did = uuid7()
    app.execute(
        "INSERT INTO deposit (id, yap_tx_id, purpose, status, user_id) VALUES (%s, %s, %s, %s, %s)",
        (did, yap_tx_id, purpose, status, user_id),
    )
    return did


@dataclass
class Withdrawal:
    id: UUID
    user_id: UUID
    address: str
    gross: int
    fee_reserved: int
    net: int
    fee_waived: bool
    pending: UUID
    obligation_id: UUID | None = None
    attempts: list[Attempt] = field(default_factory=list)


def withdrawal(
    app: Any, user_id: UUID, address: str, *, gross: int, fee_reserved: int, fee_waived: bool = False
) -> Withdrawal:
    """``withdrawal_address`` (if new) + ``withdrawal`` (``REQUESTED``) + its pending account."""
    row = app.execute(
        "SELECT id FROM withdrawal_address WHERE user_id = %s AND address = %s", (user_id, address)
    ).fetchone()
    address_id = row[0] if row is not None else uuid7()
    if row is None:
        app.execute(
            "INSERT INTO withdrawal_address (id, user_id, address) VALUES (%s, %s, %s)", (address_id, user_id, address)
        )
    net = gross if fee_waived else gross - fee_reserved
    wid = uuid7()
    app.execute(
        """INSERT INTO withdrawal (id, user_id, address_id, address, gross, fee_reserved, net, fee_waived, requested_at)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, yb_now())""",
        (wid, user_id, address_id, address, gross, fee_reserved, net, fee_waived),
    )
    pending = create_account(app, "PENDING_WITHDRAWAL", wid)  # type: ignore[arg-type]
    return Withdrawal(wid, user_id, address, gross, fee_reserved, net, fee_waived, pending)


def obligation(
    app: Any,
    *,
    kind: str,
    key: str,
    sender: str,
    recipient: str | None,
    amount: int,
    max_fee: int,
    withdrawal_id: UUID | None = None,
    deposit_id: UUID | None = None,
    anchor_id: UUID | None = None,
    transfer_purpose: str | None = None,
    signed_offline: bool = False,
    created_by: UUID | None = None,
) -> UUID:
    oid = uuid7()
    app.execute(
        """INSERT INTO chain_obligation (id, key, kind, sender, op, recipient, amount, max_fee, memo, withdrawal_id,
                                         deposit_id, anchor_id, transfer_purpose, signed_offline, created_by_user_id)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
        (oid, key, kind, sender, "BURN" if recipient is None else "TRANSFER", recipient, amount, max_fee,
         secrets.token_bytes(16), withdrawal_id, deposit_id, anchor_id, transfer_purpose, signed_offline, created_by),
    )  # fmt: skip
    return oid


def log_anchor(app: Any, period: str) -> UUID:
    aid = uuid7()
    app.execute(
        "INSERT INTO log_anchor (id, period, root, heads, memo) VALUES (%s, %s, %s, '[]', %s)",
        (aid, period, secrets.token_bytes(32), secrets.token_bytes(43)),
    )
    return aid


def deletion_request(app: Any, user_id: UUID) -> None:
    """``CLOSING`` with ``WITHDRAW`` (the default), the user ``DELETION_PENDING``."""
    app.execute(
        "UPDATE app_user SET status = 'DELETION_PENDING', deletion_requested_at = yb_now() WHERE id = %s", (user_id,)
    )
    app.execute("INSERT INTO deletion_request (user_id, requested_at) VALUES (%s, yb_now())", (user_id,))


def start_forfeit_grace(app: Any, user_id: UUID) -> None:
    app.execute(
        """UPDATE deletion_request SET phase = 'PENDING', remainder_handling = 'FORFEIT', forfeit_acknowledged_at = n.t,
                  grace_started_at = n.t, effective_at = n.t + interval '7 days'
             FROM (SELECT yb_now() AS t) n WHERE user_id = %s""",
        (user_id,),
    )


def noon_utc_offset(days: int = 0) -> float:
    """Seconds to add to the real clock so that ``yb_now()`` is 12:00 UTC today (+ ``days``): grant days never
    straddle midnight in a test."""
    now = datetime.now(UTC)
    target = now.replace(hour=12, minute=0, second=0, microsecond=0) + timedelta(days=days)
    return (target - now).total_seconds()


def new_user(app: Any) -> UUID:
    return f.create_user(app, user_id=uuid4())
