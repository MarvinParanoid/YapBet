"""Stream A (M1.6) market lifecycle through the API on PostgreSQL 18: creation in both visibilities (T-DB M1), the
subject-consent drafts (T-DB M2–M4, T-SEC-60, D69), clarifications (REQ-M4), creator cancel and the D66 admin answer
(T-DB M6, T-SEC-57 rows 14–20), the creator's influence declaration (D76), T-SEC-14 and the 404 isolation of every A
operation. Time moves only through the test clock."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from yapbet_canonical import record_hash

from tests.markets.a_support import (
    consent,
    create,
    draft_hash,
    log_count,
    problem,
    same_404,
    set_policy,
    setup,
    subject_market,
)
from tests.markets.world import YAP, World, market_body
from yapbet.errors import InvalidState
from yapbet.markets import declarations, lifecycle
from yapbet.markets.core import get
from yapbet.platform import screening

pytestmark = pytest.mark.db


# --- T-DB M1: creation, both visibilities ---------------------------------------------------------------------------


def test_t_db_m1_open_market_records_screening_version_declaration_escrow_and_opening(world: World) -> None:
    w = world
    (alice, _bob, _carol, _dave), cid = setup(w)
    before = log_count(w, cid)
    r = create(alice, w, cid, influence_declaration="UNSURE")
    assert r.status_code == 201, r.text
    mid = UUID(r.json()["data"]["market_id"])
    row = w.rows("SELECT status, visibility, screening_version, opened_at IS NOT NULL FROM market WHERE id = %s", mid)
    assert row == [("OPEN", "OPEN", screening.CURRENT_VERSION, True)]
    assert w.scalar("SELECT count(*) FROM ledger_account WHERE kind = 'MARKET_ESCROW' AND market_id = %s", mid) == 1
    assert w.rows("SELECT role, value, seq FROM market_influence_declaration WHERE market_id = %s", mid) == [
        ("CREATOR", "UNSURE", 1)
    ]
    assert log_count(w, cid) == before + 1
    entry = w.rows("SELECT entry_type FROM log_entry WHERE community_id = %s ORDER BY idx DESC LIMIT 1", cid)
    assert entry == [("MARKET_OPENED",)]


def test_names_hidden_creation_needs_four_members_and_the_default_comes_from_the_policy(world: World) -> None:
    w = world
    (alice, bob, carol), small = setup(w, 3)
    problem(create(alice, w, small, visibility="NAMES_HIDDEN"), 422, "NAMES_HIDDEN_NEEDS_4_MEMBERS")
    assert w.scalar("SELECT count(*) FROM market WHERE community_id = %s", small) == 0
    dave = w.member("Dave")
    w.join(small, dave)
    r = create(alice, w, small, visibility="NAMES_HIDDEN")
    assert r.status_code == 201, r.text
    mid = UUID(r.json()["data"]["market_id"])
    assert w.scalar("SELECT visibility FROM market WHERE id = %s", mid) == "NAMES_HIDDEN"
    payload = w.scalar(
        "SELECT payload FROM log_entry WHERE community_id = %s AND entry_type = 'MARKET_OPENED' AND source_id = %s",
        small,
        mid,
    )
    assert b'"NAMES_HIDDEN"' in bytes(payload)
    # policy default (read under the community lock): a market without "visibility" follows it
    set_policy(w, small, default_visibility="NAMES_HIDDEN")
    r = create(bob, w, small)
    assert r.status_code == 201, r.text
    row = w.rows("SELECT visibility, policy_version FROM market WHERE id = %s", UUID(r.json()["data"]["market_id"]))
    assert row == [("NAMES_HIDDEN", 2)]
    del carol


def test_d76_creator_declaration_is_required_and_has_no_default(world: World) -> None:
    w = world
    (alice, *_), cid = setup(w, 2)
    body = market_body(w, cid)
    body.pop("influence_declaration")
    problem(alice.post(f"/api/v1/communities/{cid}/markets", body), 422, "INFLUENCE_DECLARATION_REQUIRED")
    problem(alice.post(f"/api/v1/communities/{cid}/markets", {**body, "influence_declaration": "MAYBE"}), 400,
            "VALIDATION_FAILED")  # fmt: skip
    assert w.scalar("SELECT count(*) FROM market WHERE community_id = %s", cid) == 0
    for value in ("YES", "NO", "UNSURE"):  # YES and UNSURE never block (D76)
        r = alice.post(f"/api/v1/communities/{cid}/markets", {**body, "influence_declaration": value})
        assert r.status_code == 201, r.text


def test_d76_declaration_corrections_keep_history_and_are_own_data(world: World) -> None:
    w = world
    (alice, bob, carol, _dave), cid = setup(w)
    mid = create(alice, w, cid, influence_declaration="NO").json()["data"]["market_id"]
    url = f"/api/v1/markets/{mid}/my-influence-declaration"
    r = alice.client.put(url, json={"influence_declaration": "YES"}, headers=alice.session.write_headers(key=uuid4()))
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["role"] == "CREATOR" and data["current"] == "YES"
    assert [h["value"] for h in data["history"]] == ["NO", "YES"]
    same = alice.client.put(
        url, json={"influence_declaration": "YES"}, headers=alice.session.write_headers(key=uuid4())
    )
    assert same.status_code == 200 and len(same.json()["data"]["history"]) == 2  # idempotent for the same value
    got = alice.get(url)
    assert got.status_code == 200 and got.json()["data"]["current"] == "YES"
    # a member without a declaration has nothing to correct; its own read is empty
    problem(bob.client.put(url, json={"influence_declaration": "NO"}, headers=bob.session.write_headers(key=uuid4())),
            409, "INVALID_STATE")  # fmt: skip
    assert bob.get(url).json()["data"] == {"market_id": mid, "role": "PARTICIPANT", "current": None, "history": []}
    outsider = w.member("Olga")
    same_404(outsider.get(url), outsider.get(f"/api/v1/markets/{uuid4()}/my-influence-declaration"))
    del carol


def test_d76_declarations_module_contract(world: World) -> None:
    """require_participant (B's call), names-hidden refusal of the participant mapping, staff history audited."""
    w = world
    (alice, bob, _carol, _dave), cid = setup(w)
    open_id = UUID(create(alice, w, cid).json()["data"]["market_id"])
    hidden_id = UUID(create(alice, w, cid, visibility="NAMES_HIDDEN").json()["data"]["market_id"])
    with w.tx() as tx, pytest.raises(declarations.InfluenceDeclarationRequired):
        declarations.require_participant(tx, open_id, bob.user_id, None)
    with w.tx() as tx:
        declarations.require_participant(tx, open_id, bob.user_id, declarations.Value.UNSURE)
        declarations.require_participant(tx, open_id, bob.user_id, None)  # already declared: nothing needed
        declarations.require_participant(tx, open_id, bob.user_id, declarations.Value.YES)  # a correction
        m = get(tx, open_id)
        h = get(tx, hidden_id)
        assert m is not None and h is not None
        shown = declarations.open_market_declarations(tx, m)
        assert shown == {alice.user_id: declarations.Value.NO, bob.user_id: declarations.Value.YES}
        with pytest.raises(Exception, match="Open-only"):
            declarations.open_market_declarations(tx, h)
        history = declarations.staff_history(tx, open_id, staff_user_id=alice.user_id, reason="case 7")
        assert [(r["role"], r["value"]) for r in history if r["user_id"] == bob.user_id] == [
            ("PARTICIPANT", "UNSURE"), ("PARTICIPANT", "YES")]  # fmt: skip
    audit = w.rows("SELECT target_id, reason FROM audit_event WHERE action = 'STAFF_INFLUENCE_DECLARATIONS_READ'")
    assert audit == [(open_id, "case 7")]


# --- T-DB M2–M4, T-SEC-60: consent drafts -----------------------------------------------------------------------------


def test_t_sec_60_pending_consent_is_visible_to_creator_and_subject_only_and_logs_nothing(world: World) -> None:
    w = world
    (alice, bob, carol, _dave), cid = setup(w)
    before = log_count(w, cid)
    data = subject_market(w, cid, alice, bob)
    mid = UUID(data["market_id"])
    m = w.rows(
        """SELECT created_at, close_at, consent_deadline, next_due_at, opened_at FROM market WHERE id = %s""", mid
    )[0]
    assert m[2] == min(m[0] + timedelta(hours=72), m[1] - timedelta(minutes=15)) == m[3] and m[4] is None
    assert w.scalar("SELECT count(*) FROM market_rules WHERE market_id = %s", mid) == 0  # no rules before opening
    assert w.scalar("SELECT count(*) FROM market_draft WHERE market_id = %s", mid) == 1
    assert w.scalar("SELECT count(*) FROM ledger_account WHERE kind = 'MARKET_ESCROW' AND market_id = %s", mid) == 1
    assert log_count(w, cid) == before  # nothing logged (M2)
    assert alice.get(f"/api/v1/markets/{mid}").status_code == 200
    assert bob.get(f"/api/v1/markets/{mid}").status_code == 200
    same_404(carol.get(f"/api/v1/markets/{mid}"), carol.get(f"/api/v1/markets/{uuid4()}"))
    for path in ("consent", "consent-decline", "withdrawal", "clarifications", "cancellation"):
        body: dict[str, Any] = {"consent": {"draft_hash": "0" * 64}, "clarifications": {"text": "x"},
                                "cancellation": {"reason": "x"}}.get(path, {})  # fmt: skip
        hidden = carol.post(f"/api/v1/markets/{mid}/{path}", body or None)
        unknown = carol.post(f"/api/v1/markets/{uuid4()}/{path}", body or None)
        same_404(hidden, unknown)
    listed = carol.get(f"/api/v1/communities/{cid}/markets", view="PENDING_CONSENT")
    assert listed.status_code == 200 and listed.json()["data"] == []


def test_t_db_m3_consent_opens_with_rules_v1_committing_the_subject_and_consent_time(world: World) -> None:
    w = world
    (alice, bob, carol, _dave), cid = setup(w)
    mid = subject_market(w, cid, alice, bob)["market_id"]
    problem(consent(alice, mid, draft_hash(w, mid)), 404, "NOT_FOUND")  # only the subject consents
    problem(consent(bob, mid, "ab" * 32), 409, "INVALID_STATE", "DRAFT_CHANGED")
    problem(bob.post(f"/api/v1/markets/{mid}/consent", {"draft_hash": "XYZ"}), 400, "VALIDATION_FAILED")
    problem(bob.post(f"/api/v1/markets/{mid}/consent"), 400, "VALIDATION_FAILED")  # the hash is required
    before = log_count(w, cid)
    r = consent(bob, mid, draft_hash(w, mid))
    assert r.status_code == 200 and r.json()["data"]["status"] == "OPEN", r.text
    assert log_count(w, cid) == before + 1
    row = w.rows("SELECT opened_at, next_due_at = close_at FROM market WHERE id = %s", UUID(mid))[0]
    consented = w.rows("SELECT decision, t, draft_version FROM market_consent WHERE market_id = %s", UUID(mid))
    assert consented == [("CONSENTED", row[0], 1)] and row[1] is True
    # the rules record committed by MARKET_OPENED names the subject and the consent time (D69, canonical §5.1)
    with w.tx() as tx:
        m = get(tx, UUID(mid))
        assert m is not None
        salt, commitment, text = tx.execute(
            "SELECT salt, commitment_hash, ARRAY[question, yes_means, source_text] FROM market_rules WHERE market_id = %s",
            (UUID(mid),),
        ).fetchone()
        record = lifecycle._rules_record(tx, w.ctx, m, tuple(text), subject_consented_at=row[0], opened_at=row[0],
                                         salt=bytes(salt))  # fmt: skip
    assert record["subject"] == w.cmid(cid, bob) and record["subject_consented_at"] is not None
    assert record_hash(record) == bytes(commitment)
    payload = w.scalar("SELECT payload FROM log_entry WHERE entry_type = 'MARKET_OPENED' AND source_id = %s", UUID(mid))
    assert bytes(commitment).hex().encode() in bytes(payload)
    problem(consent(bob, mid, draft_hash(w, mid)), 409, "INVALID_STATE", "ALREADY_DECIDED")
    del carol


def test_t_db_m4_decline_and_withdraw_reject_without_logging(world: World) -> None:
    w = world
    (alice, bob, carol, _dave), cid = setup(w)
    before = log_count(w, cid)
    declined = subject_market(w, cid, alice, bob)["market_id"]
    problem(alice.post(f"/api/v1/markets/{declined}/consent-decline"), 404, "NOT_FOUND")
    r = bob.post(f"/api/v1/markets/{declined}/consent-decline")
    assert r.status_code == 200 and r.json()["data"]["status"] == "REJECTED", r.text
    assert w.rows("SELECT decision FROM market_consent WHERE market_id = %s", UUID(declined)) == [("DECLINED",)]
    problem(consent(bob, declined, draft_hash(w, declined)), 409, "INVALID_STATE", "ALREADY_DECIDED")
    withdrawn = subject_market(w, cid, alice, carol)["market_id"]
    problem(carol.post(f"/api/v1/markets/{withdrawn}/withdrawal"), 403, "FORBIDDEN")  # subject: row 17
    r = alice.post(f"/api/v1/markets/{withdrawn}/withdrawal")
    assert r.status_code == 200 and r.json()["data"]["status"] == "REJECTED", r.text
    problem(alice.post(f"/api/v1/markets/{withdrawn}/withdrawal"), 409, "INVALID_STATE", "ALREADY_DECIDED")
    assert log_count(w, cid) == before
    ended = w.rows("SELECT status, ended_at IS NOT NULL, next_due_at FROM market WHERE community_id = %s", cid)
    assert sorted(ended) == [("REJECTED", True, None), ("REJECTED", True, None)]


def test_t_db_m4_expiry_at_the_deadline_by_request_and_by_worker(world: World) -> None:
    w = world
    (alice, bob, carol, _dave), cid = setup(w)
    before = log_count(w, cid)
    by_request = subject_market(w, cid, alice, bob)["market_id"]
    by_worker = subject_market(w, cid, alice, carol)["market_id"]
    w.advance_clock(72 * 3600)  # the deadline itself: consent at t = deadline is refused
    problem(consent(bob, by_request, draft_hash(w, by_request)), 409, "INVALID_STATE", "CONSENT_EXPIRED")
    assert w.scalar("SELECT status FROM market WHERE id = %s", UUID(by_request)) == "REJECTED"  # committed by advance
    assert w.run_worker() >= 1
    assert w.scalar("SELECT status FROM market WHERE id = %s", UUID(by_worker)) == "REJECTED"
    problem(carol.post(f"/api/v1/markets/{by_worker}/consent-decline"), 409, "INVALID_STATE", "CONSENT_EXPIRED")
    assert log_count(w, cid) == before
    assert (
        w.scalar("SELECT count(*) FROM market_consent WHERE market_id = ANY(%s)", [UUID(by_request), UUID(by_worker)])
        == 0
    )


def test_d69_close_shortens_the_deadline_and_subject_rules(world: World) -> None:
    w = world
    (alice, bob, carol, _dave), cid = setup(w)
    r = alice.post(f"/api/v1/communities/{cid}/markets",
                   market_body(w, cid, close_in=20 * 60, subject_member_id=w.member_id(cid, bob)))  # fmt: skip
    assert r.status_code == 201, r.text
    m = w.rows("SELECT close_at, consent_deadline FROM market WHERE id = %s", UUID(r.json()["data"]["market_id"]))[0]
    assert m[1] == m[0] - timedelta(minutes=15)  # min(created + 72 h, close - 15 min)
    cases = [
        ({"subject_member_id": w.member_id(cid, alice)}, "/subject_member_id", "MUST_DIFFER"),
        ({"subject_member_id": w.member_id(cid, bob), "resolver_member_id": w.member_id(cid, bob)},
         "/subject_member_id", "MUST_DIFFER"),
        ({"subject_member_id": w.member_id(cid, bob), "reviewer_member_id": w.member_id(cid, bob)},
         "/subject_member_id", "MUST_DIFFER"),
        ({"subject_member_id": str(uuid4())}, "/subject_member_id", "NOT_A_MEMBER"),
    ]  # fmt: skip
    for extra, pointer, code in cases:
        body = problem(create(alice, w, cid, **extra), 400, "VALIDATION_FAILED")
        assert body["errors"][0]["pointer"] == pointer and body["errors"][0]["code"] == code, body
    set_policy(w, cid, member_markets_allowed=False)
    problem(create(alice, w, cid, subject_member_id=w.member_id(cid, carol)), 422, "POLICY_DISALLOWS")


def test_d69_a_draft_change_invalidates_the_hash_the_subject_read(world: World) -> None:
    w = world
    (alice, bob, _carol, _dave), cid = setup(w)
    mid = subject_market(w, cid, alice, bob)["market_id"]
    seen = draft_hash(w, mid)
    with w.tx() as tx:
        lifecycle.revise_draft(tx, w.ctx, market_id=UUID(mid), user_id=alice.user_id,
                               question="Will the release ship by Friday?", yes_criteria="Tagged", source="Git")  # fmt: skip
    problem(consent(bob, mid, seen), 409, "INVALID_STATE", "DRAFT_CHANGED")
    # a creator correction of the declaration is a material change too (the declaration is a draft term)
    seen = draft_hash(w, mid)
    put = alice.client.put(f"/api/v1/markets/{mid}/my-influence-declaration", json={"influence_declaration": "YES"},
                           headers=alice.session.write_headers(key=uuid4()))  # fmt: skip
    assert put.status_code == 200, put.text
    problem(consent(bob, mid, seen), 409, "INVALID_STATE", "DRAFT_CHANGED")
    r = consent(bob, mid, draft_hash(w, mid))
    assert r.status_code == 200, r.text
    assert (
        w.scalar("SELECT question FROM market_rules WHERE market_id = %s", UUID(mid))
        == "Will the release ship by Friday?"
    )
    assert w.scalar("SELECT draft_version FROM market_consent WHERE market_id = %s", UUID(mid)) == 3
    with pytest.raises(InvalidState, match=r"no longer awaiting"), w.tx() as tx:
        lifecycle.revise_draft(tx, w.ctx, market_id=UUID(mid), user_id=alice.user_id, question="Changed question?",
                               yes_criteria="Y", source="S")  # fmt: skip


# --- REQ-M4: clarifications -------------------------------------------------------------------------------------------


def test_clarifications_chain_rules_versions_and_are_creator_or_resolver_only(world: World) -> None:
    w = world
    (alice, bob, carol, _dave), cid = setup(w)
    mid = create(alice, w, cid, resolver_member_id=w.member_id(cid, bob)).json()["data"]["market_id"]
    url = f"/api/v1/markets/{mid}/clarifications"
    v1 = bytes(w.scalar("SELECT commitment_hash FROM market_rules WHERE market_id = %s AND version = 1", UUID(mid)))
    r = alice.post(url, {"text": "Friday means Friday in UTC."})
    assert r.status_code == 201, r.text
    assert r.json()["data"]["version"] == 2 and r.json()["data"]["added_by"]["is_me"] is True
    r2 = bob.post(url, {"text": "The release tag counts, not the announcement."})
    assert r2.status_code == 201 and r2.json()["data"]["version"] == 3, r2.text
    problem(carol.post(url, {"text": "I want to clarify too"}), 403, "NOT_ELIGIBLE")
    problem(alice.post(url, {"text": "call me at +7 912 345-67-89"}), 422, "PROHIBITED_TOPIC")
    held_words = alice.post(url, {"text": "This is not about whether Ivan gets arrested."})
    assert held_words.status_code == 201, held_words.text  # a clarification is never held (D68/D77)
    entries = w.rows(
        """SELECT payload FROM log_entry WHERE community_id = %s AND entry_type = 'RULES_CLARIFIED' ORDER BY idx""", cid
    )
    assert len(entries) == 3 and v1.hex().encode() in bytes(entries[0][0])
    v2 = bytes(w.scalar("SELECT commitment_hash FROM market_rules WHERE market_id = %s AND version = 2", UUID(mid)))
    assert v2.hex().encode() in bytes(entries[1][0])  # prev_hash of v3 = hash of v2
    view = alice.get(f"/api/v1/markets/{mid}").json()["data"]
    assert [c["version"] for c in view["clarifications"]] == [2, 3, 4]
    pending = subject_market(w, cid, alice, carol)["market_id"]
    problem(alice.post(f"/api/v1/markets/{pending}/clarifications", {"text": "Not open yet"}), 409, "INVALID_STATE")


# --- T-DB M6, D66: cancel --------------------------------------------------------------------------------------------


def test_t_db_m6_creator_cancel_before_the_first_prediction_and_the_m7_admin_cancel(world: World) -> None:
    w = world
    (alice, bob, carol, dave), cid = setup(w)
    mid = create(bob, w, cid).json()["data"]["market_id"]
    url = f"/api/v1/markets/{mid}/cancellation"
    problem(carol.post(url, {"reason": "spam"}), 403, "FORBIDDEN")  # a plain member
    r = bob.post(url, {"reason": "asked the wrong question"})
    assert r.status_code == 200 and r.json()["data"]["status"] == "SETTLED", r.text
    settlement = w.rows("SELECT outcome, void_cause FROM settlement WHERE market_id = %s", UUID(mid))
    assert settlement == [("CANCELLED", "CREATOR_CANCELLED")]
    audit = w.rows("SELECT actor_id, target_id, reason, details FROM audit_event WHERE action = 'MARKET_CANCELLED'")
    assert audit == [(bob.user_id, UUID(mid), "asked the wrong question", {"void_cause": "CREATOR_CANCELLED"})]
    problem(bob.post(url, {"reason": "again"}), 409, "INVALID_STATE")
    # with a prediction: the creator may no longer cancel an Open market; an owner with a position is not eligible
    m2 = create(bob, w, cid).json()["data"]["market_id"]
    p = alice.post(
        f"/api/v1/markets/{m2}/predictions", {"side": "YES", "stake": str(YAP), "influence_declaration": "NO"}
    )
    assert p.status_code == 201, p.text
    problem(bob.post(f"/api/v1/markets/{m2}/cancellation", {"reason": "late"}), 409, "INVALID_STATE")
    problem(alice.post(f"/api/v1/markets/{m2}/cancellation", {"reason": "late"}), 403, "NOT_ELIGIBLE")
    # M7 (M1.8): an owner without a position voids another member's market (stream A's tests: test_a_m18_*)
    m3 = create(bob, w, cid).json()["data"]["market_id"]
    assert alice.post(f"/api/v1/markets/{m3}/cancellation", {"reason": "not mine"}).status_code == 200
    assert w.scalar("SELECT void_cause FROM settlement WHERE market_id = %s", UUID(m3)) == "ADMIN_CANCELLED"
    del dave


# --- T-SEC-14 ----------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    ["<script>alert(1)</script> will it ship?", "Will [x](javascript:alert(1)) ship?", "Will раураl.com ship soon?"],
)
def test_t_sec_14_market_and_clarification_text_is_returned_verbatim_as_json(world: World, text: str) -> None:
    w = world
    (alice, *_), cid = setup(w, 2)
    r = alice.post(f"/api/v1/communities/{cid}/markets", market_body(w, cid, question=text, yes_criteria=text))
    assert r.status_code == 201, r.text
    assert r.headers["content-type"].startswith("application/json")
    assert r.json()["data"]["question"] == text and r.json()["data"]["rules"]["yes_criteria"] == text
    c = alice.post(f"/api/v1/markets/{r.json()['data']['market_id']}/clarifications", {"text": text})
    assert c.status_code == 201 and c.json()["data"]["text"] == text, c.text


def test_t_sec_14_bidi_and_control_characters_in_market_text(world: World) -> None:
    """SEC-X4 (M1.6 integration CR-A8): control characters and the bidi overrides/isolates are **stripped** from every
    member text of the item routes (``item_common.Text``) before validation, screening, storage and the rules
    commitment; line breaks stay. The same rule for questions, criteria, sources, clarifications and comments."""
    w = world
    (alice, *_), cid = setup(w, 2)
    dirty = "Will a" + chr(0x202E) + "b ship this " + chr(0x2066) + "week" + chr(0x2069) + "?" + chr(0x07) + chr(0x1B)
    clean = "Will ab ship this week?"
    r = alice.post(f"/api/v1/communities/{cid}/markets",
                   market_body(w, cid, question=dirty, yes_criteria="Line one\r\nLine" + chr(0x202D) + " two\tdone"))  # fmt: skip
    assert r.status_code == 201, r.text
    data = r.json()["data"]
    assert data["question"] == clean and data["rules"]["yes_criteria"] == "Line one\nLine two\tdone"
    mid = data["market_id"]
    stored = w.rows("SELECT question, yes_means FROM market_rules WHERE market_id = %s", UUID(mid))
    assert stored == [(clean, "Line one\nLine two\tdone")]
    c = alice.post(f"/api/v1/markets/{mid}/clarifications", {"text": "Means " + chr(0x202E) + "this" + chr(0x00)})
    assert c.status_code == 201 and c.json()["data"]["text"] == "Means this", c.text
    k = alice.post(f"/api/v1/markets/{mid}/comments", {"text": chr(0x2067) + "nice" + chr(0x2069) + chr(0x7F)})
    assert k.status_code == 201 and k.json()["data"]["text"] == "nice", k.text
    # only invisible characters: nothing is left, so the length rule refuses it
    empty = alice.post(f"/api/v1/markets/{mid}/comments", {"text": chr(0x202E) + chr(0x07)})
    assert empty.status_code == 400 and empty.json()["code"] == "VALIDATION_FAILED"


# --- creation in a closed community (D60 unchanged) -----------------------------------------------------------------


def test_creation_in_a_closed_community_is_refused_for_every_path(world: World) -> None:
    w = world
    (alice, bob), cid = setup(w, 2)
    w.owner.execute("UPDATE yapbet.community SET closed_at = now() WHERE id = %s", (cid,))
    problem(create(alice, w, cid), 409, "COMMUNITY_CLOSED")
    problem(create(alice, w, cid, question="Will Ivan be arrested this year?"), 409, "COMMUNITY_CLOSED")
    problem(create(alice, w, cid, subject_member_id=w.member_id(cid, bob)), 409, "COMMUNITY_CLOSED")
    assert w.scalar("SELECT count(*) FROM market WHERE community_id = %s", cid) == 0
    assert w.scalar("SELECT count(*) FROM review_request WHERE community_id = %s", cid) == 0


def test_idempotent_replay_and_key_reuse(world: World) -> None:
    w = world
    (alice, bob, _carol, _dave), cid = setup(w)
    key = uuid4()
    body = market_body(w, cid, subject_member_id=w.member_id(cid, bob))
    first = alice.post(f"/api/v1/communities/{cid}/markets", body, key=key)
    again = alice.post(f"/api/v1/communities/{cid}/markets", body, key=key)
    assert first.status_code == again.status_code == 201
    assert again.headers.get("Idempotent-Replayed") == "true" and first.json()["data"] == again.json()["data"]
    problem(alice.post(f"/api/v1/communities/{cid}/markets", {**body, "question": "Another question here?"}, key=key),
            422, "IDEMPOTENCY_KEY_REUSED")  # fmt: skip
    assert w.scalar("SELECT count(*) FROM market WHERE community_id = %s", cid) == 1
    mid = first.json()["data"]["market_id"]
    k2 = uuid4()
    one = bob.post(f"/api/v1/markets/{mid}/consent", {"draft_hash": draft_hash(w, mid)}, key=k2)
    two = bob.post(f"/api/v1/markets/{mid}/consent", {"draft_hash": draft_hash(w, mid)}, key=k2)
    assert one.status_code == two.status_code == 200 and two.headers.get("Idempotent-Replayed") == "true"
    assert (
        w.scalar("SELECT count(*) FROM log_entry WHERE entry_type = 'MARKET_OPENED' AND source_id = %s", UUID(mid)) == 1
    )


def test_rate_limits_count_created_and_held_submissions(world: World) -> None:
    w = world
    (alice, *_), cid = setup(w, 2)
    for i in range(10):
        q = "Will Ivan be arrested this year?" if i % 3 == 0 else f"Will release {i} ship on time?"
        r = alice.post(f"/api/v1/communities/{cid}/markets", market_body(w, cid, question=q))
        assert r.status_code in (201, 202), r.text
        if r.status_code == 202:
            w.owner.execute("UPDATE yapbet.review_request SET status = 'EXPIRED', decided_at = now() WHERE id = %s",
                            (UUID(r.json()["data"]["review_request_id"]),))  # fmt: skip
    limited = alice.post(f"/api/v1/communities/{cid}/markets", market_body(w, cid))
    problem(limited, 429, "RATE_LIMITED")
    assert int(limited.headers["Retry-After"]) >= 1
    assert w.scalar("SELECT count(*) FROM market WHERE community_id = %s", cid) == 6
