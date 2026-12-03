"""Stream A (M1.7) test helpers: communities of 3-8 funded members, challenge requests without asserting the status,
the preferences router mounted on the test app (the integrator wires it into ``ROUTERS`` later), byte comparison of
responses, lock-wait helpers re-exported from the M1.6 tests, and independent reference arithmetic. Test-only."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from psycopg_pool import ConnectionPool
from yapbet_canonical import parse_canonical_value

from tests.challenges.test_f_challenges import accept, challenge_body, create
from tests.communities.b_support import wait_for_lock_waiter
from tests.markets.a_support import Staff, decide, hold_open, in_thread, log_count, problem
from tests.markets.world import YAP, Member, World, code, make_world
from tests.support.testdb import TestDatabase
from yapbet.api.routes import challenge_preferences

__all__ = [
    "YAP",
    "Member",
    "Staff",
    "World",
    "accept",
    "aworld",
    "body",
    "challenge_body",
    "code",
    "create",
    "decide",
    "hold_open",
    "in_thread",
    "log_count",
    "matched",
    "norm",
    "post",
    "prefs_get",
    "prefs_put",
    "problem",
    "receipt_of",
    "setup",
    "status_of",
    "wait_for_lock_waiter",
]

NAMES = ("Alice", "Bob", "Carol", "Dave", "Erin", "Frank", "Grace", "Heidi")
STRIP = ("request_id", "instance", "server_time")


@pytest.fixture
def aworld(db: TestDatabase, app_pool: ConnectionPool) -> Iterator[World]:
    """The M1.6/M1.7 test world with the stream-A preferences router mounted (not yet in ``ROUTERS``)."""
    for w in make_world(db, app_pool):
        if not any(getattr(r, "path", "").endswith("/me/challenge-preferences") for r in w.app.routes):
            w.app.include_router(challenge_preferences.router)
        yield w


def setup(w: World, n: int = 5, *, fund: int = 100 * YAP, **policy: Any) -> tuple[list[Member], UUID]:
    """``n`` funded members (Alice owns the community) and the community."""
    people = [w.member(name, fund=fund) for name in NAMES[:n]]
    return people, w.community(people[0], people[1:], **policy)


def matched(a: int, c: int, f: int) -> int:
    """Reference ``A = floor(a·F/c)``, recomputed in the test (never production arithmetic, D91)."""
    return (a * f) // c


def body(w: World, cid: UUID, opponent: Member, **kw: Any) -> dict[str, Any]:
    return challenge_body(w, cid, opponent, **{"a": YAP, "c": YAP, **kw})


def post(m: Member, w: World, cid: UUID, opponent: Member, **kw: Any) -> Any:
    """``createChallenge`` without asserting the status."""
    key = kw.pop("key", None)
    return m.post(f"/api/v1/communities/{cid}/challenges", body(w, cid, opponent, **kw), key=key)


def norm(resp: Any) -> tuple[int, dict[str, Any], dict[str, str]]:
    """Status, body and headers without the per-request fields (request id, instance, server time, dates)."""
    data = {k: v for k, v in resp.json().items() if k not in STRIP}
    headers = {k.lower(): v for k, v in resp.headers.items() if k.lower() not in ("x-request-id", "date")}
    return resp.status_code, data, headers


def prefs_get(m: Member, cid: UUID) -> Any:
    return m.get(f"/api/v1/communities/{cid}/me/challenge-preferences")


def prefs_put(
    m: Member, cid: UUID, accepting: bool = True, blocked: list[str] | None = None, *, key: Any = True
) -> Any:
    headers = m.session.write_headers(key=uuid4() if key is True else key)
    return m.client.put(
        f"/api/v1/communities/{cid}/me/challenge-preferences",
        json={"accepting_challenges": accepting, "blocked_member_ids": blocked or []},
        headers=headers,
    )


def status_of(w: World, chid: str) -> str:
    return str(w.scalar("SELECT status FROM challenge WHERE id = %s", UUID(chid)))


def receipt_of(w: World, user: Member, chid: str, source: str | None = None) -> dict[str, Any]:
    """The decoded ``yapbet.receipt/1`` record of ``user`` for the challenge (the recipient's own copy)."""
    rows = w.rows("SELECT body FROM receipt WHERE user_id = %s AND source_id = %s", user.user_id, UUID(source or chid))
    assert len(rows) == 1, rows
    rec = parse_canonical_value(bytes(rows[0][0]))
    assert isinstance(rec, dict)
    return rec


def at(w: World) -> datetime:
    return w.now()
