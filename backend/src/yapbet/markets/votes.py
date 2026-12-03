"""``castDisputeVote`` (V1, M1.8 stream A; M1.8 contracts §3.2, §7.1, §7.2; state machines §6.1, §6.2): an eligible
member's one final, salted, secret vote in the ``VOTING`` stage of a market dispute.

* **Guards** (under the market lock, after ``advance``): the market is ``DISPUTED`` with a ``VOTING`` dispute and
  ``t < vote_ends_at`` (else ``INVALID_STATE``: the tally at ``now ≥ vote_ends_at`` wins at the instant, also while a
  frozen tally waits); the caller is in the electorate (:func:`yapbet.markets.decider.voter_eligible`, re-checked here
  under the voter's own membership lock; the refusal is one generic ``NOT_ELIGIBLE`` for every reason, so it states
  nothing about any other member and nothing about the caller beyond "not eligible", PRV-E2, T-PRV-07); one vote per
  member (``ALREADY_VOTED``, ``PRIMARY KEY (dispute_id, user_id)``).
* **Effects** (one transaction): the ``dispute_vote`` row with its 32-byte ``salt`` (the ``yapbet.vote/1`` record is
  rebuilt from it at the tally, :func:`yapbet.markets.decider.close_vote`) and the voter's ``VOTE`` receipt over that
  record (``log_entry`` null, ``head`` = the latest existing head, ``issued_at = cast_at``: D109, no new receipt
  kind). **No log entry, no market update, no log-head and no ledger lock**: votes are secret until the vote closes
  and the market row does not change, so nothing reveals when or whether anyone voted.
* The vote continues while ``settlement_frozen`` is active (it moves no YAP, contracts §3.6).
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID, uuid7

from yapbet_canonical import build_record, record_hash

from yapbet.db.tx import Tx
from yapbet.errors import DomainError, InvalidState, NotFound
from yapbet.evidence import receipts
from yapbet.evidence.private_leaves import existing_head
from yapbet.markets import decider
from yapbet.markets.core import Frozen, Market, action_time, advance, begin
from yapbet.resolution import proposals
from yapbet.resolution.common import Ctx, Executor, cmid, fmt
from yapbet.resolution.errors import NotEligible


class AlreadyVoted(DomainError):  # noqa: N818 - named like the API code (as yapbet.errors)
    """The caller already voted in this dispute (votes are final)."""

    code = "ALREADY_VOTED"
    http_status = 409


def my_vote(db: Executor, dispute_id: UUID, user_id: UUID) -> str | None:
    """The caller's own vote, if any (the only vote anyone can read before the vote closes)."""
    row = db.execute(
        "SELECT vote FROM dispute_vote WHERE dispute_id = %s AND user_id = %s", (dispute_id, user_id)
    ).fetchone()
    return None if row is None else str(row[0])


def vote_record(ctx: Ctx, m: Market, dispute_id: UUID, v: proposals.Vote) -> dict[str, object]:
    """The ``yapbet.vote/1`` record of a stored vote (canonical formats §5.9); its hash is the receipt's ``leaf_hash``
    and a leaf of ``votes_root``."""
    return build_record(
        "yapbet.vote/1",
        community_id=str(m.community_id),
        market_id=str(m.id),
        dispute_id=str(dispute_id),
        voter=cmid(ctx, m.community_id, v.user_id),
        vote=v.vote,
        cast_at=fmt(v.t),
        salt=v.salt.hex(),
    )


def cast_vote(tx: Tx, ctx: Ctx, *, market_id: UUID, user_id: UUID, vote: str) -> tuple[Market, datetime]:
    """V1. Returns the market and the recorded time of the vote."""
    m, active = begin(tx, market_id, members={user_id})
    if user_id not in active:
        raise NotFound("No such resource.")
    m = advance(tx, ctx, m, frozen=Frozen.SKIP)  # a due vote opening continues under a freeze; a frozen tally waits
    d = proposals.dispute_of_market(tx, m.id)
    t = action_time(tx, m)
    if m.status != "DISPUTED" or d is None or d.status != "VOTING" or d.vote_ends_at is None or t >= d.vote_ends_at:
        raise InvalidState("There is no open vote on this market.")
    res = proposals.resolution_of(tx, market_id=m.id)
    assert res is not None  # a dispute exists only for a proposal
    claimants = proposals.claimants(tx, d.id)
    if not decider.voter_eligible(tx, m, user_id, proposer=res.proposer_id, claimants=claimants):
        raise NotEligible("You are not eligible to vote in this dispute.")
    if my_vote(tx, d.id, user_id) is not None:
        raise AlreadyVoted("You have already voted in this dispute.")
    stored = proposals.Vote(user_id, vote, t, proposals.new_salt())
    proposals.insert_vote(
        tx, dispute_id=d.id, community_id=m.community_id, user_id=user_id, vote=vote, t=t, salt=stored.salt
    )
    leaf = vote_record(ctx, m, d.id, stored)
    receipts.issue(
        tx,
        ctx.signer,
        community_id=m.community_id,
        user_id=user_id,
        source_id=d.id,  # one vote per member and dispute: ``UNIQUE (user_id, receipt_type, source_id)``
        created_at=t,
        record={
            "community_id": str(m.community_id),
            "receipt_id": str(uuid7()),
            "kind": "VOTE",
            "item_type": "MARKET",
            "item_id": str(m.id),
            "recipient": cmid(ctx, m.community_id, user_id),
            "issued_at": fmt(t),
            "leaf": leaf,
            "leaf_hash": record_hash(leaf).hex(),
            "log_entry": None,
            "head": existing_head(tx, m.community_id),
            "party_probability": None,
        },
    )
    return m, t
