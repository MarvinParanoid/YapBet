"""Moderation removal of a challenge, challenge side (M1.8 contracts §3.9, §3.6, §5.1; D108, D115) — the locks, the
freeze and the void. The staff operation (the ``moderation_action`` and ``hidden_content`` rows, the
``MODERATION_ACTION`` entry, the audit event) is :mod:`yapbet.moderation.removals`, which calls :func:`prepare`
before it appends anything and :func:`void` after the ``MODERATION_ACTION`` entry exists.

**Never a winner** (D115): the only outcome this path can produce is the ``CANCELLED`` void of
:func:`yapbet.challenges.core.void_active`, which has no outcome argument — ``OPEN`` releases ``a`` to the proposer,
every later state refunds ``A`` to the proposer and ``F`` to the opponent, exactly as locked.

Lock order: community ``FOR SHARE`` (staff hold no membership), the challenge, the settlement accounts (one call, taken
**before** the first log append, even before the request's own ``advance``, which may append) — then the caller's log
entries.
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from yapbet.challenges import core
from yapbet.challenges.core import Challenge, Frozen
from yapbet.db.tx import Tx
from yapbet.errors import NotFound
from yapbet.ledger.settlement import refuse_if_frozen
from yapbet.resolution.common import Ctx, lock_community

VOID_CAUSE = "MODERATION_REMOVED"


def prepare(tx: Tx, ctx: Ctx, challenge_id: UUID) -> tuple[Challenge, datetime]:
    """Lock and advance the challenge; returns it with the recorded time of the removal. A non-terminal challenge is
    refused with ``SETTLEMENT_FROZEN`` (nothing committed) while ``settlement_frozen`` is active (§3.6); a terminal one
    needs no money and is only hidden by the caller."""
    first = core.get(tx, challenge_id)
    if first is None:
        raise NotFound("No such resource.")
    lock_community(tx, first.community_id)
    ch = core.lock_challenge(tx, challenge_id)
    if not ch.terminal:
        core.lock_settlement_accounts(tx, ch)
    ch = core.advance(tx, ctx, ch, frozen=Frozen.SKIP)  # a due time transition first; a frozen settling one waits
    if not ch.terminal:
        refuse_if_frozen(tx)
    return ch, core.action_time(tx, ch)


def void(tx: Tx, ctx: Ctx, ch: Challenge, *, action_id: UUID, t: datetime) -> Challenge:
    """Void ``ch`` (non-terminal) with the ``MODERATION_ACTION`` entry of ``action_id`` as the deciding entry (D108):
    exact refunds, both parties' receipts, ``CHALLENGE_SETTLED`` (``decided_by`` ``NONE``, ``void_cause``
    ``MODERATION_REMOVED``)."""
    return core.void_active(tx, ctx, ch, void_cause=VOID_CAUSE, deciding=("MODERATION_ACTION", action_id), t=t)
