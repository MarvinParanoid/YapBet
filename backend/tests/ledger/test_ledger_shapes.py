"""Posting shapes are enforced by the database, not only by the services (accounting §4.1, §4.2; contract §4.3).

For every one of the 23 posting kinds: a posting with valid references (every statement-level CHECK and foreign key
satisfied) but the wrong accounts is refused at commit by ``posting_check`` — nothing of it is applied — and the
correct shape of every kind commits (the positive side is the vector replay, ``test_ledger_vectors.py``, which
posts 21 kinds; ``OPERATOR_TRANSFER`` and ``UNCLAIMED_CLAIM`` have their own positive tests in
``test_ledger_services.py``). Also: the statement-level guards (references per kind, chain boundary, one entry per
account, zero amounts, ≥ 2 entries, entries only in the posting's transaction, immutability for every role).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid7

import psycopg
import pytest
from psycopg import errors as pg

from tests.ledger import fixtures as fx
from tests.ledger.conftest import World
from tests.support import factories as f
from yapbet.db.errors import translate_db_errors
from yapbet.errors import LedgerRejected, PostingInvalid, PrivilegeViolation
from yapbet.ledger import boundary, naming
from yapbet.ledger.contracts import AccountKind, PostingKind
from yapbet.ledger.posting import Entry, post

pytestmark = pytest.mark.db


@dataclass
class Refs:
    alice: UUID
    alice_acc: UUID
    seen_deposit: UUID
    seen_tx: bytes
    spare_tx: bytes
    suspense_deposit: UUID
    return_obligation: UUID
    grant: UUID
    community: UUID
    market: UUID
    prediction: UUID
    challenge: UUID
    withdrawal: UUID
    withdrawal_obligation: UUID
    correction: UUID


def build_refs(w: World) -> Refs:
    """Committed reference rows for every kind (none of them final, so a wrong posting fails on its shape)."""
    with w.tx() as tx:
        alice = f.create_user(tx)
        f.credit_member_deposit(tx, w.owner, w.reserve, alice, 50_000_000)
        alice_acc = tx.execute(
            "SELECT id FROM ledger_account WHERE kind = 'MEMBER' AND user_id = %s", (alice,)
        ).fetchone()[0]
    equity_tx = w.chain.inbound("faucet", "hot", 20_000_000)
    with w.tx() as tx:  # operator equity (the debit of every wrong posting below)
        did = fx.deposit(tx, equity_tx, purpose="OPERATOR_EQUITY", status="CREDITED")
        boundary.post_deposit_funding(tx, did)
    seen_tx, spare_tx, sus_tx = (w.chain.inbound("wallet", "hot", 5_000_000) for _ in range(3))
    with w.tx() as tx:
        seen = fx.deposit(tx, seen_tx, status="SEEN")
        sus = fx.deposit(tx, sus_tx, status="SUSPENSE")
        post(tx, PostingKind.DEPOSIT_SUSPENSE, naming.deposit_arrival(sus_tx),
             [Entry(w.accounts[AccountKind.CHAIN_RESERVE], -5_000_000),
              Entry(w.accounts[AccountKind.SUSPENSE_DEPOSIT], 5_000_000)], deposit_id=sus, yap_tx_id=sus_tx)  # fmt: skip
    sender = w.scalar("SELECT sender FROM chain_tx WHERE yap_tx_id = %s", (sus_tx,))
    with w.tx() as tx:
        ret = fx.obligation(tx, kind="DEPOSIT_RETURN", key=naming.deposit_return_obligation(sus_tx),
                            sender=w.reserve.hot, recipient=sender, amount=4_999_000, max_fee=1_000, deposit_id=sus,
                            created_by=w.operator)  # fmt: skip
        inviter = f.create_user(tx)
        policy = tx.execute(
            """INSERT INTO grant_policy (version, grant_amount, per_inviter_cap, daily_cap, created_by_user_id)
               VALUES (1, 100000000, 20, 20, %s) RETURNING version""",
            (w.operator,),
        ).fetchone()[0]
        gid = uuid7()
        tx.execute(
            """INSERT INTO welcome_grant (id, user_id, invitation_id, inviter_user_id, policy_version, amount, status,
                                         refusal_reason, t)
               VALUES (%s, %s, %s, %s, %s, 100000000, 'REFUSED', 'BUDGET_EXHAUSTED', yb_now())""",
            (gid, alice, uuid7(), inviter, policy),
        )
        creator = f.create_user(tx)
        cid = fx.community(tx, creator)
        fx.join(tx, cid, alice)
        mid = fx.market(tx, cid, creator)
        pid, _ = fx.prediction(tx, mid, cid, alice, "YES", 10_000)
        chid = fx.challenge(tx, cid, alice, creator, a=10_000, c=10_000)
        wd = fx.withdrawal(tx, alice, f.tyap_address(), gross=1_000_000, fee_reserved=1_000)
        post(tx, PostingKind.WITHDRAWAL_REQUEST, naming.withdrawal(wd.id, "request"),
             [Entry(alice_acc, -1_000_000), Entry(wd.pending, 1_000_000)], user_id=alice, withdrawal_id=wd.id)  # fmt: skip
    with w.tx() as tx:
        tx.execute("UPDATE withdrawal SET status = 'APPROVED', approved_at = yb_now() WHERE id = %s", (wd.id,))
        wob = fx.obligation(tx, kind="WITHDRAWAL", key=naming.withdrawal_obligation(wd.id), sender=w.reserve.hot,
                            recipient=wd.address, amount=wd.net, max_fee=wd.fee_reserved, withdrawal_id=wd.id)  # fmt: skip
        cor = uuid7()
        tx.execute(
            """INSERT INTO correction (id, user_id, amount, reason, incident_ref, created_by_user_id, t)
               VALUES (%s, %s, 1, 'reference row for the shape tests', 'INC-0', %s, yb_now())""",
            (cor, alice, w.operator),
        )
    # the open stake and the open withdrawal must stay consistent for the teardown check: post the stake
    with w.tx() as tx:
        post(tx, PostingKind.STAKE, naming.stake(pid),
             [Entry(alice_acc, -10_000), Entry(tx.execute("SELECT id FROM ledger_account WHERE market_id = %s", (mid,)).fetchone()[0], 10_000)],
             community_id=cid, market_id=mid, prediction_id=pid, user_id=alice)  # fmt: skip
    with w.tx() as tx:
        post(tx, PostingKind.CHALLENGE_LOCK, naming.challenge(chid, "lock"),
             [Entry(alice_acc, -10_000), Entry(tx.execute("SELECT id FROM ledger_account WHERE challenge_id = %s", (chid,)).fetchone()[0], 10_000)],
             community_id=cid, challenge_id=chid, user_id=alice)  # fmt: skip
    return Refs(alice, alice_acc, seen, seen_tx, spare_tx, sus, ret, gid, cid, mid, pid, chid, wd.id, wob, cor)


def references(kind: PostingKind, r: Refs, operator: UUID) -> dict[str, Any]:
    """The reference columns each kind requires (posting CHECKs), pointing at existing rows."""
    reason = "shape test: an operator decision with a reason"
    return {
        PostingKind.DEPOSIT_CREDIT: {"user_id": r.alice, "deposit_id": r.seen_deposit, "yap_tx_id": r.seen_tx},
        PostingKind.DEPOSIT_SUSPENSE: {"deposit_id": r.seen_deposit, "yap_tx_id": r.seen_tx},
        PostingKind.DEPOSIT_RETURN: {"deposit_id": r.suspense_deposit, "obligation_id": r.return_obligation,
                                     "yap_tx_id": r.spare_tx},
        PostingKind.GRANT: {"user_id": r.alice, "grant_id": r.grant},
        PostingKind.GRANT_BUDGET_FUNDING: {"deposit_id": r.seen_deposit, "yap_tx_id": r.seen_tx},
        PostingKind.OPERATOR_FUNDING: {"deposit_id": r.seen_deposit, "yap_tx_id": r.seen_tx},
        PostingKind.OPERATOR_TRANSFER: {"actor_user_id": operator, "reason": reason},
        PostingKind.STAKE: {"community_id": r.community, "market_id": r.market, "prediction_id": r.prediction,
                            "user_id": r.alice},
        PostingKind.CHALLENGE_LOCK: {"community_id": r.community, "challenge_id": r.challenge, "user_id": r.alice},
        PostingKind.CHALLENGE_ACCEPT: {"community_id": r.community, "challenge_id": r.challenge, "user_id": r.alice},
        PostingKind.CHALLENGE_RELEASE: {"community_id": r.community, "challenge_id": r.challenge, "user_id": r.alice},
        PostingKind.SETTLEMENT: {"community_id": r.community, "market_id": r.market},
        PostingKind.REFUND: {"community_id": r.community, "market_id": r.market},
        PostingKind.WITHDRAWAL_REQUEST: {"user_id": r.alice, "withdrawal_id": r.withdrawal},
        PostingKind.WITHDRAWAL_FINAL: {"user_id": r.alice, "withdrawal_id": r.withdrawal,
                                       "obligation_id": r.withdrawal_obligation, "yap_tx_id": r.spare_tx},
        PostingKind.WITHDRAWAL_REJECT: {"user_id": r.alice, "withdrawal_id": r.withdrawal},
        PostingKind.FEE_WAIVER: {"user_id": r.alice, "withdrawal_id": r.withdrawal},
        PostingKind.ANCHOR_FEE: {"obligation_id": r.return_obligation, "yap_tx_id": r.spare_tx},
        PostingKind.RESERVE_TRANSFER_FEE: {"obligation_id": r.return_obligation, "yap_tx_id": r.spare_tx},
        PostingKind.RESERVE_LOSS: {"yap_tx_id": r.spare_tx, "actor_user_id": operator, "reason": reason},
        PostingKind.CORRECTION: {"user_id": r.alice, "correction_id": r.correction},
        PostingKind.UNCLAIMED_SWEEP: {"user_id": r.alice},
        PostingKind.UNCLAIMED_CLAIM: {"user_id": r.alice, "actor_user_id": operator, "reason": reason},
    }[kind]  # fmt: skip


# ISSUANCE_FUNDING (revision 0012) exists only in STANDALONE: its shape is tested in tests/standalone/test_issuance.py
@pytest.mark.parametrize(
    "kind", [k for k in PostingKind if k is not PostingKind.ISSUANCE_FUNDING], ids=lambda k: k.value
)
def test_a_wrong_shape_is_refused_at_commit_for_every_kind(world: World, kind: PostingKind) -> None:
    r = build_refs(world)
    equity, fees = world.accounts[AccountKind.OPERATOR_EQUITY], world.accounts[AccountKind.OPERATOR_FEES]
    # operator_equity → operator_fees is a valid shape only for OPERATOR_TRANSFER, which gets → unclaimed (never
    # allowed: L17) instead
    target = world.accounts[AccountKind.UNCLAIMED] if kind is PostingKind.OPERATOR_TRANSFER else fees
    wrong = [Entry(equity, -1), Entry(target, 1)]
    refs = references(kind, r, world.operator)
    before = world.scalar("SELECT count(*) FROM posting")
    with pytest.raises(LedgerRejected, match="invalid shape") as caught, translate_db_errors(), world.tx() as tx:
        if kind is PostingKind.STAKE:  # one stake posting per prediction: a fresh prediction in this transaction
            refs["prediction_id"], _ = fx.prediction(tx, r.market, r.community, r.alice, "YES", 10_000)
        if kind is PostingKind.WITHDRAWAL_REQUEST:  # one request per withdrawal: a fresh withdrawal
            refs["withdrawal_id"] = fx.withdrawal(tx, r.alice, f.tyap_address(), gross=2_000, fee_reserved=1_000).id
        post(tx, kind, f"shape-test:{kind.value}", wrong, **refs)
        # run the deferred posting_check now, before the other deferred checks of this transaction
        tx.execute("SET CONSTRAINTS posting_balanced IMMEDIATE")
    assert isinstance(caught.value.__cause__, pg.CheckViolation)
    assert world.scalar("SELECT count(*) FROM posting") == before
    assert world.balance(equity) == 20_000_000


def test_references_per_kind_are_checked_per_statement(world: World) -> None:
    """The posting CHECKs: a boundary kind without its chain transaction, a grant without its row, a correction
    reference on another kind — all refused when the posting row is inserted, before any entry."""
    r = build_refs(world)
    equity, fees = world.accounts[AccountKind.OPERATOR_EQUITY], world.accounts[AccountKind.OPERATOR_FEES]
    cases: list[tuple[PostingKind, dict[str, Any]]] = [
        (PostingKind.RESERVE_TRANSFER_FEE, {"obligation_id": r.return_obligation}),  # no yap_tx_id (ACC-15)
        (PostingKind.GRANT, {"user_id": r.alice}),  # no grant_id
        (PostingKind.OPERATOR_TRANSFER, {"actor_user_id": world.operator, "reason": "too short"}),  # reason < 20
        (PostingKind.OPERATOR_TRANSFER, {"reason": "an operator decision without an actor"}),  # ACC-13
        (
            PostingKind.OPERATOR_TRANSFER,
            {"actor_user_id": world.operator, "reason": "x" * 30, "correction_id": r.correction},
        ),
        (PostingKind.STAKE, {"market_id": r.market, "prediction_id": r.prediction, "user_id": r.alice}),  # community
        (PostingKind.CORRECTION, {"user_id": r.alice, "correction_id": r.correction, "yap_tx_id": r.spare_tx}),
    ]
    for kind, refs in cases:
        with pytest.raises(LedgerRejected) as caught, translate_db_errors(), world.tx() as tx:
            post(tx, kind, f"refs:{kind.value}:{len(refs)}", [Entry(equity, -1), Entry(fees, 1)], **refs)
        assert isinstance(caught.value.__cause__, pg.CheckViolation), (kind, refs)


def test_entry_level_guards(world: World) -> None:
    equity, fees = world.accounts[AccountKind.OPERATOR_EQUITY], world.accounts[AccountKind.OPERATOR_FEES]
    build_refs(world)
    reason = {"actor_user_id": world.operator, "reason": "an operator decision with a reason"}
    # the primitive refuses malformed requests before the database
    for entries in ([Entry(equity, -1)], [Entry(equity, 0), Entry(fees, 0)], [Entry(equity, -1), Entry(equity, 1)],
                    [Entry(equity, -(2**63)), Entry(fees, 2**63)]):  # fmt: skip
        with pytest.raises(PostingInvalid), world.tx() as tx:
            post(tx, PostingKind.OPERATOR_TRANSFER, "guard:primitive", entries, **reason)
    # the database refuses the same without the primitive: one entry, an unbalanced posting, a zero entry, an entry
    # added in a later transaction (entry_same_tx)
    raw = [
        ([(equity, -1)], "has 1 entries"),
        ([(equity, -2), (fees, 1)], "does not balance"),
    ]
    for rows, message in raw:
        with pytest.raises(LedgerRejected, match=message), translate_db_errors(), world.tx() as tx:
            pid = uuid7()
            tx.execute(
                """INSERT INTO posting (id, kind, idempotency_key, t, actor_user_id, reason)
                   VALUES (%s, 'OPERATOR_TRANSFER', %s, yb_now(), %s, %s)""",
                (pid, f"raw:{message}", world.operator, reason["reason"]),
            )
            for acc, amount in rows:
                tx.execute("INSERT INTO entry (posting_id, account_id, amount) VALUES (%s, %s, %s)", (pid, acc, amount))
    with pytest.raises(LedgerRejected), translate_db_errors(), world.tx() as tx:
        pid = uuid7()
        tx.execute(
            """INSERT INTO posting (id, kind, idempotency_key, t, actor_user_id, reason)
               VALUES (%s, 'OPERATOR_TRANSFER', 'raw:zero', yb_now(), %s, %s)""",
            (pid, world.operator, reason["reason"]),
        )
        tx.execute("INSERT INTO entry (posting_id, account_id, amount) VALUES (%s, %s, 0)", (pid, equity))
    with world.tx() as tx:
        done = post(tx, PostingKind.OPERATOR_TRANSFER, "guard:closed", [Entry(equity, -1), Entry(fees, 1)], **reason)
    with pytest.raises(LedgerRejected, match="entries must be inserted"), translate_db_errors(), world.tx() as tx:
        tx.execute("INSERT INTO entry (posting_id, account_id, amount) VALUES (%s, %s, 1)",
                   (done.id, world.accounts[AccountKind.UNCLAIMED]))  # fmt: skip


def test_postings_entries_and_accounts_are_immutable_for_every_role(world: World) -> None:
    """No UPDATE/DELETE grant for the app; ``forbid_fact_mutation`` / ``ledger_account_guard`` for the owner."""
    r = build_refs(world)
    pid = world.scalar("SELECT id FROM posting ORDER BY t LIMIT 1")
    with world.pool.connection() as conn:
        for stmt in ("UPDATE posting SET reason = 'x' WHERE id = %s", "DELETE FROM entry WHERE posting_id = %s",
                     "DELETE FROM posting WHERE id = %s"):  # fmt: skip
            with pytest.raises(PrivilegeViolation), translate_db_errors(), conn.transaction():
                conn.execute(stmt, (pid,))
        with pytest.raises(PrivilegeViolation), translate_db_errors(), conn.transaction():
            conn.execute("UPDATE ledger_account SET balance = 0 WHERE id = %s", (r.alice_acc,))
    owner = world.owner
    for stmt in ("UPDATE yapbet.posting SET reason = 'x' WHERE id = %s",
                 "UPDATE yapbet.entry SET amount = amount WHERE posting_id = %s",
                 "DELETE FROM yapbet.entry WHERE posting_id = %s", "DELETE FROM yapbet.posting WHERE id = %s"):  # fmt: skip
        with pytest.raises(psycopg.Error):
            owner.execute(stmt, (pid,))
    for stmt in ("UPDATE yapbet.ledger_account SET balance = balance + 1 WHERE id = %s",
                 "UPDATE yapbet.ledger_account SET kind = 'MEMBER' WHERE id = %s",
                 "DELETE FROM yapbet.ledger_account WHERE id = %s"):  # fmt: skip
        with pytest.raises(pg.InsufficientPrivilege):
            owner.execute(stmt, (r.alice_acc,))
    with pytest.raises(psycopg.Error):
        owner.execute("TRUNCATE yapbet.entry")
    with pytest.raises(pg.CheckViolation):  # accounts start at 0, even for the owner
        owner.execute(
            "INSERT INTO yapbet.ledger_account (id, kind, user_id, balance) VALUES (%s, 'MEMBER', %s, 5)",
            (uuid7(), world.operator),
        )
