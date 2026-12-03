"""M1.8 stream A on the API (real PostgreSQL 18): the operations of resolution, disputes, votes and admin cancel through
HTTP — session, CSRF, ``Idempotency-Key`` (replay, reuse, missing), existence-before-body, the byte-identical ``404`` for
non-members and staff, field errors, bounded evidence (links and notes only, never fetched, safely returned),
``getEvidence`` in both visibilities (pseudonyms only when names are hidden; a hidden item is ``REMOVED``) and the
permission matrix by role and state. Every response is also checked against the OpenAPI document by the test hook."""

from __future__ import annotations

import socket
from typing import Any
from uuid import UUID, uuid4, uuid7

import pytest

from tests.markets.a18_support import closed_market, dispute, propose, vote, vworld
from tests.markets.a_support import Staff, problem, same_404
from tests.markets.s0_support import cast, entries
from tests.markets.world import World

pytestmark = pytest.mark.db
world = vworld

LINK = {"kind": "LINK", "url": "https://example.test/report?id=7&q=<script>alert(1)</script>"}


def _anon(w: World) -> Any:
    from fastapi.testclient import TestClient  # noqa: PLC0415

    return TestClient(w.app, raise_server_exceptions=False)


def test_unauthenticated_csrf_key_and_path_rules(world: World) -> None:
    w = world
    c = cast(w)
    m = closed_market(w, c, reviewer=c.erin)
    paths = {
        "resolution": {"outcome": "NO", "evidence": [{"kind": "NOTE", "text": "x"}]},
        "disputes": {"ground": "OTHER", "reason": "r"},
        "dispute/decision": {"decision": "INVALID", "reason": "r"},
        "dispute/votes": {"vote": "YES"},
        "cancellation": {"reason": "r"},
    }
    anon = _anon(w)
    for path, body in paths.items():
        url = f"/api/v1/markets/{m.id}/{path}"
        assert anon.post(url, json=body).status_code == 401, path  # no session
        headers = c.alice.session.write_headers()  # CSRF and Origin but no Idempotency-Key
        r = c.alice.client.post(url, json=body, headers=headers)
        assert r.status_code == 400 and r.json()["code"] == "IDEMPOTENCY_KEY_REQUIRED", (path, r.text)
        bad = c.alice.client.post(url, json=body, headers={"Idempotency-Key": str(uuid4()), "Origin": "https://x.test"})
        assert bad.status_code == 403 and bad.json()["code"] == "CSRF_FAILED", (path, bad.text)
        same_404(
            c.alice.post(f"/api/v1/markets/not-a-uuid/{path}", body),
            c.alice.post(f"/api/v1/markets/{uuid4()}/{path}", body),
        )
    assert w.scalar("SELECT count(*) FROM resolution") == 0


def test_staff_and_non_members_get_the_same_404_on_every_operation(world: World) -> None:
    w = world
    c = cast(w)
    m = closed_market(w, c, reviewer=c.erin, visibility="NAMES_HIDDEN")
    propose(c.alice, m, "NO")
    dispute(c.bob, m)
    outsider, staff = w.member("Zed"), Staff(w, "MODERATOR")
    mine = {"resolution": {"outcome": "NO", "evidence": [{"kind": "NOTE", "text": "x"}]},
            "disputes": {"ground": "OTHER", "reason": "r"}, "dispute/decision": {"decision": "INVALID", "reason": "r"},
            "dispute/votes": {"vote": "YES"}, "cancellation": {"reason": "r"}}  # fmt: skip
    ghost = uuid4()
    for path, body in mine.items():
        want = outsider.post(f"/api/v1/markets/{ghost}/{path}", body)
        same_404(outsider.post(f"/api/v1/markets/{m.id}/{path}", body), want)
        assert staff.post(f"/api/v1/markets/{m.id}/{path}", body).status_code == 404, path
    ev = w.scalar("SELECT id FROM evidence_item LIMIT 1")
    same_404(outsider.get(f"/api/v1/evidence/{ev}"), outsider.get(f"/api/v1/evidence/{uuid4()}"))
    assert w.scalar("SELECT count(*) FROM dispute_vote") == 0


def test_propose_and_join_replay_by_key_and_refuse_a_changed_body(world: World) -> None:
    w = world
    c = cast(w)
    m = closed_market(w, c, reviewer=c.erin)
    key = UUID("33333333-3333-4333-8333-333333333333")
    body = {"outcome": "NO", "evidence": [{"kind": "NOTE", "text": "Announced."}]}
    first = c.alice.post(f"/api/v1/markets/{m.id}/resolution", body, key=key)
    again = c.alice.post(f"/api/v1/markets/{m.id}/resolution", body, key=key)
    assert first.status_code == 201 and again.json() == first.json()
    assert again.headers.get("Idempotent-Replayed") == "true"
    problem(
        c.alice.post(f"/api/v1/markets/{m.id}/resolution", {**body, "outcome": "YES"}, key=key),
        422,
        "IDEMPOTENCY_KEY_REUSED",
    )
    assert w.scalar("SELECT count(*) FROM resolution") == 1 and len(entries(w, c.cid)["RESOLUTION_PROPOSED"]) == 1
    jk = UUID("44444444-4444-4444-8444-444444444444")
    d1 = c.bob.post(f"/api/v1/markets/{m.id}/disputes", {"ground": "OTHER", "reason": "r"}, key=jk)
    d2 = c.bob.post(f"/api/v1/markets/{m.id}/disputes", {"ground": "OTHER", "reason": "r"}, key=jk)
    assert d1.status_code == 201 and d2.json() == d1.json()
    problem(dispute(c.bob, m), 409, "ALREADY_CLAIMANT")  # a new key is a new request
    jc = c.carol.post(f"/api/v1/markets/{m.id}/disputes", {"ground": "OTHER", "reason": "r2"}, key=uuid7())
    assert jc.status_code == 201
    assert w.scalar("SELECT count(*) FROM dispute_claim") == 2 and len(entries(w, c.cid)["DISPUTE_JOINED"]) == 1


def test_permission_matrix_by_role_and_state(world: World) -> None:
    """Resolver, plain member, owner, reviewer and non-participant against propose / dispute / decide / vote / cancel."""
    w = world
    c = cast(w)
    m = closed_market(w, c, reviewer=c.erin)
    # CLOSED: only the resolver (or, later, an eligible admin) proposes; nobody can dispute, decide or vote yet
    problem(propose(c.bob, m), 403, "NOT_ELIGIBLE")
    problem(dispute(c.bob, m), 409, "INVALID_STATE")
    problem(
        c.erin.post(f"/api/v1/markets/{m.id}/dispute/decision", {"decision": "INVALID", "reason": "r"}),
        409,
        "INVALID_STATE",
    )
    problem(vote(c.dave, m, "YES"), 409, "INVALID_STATE")
    assert propose(c.alice, m).status_code == 201
    problem(propose(c.alice, m), 409, "INVALID_STATE")  # one proposal per market
    # PROPOSED: the proposer cannot dispute; a non-participant is not one; a participant disputes
    problem(dispute(c.alice, m), 403, "NOT_ELIGIBLE")
    problem(dispute(c.dave, m), 403, "NOT_PARTICIPANT")
    problem(dispute(c.erin, m), 403, "NOT_PARTICIPANT")
    assert dispute(c.bob, m).status_code == 201
    # DISPUTED (reviewer step): only the reviewer decides; nobody votes
    for who in (c.alice, c.bob, c.carol, c.dave, c.frank):
        problem(
            who.post(f"/api/v1/markets/{m.id}/dispute/decision", {"decision": "INVALID", "reason": "r"}),
            403,
            "NOT_ELIGIBLE",
        )
        problem(vote(who, m, "NO"), 409, "INVALID_STATE")
    problem(c.alice.post(f"/api/v1/markets/{m.id}/cancellation", {"reason": "r"}), 409, "INVALID_STATE")
    assert (
        c.erin.post(f"/api/v1/markets/{m.id}/dispute/decision", {"decision": "INVALID", "reason": "r"}).status_code
        == 200
    )


def test_evidence_is_bounded_links_and_notes_only(world: World) -> None:
    w = world
    c = cast(w)
    m = closed_market(w, c)
    url = f"/api/v1/markets/{m.id}/resolution"

    def pointer(body: dict[str, Any]) -> tuple[int, str, str]:
        r = c.alice.post(url, body)
        e = r.json().get("errors", [{}])[0]
        return r.status_code, e.get("pointer", ""), e.get("code", "")

    ok = [{"kind": "NOTE", "text": "n"}]
    assert pointer({"outcome": "NO", "evidence": []})[:2] == (400, "/evidence")
    assert pointer({"outcome": "NO", "evidence": ok * 11})[:2] == (400, "/evidence")  # at most 10 items
    assert pointer({"outcome": "NO", "evidence": [{"kind": "NOTE", "text": "x" * 2001}]}) == (
        400,
        "/evidence/0/text",
        "TOO_LONG",
    )
    for bad in (
        {"kind": "LINK", "url": "javascript:alert(1)"},
        {"kind": "LINK", "url": "data:text/html;base64,AAAA"},
        {"kind": "LINK", "url": "file:///etc/passwd"},
        {"kind": "LINK", "url": "https://user:pw@example.test/"},
        {"kind": "LINK", "url": "https://exa mple.test/"},
        {"kind": "IMAGE", "upload_id": str(uuid4())},
        {"kind": "NOTE", "text": "x", "label": "l"},
        {"kind": "NOTE", "text": "x", "url": "https://e.test"},
    ):
        assert pointer({"outcome": "NO", "evidence": [bad]})[0] == 400, bad
    assert w.scalar("SELECT count(*) FROM evidence_item") == 0
    assert c.alice.post(url, {"outcome": "NO", "evidence": ok * 10}).status_code == 201  # exactly 10 is fine


def test_get_evidence_returns_links_and_notes_as_plain_data_and_never_fetches(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D112: the backend never fetches an evidence URL (every socket connect would fail the request) and a link is
    returned verbatim as a JSON string — no preview, no expansion, no HTML."""
    w = world
    c = cast(w)
    m = closed_market(w, c, reviewer=c.erin)
    r = c.alice.post(
        f"/api/v1/markets/{m.id}/resolution",
        {"outcome": "NO", "evidence": [LINK, {"kind": "NOTE", "text": "Line one\r\nline <b>two</b>\u200b"}]},
    )
    assert r.status_code == 201, r.text
    assert dispute(c.bob, m, evidence=[{"kind": "LINK", "url": "https://claim.test/a"}]).status_code == 201
    rows = w.rows("SELECT id, kind FROM evidence_item ORDER BY id")
    refused = socket.socket.connect

    def no_network(*_a: Any, **_k: Any) -> None:
        raise AssertionError("the backend must never fetch evidence")

    monkeypatch.setattr(socket.socket, "connect", no_network)  # the test client is in process (no sockets)
    seen = {}
    for eid, kind in rows:
        resp = c.carol.get(f"/api/v1/evidence/{eid}")
        assert resp.status_code == 200, resp.text
        assert (
            resp.headers["content-type"].startswith("application/json") and resp.headers["cache-control"] == "no-store"
        )
        seen[kind, resp.json()["data"]["attached_to"]] = resp.json()["data"]
    monkeypatch.setattr(socket.socket, "connect", refused)
    link = seen["LINK", "RESOLUTION"]
    assert link["url"] == LINK["url"] and link["state"] == "VISIBLE" and "text" not in link
    note = seen["NOTE", "RESOLUTION"]
    assert note["text"] == "Line one\nline <b>two</b>" and note["kind"] == "NOTE"  # normalised, never rendered
    assert seen["LINK", "DISPUTE_CLAIM"]["url"] == "https://claim.test/a"
    payload = entries(w, c.cid)["RESOLUTION_PROPOSED"][0]
    assert link["content_hash"] in payload["evidence_hashes"] and note["content_hash"] in payload["evidence_hashes"]
    assert link["added_by"]["member"]["cmid"] == w.cmid(c.cid, c.alice)


def test_get_evidence_in_a_names_hidden_market_names_authors_by_pseudonym(world: World) -> None:
    w = world
    c = cast(w)
    m = closed_market(w, c, reviewer=c.erin, visibility="NAMES_HIDDEN")
    propose(c.alice, m, "NO")
    dispute(c.bob, m, evidence=[{"kind": "NOTE", "text": "Bob's note"}])
    claim_item = w.rows("SELECT e.id FROM evidence_item e WHERE e.dispute_claim_id IS NOT NULL")[0][0]
    resp = c.dave.get(f"/api/v1/evidence/{claim_item}")
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["added_by"]["author_kind"] == "PSEUDONYM" and "member" not in data["added_by"]
    assert w.cmid(c.cid, c.bob) not in resp.text and str(c.bob.user_id) not in resp.text
    resolution_item = w.rows("SELECT id FROM evidence_item WHERE resolution_id IS NOT NULL")[0][0]
    mine = c.dave.get(f"/api/v1/evidence/{resolution_item}").json()["data"]
    # the resolver is a public role in both visibilities (contracts §7.1): named by cmid, never by pseudonym
    assert mine["added_by"] == {"author_kind": "MEMBER", "member": mine["added_by"]["member"]}
    assert mine["added_by"]["member"]["cmid"] == w.cmid(c.cid, c.alice)


def test_a_hidden_evidence_item_is_removed_in_getevidence(world: World) -> None:
    w = world
    c = cast(w)
    m = closed_market(w, c)
    propose(c.alice, m, "NO")
    eid = w.rows("SELECT id FROM evidence_item")[0][0]
    action = uuid7()
    w.owner.execute(
        """INSERT INTO yapbet.moderation_action (id, community_id, actor_user_id, action, target_type, target_id, reason, t)
           VALUES (%s, %s, %s, 'HIDE_EVIDENCE', 'EVIDENCE', %s, 'abuse', now())""",
        (action, c.cid, c.alice.user_id, eid),
    )
    w.owner.execute(
        "INSERT INTO yapbet.hidden_content (target_type, target_id, community_id, moderation_action_id, hidden_at)"
        " VALUES ('EVIDENCE', %s, %s, %s, now())",
        (eid, c.cid, action),
    )
    data = c.bob.get(f"/api/v1/evidence/{eid}").json()["data"]
    assert data["state"] == "REMOVED" and "text" not in data and "url" not in data
    assert len(data["content_hash"]) == 64  # the hash stays (it is what the log commits to)


def test_fallback_event_time_and_the_read_model_through_http(world: World) -> None:
    from tests.markets.s0_support import advance_to  # noqa: PLC0415

    w = world
    c = cast(w)
    m = closed_market(w, c, resolver=c.frank)
    assert c.alice.get(f"/api/v1/markets/{m.id}").json()["data"]["actions"].count("PROPOSE") == 0
    advance_to(w, m.fallback_at, 5)
    assert "PROPOSE" in c.alice.get(f"/api/v1/markets/{m.id}").json()["data"]["actions"]  # an eligible owner: own facts
    assert "PROPOSE" not in c.bob.get(f"/api/v1/markets/{m.id}").json()["data"]["actions"]
    assert "PROPOSE" in c.frank.get(f"/api/v1/markets/{m.id}").json()["data"]["actions"]  # the resolver still may
    r = c.alice.post(
        f"/api/v1/markets/{m.id}/resolution",
        {"outcome": "YES", "evidence": [{"kind": "NOTE", "text": "x"}], "event_time": None},
    )
    assert r.status_code == 201 and r.json()["data"]["resolution"]["proposer_role"] == "FALLBACK_ADMIN"
    assert r.json()["data"]["resolution"]["event_time"] is None
