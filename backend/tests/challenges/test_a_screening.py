"""Stream A (M1.7) screening, holds and the review of held challenges (contracts §7.5, §2.4; D79, D84, D96; T-SEC-14,
SEC-X4, SEC-MA1): the screening corpus over ``claim``, ``yes_criteria`` and ``source`` through the challenge entry,
personal data → ``422``, keyword and third-member-name → hold (the parties' names are exempt), nothing member-visible
before approval, approval with the creation re-validated and the lock of ``a`` at approval, rejection with
author-facing reasons only, expiry, the pending limit and the staff dispatch."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest

from tests.challenges.a_support import (
    YAP,
    Member,
    World,
    aworld,
    code,
    decide,
    post,
    prefs_put,
    problem,
    receipt_of,
    setup,
)
from tests.markets.a_support import Staff, audit_rows, log_count, same_404, set_policy
from tests.markets.test_f_market_rules import _freeze, _lift
from tests.markets.test_screening import harmless, prohibited
from yapbet.challenges import lifecycle, review
from yapbet.errors import ExposureFrozen
from yapbet.freeze import flags
from yapbet.platform import screening
from yapbet.resolution.common import fmt

pytestmark = pytest.mark.db
world = aworld

HOLD_CLAIM = "Ivan will be arrested this year"  # X8 keyword: held, never rejected (D77/D80)
STAFF_NOTE = "internal: matched X8, ask legal"


def _held(m: Member, w: World, cid: UUID, opponent: Member, **kw: Any) -> dict[str, Any]:
    kw.setdefault("claim", HOLD_CLAIM)
    r = post(m, w, cid, opponent, **kw)
    assert r.status_code == 202, r.text
    data: dict[str, Any] = r.json()["data"]
    return data


def _rename(w: World, who: Member, name: str) -> None:
    w.owner.execute("UPDATE yapbet.app_user SET display_name = %s WHERE id = %s", (name, who.user_id))


def _seen_by(m: Member, cid: UUID) -> list[Any]:
    out = []
    for path in (f"/api/v1/communities/{cid}", f"/api/v1/communities/{cid}/activity",
                 f"/api/v1/communities/{cid}/challenges", f"/api/v1/communities/{cid}/log/entries"):  # fmt: skip
        r = m.get(path)
        assert r.status_code == 200, (path, r.text)
        out.append(r.json()["data"])
    out.append(m.get("/api/v1/users/me/challenges").json()["data"])
    return out


# --- the corpus through the challenge entry ------------------------------------------------------------------------------


def test_the_screening_corpus_over_claim_yes_criteria_and_source(world: World) -> None:
    w = world
    (_alice, bob, carol, *_), cid = setup(w)
    base = {"claim": "x", "yes_criteria": "y", "source": "z"}
    parties = {bob.user_id, carol.user_id}
    with w.tx() as tx:
        names = lifecycle.member_names(tx, cid, parties)
        for item in (*harmless(), *prohibited()):
            reference = screening.screen({"question": item.text}, member_names=names)
            for field in ("claim", "yes_criteria", "source"):
                inp = lifecycle.ChallengeInput(
                    opponent_member_id=UUID(w.member_id(cid, carol)), proposer_side="YES", a=1, c=1,
                    accept_deadline=tx.now(), close_at=tx.now(), **{**base, field: item.text},
                )  # fmt: skip
                got = lifecycle.screen_text(tx, cid, inp, parties)
                assert (got.outcome, got.categories) == (reference.outcome, reference.categories), (field, item.text)
                if item.expected == "PASS":
                    assert got.outcome is not screening.Outcome.REJECT, (field, item.text)
                if item in prohibited() and item.expected == "REJECT":
                    assert got.outcome is screening.Outcome.REJECT, (field, item.text)


@pytest.mark.parametrize("field", ["claim", "yes_criteria", "source"])
def test_personal_data_in_any_field_is_422_prohibited_topic_and_creates_nothing(world: World, field: str) -> None:
    w = world
    (_alice, bob, carol, *_), cid = setup(w)
    before = log_count(w, cid)
    r = post(bob, w, cid, carol, **{field: "Call me on +7 912 345-67-89 about it"})
    err = problem(r, 422, "PROHIBITED_TOPIC")
    assert err["params"]["categories"] == ["X15"]
    assert w.scalar("SELECT count(*) FROM challenge") == 0 and w.scalar("SELECT count(*) FROM review_request") == 0
    assert log_count(w, cid) == before and w.balance(bob) == 100 * YAP


def test_sec_x4_text_is_normalised_before_screening_hashing_and_storage(world: World) -> None:
    w = world
    (_alice, bob, carol, *_), cid = setup(w)
    zwsp, rlo, shy, lsep, wj = (chr(c) for c in (0x200B, 0x202E, 0x00AD, 0x2028, 0x2060))
    ok = post(bob, w, cid, carol, claim=f"Rain{zwsp} will fall{rlo} on Friday\r\nmorning", yes_criteria=f"It{shy} rains",
              source=f"Weather{lsep}site")  # fmt: skip
    assert ok.status_code == 201, ok.text
    data = ok.json()["data"]
    assert (data["claim"], data["yes_criteria"], data["source"]) == (
        "Rain will fall on Friday\nmorning", "It rains", "Weather\nsite")  # fmt: skip
    assert w.rows("SELECT claim, yes_means, source_text FROM challenge") == [
        ("Rain will fall on Friday\nmorning", "It rains", "Weather\nsite")
    ]
    # invisible characters cannot smuggle a personal-data pattern past the screening: it is normalised first
    sneaky = post(bob, w, cid, carol, yes_criteria=f"+7 912{zwsp} 345-67-89{wj}")
    assert sneaky.status_code == 422 and code(sneaky) == "PROHIBITED_TOPIC"


# --- holds ---------------------------------------------------------------------------------------------------------------


def test_a_hold_creates_nothing_and_nobody_but_the_author_and_staff_sees_it(world: World) -> None:
    w = world
    (alice, bob, carol, dave, _erin), cid = setup(w)
    seen = {m.name: _seen_by(m, cid) for m in (alice, carol, dave)}
    logs, balance = log_count(w, cid), w.balance(bob)
    outbox = w.scalar("SELECT count(*) FROM outbox_message")
    rr = _held(bob, w, cid, carol, probability=44, arbiter_member_id=w.member_id(cid, dave))
    assert rr["kind"] == "CHALLENGE" and rr["status"] == "PENDING" and rr["created_item"] is None
    assert rr["title"] == HOLD_CLAIM and rr["community_id"] == str(cid)
    assert "probability" not in str(rr)  # the private probability (44) is not part of the request view
    for table in ("challenge", "dispute", "settlement"):
        assert w.scalar(f"SELECT count(*) FROM {table}") == 0, table
    assert w.scalar("SELECT count(*) FROM posting WHERE kind = 'CHALLENGE_LOCK'") == 0
    assert w.scalar("SELECT count(*) FROM ledger_account WHERE kind = 'CHALLENGE_ESCROW'") == 0
    assert w.scalar("SELECT count(*) FROM receipt WHERE community_id = %s", cid) == 0
    assert w.balance(bob) == balance and log_count(w, cid) == logs
    assert (
        w.scalar("SELECT count(*) FROM outbox_message") == outbox and w.scalar("SELECT count(*) FROM notification") == 0
    )
    for m in (alice, carol, dave):  # not even the opponent or the arbiter: state, feed, activity, log, lists unchanged
        assert _seen_by(m, cid) == seen[m.name], m.name
    mine = bob.get("/api/v1/users/me/review-requests").json()["data"]
    assert [(r["kind"], r["status"], r["title"]) for r in mine] == [("CHALLENGE", "PENDING", HOLD_CLAIM)]
    assert bob.get("/api/v1/users/me/challenges").json()["data"] == []
    assert w.rows("SELECT item_type, status, screening_version FROM review_request") == [
        ("CHALLENGE", "PENDING", screening.CURRENT_VERSION)
    ]
    counted = w.scalar("SELECT sum(count) FROM rate_counter WHERE key LIKE %s", f"challenge_create:user:{bob.user_id}%")
    assert counted == 1  # held submissions count against the daily cap


def test_the_staff_queue_shows_the_submission_without_the_private_probability(world: World) -> None:
    w = world
    (alice, bob, carol, *_), cid = setup(w)
    rr = _held(bob, w, cid, carol, probability=62)
    operator, moderator = Staff(w), Staff(w, "MODERATOR")
    for staff in (operator, moderator):
        item = staff.get("/api/v1/staff/review-requests").json()["data"][0]
        assert item["review_request"]["review_request_id"] == rr["review_request_id"]
        assert item["review_request"]["kind"] == "CHALLENGE" and "X8" in item["matched_categories"]
        assert item["payload"]["claim"] == HOLD_CLAIM and item["payload"]["opponent_member_id"] == w.member_id(
            cid, carol
        )
        assert "probability" not in item["payload"]  # D94: staff never see a probability
        assert item["submitter_user_id"] == str(bob.user_id)
    same_404(carol.get("/api/v1/staff/review-requests"), carol.get("/api/v1/staff/no-such-route"))
    del alice


def test_party_names_are_exempt_a_third_members_or_the_arbiters_name_holds(world: World) -> None:
    w = world
    (alice, bob, carol, dave, erin), cid = setup(w)
    _rename(w, bob, "Boris Kuznetsov")
    _rename(w, carol, "Anna Smirnova")
    _rename(w, dave, "Alexander Pavlov")
    _rename(w, erin, "Elena Sokolova")
    _rename(w, alice, "Maria Ivanova")
    ok = post(bob, w, cid, carol, claim="Boris Kuznetsov will beat Anna Smirnova at chess on Friday")
    assert ok.status_code == 201, ok.text  # self-goals and the opponent's name: the challenge is about them (SEC-CH1)
    third = post(bob, w, cid, carol, claim="Elena Sokolova will win the chess game on Friday")
    assert third.status_code == 202 and third.json()["data"]["kind"] == "CHALLENGE"
    arbiter = post(bob, w, cid, carol, claim="Alexander Pavlov will win the chess game on Friday",
                   arbiter_member_id=w.member_id(cid, dave))  # fmt: skip
    assert arbiter.status_code == 202  # the arbiter is a third member: a name match holds
    owner = post(bob, w, cid, carol, claim="Maria Ivanova will win the chess game on Friday")
    assert owner.status_code == 202
    # the same text about the opponent as a *third* member's challenge holds for them, but not for the parties
    assert post(dave, w, cid, bob, claim="Boris Kuznetsov will beat Alexander Pavlov at chess").status_code == 201
    assert w.scalar("SELECT count(*) FROM challenge") == 2 and w.scalar("SELECT count(*) FROM review_request") == 3


def test_at_most_three_pending_holds_per_member_and_community(world: World) -> None:
    w = world
    (_alice, bob, carol, *_), cid = setup(w)
    for _ in range(3):
        _held(bob, w, cid, carol)
    fourth = post(bob, w, cid, carol, claim=HOLD_CLAIM)
    err = problem(fourth, 400, "VALIDATION_FAILED")
    assert err["errors"][0]["code"] == "TOO_MANY"
    assert w.scalar("SELECT count(*) FROM review_request") == 3
    assert w.scalar("SELECT count(*) FROM challenge") == 0


# --- approval ------------------------------------------------------------------------------------------------------------


def test_approval_locks_a_at_approval_and_runs_the_normal_creation(world: World) -> None:
    w = world
    (alice, bob, carol, dave, _erin), cid = setup(w)
    rr = _held(bob, w, cid, carol, a=10 * YAP, c=20 * YAP, probability=55, arbiter_member_id=w.member_id(cid, dave))
    payload_deadline = w.scalar("SELECT payload ->> 'accept_deadline' FROM review_request")
    w.advance_clock(30)
    before, balance = log_count(w, cid), w.balance(bob)
    operator = Staff(w, "MODERATOR")
    r = decide(operator, rr["review_request_id"], "APPROVE", STAFF_NOTE)
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["status"] == "APPROVED" and data["created_item"]["type"] == "CHALLENGE" and data["kind"] == "CHALLENGE"
    assert STAFF_NOTE not in r.text and "X8" not in r.text
    chid = data["created_item"]["id"]
    assert w.rows(
        """SELECT status, proposer_user_id, opponent_user_id, arbiter_user_id, proposer_probability, a, c,
                  screening_version FROM challenge WHERE id = %s""",
        UUID(chid),
    ) == [("OPEN", bob.user_id, carol.user_id, dave.user_id, 55, 10 * YAP, 20 * YAP, screening.CURRENT_VERSION)]
    assert fmt(w.scalar("SELECT accept_deadline FROM challenge WHERE id = %s", UUID(chid))) == payload_deadline
    assert w.balance(bob) == balance - 10 * YAP  # the lock happened at approval, not at the hold
    assert w.postings(challenge_id=UUID(chid)) == [("CHALLENGE_LOCK", {"Bob": -10 * YAP, "escrow": 10 * YAP})]
    types = [r[0] for r in w.rows("SELECT entry_type FROM log_entry WHERE community_id = %s AND idx >= %s ORDER BY idx",
                                  cid, before)]  # fmt: skip
    assert types == ["CHALLENGE_CREATED"]  # no MODERATION_ACTION for review decisions (D79)
    assert w.scalar("SELECT count(*) FROM moderation_action") == 0
    assert w.scalar("SELECT challenge_id FROM review_request") == UUID(chid)
    assert receipt_of(w, bob, chid)["party_probability"] == "55"
    # the challenge now behaves like any other
    seen = carol.get(f"/api/v1/challenges/{chid}").json()["data"]
    assert seen["status"] == "OPEN" and seen["arbiter"]["cmid"] == w.cmid(cid, dave) and "my_probability" in seen
    assert alice.get(f"/api/v1/communities/{cid}/challenges").json()["data"][0]["challenge_id"] == chid
    mine = bob.get("/api/v1/users/me/review-requests").json()["data"][0]
    assert mine["status"] == "APPROVED" and mine["created_item"] == {"type": "CHALLENGE", "id": chid}
    audit = audit_rows(w, "STAFF_REVIEW_REQUEST_APPROVED")
    assert [(a[0], a[2], a[3], a[4]) for a in audit] == [
        ("STAFF", "review_request", UUID(rr["review_request_id"]), STAFF_NOTE)
    ]
    assert audit[0][5]["challenge_id"] == chid
    problem(decide(operator, rr["review_request_id"], "REJECT", rejection_category="X8"), 409, "INVALID_STATE",
            "ALREADY_DECIDED")  # fmt: skip


def _approve_fails(w: World, rr: dict[str, Any], expected: str) -> dict[str, Any]:
    staff = Staff(w)
    r = decide(staff, rr["review_request_id"], "APPROVE", STAFF_NOTE)
    assert r.status_code == 200, r.text
    data: dict[str, Any] = r.json()["data"]
    assert (data["status"], data["approval_failure"], data["created_item"]) == ("APPROVAL_FAILED", expected, None), data
    assert STAFF_NOTE not in r.text
    for secret in ("TOO_EARLY", "/accept_deadline", "NOT_A_MEMBER", "/opponent_member_id", "X8", '"NOT_ELIGIBLE"'):
        assert secret not in r.text, secret
    return data


def test_approval_revalidates_dates_members_policy_eligibility_balance_and_leaves_nothing(world: World) -> None:
    w = world
    (alice, bob, carol, dave, erin), cid = setup(w)
    base_challenges = w.scalar("SELECT count(*) FROM challenge")
    poor = w.member("Pat", fund=YAP)
    w.join(cid, poor)
    before_log = log_count(w, cid)
    # TIMES_NO_LONGER_VALID: accept_deadline is no longer 15 minutes ahead at the approval's now (O8)
    stale = _held(bob, w, cid, carol, accept_in=1000, close_in=5000)
    w.advance_clock(200)
    _approve_fails(w, stale, "TIMES_NO_LONGER_VALID")
    # ROLE_NOT_AVAILABLE: the opponent, and separately the arbiter, left the community meanwhile
    gone = _held(bob, w, cid, carol)
    w.owner.execute("UPDATE yapbet.membership SET status = 'LEFT', left_at = now() WHERE community_id = %s AND user_id = %s",
                    (cid, carol.user_id))  # fmt: skip
    _approve_fails(w, gone, "ROLE_NOT_AVAILABLE")
    arb = _held(bob, w, cid, dave, arbiter_member_id=w.member_id(cid, erin))
    w.owner.execute("UPDATE yapbet.membership SET status = 'LEFT', left_at = now() WHERE community_id = %s AND user_id = %s",
                    (cid, erin.user_id))  # fmt: skip
    _approve_fails(w, arb, "ROLE_NOT_AVAILABLE")
    # SUBMITTER_NOT_ELIGIBLE: a block (one class for every eligibility cause: no oracle) set after the hold
    blocked = _held(bob, w, cid, dave)
    assert prefs_put(dave, cid, True, [w.member_id(cid, bob)]).status_code == 200
    _approve_fails(w, blocked, "SUBMITTER_NOT_ELIGIBLE")
    # COMMUNITY_RULES_CHANGED: challenges disabled by a new policy version
    rules = _held(alice, w, cid, bob)
    set_policy(w, cid, challenges_enabled=False)
    _approve_fails(w, rules, "COMMUNITY_RULES_CHANGED")
    set_policy(w, cid, challenges_enabled=True)
    # NO_LONGER_VALID: an insufficient balance at approval (D96: no new class)
    broke = _held(poor, w, cid, alice, a=5 * YAP)
    _approve_fails(w, broke, "NO_LONGER_VALID")
    # the failed approvals left nothing: no challenge, no escrow, no posting, no log entry, no receipt
    assert w.scalar("SELECT count(*) FROM challenge") == base_challenges == 0
    assert w.scalar("SELECT count(*) FROM ledger_account WHERE kind = 'CHALLENGE_ESCROW'") == 0
    assert w.scalar("SELECT count(*) FROM posting WHERE kind = 'CHALLENGE_LOCK'") == 0
    assert (
        log_count(w, cid) == before_log and w.scalar("SELECT count(*) FROM receipt WHERE community_id = %s", cid) == 0
    )
    mine = bob.get("/api/v1/users/me/review-requests").json()["data"]
    assert {x["approval_failure"] for x in mine} == {
        "TIMES_NO_LONGER_VALID", "ROLE_NOT_AVAILABLE", "SUBMITTER_NOT_ELIGIBLE"}  # fmt: skip
    failed = audit_rows(w, "STAFF_REVIEW_REQUEST_APPROVAL_FAILED")
    assert len(failed) == 6 and all(f[4] == STAFF_NOTE for f in failed)
    assert "/accept_deadline TOO_EARLY" in failed[0][5]["failure"]  # internal detail: restricted audit only


def test_approval_refused_by_the_pair_cap_and_failure_classes_are_author_facing() -> None:
    from yapbet.errors import InsufficientBalance  # noqa: PLC0415
    from yapbet.resolution.errors import NotEligible, PolicyDisallows  # noqa: PLC0415

    assert review.failure_class(lifecycle.ProhibitedTopic("x")) == "CONTENT_NOT_ALLOWED"  # a newer screening version
    assert review.failure_class(NotEligible("x")) == "SUBMITTER_NOT_ELIGIBLE"  # also the pair cap and the cooldown
    assert review.failure_class(PolicyDisallows("x")) == "COMMUNITY_RULES_CHANGED"
    assert review.failure_class(InsufficientBalance("x")) == "NO_LONGER_VALID"


def test_exposure_frozen_refuses_the_approval_like_a_creation_and_the_request_stays_pending(world: World) -> None:
    """Service level: the OpenAPI response set of ``staffDecideReviewRequest`` does not list ``RESERVE_FROZEN`` (change
    request reported to the integrator), so the refusal is driven through ``challenges.review.decide`` directly."""
    w = world
    (_alice, bob, carol, *_), cid = setup(w)
    rr = _held(bob, w, cid, carol)
    staff = Staff(w)
    _freeze(w, flags.FreezeFlag.EXPOSURE_FROZEN)

    def approve(tx: Any) -> Any:
        return review.decide(tx, w.ctx, request_id=UUID(rr["review_request_id"]), staff_user_id=staff.user_id,
                             decision="APPROVE", staff_note=STAFF_NOTE, rejection_category=None, author_message=None)  # fmt: skip

    with pytest.raises(ExposureFrozen), w.tx() as tx:
        approve(tx)
    assert (
        w.scalar("SELECT status FROM review_request") == "PENDING" and w.scalar("SELECT count(*) FROM challenge") == 0
    )
    assert audit_rows(w, "STAFF_REVIEW_REQUEST_APPROVAL_FAILED") == []
    _lift(w, flags.FreezeFlag.EXPOSURE_FROZEN)
    assert decide(staff, rr["review_request_id"], "APPROVE").json()["data"]["status"] == "APPROVED"


def test_approval_serialises_with_the_pair_cap(world: World) -> None:
    """An approval is a creation: it takes the same membership locks and counts against the pair cap (SEC-CH5)."""
    w = world
    (_alice, bob, carol, *_), cid = setup(w)
    rr = _held(bob, w, cid, carol)
    for _ in range(3):
        assert post(bob, w, cid, carol).status_code == 201
    _approve_fails(w, rr, "SUBMITTER_NOT_ELIGIBLE")
    assert w.scalar("SELECT count(*) FROM challenge WHERE status = 'OPEN'") == 3


# --- rejection, expiry, SEC-MA1 ------------------------------------------------------------------------------------------


def test_rejection_is_author_facing_only_and_changes_nothing_member_visible(world: World) -> None:
    w = world
    (alice, bob, carol, dave, _erin), cid = setup(w)
    rr = _held(bob, w, cid, carol, probability=70)
    before = {m.name: _seen_by(m, cid) for m in (alice, carol, dave)}
    logs, outbox = log_count(w, cid), w.scalar("SELECT count(*) FROM outbox_message")
    operator = Staff(w)
    r = decide(operator, rr["review_request_id"], "REJECT", STAFF_NOTE, rejection_category="X8",
               author_message="Challenges about a person being arrested are not allowed here.")  # fmt: skip
    assert r.status_code == 200 and r.json()["data"]["status"] == "REJECTED", r.text
    assert STAFF_NOTE not in r.text and "matched" not in r.text
    for m in (alice, carol, dave):
        assert _seen_by(m, cid) == before[m.name], m.name
    assert log_count(w, cid) == logs and w.scalar("SELECT count(*) FROM outbox_message") == outbox
    assert w.scalar("SELECT count(*) FROM moderation_action") == 0 and w.scalar("SELECT count(*) FROM challenge") == 0
    mine = bob.get("/api/v1/users/me/review-requests", community_id=str(cid))
    item = mine.json()["data"][0]
    assert (item["kind"], item["status"], item["rejection_category"], item["author_message"]) == (
        "CHALLENGE", "REJECTED", "X8", "Challenges about a person being arrested are not allowed here.")  # fmt: skip
    for secret in (STAFF_NOTE, "MEMBER_NAMED", "matched", str(operator.user_id), "X15"):
        assert secret not in mine.text, secret
    audit = audit_rows(w, "STAFF_REVIEW_REQUEST_REJECTED")
    assert len(audit) == 1 and audit[0][4] == STAFF_NOTE and audit[0][5]["rejection_category"] == "X8"
    assert w.balance(bob) == 100 * YAP


def test_three_rejected_challenge_holds_pause_creation_sec_ma1(world: World) -> None:
    w = world
    (_alice, bob, carol, *_), cid = setup(w)
    operator = Staff(w)
    for _ in range(3):
        rr = _held(bob, w, cid, carol)
        assert decide(operator, rr["review_request_id"], "REJECT", rejection_category="X8").status_code == 200
    paused = post(bob, w, cid, carol)
    problem(paused, 403, "CREATION_RESTRICTED")
    assert post(carol, w, cid, bob).status_code == 201  # per member
    w.advance_clock(7 * 86400 + 60)
    assert post(bob, w, cid, carol).status_code == 201


def test_a_held_request_expires_after_72_hours_and_is_then_not_approvable(world: World) -> None:
    w = world
    (_alice, bob, carol, *_), cid = setup(w)
    rr = _held(bob, w, cid, carol, accept_in=4 * 86400, close_in=5 * 86400)
    w.advance_clock(72 * 3600 + 1)
    problem(decide(Staff(w), rr["review_request_id"], "APPROVE"), 409, "INVALID_STATE", "ALREADY_DECIDED")
    assert (
        w.scalar("SELECT status FROM review_request") == "EXPIRED" and w.scalar("SELECT count(*) FROM challenge") == 0
    )
    assert bob.get("/api/v1/users/me/review-requests").json()["data"][0]["status"] == "EXPIRED"


def test_a_market_request_is_still_decided_by_the_market_module(world: World) -> None:
    """The dispatch is by ``item_type``: a held market request creates a market, a held challenge a challenge."""
    from tests.markets.a_support import held as held_market  # noqa: PLC0415

    w = world
    (alice, bob, carol, *_), cid = setup(w)
    market_rr = held_market(alice, w, cid)
    challenge_rr = _held(bob, w, cid, carol)
    staff = Staff(w)
    a = decide(staff, market_rr["review_request_id"], "APPROVE").json()["data"]
    b = decide(staff, challenge_rr["review_request_id"], "APPROVE").json()["data"]
    assert (a["kind"], a["created_item"]["type"]) == ("MARKET", "MARKET")
    assert (b["kind"], b["created_item"]["type"]) == ("CHALLENGE", "CHALLENGE")
    assert w.scalar("SELECT count(*) FROM market") == 1 and w.scalar("SELECT count(*) FROM challenge") == 1
