"""Test double for authentication (M1.3 integration contracts §6.4): a real session row for a user, without the email
login flow (stream E), so endpoint tests of every stream can authenticate from day one.

    session = login(client, app_pool, user_id)          # sets __Host-yb_session on the TestClient
    client.post(url, json=body, headers=session.write_headers(key=uuid4()))

The session is created by the production primitive ``identity.sessions.create_session`` with the app's ``k_session``,
so ``resolve``, CSRF, expiry and revocation behave exactly as for an E login. To make the authentication stale (for
``STEP_UP_REQUIRED``) or the session expire, advance the test clock (``TestDatabase.set_clock_offset``) — never edit
session timestamps (contracts §10).
"""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from fastapi.testclient import TestClient
from psycopg_pool import ConnectionPool

from yapbet.api.auth import CSRF_HEADER, SESSION_COOKIE
from yapbet.config import Settings
from yapbet.db.tx import transaction
from yapbet.identity.sessions import AuthMethod, NewSession, create_session


@dataclass(frozen=True)
class TestSession:
    __test__ = False

    session: NewSession
    origin: str

    @property
    def cookies(self) -> dict[str, str]:
        return {SESSION_COOKIE: self.session.token}

    def write_headers(self, *, key: UUID | str | None = None, **extra: str) -> dict[str, str]:
        """Origin + CSRF (+ ``Idempotency-Key``) for a state-changing request."""
        headers = {CSRF_HEADER: self.session.csrf_token, "Origin": self.origin, **extra}
        if key is not None:
            headers["Idempotency-Key"] = str(key)
        return headers


def new_session(pool: ConnectionPool, settings: Settings, user_id: UUID) -> TestSession:
    with transaction(pool, strict_lock_order=True) as tx:
        created = create_session(tx, settings.session_key, user_id=user_id, auth_method=AuthMethod.EMAIL_CODE)
    return TestSession(created, settings.app_origin)


def login(client: TestClient, pool: ConnectionPool, user_id: UUID) -> TestSession:
    """A session for ``user_id`` on ``client`` (the cookie is set on the client)."""
    settings: Settings = client.app.state.settings  # type: ignore[attr-defined]
    session = new_session(pool, settings, user_id)
    client.cookies.set(SESSION_COOKIE, session.session.token)
    return session
