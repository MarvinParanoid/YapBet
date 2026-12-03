"""Helpers of the M1.8 stream B tests (H13, moderation removal, closure void; M1.8 contracts §3.9, §10.1).

* the ``b8world`` fixture: the shared world with the routers of stream B mounted locally (``api/routes/__init__.py`` is
  the integrator's, so the new routers are included here until G wires them);
* HTTP helpers, a staff member, independent reference arithmetic and commitment recomputation with ``yapbet_canonical``
  — expected figures are computed here or in the tests, never imported from production code."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from uuid import UUID

import pytest
from psycopg_pool import ConnectionPool
from yapbet_canonical import (
    challenge_settlement_input_commitment,
    parse_canonical_value,
    payload_hash,
)

from tests.challenges.c_support import staff_member
from tests.challenges.support import Pair, Scenario, closed, pair, propose
from tests.markets.world import YAP, Member, World, make_world
from tests.support.testdb import TestDatabase
from yapbet.api.routes import challenge_decider, staff_removals

__all__ = [
    "YAP",
    "b8world",
    "disputed_no_arbiter",
    "entry_of",
    "nominate",
    "remove_challenge",
    "remove_market",
    "settled_payload",
    "staff_member",
    "verify_challenge_commitments",
]


@pytest.fixture
def b8world(db: TestDatabase, app_pool: ConnectionPool) -> Iterator[World]:
    for w in make_world(db, app_pool):
        w.app.include_router(challenge_decider.router)
        w.app.include_router(staff_removals.router)
        yield w


def nominate(m: Member, chid: str, nominee: str, *, key: Any = None, raw: Any = None) -> Any:
    body = {"nominee_member_id": nominee} if raw is None else raw
    return m.post(f"/api/v1/challenges/{chid}/decider-nomination", body, key=key)


def remove_challenge(staff: Member, chid: str, reason: str = "It breaks the house rules.", **extra: Any) -> Any:
    return staff.post(f"/api/v1/staff/challenges/{chid}/removal", {"reason": reason, **extra})


def remove_market(staff: Member, mid: str, reason: str = "It breaks the house rules.", **extra: Any) -> Any:
    return staff.post(f"/api/v1/staff/markets/{mid}/removal", {"reason": reason, **extra})


def disputed_no_arbiter(
    w: World, *, a: int = 1_000_000, c: int = 600_000, f_: int = 250_000, proposed: str = "YES"
) -> tuple[Pair, Scenario, UUID]:
    """A ``DISPUTED`` challenge without an arbiter (``agreement_deadline = t + 48 h``) through the real operations:
    Bob proposes, Carol disagrees; Dave and Alice (the owner) are eligible nominees."""
    p = pair(w)
    s = closed(p, a=a, c=c, f=f_)
    assert propose(p.proposer, s.chid, proposed).status_code == 200
    resp = p.opponent.post(f"/api/v1/challenges/{s.chid}/disagreement", {"reason": "The record says otherwise."})
    assert resp.status_code == 200, resp.text
    return p, s, UUID(str(w.scalar("SELECT id FROM dispute WHERE challenge_id = %s", s.chid)))


def entry_of(w: World, cid: UUID, entry_type: str, source: Any) -> tuple[str, dict[str, Any]]:
    rows = w.rows(
        "SELECT encode(entry_hash, 'hex'), payload FROM log_entry WHERE community_id = %s AND entry_type = %s"
        " AND source_id = %s",
        cid,
        entry_type,
        source,
    )
    assert len(rows) == 1, (entry_type, rows)
    body = parse_canonical_value(bytes(rows[0][1]))
    assert isinstance(body, dict)
    return str(rows[0][0]), body


def settled_payload(w: World, cid: UUID, chid: str) -> dict[str, Any]:
    return entry_of(w, cid, "CHALLENGE_SETTLED", UUID(chid))[1]


def verify_challenge_commitments(
    w: World, cid: UUID, chid: str, deciding_type: str, deciding_source: Any
) -> dict[str, Any]:
    """Recompute both commitments of a settled challenge with ``yapbet_canonical`` (D108: the deciding entry is located
    by the path's entry type) and compare them with the ``settlement`` row; returns the ``CHALLENGE_SETTLED``
    payload."""
    terms_hash = entry_of(w, cid, "CHALLENGE_CREATED", UUID(chid))[1]["terms_hash"]
    deciding_hash, _ = entry_of(w, cid, deciding_type, deciding_source)
    settled = settled_payload(w, cid, chid)
    row = w.rows(
        "SELECT encode(input_commitment, 'hex'), encode(output_commitment, 'hex') FROM settlement"
        " WHERE challenge_id = %s",
        chid,
    )
    assert len(row) == 1
    expected = challenge_settlement_input_commitment(bytes.fromhex(terms_hash), bytes.fromhex(deciding_hash))
    assert expected.hex() == row[0][0]
    assert payload_hash(settled).hex() == row[0][1]
    return settled


def ids(chid: str) -> UUID:
    return UUID(chid)
