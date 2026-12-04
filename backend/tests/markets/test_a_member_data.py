"""DR-01 (M1.9): operator-run member export and erasure — refusals, tombstone, sweep, determinism, the deletion journal
across a restore. Uses the markets world (real API, ledger and log)."""

from __future__ import annotations

import io
import json
import zipfile
from typing import Any
from uuid import UUID, uuid4

import pytest

from tests.markets.a_support import setup
from tests.markets.test_b_predictions import make_market, predict
from tests.markets.world import YAP, Member, World
from tests.support import factories as f
from yapbet.communities import member_data
from yapbet.communities.service import LogContext
from yapbet.errors import Forbidden, InvalidState

pytestmark = pytest.mark.db


def ctx(w: World) -> LogContext:
    assert w.settings.member_id_key is not None
    return LogContext(w.signer, w.settings.member_id_key, "yapbet-test")


def operator(w: World) -> UUID:
    with w.tx() as tx:
        return f.create_staff(tx, role="OPERATOR")


def leaver(w: World) -> tuple[Member, Member, UUID]:
    """An unfunded member of a community (zero holdings), with a comment and a notification, and a funded friend."""
    (alice, bob, carol, _d), cid = setup(w)
    del bob
    gone = w.member("Gone")
    with w.tx() as tx:  # join the community as an ordinary member
        tx.execute("INSERT INTO membership (community_id, user_id) VALUES (%s, %s)", (cid, gone.user_id))
    m = make_market(w, alice, cid)
    assert gone.post(f"/api/v1/markets/{m.id}/comments", {"text": "A comment by the leaver."}).status_code == 201
    return gone, carol, cid


def erase(w: World, user: Member, op: UUID, **kw: Any) -> member_data.ErasureReport:
    with w.tx() as tx:
        return member_data.erase_member(
            tx, ctx(w), user_id=user.user_id, operator=op, reason="Member asked in writing.", **kw
        )


def test_erase_tombstones_leaves_communities_and_the_sweep_removes_the_rest(world: World) -> None:
    w = world
    gone, _carol, cid = leaver(w)
    op = operator(w)
    with w.tx() as tx:
        tx.execute("INSERT INTO notification (id, user_id, kind, payload, dedupe_key) VALUES (gen_random_uuid(), %s, "
                   "'MARKET_CLOSED_RESOLVE', '{}'::jsonb, %s)", (gone.user_id, str(uuid4())))  # fmt: skip
    before = w.scalar("SELECT count(*) FROM posting")
    dry = erase(w, gone, op, dry_run=True)
    assert dry.dry_run and dry.communities_left == 1
    assert w.scalar("SELECT status FROM app_user WHERE id = %s", gone.user_id) == "ACTIVE"  # nothing changed
    done = erase(w, gone, op, erase_comment_text=True)
    assert done.communities_left == 1 and not done.already_deleted
    assert w.rows("SELECT status, email, display_name, locale, erased_at IS NOT NULL FROM app_user WHERE id = %s",
                  gone.user_id) == [("DELETED", None, None, None, True)]  # fmt: skip
    assert (
        w.scalar("SELECT status FROM membership WHERE user_id = %s AND community_id = %s", gone.user_id, cid) == "LEFT"
    )
    assert w.scalar("SELECT count(*) FROM log_entry WHERE community_id = %s AND entry_type = 'MEMBER_LEFT'", cid) == 1
    assert (
        w.scalar("SELECT count(*) FROM deletion_journal WHERE kind = 'ACCOUNT' AND subject_id = %s", gone.user_id) == 1
    )
    assert w.scalar("SELECT count(*) FROM audit_event WHERE action = 'STAFF_MEMBER_ERASED' AND target_id = %s",
                    gone.user_id) == 1  # fmt: skip
    assert w.scalar("SELECT count(*) FROM posting") == before  # no ledger effect
    assert w.scalar("SELECT count(*) FROM user_session WHERE user_id = %s AND revoked_at IS NULL", gone.user_id) == 0
    with w.db.connect("yapbet_maintenance_login") as conn:  # the maintenance sweep
        conn.execute("SET search_path = yapbet")
        counts = member_data.sweep(conn, user_id=gone.user_id, erase_comment_text=True)
        assert counts["notifications"] >= 1 and counts["comment_texts"] == 1
        assert (
            member_data.sweep(conn, user_id=gone.user_id, erase_comment_text=True)["notifications"] == 0
        )  # idempotent
        conn.commit()
    assert w.scalar("SELECT count(*) FROM notification WHERE user_id = %s", gone.user_id) == 0
    assert w.rows("SELECT body, deleted_at IS NOT NULL FROM market_comment WHERE user_id = %s", gone.user_id) == [
        (None, True)
    ]
    assert erase(w, gone, op).already_deleted  # a re-run only reports


def test_erase_refuses_holdings_staff_non_operators_and_open_community_owners(world: World) -> None:
    w = world
    (alice, bob, _c, _d), _cid = setup(w)  # alice owns an open community; bob holds YAP
    op = operator(w)
    assert w.balance(bob) > 0
    with pytest.raises(InvalidState, match="still holds YAP"):
        erase(w, bob, op)
    owner = w.member("Owner")  # no YAP, owns an open community
    w.community(owner, [alice, bob])
    with pytest.raises(Exception, match="transfer"):  # OwnerMustTransfer: the community is open
        erase(w, owner, op)
    assert w.scalar("SELECT status FROM app_user WHERE id = %s", owner.user_id) == "ACTIVE"  # rolled back
    staff = Member("s", operator(w), None, None)  # type: ignore[arg-type]
    with pytest.raises(Forbidden):
        erase(w, staff, op)
    with pytest.raises(Forbidden):  # the caller must be an active OPERATOR
        erase(w, bob, uuid4())
    assert w.scalar("SELECT status FROM app_user WHERE id = %s", bob.user_id) == "ACTIVE"


def test_locked_stakes_block_the_erasure(world: World) -> None:
    w = world
    (alice, bob, _c, _d), cid = setup(w)
    m = make_market(w, alice, cid)
    assert predict(bob, m.id, "YES", YAP, probability=60).status_code == 201
    with pytest.raises(InvalidState):
        erase(w, bob, operator(w))


def test_export_is_deterministic_own_data_only_and_audited(world: World) -> None:
    w = world
    gone, carol, cid = leaver(w)
    op = operator(w)
    k = w.settings.member_id_key
    with w.tx() as tx:
        first = member_data.export_member(tx, k, user_id=gone.user_id)
        second = member_data.export_member(tx, k, user_id=gone.user_id)
        member_data.audit_export(tx, operator=op, user_id=gone.user_id, reason="Access request 1", report=first)
    assert first.zip_sha256 == second.zip_sha256 and first.zip_bytes == second.zip_bytes  # deterministic
    zf = zipfile.ZipFile(io.BytesIO(first.zip_bytes))
    names = set(zf.namelist())
    assert {"profile.json", "memberships.json", "comments.json", "manifest.json", "community_member_ids.json"} <= names
    blob = b"".join(zf.read(n) for n in sorted(names)).decode()
    assert "A comment by the leaver." in blob and str(gone.user_id) in blob
    assert str(carol.user_id) not in blob  # nobody else's user id or data
    for forbidden in ("token_hash", "code_hmac", "code_ciphertext", "webauthn_user_handle", "email_hash"):
        assert forbidden not in blob
    manifest = json.loads(zf.read("manifest.json"))
    assert manifest["files"]["profile.json"] and manifest["user_id"] == str(gone.user_id)
    assert w.scalar("SELECT count(*) FROM audit_event WHERE action = 'STAFF_MEMBER_EXPORT'") == 1
    assert w.scalar("SELECT count(*) FROM deletion_journal WHERE kind = 'EXPORT_BUNDLE'") == 1
    del cid


def test_the_deletion_journal_is_reapplied_after_a_restore(world: World) -> None:
    w = world
    a, b = w.member("A"), w.member("B")
    with w.tx() as tx:
        entries = [
            {"id": str(uuid4()), "kind": "ACCOUNT", "subject_id": str(a.user_id), "executed_at": "2026-12-04T00:00:00"},
            {"id": str(uuid4()), "kind": "ACCOUNT", "subject_id": str(uuid4()), "executed_at": "2026-12-04T00:00:01"},
            {
                "id": str(uuid4()),
                "kind": "COMMENT_TEXT",
                "subject_id": str(b.user_id),
                "executed_at": "2026-12-04T00:00:02",
            },
        ]
        assert member_data.reapply_journal(tx, entries) == {"accounts": 1, "already": 0, "unknown": 1}
        assert member_data.reapply_journal(tx, entries) == {"accounts": 0, "already": 1, "unknown": 1}  # idempotent
        assert [e["kind"] for e in member_data.export_journal(tx)] == ["ACCOUNT"]
    assert w.scalar("SELECT status FROM app_user WHERE id = %s", a.user_id) == "DELETED"
    assert w.scalar("SELECT status FROM app_user WHERE id = %s", b.user_id) == "ACTIVE"
