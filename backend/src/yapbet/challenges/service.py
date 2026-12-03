"""Two-person challenges for the M1.3 slice (state machines §5, accounting §6; M1.3 contracts §3.2, §7.2, §8.1):
create with the lock of ``a`` (H1), quote and accept ``F`` with ``A = floor(a·F/c)`` and the release of ``a − A``
(H2), expiry (H5), closure (H7), either party's outcome proposal (H8), the other party's confirmation (H10) or
silence until ``window_ends_at`` (H11), and settlement (``ledger.settlement.settle_challenge`` →
``ledger.escrow.settle_escrow``).

Same transaction discipline as ``markets.service``: community ``FOR SHARE``, the challenge ``FOR UPDATE``, the
parties' membership rows ``FOR SHARE``, then :func:`advance`, then checks, ledger, log, receipt.

Deferred (contracts §3.2): arbiters, probabilities, decline, withdraw, mutual cancel, disagreement, deciders and
the H9 no-proposal void (``next_due_at`` is cleared at close until H9 arrives).
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid7

from yapbet_canonical import (
    build_record,
    challenge_settlement_input_commitment,
    parse_canonical_value,
    payload_hash,
    record_hash,
)

from yapbet.db.tx import LockLevel, Tx
from yapbet.errors import Forbidden, InsufficientBalance, InternalError, InvalidState, NotFound, SettlementFrozen
from yapbet.evidence import log, receipts
from yapbet.ledger import escrow
from yapbet.ledger.contracts import AccountKind
from yapbet.ledger.posting import find_account, lock_accounts
from yapbet.ledger.settlement import ChallengeTerms, challenge_payouts, refuse_if_frozen, settle_challenge
from yapbet.platform.errors import validation_failed
from yapbet.resolution import proposals
from yapbet.resolution.common import (
    Ctx,
    Executor,
    cmid,
    fmt,
    lock_community,
    lock_members,
    member_refs,
    policy,
    rational,
    user_for_member_id,
)
from yapbet.resolution.errors import (
    ChallengeExpired,
    DisputeWindowClosed,
    NotParticipant,
    OverStakeCap,
    PolicyDisallows,
    TermsChanged,
    TooSmall,
)
from yapbet.resolution.restrictions import CreationRestricted, creation_restricted

MAX_AHEAD = timedelta(days=365)
TERMINAL = ("SETTLED", "DECLINED", "WITHDRAWN", "EXPIRED", "CANCELLED_MUTUAL")


@dataclass(frozen=True, slots=True)
class Challenge:
    id: UUID
    community_id: UUID
    policy_version: int
    proposer_id: UUID
    opponent_id: UUID
    claim: str
    yes_means: str
    source: str
    proposer_side: str
    a: int
    c: int
    f: int | None
    a_matched: int | None
    terms_version: int
    status: str
    accept_deadline: datetime
    close_at: datetime
    accepted_at: datetime | None
    ended_at: datetime | None
    last_event_at: datetime
    next_due_at: datetime | None
    created_at: datetime

    def terms(self) -> ChallengeTerms:
        assert self.f is not None and self.a_matched is not None
        return ChallengeTerms(
            self.id, self.community_id, self.proposer_id, self.opponent_id, self.proposer_side, self.a_matched, self.f
        )


def _challenge(r: tuple[Any, ...]) -> Challenge:
    return Challenge(
        UUID(str(r[0])),
        UUID(str(r[1])),
        int(r[2]),
        UUID(str(r[3])),
        UUID(str(r[4])),
        str(r[5]),
        str(r[6]),
        str(r[7]),
        str(r[8]),
        int(r[9]),
        int(r[10]),
        None if r[11] is None else int(r[11]),
        None if r[12] is None else int(r[12]),
        int(r[13]),
        str(r[14]),
        r[15],
        r[16],
        r[17],
        r[18],
        r[19],
        r[20],
        r[21],
    )


def get(db: Executor, challenge_id: UUID) -> Challenge | None:
    row = db.execute(
        """SELECT id, community_id, policy_version, proposer_user_id, opponent_user_id, claim, yes_means,
                  source_text, proposer_side, a, c, f, a_matched, terms_version, status, accept_deadline, close_at,
                  accepted_at, ended_at, last_event_at, next_due_at, created_at
             FROM challenge WHERE id = %s""",
        (challenge_id,),
    ).fetchone()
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


def _lock(tx: Tx, challenge_id: UUID) -> Challenge:
    row = tx.lock(
        LockLevel.ITEM,
        """SELECT id, community_id, policy_version, proposer_user_id, opponent_user_id, claim, yes_means,
                  source_text, proposer_side, a, c, f, a_matched, terms_version, status, accept_deadline, close_at,
                  accepted_at, ended_at, last_event_at, next_due_at, created_at
             FROM challenge WHERE id = %s FOR UPDATE""",
        (challenge_id,),
        key=f"challenge:{challenge_id}",
    ).fetchone()
    if row is None:
        raise NotFound("No such resource.")
    return _challenge(row)


def _begin(tx: Tx, challenge_id: UUID, user_id: UUID) -> tuple[Challenge, set[UUID]]:
    ch = get(tx, challenge_id)
    if ch is None:
        raise NotFound("No such resource.")
    lock_community(tx, ch.community_id)
    ch = _lock(tx, challenge_id)
    active = lock_members(tx, ch.community_id, {user_id, ch.proposer_id, ch.opponent_id})
    if user_id not in active:
        raise NotFound("No such resource.")
    return ch, active


def _t(tx: Tx, ch: Challenge) -> datetime:
    now: datetime = tx.now()
    return max(now, ch.last_event_at)


def _append(  # noqa: PLR0917
    tx: Tx, ctx: Ctx, ch: Challenge, entry_type: str, source_id: UUID, payload: dict[str, Any]
) -> log.LogAppend:
    return log.append(
        tx, ctx.signer, community_id=ch.community_id, entry_type=entry_type, source_id=source_id, payload=payload
    )


def _entry(db: Executor, community_id: UUID, entry_type: str, source_id: UUID) -> tuple[int, str, dict[str, Any]]:
    row = db.execute(
        "SELECT idx, entry_hash, payload FROM log_entry WHERE community_id = %s AND entry_type = %s AND source_id = %s",
        (community_id, entry_type, source_id),
    ).fetchone()
    if row is None:
        raise InternalError(f"missing log entry {entry_type} for {source_id}")
    payload = parse_canonical_value(bytes(row[2]))
    assert isinstance(payload, dict)
    return int(row[0]), bytes(row[1]).hex(), payload


def _field_error(pointer: str, code: str, message: str) -> Exception:
    return validation_failed([{"pointer": pointer, "code": code, "message": message}])


def _receipt(  # noqa: PLR0917
    tx: Tx, ctx: Ctx, ch: Challenge, user_id: UUID, entry: log.LogAppend, t: datetime
) -> dict[str, Any]:
    """A ``CHALLENGE`` receipt for the party's action (``log_entry`` = ``head`` = the action's entry)."""
    receipt_id = uuid7()
    return receipts.issue(
        tx,
        ctx.signer,
        community_id=ch.community_id,
        user_id=user_id,
        source_id=ch.id,
        created_at=t,
        record={
            "community_id": str(ch.community_id),
            "receipt_id": str(receipt_id),
            "kind": "CHALLENGE",
            "item_type": "CHALLENGE",
            "item_id": str(ch.id),
            "recipient": cmid(ctx, ch.community_id, user_id),
            "issued_at": fmt(t),
            "leaf": None,
            "leaf_hash": None,
            "log_entry": entry.position,
            "head": entry.position,
            "party_probability": None,
        },
    )


# --- H1: create ------------------------------------------------------------------------------------------------------


def create(
    tx: Tx,
    ctx: Ctx,
    *,
    community_id: UUID,
    user_id: UUID,
    opponent_member_id: UUID,
    claim: str,
    yes_criteria: str,
    source: str,
    proposer_side: str,
    a: int,
    c: int,
    accept_deadline: datetime,
    close_at: datetime,
) -> Challenge:
    """H1: the challenge, its escrow, ``CHALLENGE_LOCK`` of ``a``, ``CHALLENGE_CREATED`` and the proposer's receipt."""
    community = lock_community(tx, community_id, open_required=True)
    now: datetime = tx.now()
    if creation_restricted(tx, user_id, now):  # SEC-MA1 covers challenges too (M1.6 integration CR-A10)
        raise CreationRestricted("Challenge creation is paused for your account after rejected submissions.")
    opponent = user_for_member_id(tx, ctx.k_member, community_id, opponent_member_id)
    if opponent is None:
        raise _field_error("/opponent_member_id", "NOT_A_MEMBER", "not an active member of this community")
    if opponent == user_id:
        raise _field_error("/opponent_member_id", "MUST_DIFFER", "you cannot challenge yourself")
    if accept_deadline <= now:
        raise _field_error("/accept_deadline", "TOO_EARLY", "accept_deadline must be in the future")
    if close_at < accept_deadline:
        raise _field_error("/close_at", "TOO_EARLY", "close_at must not be before accept_deadline")
    if close_at > now + MAX_AHEAD:
        raise _field_error("/close_at", "TOO_LATE", "close_at must be at most 365 days ahead")
    active = lock_members(tx, community_id, {user_id, opponent})
    if user_id not in active:
        raise NotFound("No such resource.")
    if opponent not in active:
        raise _field_error("/opponent_member_id", "NOT_A_MEMBER", "not an active member of this community")
    pol = policy(tx, community_id, community.policy_version)
    if not pol.challenges_enabled:
        raise PolicyDisallows("Challenges are disabled in this community.")
    if a > pol.stake_cap or c > pol.stake_cap:
        raise OverStakeCap("Stakes above the stake cap of this community.", params={"stake_cap": str(pol.stake_cap)})
    challenge_id = uuid7()
    terms_salt = secrets.token_bytes(32)  # stored (revision 0007) so the terms record can be re-presented
    tx.execute(
        """INSERT INTO challenge (id, community_id, policy_version, proposer_user_id, opponent_user_id, claim,
                                  yes_means, source_text, proposer_side, a, c, terms_version, status, accept_deadline,
                                  close_at, last_event_at, next_due_at, created_at, terms_salt)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 1, 'OPEN', %s, %s, %s, %s, %s, %s)""",
        (
            challenge_id,
            community_id,
            pol.version,
            user_id,
            opponent,
            claim,
            yes_criteria,
            source,
            proposer_side,
            a,
            c,
            accept_deadline,
            close_at,
            now,
            accept_deadline,
            now,
            terms_salt,
        ),
    )
    escrow.open_challenge_escrow(tx, challenge_id, community_id)
    member = find_account(tx, AccountKind.MEMBER, user_id)
    ch_escrow = find_account(tx, AccountKind.CHALLENGE_ESCROW, challenge_id)
    if member is None or ch_escrow is None:
        raise InternalError("member or challenge escrow account missing")
    locked = lock_accounts(tx, (member, ch_escrow))
    if locked[member].balance < a:
        raise InsufficientBalance(
            "The proposer stake exceeds your available balance.", params={"available": str(locked[member].balance)}
        )
    escrow.challenge_lock(tx, challenge_id=challenge_id, community_id=community_id, proposer_id=user_id, a=a)
    me, them = cmid(ctx, community_id, user_id), cmid(ctx, community_id, opponent)
    terms = build_record(
        "yapbet.challenge-terms/1",
        community_id=str(community_id),
        challenge_id=str(challenge_id),
        terms_version="1",
        proposer=me,
        opponent=them,
        arbiter=None,
        claim=claim,
        yes_means=yes_criteria,
        source=source,
        language=community.language,
        proposer_side=proposer_side,
        a=str(a),
        c=str(c),
        accept_deadline=fmt(accept_deadline),
        close_at=fmt(close_at),
        dispute_window_seconds=str(pol.dispute_window_s),
        policy_version=str(pol.version),
        created_at=fmt(now),
        salt=terms_salt.hex(),
    )
    ch = get(tx, challenge_id)
    assert ch is not None
    entry = _append(
        tx,
        ctx,
        ch,
        "CHALLENGE_CREATED",
        challenge_id,
        {
            "challenge_id": str(challenge_id),
            "terms_hash": record_hash(terms).hex(),
            "proposer": me,
            "opponent": them,
            "arbiter": None,
            "proposer_side": proposer_side,
            "a": str(a),
            "c": str(c),
            "accept_deadline": fmt(accept_deadline),
            "close_at": fmt(close_at),
        },
    )
    _receipt(tx, ctx, ch, user_id, entry, now)
    return ch


# --- H2: quote and accept --------------------------------------------------------------------------------------------


def matched(a: int, c: int, f: int) -> int:
    """``A = floor(a·F/c)`` with unbounded integers (accounting §6)."""
    return (a * f) // c


def quote(ch: Challenge, f: int) -> dict[str, Any]:
    """``ChallengeAcceptQuote`` for ``F`` (OC-3); ``INVALID_STATE`` unless ``OPEN``, ``TOO_SMALL`` if ``A < 1``."""
    if ch.status != "OPEN":
        raise InvalidState("The challenge is not open for acceptance.")
    if f > ch.c:
        raise _field_error("#query/amount", "OUT_OF_RANGE", "amount must be at most the asked stake")
    a_m = matched(ch.a, ch.c, f)
    if a_m < 1:
        raise TooSmall("The matched stake would be below 1 yip.")
    return {
        "amount": str(f),
        "matched_stake": str(a_m),
        "released_to_proposer": str(ch.a - a_m),
        "opponent_max_loss": str(f),
        "opponent_gross_payout": str(a_m + f),
        "opponent_net_gain": str(a_m),
        "terms": {"terms_version": ch.terms_version, "matched_stake": str(a_m)},
    }


def accept(
    tx: Tx, ctx: Ctx, *, challenge_id: UUID, user_id: UUID, f: int, terms_version: int, matched_stake: int
) -> Challenge:
    """H2 by the opponent: ``CHALLENGE_ACCEPT`` of ``F`` and ``CHALLENGE_RELEASE`` of ``a − A`` (one escrow call)."""
    ch, _ = _begin(tx, challenge_id, user_id)
    ch = advance(tx, ctx, ch, frozen=False)
    if user_id == ch.proposer_id:
        raise Forbidden("The proposer cannot accept their own challenge.")
    if user_id != ch.opponent_id:
        raise NotParticipant("Only the opponent can accept this challenge.")
    t = _t(tx, ch)
    if ch.status == "EXPIRED" or (ch.status == "OPEN" and t >= ch.accept_deadline):
        raise ChallengeExpired("The acceptance deadline has passed.")
    if ch.status != "OPEN":
        raise InvalidState("The challenge is not open for acceptance.")
    if f > ch.c:
        raise _field_error("/amount", "OUT_OF_RANGE", "amount must be at most the asked stake")
    a_m = matched(ch.a, ch.c, f)
    if a_m < 1:  # before TERMS_CHANGED: with A < 1 no echo can match, so the informative code comes first
        raise TooSmall("The matched stake would be below 1 yip.")
    current = {"terms_version": ch.terms_version, "matched_stake": str(a_m)}
    if terms_version != ch.terms_version or matched_stake != a_m:
        raise TermsChanged("The confirmed terms differ from the current ones.", params={"current_terms": current})
    opponent = find_account(tx, AccountKind.MEMBER, user_id)
    proposer = find_account(tx, AccountKind.MEMBER, ch.proposer_id)
    ch_escrow = find_account(tx, AccountKind.CHALLENGE_ESCROW, ch.id)
    if opponent is None or proposer is None or ch_escrow is None:
        raise InternalError("challenge accounts missing")
    locked = lock_accounts(tx, (opponent, proposer, ch_escrow))
    if locked[opponent].balance < f:
        raise InsufficientBalance(
            "The amount exceeds your available balance.", params={"available": str(locked[opponent].balance)}
        )
    tx.execute(
        """UPDATE challenge SET status = 'ACCEPTED', f = %s, a_matched = %s, accepted_at = %s, last_event_at = %s,
                                next_due_at = close_at WHERE id = %s""",
        (f, a_m, t, t, ch.id),
    )
    escrow.challenge_accept(
        tx,
        challenge_id=ch.id,
        community_id=ch.community_id,
        opponent_id=user_id,
        proposer_id=ch.proposer_id,
        f=f,
        release=ch.a - a_m,
    )
    entry = _append(
        tx,
        ctx,
        ch,
        "CHALLENGE_ACCEPTED",
        ch.id,
        {
            "challenge_id": str(ch.id),
            "accepted": str(f),
            "matched": str(a_m),
            "released": str(ch.a - a_m),
        },
    )
    _receipt(tx, ctx, ch, user_id, entry, t)
    return replace(ch, status="ACCEPTED", f=f, a_matched=a_m, accepted_at=t, last_event_at=t, next_due_at=ch.close_at)


# --- advance: H5 expiry, H7 close, H11 silence -----------------------------------------------------------------------


def advance(tx: Tx, ctx: Ctx, ch: Challenge, *, frozen: bool) -> Challenge:
    """Due time transitions after the challenge lock: ``OPEN → EXPIRED`` (H5, ``a`` released — continues during
    freezes), ``ACCEPTED → CLOSED`` (H7), ``PROPOSED → SETTLED`` at ``window_ends_at`` (H11, silence confirms). A
    settling step while ``settlement_frozen`` is active raises if ``frozen`` (the operation documents
    ``SETTLEMENT_FROZEN``), otherwise stops."""
    now: datetime = tx.now()
    if ch.status == "OPEN" and now >= ch.accept_deadline:
        t = max(now, ch.last_event_at)
        tx.execute(
            """UPDATE challenge SET status = 'EXPIRED', ended_at = %s, last_event_at = %s, next_due_at = NULL
                WHERE id = %s""",
            (t, t, ch.id),
        )
        escrow.challenge_release(
            tx, challenge_id=ch.id, community_id=ch.community_id, proposer_id=ch.proposer_id, amount=ch.a
        )
        _append(tx, ctx, ch, "CHALLENGE_EXPIRED", ch.id, {"challenge_id": str(ch.id), "released": str(ch.a)})
        return replace(ch, status="EXPIRED", ended_at=t, last_event_at=t, next_due_at=None)
    if ch.status == "ACCEPTED" and now >= ch.close_at:
        t = max(now, ch.last_event_at)
        tx.execute(
            "UPDATE challenge SET status = 'CLOSED', last_event_at = %s, next_due_at = NULL WHERE id = %s", (t, ch.id)
        )
        _append(tx, ctx, ch, "CHALLENGE_CLOSED", ch.id, {"challenge_id": str(ch.id)})
        ch = replace(ch, status="CLOSED", last_event_at=t, next_due_at=None)
    if ch.status == "PROPOSED":
        res = proposals.resolution_of(tx, challenge_id=ch.id)
        if res is None:
            raise InternalError(f"challenge {ch.id} is PROPOSED without a resolution")
        if now >= res.window_ends_at:
            try:
                refuse_if_frozen(tx)
            except SettlementFrozen:
                if frozen:
                    raise
                return ch
            ch = _settle(tx, ctx, ch, res, max(now, ch.last_event_at))
    return ch


def advance_by_id(tx: Tx, ctx: Ctx, challenge_id: UUID, *, frozen: bool) -> Challenge | None:
    """One ``advance`` in its own transaction (see ``markets.service.advance_by_id``)."""
    ch = get(tx, challenge_id)
    if ch is None or ch.status in TERMINAL:
        return ch
    lock_community(tx, ch.community_id)
    return advance(tx, ctx, _lock(tx, challenge_id), frozen=frozen)


def _settle(tx: Tx, ctx: Ctx, ch: Challenge, res: proposals.Resolution, t: datetime) -> Challenge:
    """H10/H11: settle with the proposed outcome (decided by the parties)."""
    terms = ch.terms()
    pay_p, pay_o = challenge_payouts(terms, res.outcome)
    payload = {
        "challenge_id": str(ch.id),
        "outcome": res.outcome,
        "decided_by": "PARTIES",
        "decision": None,
        "void_cause": None,
        "payout_proposer": str(pay_p),
        "payout_opponent": str(pay_o),
    }
    _, terms_hash_payload = _created_terms(tx, ch)
    _, proposal_hash, _ = _entry(tx, ch.community_id, "CHALLENGE_OUTCOME_PROPOSED", res.id)
    # Challenge settlement commitments (canonical formats §5.8a, M1.3 definition awaiting owner acceptance):
    # input = H("YAPBET/v1/challenge-settlement-input", terms_hash ‖ entry_hash of CHALLENGE_OUTCOME_PROPOSED),
    # output = payload_hash of the CHALLENGE_SETTLED entry.
    input_commitment = challenge_settlement_input_commitment(
        bytes.fromhex(terms_hash_payload), bytes.fromhex(proposal_hash)
    )
    settle_challenge(
        tx,
        terms,
        outcome=res.outcome,
        void_cause=None,
        resolution_id=res.id,
        dispute_id=None,
        input_commitment=input_commitment,
        output_commitment=payload_hash(payload),
        t=t,
    )
    tx.execute(
        """UPDATE challenge SET status = 'SETTLED', ended_at = %s, last_event_at = %s, next_due_at = NULL
            WHERE id = %s""",
        (t, t, ch.id),
    )
    _append(tx, ctx, ch, "CHALLENGE_SETTLED", ch.id, payload)
    return replace(ch, status="SETTLED", ended_at=t, last_event_at=t, next_due_at=None)


def _created_terms(db: Executor, ch: Challenge) -> tuple[int, str]:
    idx, _, payload = _entry(db, ch.community_id, "CHALLENGE_CREATED", ch.id)
    return idx, str(payload["terms_hash"])


# --- H8: propose, H10: confirm ---------------------------------------------------------------------------------------


def propose(
    tx: Tx, ctx: Ctx, *, challenge_id: UUID, user_id: UUID, outcome: str, evidence: list[proposals.EvidenceIn]
) -> Challenge:
    """H8 by either party after close: the resolution, its evidence and ``CHALLENGE_OUTCOME_PROPOSED``."""
    ch, _ = _begin(tx, challenge_id, user_id)
    ch = advance(tx, ctx, ch, frozen=False)
    if user_id not in (ch.proposer_id, ch.opponent_id):
        raise NotParticipant("Only a party can propose the outcome.")
    if ch.status != "CLOSED":
        raise InvalidState("The challenge is not closed or already has a proposal.")
    t = _t(tx, ch)
    pol = policy(tx, ch.community_id, ch.policy_version)
    window_ends_at = t + timedelta(seconds=pol.dispute_window_s)
    resolution_id = proposals.insert_resolution(
        tx,
        community_id=ch.community_id,
        proposer_id=user_id,
        outcome=outcome,
        t=t,
        window_ends_at=window_ends_at,
        challenge_id=ch.id,
    )
    me = cmid(ctx, ch.community_id, user_id)
    hashes = proposals.add_evidence(
        tx,
        evidence,
        community_id=ch.community_id,
        item_type="CHALLENGE",
        item_id=ch.id,
        user_id=user_id,
        added_by=me,
        t=t,
        resolution_id=resolution_id,
    )
    tx.execute(
        "UPDATE challenge SET status = 'PROPOSED', last_event_at = %s, next_due_at = %s WHERE id = %s",
        (t, window_ends_at, ch.id),
    )
    _append(
        tx,
        ctx,
        ch,
        "CHALLENGE_OUTCOME_PROPOSED",
        resolution_id,
        {
            "challenge_id": str(ch.id),
            "proposer": me,
            "outcome": outcome,
            "event_time": None,
            "evidence_hashes": hashes,
            "window_ends_at": fmt(window_ends_at),
        },
    )
    return replace(ch, status="PROPOSED", last_event_at=t, next_due_at=window_ends_at)


def confirm(tx: Tx, ctx: Ctx, *, challenge_id: UUID, user_id: UUID) -> Challenge:
    """H10 by the other party, ``t < window_ends_at``: settle with the proposed outcome."""
    ch, _ = _begin(tx, challenge_id, user_id)
    res_before = proposals.resolution_of(tx, challenge_id=ch.id)
    ch = advance(tx, ctx, ch, frozen=True)
    if user_id not in (ch.proposer_id, ch.opponent_id):
        raise NotParticipant("Only a party can confirm the outcome.")
    res = proposals.resolution_of(tx, challenge_id=ch.id)
    if res is not None and res.proposer_id == user_id:
        raise Forbidden("The party who proposed the outcome cannot confirm it.")
    if ch.status == "SETTLED" and res_before is not None:
        raise DisputeWindowClosed("The confirmation window has closed; the proposal settled.")
    if ch.status != "PROPOSED" or res is None:
        raise InvalidState("The challenge has no proposal to confirm.")
    t = _t(tx, ch)
    if t >= res.window_ends_at:
        raise DisputeWindowClosed("The confirmation window has closed.")
    return _settle(tx, ctx, ch, res, t)


# --- views -----------------------------------------------------------------------------------------------------------


def _summary(row: tuple[Any, ...]) -> dict[str, Any]:
    return {
        "kind": row[1],
        "reason": row[2],
        "outcome": row[3],
        "void_cause": row[4],
        "scored": bool(row[5]),
        "event_time": None,
        "settled_at": fmt(row[6]),
    }


def _settlement_row(db: Executor, ch: Challenge) -> tuple[Any, ...] | None:
    return db.execute(
        """SELECT id, settlement_kind, settlement_reason, outcome, void_cause, scored, t
             FROM settlement WHERE challenge_id = %s""",
        (ch.id,),
    ).fetchone()


def view(db: Executor, ctx: Ctx, ch: Challenge, me: UUID) -> dict[str, Any]:
    """``Challenge`` (OpenAPI) as seen by ``me`` (both names are visible to the community, REQ-H6)."""
    refs = member_refs(db, ctx.k_member, ch.community_id, {ch.proposer_id, ch.opponent_id}, me)
    res = proposals.resolution_of(db, challenge_id=ch.id)
    settlement = _settlement_row(db, ch)
    out: dict[str, Any] = {
        "challenge_id": str(ch.id),
        "community_id": str(ch.community_id),
        "status": ch.status,
        "claim": ch.claim,
        "yes_criteria": ch.yes_means,
        "source": ch.source,
        "proposer": refs[ch.proposer_id],
        "opponent": refs[ch.opponent_id],
        "arbiter": None,
        "proposer_side": ch.proposer_side,
        "proposer_stake": str(ch.a),
        "asked_stake": str(ch.c),
        "implied_probability": rational(ch.a, ch.a + ch.c),
        "terms_version": ch.terms_version,
        "created_at": fmt(ch.created_at),
        "accept_deadline": fmt(ch.accept_deadline),
        "close_at": fmt(ch.close_at),
        "cancel_consents": [],
        "proposal": None,
        "dispute": None,
        "settlement_summary": None if settlement is None else _summary(settlement),
        "actions": [],
    }
    if ch.f is not None and ch.a_matched is not None:
        out.update(
            accepted_amount=str(ch.f), matched_stake=str(ch.a_matched), released_to_proposer=str(ch.a - ch.a_matched)
        )
    if ch.accepted_at is not None:
        out["accepted_at"] = fmt(ch.accepted_at)
    if ch.ended_at is not None:
        out["ended_at"] = fmt(ch.ended_at)
    if res is not None:
        rows = proposals.evidence_rows(db, resolution_id=res.id)
        refs |= member_refs(db, ctx.k_member, ch.community_id, {r["user_id"] for r in rows}, me)
        _, _, payload = _entry(db, ch.community_id, "CHALLENGE_OUTCOME_PROPOSED", res.id)
        response = "PENDING"
        if settlement is not None:
            response = "CONFIRMED" if settlement[6] < res.window_ends_at else "CONFIRMED_BY_SILENCE"
        out["proposal"] = {
            "proposed_by": refs[res.proposer_id],
            "proposed_at": fmt(res.t),
            "outcome": res.outcome,
            "evidence": proposals.evidence_view(rows, refs, "CHALLENGE_PROPOSAL", list(payload["evidence_hashes"])),
            "window_ends_at": fmt(res.window_ends_at),
            "response": response,
        }
    actions: list[str] = []
    if ch.status == "OPEN" and me == ch.opponent_id:
        actions.append("ACCEPT")
    if ch.status == "CLOSED" and me in (ch.proposer_id, ch.opponent_id):
        actions.append("PROPOSE_OUTCOME")
    if ch.status == "PROPOSED" and res is not None and me in (ch.proposer_id, ch.opponent_id) and me != res.proposer_id:
        actions.append("CONFIRM")
    out["actions"] = actions
    return out


def settlement_view(db: Executor, ctx: Ctx, ch: Challenge, me: UUID) -> dict[str, Any]:
    """``ChallengeSettlementResult``: ``NOT_SETTLED`` or the settlement with both lines."""
    row = _settlement_row(db, ch)
    if row is None:
        return {"state": "NOT_SETTLED", "item_status": ch.status}
    lines = db.execute(
        "SELECT user_id, side, stake_total, amount FROM settlement_line WHERE settlement_id = %s", (row[0],)
    ).fetchall()
    order = {ch.proposer_id: 0, ch.opponent_id: 1}
    lines = sorted(lines, key=lambda r: order.get(UUID(str(r[0])), 2))
    refs = member_refs(db, ctx.k_member, ch.community_id, {ch.proposer_id, ch.opponent_id}, me)
    idx, _, _ = _entry(db, ch.community_id, "CHALLENGE_SETTLED", ch.id)

    def outcome(amount: int) -> str:
        if row[1] != "WINNER":
            return "REFUNDED"
        return "WON" if amount > 0 else "LOST"

    return {
        "state": "SETTLED",
        "summary": _summary(row),
        "lines": [
            {
                "member": refs[UUID(str(r[0]))],
                "side": r[1],
                "staked": str(r[2]),
                "payout": str(r[3]),
                "late_refund": "0",
                "net": str(int(r[3]) - int(r[2])),
                "outcome": outcome(int(r[3])),
                "scored": False,
            }
            for r in lines
        ],
        "log_index": idx,
    }
