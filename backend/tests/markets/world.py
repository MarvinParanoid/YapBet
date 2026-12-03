"""Stream F test world (M1.3 contracts §6.4, §10): a migrated database with the chain network, the reserve, the
singleton accounts, the API app on the app pool and helpers for members, communities, funding, the test clock and
the worker's ``advance_due``.

Communities are stream E's (``communities/``). So that F's tests never wait for E, :meth:`World.community` writes a
community as E's ``createCommunity`` + ``acceptInvitation`` leave it — community, policy v1, memberships, ``cmid``
rows and the ``COMMUNITY_CREATED``/``MEMBER_JOINED`` log entries through the shared ``evidence.log.append`` — in one
app-role transaction at the current test-clock time (no backdating, contracts §10). It is a test-only stand-in in
F's own test files (contracts §2.4), never production code.

Each member gets its own ``TestClient`` with a real session (``tests.support.auth.login``) on the same app.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4, uuid7

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg_pool import ConnectionPool
from yapbet_canonical import build_record

from tests.support import factories as f
from tests.support.auth import TestSession, login
from tests.support.testdb import TestDatabase
from yapbet.api.app import create_app
from yapbet.challenges import jobs as challenge_jobs
from yapbet.config import Settings, load_settings
from yapbet.db.tx import transaction
from yapbet.evidence import ids, log
from yapbet.evidence.log_signing import LogSigner
from yapbet.ledger.accounts import bootstrap_singletons
from yapbet.ledger.invariants import violations
from yapbet.markets import jobs as market_jobs
from yapbet.resolution.common import Ctx, member_id

YAP = 1_000_000
DAY = 86400

DEFAULT_POLICY = {
    "min_stake": YAP,  # 1 YAP (contracts §11.2)
    "stake_cap": 1000 * YAP,
    "dispute_window_s": DAY,
    "resolver_may_predict": False,
    "challenges_enabled": True,
}


def iso(value: datetime) -> str:
    return value.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


@dataclass
class Member:
    name: str
    user_id: UUID
    client: TestClient
    session: TestSession

    def post(self, path: str, body: Any = None, *, key: UUID | str | None = None, **headers: str) -> Any:
        kwargs: dict[str, Any] = {"headers": self.session.write_headers(key=key or uuid4(), **headers)}
        if body is not None:
            kwargs["json"] = body
        return self.client.post(path, **kwargs)

    def get(self, path: str, **params: Any) -> Any:
        return self.client.get(path, params=params or None)


@dataclass
class World:
    db: TestDatabase
    pool: ConnectionPool
    owner: Any
    reserve: f.Reserve
    settings: Settings
    signer: LogSigner
    app: FastAPI
    offset: float = 0.0
    members: dict[str, Member] = field(default_factory=dict)
    check_invariants: bool = True

    @property
    def ctx(self) -> Ctx:
        assert self.settings.member_id_key is not None
        return Ctx(self.signer, self.settings.member_id_key)

    def tx(self) -> Any:
        return transaction(self.pool, strict_lock_order=True)

    # --- people and money ----------------------------------------------------------------------------------------
    def member(self, name: str, *, fund: int = 0) -> Member:
        with self.tx() as tx:
            user = f.create_user(tx)
        client = TestClient(self.app, raise_server_exceptions=False)
        m = Member(name, user, client, login(client, self.pool, user))
        self.members[name] = m
        if fund:
            self.fund(m, fund)
        return m

    def second_client(self, m: Member) -> Member:
        """Another session of the same user on its own client (two browser tabs)."""
        client = TestClient(self.app, raise_server_exceptions=False)
        return Member(m.name, m.user_id, client, login(client, self.pool, m.user_id))

    def fund(self, m: Member, amount: int) -> None:
        """A credited deposit (the M1.2 path: chain fact by the 'gateway', DEPOSIT_CREDIT posting)."""
        with self.tx() as tx:
            f.credit_member_deposit(tx, self.owner, self.reserve, m.user_id, amount)

    def balance(self, m: Member) -> int:
        return int(self.scalar("SELECT balance FROM ledger_account WHERE kind = 'MEMBER' AND user_id = %s", m.user_id))

    # --- communities (stand-in for stream E, see the module docstring) --------------------------------------------
    def community(self, owner: Member, others: list[Member], **policy: Any) -> UUID:
        pol = {**DEFAULT_POLICY, **policy}
        cid = uuid7()
        key = self.settings.member_id_key
        with self.tx() as tx:
            now: datetime = tx.now()
            tx.execute(
                """INSERT INTO community (id, name, house_rules, language, created_by_user_id, created_at)
                   VALUES (%s, %s, %s, 'en', %s, %s)""",
                (cid, f"Community {str(cid)[-6:]}", json.dumps(["Be kind"]), owner.user_id, now),
            )
            tx.execute(
                """INSERT INTO community_policy (community_id, version, min_stake, stake_cap, dispute_window_s,
                          resolver_may_predict, challenges_enabled, created_by_user_id, created_at)
                   VALUES (%s, 1, %s, %s, %s, %s, %s, %s, %s)""",
                (
                    cid,
                    pol["min_stake"],
                    pol["stake_cap"],
                    pol["dispute_window_s"],
                    pol["resolver_may_predict"],
                    pol["challenges_enabled"],
                    owner.user_id,
                    now,
                ),
            )
            policy_record = build_record(
                "yapbet.policy/1",
                community_id=str(cid),
                policy_version="1",
                min_stake=str(pol["min_stake"]),
                stake_cap=str(pol["stake_cap"]),
                dispute_window_seconds=str(pol["dispute_window_s"]),
                resolver_may_predict=pol["resolver_may_predict"],
                subject_may_predict=False,
                default_visibility="OPEN",
                members_may_invite=False,
                challenges_enabled=pol["challenges_enabled"],
                member_markets_allowed=True,
                effective_at=iso(now),
            )
            for i, m in enumerate([owner, *others]):
                role = "OWNER" if i == 0 else "MEMBER"
                tx.execute(
                    "INSERT INTO membership (community_id, user_id, role, status, joined_at) VALUES (%s, %s, %s, 'ACTIVE', %s)",
                    (cid, m.user_id, role, now),
                )
                c = ids.cmid(key, cid, m.user_id)
                tx.execute(
                    """INSERT INTO membership_cmid (community_id, user_id, key_version, cmid, created_at)
                       VALUES (%s, %s, 1, %s, %s)""",
                    (cid, m.user_id, c, now),
                )
                if i == 0:
                    log.append(
                        tx,
                        self.signer,
                        community_id=cid,
                        entry_type="COMMUNITY_CREATED",
                        source_id=cid,
                        payload={
                            "owner": c,
                            "operator_id": self.settings.operator_id,
                            "key_id": self.signer.key_id,
                            "policy": policy_record,
                        },
                    )
                log.append(
                    tx,
                    self.signer,
                    community_id=cid,
                    entry_type="MEMBER_JOINED",
                    source_id=uuid7(),
                    payload={"member": c, "role": role, "invitation_id": None},
                )
        return cid

    def join(self, cid: UUID, m: Member) -> None:
        """A later join (E's ``acceptInvitation`` stand-in): membership, ``cmid`` and ``MEMBER_JOINED``."""
        c = self.cmid(cid, m)
        with self.tx() as tx:
            now = tx.now()
            tx.execute(
                "INSERT INTO membership (community_id, user_id, role, status, joined_at) VALUES (%s, %s, 'MEMBER', 'ACTIVE', %s)",
                (cid, m.user_id, now),
            )
            tx.execute(
                "INSERT INTO membership_cmid (community_id, user_id, key_version, cmid, created_at) VALUES (%s, %s, 1, %s, %s)",
                (cid, m.user_id, c, now),
            )
            log.append(
                tx,
                self.signer,
                community_id=cid,
                entry_type="MEMBER_JOINED",
                source_id=uuid7(),
                payload={"member": c, "role": "MEMBER", "invitation_id": None},
            )

    def member_id(self, cid: UUID, m: Member) -> str:
        assert self.settings.member_id_key is not None
        return str(member_id(self.settings.member_id_key, cid, m.user_id))

    def cmid(self, cid: UUID, m: Member) -> str:
        return ids.cmid(self.settings.member_id_key, cid, m.user_id)

    # --- time and the worker ------------------------------------------------------------------------------------------
    def now(self) -> datetime:
        value = self.scalar("SELECT yb_now()")
        assert isinstance(value, datetime)
        return value

    def advance_clock(self, seconds: float) -> None:
        """Move the test clock forward (offsets only grow, contracts §10)."""
        self.offset += seconds
        self.db.set_clock_offset(self.offset)

    def run_worker(self) -> int:
        """The worker's ``advance_due`` for markets and challenges (wired by stream G)."""
        changed = market_jobs.run_once(self.pool, self.ctx, strict_lock_order=True)
        return changed + challenge_jobs.run_once(self.pool, self.ctx, strict_lock_order=True)

    # --- reads -----------------------------------------------------------------------------------------------------------
    def scalar(self, query: str, *params: Any) -> Any:
        with self.pool.connection() as conn:
            row = conn.execute(query, params).fetchone()  # type: ignore[arg-type]
        return None if row is None else row[0]

    def rows(self, query: str, *params: Any) -> list[tuple[Any, ...]]:
        with self.pool.connection() as conn:
            return conn.execute(query, params).fetchall()  # type: ignore[arg-type]

    def postings(
        self, *, market_id: UUID | None = None, challenge_id: UUID | None = None
    ) -> list[tuple[str, dict[str, int]]]:
        """Postings of an item in order: ``(kind, {account label: amount})`` with labels ``escrow`` or a member
        name — compared entry by entry with the expected figures."""
        names = {m.user_id: m.name for m in self.members.values()}
        rows = self.rows(
            """SELECT p.id, p.kind, a.kind, a.user_id, e.amount FROM posting p
                 JOIN entry e ON e.posting_id = p.id JOIN ledger_account a ON a.id = e.account_id
                WHERE p.market_id = %s OR p.challenge_id = %s ORDER BY p.t, p.id""",
            market_id,
            challenge_id,
        )
        out: dict[UUID, tuple[str, dict[str, int]]] = {}
        for pid, kind, akind, user, amount in rows:
            entry = out.setdefault(pid, (str(kind), {}))
            label = "escrow" if akind in ("MARKET_ESCROW", "CHALLENGE_ESCROW") else names.get(user, str(user))
            entry[1][label] = int(amount)
        return list(out.values())

    def assert_invariants(self) -> None:
        with self.pool.connection() as conn, conn.transaction():
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            found = violations(conn)
        assert found == {}, f"invariant violations: {found}"


def make_world(db: TestDatabase, app_pool: ConnectionPool) -> Iterator[World]:
    owner = db.owner()
    reserve = f.setup_chain(owner)
    with transaction(app_pool, strict_lock_order=True) as tx:
        bootstrap_singletons(tx)
    settings = load_settings(db.env())
    app = create_app(settings, pool=app_pool)
    w = World(db, app_pool, owner, reserve, settings, db.cluster.log_signer(), app)
    try:
        yield w
        if w.check_invariants:
            w.assert_invariants()
    finally:
        owner.close()


@pytest.fixture
def world(db: TestDatabase, app_pool: ConnectionPool) -> Iterator[World]:
    yield from make_world(db, app_pool)


def code(resp: Any) -> str:
    return str(resp.json().get("code"))


def market_body(
    w: World,
    cid: UUID,
    *,
    close_in: float = 20 * 60,
    reviewer: Member | None = None,
    resolver: Member | None = None,
    **extra: Any,
) -> dict[str, Any]:
    close_at = w.now() + timedelta(seconds=close_in)
    body = {
        "question": "Will the test pass this time?",
        "yes_criteria": "The suite is green.",
        "source": "CI output",
        "close_at": iso(close_at),
        "resolve_by": iso(close_at + timedelta(days=2)),
        "ambiguity_rule": "INVALID",
        "prohibited_categories_confirmed": True,
        "influence_declaration": "NO",  # D76: the creator's declaration (createMarket refuses a missing one)
    }
    if reviewer is not None:
        body["reviewer_member_id"] = w.member_id(cid, reviewer)
    if resolver is not None:
        body["resolver_member_id"] = w.member_id(cid, resolver)
    body.update(extra)
    return body
