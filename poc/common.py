"""EXPERIMENTAL (standalone migration PoC): environment, standalone world and the experimental issuance helper.

Runs on the backend virtualenv (``cd backend && uv run python ../poc/run_poc.py``). Reuses the backend's own test
support (cluster, template database, ``World``) so that every state the PoC creates goes through service code.
"""

from __future__ import annotations

import os
import sys
import uuid
from pathlib import Path
from typing import Any
from uuid import UUID

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "backend"))
sys.path.insert(0, str(REPO))

from tests.markets.world import World  # noqa: E402
from tests.support import factories as f  # noqa: E402
from tests.support.testdb import Cluster, TestDatabase, make_cluster, unique_name  # noqa: E402
from yapbet.audit import events  # noqa: E402
from yapbet.config import load_settings  # noqa: E402
from yapbet.api.app import create_app  # noqa: E402
from yapbet.db.pool import open_pool  # noqa: E402
from yapbet.db.tx import Tx, transaction  # noqa: E402
from yapbet.ledger import naming  # noqa: E402
from yapbet.ledger._support import account, require_amount, require_operator, require_reason  # noqa: E402
from yapbet.ledger.accounts import bootstrap_singletons  # noqa: E402
from yapbet.ledger.contracts import AccountKind, PostingKind  # noqa: E402
from yapbet.ledger.posting import Entry, PostingResult, create_account, lock_accounts, post  # noqa: E402

YAP = 1_000_000
PG_URL = os.environ.get("YAPBET_TEST_PG_URL", "postgresql://postgres:yapbet-test-superuser@127.0.0.1:55433/postgres")


def make_env(secrets_dir: Path) -> Cluster:
    return make_cluster(PG_URL, secrets_dir)


def template(cluster: Cluster, name: str) -> None:
    """A database migrated to head (incl. the experimental revision 0099) with the test clock and the log key."""
    cluster.create_database(name)
    cluster.bootstrap(name)
    cluster.migrate(name)
    cluster.install_test_objects(name)


def experimental_issue(tx: Tx, *, target: AccountKind, amount: int, actor: UUID, reason: str) -> PostingResult:
    """EXPERIMENTAL stand-in for the Standalone ``ISSUANCE_FUNDING`` service: contra account to grant budget or equity."""
    require_amount(amount)
    require_reason(reason)
    require_operator(tx, actor)
    iss, tgt = create_account(tx, AccountKind.ISSUANCE), account(tx, target)
    lock_accounts(tx, (iss, tgt))
    res = post(tx, PostingKind.ISSUANCE_FUNDING, f"issuance:{uuid.uuid4()}", [Entry(iss, -amount), Entry(tgt, amount)],
               actor_user_id=actor, reason=reason)  # fmt: skip
    events.append(tx, actor_kind="STAFF", actor_id=actor, action="LEDGER_ISSUANCE", target_type="posting",
                  target_id=res.id, reason=reason, details={"to": target.value, "amount": str(amount)})  # fmt: skip
    return res


def experimental_retire(tx: Tx, *, source: AccountKind, amount: int, actor: UUID, reason: str) -> PostingResult:
    """EXPERIMENTAL ``ISSUANCE_RETIREMENT`` (design D1-a): operator account back to the contra account."""
    require_amount(amount)
    require_reason(reason)
    require_operator(tx, actor)
    iss, src = create_account(tx, AccountKind.ISSUANCE), account(tx, source)
    lock_accounts(tx, (iss, src))
    res = post(tx, PostingKind.ISSUANCE_RETIREMENT, f"retire:{source.value}:{amount}", [Entry(src, -amount), Entry(iss, amount)],
               actor_user_id=actor, reason=reason)  # fmt: skip
    if res.created:
        events.append(tx, actor_kind="STAFF", actor_id=actor, action="LEDGER_ISSUANCE_RETIREMENT",
                      target_type="posting", target_id=res.id, reason=reason,
                      details={"from": source.value, "amount": str(amount)})  # fmt: skip
    return res


def standalone_world(cluster: Cluster, dbname: str) -> World:
    """A World without a chain: singletons + ISSUANCE + the INIT mode row (STANDALONE)."""
    db = TestDatabase(cluster, dbname)
    pool = open_pool(db.target("app"), max_size=20, wait=True)
    owner = db.owner()
    with transaction(pool, strict_lock_order=True) as tx:
        bootstrap_singletons(tx)
        create_account(tx, AccountKind.ISSUANCE)
    owner.execute("INSERT INTO yapbet.deployment_mode_event (kind, to_mode, economy_id) VALUES ('INIT','STANDALONE',%s)",
                  (uuid.uuid4(),))  # fmt: skip
    settings = load_settings(db.env())
    app = create_app(settings, pool=pool)
    reserve = f.Reserve(hot="", cold="", anchor="")  # no chain in STANDALONE
    return World(db, pool, owner, reserve, settings, cluster.log_signer(), app)


def reopen_world(cluster: Cluster, dbname: str, offset: float = 0.0) -> World:
    """A World on an existing (cloned) standalone or migrated database."""
    db = TestDatabase(cluster, dbname)
    pool = open_pool(db.target("app"), max_size=20, wait=True)
    owner = db.owner()
    settings = load_settings(db.env())
    app = create_app(settings, pool=pool)
    row = owner.execute('SELECT extract(epoch FROM "offset") FROM yapbet.test_clock WHERE id = 1').fetchone()
    w = World(db, pool, owner, f.Reserve(hot="", cold="", anchor=""), settings, cluster.log_signer(), app)
    w.offset = float(row[0]) if row else offset
    return w


def close_world(w: World) -> None:
    w.pool.close()
    w.owner.close()


def one(w: World, sql: str, *params: Any) -> Any:
    return w.scalar(sql, *params)
