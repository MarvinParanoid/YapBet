"""M1.8 stream A test helpers: the world with the ``castDisputeVote`` router mounted (the integrator wires it into
``ROUTERS``; until then every stream-A test mounts it here), a closed market with known stakes, the proposal, dispute
and vote calls, pinned-instant helpers and independent recomputations (``yapbet_canonical`` only). Test-only."""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from datetime import datetime
from typing import Any
from uuid import UUID

import pytest
from psycopg_pool import ConnectionPool
from yapbet_canonical import build_record, merkle_root, record_hash

from tests.markets.s0_support import YAP, Cast, advance_to, cast, close_market, make_market, place, refresh
from tests.markets.world import World, iso, make_world
from tests.support.testdb import TestDatabase
from yapbet.api.routes import market_evidence, market_votes
from yapbet.db.tx import Tx
from yapbet.markets import core

__all__ = ["YAP", "claim_hash", "closed_market", "dispute", "pinned", "propose", "vote", "votes_root", "vworld"]

CLAIM = {"ground": "WRONG_OUTCOME", "reason": "The official source says otherwise."}
EVIDENCE = [{"kind": "NOTE", "text": "Announced."}]


@pytest.fixture
def vworld(db: TestDatabase, app_pool: ConnectionPool) -> Iterator[World]:
    """The shared world plus the vote and evidence routers (the only M1.8 stream-A router that ``ROUTERS`` lacks)."""
    for w in make_world(db, app_pool):
        w.app.include_router(market_votes.router)
        w.app.include_router(market_evidence.router)
        yield w


def closed_market(
    w: World,
    c: Cast,
    *,
    visibility: str = "OPEN",
    reviewer: Any = None,
    resolver: Any = None,
    stakes: bool = True,
    extra: list[tuple[Any, str, int]] | None = None,
) -> core.Market:
    """Bob YES 30 and Carol NO 20 (the independent figures of the tests) plus ``extra`` stakes, then the worker closes
    it."""
    m = make_market(w, c.alice, c.cid, visibility=visibility, reviewer=reviewer, resolver=resolver)
    if stakes:
        place(m, c.bob, "YES", 30 * YAP)
        place(m, c.carol, "NO", 20 * YAP)
    for who, side, amount in extra or []:
        place(m, who, side, amount)
    return close_market(w, m)


def propose(who: Any, m: core.Market, outcome: str = "NO", **extra: Any) -> Any:
    return who.post(f"/api/v1/markets/{m.id}/resolution", {"outcome": outcome, "evidence": EVIDENCE, **extra})


def dispute(who: Any, m: core.Market, **extra: Any) -> Any:
    return who.post(f"/api/v1/markets/{m.id}/disputes", {**CLAIM, **extra})


def vote(who: Any, m: core.Market, choice: str, **kw: Any) -> Any:
    return who.post(f"/api/v1/markets/{m.id}/dispute/votes", {"vote": choice}, **kw)


def pinned(mp: pytest.MonkeyPatch, instant: datetime) -> None:
    """Freeze ``Tx.now`` at ``instant`` (the exact-microsecond boundary tests; end-to-end tests keep seconds)."""
    mp.setattr(Tx, "now", lambda _self: instant)


def claim_hash(w: World, cid: UUID, mid: UUID, claim_user: UUID, *, added_by: str) -> str:
    """The ``claim_hash`` a ``DISPUTE_OPENED``/``DISPUTE_JOINED`` entry must carry, rebuilt from the stored claim with
    ``yapbet_canonical`` (``yapbet.evidence/1`` descriptor of kind ``CLAIM``)."""
    reason, t, salt = w.rows(
        "SELECT c.reason, c.t, c.claim_salt FROM dispute_claim c JOIN dispute d ON d.id = c.dispute_id"
        " WHERE d.market_id = %s AND c.user_id = %s",
        mid,
        claim_user,
    )[0]
    record = build_record(
        "yapbet.evidence/1",
        community_id=str(cid),
        item_type="MARKET",
        item_id=str(mid),
        kind="CLAIM",
        content_sha256=hashlib.sha256(str(reason).encode()).hexdigest(),
        media_type=None,
        added_by=added_by,
        added_at=iso(t),
        salt=bytes(salt).hex(),
    )
    return record_hash(record).hex()


def votes_root(w: World, cid: UUID, mid: UUID, dispute_id: UUID) -> tuple[str, list[dict[str, Any]]]:
    """``votes_root`` and the ``yapbet.vote/1`` records rebuilt from the stored votes in the canonical order."""
    items = []
    for user, choice, t, salt in w.rows(
        "SELECT user_id, vote, t, salt FROM dispute_vote WHERE dispute_id = %s", dispute_id
    ):
        who = next(m for m in w.members.values() if m.user_id == user)
        rec = build_record(
            "yapbet.vote/1",
            community_id=str(cid),
            market_id=str(mid),
            dispute_id=str(dispute_id),
            voter=w.cmid(cid, who),
            vote=choice,
            cast_at=iso(t),
            salt=bytes(salt).hex(),
        )
        items.append((iso(t), w.cmid(cid, who), rec))
    records = [r for _, _, r in sorted(items, key=lambda x: (x[0], x[1]))]
    return merkle_root([record_hash(r) for r in records]).hex(), records


__all__ += ["CLAIM", "EVIDENCE", "advance_to", "cast", "refresh"]
