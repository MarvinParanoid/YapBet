"""The market decider chain after the named reviewer (M1.8 S0, D107; state machines §6.2) — **frozen after S0, owned by
the integrator**: the reviewer's timeout (M14a), the vote stage and its tally (M15) and the void without an eligible
decider (M16).

Chain (D107): the named reviewer decides within 72 h (``proposals.DECIDER_HOURS``); otherwise the eligible members vote
within 48 h; otherwise the market is void with exact refunds. There is no administrator-claim stage. A market without a
named reviewer (or whose reviewer is not eligible when the dispute opens) goes straight to the vote.

* **Electorate** (§6.1 *Voter*): an active member with no position and no forecast revision of any kind (reputation
  §2.5, PRV-ZF7: zero-stake forecasts included) in the market, who is not the resolver, the proposer, the subject or
  a dispute claimant. The named reviewer who failed to decide is not excluded (§6.1 does not exclude them). A vote
  opens only with **at least two** eligible members; otherwise the market is void ``NO_ELIGIBLE_REVIEWER`` (M16). The
  count is one statement-level snapshot and locks no membership row (the strict lock tracker allows one acquisition
  of the membership level per transaction, and the request path already holds its own); eligibility is checked again
  at cast time under the voter's own lock (stream A), so a concurrent leave can only reduce who may cast.
* **Vote window**: ``vote_ends_at = t_open + 48 h`` where ``t_open`` is the recorded application time of the opening
  (a late worker never shortens the voters' 48 h); logged in ``DISPUTE_DECIDER_ASSIGNED`` (step ``VOTE``, source id
  ``uuid5(dispute_id, "decider:VOTE")`` because the reviewer's assignment already uses the dispute id). The vote never
  closes early: no electorate snapshot is needed and the moment of closing reveals nothing.
* **Tally** (M15, at ``now ≥ vote_ends_at``, settling): the strict plurality of the recorded votes; a tie for first
  place or no votes → ``INVALID``. ``DISPUTE_DECIDED`` (``decided_by VOTE``, ``votes`` listed for Open markets and
  ``[]`` for names-hidden ones, ``tally``, ``votes_root`` = RFC 9162 root over the ``yapbet.vote/1`` records sorted by
  (``cast_at``, voter cmid); ``null`` without votes) and the settlement are one transaction; the verdict row carries no
  decider (decided by a vote). The decision is ``CONFIRM`` if the outcome equals the proposal, ``INVALID`` for
  ``INVALID``, else ``CHANGE``. The proposal's event time is kept only if the final outcome equals the proposed outcome.

Casting votes (V1, ``castDisputeVote``, the ``VOTE`` receipt) is stream A's; the rows are written with
:func:`yapbet.resolution.proposals.insert_vote`.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from uuid import UUID, uuid5

from yapbet_canonical import build_record, merkle_root, record_hash

from yapbet import failpoints
from yapbet.db.tx import Tx
from yapbet.markets import core, notify
from yapbet.markets.core import Frozen, Market
from yapbet.resolution import proposals
from yapbet.resolution.common import Ctx, Executor, cmid, fmt

VOTE_HOURS = 48
VOTE_WINDOW = timedelta(hours=VOTE_HOURS)
MIN_ELECTORATE = 2  # state machines §6.2 step 3: "if there are ≥ 2"


def vote_assigned_source(dispute_id: UUID) -> UUID:
    """Source id of the ``DISPUTE_DECIDER_ASSIGNED`` entry of step ``VOTE`` (unique per community, type and source)."""
    return uuid5(dispute_id, "decider:VOTE")


def electorate(db: Executor, m: Market, *, proposer: UUID, claimants: list[UUID]) -> list[UUID]:
    """The members eligible to vote now (§6.1), ascending by user id. Depends only on each member's own facts and public
    roles (PRV-E2); the caller shows no electorate size."""
    rows = db.execute(
        """SELECT mem.user_id FROM membership mem
            WHERE mem.community_id = %s AND mem.status = 'ACTIVE'
              AND mem.user_id <> ALL(%s) AND (%s::uuid IS NULL OR mem.user_id <> %s::uuid)
              AND NOT EXISTS (SELECT 1 FROM market_position p WHERE p.market_id = %s AND p.user_id = mem.user_id)
              AND NOT EXISTS (SELECT 1 FROM forecast_revision r WHERE r.market_id = %s AND r.user_id = mem.user_id)
              AND NOT EXISTS (SELECT 1 FROM market_exclusion x WHERE x.market_id = %s AND x.user_id = mem.user_id)
            ORDER BY mem.user_id""",
        (m.community_id, [m.resolver_id, proposer, *claimants], m.subject_id, m.subject_id, m.id, m.id, m.id),
    ).fetchall()
    return [UUID(str(r[0])) for r in rows]


def voter_eligible(db: Executor, m: Market, user_id: UUID, *, proposer: UUID, claimants: list[UUID]) -> bool:
    """Whether ``user_id`` may vote now: member of the electorate (stream A's ``castDisputeVote`` guard; it also checks
    the dispute is ``VOTING`` and ``t < vote_ends_at``)."""
    return user_id in electorate(db, m, proposer=proposer, claimants=claimants)


def open_vote(tx: Tx, ctx: Ctx, m: Market, dispute_id: UUID, *, t: datetime) -> Market:
    """Open the vote stage in the caller's transaction (M11 without a reviewer, or M14a): non-settling, so it continues
    while ``settlement_frozen`` is active. ``vote_ends_at = t + 48 h``; the market's ``next_due_at`` follows."""
    ends = t + VOTE_WINDOW
    proposals.open_vote(tx, dispute_id=dispute_id, vote_ends_at=ends)
    tx.execute("UPDATE market SET last_event_at = %s, next_due_at = %s WHERE id = %s", (t, ends, m.id))
    core.append(
        tx,
        ctx,
        m,
        "DISPUTE_DECIDER_ASSIGNED",
        vote_assigned_source(dispute_id),
        {
            "market_id": str(m.id),
            "dispute_id": str(dispute_id),
            "step": "VOTE",
            "decider": None,
            "deadline": fmt(ends),
        },
    )
    notify.vote_opened(tx, m.id, dispute_id)
    return replace(m, last_event_at=t, next_due_at=ends)


def start_without_reviewer(
    tx: Tx, ctx: Ctx, m: Market, dispute_id: UUID, *, proposer: UUID, claimants: list[UUID], t: datetime
) -> Market:
    """M11 without an eligible named reviewer: the vote opens in the same transaction if at least two members are
    eligible; otherwise the dispute keeps no decider step and the next ``advance`` voids the market (M16; the request
    itself never settles, so a freeze does not refuse it)."""
    if len(electorate(tx, m, proposer=proposer, claimants=claimants)) >= MIN_ELECTORATE:
        return open_vote(tx, ctx, m, dispute_id, t=t)
    return m


def on_deadline(
    tx: Tx, ctx: Ctx, m: Market, d: proposals.Dispute, res: proposals.Resolution, *, t: datetime, frozen: Frozen
) -> Market | None:
    """The due transition of a ``DISPUTED`` market (called by ``core.advance`` when ``now ≥ dispute_deadline(d)``):
    M15 tally while ``VOTING``; at the reviewer's step M14a (vote, or void ``NO_ELIGIBLE_REVIEWER`` with fewer than two
    eligible members); without a decider step M16."""
    if d.status == "VOTING":
        return close_vote(tx, ctx, m, d, res, t=t, frozen=frozen)
    if d.decider_step == "NAMED_REVIEWER":
        claimants = proposals.claimants(tx, d.id)
        if len(electorate(tx, m, proposer=res.proposer_id, claimants=claimants)) >= MIN_ELECTORATE:
            return open_vote(tx, ctx, m, d.id, t=t)
    if core.frozen_stop(tx, frozen):
        return m
    return core.void(tx, ctx, m, void_cause="NO_ELIGIBLE_REVIEWER", t=t)


def plurality(yes: int, no: int, invalid: int) -> str:
    """Strict plurality; a tie for first place (and zero votes) is ``INVALID`` (§6.2 step 3)."""
    top = max(yes, no, invalid)
    winners = [name for name, n in (("YES", yes), ("NO", no), ("INVALID", invalid)) if n == top]
    return winners[0] if len(winners) == 1 and top > 0 else "INVALID"


def close_vote(
    tx: Tx, ctx: Ctx, m: Market, d: proposals.Dispute, res: proposals.Resolution, *, t: datetime, frozen: Frozen
) -> Market:
    """M15: tally and settle in one transaction; a frozen settlement waits (the market stays due)."""
    if core.frozen_stop(tx, frozen):
        return m
    core.lock_settlement_accounts(tx, m)  # accounts before DISPUTE_DECIDED (state machines §8.1)
    votes = proposals.votes_of(tx, d.id)
    counts = {"YES": 0, "NO": 0, "INVALID": 0}
    for v in votes:
        counts[v.vote] += 1
    outcome = plurality(counts["YES"], counts["NO"], counts["INVALID"])
    decision = "INVALID" if outcome == "INVALID" else ("CONFIRM" if outcome == res.outcome else "CHANGE")
    event_time = res.event_time if outcome == res.outcome else None
    records = sorted(
        (
            (
                v.t,
                cmid(ctx, m.community_id, v.user_id),
                build_record(
                    "yapbet.vote/1",
                    community_id=str(m.community_id),
                    market_id=str(m.id),
                    dispute_id=str(d.id),
                    voter=cmid(ctx, m.community_id, v.user_id),
                    vote=v.vote,
                    cast_at=fmt(v.t),
                    salt=v.salt.hex(),
                ),
            )
            for v in votes
        ),
        key=lambda x: (x[0], x[1]),
    )
    votes_root = merkle_root([record_hash(r) for _, _, r in records]).hex() if records else None
    listed = [] if m.names_hidden else [{"voter": c, "vote": rec["vote"]} for _, c, rec in records]  # PRV-R4
    proposals.decide(
        tx,
        community_id=m.community_id,
        dispute_id=d.id,
        decider_id=None,
        decision=decision,
        outcome=outcome,
        reason=None,
        t=t,
    )
    failpoints.hit("market.vote.before_settle")
    entry = core.append(
        tx,
        ctx,
        m,
        "DISPUTE_DECIDED",
        d.id,
        {
            "market_id": str(m.id),
            "dispute_id": str(d.id),
            "decided_by": "VOTE",
            "decider": None,
            "decision": decision,
            "outcome": outcome,
            "event_time": None if event_time is None else fmt(event_time),
            "votes": listed,
            "tally": {"yes": str(counts["YES"]), "no": str(counts["NO"]), "invalid": str(counts["INVALID"])},
            "votes_root": votes_root,
            "reason_hash": None,
        },
    )
    return core.settle(
        tx,
        ctx,
        m,
        outcome=outcome,
        basis="DISPUTE_DECISION",
        resolution=res,
        dispute_id=d.id,
        decision_entry=entry.position,
        event_time=event_time,
        t=t,
    )
