"""Stream C (M1.8, contracts §7.5): ``staffRemoveComment`` and ``staffRemoveEvidence`` — hide only, no YAP, the
``MODERATION_ACTION`` entry and the audit event in one transaction, a named report closed with it."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID, uuid4

import pytest
from yapbet_canonical import parse_canonical_value

from tests.markets.a_support import Staff, audit_rows, log_count, problem, same_404
from tests.markets.world import World
from tests.moderation.support import cast, comment, disputed, evidence_id_of, make_market, report

pytestmark = pytest.mark.db


def removal(staff: Staff, kind: str, target: Any, reason: str = "removed by staff", **extra: Any) -> Any:
    return staff.post(f"/api/v1/staff/{kind}/{target}/removal", {"reason": reason, **extra})


def test_remove_comment_hides_logs_audits_and_moves_no_yap(world: World) -> None:
    w = world
    c = cast(w)
    staff = Staff(w, "MODERATOR")
    m = make_market(w, c.alice, c.cid)
    cmt = comment(c.bob, m.id, "an abusive comment")
    balances = w.rows("SELECT user_id, balance FROM ledger_account ORDER BY id")
    before = log_count(w, c.cid)
    r = removal(staff, "comments", cmt, "abusive")
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["target"] == {"type": "COMMENT", "id": cmt} and data["action"] == "REMOVED"
    assert data["log_index"] == before  # the index of the one new MODERATION_ACTION entry
    assert (
        log_count(w, c.cid) == before + 1
        and w.rows("SELECT user_id, balance FROM ledger_account ORDER BY id") == balances
    )
    entry = w.rows("SELECT payload FROM log_entry WHERE community_id = %s AND idx = %s", c.cid, data["log_index"])
    payload = parse_canonical_value(bytes(entry[0][0]))
    assert isinstance(payload, dict) and payload["target_type"] == "COMMENT" and payload["action"] == "HIDE"
    assert payload["reason_code"] == "OTHER" and str(staff.user_id) not in json.dumps(payload)
    audit = audit_rows(w, "MODERATION_ACTION")
    assert len(audit) == 1 and audit[0][:5] == ("STAFF", staff.user_id, "market_comment", UUID(cmt), "abusive")
    assert w.rows("SELECT actor_user_id, action, report_id FROM moderation_action") == [(staff.user_id, "HIDE", None)]
    shown = [x for x in c.dave.get(f"/api/v1/markets/{m.id}/comments").json()["data"] if x["comment_id"] == cmt]
    assert shown[0]["state"] == "REMOVED" and "abusive comment" not in json.dumps(shown)
    # the author is told the category (OTHER: no report), nothing else
    note = w.rows("SELECT payload FROM notification WHERE user_id = %s AND kind = 'CONTENT_REMOVED'", c.bob.user_id)
    assert note == [({"ref": {"type": "COMMENT", "id": cmt}, "params": {"category": "OTHER"}},)]
    problem(removal(staff, "comments", cmt), 404, "NOT_FOUND")  # hidden: the route no longer finds it


def test_remove_comment_with_a_report_closes_it_and_uses_its_category(world: World) -> None:
    w = world
    c = cast(w)
    staff = Staff(w)
    m = make_market(w, c.alice, c.cid)
    cmt = comment(c.bob, m.id)
    other = comment(c.bob, m.id, "another")
    rid = report(c.carol, c.cid, "COMMENT", cmt, "HARASSMENT").json()["data"]["report_id"]
    # a report of another target is refused and nothing is written
    problem(removal(staff, "comments", other, report_id=rid), 400, "VALIDATION_FAILED")
    problem(removal(staff, "comments", cmt, report_id=str(uuid4())), 404, "NOT_FOUND")
    assert w.scalar("SELECT count(*) FROM hidden_content") == 0
    r = removal(staff, "comments", cmt, "harassment", report_id=rid)
    assert r.status_code == 200, r.text
    assert w.rows("SELECT status, handled_by_user_id FROM report WHERE id = %s", UUID(rid)) == [
        ("ACTIONED", staff.user_id)
    ]
    payload = parse_canonical_value(
        bytes(w.rows("SELECT payload FROM log_entry WHERE entry_type = 'MODERATION_ACTION'")[0][0])
    )
    assert isinstance(payload, dict) and payload["case_id"] == rid and payload["reason_code"] == "HARASSMENT"
    assert w.scalar("SELECT case_id FROM audit_event WHERE action = 'MODERATION_ACTION'") == rid


def test_remove_evidence_hides_only(world: World) -> None:
    w = world
    c = cast(w)
    m = disputed(w, c)
    staff = Staff(w)
    ev = evidence_id_of(w, m.id)
    before = w.scalar("SELECT status FROM market WHERE id = %s", m.id)
    hashes = w.rows("SELECT content_hash, descriptor_salt FROM evidence_item WHERE id = %s", ev)
    r = removal(staff, "evidence", ev, "not evidence")
    assert r.status_code == 200 and r.json()["data"]["target"] == {"type": "EVIDENCE", "id": str(ev)}
    assert w.scalar("SELECT status FROM market WHERE id = %s", m.id) == before  # no market effect, no YAP
    assert w.rows("SELECT content_hash, descriptor_salt FROM evidence_item WHERE id = %s", ev) == hashes  # hash stays
    assert w.rows("SELECT target_type, target_id FROM hidden_content") == [("EVIDENCE", ev)]
    problem(removal(staff, "evidence", ev), 404, "NOT_FOUND")


def test_removal_authorization_validation_and_replay(world: World) -> None:
    w = world
    c = cast(w)
    staff = Staff(w)
    m = make_market(w, c.alice, c.cid)
    cmt = comment(c.bob, m.id)
    same_404(c.carol.post(f"/api/v1/staff/comments/{cmt}/removal", {"reason": "x"}),
             c.carol.post(f"/api/v1/staff/comments/{uuid4()}/removal", {"reason": "x"}))  # fmt: skip
    same_404(c.carol.post(f"/api/v1/staff/evidence/{uuid4()}/removal", {"reason": "x"}),
             c.carol.get("/api/v1/staff/no-such-route"))  # fmt: skip
    problem(removal(staff, "comments", uuid4()), 404, "NOT_FOUND")
    problem(staff.post(f"/api/v1/staff/comments/{cmt}/removal", {}), 400, "VALIDATION_FAILED")
    problem(staff.post(f"/api/v1/staff/comments/{cmt}/removal", {"reason": ""}), 400, "VALIDATION_FAILED")
    problem(staff.post(f"/api/v1/staff/comments/{cmt}/removal", {"reason": "x", "other": 1}), 400, "VALIDATION_FAILED")
    key = uuid4()
    first = staff.post(f"/api/v1/staff/comments/{cmt}/removal", {"reason": "once"}, key=key)
    again = staff.post(f"/api/v1/staff/comments/{cmt}/removal", {"reason": "once"}, key=key)
    assert first.status_code == 200 and again.headers["Idempotent-Replayed"] == "true" and again.json() == first.json()
    assert w.scalar("SELECT count(*) FROM moderation_action") == 1
    gone = comment(c.bob, m.id, "deleted later")
    assert c.bob.client.delete(f"/api/v1/markets/{m.id}/comments/{gone}",
                               headers=c.bob.session.write_headers(key=uuid4())).status_code == 204  # fmt: skip
    problem(removal(staff, "comments", gone), 409, "INVALID_STATE")  # nothing to hide
    w.advance_clock(600)
    problem(removal(staff, "comments", comment(c.carol, m.id)), 403, "STEP_UP_REQUIRED")
