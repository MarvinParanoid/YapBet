"""Fixtures and helpers of the M1.7 challenge streams (M1.7 integration contracts §8): a world with a funded pair, the
driver from creation to ``CLOSED`` (with an arbiter when needed), the real disagreement (H12), freeze helpers,
independent reference arithmetic and commitment verification with the library's own verifier.

Everything here goes through the public API or the production modules (``core``); no SQL write to a domain table."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import UUID

from yapbet_canonical import parse_canonical_value, payload_hash, verify_settlement_commitment

from tests.challenges.test_f_challenges import accept, create, propose
from tests.markets.test_f_market_rules import _freeze, _lift
from tests.markets.world import YAP, Member, World
from yapbet.freeze import flags

__all__ = [
    "YAP",
    "Pair",
    "Scenario",
    "accept",
    "advance_to",
    "create",
        "freeze_settlement",
    "lift_settlement",
    "matched",
    "open_dispute",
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


def accepted(
    p: Pair,
    *,
    a: int,
    c: int,
    f: int,
    close_in: float = 7200,
    accept_in: float = 3600,
    arbiter: Member | None = None,
    accept_arbiter: bool = True,
) -> Scenario:
    """Created (with ``arbiter`` named when given) and accepted through the API; the opponent's ``accept_arbiter`` is
    sent iff an arbiter is named."""
    extra: dict[str, Any] = {} if arbiter is None else {"arbiter_member_id": p.w.member_id(p.cid, arbiter)}
    ch = create(p.w, p.proposer, p.cid, p.opponent, a=a, c=c, accept_in=accept_in, close_in=close_in, **extra)
    m = matched(a, c, f)
    resp = accept(p.opponent, ch["challenge_id"], f, m, accept_arbiter=accept_arbiter if arbiter else None)
    assert resp.status_code == 200, resp.text
    return Scenario(p, ch["challenge_id"], a, c, f, m)


def closed(p: Pair, *, a: int, c: int, f: int, arbiter: Member | None = None, accept_arbiter: bool = True) -> Scenario:
    """Accepted, then the clock moves to ``close_at`` and the worker closes it (H7)."""
    s = accepted(p, a=a, c=c, f=f, arbiter=arbiter, accept_arbiter=accept_arbiter)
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


def open_dispute(p: Pair, chid: str, *, disputer: Member, reason: str = "The record I checked says otherwise.") -> UUID:
    """H12 through the API: the party who did not propose disagrees (with an arbiter named and accepted at creation the
    dispute has ``decider_deadline = t + 72 h``, otherwise ``agreement_deadline = t + 48 h``). Returns the dispute id."""
    resp = disputer.post(f"/api/v1/challenges/{chid}/disagreement", {"reason": reason})
    assert resp.status_code == 200, resp.text
    return UUID(str(p.w.scalar("SELECT id FROM dispute WHERE challenge_id = %s", chid)))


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
