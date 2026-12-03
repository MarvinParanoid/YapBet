"""Stream C (M1.8, D116, contracts §7.7, D42 policy §7–§9): ``staffRevealIdentity`` — OPERATOR only, step-up, case-scoped,
a permitted ground and a justification, no bulk, minimal data, audit by reference (never the identity), in-app notice to
the affected member unless a documented exception, rate limit, idempotent replay, and no identity on any other path."""

from __future__ import annotations

import hashlib
import json
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest

from tests.challenges.support import accepted, pair
from tests.markets.a_support import Staff, audit_rows, log_count, problem, same_404
from tests.markets.world import Member, World
from tests.moderation.support import YAP, Cast, cast, comment, make_market, place, report

pytestmark = pytest.mark.db

PATH = "/api/v1/staff/identity-reveals"
JUSTIFICATION = "Serious abuse: repeated threats against another member; case file CF-2026-14."


class Scene:
    """A names-hidden market with Bob (YES) and Carol (NO) as participants, Bob's comment reported by Dave."""

    def __init__(self, w: World) -> None:
        self.w = w
        self.c: Cast = cast(w)
        self.m = make_market(w, self.c.alice, self.c.cid, visibility="NAMES_HIDDEN")
        place(self.m, self.c.bob, "YES", 30 * YAP)
        place(self.m, self.c.carol, "NO", 20 * YAP)
        self.comment_id = comment(self.c.bob, self.m.id, "a threatening comment")
        self.case = report(self.c.dave, self.c.cid, "COMMENT", self.comment_id, "HARASSMENT").json()["data"][
            "report_id"
        ]
        self.bob_label = self.label(self.c.bob)
        self.operator = Staff(w)

    def label(self, who: Member) -> int:
        return int(
            self.w.scalar(
                "SELECT label FROM market_pseudonym WHERE market_id = %s AND user_id = %s", self.m.id, who.user_id
            )
        )

    def body(self, **over: Any) -> dict[str, Any]:
        body = {"report_id": self.case, "ground": "G2", "market_id": str(self.m.id), "pseudonym": self.bob_label,
                "justification": JUSTIFICATION}  # fmt: skip
        body.update(over)
        return {k: v for k, v in body.items() if v is not None}

    def reveal(self, staff: Staff | None = None, key: UUID | None = None, **over: Any) -> Any:
        return (staff or self.operator).post(PATH, self.body(**over), key=key)

    def identity(self, who: Member) -> tuple[str, str]:
        row = self.w.rows("SELECT display_name, email FROM app_user WHERE id = %s", who.user_id)[0]
        return str(row[0]), str(row[1])


def test_reveal_returns_one_identity_and_audits_references_only(world: World) -> None:
    w = world
    s = Scene(w)
    name, email = s.identity(s.c.bob)
    log_before = log_count(w, s.c.cid)
    r = s.reveal()
    assert r.status_code == 201, r.text
    data = r.json()["data"]
    assert data["display_name"] == name and data["email"] == email and data["user_id"] == str(s.c.bob.user_id)
    assert data["user_notified"] is True and set(data) == {
        "user_id",
        "display_name",
        "email",
        "audit_event_id",
        "user_notified",
        "reveal_id",
        "report_id",
    }
    # one audit event: references and field categories, never the identity (D42 §8.2)
    audit = audit_rows(w, "IDENTITY_REVEALED")
    assert len(audit) == 1
    actor_kind, actor, ttype, target, reason, details = audit[0]
    assert (actor_kind, actor, ttype, target) == (
        "STAFF",
        s.operator.user_id,
        "app_user",
        s.c.bob.user_id,
    ) and reason == "G2"
    assert w.scalar("SELECT case_id FROM audit_event WHERE action = 'IDENTITY_REVEALED'") == s.case
    assert details["ground"] == "G2" and details["notification"] == "SENT" and details["recipient"] == "OPERATOR"
    assert details["fields"] == ["display_name", "email"] and details["market_id"] == str(s.m.id)
    assert details["pseudonym"] == str(s.bob_label) and details["subject_kind"] == "PSEUDONYM"

    assert details["justification_sha256"] == hashlib.sha256(JUSTIFICATION.encode()).hexdigest()
    assert details["justification_length"] == str(len(JUSTIFICATION))
    row = w.rows(
        "SELECT reason, details::text, case_id, user_agent_summary FROM audit_event WHERE action = 'IDENTITY_REVEALED'"
    )[0]
    blob = json.dumps(row, default=str)
    for secret in (name, email, JUSTIFICATION, "threatening"):
        assert secret not in blob
    assert log_count(w, s.c.cid) == log_before  # nothing in the community log
    # the affected member is told in-app (ground, recipient category, field categories — no values)
    note = [n for n in s.c.bob.get("/api/v1/users/me/notifications").json()["data"] if n["kind"] == "IDENTITY_REVEALED"]
    assert len(note) == 1
    assert note[0]["params"] == {"ground": "G2", "recipient": "OPERATOR", "fields": "display_name,email"}
    assert note[0]["ref"] == {"type": "MARKET", "id": str(s.m.id)}
    assert (
        name not in json.dumps(note)
        and email not in json.dumps(note)
        and str(s.operator.user_id) not in json.dumps(note)
    )
    for other in (s.c.alice, s.c.carol, s.c.dave):
        assert (
            w.scalar(
                "SELECT count(*) FROM notification WHERE user_id = %s AND kind = 'IDENTITY_REVEALED'", other.user_id
            )
            == 0
        )
    # the staff audit listing shows the event without the identity
    listed = s.operator.get("/api/v1/staff/audit-events").text
    assert "IDENTITY_REVEALED" in listed and name not in listed and email not in listed


def test_only_the_operator_with_a_fresh_step_up_can_reveal(world: World) -> None:
    w = world
    s = Scene(w)
    moderator = Staff(w, "MODERATOR")
    missing = s.c.bob.post("/api/v1/staff/no-such-route", s.body())
    for who in (s.c.bob, s.c.alice, moderator):  # a member, the owner, a moderator: the route does not exist for them
        same_404(who.post(PATH, s.body()), missing)
    s.operator.client.cookies.clear()
    assert s.operator.client.post(PATH, json=s.body()).status_code == 404  # no session: the route does not exist
    assert w.scalar("SELECT count(*) FROM audit_event WHERE action = 'IDENTITY_REVEALED'") == 0
    second = Staff(w)
    w.advance_clock(600)  # the 5-minute step-up has lapsed
    problem(s.reveal(second), 403, "STEP_UP_REQUIRED")
    assert w.scalar("SELECT count(*) FROM audit_event WHERE action = 'IDENTITY_REVEALED'") == 0
    assert w.scalar("SELECT count(*) FROM notification WHERE kind = 'IDENTITY_REVEALED'") == 0


def test_the_case_ground_and_justification_are_required_and_scoped(world: World) -> None:
    w = world
    s = Scene(w)
    other_cid = w.community(s.c.erin, [])
    other_market = make_market(w, s.c.erin, other_cid, visibility="NAMES_HIDDEN")
    open_market = make_market(w, s.c.alice, s.c.cid)  # an Open market: no pseudonyms
    place(open_market, s.c.bob, "YES", YAP)
    carol_only = make_market(w, s.c.alice, s.c.cid, visibility="NAMES_HIDDEN")
    place(carol_only, s.c.carol, "NO", YAP)
    carol_label = int(w.scalar("SELECT label FROM market_pseudonym WHERE market_id = %s", carol_only.id))
    # ground: G3 never reveals another member; unknown or missing grounds are refused
    problem(s.reveal(ground="G3"), 400, "VALIDATION_FAILED")
    problem(s.reveal(ground="G5"), 400, "VALIDATION_FAILED")
    problem(s.reveal(ground=None), 400, "VALIDATION_FAILED")
    # justification: 20..2000 characters
    problem(s.reveal(justification="too short"), 400, "VALIDATION_FAILED")
    problem(s.reveal(justification="x" * 2001), 400, "VALIDATION_FAILED")
    problem(s.reveal(justification=None), 400, "VALIDATION_FAILED")
    # the case must exist
    problem(s.reveal(report_id=str(uuid4())), 404, "NOT_FOUND")
    problem(s.reveal(report_id=None), 400, "VALIDATION_FAILED")
    # the market must be the one the case is about, in the case's community, and names-hidden
    problem(s.reveal(market_id=str(other_market.id)), 400, "VALIDATION_FAILED")
    problem(s.reveal(market_id=str(open_market.id)), 400, "VALIDATION_FAILED")
    problem(
        s.reveal(market_id=str(carol_only.id), pseudonym=carol_label), 400, "VALIDATION_FAILED"
    )  # another market of the community
    problem(s.reveal(market_id=str(uuid4())), 400, "VALIDATION_FAILED")
    problem(
        s.reveal(pseudonym=s.bob_label + 1 if s.bob_label < 999999 else 100000), 404, "NOT_FOUND"
    )  # an unknown label
    problem(s.reveal(pseudonym=5), 400, "VALIDATION_FAILED")
    # a case about a challenge has no pseudonyms: nothing can be revealed through it
    p = pair(w)
    ch = accepted(p, a=1_000_000, c=600_000, f=250_000)
    case = report(p.third, p.cid, "CHALLENGE", ch.chid, "OTHER").json()["data"]["report_id"]
    problem(s.reveal(report_id=case), 400, "VALIDATION_FAILED")
    # no bulk form: lists, several subjects and unknown fields are refused
    problem(s.operator.post(PATH, [s.body(), s.body()]), 400, "VALIDATION_FAILED")
    problem(s.reveal(pseudonym=[s.bob_label]), 400, "VALIDATION_FAILED")
    problem(s.reveal(user_ids=[str(s.c.bob.user_id)]), 400, "VALIDATION_FAILED")
    problem(s.reveal(all=True), 400, "VALIDATION_FAILED")
    assert s.operator.get(PATH).status_code in (404, 405)  # nothing lists or exports reveals
    # refusals wrote nothing, and the permitted grounds each work (one operator session per reveal: 3 a day each)
    assert w.scalar("SELECT count(*) FROM audit_event WHERE action = 'IDENTITY_REVEALED'") == 0
    for ground in ("G1", "G2", "G4"):
        assert s.reveal(Staff(w), ground=ground).status_code == 201
    assert [d[5]["ground"] for d in audit_rows(w, "IDENTITY_REVEALED")] == ["G1", "G2", "G4"]


def test_a_reveal_of_a_deleted_account_has_no_identity_to_give(world: World) -> None:
    w = world
    s = Scene(w)
    w.owner.execute(
        """UPDATE yapbet.app_user SET status = 'DELETED', email = NULL, display_name = NULL, webauthn_user_handle = NULL,
                  erased_at = now() WHERE id = %s""",
        (s.c.bob.user_id,),
    )
    problem(s.reveal(), 409, "INVALID_STATE")
    assert w.scalar("SELECT count(*) FROM audit_event WHERE action = 'IDENTITY_REVEALED'") == 0


def test_rate_limit_is_three_per_operator_and_day(world: World) -> None:
    w = world
    s = Scene(w)
    other = Staff(w)
    assert [s.reveal(ground="G4").status_code for _ in range(3)] == [201, 201, 201]
    refused = s.reveal(ground="G4")
    problem(refused, 429, "RATE_LIMITED")
    assert refused.headers["Retry-After"]
    assert s.reveal(other).status_code == 201  # per operator
    assert (
        w.scalar("SELECT count(*) FROM audit_event WHERE action = 'IDENTITY_REVEALED'") == 4
    )  # the refusal wrote nothing
    w.advance_clock(86400 + 5)
    third = Staff(w)  # a fresh session after the window
    assert s.reveal(third).status_code == 201


def test_notification_exception_is_recorded_with_reason_and_review_date(world: World) -> None:
    w = world
    s = Scene(w)
    review = (w.now() + timedelta(days=30)).date().isoformat()
    exc = {"reason": "A competent authority forbids telling the member while the case is open.", "review_on": review}
    r = s.reveal(notification_exception=exc)
    assert r.status_code == 201 and r.json()["data"]["user_notified"] is False
    assert w.scalar("SELECT count(*) FROM notification WHERE kind = 'IDENTITY_REVEALED'") == 0
    details = audit_rows(w, "IDENTITY_REVEALED")[0][5]
    assert (
        details["notification"] == "WITHHELD"
        and details["exception_reason"] == exc["reason"]
        and details["review_on"] == review
    )
    for bad in (
        {"reason": "short", "review_on": review},
        {"reason": exc["reason"], "review_on": w.now().date().isoformat()},  # not in the future
        {"reason": exc["reason"], "review_on": "next week"},
        {"reason": exc["reason"]},
        {"review_on": review},
    ):
        problem(s.reveal(notification_exception=bad), 400, "VALIDATION_FAILED")
    assert w.scalar("SELECT count(*) FROM audit_event WHERE action = 'IDENTITY_REVEALED'") == 1


def test_repeat_is_a_new_audited_event_and_a_replay_is_not(world: World) -> None:
    w = world
    s = Scene(w)
    key = uuid4()
    first = s.reveal(key=key)
    replay = s.reveal(key=key)
    assert first.status_code == replay.status_code == 201 and replay.headers["Idempotent-Replayed"] == "true"
    # the replay is the reference of the reveal: the identity was never stored for it (contracts §7.7)
    shown, again_shown = first.json()["data"], replay.json()["data"]
    assert {"user_id", "display_name", "email"} <= set(shown)
    assert not {"user_id", "display_name", "email"} & set(again_shown)
    assert again_shown == {k: shown[k] for k in ("reveal_id", "report_id", "audit_event_id", "user_notified")}
    name, email = s.identity(s.c.bob)
    assert (shown["display_name"], shown["email"]) == (name, email)
    stored = w.rows("SELECT response_body::text FROM idempotency_record WHERE route = %s", PATH)
    assert len(stored) == 1 and name not in stored[0][0] and email not in stored[0][0]
    assert str(s.c.bob.user_id) not in stored[0][0]
    assert w.scalar("SELECT count(*) FROM idempotency_record WHERE response_body::text LIKE %s", f"%{email}%") == 0
    assert w.scalar("SELECT count(*) FROM audit_event WHERE action = 'IDENTITY_REVEALED'") == 1
    again = s.reveal()  # a new request for the same subject in the same case
    assert again.status_code == 201 and again.json()["data"]["audit_event_id"] != first.json()["data"]["audit_event_id"]
    assert w.scalar("SELECT count(*) FROM audit_event WHERE action = 'IDENTITY_REVEALED'") == 2
    assert w.scalar("SELECT count(*) FROM notification WHERE kind = 'IDENTITY_REVEALED'") == 2  # told each time
    problem(s.operator.post(PATH, s.body(ground="G1"), key=key), 422, "IDEMPOTENCY_KEY_REUSED")


def test_no_ordinary_endpoint_carries_an_identity(world: World) -> None:
    w = world
    s = Scene(w)
    moderator = Staff(w, "MODERATOR")
    name, email = s.identity(s.c.bob)
    assert s.reveal().status_code == 201
    market_paths = [
        f"/api/v1/markets/{s.m.id}", f"/api/v1/markets/{s.m.id}/comments", f"/api/v1/markets/{s.m.id}/predictions",
        f"/api/v1/markets/{s.m.id}/settlement", f"/api/v1/markets/{s.m.id}/dispute",
        f"/api/v1/communities/{s.c.cid}/markets", "/api/v1/users/me/notifications", "/api/v1/users/me/tasks",
    ]  # fmt: skip
    for who in (s.c.alice, s.c.carol, s.c.dave, s.c.erin):
        for path in market_paths:  # the pseudonym of Bob is never linked to the account: no name, id or e-mail
            text = who.get(path).text
            assert name not in text and email not in text and str(s.c.bob.user_id) not in text, (who.name, path)
        # (the community's own member list and activity show display names: Bob is a member; never an e-mail)
        assert email not in who.get(f"/api/v1/communities/{s.c.cid}/activity").text
    for path in (f"/api/v1/staff/reports/{s.case}", "/api/v1/staff/reports", "/api/v1/staff/audit-events"):
        text = moderator.get(path).text
        assert name not in text and email not in text and str(s.c.bob.user_id) not in text.replace(s.case, ""), path
    for table in ("log_entry", "receipt", "moderation_action", "notification", "report"):
        dump = json.dumps(w.rows(f"SELECT * FROM {table}"), default=str)
        assert email not in dump and (table == "notification" or name not in dump), table
