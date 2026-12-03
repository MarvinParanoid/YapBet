"""The one place where a challenge effect writes its in-app notifications (M1.8 integration; contracts §7.3, D111).

Every function runs in the transaction of the effect that calls it, after the effect's own writes (nothing is lost or
duplicated; the writers of :mod:`yapbet.notifications.inbox` are idempotent by ``dedupe_key`` and leave out a hidden
challenge). Recipients are the parties and, after assignment, the decider (a public role) — never the community; no
payload carries a probability or a dispute reason. A withdrawal has no notification kind: the opponent sees the state
in the challenge list."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from yapbet.db.tx import Tx
from yapbet.notifications import inbox


def received(tx: Tx, challenge_id: UUID) -> None:
    """H1: the opponent is told that a challenge awaits their answer."""
    inbox.challenge_event(tx, challenge_id, "CHALLENGE_RECEIVED", to="OPPONENT")


def accepted(tx: Tx, challenge_id: UUID) -> None:
    """H2: the proposer."""
    inbox.challenge_event(tx, challenge_id, "CHALLENGE_ACCEPTED", to="PROPOSER")


def declined(tx: Tx, challenge_id: UUID) -> None:
    """H3: the proposer."""
    inbox.challenge_event(tx, challenge_id, "CHALLENGE_DECLINED", to="PROPOSER")


def expired(tx: Tx, challenge_id: UUID) -> None:
    """H5: both parties."""
    inbox.challenge_event(tx, challenge_id, "CHALLENGE_EXPIRED", to="BOTH")


def cancel_requested(tx: Tx, challenge_id: UUID, *, to_party: UUID, proposer_id: UUID) -> None:
    """H6, first consent: the other party is asked to consent."""
    inbox.challenge_event(
        tx, challenge_id, "CHALLENGE_CANCEL_REQUESTED", to="PROPOSER" if to_party == proposer_id else "OPPONENT"
    )


def outcome_proposed(tx: Tx, challenge_id: UUID, *, proposed_by: UUID, proposer_id: UUID, outcome: str) -> None:
    """H8: the party who did not propose."""
    inbox.challenge_event(
        tx, challenge_id, "CHALLENGE_OUTCOME_PROPOSED", to="OPPONENT" if proposed_by == proposer_id else "PROPOSER",
        params={"outcome": outcome},
    )  # fmt: skip


def disputed(tx: Tx, challenge_id: UUID, *, decider_id: UUID | None) -> None:
    """H12: both parties; an accepted arbiter is invited to decide, without an arbiter the parties are told that a joint
    decider has to be named (H13)."""
    inbox.challenge_event(
        tx,
        challenge_id,
        "CHALLENGE_DISPUTED",
        to="BOTH",
        params={"needs_nomination": True} if decider_id is None else None,
    )
    if decider_id is not None:
        inbox.challenge_decider_invited(tx, challenge_id, decider_id)


def decider_assigned(tx: Tx, challenge_id: UUID, nominee_id: UUID) -> None:
    """H13: the jointly named nominee is invited — after assignment only."""
    inbox.challenge_decider_invited(tx, challenge_id, nominee_id)


def arbiter_declined(tx: Tx, challenge_id: UUID) -> None:
    """D118: both parties are told that the arbiter declined and a joint decider has to be named (H13); no reason."""
    inbox.challenge_arbiter_declined(tx, challenge_id)


def settled(tx: Tx, challenge_id: UUID) -> None:
    """Every settlement or void path and the completed mutual cancel: both parties, each with their own amount."""
    s = tx.execute("SELECT id, outcome, void_cause FROM settlement WHERE challenge_id = %s", (challenge_id,)).fetchone()
    lines: dict[UUID, int] = {}
    if s is not None:
        lines = {
            UUID(str(r[0])): int(r[1])
            for r in tx.execute("SELECT user_id, amount FROM settlement_line WHERE settlement_id = %s", (s[0],))
        }
    base: dict[str, Any] = {} if s is None else {"outcome": str(s[1]), "void": s[2] is not None}
    row = tx.execute(
        "SELECT proposer_user_id, opponent_user_id FROM challenge WHERE id = %s", (challenge_id,)
    ).fetchone()
    if row is None:
        return
    for to, party in (("PROPOSER", UUID(str(row[0]))), ("OPPONENT", UUID(str(row[1])))):
        params = dict(base)
        if party in lines:
            params["own_amount"] = str(lines[party])
        inbox.challenge_event(tx, challenge_id, "CHALLENGE_SETTLED", to=to, params=params)
