"""Stream E test helpers (M1.3): the API with real sessions, members created through the public sign-up flow (codes
read from the development mail sink), communities, invitations, a funded grant budget, withdrawal addresses and the
test clock. Import the fixtures into a test module with ``from tests.identity.flows import *  # noqa: F403``.

Nothing here writes a domain row with SQL: users, communities, memberships, grants and withdrawals are created through
the API; only the parts that belong to other processes are stood in for — the chain facts and the grant-budget
funding (the gateway's and the deposit ingestion's rows, as the M1.2 ledger tests do) and freeze flags (owner role).
The ledger invariants (ACC-*) are checked at teardown.
"""

from __future__ import annotations

import secrets
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg_pool import ConnectionPool

from tests.ledger import fixtures as fx
from tests.support import factories as f
from tests.support import mail
from tests.support.testdb import TestDatabase
from yapbet.api.app import create_app
from yapbet.config import Settings, load_settings
from yapbet.db.tx import transaction
from yapbet.ledger import boundary, grants
from yapbet.ledger.accounts import bootstrap_singletons
from yapbet.ledger.contracts import AccountKind
from yapbet.ledger.invariants import violations

ORIGIN = "https://yapbet.test"
YAP = 1_000_000
HOUR = 3600.0
DAY = 86_400.0


@dataclass
class Clock:
    """The test clock (contracts §10): offsets only grow within a test."""

    db: TestDatabase
    offset: float = 0.0

    def advance(self, seconds: float) -> None:
        self.offset += seconds
        self.db.set_clock_offset(self.offset)


@dataclass
class Member:
    """A signed-in browser: its own cookie jar, the CSRF token of its current session."""

    client: TestClient
    user_id: UUID
    email: str
    csrf: str
    keys: list[UUID] = field(default_factory=list)

    def headers(self, key: UUID | None = None, **extra: str) -> dict[str, str]:
        out = {"Origin": ORIGIN, "X-CSRF-Token": self.csrf, **extra}
        if key is not None:
            out["Idempotency-Key"] = str(key)
        return out

    def post(self, url: str, json: Any = None, *, key: UUID | bool | None = True, **extra: str) -> httpx.Response:
        k = uuid4() if key is True else (None if key is False else key)
        if isinstance(k, UUID):
            self.keys.append(k)
        r: httpx.Response = self.client.post(url, json=json, headers=self.headers(k, **extra))
        return r

    def get(self, url: str, **params: Any) -> httpx.Response:
        r: httpx.Response = self.client.get(url, params=params or None)
        return r


@dataclass
class World:
    db: TestDatabase
    pool: ConnectionPool
    app: FastAPI
    settings: Settings
    owner: Any
    reserve: f.Reserve
    chain: fx.Chain
    accounts: dict[AccountKind, UUID]
    operator: UUID
    clock: Clock
    check_invariants_at_teardown: bool = True

    def client(self) -> TestClient:
        return TestClient(self.app, base_url=ORIGIN)

    def scalar(self, query: str, params: Any = None) -> Any:
        with self.pool.connection() as conn:
            row = conn.execute(query, params).fetchone()
        return None if row is None else row[0]

    def code(self, email: str, template: str | None = None) -> str:
        with self.pool.connection() as conn:
            return mail.latest_code(conn, to=email, template=template)

    # --- other processes' rows (stand-ins) ----------------------------------------------------------------------

    def fund_grant_budget(self, amount: int) -> None:
        """A grant-budget funding arrival (deposit ingestion, M1.2 stream C), as the ledger tests post it."""
        tid = self.chain.inbound("faucet", "hot", amount)
        with transaction(self.pool, strict_lock_order=True) as tx:
            did = fx.deposit(tx, tid, purpose="GRANT_BUDGET", status="CREDITED")
            boundary.post_deposit_funding(tx, did)

    def publish_grant_policy(self, **kw: Any) -> None:
        with transaction(self.pool, strict_lock_order=True) as tx:
            grants.publish_grant_policy(tx, created_by_user_id=self.operator, **kw)

    def credit_deposit(self, user_id: UUID, amount: int) -> None:
        """A member deposit credited by the deposit ingestion (M1.2 stream C stand-in)."""
        with transaction(self.pool, strict_lock_order=True) as tx:
            f.credit_member_deposit(tx, self.owner, self.reserve, user_id, amount)

    def set_flag(self, name: str, active: bool) -> None:
        self.owner.execute(
            """INSERT INTO yapbet.system_flag (name, active, reason, cause, set_by)
               VALUES (%s, %s, 'test', 'MANUAL', 'test')
               ON CONFLICT (name) DO UPDATE SET active = EXCLUDED.active""",
            (name, active),
        )

    def balance(self, user_id: UUID) -> int:
        return int(self.scalar("SELECT balance FROM ledger_account WHERE kind = 'MEMBER' AND user_id = %s", (user_id,)))

    # --- flows through the public API ---------------------------------------------------------------------------

    def sign_up(self, name: str | None = None, *, email: str | None = None) -> Member:
        client = self.client()
        address = email or f"{secrets.token_hex(6)}@example.org"
        r = client.post("/api/v1/auth/login-requests", json={"email": address, "locale": "en"},
                        headers={"Origin": ORIGIN})  # fmt: skip
        assert r.status_code == 202, r.text
        r = client.post("/api/v1/auth/login-requests/verify", json={"code": self.code(address)},
                        headers={"Origin": ORIGIN})  # fmt: skip
        assert r.status_code == 200 and r.json()["data"]["status"] == "SIGNUP_REQUIRED", r.text
        ticket = r.json()["data"]["signup_ticket"]
        r = client.post(
            "/api/v1/auth/signup",
            json={"signup_ticket": ticket, "display_name": name or "Member", "locale": "en", "age_confirmed": True,
                  "terms_version": "2026-12"},
            headers={"Origin": ORIGIN},
        )  # fmt: skip
        assert r.status_code == 201, r.text
        data = r.json()["data"]
        return Member(client, UUID(data["user"]["user_id"]), address, data["csrf_token"])

    def log_in(self, email: str) -> Member:
        client = self.client()
        r = client.post("/api/v1/auth/login-requests", json={"email": email}, headers={"Origin": ORIGIN})
        assert r.status_code == 202, r.text
        r = client.post("/api/v1/auth/login-requests/verify", json={"code": self.code(email)},
                        headers={"Origin": ORIGIN})  # fmt: skip
        assert r.status_code == 200 and r.json()["data"]["status"] == "SIGNED_IN", r.text
        data = r.json()["data"]["session"]
        return Member(client, UUID(data["user"]["user_id"]), email, data["csrf_token"])

    def step_up(self, m: Member) -> None:
        r = m.post("/api/v1/auth/step-up/email-code", key=False)
        assert r.status_code == 202, r.text
        r = m.post("/api/v1/auth/step-up/email-code/verify", {"code": self.code(m.email, "step_up_code")}, key=False)
        assert r.status_code == 200, r.text
        s = m.client.get("/api/v1/auth/session")
        assert s.status_code == 200, s.text
        m.csrf = s.json()["data"]["csrf_token"]

    def create_community(self, m: Member, name: str = "Friends", **extra: Any) -> UUID:
        r = m.post("/api/v1/communities", {"name": name, "locale": "en", **extra})
        assert r.status_code == 201, r.text
        return UUID(r.json()["data"]["community_id"])

    def invite(self, m: Member, community_id: UUID, **body: Any) -> str:
        r = m.post(f"/api/v1/communities/{community_id}/invitations", body)
        assert r.status_code == 201, r.text
        return str(r.json()["data"]["code"])

    def join(self, m: Member, code: str) -> httpx.Response:
        return m.post(f"/api/v1/invitations/{code}/join", {"house_rules_version": 1})

    def grant_ready_community(self, owner: Member) -> UUID:
        """A community old enough for grants, with an owner old enough to invite (SEC-GR3): +7 days."""
        cid = self.create_community(owner)
        self.clock.advance(7 * DAY + 1)
        return cid

    def add_address(self, m: Member, address: str | None = None) -> UUID:
        r = m.post("/api/v1/users/me/wallet/addresses", {"address": address or f.tyap_address(), "label": "cli"})
        assert r.status_code == 201, r.text
        return UUID(r.json()["data"]["address_id"])


@pytest.fixture
def settings(db: TestDatabase) -> Settings:
    return load_settings(db.env())


@pytest.fixture
def world(db: TestDatabase, app_pool: ConnectionPool, settings: Settings) -> Iterator[World]:
    owner = db.owner()
    reserve = f.setup_chain(owner)
    with transaction(app_pool, strict_lock_order=True) as tx:
        accounts = bootstrap_singletons(tx)
        operator = f.create_staff(tx)
    app = create_app(settings, pool=app_pool)
    w = World(db, app_pool, app, settings, owner, reserve, fx.Chain(owner, reserve), accounts, operator, Clock(db))
    try:
        yield w
        if w.check_invariants_at_teardown:
            with app_pool.connection() as conn, conn.transaction():
                conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                found = violations(conn)
            assert found == {}, f"invariant violations at teardown: {found}"
    finally:
        owner.close()


def problem(r: httpx.Response, status: int, code: str) -> dict[str, Any]:
    assert r.status_code == status, r.text
    body: dict[str, Any] = r.json()
    assert body["code"] == code, body
    return body


def without_volatile(body: dict[str, Any]) -> dict[str, Any]:
    """A problem body without the per-request fields (api.md §8.2: byte-identical but for request id and time)."""
    return {k: v for k, v in body.items() if k not in ("request_id", "instance", "server_time")}
