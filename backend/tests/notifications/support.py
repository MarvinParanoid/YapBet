"""Stream C (M1.8) notification and task test support: scenarios over the real operations and notification readers."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

from tests.markets.s0_support import YAP, Cast, advance_to, cast, close_market, make_market, place, refresh, status
from tests.markets.world import Member, World
from tests.moderation.support import disputed, propose

__all__ = ["YAP", "Cast", "cast", "disputed", "make_market", "notes", "place", "propose", "settled", "tasks"]


def settled(w: World, c: Cast, *, visibility: str, positions: list[tuple[Member, str, int]]) -> Any:
    """A market with ``positions``, proposed (Alice resolves) and settled by the silence of the dispute window (M12)."""
    m = make_market(w, c.alice, c.cid, visibility=visibility)
    for who, side, amount in positions:
        place(m, who, side, amount)
    close_market(w, m)
    resp = propose(c.alice, m.id, "YES")
    assert resp.status_code == 201, resp.text
    p = refresh(w, m)
    advance_to(w, w.scalar("SELECT window_ends_at FROM resolution WHERE market_id = %s", m.id), 2)
    w.run_worker()
    assert status(w, p) == "SETTLED"
    return refresh(w, m)


def notes(w: World, user: Member | UUID, kind: str | None = None) -> list[dict[str, Any]]:
    uid = user.user_id if isinstance(user, Member) else user
    got = w.rows(
        "SELECT kind, payload, community_id, dedupe_key FROM notification WHERE user_id = %s"
        " AND (%s::text IS NULL OR kind = %s) ORDER BY created_at, id",
        uid, kind, kind,
    )  # fmt: skip
    return [{"kind": k, "payload": p, "community_id": c, "key": d} for k, p, c, d in got]


def tasks(m: Member, **params: Any) -> list[dict[str, Any]]:
    r = m.get("/api/v1/users/me/tasks", **params)
    assert r.status_code == 200, r.text
    out: list[dict[str, Any]] = r.json()["data"]
    return out


def blob(value: Any) -> str:
    return json.dumps(value, default=str)
