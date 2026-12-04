"""D86 (M1.9 contract CF2): the consent-draft revision API — ownership, history, hash binding, deadlines, staleness,
limits, replay. The lock-level races are in ``test_a_concurrency`` (consent vs draft change, both orders)."""

from __future__ import annotations

from uuid import UUID, uuid4

import pytest

from tests.markets.a_support import consent, draft_hash, problem, setup, subject_market
from tests.markets.world import Member, World
from yapbet.markets import lifecycle

pytestmark = pytest.mark.db

NEW = {"question": "Will the release ship by Friday?", "yes_criteria": "Tagged in git", "source": "Git history"}


def revise(m: Member, mid: str, base: str, key: UUID | None = None, **over: str) -> object:
    return m.post(f"/api/v1/markets/{mid}/draft-revisions", {**NEW, "base_draft_hash": base, **over}, key=key)


def test_revision_creates_a_version_invalidates_the_old_hash_and_keeps_deadlines(world: World) -> None:
    w = world
    (alice, bob, _c, _d), cid = setup(w)
    mid = subject_market(w, cid, alice, bob)["market_id"]
    before = w.rows("SELECT close_at, consent_deadline FROM market WHERE id = %s", UUID(mid))[0]
    old = draft_hash(w, mid)
    r = revise(alice, mid, old)
    assert r.status_code == 201, r.text  # type: ignore[attr-defined]
    data = r.json()["data"]  # type: ignore[attr-defined]
    new = data["consent_draft"]
    assert new["version"] == 2 and new["draft_hash"] != old and data["question"] == NEW["question"]
    assert w.rows("SELECT close_at, consent_deadline FROM market WHERE id = %s", UUID(mid))[0] == before
    problem(consent(bob, mid, old), 409, "INVALID_STATE", "DRAFT_CHANGED")  # the earlier read is invalid
    ok = consent(bob, mid, new["draft_hash"])
    assert ok.status_code == 200 and ok.json()["data"]["status"] == "OPEN", ok.text
    assert (
        w.scalar("SELECT question FROM market_rules WHERE market_id = %s AND version = 1", UUID(mid)) == NEW["question"]
    )


def test_same_text_changes_nothing_and_a_stale_base_is_refused(world: World) -> None:
    w = world
    (alice, bob, _c, _d), cid = setup(w)
    mid = subject_market(w, cid, alice, bob)["market_id"]
    first = draft_hash(w, mid)
    original = w.rows("SELECT question, yes_means, source_text FROM market_draft WHERE market_id = %s", UUID(mid))[0]
    same = revise(alice, mid, first, question=original[0], yes_criteria=original[1], source=original[2])
    assert same.status_code == 200  # type: ignore[attr-defined]
    assert w.scalar("SELECT count(*) FROM market_draft WHERE market_id = %s", UUID(mid)) == 1
    assert revise(alice, mid, first).status_code == 201  # type: ignore[attr-defined]
    stale = revise(alice, mid, first, question="Will the release ship by Monday?")  # still based on version 1
    problem(stale, 409, "INVALID_STATE", "DRAFT_CHANGED")
    assert w.scalar("SELECT count(*) FROM market_draft WHERE market_id = %s", UUID(mid)) == 2


def test_only_the_creator_revises_everyone_else_cannot(world: World) -> None:
    w = world
    (alice, bob, carol, _d), cid = setup(w)
    mid = subject_market(w, cid, alice, bob)["market_id"]
    h = draft_hash(w, mid)
    problem(revise(bob, mid, h), 403, "FORBIDDEN")
    out = revise(carol, mid, h)
    assert out.status_code == 404  # type: ignore[attr-defined]  # the market does not exist for her before it opens
    assert w.scalar("SELECT count(*) FROM market_draft WHERE market_id = %s", UUID(mid)) == 1
    assert carol.get(f"/api/v1/markets/{mid}/draft-revisions").status_code == 404


def test_revision_is_refused_after_the_deadline_decision_or_on_an_open_market(world: World) -> None:
    w = world
    (alice, bob, carol, _d), cid = setup(w)
    expired = subject_market(w, cid, alice, bob)["market_id"]
    h = draft_hash(w, expired)
    w.advance_clock(73 * 3600)
    problem(revise(alice, expired, h), 409, "INVALID_STATE", "CONSENT_EXPIRED")
    mid = subject_market(w, cid, alice, carol)["market_id"]
    h = draft_hash(w, mid)
    assert consent(carol, mid, h).status_code == 200
    problem(revise(alice, mid, h), 409, "INVALID_STATE", "ALREADY_DECIDED")


def test_history_lists_versions_with_the_subjects_decision(world: World) -> None:
    w = world
    (alice, bob, carol, _d), cid = setup(w)
    mid = subject_market(w, cid, alice, bob)["market_id"]
    v1 = draft_hash(w, mid)
    v2 = revise(alice, mid, v1).json()["data"]["consent_draft"]["draft_hash"]  # type: ignore[attr-defined]
    for who in (alice, bob):
        r = who.get(f"/api/v1/markets/{mid}/draft-revisions")
        assert r.status_code == 200, r.text
        revs = r.json()["data"]["revisions"]
        assert [x["version"] for x in revs] == [1, 2]
        assert [x["current"] for x in revs] == [False, True] and revs[1]["draft_hash"] == v2
        assert all(x["subject_decision"] is None for x in revs)
    assert consent(bob, mid, v2).status_code == 200
    revs = alice.get(f"/api/v1/markets/{mid}/draft-revisions").json()["data"]["revisions"]
    assert revs[1]["subject_decision"]["decision"] == "CONSENTED" and revs[0]["subject_decision"] is None
    assert carol.get(f"/api/v1/markets/{mid}/draft-revisions").status_code == 404  # opened: still creator/subject only


def test_replay_validation_screening_and_the_revision_limit(world: World) -> None:
    w = world
    (alice, bob, _c, _d), cid = setup(w)
    mid = subject_market(w, cid, alice, bob)["market_id"]
    h = draft_hash(w, mid)
    key = uuid4()
    first = revise(alice, mid, h, key)
    again = revise(alice, mid, h, key)  # same key and body: the recorded answer, no second version
    assert (first.status_code, again.status_code) == (201, 201)  # type: ignore[attr-defined]
    assert again.headers["Idempotent-Replayed"] == "true"  # type: ignore[attr-defined]
    assert w.scalar("SELECT count(*) FROM market_draft WHERE market_id = %s", UUID(mid)) == 2
    bad = alice.post(f"/api/v1/markets/{mid}/draft-revisions", {**NEW, "base_draft_hash": "xyz"})
    problem(bad, 400, "VALIDATION_FAILED")
    missing = alice.post(f"/api/v1/markets/{mid}/draft-revisions", NEW)
    problem(missing, 400, "VALIDATION_FAILED")
    current = draft_hash(w, mid)
    for i in range(lifecycle.MAX_DRAFT_REVISIONS - 1):
        r = revise(alice, mid, current, question=f"Will the release ship in week {i + 2} of the year?")
        assert r.status_code == 201, r.text  # type: ignore[attr-defined]
        current = r.json()["data"]["consent_draft"]["draft_hash"]  # type: ignore[attr-defined]
    problem(revise(alice, mid, current, question="One revision too many for this draft?"), 409, "INVALID_STATE",
            "DRAFT_REVISION_LIMIT")  # fmt: skip


def test_the_subject_is_notified_once_per_new_version_and_nobody_else(world: World) -> None:
    w = world
    (alice, bob, carol, _d), cid = setup(w)
    mid = subject_market(w, cid, alice, bob)["market_id"]
    h = draft_hash(w, mid)

    def notices(user: Member) -> list[tuple[str, dict]]:  # type: ignore[type-arg]
        return [
            (str(r[0]), r[1])
            for r in w.rows(
                "SELECT kind, payload FROM notification WHERE user_id = %s ORDER BY created_at, id", user.user_id
            )
        ]

    assert [k for k, _ in notices(bob)] == ["MARKET_NEEDS_CONSENT"]
    key = uuid4()
    assert revise(alice, mid, h, key).status_code == 201  # type: ignore[attr-defined]
    assert revise(alice, mid, h, key).status_code == 201  # replay: no second notice  # type: ignore[attr-defined]
    got = notices(bob)
    assert [k for k, _ in got] == ["MARKET_NEEDS_CONSENT", "MARKET_DRAFT_REVISED"]
    payload = got[1][1]
    assert payload["ref"] == {"type": "MARKET", "id": mid} and set(payload["params"]) == {"title"}
    assert all(k != "MARKET_DRAFT_REVISED" for k, _ in notices(alice) + notices(carol))
    same = revise(alice, mid, draft_hash(w, mid))  # unchanged text again: no version, no notice
    assert same.status_code == 200  # type: ignore[attr-defined]
    assert [k for k, _ in notices(bob)].count("MARKET_DRAFT_REVISED") == 1
