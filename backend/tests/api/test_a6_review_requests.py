"""Stream A (M1.6): screening wired into createMarket (D68/D77, T-SEC-19) and the review-request workflow (D67, D79,
SEC-MO6/MO7, SEC-MA1) through the API on PostgreSQL 18 — held submissions create nothing member-visible, approval
re-runs creation and never bypasses consent, rejection is audit-only, expiry, ≤ 3 pending, staff authorization and
audit visibility."""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID, uuid4

import pytest
from psycopg_pool import ConnectionPool

from tests.markets.a_support import (
    Staff,
    audit_rows,
    consent,
    decide,
    draft_hash,
    held,
    log_count,
    problem,
    same_404,
    setup,
)
from tests.markets.test_screening import OWNER_EXAMPLES
from tests.markets.world import World, make_world, market_body
from tests.support.testdb import TestDatabase
from yapbet.identity import audit_view
from yapbet.platform import screening

pytestmark = pytest.mark.db


@pytest.fixture
def world(db: TestDatabase, app_pool: ConnectionPool) -> Iterator[World]:
    yield from make_world(db, app_pool)


# --- T-SEC-19: screening at creation ---------------------------------------------------------------------------------


def test_t_sec_19_owner_examples_and_technical_text_create_without_hold(world: World) -> None:
    w = world
    (alice, *_), cid = setup(w, 2)
    texts = [*OWNER_EXAMPLES, "Will JIRA-1234 and commit 3f1c2b8e9a0d4c6e8f7a1b2c3d4e5f60718293a4 land by 2026-12-31?",
             "Will tx 8f4e2a89161234567aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa confirm before v1.2.3?"]  # fmt: skip
    for text in texts:
        r = alice.post(f"/api/v1/communities/{cid}/markets", market_body(w, cid, question=text))
        assert r.status_code == 201, (text, r.text)
    versions = {r[0] for r in w.rows("SELECT screening_version FROM market WHERE community_id = %s", cid)}
    assert versions == {screening.CURRENT_VERSION}
    assert w.scalar("SELECT count(*) FROM review_request") == 0


def test_t_sec_19_personal_data_rejects_keywords_hold_without_creating_anything(world: World) -> None:
    w = world
    (alice, bob, carol, _dave), cid = setup(w)
    before = log_count(w, cid)
    body = problem(alice.post(f"/api/v1/communities/{cid}/markets",
                              market_body(w, cid, yes_criteria="He answers +7 912 345-67-89")), 422, "PROHIBITED_TOPIC")  # fmt: skip
    assert body["params"]["categories"] == ["X15"]
    rr = held(alice, w, cid)  # X8 keyword: held, never rejected (D77)
    assert rr["status"] == "PENDING" and rr["kind"] == "MARKET" and rr["created_item"] is None
    hard = held(alice, w, cid, question="Will Ivan die before the release ships?")  # X4: a former "hard" category
    assert hard["status"] == "PENDING"
    display = w.scalar("SELECT display_name FROM app_user WHERE id = %s", bob.user_id)
    named = held(alice, w, cid, question=f"Will {display} finish the migration this week?")
    assert named["status"] == "PENDING"
    cats = w.rows("SELECT matched_categories, screening_version FROM review_request ORDER BY created_at")
    assert "X8" in cats[0][0] and "X4" in cats[1][0] and "MEMBER_NAMED" in cats[2][0]
    assert {c[1] for c in cats} == {screening.CURRENT_VERSION}
    # nothing created, locked, logged or visible to others (SEC-MO6)
    assert w.scalar("SELECT count(*) FROM market WHERE community_id = %s", cid) == 0
    assert w.scalar("SELECT count(*) FROM ledger_account WHERE kind = 'MARKET_ESCROW'") == 0
    assert log_count(w, cid) == before
    assert (
        alice.get("/api/v1/users/me/review-requests").json()["data"][0]["review_request_id"]
        == named["review_request_id"]
    )
    assert bob.get("/api/v1/users/me/review-requests").json()["data"] == []
    assert carol.get(f"/api/v1/communities/{cid}/markets", view="OPEN").json()["data"] == []
    # at most 3 pending per member and community (RL-4: VALIDATION_FAILED, not 429)
    fourth = problem(alice.post(f"/api/v1/communities/{cid}/markets", market_body(w, cid, question="Will Ivan be fired?")),
                     400, "VALIDATION_FAILED")  # fmt: skip
    assert fourth["errors"][0]["code"] == "TOO_MANY"
    ok = alice.post(f"/api/v1/communities/{cid}/markets", market_body(w, cid, question="Will the build pass tonight?"))
    assert ok.status_code == 201, ok.text  # unheld creation is unaffected


def test_a_subject_set_means_member_names_do_not_hold(world: World) -> None:
    w = world
    (alice, bob, _carol, _dave), cid = setup(w)
    r = alice.post(f"/api/v1/communities/{cid}/markets",
                   market_body(w, cid, question="Will Bob ship the release by Friday?",
                               subject_member_id=w.member_id(cid, bob)))  # fmt: skip
    assert r.status_code == 201 and r.json()["data"]["status"] == "PENDING_CONSENT", r.text


# --- D67: staff list, approve, reject, expire --------------------------------------------------------------------------


def test_d67_staff_authorization_and_listing(world: World) -> None:
    w = world
    (alice, bob, *_), cid = setup(w)
    rr = held(alice, w, cid)
    operator, moderator = Staff(w), Staff(w, "MODERATOR")
    for staff in (operator, moderator):
        r = staff.get("/api/v1/staff/review-requests")
        assert r.status_code == 200, r.text
        item = r.json()["data"][0]
        assert item["review_request"]["review_request_id"] == rr["review_request_id"]
        assert item["submitter_user_id"] == str(alice.user_id) and "X8" in item["matched_categories"]
        assert item["payload"]["question"] == "Will Ivan be arrested this year?"
    # members never reach the staff routes; staff never reach the member list (404 as for an unknown route)
    same_404(bob.get("/api/v1/staff/review-requests"), bob.get("/api/v1/staff/no-such-route"))
    same_404(bob.post(f"/api/v1/staff/review-requests/{rr['review_request_id']}/decision",
                      {"decision": "APPROVE", "staff_note": "x"}),
             bob.post(f"/api/v1/staff/review-requests/{uuid4()}/decision", {"decision": "APPROVE", "staff_note": "x"}))  # fmt: skip
    assert operator.get("/api/v1/users/me/review-requests").status_code == 404
    problem(decide(operator, str(uuid4()), "APPROVE"), 404, "NOT_FOUND")
    problem(decide(operator, rr["review_request_id"], "MAYBE"), 400, "VALIDATION_FAILED")
    problem(operator.post(f"/api/v1/staff/review-requests/{rr['review_request_id']}/decision", {"decision": "REJECT"}),
            400, "VALIDATION_FAILED")  # the staff note is mandatory  # fmt: skip
    # the staff step-up (5 minutes) is required for listing and deciding
    w.advance_clock(600)
    problem(operator.get("/api/v1/staff/review-requests"), 403, "STEP_UP_REQUIRED")
    problem(decide(operator, rr["review_request_id"], "REJECT", rejection_category="X8"), 403, "STEP_UP_REQUIRED")


def test_d67_approval_creates_through_the_normal_transition_and_logs_only_its_entries(world: World) -> None:
    w = world
    (alice, bob, carol, _dave), cid = setup(w)
    rr = held(alice, w, cid)
    with_subject = held(alice, w, cid, question="Will Bob be arrested for jaywalking?",
                        subject_member_id=w.member_id(cid, bob))  # fmt: skip
    operator = Staff(w, "MODERATOR")
    before = log_count(w, cid)
    r = decide(operator, rr["review_request_id"], "APPROVE", "not about a crime")
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["status"] == "APPROVED" and data["created_item"]["type"] == "MARKET"
    assert "decision_reason" not in data and data["author_message"] is None  # the staff note stays in the audit
    assert "not about a crime" not in r.text
    mid = UUID(data["created_item"]["id"])
    assert w.rows("SELECT status, created_by_user_id, screening_version FROM market WHERE id = %s", mid) == [
        ("OPEN", alice.user_id, screening.CURRENT_VERSION)]  # fmt: skip
    types = [r[0] for r in w.rows("SELECT entry_type FROM log_entry WHERE community_id = %s AND idx >= %s ORDER BY idx",
                                  cid, before)]  # fmt: skip
    assert types == ["MARKET_OPENED"]  # no MODERATION_ACTION for review decisions (D79)
    assert w.scalar("SELECT count(*) FROM moderation_action") == 0
    # with a subject the approved market awaits consent (approval never bypasses consent)
    r = decide(operator, with_subject["review_request_id"], "APPROVE", "fine")
    assert r.status_code == 200, r.text
    pending = r.json()["data"]["created_item"]["id"]
    assert w.scalar("SELECT status FROM market WHERE id = %s", UUID(pending)) == "PENDING_CONSENT"
    assert log_count(w, cid) == before + 1
    assert consent(bob, pending, draft_hash(w, pending)).status_code == 200
    problem(
        decide(operator, rr["review_request_id"], "REJECT", rejection_category="X8"),
        409,
        "INVALID_STATE",
        "ALREADY_DECIDED",
    )
    audit = audit_rows(w, "STAFF_REVIEW_REQUEST_APPROVED")
    assert [(a[0], a[1], a[2], a[3], a[4]) for a in audit] == [
        ("STAFF", operator.user_id, "review_request", UUID(rr["review_request_id"]), "not about a crime"),
        ("STAFF", operator.user_id, "review_request", UUID(with_subject["review_request_id"]), "fine"),
    ]
    assert audit[0][5]["market_id"] == str(mid)
    del carol


def test_d67_approval_re_validates_closing_time_and_membership(world: World) -> None:
    w = world
    (alice, bob, carol, _dave), cid = setup(w)
    late = alice.post(f"/api/v1/communities/{cid}/markets",
                      market_body(w, cid, close_in=20 * 60, question="Will Ivan be arrested this year?"))  # fmt: skip
    assert late.status_code == 202, late.text
    rid = late.json()["data"]["review_request_id"]
    w.advance_clock(10 * 60)  # close_at is now less than 15 minutes ahead
    operator = Staff(w)
    r = decide(operator, rid, "APPROVE", "looks fine")
    assert r.status_code == 200, r.text  # CR-A6: the failed approval is stored, decided once
    data = r.json()["data"]
    assert (data["status"], data["approval_failure"]) == ("APPROVAL_FAILED", "TIMES_NO_LONGER_VALID")
    assert data["created_item"] is None and data["rejection_category"] is None and data["author_message"] is None
    assert "/close_at" not in r.text and "TOO_EARLY" not in r.text and "looks fine" not in r.text
    assert w.scalar("SELECT status FROM review_request WHERE id = %s", UUID(rid)) == "APPROVAL_FAILED"
    assert w.scalar("SELECT count(*) FROM market WHERE community_id = %s", cid) == 0
    assert w.scalar("SELECT count(*) FROM ledger_account WHERE kind = 'MARKET_ESCROW'") == 0  # savepoint rolled back
    assert audit_rows(w, "STAFF_REVIEW_REQUEST_APPROVED") == []
    failed = audit_rows(w, "STAFF_REVIEW_REQUEST_APPROVAL_FAILED")
    assert len(failed) == 1 and failed[0][4] == "looks fine"
    assert "/close_at TOO_EARLY" in failed[0][5]["failure"]  # the internal detail: restricted audit only
    assert failed[0][5]["approval_failure"] == "TIMES_NO_LONGER_VALID"
    # the submitter sees the private decision status with the author-facing class (D79, decision 5)
    mine = alice.get("/api/v1/users/me/review-requests").json()["data"]
    assert (mine[0]["status"], mine[0]["approval_failure"]) == ("APPROVAL_FAILED", "TIMES_NO_LONGER_VALID")
    problem(decide(operator, rid, "APPROVE"), 409, "INVALID_STATE", "ALREADY_DECIDED")
    # a resolver who left: the approval fails on re-validation too
    gone = held(bob, w, cid, resolver_member_id=w.member_id(cid, carol))
    w.owner.execute("UPDATE yapbet.membership SET status = 'LEFT', left_at = now() WHERE community_id = %s AND user_id = %s",
                    (cid, carol.user_id))  # fmt: skip
    r = decide(operator, gone["review_request_id"], "APPROVE")
    assert r.status_code == 200 and r.json()["data"]["status"] == "APPROVAL_FAILED"
    assert r.json()["data"]["approval_failure"] == "ROLE_NOT_AVAILABLE"
    assert "resolver" not in r.text and str(carol.user_id) not in r.text
    # a rejection stores its category (CR-A6) and shows it to the submitter
    other = held(bob, w, cid)
    r = decide(operator, other["review_request_id"], "REJECT", "about a person", rejection_category="X8")
    assert r.status_code == 200 and r.json()["data"]["status"] == "REJECTED"
    assert r.json()["data"]["rejection_category"] == "X8"
    mine = bob.get("/api/v1/users/me/review-requests").json()["data"]
    assert {x["status"]: x["rejection_category"] for x in mine} == {"REJECTED": "X8", "APPROVAL_FAILED": None}


def test_d79_rejection_is_audit_only_and_the_submitter_sees_the_reason(world: World) -> None:
    w = world
    (alice, bob, *_), cid = setup(w)
    rr = held(alice, w, cid)
    before = log_count(w, cid)
    operator = Staff(w)
    r = decide(operator, rr["review_request_id"], "REJECT", "about a named person's arrest", rejection_category="X8",
               author_message="Markets about a person being arrested are not allowed here.")  # fmt: skip
    assert r.status_code == 200 and r.json()["data"]["status"] == "REJECTED", r.text
    assert log_count(w, cid) == before
    assert w.scalar("SELECT count(*) FROM moderation_action") == 0
    mine = alice.get("/api/v1/users/me/review-requests", community_id=str(cid)).json()["data"]
    assert (mine[0]["status"], mine[0]["rejection_category"], mine[0]["author_message"]) == (
        "REJECTED", "X8", "Markets about a person being arrested are not allowed here.")  # fmt: skip
    assert alice.get("/api/v1/users/me/review-requests", community_id=str(uuid4())).json()["data"] == []
    assert bob.get("/api/v1/users/me/review-requests").json()["data"] == []
    for view in ("OPEN", "MINE", "PENDING_CONSENT"):
        assert bob.get(f"/api/v1/communities/{cid}/markets", view=view).json()["data"] == []
    audit = audit_rows(w, "STAFF_REVIEW_REQUEST_REJECTED")
    assert len(audit) == 1 and audit[0][4] == "about a named person's arrest"
    assert audit[0][5]["rejection_category"] == "X8"


def test_d79_audit_visibility_operator_moderator_and_members(world: World) -> None:
    w = world
    (alice, bob, *_), cid = setup(w)
    rr = held(alice, w, cid)
    operator, moderator = Staff(w), Staff(w, "MODERATOR")
    assert decide(moderator, rr["review_request_id"], "REJECT", "no", rejection_category="X8").status_code == 200
    same_404(bob.get("/api/v1/staff/audit-events"), bob.get("/api/v1/staff/no-such-route"))  # members: never
    assert audit_view.TARGET_TYPES["review_request"] == "REVIEW_REQUEST"  # CR-A1 applied at integration
    for staff in (operator, moderator):  # moderators see moderation entries (row 47, c22)
        events = staff.get("/api/v1/staff/audit-events").json()["data"]
        found = [e for e in events if e["action"] == "STAFF_REVIEW_REQUEST_REJECTED"]
        assert len(found) == 1 and found[0]["target"] == {"type": "REVIEW_REQUEST", "id": rr["review_request_id"]}
        assert found[0]["reason"] == "no" and found[0]["actor"]["kind"] == "STAFF"


def test_d67_expiry_after_72_hours(world: World) -> None:
    w = world
    (alice, *_), cid = setup(w, 2)
    rr = held(alice, w, cid)
    w.advance_clock(72 * 3600)
    mine = alice.get("/api/v1/users/me/review-requests").json()["data"]
    assert mine[0]["status"] == "EXPIRED"  # shown as expired before the job writes it
    operator = Staff(w)
    assert operator.get("/api/v1/staff/review-requests").json()["data"] == []
    problem(decide(operator, rr["review_request_id"], "APPROVE"), 409, "INVALID_STATE", "ALREADY_DECIDED")
    assert w.rows("SELECT status, decided_by_user_id FROM review_request WHERE id = %s", UUID(rr["review_request_id"])) == [
        ("EXPIRED", None)]  # fmt: skip
    # expired requests no longer count toward the three pending
    for _ in range(3):
        held(alice, w, cid)


def test_sec_ma1_three_rejections_pause_creation_for_seven_days(world: World) -> None:
    w = world
    (alice, bob), cid = setup(w, 2)
    operator = Staff(w)
    for _ in range(3):
        rr = held(alice, w, cid)
        assert decide(operator, rr["review_request_id"], "REJECT", "no", rejection_category="X8").status_code == 200
    problem(alice.post(f"/api/v1/communities/{cid}/markets", market_body(w, cid)), 403, "CREATION_RESTRICTED")
    assert bob.post(f"/api/v1/communities/{cid}/markets", market_body(w, cid)).status_code == 201
    w.advance_clock(7 * 86400 + 60)
    operator = Staff(w)
    assert alice.post(f"/api/v1/communities/{cid}/markets", market_body(w, cid)).status_code == 201


def test_list_my_review_requests_pages_with_cursors(world: World) -> None:
    w = world
    (alice, *_), cid = setup(w, 2)
    ids = [held(alice, w, cid)["review_request_id"] for _ in range(3)]
    first = alice.get("/api/v1/users/me/review-requests", limit="2")
    assert first.status_code == 200 and len(first.json()["data"]) == 2 and first.json()["next_cursor"]
    second = alice.get("/api/v1/users/me/review-requests", limit="2", cursor=first.json()["next_cursor"])
    got = [r["review_request_id"] for r in first.json()["data"] + second.json()["data"]]
    assert got == list(reversed(ids)) and second.json()["next_cursor"] is None
    problem(alice.get("/api/v1/users/me/review-requests", community_id="nope"), 400, "VALIDATION_FAILED")


# --- owner decision 5 (M1.6 acceptance): author-facing reason vs internal staff note -------------------------------

STAFF_NOTE = "INTERNAL: reported by carol@example.test; matched term 'arrested'; staff thread #4411"
AUTHOR_MESSAGE = "Markets about whether a person will be arrested are not allowed. You may ask about a public event."


def _texts(resp: object) -> str:
    return str(getattr(resp, "text", ""))


def test_decision_5_the_submitter_sees_only_the_author_facing_reason(world: World) -> None:
    w = world
    (alice, bob, carol, _dave), cid = setup(w)
    rr = held(alice, w, cid)  # matched X8 (and the term itself) at screening
    # the 202 answer of the held submission names no matched category or term
    assert set(rr) >= {"status", "review_request_id"} and "matched_categories" not in rr
    assert "X8" not in str(rr) and "arrest" not in str({k: v for k, v in rr.items() if k != "title"})
    moderator = Staff(w, "MODERATOR")
    r = decide(moderator, rr["review_request_id"], "REJECT", STAFF_NOTE, rejection_category="X3",
               author_message=AUTHOR_MESSAGE)  # fmt: skip
    assert r.status_code == 200, r.text
    for resp in (r, alice.get("/api/v1/users/me/review-requests"),
                 alice.get("/api/v1/users/me/review-requests", community_id=str(cid))):  # fmt: skip
        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]
        item = data[0] if isinstance(data, list) else data
        assert (item["status"], item["rejection_category"], item["author_message"], item["approval_failure"]) == (
            "REJECTED", "X3", AUTHOR_MESSAGE, None)  # fmt: skip
        assert "decision_reason" not in item and "staff_note" not in item and "matched_categories" not in item
        text = _texts(resp)
        for secret in ("INTERNAL", "carol@example.test", "#4411", str(moderator.user_id), "X8", "MEMBER_NAMED",
                       "screening-"):  # fmt: skip
            assert secret not in text, (secret, text)
    # the restricted audit log keeps the staff note (reason) and the author-facing parts (details)
    audit = audit_rows(w, "STAFF_REVIEW_REQUEST_REJECTED")
    assert len(audit) == 1 and audit[0][4] == STAFF_NOTE
    assert audit[0][5]["rejection_category"] == "X3" and audit[0][5]["author_message"] == AUTHOR_MESSAGE
    # the staff note is not stored on the request row at all
    row = w.rows("SELECT row_to_json(r)::text FROM review_request r WHERE id = %s", UUID(rr["review_request_id"]))
    assert STAFF_NOTE not in row[0][0]
    # operators and moderators read the staff note in the audit view (SEC-AL6); members never reach it
    for staff in (Staff(w), moderator):
        events = staff.get("/api/v1/staff/audit-events").json()["data"]
        found = [e for e in events if e["action"] == "STAFF_REVIEW_REQUEST_REJECTED"]
        assert len(found) == 1 and found[0]["reason"] == STAFF_NOTE
    for member in (alice, bob):
        assert member.get("/api/v1/staff/audit-events").status_code == 404
    del carol


def test_decision_5_a_failed_approval_shows_only_the_failure_class(world: World) -> None:
    w = world
    (alice, bob, carol, _dave), cid = setup(w)
    gone = held(alice, w, cid, resolver_member_id=w.member_id(cid, carol))
    w.owner.execute("UPDATE yapbet.membership SET status = 'LEFT', left_at = now() WHERE community_id = %s AND user_id = %s",
                    (cid, carol.user_id))  # fmt: skip
    operator = Staff(w)
    r = decide(operator, gone["review_request_id"], "APPROVE", STAFF_NOTE)
    assert r.status_code == 200 and r.json()["data"]["approval_failure"] == "ROLE_NOT_AVAILABLE", r.text
    mine = alice.get("/api/v1/users/me/review-requests")
    item = mine.json()["data"][0]
    assert (item["status"], item["approval_failure"], item["author_message"], item["rejection_category"]) == (
        "APPROVAL_FAILED", "ROLE_NOT_AVAILABLE", None, None)  # fmt: skip
    for secret in ("NOT_A_MEMBER", "/resolver_member_id", str(carol.user_id), "INTERNAL", str(operator.user_id)):
        assert secret not in mine.text and secret not in r.text
    failed = audit_rows(w, "STAFF_REVIEW_REQUEST_APPROVAL_FAILED")
    assert failed[0][4] == STAFF_NOTE and "/resolver_member_id NOT_A_MEMBER" in failed[0][5]["failure"]
    del bob


@pytest.mark.parametrize(
    ("body", "pointer", "code"),
    [
        ({"decision": "REJECT", "staff_note": "n"}, "/author_message", "REQUIRED"),
        ({"decision": "APPROVE", "staff_note": "n", "author_message": "fine"}, "/author_message", "NOT_ALLOWED"),
        ({"decision": "APPROVE", "staff_note": "n", "rejection_category": "X8"}, "/rejection_category", "NOT_ALLOWED"),
        ({"decision": "REJECT", "staff_note": "n", "author_message": "x" * 1001}, "/author_message", "TOO_LONG"),
        ({"decision": "REJECT", "staff_note": "n", "author_message": "\u202e\u200b"}, "/author_message", "TOO_SHORT"),
        ({"decision": "REJECT", "author_message": "a"}, "/staff_note", "REQUIRED"),
        ({"decision": "REJECT", "reason": "the old field", "rejection_category": "X8"}, "/reason", "UNKNOWN_FIELD"),
    ],
)
def test_decision_5_request_validation(world: World, body: dict[str, str], pointer: str, code: str) -> None:
    w = world
    (alice, *_), cid = setup(w, 2)
    rr = held(alice, w, cid)
    operator = Staff(w)
    resp = operator.post(f"/api/v1/staff/review-requests/{rr['review_request_id']}/decision", body)
    err = problem(resp, 400, "VALIDATION_FAILED")
    assert {(e["pointer"], e["code"]) for e in err["errors"]} >= {(pointer, code)}, err
    assert w.scalar("SELECT status FROM review_request WHERE id = %s", UUID(rr["review_request_id"])) == "PENDING"


def test_decision_5_a_rejection_with_an_author_message_only_and_no_member_visible_effect(world: World) -> None:
    """A held ``MEMBER_NAMED`` submission (no prohibited category applies) is rejected with a message to the author
    only; nothing any other member sees changes: community, activity feed, markets and the community log."""
    w = world
    (alice, bob, carol, _dave), cid = setup(w)
    display = w.scalar("SELECT display_name FROM app_user WHERE id = %s", bob.user_id)
    named = held(alice, w, cid, question=f"Will {display} finish the migration this week?")

    def seen() -> list[object]:
        out = []
        for path, params in ((f"/api/v1/communities/{cid}", {}), (f"/api/v1/communities/{cid}/activity", {}),
                             (f"/api/v1/communities/{cid}/markets", {"view": "OPEN"}),
                             (f"/api/v1/communities/{cid}/log/entries", {})):  # fmt: skip
            resp = carol.get(path, **params)
            assert resp.status_code == 200, (path, resp.text)
            out.append(resp.json()["data"])
        return out

    before, logs, outbox = seen(), log_count(w, cid), w.scalar("SELECT count(*) FROM outbox_message")
    r = decide(Staff(w), named["review_request_id"], "REJECT", "names Bob without consent",
               author_message="Set the member as the subject so they can consent, then submit again.")  # fmt: skip
    assert r.status_code == 200 and r.json()["data"]["rejection_category"] is None, r.text
    assert seen() == before and log_count(w, cid) == logs
    assert w.scalar("SELECT count(*) FROM outbox_message") == outbox
    assert w.scalar("SELECT count(*) FROM moderation_action") == 0
