"""M1.8 S0 test helpers for the streams (M1.8 contracts §10.2): scenario builders on the stream-B market stand-in
(``make_market``: a market as stream A leaves it), staking through the API, the clock, the freeze, direct vote rows
(``castDisputeVote`` is stream A's), and an **independent** recomputation of a settled market's commitments and refunds
with ``yapbet_canonical`` — never the production arithmetic.

Everything here is test-only. Streams extend their own test files; this module is frozen after S0 (additive helpers
need a change request).
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from yapbet_canonical import (
    compute_settlement,
    merkle_root,
    parse_canonical_value,
    record_hash,
    settlement_input_commitment,
)

from tests.challenges.support import advance_to, freeze_settlement, lift_settlement
from tests.markets.test_b_predictions import make_market, predict
from tests.markets.world import YAP, Member, World
from yapbet.markets import core
from yapbet.resolution import proposals

__all__ = [
    "YAP",
    "Cast",
    "Votes",
    "advance_to",
    "cast",
    "close_market",
    "community_of",
    "due",
    "entries",
    "freeze_settlement",
    "lift_settlement",
    "make_market",
    "place",
    "refresh",
    "settlement",
    "status",
    "verify_settled",
]


@dataclass
class Cast:
    """Five members, alice (owner, resolver) and four others, the community and their ids."""

    w: World
    cid: UUID
    alice: Member
    bob: Member
    carol: Member
    dave: Member
    erin: Member
    frank: Member


def cast(w: World, *, fund: int = 100 * YAP, **policy: Any) -> Cast:
    people = [w.member(n, fund=fund) for n in ("Alice", "Bob", "Carol", "Dave", "Erin", "Frank")]
    cid = w.community(people[0], people[1:], **policy)
    return Cast(w, cid, *people)


def place(m: core.Market, who: Member, side: str, amount: int) -> None:
    resp = predict(who, m.id, side, amount)
    assert resp.status_code == 201, resp.text


def refresh(w: World, m: core.Market) -> core.Market:
    with w.pool.connection() as conn:
        found = core.get(conn, m.id)
    assert found is not None
    return found


def status(w: World, m: core.Market | UUID) -> str:
    mid = m.id if isinstance(m, core.Market) else m
    return str(w.scalar("SELECT status FROM market WHERE id = %s", mid))


def due(w: World, m: core.Market | UUID) -> datetime:
    mid = m.id if isinstance(m, core.Market) else m
    value = w.scalar("SELECT next_due_at FROM market WHERE id = %s", mid)
    assert isinstance(value, datetime)
    return value


def community_of(w: World, m: core.Market) -> UUID:
    return refresh(w, m).community_id


def close_market(w: World, m: core.Market) -> core.Market:
    """Move the clock past ``close_at`` and let the worker close the market (``CLOSED``)."""
    advance_to(w, m.close_at, 2)
    w.run_worker()
    assert status(w, m) == "CLOSED"
    return refresh(w, m)


def entries(w: World, cid: UUID, source_id: UUID | None = None) -> dict[str, list[dict[str, Any]]]:
    """Payloads of the community log by entry type (in index order), optionally of one source id."""
    rows = w.rows(
        "SELECT entry_type, payload FROM log_entry WHERE community_id = %s AND (%s::uuid IS NULL OR source_id = %s)"
        " ORDER BY idx",
        cid,
        source_id,
        source_id,
    )
    out: dict[str, list[dict[str, Any]]] = {}
    for kind, payload in rows:
        body = parse_canonical_value(bytes(payload))
        assert isinstance(body, dict)
        out.setdefault(str(kind), []).append(body)
    return out


def settlement(w: World, m: core.Market | UUID) -> dict[str, Any]:
    mid = m.id if isinstance(m, core.Market) else m
    rows = w.rows(
        """SELECT settlement_kind, settlement_reason, outcome, void_cause, scored, total, late_refund_total,
                  resolution_id, dispute_id, encode(input_commitment, 'hex'), encode(output_commitment, 'hex'), event_time
             FROM settlement WHERE market_id = %s""",
        mid,
    )
    assert len(rows) == 1, rows  # UNIQUE (settlement.market_id): never a second settlement
    keys = (
        "kind", "reason", "outcome", "void_cause", "scored", "total", "late_refund", "resolution_id", "dispute_id",
        "input", "output", "event_time",
    )  # fmt: skip
    return dict(zip(keys, rows[0], strict=True))


def verify_settled(
    w: World, m: core.Market, *, outcome: str, void_cause: str | None = None, amounts: dict[str, int]
) -> dict[str, Any]:
    """Recompute the settlement of an **Open** market independently with ``yapbet_canonical`` and compare it with the
    database: the C3 hash (``MARKET_CLOSED``, or the embedded checkpoint of a void in ``OPEN``), the C4 hash, the input
    commitment, the C5 references and ``output_root`` against the stored output commitment, the payout lines against
    ``compute_settlement`` over the logged leaves and against ``amounts`` (member name → expected amount, computed by
    the caller from the independent figures). Returns the ``MARKET_SETTLED`` payload."""
    cid = refresh(w, m).community_id
    by_type = entries(w, cid)
    settled = [p for p in by_type["MARKET_SETTLED"] if p["settlement"]["market_id"] == str(m.id)]
    assert len(settled) == 1
    payload = settled[0]
    c4, c5, lines = payload["resolution"], payload["settlement"], payload["lines"]
    closed = [p for p in by_type.get("MARKET_CLOSED", []) if p["checkpoint"]["market_id"] == str(m.id)]
    checkpoint = payload["checkpoint"] if payload["checkpoint"] is not None else closed[0]["checkpoint"]
    assert (payload["checkpoint"] is None) == (len(closed) == 1)  # C3 is logged exactly once (CF §5.4)
    row = settlement(w, m)
    cp_hash, res_hash = record_hash(checkpoint), record_hash(c4)
    assert c4["outcome"] == outcome == c5["outcome"] and c4["void_cause"] == void_cause == c5["void_cause"]
    assert c4["checkpoint_hash"] == cp_hash.hex() == c5["checkpoint_hash"] and c5["resolution_hash"] == res_hash.hex()
    assert row["input"] == settlement_input_commitment(cp_hash, res_hash).hex()
    assert c5["output_root"] == row["output"] == merkle_root([record_hash(x) for x in lines]).hex()
    leaves = [
        p["leaf"] for t in ("PREDICTION_ACCEPTED", "FORECAST_REVISED") for p in by_type.get(t, [])
        if p["leaf"]["market_id"] == str(m.id)
    ]  # fmt: skip
    leaves.sort(key=lambda x: int(x["seq"]))
    _, replay = compute_settlement(leaves, outcome, c4["event_time"])
    assert [ln["amount"] for ln in lines] == [ln["amount"] for ln in replay]
    names = {w.cmid(cid, mem): mem.name for mem in w.members.values()}
    got = {names[ln["participant"]]: int(ln["amount"]) for ln in lines}
    assert got == amounts, (got, amounts)
    return payload


@dataclass
class Votes:
    """Direct vote rows (the test stand-in of ``castDisputeVote``); the salts are kept for the independent root."""

    w: World
    dispute_id: UUID
    cid: UUID
    cast: list[tuple[Member, str, datetime, bytes]]

    def add(self, who: Member, vote: str) -> None:
        salt = secrets.token_bytes(32)
        with self.w.tx() as tx:
            t = tx.now()
            proposals.insert_vote(
                tx, dispute_id=self.dispute_id, community_id=self.cid, user_id=who.user_id, vote=vote, t=t, salt=salt
            )
        self.cast.append((who, vote, t, salt))


def new_votes(w: World, cid: UUID, dispute_id: UUID) -> Votes:
    return Votes(w, dispute_id, cid, [])


def hours(n: float) -> timedelta:
    return timedelta(hours=n)
