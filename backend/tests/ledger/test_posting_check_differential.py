"""BACKED is proven unchanged by revision 0012 (decision D120; docs/spec/standalone-contract.md §3).

``posting_check`` is one PL/pgSQL function, replaced as a whole by 0012. The "additive branch" is therefore not a
textual fact, and is proven three ways:

1. **Golden text.** The pre-existing body (revision 0003, frozen forever) has a recorded SHA-256, and the live function
   equals that body with exactly the four specified edits applied: the declarations, the mode preamble, the
   ``ISSUANCE_FUNDING`` shape and the ``ISSUANCE_FUNDING`` fact branch. Nothing else differs.
2. **Differential run.** The same battery of postings (every existing kind over every ordered pair of accounts plus the
   multi-entry shapes) runs against two identical YAPCHAIN_BACKED databases, one with the new function and one with the
   old body restored; the outcome (committed or refused, and the refusal message) must be identical for every posting.
3. **The invariant queries.** ``QUERIES`` is byte-for-byte unchanged (a golden hash of every query text).
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any
from uuid import uuid7

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from tests.ledger import fixtures as fx
from tests.ledger.conftest import World
from tests.ledger.test_ledger_shapes import build_refs, references
from tests.support import factories as f
from tests.support.testdb import Cluster, TestDatabase
from yapbet.db.pool import open_pool
from yapbet.db.tx import transaction
from yapbet.ledger.accounts import bootstrap_singletons
from yapbet.ledger.contracts import AccountKind, PostingKind
from yapbet.ledger.invariants import QUERIES

pytestmark = pytest.mark.db

SQL_DIR = Path(__file__).resolve().parents[2] / "migrations" / "sql"
DDL = Path(__file__).resolve().parents[3] / "docs" / "spec" / "schema" / "ddl.sql"
BODY = re.compile(
    r"CREATE (?:OR REPLACE )?FUNCTION posting_check\(\) RETURNS trigger LANGUAGE plpgsql AS \$\$(.*?)\$\$;", re.S
)

OLD_BODY_SHA256 = "ceec529c2437f64fa4abba3b3f885a7d69feebd81fed5164e74e475bd6539cef"
QUERIES_SHA256 = "60deb1f79bc1231ebf481a6bf04f4a14a1c3af70d0a9bd596ffb5eb1a9ac859d"

# The specified difference between the revision 0003 body and the 0012 body, as (old text, new text) edits.
EDITS: list[tuple[str, str]] = [
    (  # 1. declarations
        "  ok boolean := true; why text := '';\nBEGIN\n  SELECT * INTO p FROM posting WHERE id = NEW.id;\n",
        """  ok boolean := true; why text := '';
  dep_mode text; iss_total numeric; iss_cap bigint;
BEGIN
  SELECT * INTO p FROM posting WHERE id = NEW.id;
  -- 0012: the deployment mode seal (docs/spec/standalone-contract.md §1). No recorded mode, no posting (fail closed).
  dep_mode := deployment_mode();
  IF dep_mode IS NULL THEN
    RAISE EXCEPTION 'posting % (%) refused: no deployment mode is recorded', p.id, p.kind USING ERRCODE = 'check_violation';
  END IF;
  IF dep_mode = 'STANDALONE' AND (p.kind IN ('DEPOSIT_CREDIT','DEPOSIT_SUSPENSE','DEPOSIT_RETURN','GRANT_BUDGET_FUNDING',
        'OPERATOR_FUNDING','WITHDRAWAL_REQUEST','WITHDRAWAL_FINAL','WITHDRAWAL_REJECT','FEE_WAIVER','ANCHOR_FEE',
        'RESERVE_TRANSFER_FEE','RESERVE_LOSS')
      OR p.yap_tx_id IS NOT NULL OR p.deposit_id IS NOT NULL OR p.withdrawal_id IS NOT NULL OR p.obligation_id IS NOT NULL) THEN
    RAISE EXCEPTION 'posting % (%) refused: chain postings do not exist in a STANDALONE deployment', p.id, p.kind
      USING ERRCODE = 'check_violation';
  END IF;
  IF dep_mode = 'YAPCHAIN_BACKED' AND p.kind = 'ISSUANCE_FUNDING' THEN
    RAISE EXCEPTION 'posting % (%) refused: no issuance in a YAPCHAIN_BACKED deployment', p.id, p.kind
      USING ERRCODE = 'check_violation';
  END IF;
""",
    ),
    (  # 2. the shape of the new kind
        "      WHEN 'UNCLAIMED_CLAIM'      THEN n = 2 AND un_neg = 1 AND mem_pos = 1\n      ELSE false END;",
        """      WHEN 'UNCLAIMED_CLAIM'      THEN n = 2 AND un_neg = 1 AND mem_pos = 1
      WHEN 'ISSUANCE_FUNDING'     THEN n = 2 AND gb_pos = 1
                                       AND (SELECT count(*) FROM entry e JOIN ledger_account a ON a.id = e.account_id
                                             WHERE e.posting_id = p.id AND a.kind = 'ISSUANCE' AND e.amount < 0) = 1
      ELSE false END;""",
    ),
    (  # 3. the facts of the new kind: the operator grant at the posting time and the immutable cap
        "    ELSE NULL;\n  END CASE;",
        """    WHEN 'ISSUANCE_FUNDING' THEN
      -- the immutable lifetime cap of the mode record bounds -balance(ISSUANCE); the balance is read after entry_apply()
      -- updated (and so locked) the ISSUANCE row in this transaction, so concurrent issuers are serialised
      -- the actor holds an OPERATOR grant valid at the posting time (granted, not yet revoked), as in the application
      IF NOT EXISTS (SELECT 1 FROM staff_grant sg WHERE sg.user_id = p.actor_user_id AND sg.role = 'OPERATOR'
                        AND sg.granted_at <= p.t AND (sg.revoked_at IS NULL OR sg.revoked_at > p.t)) THEN
        ok := false; why := 'the issuance actor holds no OPERATOR grant valid at the posting time';
      END IF;
      SELECT issuance_cap INTO iss_cap FROM deployment_mode_event WHERE kind = 'INIT';
      SELECT -balance INTO iss_total FROM ledger_account WHERE kind = 'ISSUANCE';
      IF ok AND (iss_cap IS NULL OR iss_total IS NULL OR iss_total > iss_cap) THEN
        ok := false; why := 'the issuance would exceed the cap recorded at initialisation';
      END IF;
    ELSE NULL;
  END CASE;""",
    ),
]


def old_body() -> str:
    m = BODY.search((SQL_DIR / "0003_reserve_ledger_schema.up.sql").read_text(encoding="utf-8"))
    assert m is not None
    return m.group(1)


def new_body_from(text: str) -> str:
    m = BODY.search(text)
    assert m is not None
    return m.group(1)


def test_the_pre_existing_body_is_frozen_and_the_new_body_is_exactly_the_specified_edits() -> None:
    old = old_body()
    assert hashlib.sha256(old.encode()).hexdigest() == OLD_BODY_SHA256
    expected = old
    for before, after in EDITS:
        assert expected.count(before) == 1, before
        expected = expected.replace(before, after)
    assert new_body_from(DDL.read_text(encoding="utf-8")) == expected
    assert new_body_from((SQL_DIR / "0012_standalone_mode.up.sql").read_text(encoding="utf-8")) == expected
    # the down script restores the frozen text
    assert new_body_from((SQL_DIR / "0012_standalone_mode.down.sql").read_text(encoding="utf-8")) == old


def test_the_live_function_is_the_expected_body(db: TestDatabase) -> None:
    old = old_body()
    expected = old
    for before, after in EDITS:
        expected = expected.replace(before, after)
    with db.admin() as conn:
        row = conn.execute("SELECT prosrc FROM pg_proc WHERE proname = 'posting_check'").fetchone()
    assert row is not None and row[0] == expected


def test_the_invariant_queries_are_byte_for_byte_unchanged() -> None:
    h = hashlib.sha256()
    for c in QUERIES:
        h.update(c.acc.encode() + b"\0" + c.query.encode() + b"\0" + c.sql.encode() + b"\0")
    assert h.hexdigest() == QUERIES_SHA256


# --- the differential run --------------------------------------------------------------------------------------------

_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_HEX = re.compile(r"\b[0-9a-f]{16,}\b")


def _norm(message: str) -> str:
    return _HEX.sub("<hex>", _UUID.sub("<id>", message))


def _build(cluster: Cluster, template: str, *, restore_old: bool) -> tuple[TestDatabase, ConnectionPool, Any, World]:
    database = TestDatabase(cluster, f"yb_diff_{uuid7().hex[:12]}")
    cluster.create_database(database.name, template=template)
    pool = open_pool(database.target("app"), max_size=4, wait=True)
    owner = database.owner()
    reserve = f.setup_chain(owner)
    with transaction(pool, strict_lock_order=True) as tx:
        accounts = bootstrap_singletons(tx)
        operator = f.create_staff(tx)
    world = World(database, pool, reserve, owner, fx.Chain(owner, reserve), accounts, operator)
    if restore_old:
        owner.execute(
            "CREATE OR REPLACE FUNCTION yapbet.posting_check() RETURNS trigger LANGUAGE plpgsql AS $posting$"
            + old_body()
            + "$posting$"
        )
    return database, pool, owner, world


def _roles(world: World, refs: Any) -> dict[str, Any]:
    acc = world.accounts
    out = {k.value.lower(): v for k, v in acc.items()}
    out["alice"] = refs.alice_acc
    with world.pool.connection() as conn:
        out["market"] = conn.execute("SELECT id FROM ledger_account WHERE market_id = %s", (refs.market,)).fetchone()[0]
        out["challenge"] = conn.execute(
            "SELECT id FROM ledger_account WHERE challenge_id = %s", (refs.challenge,)
        ).fetchone()[0]
        out["pending"] = conn.execute(
            "SELECT id FROM ledger_account WHERE withdrawal_id = %s", (refs.withdrawal,)
        ).fetchone()[0]
    return out


# multi-entry shapes by role: (kind, [(role, amount)])
MULTI = [
    (PostingKind.DEPOSIT_RETURN, [("suspense_deposit", -3), ("chain_reserve", 2), ("network_fees", 1)]),
    (PostingKind.DEPOSIT_RETURN, [("suspense_deposit", -3), ("chain_reserve", 3)]),
    (PostingKind.WITHDRAWAL_FINAL, [("pending", -3), ("chain_reserve", 1), ("network_fees", 1), ("alice", 1)]),
    (PostingKind.WITHDRAWAL_FINAL, [("pending", -3), ("chain_reserve", 1), ("network_fees", 1), ("operator_fees", 1)]),
    (PostingKind.WITHDRAWAL_REJECT, [("pending", -3), ("alice", 2), ("operator_fees", 1)]),
    (PostingKind.RESERVE_LOSS, [("operator_equity", -3), ("chain_reserve", 2), ("network_fees", 1)]),
    (PostingKind.RESERVE_LOSS, [("operator_fees", -2), ("network_fees", 2)]),
    (PostingKind.SETTLEMENT, [("market", -3), ("alice", 2), ("operator_fees", 1)]),
    (PostingKind.REFUND, [("market", -3), ("alice", 3)]),
    (PostingKind.SETTLEMENT, [("challenge", -3), ("alice", 3)]),
    (PostingKind.WITHDRAWAL_FINAL, [("pending", -3), ("chain_reserve", 1), ("network_fees", 1), ("issuance", 1)]),
    (PostingKind.GRANT, [("grant_budget", -1), ("issuance", 1)]),
    (PostingKind.OPERATOR_TRANSFER, [("issuance", -1), ("grant_budget", 1)]),
]


def _run(world: World, refs: Any) -> list[tuple[str, str]]:
    roles = _roles(world, refs)
    # the pool: every account role; an ISSUANCE account is created by the owner in BOTH databases so that an entry on it
    # is exercised against every old kind (it must be refused by shape in the old and in the new function)
    names = sorted(roles)
    cases: list[tuple[PostingKind, list[tuple[str, int]]]] = []
    for kind in PostingKind:
        if kind is PostingKind.ISSUANCE_FUNDING:
            continue
        for a in names:
            for b in names:
                if a != b:
                    cases.append((kind, [(a, -1), (b, 1)]))
    cases.extend(MULTI)
    out: list[tuple[str, str]] = []
    operator = world.operator
    for n, (kind, entries) in enumerate(cases):
        extra = dict(references(kind, refs, operator))
        if kind is PostingKind.STAKE:  # one stake posting per prediction: a fresh prediction per attempt
            with world.tx() as tx:
                extra["prediction_id"], _ = fx.prediction(tx, refs.market, refs.community, refs.alice, "YES", 10_000)
        with world.pool.connection() as conn:
            try:
                with conn.transaction():
                    conn.execute(
                        """INSERT INTO posting (id, kind, idempotency_key, t, community_id, market_id, challenge_id,
                                  prediction_id, correction_id, user_id, deposit_id, withdrawal_id, grant_id,
                                  obligation_id, yap_tx_id, actor_user_id, reason)
                           VALUES (%s, %s, %s, yb_now(), %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                        (
                            (pid := uuid7()),
                            kind.value,
                            f"diff:{n}",
                            extra.get("community_id"),
                            extra.get("market_id"),
                            extra.get("challenge_id"),
                            extra.get("prediction_id"),
                            extra.get("correction_id") if kind is PostingKind.CORRECTION else None,
                            extra.get("user_id"),
                            extra.get("deposit_id"),
                            extra.get("withdrawal_id"),
                            extra.get("grant_id") if kind is PostingKind.GRANT else None,
                            extra.get("obligation_id"),
                            extra.get("yap_tx_id"),
                            extra.get("actor_user_id"),
                            extra.get("reason"),
                        ),
                    )
                    for role, amount in entries:
                        conn.execute(
                            "INSERT INTO entry (posting_id, account_id, amount) VALUES (%s, %s, %s)",
                            (pid, roles[role], amount),
                        )
                    conn.execute("SET CONSTRAINTS posting_balanced IMMEDIATE")
                out.append((f"{kind.value} {entries}", "committed"))
            except psycopg.Error as exc:
                out.append((f"{kind.value} {entries}", _norm(str(exc).splitlines()[0])))
    return out


def test_every_existing_kind_behaves_identically_in_a_backed_database(cluster: Cluster, template_db: str) -> None:
    """The differential test: the old and the new ``posting_check`` give the same answer to every posting of the
    battery in a YAPCHAIN_BACKED database (all 23 existing kinds; ``ISSUANCE_FUNDING`` is new and refused in BACKED,
    tested in ``test_standalone_issuance``)."""
    results = []
    for restore_old in (True, False):
        database, pool, owner, world = _build(cluster, template_db, restore_old=restore_old)
        try:
            refs = build_refs(world)
            # an ISSUANCE account exists in both (the owner creates it): an entry on it must be refused by shape in both
            owner.execute("INSERT INTO yapbet.ledger_account (id, kind) VALUES (%s, 'ISSUANCE')", (uuid7(),))
            world.accounts[AccountKind.ISSUANCE] = owner.execute(
                "SELECT id FROM yapbet.ledger_account WHERE kind = 'ISSUANCE'"
            ).fetchone()[0]
            owner.execute("ALTER TABLE yapbet.ledger_account DISABLE TRIGGER ledger_account_guard")
            owner.execute("UPDATE yapbet.ledger_account SET balance = -1000000 WHERE kind = 'ISSUANCE'")
            owner.execute("ALTER TABLE yapbet.ledger_account ENABLE TRIGGER ledger_account_guard")
            results.append(_run(world, refs))
        finally:
            pool.close()
            owner.close()
            cluster.drop_database(database.name)
    old, new = results
    assert len(old) == len(new) > 2500
    differences = [(a, b) for a, b in zip(old, new, strict=True) if a != b]
    assert differences == []
    committed = sum(1 for _, r in new if r == "committed")
    refused = len(new) - committed
    assert refused > 2000 and committed >= 1  # the battery exercises both outcomes
