"""Stream B test helpers (M1.5): requests with ``If-Match`` and any method, and lock-wait detection for the
concurrency cases. (The CR-B3 contract-check exception and the CR-B1 stand-in were removed at integration: the
OpenAPI ``closeCommunity`` 409 lists ``INVALID_STATE`` and ``evidence.log.sign_missing_head`` exists.) Nothing here
writes a domain row."""

from __future__ import annotations

import time
import uuid
from typing import Any
from uuid import UUID


def send(m: Any, method: str, path: str, body: Any = None, *, key: UUID | bool | None = True,
         if_match: str | None = None) -> Any:  # fmt: skip
    """A state-changing request of a member/staff of either test world (``m.client`` + its CSRF headers)."""
    k = uuid.uuid4() if key is True else (None if key is False else key)
    extra = {} if if_match is None else {"If-Match": if_match}
    # tests.markets.world.Member has a session; tests.identity.flows.Member builds its own headers
    headers = m.session.write_headers(key=k, **extra) if hasattr(m, "session") else m.headers(k, **extra)
    kwargs: dict[str, Any] = {"headers": headers}
    if body is not None:
        kwargs["json"] = body
    return m.client.request(method, path, **kwargs)


def etag(m: Any, community_id: UUID) -> str:
    r = m.client.get(f"/api/v1/communities/{community_id}")
    assert r.status_code == 200, r.text
    return str(r.headers["ETag"])


def wait_for_lock_waiter(db: Any, *, timeout: float = 4.0) -> None:
    """Block until some backend of the test database waits on a lock (``wait_event_type = 'Lock'``): proof that the
    second actor of a race is really queued behind the first one's lock. Reads ``pg_stat_activity`` as the cluster
    superuser (the application roles cannot see each other's wait events). ``timeout`` stays below the pools'
    5 s ``lock_timeout``."""
    deadline = time.monotonic() + timeout
    with db.admin() as conn:
        conn.autocommit = True
        while time.monotonic() < deadline:
            row = conn.execute(
                "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock' AND datname = %s", (db.name,)
            ).fetchone()
            if row is not None and int(row[0]) > 0:
                return
            time.sleep(0.02)
    raise AssertionError("no backend waited for the lock")
