"""Stream C (M1.8, D113, contracts §7.4): ``reportContent`` and the one staff queue — every target and category, the
refusals, reporter identity staff-only, queue paging, decisions (dismiss, hide, remove through stream B's functions),
audit and log content, the author told the category only, idempotent replay and concurrent decisions."""

from __future__ import annotations

import json
import threading
from typing import Any
from uuid import UUID, uuid4

import pytest
from yapbet_canonical import parse_canonical_value

from tests.challenges.c_support import disagree
from tests.challenges.support import closed, pair
from tests.challenges.test_f_challenges import propose as ch_propose
from tests.markets.a_support import Staff, audit_rows, log_count, problem, same_404, subject_market
from tests.markets.s0_support import close_market, place
from tests.markets.world import World
from tests.moderation.support import (
    cast,
    comment,
    decide,
    disputed,
    evidence_id_of,
    make_market,
    propose,
    report,
)
from yapbet.moderation import reports as mod_reports
from yapbet.moderation import wiring as mod_reports_wiring

pytestmark = pytest.mark.db

CATEGORIES = ("PROHIBITED_TOPIC", "HARASSMENT", "SPAM", "MISLEADING_RULES", "PERSONAL_DATA", "OTHER")


def rows(w: World, table: str = "report") -> list[tuple[Any, ...]]:
    return w.rows(
        f"SELECT id, reporter_user_id, target_type, target_id, category, status FROM {table} ORDER BY created_at"
    )


def notes(w: World, user: UUID, kind: str | None = None) -> list[dict[str, Any]]:
    got = w.rows(
        "SELECT kind, payload, community_id FROM notification WHERE user_id = %s AND (%s::text IS NULL OR kind = %s)"
        " ORDER BY created_at, id",
        user, kind, kind,
    )  # fmt: skip
    return [{"kind": k, "payload": p, "community_id": c} for k, p, c in got]


# --- reportContent -------------------------------------------------------------------------------------------------


def test_report_every_target_and_every_category(world: World) -> None:
    w = world
    c = cast(w)
    staff = Staff(w)
    markets = [make_market(w, c.alice, c.cid) for _ in range(3)]
    targets = [("MARKET", m.id) for m in markets] + [("COMMENT", comment(c.bob, m.id)) for m in markets]
    seen: set[UUID] = set()
    for (ttype, tid), category in zip(targets, CATEGORIES, strict=True):
        extra: dict[str, Any] = {"prohibited_category": "X8"} if category == "PROHIBITED_TOPIC" else {}
        r = report(c.carol, c.cid, ttype, tid, category, text="please look", **extra)
        assert r.status_code == 201, r.text
        data = r.json()["data"]
        assert data["status"] == "OPEN" and data["handled_by"] == "STAFF" and data["is_mine"] is True
        assert data["category"] == category and data["target"] == {"type": ttype, "id": str(tid)}
        assert data["text"] == "please look" and ("prohibited_category" in data) == (category == "PROHIBITED_TOPIC")
        assert "reporter_user_id" not in data and "community_id" not in data
        seen.add(UUID(data["report_id"]))
    assert {r[0] for r in rows(w)} == seen and all(r[5] == "OPEN" for r in rows(w))
    # REPORT_FILED goes to staff only: never to a member
    assert len(notes(w, staff.user_id, "REPORT_FILED")) == len(CATEGORIES)
    for member in (c.alice, c.bob, c.carol, c.dave, c.erin, c.frank):
        assert notes(w, member.user_id, "REPORT_FILED") == []


def test_report_challenge_and_evidence_targets(world: World) -> None:
    w = world
    c = cast(w)
    m = make_market(w, c.alice, c.cid)

    place(m, c.bob, "YES", 30_000_000)
    place(m, c.carol, "NO", 20_000_000)
    close_market(w, m)

    assert propose(c.alice, m.id).status_code == 201
    evidence = evidence_id_of(w, m.id)
    r = report(c.dave, c.cid, "EVIDENCE", evidence, "SPAM")
    assert r.status_code == 201, r.text
    p = pair(w)
    s = closed(p, a=1_000_000, c=600_000, f=250_000)
    r = report(p.third, p.cid, "CHALLENGE", s.chid, "MISLEADING_RULES", text="unclear terms")
    assert r.status_code == 201, r.text
    assert {x[2] for x in rows(w)} == {"EVIDENCE", "CHALLENGE"}


def test_duplicate_report_returns_the_existing_one_and_replay_is_idempotent(world: World) -> None:
    w = world
    c = cast(w)
    Staff(w)
    m = make_market(w, c.alice, c.cid)
    first = report(c.carol, c.cid, "MARKET", m.id, "SPAM", text="a")
    assert first.status_code == 201
    again = report(c.carol, c.cid, "MARKET", m.id, "OTHER", text="b")  # a new key, the same target
    assert again.status_code == 200
    assert again.json()["data"]["report_id"] == first.json()["data"]["report_id"]
    assert again.json()["data"]["category"] == "SPAM" and again.json()["data"]["text"] == "a"
    key = uuid4()
    body = {"target": {"type": "MARKET", "id": str(m.id)}, "category": "OTHER"}
    other = c.dave.post(f"/api/v1/communities/{c.cid}/reports", body, key=key)
    replay = c.dave.post(f"/api/v1/communities/{c.cid}/reports", body, key=key)
    assert other.status_code == replay.status_code == 201
    assert replay.headers["Idempotent-Replayed"] == "true" and replay.json() == other.json()
    assert len(rows(w)) == 2  # one per reporter and target
    assert w.scalar("SELECT count(*) FROM notification WHERE kind = 'REPORT_FILED'") == 2  # one staff, two reports


def test_concurrent_duplicates_by_one_reporter_make_one_report(world: World) -> None:
    w = world
    c = cast(w)
    m = make_market(w, c.alice, c.cid)
    out: list[int] = []

    def go() -> None:
        out.append(report(c.carol, c.cid, "MARKET", m.id, "SPAM").status_code)

    threads = [threading.Thread(target=go) for _ in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(out) == [200, 200, 200, 201]
    assert len(rows(w)) == 1


def test_report_refusals(world: World) -> None:
    w = world
    c = cast(w)
    staff = Staff(w)
    outsider = w.member("Outsider")
    m = make_market(w, c.alice, c.cid)
    cmt = comment(c.bob, m.id)
    other_cid = w.community(c.erin, [])
    other_m = make_market(w, c.erin, other_cid)
    unknown = uuid4()
    base = report(c.carol, c.cid, "MARKET", unknown, "SPAM")
    # one byte-identical 404 for: unknown target, target of another community, non-member reporter, hidden content
    same_404(base, report(c.carol, c.cid, "MARKET", other_m.id, "SPAM"))
    same_404(base, report(outsider, c.cid, "MARKET", m.id, "SPAM"))
    same_404(base, report(c.carol, other_cid, "MARKET", m.id, "SPAM"))
    same_404(base, c.carol.post(f"/api/v1/communities/{uuid4()}/reports",
                                {"target": {"type": "MARKET", "id": str(m.id)}, "category": "SPAM"}))  # fmt: skip
    # staff have no member route
    assert staff.post(f"/api/v1/communities/{c.cid}/reports",
                      {"target": {"type": "MARKET", "id": str(m.id)}, "category": "SPAM"}).status_code == 404  # fmt: skip
    # a hidden comment cannot be reported (it is a removal notice) and a deleted one has nothing to report
    r = report(c.carol, c.cid, "COMMENT", cmt, "SPAM")
    assert r.status_code == 201
    assert decide(staff, r.json()["data"]["report_id"], "MARK_ACTIONED").status_code == 200
    same_404(base, report(c.dave, c.cid, "COMMENT", cmt, "SPAM"))
    gone = comment(c.bob, m.id, "to be deleted")
    assert (
        c.bob.client.delete(
            f"/api/v1/markets/{m.id}/comments/{gone}", headers=c.bob.session.write_headers(key=uuid4())
        ).status_code
        == 204
    )
    same_404(base, report(c.carol, c.cid, "COMMENT", gone, "SPAM"))
    # validation
    for body in (
        {"category": "SPAM"},
        {"target": {"type": "MARKET", "id": str(m.id)}},
        {"target": {"type": "MEMBER", "id": str(m.id)}, "category": "SPAM"},  # members are not a reportable target
        {"target": {"type": "MARKET", "id": str(m.id)}, "category": "NOPE"},
        {"target": {"type": "MARKET", "id": str(m.id)}, "category": "SPAM", "text": "x" * 501},
        {"target": {"type": "MARKET", "id": str(m.id)}, "category": "SPAM", "prohibited_category": "X8"},
        {"target": {"type": "MARKET", "id": str(m.id)}, "category": "PROHIBITED_TOPIC", "prohibited_category": "X17"},
        {"target": {"type": "MARKET", "id": str(m.id)}, "category": "SPAM", "extra": 1},
    ):
        problem(c.carol.post(f"/api/v1/communities/{c.cid}/reports", body), 400, "VALIDATION_FAILED")
    # personal data in the text is the only screening (the reliable patterns; no keyword work, D102/D105)
    body = problem(
        report(c.carol, c.cid, "MARKET", m.id, "OTHER", text="call +7 912 345-67-89"), 400, "VALIDATION_FAILED"
    )
    assert body["errors"][0]["pointer"] == "/text" and "X15" not in json.dumps(body)
    ok = report(c.carol, c.cid, "MARKET", m.id, "OTHER", text="Will Ivan be arrested? looks like a threat")
    assert ok.status_code == 201  # a keyword never rejects a report


def test_pending_consent_and_dispute_evidence_are_invisible_to_those_who_may_not_see_them(world: World) -> None:
    w = world
    c = cast(w)

    pending = subject_market(w, c.cid, c.alice, c.bob)
    base = report(c.dave, c.cid, "MARKET", uuid4(), "SPAM")
    same_404(base, report(c.dave, c.cid, "MARKET", pending["market_id"], "SPAM"))  # only creator and subject see it
    assert report(c.alice, c.cid, "MARKET", pending["market_id"], "SPAM").status_code == 201
    # evidence of a challenge dispute is for the parties and the decider only (D99)

    p = pair(w)
    s = closed(p, a=1_000_000, c=600_000, f=250_000, arbiter=p.third)
    assert ch_propose(p.proposer, s.chid, "YES").status_code == 200
    assert disagree(p.opponent, s.chid, evidence=[{"kind": "NOTE", "text": "my own evidence"}]).status_code == 200
    ev = UUID(str(w.scalar("SELECT id FROM evidence_item WHERE dispute_claim_id IS NOT NULL")))
    base = report(p.owner, p.cid, "EVIDENCE", uuid4(), "SPAM")
    same_404(base, report(p.owner, p.cid, "EVIDENCE", ev, "SPAM"))  # a member who is neither party nor decider
    for who in (p.proposer, p.opponent, p.third):
        assert report(who, p.cid, "EVIDENCE", ev, "SPAM").status_code == 201


def test_report_rate_limit_counts_per_reporter(world: World) -> None:
    w = world
    c = cast(w)
    ms = [make_market(w, c.alice, c.cid) for _ in range(mod_reports.REPORTS_PER_DAY + 1)]
    codes = [report(c.carol, c.cid, "MARKET", m.id, "SPAM").status_code for m in ms]
    assert codes[: mod_reports.REPORTS_PER_DAY] == [201] * mod_reports.REPORTS_PER_DAY and codes[-1] == 429
    assert report(c.dave, c.cid, "MARKET", ms[0].id, "SPAM").status_code == 201  # per reporter
    assert len(rows(w)) == mod_reports.REPORTS_PER_DAY + 1


def test_reporter_identity_is_staff_only(world: World) -> None:
    w = world
    c = cast(w)
    staff = Staff(w, "MODERATOR")
    m = make_market(w, c.alice, c.cid)
    cmt = comment(c.bob, m.id)
    rid = report(c.carol, c.cid, "COMMENT", cmt, "HARASSMENT", text="rude to me").json()["data"]["report_id"]
    reporter = str(c.carol.user_id)
    assert staff.get(f"/api/v1/staff/reports/{rid}").json()["data"]["reporter_user_id"] == reporter
    assert decide(staff, rid, "MARK_ACTIONED").status_code == 200
    # nothing a member, the author or the community can reach carries the reporter (or the report text)
    for member in (c.alice, c.bob, c.dave):
        for path in (f"/api/v1/markets/{m.id}/comments", f"/api/v1/markets/{m.id}", f"/api/v1/communities/{c.cid}/activity",
                     "/api/v1/users/me/notifications", "/api/v1/users/me/tasks"):  # fmt: skip
            text = member.get(path).text
            assert reporter not in text and "rude to me" not in text and rid not in text
    note = notes(w, c.bob.user_id, "CONTENT_REMOVED")
    assert len(note) == 1 and reporter not in json.dumps(note, default=str)
    assert w.scalar("SELECT count(*) FROM log_entry WHERE convert_from(payload, 'UTF8') LIKE %s", f"%{reporter}%") == 0
    assert w.scalar("SELECT count(*) FROM audit_event WHERE details::text LIKE %s OR reason LIKE %s",
                    f"%{reporter}%", f"%{reporter}%") == 0  # fmt: skip


# --- the staff queue ------------------------------------------------------------------------------------------------


def test_queue_authorization_and_step_up(world: World) -> None:
    w = world
    c = cast(w)
    operator, moderator = Staff(w), Staff(w, "MODERATOR")
    m = make_market(w, c.alice, c.cid)
    rid = report(c.carol, c.cid, "MARKET", m.id, "SPAM").json()["data"]["report_id"]
    for s in (operator, moderator):
        assert s.get("/api/v1/staff/reports").status_code == 200
        assert s.get(f"/api/v1/staff/reports/{rid}").status_code == 200
    for path in ("/api/v1/staff/reports", f"/api/v1/staff/reports/{rid}"):
        same_404(c.bob.get(path), c.bob.get("/api/v1/staff/no-such-route"))
    same_404(c.bob.post(f"/api/v1/staff/reports/{rid}/decision", {"action": "DISMISS", "reason": "x"}),
             c.bob.post(f"/api/v1/staff/reports/{uuid4()}/decision", {"action": "DISMISS", "reason": "x"}))  # fmt: skip
    problem(operator.get(f"/api/v1/staff/reports/{uuid4()}"), 404, "NOT_FOUND")
    problem(decide(operator, uuid4()), 404, "NOT_FOUND")
    w.advance_clock(600)  # the 5-minute staff step-up has lapsed
    problem(operator.get("/api/v1/staff/reports"), 403, "STEP_UP_REQUIRED")
    problem(operator.get(f"/api/v1/staff/reports/{rid}"), 403, "STEP_UP_REQUIRED")
    problem(decide(operator, rid), 403, "STEP_UP_REQUIRED")
    assert w.scalar("SELECT status FROM report WHERE id = %s", UUID(rid)) == "OPEN"


def test_queue_order_paging_and_filters(world: World) -> None:
    w = world
    c = cast(w)
    staff = Staff(w)
    ms = [make_market(w, c.alice, c.cid) for _ in range(5)]
    ids = [report(c.carol, c.cid, "MARKET", m.id, "SPAM").json()["data"]["report_id"] for m in ms]
    assert decide(staff, ids[1]).status_code == 200  # decided: sorts after the open ones, only with status=ALL
    open_ids = [i for k, i in enumerate(ids) if k != 1]
    got = staff.get("/api/v1/staff/reports").json()["data"]
    assert [r["report_id"] for r in got] == open_ids  # OPEN first, oldest first
    everything = staff.get("/api/v1/staff/reports", status="ALL").json()["data"]
    assert [r["report_id"] for r in everything] == [*open_ids, ids[1]]
    assert everything[-1]["status"] == "DISMISSED" and everything[-1]["assigned_to_staff_id"] == str(staff.user_id)
    # keyset paging, limit 2
    seen: list[str] = []
    cursor = None
    for _ in range(5):
        params: dict[str, Any] = {"limit": 2, "status": "ALL"}
        if cursor:
            params["cursor"] = cursor
        page = staff.get("/api/v1/staff/reports", **params).json()
        seen += [r["report_id"] for r in page["data"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert seen == [*open_ids, ids[1]]
    problem(staff.get("/api/v1/staff/reports", status="IN_REVIEW"), 400, "VALIDATION_FAILED")  # no IN_REVIEW (D113)
    problem(staff.get("/api/v1/staff/reports", status="NOPE"), 400, "VALIDATION_FAILED")
    problem(staff.get("/api/v1/staff/reports", bogus=1), 400, "VALIDATION_FAILED")
    problem(staff.get("/api/v1/staff/reports", cursor="garbage"), 400, "INVALID_CURSOR")
    moderator = Staff(w, "MODERATOR")
    cur = staff.get("/api/v1/staff/reports", limit=1).json()["next_cursor"]
    problem(moderator.get("/api/v1/staff/reports", limit=1, cursor=cur), 400, "INVALID_CURSOR")  # bound to the caller


def test_get_report_snapshot_is_audited_and_names_hidden_shows_a_pseudonym_only(world: World) -> None:
    w = world
    c = cast(w)
    staff = Staff(w)
    m = make_market(w, c.alice, c.cid, visibility="NAMES_HIDDEN")

    place(m, c.bob, "YES", 30_000_000)
    cmt = comment(c.bob, m.id, "a names-hidden comment")
    rid = report(c.carol, c.cid, "COMMENT", cmt, "HARASSMENT").json()["data"]["report_id"]
    data = staff.get(f"/api/v1/staff/reports/{rid}").json()["data"]
    snap = data["target_snapshot"]
    label = w.scalar("SELECT label FROM market_pseudonym WHERE market_id = %s AND user_id = %s", m.id, c.bob.user_id)
    assert snap["body"] == "a names-hidden comment" and snap["author_pseudonym"] == label
    blob = json.dumps(snap)
    for ident in (str(c.bob.user_id), w.cmid(c.cid, c.bob), w.member_id(c.cid, c.bob),
                  w.scalar("SELECT display_name FROM app_user WHERE id = %s", c.bob.user_id)):  # fmt: skip
        assert ident not in blob
    audit = audit_rows(w, "STAFF_VIEWED")
    assert len(audit) == 1 and audit[0][:4] == ("STAFF", staff.user_id, "report", UUID(rid))
    assert str(c.carol.user_id) not in json.dumps(audit[0][5])  # the audit never names the reporter
    for target, tid in (("MARKET", m.id),):
        r = report(c.dave, c.cid, target, tid, "OTHER").json()["data"]["report_id"]
        snap = staff.get(f"/api/v1/staff/reports/{r}").json()["data"]["target_snapshot"]
        assert snap["visibility"] == "NAMES_HIDDEN" and "question" in snap
        assert not any(k in snap for k in ("creator", "resolver", "participants", "positions"))


# --- decisions ------------------------------------------------------------------------------------------------------


def test_dismiss_is_audited_only_and_decided_once(world: World) -> None:
    w = world
    c = cast(w)
    staff = Staff(w, "MODERATOR")
    m = make_market(w, c.alice, c.cid)
    rid = report(c.carol, c.cid, "MARKET", m.id, "SPAM").json()["data"]["report_id"]
    before = log_count(w, c.cid)
    problem(decide(staff, rid, "DISMISS", ""), 400, "VALIDATION_FAILED")  # a reason is required
    problem(decide(staff, rid, "START_REVIEW"), 400, "VALIDATION_FAILED")  # no IN_REVIEW
    r = decide(staff, rid, "DISMISS", "not a violation")
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["status"] == "DISMISSED" and data["assigned_to_staff_id"] == str(staff.user_id)
    assert log_count(w, c.cid) == before  # nothing public
    assert (
        w.scalar("SELECT count(*) FROM moderation_action") == 0 and w.scalar("SELECT count(*) FROM hidden_content") == 0
    )
    assert notes(w, c.alice.user_id, "CONTENT_REMOVED") == []
    audit = audit_rows(w, "MODERATION_ACTION")
    assert len(audit) == 1 and audit[0][:5] == ("STAFF", staff.user_id, "report", UUID(rid), "not a violation")
    assert audit[0][5] == {"decision": "DISMISSED", "target_type": "MARKET"}
    assert w.rows("SELECT handled_by_user_id, handled_at IS NOT NULL FROM report WHERE id = %s", UUID(rid)) == [
        (staff.user_id, True)
    ]
    problem(decide(staff, rid, "MARK_ACTIONED"), 409, "INVALID_STATE", "ALREADY_DECIDED")
    problem(decide(Staff(w), rid, "DISMISS"), 409, "INVALID_STATE", "ALREADY_DECIDED")


def test_actioned_comment_is_hidden_logged_audited_and_the_author_told_the_category_only(world: World) -> None:
    w = world
    c = cast(w)
    staff = Staff(w, "MODERATOR")
    m = make_market(w, c.alice, c.cid)
    cmt = comment(c.bob, m.id, "an abusive comment")
    rid = report(c.carol, c.cid, "COMMENT", cmt, "HARASSMENT", text="he insulted me").json()["data"]["report_id"]
    before = log_count(w, c.cid)
    key = uuid4()
    body = {"action": "MARK_ACTIONED", "reason": "violates the house rules"}
    r = staff.post(f"/api/v1/staff/reports/{rid}/decision", body, key=key)
    assert r.status_code == 200, r.text
    assert r.json()["data"]["status"] == "ACTIONED"
    replay = staff.post(f"/api/v1/staff/reports/{rid}/decision", body, key=key)
    assert replay.headers["Idempotent-Replayed"] == "true" and replay.json() == r.json()
    assert log_count(w, c.cid) == before + 1  # exactly one MODERATION_ACTION entry
    action = w.rows(
        "SELECT id, actor_user_id, action, target_type, target_id, report_id, reason FROM moderation_action"
    )
    assert len(action) == 1 and action[0][1:] == (
        staff.user_id,
        "HIDE",
        "COMMENT",
        UUID(cmt),
        UUID(rid),
        "violates the house rules",
    )
    assert w.rows("SELECT target_type, target_id, moderation_action_id FROM hidden_content") == [
        ("COMMENT", UUID(cmt), action[0][0])
    ]
    entry = w.rows("SELECT payload FROM log_entry WHERE community_id = %s AND entry_type = 'MODERATION_ACTION'", c.cid)

    payload = parse_canonical_value(bytes(entry[0][0]))
    assert payload == {
        "case_id": rid,
        "target_type": "COMMENT",
        "target_id": cmt,
        "action": "HIDE",
        "reason_code": "HARASSMENT",
    }
    audit = audit_rows(w, "MODERATION_ACTION")
    assert len(audit) == 1 and audit[0][:5] == (
        "STAFF",
        staff.user_id,
        "market_comment",
        UUID(cmt),
        "violates the house rules",
    )
    assert audit[0][5]["report_id"] == rid and audit[0][5]["decision"] == "HIDDEN"
    assert w.scalar("SELECT case_id FROM audit_event WHERE action = 'MODERATION_ACTION'") == rid
    # the comment is gone from the list; the author is told the category, never the text, reporter, staff or reason
    shown = [x for x in c.dave.get(f"/api/v1/markets/{m.id}/comments").json()["data"] if x["comment_id"] == cmt]
    assert len(shown) == 1 and shown[0]["state"] == "REMOVED" and "an abusive comment" not in json.dumps(shown)
    note = notes(w, c.bob.user_id, "CONTENT_REMOVED")
    assert len(note) == 1 and note[0]["payload"] == {
        "ref": {"type": "COMMENT", "id": cmt},
        "params": {"category": "HARASSMENT"},
    }
    listed = [n for n in c.bob.get("/api/v1/users/me/notifications").json()["data"] if n["kind"] == "CONTENT_REMOVED"]
    assert listed[0]["params"] == {"category": "HARASSMENT"} and listed[0]["ref"] == {"type": "COMMENT", "id": cmt}
    for other in (c.alice, c.carol, c.dave):
        assert notes(w, other.user_id, "CONTENT_REMOVED") == []
    problem(decide(staff, rid, "MARK_ACTIONED"), 409, "INVALID_STATE", "ALREADY_DECIDED")


def test_actioned_evidence_is_hidden(world: World) -> None:
    w = world
    c = cast(w)
    m = disputed(w, c)
    staff = Staff(w)  # after the scenario: the staff step-up lasts 5 minutes of the test clock
    ev = evidence_id_of(w, m.id)
    rid = report(c.dave, c.cid, "EVIDENCE", ev, "MISLEADING_RULES").json()["data"]["report_id"]
    assert decide(staff, rid, "MARK_ACTIONED", "not evidence").status_code == 200
    assert w.rows("SELECT target_type, target_id FROM hidden_content") == [("EVIDENCE", ev)]
    note = notes(w, c.alice.user_id, "CONTENT_REMOVED")  # the proposer (resolver) added it
    assert len(note) == 1 and note[0]["payload"]["params"] == {"category": "MISLEADING_RULES"}
    # the hash stays in the resolution record: the evidence row itself is not edited
    assert w.scalar("SELECT count(*) FROM evidence_item WHERE id = %s", ev) == 1


def test_actioning_a_market_or_challenge_report_uses_stream_b_removers(world: World) -> None:
    w = world
    c = cast(w)
    staff = Staff(w)
    m = make_market(w, c.alice, c.cid)
    rid = report(c.carol, c.cid, "MARKET", m.id, "PROHIBITED_TOPIC").json()["data"]["report_id"]
    # without a registered remover (the integration registers stream B's at application start) the report stays open
    mod_reports.set_item_remover("MARKET", None)
    mod_reports.set_item_remover("CHALLENGE", None)
    try:
        problem(decide(staff, rid, "MARK_ACTIONED"), 409, "INVALID_STATE", "NOT_IN_THIS_VERSION")
    finally:
        mod_reports_wiring.install()
    assert w.scalar("SELECT status FROM report WHERE id = %s", UUID(rid)) == "OPEN"
    assert (
        w.scalar("SELECT count(*) FROM moderation_action") == 0 and notes(w, c.alice.user_id, "CONTENT_REMOVED") == []
    )
    calls: list[dict[str, Any]] = []

    def fake(tx: Any, ctx: Any, **kw: Any) -> mod_reports.Removal:
        calls.append(kw)
        return mod_reports.Removal(
            log_index=None, audit_seq=int(tx.execute("SELECT max(seq) FROM audit_event").fetchone()[0])
        )

    mod_reports.set_item_remover("MARKET", fake)
    try:
        # the audit chain needs an event to point at: the fake reuses the STAFF_VIEWED of an earlier view
        assert staff.get(f"/api/v1/staff/reports/{rid}").status_code == 200
        r = decide(staff, rid, "MARK_ACTIONED", "removed as prohibited")
        assert r.status_code == 200, r.text
    finally:
        mod_reports_wiring.install()
    assert r.json()["data"]["status"] == "ACTIONED"
    assert len(calls) == 1 and calls[0]["target_id"] == m.id and calls[0]["staff_user_id"] == staff.user_id
    assert calls[0]["report_id"] == UUID(rid) and calls[0]["category"] == "PROHIBITED_TOPIC"
    note = notes(w, c.alice.user_id, "CONTENT_REMOVED")  # the creator is told the category only
    assert len(note) == 1 and note[0]["payload"]["params"] == {"category": "PROHIBITED_TOPIC"}
    with pytest.raises(ValueError):
        mod_reports.set_item_remover("COMMENT", fake)


def test_concurrent_decisions_of_one_report_apply_once(world: World) -> None:
    w = world
    c = cast(w)
    a, b = Staff(w), Staff(w, "MODERATOR")
    m = make_market(w, c.alice, c.cid)
    cmt = comment(c.bob, m.id)
    rid = report(c.carol, c.cid, "COMMENT", cmt, "SPAM").json()["data"]["report_id"]
    out: list[int] = []

    def go(s: Staff, action: str) -> None:
        out.append(decide(s, rid, action).status_code)

    ts = [threading.Thread(target=go, args=(a, "MARK_ACTIONED")), threading.Thread(target=go, args=(b, "DISMISS")),
          threading.Thread(target=go, args=(Staff(w), "MARK_ACTIONED"))]  # fmt: skip
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(out) == [200, 409, 409]
    assert w.scalar("SELECT count(*) FROM audit_event WHERE action = 'MODERATION_ACTION'") == 1
    assert w.scalar("SELECT count(*) FROM hidden_content") <= 1
