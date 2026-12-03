"""Stream C (M1.8) test support: the world with the stream C routers mounted (``api/routes/__init__.py`` is the
integrator's, contracts §2.3), staff sessions, and scenario builders over the real operations."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from uuid import UUID

from fastapi import FastAPI
from psycopg_pool import ConnectionPool

from tests.markets.a_support import Staff
from tests.markets.s0_support import YAP, Cast, cast, close_market, make_market, place, refresh
from tests.markets.world import Member, World, make_world
from tests.support.testdb import TestDatabase
from yapbet.api.routes import notifications, reports, staff_reveal, tasks

__all__ = ["YAP", "Cast", "Staff", "cast", "close_market", "make_market", "mount", "place", "refresh", "stream_c_world"]


def mount(app: FastAPI) -> None:
    """What the integrator wires into ``ROUTERS``: the four stream C routers."""
    for router in (reports.router, tasks.router, notifications.router, staff_reveal.router):
        app.include_router(router)


def stream_c_world(db: TestDatabase, app_pool: ConnectionPool) -> Iterator[World]:
    for w in make_world(db, app_pool):
        mount(w.app)
        yield w


def report(m: Member, cid: UUID, target_type: str, target_id: Any, category: str = "HARASSMENT", **extra: Any) -> Any:
    return m.post(
        f"/api/v1/communities/{cid}/reports",
        {"target": {"type": target_type, "id": str(target_id)}, "category": category, **extra},
    )


def decide(staff: Staff, report_id: Any, action: str = "DISMISS", reason: str = "reviewed by staff", **kw: Any) -> Any:
    return staff.post(f"/api/v1/staff/reports/{report_id}/decision", {"action": action, "reason": reason, **kw})


def comment(m: Member, market_id: Any, text: str = "this is a comment") -> str:
    r = m.post(f"/api/v1/markets/{market_id}/comments", {"text": text})
    assert r.status_code == 201, r.text
    return str(r.json()["data"]["comment_id"])


def propose(m: Member, market_id: Any, outcome: str = "NO") -> Any:
    return m.post(
        f"/api/v1/markets/{market_id}/resolution",
        {"outcome": outcome, "evidence": [{"kind": "NOTE", "text": "Announced."}]},
    )


def disputed(w: World, c: Cast, *, reviewer: Member | None = None, visibility: str = "OPEN") -> Any:
    """Bob YES 30, Carol NO 20; Alice (resolver) proposes NO; Bob disputes (reviewer decides, else the vote opens)."""
    m = make_market(w, c.alice, c.cid, reviewer=reviewer, visibility=visibility)
    place(m, c.bob, "YES", 30 * YAP)
    place(m, c.carol, "NO", 20 * YAP)
    close_market(w, m)
    assert propose(c.alice, m.id).status_code == 201
    resp = c.bob.post(f"/api/v1/markets/{m.id}/disputes", {"ground": "WRONG_OUTCOME", "reason": "The source says so."})
    assert resp.status_code == 201, resp.text
    return refresh(w, m)


def evidence_id_of(w: World, market_id: Any) -> UUID:
    return UUID(str(w.scalar(
        "SELECT e.id FROM evidence_item e JOIN resolution r ON r.id = e.resolution_id WHERE r.market_id = %s", market_id
    )))  # fmt: skip
