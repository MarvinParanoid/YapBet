"""The challenge core (M1.7 integration contracts §2, §4, §5) — **frozen after S0, owned by the integrator**: the
challenge row, its reads and the locks in the documented order, the time transitions of :func:`advance` and the one
settlement function every settling path uses.

Every state change is one transaction that takes the locks in the order of state machines §8.1 — community
``FOR SHARE``, the challenge row ``FOR NO KEY UPDATE``, the parties' (and the arbiter's) membership rows, the ledger
accounts (one call), the community-log head — then calls :func:`advance` before validating anything. Membership
rows are locked before ``advance`` so that a transition applied by ``advance`` (which may lock ledger accounts and
the log head) never forces a lock out of order.

**Time transitions** (contracts §3; ``now`` is ``yb_now()`` read after the challenge lock; a transition applies
when ``now ≥ deadline``, the action it ends is accepted only while ``t < deadline``):

=======  ==============================  =================================================  ===============
H5       ``OPEN``                        ``accept_deadline``                                 ``EXPIRED``
H7       ``ACCEPTED``                    ``close_at``                                        ``CLOSED``
H9       ``CLOSED``                      ``close_at + 14 d`` (no proposal)                   ``SETTLED`` (void)
H11      ``PROPOSED``                    ``window_ends_at`` (silence confirms)               ``SETTLED``
H15      ``DISPUTED``                    ``agreement_deadline`` or ``decider_deadline``      ``SETTLED`` (void)
=======  ==============================  =================================================  ===============

:func:`advance` loops until no further transition is due, so a long worker outage replays ``ACCEPTED → CLOSED → H9``
in one pass. Times written are the moment of application (``t = max(now, last_event_at)``, TIME-2), never the due
time; the deadlines themselves are fixed facts (TIME-4). A settling step (H9, H11, H15) while ``settlement_frozen`` is
active stops (``Frozen.SKIP``) or refuses (``Frozen.RAISE``); the challenge then stays due (``next_due_at`` in the
past) and settles unchanged after the lift. Releasing steps (H5) and closing (H7) continue during freezes.

``next_due_at`` is always set for a non-terminal challenge (DDL ``challenge_next_due_check``, revision 0010): ``OPEN``
→ ``accept_deadline``; ``ACCEPTED`` → ``close_at``; ``CLOSED`` → ``close_at + 14 d``; ``PROPOSED`` →
``window_ends_at``; ``DISPUTED`` → ``decider_deadline`` or ``agreement_deadline``; terminal → ``NULL``.

Money moves only through ``ledger.escrow`` and ``ledger.settlement`` (:func:`settle` →
``settle_challenge`` → ``settle_escrow``); log entries are appended with ``evidence.log.append``.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any
from uuid import UUID

from yapbet_canonical import challenge_settlement_input_commitment, parse_canonical_value, payload_hash

from yapbet import failpoints
from yapbet.challenges import notify, receipts
from yapbet.db.tx import LockLevel, Tx
from yapbet.errors import InternalError, InvalidState, NotFound, SettlementFrozen
from yapbet.evidence import log
from yapbet.ledger import escrow
from yapbet.ledger.contracts import AccountKind
from yapbet.ledger.posting import find_account, lock_accounts
from yapbet.ledger.settlement import (
    ChallengeTerms,
    challenge_payouts,
    refuse_if_frozen,
    settle_challenge,
    void_open_challenge,
)
from yapbet.resolution import proposals
from yapbet.resolution.common import Ctx, Executor, lock_community, lock_members

MIN_ACCEPT_WINDOW = timedelta(minutes=15)  # D98: accept_deadline ≥ now + 15 min at creation (stream A)
MAX_AHEAD = timedelta(days=365)
NO_PROPOSAL_WINDOW = timedelta(days=14)  # H9: after close_at (D22, state machines §5.2)
NO_AGREEMENT_WINDOW = timedelta(hours=48)  # H12 without an arbiter: agreement_deadline = t + 48 h
DECISION_WINDOW = timedelta(hours=72)  # H12 with an arbiter, H13: decider_deadline = t + 72 h
TERMINAL = ("SETTLED", "DECLINED", "WITHDRAWN", "EXPIRED", "CANCELLED_MUTUAL")
FUNDED_STATES = ("ACCEPTED", "CLOSED", "PROPOSED", "DISPUTED")  # escrow holds A + F (OPEN holds a)

COLUMNS = """id, community_id, policy_version, proposer_user_id, opponent_user_id, arbiter_user_id, arbiter_accepted,
             claim, yes_means, source_text, proposer_side, a, c, f, a_matched, terms_version, proposer_probability,
             opponent_probability, status, accept_deadline, close_at, accepted_at, ended_at, last_event_at,
             next_due_at, created_at, screening_version"""


class Frozen(StrEnum):
    """What :func:`advance` does at a settling step while ``settlement_frozen`` is active."""

    RAISE = "RAISE"  # the operation documents SETTLEMENT_FROZEN: refuse (503), nothing committed
    SKIP = "SKIP"  # every other request and the worker: stop before settling, continue on the unsettled item


@dataclass(frozen=True, slots=True)
class Challenge:
    id: UUID
    community_id: UUID
    policy_version: int
    proposer_id: UUID
    opponent_id: UUID
    arbiter_id: UUID | None
    arbiter_accepted: bool | None
    claim: str
    yes_means: str
    source: str
    proposer_side: str
    a: int
    c: int
    f: int | None
    a_matched: int | None
    terms_version: int
    proposer_probability: int | None  # private (D94): never leaves the owning party's own views and receipt
    opponent_probability: int | None
    status: str
    accept_deadline: datetime
    close_at: datetime
    accepted_at: datetime | None
    ended_at: datetime | None
    last_event_at: datetime
    next_due_at: datetime | None
    created_at: datetime
    screening_version: str | None  # revision 0010; NULL for challenges created before it

    def terms(self) -> ChallengeTerms:
        assert self.f is not None and self.a_matched is not None
        return ChallengeTerms(
            self.id, self.community_id, self.proposer_id, self.opponent_id, self.proposer_side, self.a_matched, self.f
        )

    @property
    def no_proposal_deadline(self) -> datetime:
        """H9: ``close_at + 14 d`` — from the scheduled close, not from the moment ``advance`` applied H7."""
        return self.close_at + NO_PROPOSAL_WINDOW

    @property
    def terminal(self) -> bool:
        return self.status in TERMINAL


def _opt_uuid(v: Any) -> UUID | None:
    return None if v is None else UUID(str(v))


def _challenge(r: tuple[Any, ...]) -> Challenge:
    return Challenge(
        UUID(str(r[0])),
        UUID(str(r[1])),
        int(r[2]),
        UUID(str(r[3])),
        UUID(str(r[4])),
        _opt_uuid(r[5]),
        None if r[6] is None else bool(r[6]),
        str(r[7]),
        str(r[8]),
        str(r[9]),
        str(r[10]),
        int(r[11]),
        int(r[12]),
        None if r[13] is None else int(r[13]),
        None if r[14] is None else int(r[14]),
        int(r[15]),
        None if r[16] is None else int(r[16]),
        None if r[17] is None else int(r[17]),
        str(r[18]),
        r[19],
        r[20],
        r[21],
        r[22],
        r[23],
        r[24],
        r[25],
        None if r[26] is None else str(r[26]),
    )


def get(db: Executor, challenge_id: UUID) -> Challenge | None:
    row = db.execute(f"SELECT {COLUMNS} FROM challenge WHERE id = %s", (challenge_id,)).fetchone()
    return None if row is None else _challenge(row)


def visible(db: Executor, challenge_id: UUID, user_id: UUID) -> Challenge:
    """Challenges are visible to the whole community (REQ-H6); others get ``NOT_FOUND``."""
    ch = get(db, challenge_id)
    if ch is None:
        raise NotFound("No such resource.")
    row = db.execute(
        "SELECT 1 FROM membership WHERE community_id = %s AND user_id = %s AND status = 'ACTIVE'",
        (ch.community_id, user_id),
    ).fetchone()
    if row is None:
        raise NotFound("No such resource.")
    return ch


def lock_challenge(tx: Tx, challenge_id: UUID) -> Challenge:
    """Lock order step 2: the challenge row ``FOR NO KEY UPDATE`` (``NotFound`` for an unknown id).

    ``NO KEY UPDATE`` as for markets (M1.6 CR-C1): it conflicts with itself and with every ``UPDATE challenge`` — all
    writers still serialise on the row — but not with the ``FOR KEY SHARE`` of the foreign-key checks of
    ``resolution``, ``dispute``, ``settlement`` and ``challenge_cancel_consent`` inserts. The key columns never change
    (``challenge_immutable``)."""
    row = tx.lock(
        LockLevel.ITEM,
        f"SELECT {COLUMNS} FROM challenge WHERE id = %s FOR NO KEY UPDATE",
        (challenge_id,),
        key=f"challenge:{challenge_id}",
    ).fetchone()
    if row is None:
        raise NotFound("No such resource.")
    return _challenge(row)


def begin(tx: Tx, challenge_id: UUID, user_id: UUID) -> tuple[Challenge, set[UUID]]:
    """Lock order steps 1–3 for an existing challenge: community ``FOR SHARE``, the challenge ``FOR NO KEY UPDATE`` and
    the membership rows of the caller, both parties and the arbiter (``FOR SHARE``, ascending, one acquisition).
    Returns the challenge and the active members among them; ``NOT_FOUND`` unless the caller is active."""
    ch = get(tx, challenge_id)
    if ch is None:
        raise NotFound("No such resource.")
    lock_community(tx, ch.community_id)
    ch = lock_challenge(tx, challenge_id)
    wanted = {user_id, ch.proposer_id, ch.opponent_id} | ({ch.arbiter_id} if ch.arbiter_id else set())
    active = lock_members(tx, ch.community_id, wanted)
    if user_id not in active:
        raise NotFound("No such resource.")
    return ch, active


def action_time(tx: Tx, ch: Challenge) -> datetime:
    """TIME-2: the recorded time of an action on ``ch`` (after its lock)."""
    now: datetime = tx.now()
    return max(now, ch.last_event_at)


def append(tx: Tx, ctx: Ctx, ch: Challenge, entry_type: str, source_id: UUID, payload: dict[str, Any]) -> log.LogAppend:  # noqa: PLR0917
    return log.append(
        tx, ctx.signer, community_id=ch.community_id, entry_type=entry_type, source_id=source_id, payload=payload
    )


def entry(db: Executor, community_id: UUID, entry_type: str, source_id: UUID) -> tuple[int, str, dict[str, Any]]:
    """Index, ``entry_hash`` (hex) and payload of the log entry of ``(entry_type, source_id)``."""
    row = db.execute(
        "SELECT idx, entry_hash, payload FROM log_entry WHERE community_id = %s AND entry_type = %s AND source_id = %s",
        (community_id, entry_type, source_id),
    ).fetchone()
    if row is None:
        raise InternalError(f"missing log entry {entry_type} for {source_id}")
    payload = parse_canonical_value(bytes(row[2]))
    assert isinstance(payload, dict)
    return int(row[0]), bytes(row[1]).hex(), payload


def created_terms_hash(db: Executor, ch: Challenge) -> str:
    return str(entry(db, ch.community_id, "CHALLENGE_CREATED", ch.id)[2]["terms_hash"])


@dataclass(frozen=True, slots=True)
class Dispute:
    id: UUID
    resolution_id: UUID
    status: str
    opened_at: datetime
    decider_user_id: UUID | None
    decider_deadline: datetime | None
    agreement_deadline: datetime | None

    @property
    def deadline(self) -> datetime:
        """The one time exit of a ``DISPUTED`` challenge: ``decider_deadline`` if a decider is assigned (the arbiter at
        H12, a nominee at H13), else ``agreement_deadline``."""
        d = self.decider_deadline if self.decider_user_id is not None else self.agreement_deadline
        if d is None:
            raise InternalError(f"dispute {self.id} has no deadline")
        return d


def is_nominee(ch: Challenge, d: Dispute) -> bool:
    """``True`` if the dispute's decider is the member both parties nominated (H13), ``False`` for the arbiter named at
    creation and accepted at H2 (H12) or when no decider is assigned (M1.8, D115)."""
    if d.decider_user_id is None:
        return False
    return not (ch.arbiter_accepted and d.decider_user_id == ch.arbiter_id)


def arbiter_declined(ch: Challenge, d: Dispute) -> bool:
    """``True`` if the arbiter named at creation and accepted at H2 declined (D118). A dispute with an accepted arbiter
    starts with the arbiter as decider (H12); ``decider_user_id`` is ``NULL`` or a jointly selected nominee only after a
    refusal (the arbiter is not eligible as nominee), so no column records it — the audit log does."""
    return bool(ch.arbiter_accepted and ch.arbiter_id is not None and d.decider_user_id != ch.arbiter_id)


def deciding_entry_of_dispute(ch: Challenge, d: Dispute) -> tuple[str, UUID]:
    """The deciding entry of a decision or an H15 void of a disputed challenge (canonical formats §5.8a): the
    ``CHALLENGE_DECIDER_ASSIGNED`` entry after a joint nomination (H13), else the ``CHALLENGE_DISPUTED`` entry."""
    if is_nominee(ch, d):
        return "CHALLENGE_DECIDER_ASSIGNED", d.id
    return "CHALLENGE_DISPUTED", d.id


def dispute_of(db: Executor, challenge_id: UUID) -> Dispute | None:
    row = db.execute(
        """SELECT id, resolution_id, status, opened_at, decider_user_id, decider_deadline, agreement_deadline
             FROM dispute WHERE challenge_id = %s""",
        (challenge_id,),
    ).fetchone()
    if row is None:
        return None
    return Dispute(UUID(str(row[0])), UUID(str(row[1])), str(row[2]), row[3], _opt_uuid(row[4]), row[5], row[6])


def next_due(
    ch: Challenge, *, window_ends_at: datetime | None = None, dispute: Dispute | None = None
) -> datetime | None:
    """The ``next_due_at`` of ``ch`` in its current status (contracts §3.2): the single place that knows which
    deadline each non-terminal state waits for."""
    match ch.status:
        case "OPEN":
            return ch.accept_deadline
        case "ACCEPTED":
            return ch.close_at
        case "CLOSED":
            return ch.no_proposal_deadline
        case "PROPOSED":
            if window_ends_at is None:
                raise InternalError(f"challenge {ch.id} is PROPOSED without a window")
            return window_ends_at
        case "DISPUTED":
            if dispute is None:
                raise InternalError(f"challenge {ch.id} is DISPUTED without a dispute")
            return dispute.deadline
        case _:
            return None


# --- advance ----------------------------------------------------------------------------------------------------------


def advance(tx: Tx, ctx: Ctx, ch: Challenge, *, frozen: Frozen) -> Challenge:
    """Apply every time transition that became due (state machines §1.2) in order, until none is left: H5 expiry, H7
    close, H9 no-proposal void, H11 silence settlement and H15 arbitration timeouts. Call after the challenge lock;
    runs before any party action is validated (contracts §4.1)."""
    while True:
        step = _step(tx, ctx, ch, frozen=frozen)
        if step is None or step is ch:
            return ch
        ch = step


def _step(tx: Tx, ctx: Ctx, ch: Challenge, *, frozen: Frozen) -> Challenge | None:  # noqa: PLR0911
    """One due transition, or ``None`` if nothing is due; the unchanged ``ch`` if a due settling step is frozen."""
    if ch.terminal:
        return None
    now: datetime = tx.now()
    t = max(now, ch.last_event_at)
    closure = closure_entry(tx, ch.community_id) if community_closed(tx, ch.community_id) else None
    if closure is not None:
        # CC (D110, D117): wins over every other due transition; closure never locks items, the cascade is this
        # branch. The deciding entry is the closure entry (a staff closure's MODERATION_ACTION, or COMMUNITY_CLOSED)
        return _settling(tx, frozen, ch) or void_active(
            tx, ctx, ch, void_cause="COMMUNITY_CLOSED", deciding=closure, t=t
        )
    if ch.status == "OPEN" and now >= ch.accept_deadline:
        return _expire(tx, ctx, ch, t)
    if ch.status == "ACCEPTED" and now >= ch.close_at:
        return _close(tx, ctx, ch, t)
    if ch.status == "CLOSED" and now >= ch.no_proposal_deadline:
        return _settling(tx, frozen, ch) or _void_no_proposal(tx, ctx, ch, t)
    if ch.status == "PROPOSED":
        res = proposals.resolution_of(tx, challenge_id=ch.id)
        if res is None:
            raise InternalError(f"challenge {ch.id} is PROPOSED without a resolution")
        if now >= res.window_ends_at:
            return _settling(tx, frozen, ch) or settle_proposal(tx, ctx, ch, res, t)
    if ch.status == "DISPUTED":
        d = dispute_of(tx, ch.id)
        if d is None:
            raise InternalError(f"challenge {ch.id} is DISPUTED without a dispute")
        if now >= d.deadline:
            return _settling(tx, frozen, ch) or _void_no_agreement(tx, ctx, ch, d, t)
    return None


def _settling(tx: Tx, frozen: Frozen, ch: Challenge) -> Challenge | None:
    """``ch`` itself if the due settling step must wait (``SKIP``), ``None`` if it may run; ``RAISE`` raises."""
    return ch if _frozen_stop(tx, frozen) else None


def _void_no_proposal(tx: Tx, ctx: Ctx, ch: Challenge, t: datetime) -> Challenge:
    """H9: no proposal by ``close_at + 14 d`` (deciding entry ``CHALLENGE_CLOSED``)."""
    return settle_void(
        tx,
        ctx,
        ch,
        void_cause="RESOLVER_UNAVAILABLE",
        deciding=("CHALLENGE_CLOSED", ch.id),
        resolution_id=None,
        dispute_id=None,
        t=t,
    )


def _void_no_agreement(tx: Tx, ctx: Ctx, ch: Challenge, d: Dispute, t: datetime) -> Challenge:
    """H15: no decider by ``agreement_deadline`` or no decision by ``decider_deadline`` (deciding entry
    ``CHALLENGE_DISPUTED``, or ``CHALLENGE_DECIDER_ASSIGNED`` when a nominee was assigned and stayed silent)."""
    return settle_void(
        tx,
        ctx,
        ch,
        void_cause="CHALLENGE_NO_AGREEMENT",
        deciding=deciding_entry_of_dispute(ch, d),
        resolution_id=d.resolution_id,
        dispute_id=d.id,
        t=t,
        dispute=d,
    )


def community_closed(db: Executor, community_id: UUID) -> bool:
    """CC: the community is closed (``community.closed_at``; read under the community lock the callers hold)."""
    row = db.execute("SELECT closed_at IS NOT NULL FROM community WHERE id = %s", (community_id,)).fetchone()
    return bool(row is not None and row[0])


def closure_entry(db: Executor, community_id: UUID) -> tuple[str, UUID] | None:
    """The ``(entry type, source id)`` of the closure entry of a community, the deciding entry of a closure void (D108
    as amended by D117): the ``MODERATION_ACTION`` entry with ``target_type COMMUNITY`` of a staff closure, or the
    ``COMMUNITY_CLOSED`` entry of an owner closure; both use the community id as source id (the log is unique per
    community, type and source, so a second closure entry cannot exist). A closed community without either (not
    produced by any operation: the closing transaction appends the entry with ``closed_at``) leaves its challenges to
    their ordinary time exits."""
    row = db.execute(
        """SELECT entry_type FROM log_entry
            WHERE community_id = %s AND source_id = %s AND entry_type IN ('COMMUNITY_CLOSED', 'MODERATION_ACTION')""",
        (community_id, community_id),
    ).fetchone()
    return None if row is None else (str(row[0]), community_id)


def _frozen_stop(tx: Tx, frozen: Frozen) -> bool:
    """``True`` if the settling step must wait (``SKIP``); raises ``SETTLEMENT_FROZEN`` for ``RAISE``."""
    try:
        refuse_if_frozen(tx)
    except SettlementFrozen:
        if frozen is Frozen.RAISE:
            raise
        return True
    return False


def _expire(tx: Tx, ctx: Ctx, ch: Challenge, t: datetime) -> Challenge:
    """H5: ``a`` released (``CHALLENGE_RELEASE``, continues during freezes)."""
    tx.execute(
        "UPDATE challenge SET status = 'EXPIRED', ended_at = %s, last_event_at = %s, next_due_at = NULL WHERE id = %s",
        (t, t, ch.id),
    )
    escrow.challenge_release(
        tx, challenge_id=ch.id, community_id=ch.community_id, proposer_id=ch.proposer_id, amount=ch.a
    )
    failpoints.hit("challenge.expire.after_release")  # crash test (T-CRASH): the release without the log entry
    logged = append(tx, ctx, ch, "CHALLENGE_EXPIRED", ch.id, {"challenge_id": str(ch.id), "released": str(ch.a)})
    receipts.issue_expired(tx, ctx, ch, logged, t)  # O1: the proposer's release receipt (same transaction)
    notify.expired(tx, ch.id)
    return replace(ch, status="EXPIRED", ended_at=t, last_event_at=t, next_due_at=None)


def settled_position(db: Executor, ch: Challenge) -> dict[str, str]:
    """``{index, entry_hash}`` of the ``CHALLENGE_SETTLED`` entry (position of a settling action's receipts)."""
    index, entry_hash, _ = entry(db, ch.community_id, "CHALLENGE_SETTLED", ch.id)
    return {"index": str(index), "entry_hash": entry_hash}


def lock_settlement_accounts(tx: Tx, ch: Challenge) -> None:
    """The escrow and both parties' accounts in one ``lock_accounts`` call (lock order step 4); ``settle_escrow`` later
    re-reads a subset without a new acquisition. Taken *before* the log head whenever a settlement may follow a
    transition that appends to the log in the same transaction (H7 followed by H9)."""
    accounts = [
        find_account(tx, AccountKind.MEMBER, ch.proposer_id),
        find_account(tx, AccountKind.MEMBER, ch.opponent_id),
        find_account(tx, AccountKind.CHALLENGE_ESCROW, ch.id),
    ]
    if any(a is None for a in accounts):
        raise InternalError(f"challenge {ch.id}: settlement accounts missing")
    lock_accounts(tx, [a for a in accounts if a is not None])


def _close(tx: Tx, ctx: Ctx, ch: Challenge, t: datetime) -> Challenge:
    """H7: ``CLOSED``; pending cancel consents lapse (they stay recorded but are ignored in any state but
    ``ACCEPTED``). ``next_due_at = close_at + 14 d`` — the H9 deadline (D89: never ``NULL``). If H9 is already due
    (a long worker outage) the accounts are locked first, so the settlement that follows in the same pass never takes
    them after the log head (lock order, contracts §5.1)."""
    if t >= ch.no_proposal_deadline:
        lock_settlement_accounts(tx, ch)
    closed = replace(ch, status="CLOSED", last_event_at=t)
    due = next_due(closed)
    tx.execute(
        "UPDATE challenge SET status = 'CLOSED', last_event_at = %s, next_due_at = %s WHERE id = %s", (t, due, ch.id)
    )
    append(tx, ctx, ch, "CHALLENGE_CLOSED", ch.id, {"challenge_id": str(ch.id)})
    return replace(closed, next_due_at=due)


# --- settlement -------------------------------------------------------------------------------------------------------


def settle(
    tx: Tx,
    ctx: Ctx,
    ch: Challenge,
    *,
    outcome: str,
    decided_by: str,
    decision: str | None,
    void_cause: str | None,
    deciding: tuple[str, UUID],
    resolution_id: UUID | None,
    dispute_id: UUID | None,
    t: datetime,
) -> Challenge:
    """The one settlement of every settling path (H9, H10, H11, H14, H15): payouts by
    ``ledger.settlement.challenge_payouts``, commitments per canonical formats §5.8a (``deciding`` = the
    ``(entry type, source id)`` of the deciding entry), one ``settlement`` row and ``SETTLEMENT``/``REFUND`` posting,
    status ``SETTLED`` and ``CHALLENGE_SETTLED``. Idempotent below the ledger (``settle_challenge`` returns the existing
    row), refused while ``settlement_frozen``."""
    terms = ch.terms()
    pay_p, pay_o = challenge_payouts(terms, outcome)
    payload = {
        "challenge_id": str(ch.id),
        "outcome": outcome,
        "decided_by": decided_by,
        "decision": decision,
        "void_cause": void_cause,
        "payout_proposer": str(pay_p),
        "payout_opponent": str(pay_o),
    }
    _, deciding_hash, _ = entry(tx, ch.community_id, deciding[0], deciding[1])
    input_commitment = challenge_settlement_input_commitment(
        bytes.fromhex(created_terms_hash(tx, ch)), bytes.fromhex(deciding_hash)
    )
    settle_challenge(
        tx,
        terms,
        outcome=outcome,
        void_cause=void_cause,
        resolution_id=resolution_id,
        dispute_id=dispute_id,
        input_commitment=input_commitment,
        output_commitment=payload_hash(payload),
        t=t,
    )
    failpoints.hit("challenge.settle.after_settlement")  # crash test: posting and settlement row, no status/log entry
    tx.execute(
        "UPDATE challenge SET status = 'SETTLED', ended_at = %s, last_event_at = %s, next_due_at = NULL WHERE id = %s",
        (t, t, ch.id),
    )
    logged = append(tx, ctx, ch, "CHALLENGE_SETTLED", ch.id, payload)
    receipts.issue_both_settled(tx, ctx, ch, logged, t)  # O1: both parties' payout or refund receipt
    notify.settled(tx, ch.id)
    return replace(ch, status="SETTLED", ended_at=t, last_event_at=t, next_due_at=None)


def settle_proposal(tx: Tx, ctx: Ctx, ch: Challenge, res: proposals.Resolution, t: datetime) -> Challenge:
    """H10/H11: settle with the proposed outcome, decided by the parties (deciding entry
    ``CHALLENGE_OUTCOME_PROPOSED``)."""
    return settle(
        tx,
        ctx,
        ch,
        outcome=res.outcome,
        decided_by="PARTIES",
        decision=None,
        void_cause=None,
        deciding=("CHALLENGE_OUTCOME_PROPOSED", res.id),
        resolution_id=res.id,
        dispute_id=None,
        t=t,
    )


def settle_void(
    tx: Tx,
    ctx: Ctx,
    ch: Challenge,
    *,
    void_cause: str,
    deciding: tuple[str, UUID],
    resolution_id: UUID | None,
    dispute_id: UUID | None,
    t: datetime,
    dispute: Dispute | None = None,
) -> Challenge:
    """H9 / H15: event void — outcome ``CANCELLED``, ``decided_by = NONE``, ``A`` to the proposer and ``F`` to the
    opponent. A dispute (H15) is closed ``DECIDED`` without a verdict row (DDL: "H15 voids have no decision row")."""
    settled = settle(
        tx,
        ctx,
        ch,
        outcome="CANCELLED",
        decided_by="NONE",
        decision=None,
        void_cause=void_cause,
        deciding=deciding,
        resolution_id=resolution_id,
        dispute_id=dispute_id,
        t=t,
    )
    if dispute is not None:
        tx.execute("UPDATE dispute SET status = 'DECIDED', decided_at = %s WHERE id = %s", (t, dispute.id))
    return settled


def settle_void_open(
    tx: Tx, ctx: Ctx, ch: Challenge, *, void_cause: str, deciding: tuple[str, UUID], t: datetime
) -> Challenge:
    """Moderation removal or closure of an ``OPEN`` challenge (contracts §3.9, vector ``CH-E12``): ``a`` goes back to
    the proposer through the one settlement engine (one ``REFUND`` posting, a ``settlement`` row
    ``EVENT_VOID``/``CANCELLED`` with the proposer's line only), status ``SETTLED``, ``CHALLENGE_SETTLED`` and both
    parties' receipts. The commitments have the shape of §5.8a with the deciding entry of the path
    (``MODERATION_ACTION`` or ``COMMUNITY_CLOSED``)."""
    if ch.status != "OPEN":
        raise InternalError(f"challenge {ch.id} is not OPEN")
    payload = {
        "challenge_id": str(ch.id),
        "outcome": "CANCELLED",
        "decided_by": "NONE",
        "decision": None,
        "void_cause": void_cause,
        "payout_proposer": str(ch.a),
        "payout_opponent": "0",
    }
    _, deciding_hash, _ = entry(tx, ch.community_id, deciding[0], deciding[1])
    input_commitment = challenge_settlement_input_commitment(
        bytes.fromhex(created_terms_hash(tx, ch)), bytes.fromhex(deciding_hash)
    )
    void_open_challenge(
        tx,
        challenge_id=ch.id,
        community_id=ch.community_id,
        proposer_id=ch.proposer_id,
        proposer_side=ch.proposer_side,
        amount=ch.a,
        void_cause=void_cause,
        input_commitment=input_commitment,
        output_commitment=payload_hash(payload),
        t=t,
    )
    failpoints.hit("challenge.settle.after_settlement")  # crash test: posting and settlement row, no status/log entry
    tx.execute(
        "UPDATE challenge SET status = 'SETTLED', ended_at = %s, last_event_at = %s, next_due_at = NULL WHERE id = %s",
        (t, t, ch.id),
    )
    logged = append(tx, ctx, ch, "CHALLENGE_SETTLED", ch.id, payload)
    receipts.issue_both_settled(tx, ctx, ch, logged, t)
    notify.settled(tx, ch.id)
    return replace(ch, status="SETTLED", ended_at=t, last_event_at=t, next_due_at=None)


def void_active(
    tx: Tx, ctx: Ctx, ch: Challenge, *, void_cause: str, deciding: tuple[str, UUID], t: datetime
) -> Challenge:
    """The void of any non-terminal challenge by moderation removal or community closure (D108, D115): the accounts
    are locked before the log head, then ``OPEN`` releases ``a`` (:func:`settle_void_open`) and every later state
    refunds ``A`` to the proposer and ``F`` to the opponent (:func:`settle_void`), closing a dispute without a verdict.
    **Never a winner**: the only outcome these paths can produce is ``CANCELLED`` (there is no outcome argument).
    ``deciding`` names the already-appended deciding entry; the caller refused or waited under
    ``settlement_frozen``."""
    if ch.terminal:
        raise InvalidState("The challenge has ended.")
    lock_settlement_accounts(tx, ch)
    if ch.status == "OPEN":
        return settle_void_open(tx, ctx, ch, void_cause=void_cause, deciding=deciding, t=t)
    res = proposals.resolution_of(tx, challenge_id=ch.id)
    d = dispute_of(tx, ch.id) if ch.status == "DISPUTED" else None
    return settle_void(
        tx,
        ctx,
        ch,
        void_cause=void_cause,
        deciding=deciding,
        resolution_id=None if res is None else res.id,
        dispute_id=None if d is None else d.id,
        t=t,
        dispute=d,
    )


def advance_by_id(tx: Tx, ctx: Ctx, challenge_id: UUID, *, frozen: Frozen) -> Challenge | None:
    """One ``advance`` in its own transaction (a request's time transitions commit even when the request is then
    refused: ``DISPUTE_WINDOW_CLOSED`` "settled by this very request", state machines §8.2)."""
    ch = get(tx, challenge_id)
    if ch is None or ch.terminal:
        return ch
    lock_community(tx, ch.community_id)
    return advance(tx, ctx, lock_challenge(tx, challenge_id), frozen=frozen)
