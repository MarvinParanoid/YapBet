"""``CHALLENGE`` receipts of the outcome path (M1.7 integration contracts §7.2): the acting party's receipt of H8,
H10, H12 and H14 and the settlement receipts of the two settlements this stream triggers (H10, H14).

Format and signing are the shared primitive's (``evidence.receipts.issue``); ``UNIQUE (user_id, receipt_type,
source_id)`` makes a replay find the existing receipt, and :func:`issue_once` skips an existing one explicitly so a
second issuer of the same fact (the time paths of stream B) can never fail a transaction. No text, reason or other
party's data is ever put in a receipt (§7.2)."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID, uuid5, uuid7

from yapbet.challenges import core
from yapbet.challenges.core import Challenge
from yapbet.db.tx import Tx
from yapbet.evidence import receipts
from yapbet.resolution.common import Ctx, cmid, fmt


def derived_source(ch: Challenge, action: str) -> UUID:
    """``uuid5(challenge_id, "<action>")`` — the receipt source of an action without a fact row of its own (§7.2)."""
    return uuid5(ch.id, action)


def issue_once(  # noqa: PLR0917
    tx: Tx, ctx: Ctx, ch: Challenge, user_id: UUID, source_id: UUID, log_entry: dict[str, str], t: datetime
) -> None:
    """One receipt of ``user_id`` for ``source_id`` (``log_entry`` = ``head`` = the action's entry, appended in this
    transaction under the log-head lock)."""
    exists = tx.execute(
        "SELECT 1 FROM receipt WHERE user_id = %s AND receipt_type = 'CHALLENGE' AND source_id = %s",
        (user_id, source_id),
    ).fetchone()
    if exists is not None:
        return
    receipts.issue(
        tx,
        ctx.signer,
        community_id=ch.community_id,
        user_id=user_id,
        source_id=source_id,
        created_at=t,
        record={
            "community_id": str(ch.community_id),
            "receipt_id": str(uuid7()),
            "kind": "CHALLENGE",
            "item_type": "CHALLENGE",
            "item_id": str(ch.id),
            "recipient": cmid(ctx, ch.community_id, user_id),
            "issued_at": fmt(t),
            "leaf": None,
            "leaf_hash": None,
            "log_entry": log_entry,
            "head": log_entry,
            "party_probability": None,
        },
    )


def _settled_position(tx: Tx, ch: Challenge) -> dict[str, str]:
    index, entry_hash, _ = core.entry(tx, ch.community_id, "CHALLENGE_SETTLED", ch.id)
    return {"index": str(index), "entry_hash": entry_hash}


def settlement_receipts(tx: Tx, ctx: Ctx, ch: Challenge, t: datetime) -> None:
    """Both parties' receipt of the settlement (payout or refund, §7.2): ``uuid5(c, "settled")`` at the position of
    ``CHALLENGE_SETTLED``."""
    position = _settled_position(tx, ch)
    source = derived_source(ch, "settled")
    for user in (ch.proposer_id, ch.opponent_id):
        issue_once(tx, ctx, ch, user, source, position, t)


def settled_action_receipt(  # noqa: PLR0917
    tx: Tx, ctx: Ctx, ch: Challenge, user_id: UUID, action: str, t: datetime
) -> None:
    """The actor's receipt of an action that settled the challenge (H10 ``confirm``, H14 ``decide``) plus both
    settlement receipts."""
    issue_once(tx, ctx, ch, user_id, derived_source(ch, action), _settled_position(tx, ch), t)
    settlement_receipts(tx, ctx, ch, t)
