"""Fixtures and helpers of the M1.7 challenge streams (M1.7 integration contracts §8): a world with a funded pair, the
driver from creation to ``CLOSED``, freeze helpers, independent reference arithmetic, commitment verification with the
library's own verifier, and a test stand-in for the disagreement (H12) until stream C's ``disputes.open`` exists.

Everything here goes through the public API or the production modules (``core``); no SQL write to a domain table."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid7

from yapbet_canonical import parse_canonical_value, payload_hash, verify_settlement_commitment

from tests.challenges.test_f_challenges import accept, create, propose
from tests.markets.test_f_market_rules import _freeze, _lift
from tests.markets.world import YAP, Member, World
from yapbet.challenges import core
from yapbet.freeze import flags
from yapbet.resolution import proposals
from yapbet.resolution.common import cmid, fmt

__all__ = [
    "YAP",
    "Pair",
    "Scenario",
    "accept",
    "advance_to",
    "create",
    "disagree_stand_in",
    "freeze_settlement",
    "lift_settlement",
    "matched",
    "pair",
    "propose",
    "settled_row",
    "verify_commitments",
]  # fmt: skip

H9_DAYS = 14


def matched(a: int, c: int, f: int) -> int:
    """Reference ``A = floor(a·F/c)`` — recomputed here, never imported from production code (D91)."""
    return (a * f) // c


@dataclass
class Pair:
    w: World
    cid: UUID
    owner: Member
    proposer: Member  # Bob
    opponent: Member  # Carol
    third: Member  # Dave (the arbiter or decider in the dispute tests)


def pair(w: World, *, fund: int = 100 * YAP, **policy: Any) -> Pair:
    """A community with an owner and three funded members: proposer, opponent and a third member."""
    owner = w.member("Alice")
    bob, carol, dave = w.member("Bob", fund=fund), w.member("Carol", fund=fund), w.member("Dave", fund=fund)
    cid = w.community(owner, [bob, carol, dave], **policy)
    return Pair(w, cid, owner, bob, carol, dave)


@dataclass
class Scenario:
    """An accepted challenge: ids, amounts and the close time, for the transition tests."""

    p: Pair
    chid: str
    a: int
    c: int
    f: int
    a_matched: int


def accepted(p: Pair, *, a: int, c: int, f: int, close_in: float = 7200, accept_in: float = 3600) -> Scenario:
    ch = create(p.w, p.proposer, p.cid, p.opponent, a=a, c=c, accept_in=accept_in, close_in=close_in)
    m = matched(a, c, f)
    resp = accept(p.opponent, ch["challenge_id"], f, m)
    assert resp.status_code == 200, resp.text
    return Scenario(p, ch["challenge_id"], a, c, f, m)


def closed(p: Pair, *, a: int, c: int, f: int) -> Scenario:
    """Accepted, then the clock moves to ``close_at`` and the worker closes it (H7)."""
    s = accepted(p, a=a, c=c, f=f)
    p.w.advance_clock(7200 + 1)
    assert p.w.run_worker() == 1
    assert p.w.scalar("SELECT status FROM challenge WHERE id = %s", s.chid) == "CLOSED"
    return s


def freeze_settlement(w: World) -> None:
    _freeze(w, flags.FreezeFlag.SETTLEMENT_FROZEN)


def lift_settlement(w: World) -> None:
    _lift(w, flags.FreezeFlag.SETTLEMENT_FROZEN)


def settled_row(w: World, chid: str) -> dict[str, Any]:
    row = w.rows(
        """SELECT settlement_kind, settlement_reason, outcome, void_cause, scored, total, resolution_id, dispute_id,
                  encode(input_commitment, 'hex'), encode(output_commitment, 'hex')
             FROM settlement WHERE challenge_id = %s""",
        chid,
    )
    assert len(row) == 1, row
    keys = (
        "kind",
        "reason",
        "outcome",
        "void_cause",
        "scored",
        "total",
        "resolution_id",
        "dispute_id",
        "input",
        "output",
    )
    return dict(zip(keys, row[0], strict=True))


def _entry(w: World, cid: UUID, entry_type: str, source_id: Any) -> tuple[str, dict[str, Any]]:
    row = w.rows(
        "SELECT encode(entry_hash, 'hex'), payload FROM log_entry WHERE community_id = %s AND entry_type = %s"
        " AND source_id = %s",
        cid,
        entry_type,
        source_id,
    )
    assert len(row) == 1, (entry_type, row)
    payload = parse_canonical_value(bytes(row[0][1]))
    assert isinstance(payload, dict)
    return str(row[0][0]), payload


def verify_commitments(w: World, cid: UUID, chid: str, deciding_type: str, deciding_source: Any) -> dict[str, Any]:
    """Recompute both settlement commitments of a challenge with the canonical library (the independent verifier a
    member would use) and compare them with the settlement row; returns the ``CHALLENGE_SETTLED`` payload."""
    created_hash, created = _entry(w, cid, "CHALLENGE_CREATED", UUID(chid))
    deciding_hash, _ = _entry(w, cid, deciding_type, deciding_source)
    _, settled = _entry(w, cid, "CHALLENGE_SETTLED", UUID(chid))
    row = settled_row(w, chid)
    verify_settlement_commitment("CHALLENGE", created["terms_hash"], deciding_hash, row["input"])
    assert payload_hash(settled).hex() == row["output"]
    assert created_hash  # the entry exists
    return settled


def disagree_stand_in(p: Pair, chid: str, *, disputer: Member, decider: Member | None) -> UUID:
    """Test stand-in for H12 (stream C's ``disputes.open``): the opponent disagrees with the proposal. Inserts the dispute
    (arbiter branch: ``decider_deadline = t + 72 h``; otherwise ``agreement_deadline = t + 48 h``), the
    ``CHALLENGE_DISPUTED`` entry and the ``DISPUTED`` status with ``next_due_at`` — through production primitives and
    the DB guards, in the lock order of the contract. Returns the dispute id."""
    w = p.w
    chuuid = UUID(chid)
    dispute_id = uuid7()
    with w.tx() as tx:
        ch, _ = core.begin(tx, chuuid, disputer.user_id)
        ch = core.advance(tx, w.ctx, ch, frozen=core.Frozen.SKIP)
        assert ch.status == "PROPOSED", ch.status
        res = proposals.resolution_of(tx, challenge_id=ch.id)
        assert res is not None
        t = core.action_time(tx, ch)
        decider_deadline = t + core.DECISION_WINDOW if decider else None
        agreement_deadline = None if decider else t + core.NO_AGREEMENT_WINDOW
        tx.execute(
            """INSERT INTO dispute (id, community_id, resolution_id, challenge_id, status, opened_at, decider_step,
                                    decider_user_id, decider_deadline, agreement_deadline)
               VALUES (%s, %s, %s, %s, 'OPEN', %s, %s, %s, %s, %s)""",
            (
                dispute_id,
                ch.community_id,
                res.id,
                ch.id,
                t,
                "ARBITER" if decider else None,
                decider.user_id if decider else None,
                decider_deadline,
                agreement_deadline,
            ),
        )
        disputed = replace(ch, status="DISPUTED", last_event_at=t)
        dispute = core.dispute_of(tx, ch.id)
        assert dispute is not None
        due = core.next_due(disputed, dispute=dispute)
        tx.execute(
            "UPDATE challenge SET status = 'DISPUTED', last_event_at = %s, next_due_at = %s WHERE id = %s",
            (t, due, ch.id),
        )
        core.append(
            tx,
            w.ctx,
            ch,
            "CHALLENGE_DISPUTED",
            dispute_id,
            {
                "challenge_id": str(ch.id),
                "disputed_by": cmid(w.ctx, ch.community_id, disputer.user_id),
                "claim_hash": "ab" * 32,
                "decider": cmid(w.ctx, ch.community_id, decider.user_id) if decider else None,
                "agreement_deadline": fmt(agreement_deadline) if agreement_deadline else None,
            },
        )
    return dispute_id


def advance_to(w: World, instant: Any, seconds: float) -> None:
    """Move the test clock so that ``yb_now()`` is ``instant + seconds`` (``seconds`` may be negative: just before a
    deadline; the clock only moves forward, and real time elapses between statements, so keep a margin of seconds)."""
    w.advance_clock((instant - w.now()).total_seconds() + seconds)
    assert abs((w.now() - instant).total_seconds() - seconds) < 5


def due(w: World, chid: str) -> Any:
    return w.scalar("SELECT next_due_at FROM challenge WHERE id = %s", chid)


def status(w: World, chid: str) -> str:
    return str(w.scalar("SELECT status FROM challenge WHERE id = %s", chid))


def days(n: float) -> timedelta:
    return timedelta(days=n)
