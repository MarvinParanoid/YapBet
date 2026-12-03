"""Helpers of the M1.8 stream B tests (H13, moderation removal, closure void; M1.8 contracts §3.9, §10.1).

* the ``b8world`` fixture: the shared world with the routers of stream B mounted locally (``api/routes/__init__.py`` is
  the integrator's, so the new routers are included here until G wires them);
* HTTP helpers, a staff member, independent reference arithmetic and commitment recomputation with ``yapbet_canonical``
  — expected figures are computed here or in the tests, never imported from production code."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any
from uuid import UUID

import pytest
from psycopg_pool import ConnectionPool
from yapbet_canonical import (
    build_payload,
    challenge_settlement_input_commitment,
    parse_canonical_value,
    payload_hash,
)

from tests.challenges.c_support import staff_member
from tests.challenges.support import Pair, Scenario, accepted, closed, create, pair, propose
from tests.markets.world import YAP, Member, World, make_world
from tests.support.testdb import TestDatabase
from yapbet.api.routes import challenge_decider, staff_removals
from yapbet.evidence import log

__all__ = [
    "STATES",
    "YAP",
    "b8world",
    "close_community",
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


def close_community(w: World, cid: UUID, by: Member, *, entry: bool = True) -> None:
    """The closure of a community as the staff operation will do it (that operation is on hold, owner question Q-B1):
    ``closed_at`` set and the ``COMMUNITY_CLOSED`` entry appended in one transaction. The entry is named by a member
    ``cmid`` (``closed_by``); the challenge cascade needs only that the entry exists (D108). Touches no item."""
    with w.tx() as tx:
        now = tx.now()
        tx.execute("UPDATE community SET closed_at = %s, version = version + 1 WHERE id = %s", (now, cid))
        if entry:
            log.append(
                tx,
                w.ctx.signer,
                community_id=cid,
                entry_type="COMMUNITY_CLOSED",
                source_id=cid,
                payload=build_payload("COMMUNITY_CLOSED", closed_by=w.cmid(cid, by)),
            )


A, C, F = 1_000_000, 600_000, 250_000
A_M = (A * F) // C  # independent: floor(a·F/c) = 416 666


def build_open(w: World, p: Pair) -> str:
    return str(create(w, p.proposer, p.cid, p.opponent, a=A, c=C)["challenge_id"])


def build_accepted(w: World, p: Pair) -> str:
    return accepted(p, a=A, c=C, f=F).chid


def build_closed(w: World, p: Pair) -> str:
    return closed(p, a=A, c=C, f=F).chid


def build_proposed(w: World, p: Pair) -> str:
    chid = closed(p, a=A, c=C, f=F).chid
    assert propose(p.proposer, chid, "YES").status_code == 200
    return chid


def build_disputed_arbiter(w: World, p: Pair) -> str:
    chid = closed(p, a=A, c=C, f=F, arbiter=p.third).chid
    assert propose(p.proposer, chid, "YES").status_code == 200
    assert p.opponent.post(f"/api/v1/challenges/{chid}/disagreement", {"reason": "No."}).status_code == 200
    return chid


def build_disputed_open(w: World, p: Pair) -> str:
    chid = closed(p, a=A, c=C, f=F).chid
    assert propose(p.proposer, chid, "YES").status_code == 200
    assert p.opponent.post(f"/api/v1/challenges/{chid}/disagreement", {"reason": "No."}).status_code == 200
    return chid


def build_disputed_nominee(w: World, p: Pair) -> str:
    chid = build_disputed_open(w, p)
    target = w.member_id(p.cid, p.third)
    assert nominate(p.proposer, chid, target).status_code == 200
    assert nominate(p.opponent, chid, target).status_code == 200
    return chid


# state → (builder, escrow total, expected lines (proposer, opponent))
STATES: dict[str, tuple[Callable[[World, Pair], str], int, tuple[int, int]]] = {
    "OPEN": (build_open, A, (A, 0)),
    "ACCEPTED": (build_accepted, A_M + F, (A_M, F)),
    "CLOSED": (build_closed, A_M + F, (A_M, F)),
    "PROPOSED": (build_proposed, A_M + F, (A_M, F)),
    "DISPUTED_ARBITER": (build_disputed_arbiter, A_M + F, (A_M, F)),
    "DISPUTED_NO_DECIDER": (build_disputed_open, A_M + F, (A_M, F)),
    "DISPUTED_NOMINEE": (build_disputed_nominee, A_M + F, (A_M, F)),
}
