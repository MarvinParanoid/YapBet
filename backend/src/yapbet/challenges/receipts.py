"""Challenge receipts (M1.7 integration contracts §7.2, D97, coordinator decision O1) — the one place that builds a
``yapbet.receipt/1`` of kind ``CHALLENGE`` for every action and every terminal path of every stream.

A receipt goes to each party whose YAP moved or who acted: the action's own receipt and, for a time-driven or
completing effect, the release or settlement receipt of each party. The record format is unchanged
(``receipts.issue``): ``leaf`` and ``leaf_hash`` are ``null``, ``log_entry`` = ``head`` is the position of the
action's log entry — canonical formats §5.3 *requires* a non-null ``log_entry`` on a challenge receipt
(``E_BAD_VALUE``), so an action without a log entry (the **first** mutual-cancel consent) gets **no receipt**: contracts
§7.2 asks for ``log_entry = null`` there, which only a format change could express (reported, not worked around);
``party_probability`` is set only by the creation and acceptance receipts of stream A with the recipient's *own* value
(D94; no other receipt carries it, none carries a text, a reason or another party's datum).

``UNIQUE (user_id, receipt_type, source_id)``: one challenge needs several receipts of one user, so the ``source_id`` is
the id of the fact row when there is one (``resolution.id``, ``dispute.id``; stream C) and otherwise
``uuid5(challenge_id, "<action>")`` (:func:`source`); creation and acceptance keep ``challenge_id`` (M1.3). Every issuer
is idempotent: a receipt that exists is not issued again.

This module imports no other challenge module (``core`` calls it for the time-driven receipts, so a back-import would
be a cycle); it only needs the challenge's id, community and parties.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Protocol
from uuid import UUID, uuid5, uuid7

from yapbet.db.tx import Tx
from yapbet.evidence import log, receipts
from yapbet.resolution.common import Ctx, cmid, fmt

DECLINE = "decline"
WITHDRAW = "withdraw"
RELEASED = "released"  # the proposer's ``a`` back: decline, withdraw is its own action receipt, expiry
ACCEPT_RELEASED = "accept-released"  # the proposer's ``a − A`` back at an acceptance (H2, coordinator decision O1)
CANCEL_CONSENT = "cancel-consent"
SETTLED = "settled"  # both parties: the payout or refund of a settlement or of a completed mutual cancel
CONFIRM = "confirm"
DECIDE = "decide"

Entry = log.LogAppend | dict[str, str]  # the action's log entry, or its ``{index, entry_hash}`` position


class ChallengeLike(Protocol):
    @property
    def id(self) -> UUID: ...
    @property
    def community_id(self) -> UUID: ...
    @property
    def proposer_id(self) -> UUID: ...
    @property
    def opponent_id(self) -> UUID: ...


def source(challenge_id: UUID, action: str) -> UUID:
    """The ``source_id`` of the receipt of ``action`` (contracts §7.2): ``uuid5(challenge_id, action)``."""
    return uuid5(challenge_id, action)


def issue(
    tx: Tx,
    ctx: Ctx,
    ch: ChallengeLike,
    user_id: UUID,
    *,
    source_id: UUID,
    entry: Entry,
    t: datetime,
    party_probability: str | None = None,
) -> dict[str, Any] | None:
    """One ``CHALLENGE`` receipt for ``user_id`` with the given ``source_id``; ``None`` if it exists already.
    ``entry`` is the log entry of the action (``log_entry`` = ``head`` = its position)."""
    exists = tx.execute(
        "SELECT 1 FROM receipt WHERE user_id = %s AND receipt_type = 'CHALLENGE' AND source_id = %s",
        (user_id, source_id),
    ).fetchone()
    if exists is not None:
        return None
    position = entry if isinstance(entry, dict) else entry.position
    return receipts.issue(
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
            "log_entry": position,
            "head": position,
            "party_probability": party_probability,
        },
    )


def issue_action(  # noqa: PLR0917
    tx: Tx, ctx: Ctx, ch: ChallengeLike, user_id: UUID, action: str, entry: Entry, t: datetime
) -> dict[str, Any] | None:
    """The receipt of a named action of one party (``source_id = uuid5(challenge_id, action)``)."""
    return issue(tx, ctx, ch, user_id, source_id=source(ch.id, action), entry=entry, t=t)


# --- exits (stream B) ------------------------------------------------------------------------------------------------


def issue_declined(tx: Tx, ctx: Ctx, ch: ChallengeLike, entry: Entry, t: datetime) -> None:
    """H3: the opponent's action receipt and the proposer's release receipt (``CHALLENGE_DECLINED``)."""
    issue_action(tx, ctx, ch, ch.opponent_id, DECLINE, entry, t)
    issue_action(tx, ctx, ch, ch.proposer_id, RELEASED, entry, t)


def issue_withdrawn(tx: Tx, ctx: Ctx, ch: ChallengeLike, entry: Entry, t: datetime) -> None:
    """H4: the proposer's receipt (``CHALLENGE_WITHDRAWN``); it covers the release of ``a``."""
    issue_action(tx, ctx, ch, ch.proposer_id, WITHDRAW, entry, t)


def issue_expired(tx: Tx, ctx: Ctx, ch: ChallengeLike, entry: Entry, t: datetime) -> None:
    """H5 (time): the proposer's release receipt (``CHALLENGE_EXPIRED``)."""
    issue_action(tx, ctx, ch, ch.proposer_id, RELEASED, entry, t)


def issue_accept_released(  # noqa: PLR0917
    tx: Tx, ctx: Ctx, ch: ChallengeLike, release: int, entry: Entry, t: datetime
) -> None:
    """H2: the proposer's receipt for the unaccepted portion ``a − A`` released in the acceptance transaction
    (``CHALLENGE_ACCEPTED``); none when nothing is released (``A = a``: the proposer's YAP did not move)."""
    if release > 0:
        issue_action(tx, ctx, ch, ch.proposer_id, ACCEPT_RELEASED, entry, t)


def issue_consent(  # noqa: PLR0917
    tx: Tx, ctx: Ctx, ch: ChallengeLike, user_id: UUID, entry: Entry, t: datetime
) -> None:
    """H6: the consenting party's receipt — only for the completing consent (``CHALLENGE_CANCELLED``); the first consent
    has no log entry and so no receipt (module docstring)."""
    issue_action(tx, ctx, ch, user_id, CANCEL_CONSENT, entry, t)


def issue_both_settled(tx: Tx, ctx: Ctx, ch: ChallengeLike, entry: Entry, t: datetime) -> None:
    """Both parties' payout or refund receipt (``uuid5(c, "settled")``): every settlement (``CHALLENGE_SETTLED``, called
    by ``core.settle``) and a completed mutual cancel (``CHALLENGE_CANCELLED``)."""
    for user_id in (ch.proposer_id, ch.opponent_id):
        issue_action(tx, ctx, ch, user_id, SETTLED, entry, t)


# --- actions of streams A and C --------------------------------------------------------------------------------------


def issue_confirmed(  # noqa: PLR0917
    tx: Tx, ctx: Ctx, ch: ChallengeLike, user_id: UUID, entry: Entry, t: datetime
) -> None:
    """H10: the confirming party's receipt (``CHALLENGE_SETTLED``)."""
    issue_action(tx, ctx, ch, user_id, CONFIRM, entry, t)


def issue_decided(  # noqa: PLR0917
    tx: Tx, ctx: Ctx, ch: ChallengeLike, arbiter_id: UUID, entry: Entry, t: datetime
) -> None:
    """H14: the arbiter's receipt (``CHALLENGE_SETTLED``)."""
    issue_action(tx, ctx, ch, arbiter_id, DECIDE, entry, t)


def issue_fact(  # noqa: PLR0917
    tx: Tx, ctx: Ctx, ch: ChallengeLike, user_id: UUID, fact_id: UUID, entry: Entry, t: datetime
) -> None:
    """H8 (``resolution.id``) and H12 (``dispute.id``): the acting party's receipt (``source_id`` = the fact id)."""
    issue(tx, ctx, ch, user_id, source_id=fact_id, entry=entry, t=t)
