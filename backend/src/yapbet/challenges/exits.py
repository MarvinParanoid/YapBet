"""The exits of an accepted-or-open challenge that need a party (M1.7 integration contracts §3.2, §4, §7): H3 decline
(the opponent), H4 withdraw (the proposer) and H6 mutual cancel (consent of each party).

* **H3/H4** — only while ``OPEN`` and ``t < accept_deadline``: the status, ``CHALLENGE_RELEASE`` of the whole ``a``
  (``challenge:{id}:release``, at most once per challenge: the acceptance's release of ``a − A`` and this one exclude
  each other by the status), ``CHALLENGE_DECLINED``/``CHALLENGE_WITHDRAWN`` with ``{challenge_id, released}`` and the
  receipts of §7.2. A decline is silent (no reason is asked, stored or shown, SEC-CH2). Both continue during
  every freeze.
* **H6** — a consent per party (``PRIMARY KEY (challenge_id, user_id)``), only while ``ACCEPTED`` and ``t < close_at``.
  It is **refused while ``settlement_frozen``** (D92, ``503 SETTLEMENT_FROZEN``, nothing recorded — also the first
  consent, contracts §11 O7). The second consent refunds ``A`` to the proposer and ``F`` to the opponent in one
  ``REFUND`` posting ``challenge:{id}:settle`` (**no** ``settlement`` row), sets ``CANCELLED_MUTUAL`` and appends
  ``CHALLENGE_CANCELLED``. A single consent lapses at ``close_at`` (it stays recorded and is ignored outside
  ``ACCEPTED``).

Every operation follows the contract flow: locks of :func:`core.begin` (community, challenge, memberships), then
:func:`core.advance` before anything is validated, then role, state, time, the freeze, the ledger accounts (one
``lock_accounts`` call, always before the log head), the effects, the log entry and the receipts, in one transaction.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from uuid import UUID

from yapbet import failpoints
from yapbet.challenges import core, notify, receipts
from yapbet.challenges.core import Challenge, Frozen
from yapbet.db.tx import Tx
from yapbet.errors import Forbidden, InternalError, InvalidState
from yapbet.evidence.log import LogAppend
from yapbet.ledger import escrow
from yapbet.ledger.contracts import PostingKind
from yapbet.ledger.settlement import refuse_if_frozen
from yapbet.resolution.common import Ctx
from yapbet.resolution.errors import NotParticipant


def _release_exit(tx: Tx, ctx: Ctx, ch: Challenge, *, status: str, entry_type: str, t: datetime) -> LogAppend:
    """The shared body of H3 and H4: status, release of ``a``, log entry (``released = a``)."""
    tx.execute(
        "UPDATE challenge SET status = %s, ended_at = %s, last_event_at = %s, next_due_at = NULL WHERE id = %s",
        (status, t, t, ch.id),
    )
    escrow.challenge_release(
        tx, challenge_id=ch.id, community_id=ch.community_id, proposer_id=ch.proposer_id, amount=ch.a
    )
    failpoints.hit("challenge.release.after_posting")  # crash test: the posting without the log entry
    return core.append(tx, ctx, ch, entry_type, ch.id, {"challenge_id": str(ch.id), "released": str(ch.a)})


def _open_exit(tx: Tx, ctx: Ctx, ch: Challenge, user_id: UUID, *, actor: UUID) -> datetime:
    """Guards of H3/H4 after ``advance``: the role (``actor``), ``OPEN`` and ``t < accept_deadline``; returns ``t``."""
    if user_id != actor:
        if user_id in (ch.proposer_id, ch.opponent_id):
            raise Forbidden("This action belongs to the other party.")
        raise NotParticipant("Only a party can do this.")
    t = core.action_time(tx, ch)
    if ch.status != "OPEN" or t >= ch.accept_deadline:
        raise InvalidState("The challenge is not open.")
    return t


def decline(tx: Tx, ctx: Ctx, *, challenge_id: UUID, user_id: UUID) -> Challenge:
    """H3 by the opponent."""
    ch, _ = core.begin(tx, challenge_id, user_id)
    ch = core.advance(tx, ctx, ch, frozen=Frozen.SKIP)
    t = _open_exit(tx, ctx, ch, user_id, actor=ch.opponent_id)
    entry = _release_exit(tx, ctx, ch, status="DECLINED", entry_type="CHALLENGE_DECLINED", t=t)
    receipts.issue_declined(tx, ctx, ch, entry, t)
    notify.declined(tx, ch.id)
    return replace(ch, status="DECLINED", ended_at=t, last_event_at=t, next_due_at=None)


def withdraw(tx: Tx, ctx: Ctx, *, challenge_id: UUID, user_id: UUID) -> Challenge:
    """H4 by the proposer."""
    ch, _ = core.begin(tx, challenge_id, user_id)
    ch = core.advance(tx, ctx, ch, frozen=Frozen.SKIP)
    t = _open_exit(tx, ctx, ch, user_id, actor=ch.proposer_id)
    entry = _release_exit(tx, ctx, ch, status="WITHDRAWN", entry_type="CHALLENGE_WITHDRAWN", t=t)
    receipts.issue_withdrawn(tx, ctx, ch, entry, t)
    return replace(ch, status="WITHDRAWN", ended_at=t, last_event_at=t, next_due_at=None)


def consents(tx: Tx, challenge_id: UUID) -> set[UUID]:
    """The parties who consented to cancel (recorded consents; they lapse at ``close_at`` but are never deleted)."""
    rows = tx.execute(
        "SELECT user_id FROM challenge_cancel_consent WHERE challenge_id = %s", (challenge_id,)
    ).fetchall()
    return {UUID(str(r[0])) for r in rows}


def consent_to_cancel(tx: Tx, ctx: Ctx, *, challenge_id: UUID, user_id: UUID) -> Challenge:
    """H6 by a party: records the consent; the second one refunds ``A`` and ``F`` and ends the challenge."""
    ch, _ = core.begin(tx, challenge_id, user_id)
    ch = core.advance(tx, ctx, ch, frozen=Frozen.SKIP)
    if user_id not in (ch.proposer_id, ch.opponent_id):
        raise NotParticipant("Only a party can consent to cancel.")
    if ch.status != "ACCEPTED":
        raise InvalidState("The challenge is not accepted, or it has closed.")
    t = core.action_time(tx, ch)
    if t >= ch.close_at:  # advance applies H7 at now ≥ close_at; the recorded t is never earlier than the last event
        raise InvalidState("The challenge has closed.")
    refuse_if_frozen(tx)  # D92: nothing is recorded while settlement_frozen — also the first consent
    given = consents(tx, ch.id)
    if user_id in given:
        return ch  # idempotent: the party's consent is recorded already
    other = ch.opponent_id if user_id == ch.proposer_id else ch.proposer_id
    tx.execute(
        "INSERT INTO challenge_cancel_consent (challenge_id, user_id, community_id, t) VALUES (%s, %s, %s, %s)",
        (ch.id, user_id, ch.community_id, t),
    )
    if other not in given:
        notify.cancel_requested(tx, ch.id, to_party=other, proposer_id=ch.proposer_id)
        return ch  # no log entry, and no receipt: a challenge receipt needs a log entry (receipts module docstring)
    return _cancel(tx, ctx, ch, user_id, t)


def _cancel(tx: Tx, ctx: Ctx, ch: Challenge, user_id: UUID, t: datetime) -> Challenge:
    """The completing consent: ``REFUND`` of the whole escrow (``A`` and ``F``), ``CANCELLED_MUTUAL``,
    ``CHALLENGE_CANCELLED`` and the receipts; no settlement row."""
    if ch.f is None or ch.a_matched is None:
        raise InternalError(f"challenge {ch.id} is ACCEPTED without terms")
    core.lock_settlement_accounts(tx, ch)  # lock order step 4, before the log head
    escrow.settle_escrow(
        tx,
        PostingKind.REFUND,
        community_id=ch.community_id,
        challenge_id=ch.id,
        payouts={ch.proposer_id: ch.a_matched, ch.opponent_id: ch.f},
    )
    failpoints.hit("challenge.cancel.after_refund")  # crash test: the refund without the status and the log entry
    tx.execute(
        """UPDATE challenge SET status = 'CANCELLED_MUTUAL', ended_at = %s, last_event_at = %s, next_due_at = NULL
            WHERE id = %s""",
        (t, t, ch.id),
    )
    entry = core.append(
        tx,
        ctx,
        ch,
        "CHALLENGE_CANCELLED",
        ch.id,
        {"challenge_id": str(ch.id), "refund_proposer": str(ch.a_matched), "refund_opponent": str(ch.f)},
    )
    receipts.issue_consent(tx, ctx, ch, user_id, entry, t)
    receipts.issue_both_settled(tx, ctx, ch, entry, t)
    notify.settled(tx, ch.id)
    return replace(ch, status="CANCELLED_MUTUAL", ended_at=t, last_event_at=t, next_due_at=None)
