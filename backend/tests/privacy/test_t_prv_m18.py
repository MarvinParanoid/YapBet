"""M1.8 leak suite and privacy tests, stream D (M1.8 integration contracts §7, §10.1; privacy requirements; D111–D116).

Built on the frozen crawler (:mod:`tests.support.leak_crawler`, extended through markers only) and the M1.6 viewer matrix
(:mod:`tests.privacy.leak`): every mounted ``GET`` is driven as every role (owner and creator, admin, resolver, reviewer, a
zero-stake forecaster, stakers, a plain member, the subject of another market, a non-member, a former member, operator and
moderator staff) in every M1.8 state of a names-hidden market — proposed, disputed (reviewer step), voting with votes cast, settled by
vote, settled by decision, admin-cancelled, removed, closed with the cascade done — and every response (status, headers, body,
``4xx`` bodies, decoded cursors) is scanned for

* the claimant X's identity (user id, e-mail, display name, cmid, member id), stake, prediction, revision and receipt ids and
  the pseudonym next to any of them (the claimant's *pseudonym* itself is public by design in a dispute: D63);
* the voter P's identity, vote salt and ``VOTE`` receipt id (a vote is secret and its voter is never named);
* tasks and notifications: every row written for **other** users, the community log, the outbox, audit details and the closure
  record.

Refusals of the write routes (castDisputeVote, openDispute, decideDispute, proposeResolution, cancelMarket, the staff removals
and the reveal) are scanned the same way for every role that can never succeed at them in that state. Timing is **report
only** (no claim that timing channels are eliminated)."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

import pytest

from tests.markets.world import YAP, Member, World
from tests.privacy import leak
from tests.privacy import scenario as s
from tests.support import leak_crawler as lc

pytestmark = pytest.mark.db

NOTE = [{"kind": "NOTE", "text": "The result was announced."}]
CLAIM = {"ground": "WRONG_OUTCOME", "reason": "The official source says otherwise.", "evidence": NOTE}
STATES = (
    "proposed",
    "disputed",
    "voting",
    "settled-by-vote",
    "settled-by-decision",
    "admin-cancelled",
    "removed",
    "closed",
)


# --- the scenario ---------------------------------------------------------------------------------------------------------


def staked_market(w: World, c: s.Cast) -> UUID:
    """A names-hidden market with a named reviewer: X YES (distinctive stake), Z NO, V YES, Y a zero-stake forecast."""
    mid, _ = s.names_hidden_market(w, c.creator, c.cid, resolver=c.resolver, reviewer=c.reviewer, close_in=3600)
    assert s.predict(c.x, mid, "YES", s.STAKES["x"], probability=61, declare="YES").status_code == 201
    assert s.forecast(c.y, mid, 35).status_code == 201
    assert s.predict(c.z, mid, "NO", s.STAKES["z"], probability=30).status_code == 201
    assert s.predict(c.v, mid, "YES", s.STAKES["v"]).status_code == 201
    return mid


def close_and_propose(w: World, c: s.Cast, mid: UUID) -> None:
    w.advance_clock(3600 + 60)
    w.run_worker()
    assert w.scalar("SELECT status FROM market WHERE id = %s", mid) == "CLOSED"
    r = c.resolver.post(f"/api/v1/markets/{mid}/resolution", {"outcome": "NO", "evidence": NOTE})
    assert r.status_code == 201, r.text


def drive(w: World, c: s.Cast, mid: UUID, state: str) -> dict[str, Any]:  # noqa: PLR0911 - one return per state
    """The state through the real operations; returns facts for the markers (the voter P and the vote salts)."""
    facts: dict[str, Any] = {"voter": c.plain}
    if state == "admin-cancelled":
        r = c.creator.post(f"/api/v1/markets/{mid}/cancellation", {"reason": "The question is unresolvable."})
        assert r.status_code == 200, r.text
        return facts
    if state == "removed":
        staff = leak.staff_member(w, "MODERATOR")
        r = staff.post(f"/api/v1/staff/markets/{mid}/removal", {"reason": "It breaks the house rules."})
        assert r.status_code == 200, r.text
        return facts
    if state == "closed":
        close_and_propose(w, c, mid)
        assert c.x.post(f"/api/v1/markets/{mid}/disputes", CLAIM).status_code == 201
        leak_staff = leak.staff_member(w, "OPERATOR")
        r = leak_staff.post(f"/api/v1/staff/communities/{c.cid}/closure", {"reason": "Prohibited content."})
        assert r.status_code == 200, r.text
        for _ in range(3):
            w.run_worker()
        assert w.scalar("SELECT status FROM market WHERE id = %s", mid) == "SETTLED"
        return facts
    close_and_propose(w, c, mid)
    if state == "proposed":
        return facts
    assert c.x.post(f"/api/v1/markets/{mid}/disputes", CLAIM).status_code == 201
    assert w.scalar("SELECT status FROM dispute WHERE market_id = %s", mid) == "OPEN"  # the reviewer step
    if state == "disputed":
        return facts
    if state == "settled-by-decision":
        r = c.reviewer.post(f"/api/v1/markets/{mid}/dispute/decision", {"decision": "CHANGE", "outcome": "YES",
                                                                        "reason": "The source confirms YES."})  # fmt: skip
        assert r.status_code == 200, r.text
        return facts
    deadline = w.scalar("SELECT decider_deadline FROM dispute WHERE market_id = %s", mid)
    w.advance_clock((deadline - w.now()).total_seconds() + 5)  # M14a: the reviewer was silent, the vote opens
    w.run_worker()
    assert w.scalar("SELECT status FROM dispute WHERE market_id = %s", mid) == "VOTING"
    assert c.plain.post(f"/api/v1/markets/{mid}/dispute/votes", {"vote": "NO"}).status_code == 201
    assert c.admin.post(f"/api/v1/markets/{mid}/dispute/votes", {"vote": "YES"}).status_code == 201
    if state == "voting":
        return facts
    end = w.scalar("SELECT vote_ends_at FROM dispute WHERE market_id = %s", mid)
    w.advance_clock((end - w.now()).total_seconds() + 5)
    w.run_worker()
    assert w.scalar("SELECT status FROM market WHERE id = %s", mid) == "SETTLED"
    return facts


def voter_markers(w: World, c: s.Cast, mid: UUID) -> lc.Markers:
    """The voter P's identity (scoped) and the secrets of their vote and receipts (global)."""
    p = c.plain
    email, name = w.rows("SELECT email, display_name FROM app_user WHERE id = %s", p.user_id)[0]
    m = lc.Markers.member(user_id=p.user_id, email=email, display_name=name, cmid=w.cmid(c.cid, p),
                          member_id=w.member_id(c.cid, p))  # fmt: skip
    for (salt,) in w.rows(
        "SELECT v.salt FROM dispute_vote v JOIN dispute d ON d.id = v.dispute_id WHERE d.market_id = %s AND v.user_id = %s",
        mid, p.user_id,
    ):  # fmt: skip
        m.add("VOTE_SALT", bytes(salt).hex(), lc.Scope.GLOBAL)
    for (rid,) in w.rows("SELECT id FROM receipt WHERE user_id = %s AND receipt_type = 'VOTE'", p.user_id):
        m.add("VOTE_RECEIPT", str(rid), lc.Scope.GLOBAL)
    return m


def claimant_markers(w: World, c: s.Cast, mid: UUID) -> tuple[lc.Markers, lc.Markers]:
    """X's markers for member viewers and for staff. X's pseudonym (and pmid) is public by design in a dispute (D63); the
    pseudonym next to any identity marker is still a finding (the crawler's mapping check)."""
    t = leak.target(w, c, mid)
    keep = [m for m in t.identity.markers if m.kind != "PMID"]
    ident = lc.Markers(markers=keep, pseudonym=t.label)
    staff = lc.Markers(markers=[m for m in t.staff.markers if m.kind != "PMID"], pseudonym=t.label)
    return ident, staff


def real_params(w: World, c: s.Cast, mid: UUID) -> dict[str, str]:
    prm = leak.params(c, mid, w)
    evidence = w.scalar(
        "SELECT e.id FROM evidence_item e JOIN resolution r ON r.id = e.resolution_id WHERE r.market_id = %s LIMIT 1",
        mid,
    )
    if evidence is not None:
        prm["evidence_id"] = str(evidence)
    return prm


def other_channels(
    w: World, c: s.Cast, markers: dict[str, lc.Markers], target_users: set[UUID]
) -> list[tuple[str, lc.Finding]]:
    """Notifications written for other users, the community log, the outbox, audit details and the closure record."""
    out: list[tuple[str, lc.Finding]] = []
    for who, mk in markers.items():
        for uid, payload in w.rows("SELECT user_id, payload::text FROM notification"):
            if uid in target_users:
                continue  # a member's own notification may name what they did
            out += [
                (f"{who}: notification", f) for f in lc.scan_text(payload, mk, protected=True, where="notification")
            ]
        for (payload,) in w.rows("SELECT payload::text FROM outbox_message"):
            out += [(f"{who}: outbox", f) for f in lc.scan_text(payload, mk, protected=True, where="outbox")]
        for action, details in w.rows("SELECT action, details::text FROM audit_event"):
            out += [(f"{who}: audit", f) for f in lc.scan_text(details, mk, protected=True, where=f"audit {action}")]
        for etype, payload in w.rows(
            "SELECT entry_type, convert_from(payload, 'UTF8') FROM log_entry WHERE community_id = %s", c.cid
        ):
            if etype in ("MEMBER_JOINED", "MEMBER_LEFT", "COMMUNITY_CREATED"):
                continue  # public membership events name the member by design
            out += [(f"{who}: log", f) for f in lc.scan_text(payload, mk, protected=True, where=f"log {etype}")]
    return out


@pytest.mark.parametrize("state", STATES)
def test_t_prv_m18_no_identity_vote_or_hidden_fact_reaches_anyone_else(world: World, state: str) -> None:
    w = world
    c = s.cast(w)
    s.leave(c)
    mid = staked_market(w, c)
    facts = drive(w, c, mid, state)
    x_ident, x_staff = claimant_markers(w, c, mid)
    p_marks = voter_markers(w, c, mid)
    prm = real_params(w, c, mid)
    findings: list[tuple[str, lc.Finding]] = []
    visited = 0
    for viewer in leak.viewers(c):
        for who, ident, staff in (("X", x_ident, x_staff), ("P", p_marks, p_marks)):
            if (who == "P" and viewer.member is facts["voter"]) or (viewer.member is c.x and who == "X"):
                continue
            report = leak.crawl(w, viewer.member, prm, staff if viewer.staff else ident)
            assert report.skipped == [], report.skipped
            visited += len(report.visited)
            findings += [(f"{viewer.role} / {who}", f) for f in report.findings]
    findings += other_channels(w, c, {"X": x_ident, "P": p_marks}, {c.x.user_id, c.plain.user_id})
    assert visited >= 20 * 40
    assert findings == [], leak.describe(findings)
    # the suite is not vacuous: X sees their own position; P sees their own vote receipt when they voted
    own = c.x.get(f"/api/v1/markets/{mid}").json()["data"]
    if state != "removed":
        assert own["my_position"]["total_stake"] == str(s.STAKES["x"])
    if state in ("voting", "settled-by-vote"):
        mine = c.plain.get("/api/v1/users/me/receipts").json()["data"]
        assert len(mine) >= 1  # the receipt list is the voter's own and holds the VOTE receipt
        assert (
            w.scalar("SELECT count(*) FROM receipt WHERE user_id = %s AND receipt_type = 'VOTE'", c.plain.user_id) == 1
        )


def test_the_suite_is_not_vacuous_it_finds_the_claimants_own_data_in_their_own_views(world: World) -> None:
    w = world
    c = s.cast(w)
    mid = staked_market(w, c)
    close_and_propose(w, c, mid)
    assert c.x.post(f"/api/v1/markets/{mid}/disputes", CLAIM).status_code == 201
    x_ident, _ = claimant_markers(w, c, mid)
    report = leak.crawl(w, c.x, real_params(w, c, mid), x_ident)  # X reads their own data: the markers must be found
    kinds = {f.kind for f in report.findings}
    assert {"STAKE", "USER_ID"} & kinds, kinds


# --- removed content ----------------------------------------------------------------------------------------------------------

QUESTION = "Will the removed zebra cross the road?"
CLAIM_TEXT = "removed-claim-zeppelin lands on Mars"


def open_world(w: World) -> tuple[s.Cast, UUID, UUID, UUID, UUID]:
    """An open market R with stakes, a comment and a settled-by-silence twin K; an accepted challenge CH and a control CK."""
    from tests.challenges.test_f_challenges import accept, challenge_body  # noqa: PLC0415

    c = s.cast(w)
    r_id = s.open_market(w, c.creator, c.cid, question=QUESTION, resolver=c.resolver, close_in=4 * 3600)
    k_id = s.open_market(
        w, c.creator, c.cid, question="Will the kept giraffe walk?", resolver=c.resolver, close_in=4 * 3600
    )
    for mid in (r_id, k_id):
        assert s.predict(c.x, mid, "YES", s.STAKES["x"]).status_code == 201
        assert s.predict(c.z, mid, "NO", s.STAKES["z"]).status_code == 201
    assert s.comment(c.v, r_id, "zebra-comment-marker").status_code == 201
    ids = []
    for claim in (CLAIM_TEXT, "kept-claim-giraffe"):
        body = challenge_body(w, c.cid, c.z, a=3 * YAP, c=3 * YAP)
        resp = c.x.post(f"/api/v1/communities/{c.cid}/challenges", {**body, "claim": claim})
        assert resp.status_code == 201, resp.text
        chid = resp.json()["data"]["challenge_id"]
        assert accept(c.z, chid, 3 * YAP, 3 * YAP).status_code == 200
        ids.append(UUID(chid))
    return c, r_id, k_id, ids[0], ids[1]


def surfaces(c: s.Cast, who: Member) -> dict[str, str]:
    """Every ordinary list, feed, view and own list a member can read, as text, keyed by surface."""
    base = f"/api/v1/communities/{c.cid}"
    paths = {
        "markets": f"{base}/markets", "markets-open": f"{base}/markets?view=OPEN", "markets-mine": f"{base}/markets?view=MINE",
        "markets-resolved": f"{base}/markets?view=RESOLVED", "challenges": f"{base}/challenges",
        "challenges-ended": f"{base}/challenges?view=ENDED", "challenges-mine": f"{base}/challenges?view=MINE",
        "activity": f"{base}/activity", "my-predictions": "/api/v1/users/me/predictions",
        "my-challenges": "/api/v1/users/me/challenges?state=ALL", "tasks": "/api/v1/users/me/tasks",
        "notifications": "/api/v1/users/me/notifications", "leaderboard": f"{base}/leaderboards/results",
        "forecasting": f"{base}/leaderboards/forecasting",
    }  # fmt: skip
    return {k: who.get(p).text for k, p in paths.items()}


def test_removed_content_is_excluded_from_every_ordinary_surface_for_every_role(world: World) -> None:
    w = world
    c, r_id, k_id, ch_r, ch_k = open_world(w)
    before = {m.name: surfaces(c, m) for m in (c.creator, c.admin, c.x, c.z, c.v, c.plain)}
    assert all(QUESTION in t["markets"] for t in before.values())  # the control: it is listed before the removal
    staff = leak.staff_member(w, "MODERATOR")
    assert staff.post(f"/api/v1/staff/markets/{r_id}/removal", {"reason": "Breaks the house rules."}).status_code == 200
    assert (
        staff.post(f"/api/v1/staff/challenges/{ch_r}/removal", {"reason": "Breaks the house rules."}).status_code == 200
    )
    removed_text = (QUESTION, CLAIM_TEXT, "zebra-comment-marker")
    for who in (c.creator, c.admin, c.resolver, c.x, c.z, c.v, c.plain, c.y, c.subject):
        for name, text in surfaces(c, who).items():
            for marker in removed_text:
                assert marker not in text, (who.name, name, marker)  # the content of removed items appears nowhere
        listing = who.get(f"/api/v1/communities/{c.cid}/markets").json()["data"]
        assert "Will the kept giraffe walk?" in json.dumps(listing)  # the control is untouched
        removed = [m for m in listing if m["market_id"] == str(r_id)]
        assert all("question" not in m or m["question"] != QUESTION for m in removed)  # at most the removal notice
        feed = who.get(f"/api/v1/communities/{c.cid}/activity").json()["data"]
        # the accepted masking (integration §14): the log-derived items stay without a title, the comments leave the feed.
        # Whether the items themselves (a PREDICTED on a removed market names its actor and side in an Open market)
        # should leave the feed too is an open point reported to the coordinator, not asserted here.
        assert all("title" not in i for i in feed if i["ref"]["id"] == str(r_id))
        assert not [i for i in feed if i["kind"] == "COMMENTED" and i["ref"]["id"] == "zebra-comment-marker"]
        assert "zebra-comment-marker" not in json.dumps(feed)
    # the item reads are the removal notice, not the content
    for who in (c.x, c.plain):
        for path in (f"/api/v1/markets/{r_id}", f"/api/v1/challenges/{ch_r}", f"/api/v1/markets/{r_id}/comments"):
            r = who.get(path)
            assert r.status_code in (200, 404, 410), (path, r.status_code)
            for marker in removed_text:
                assert marker not in r.text, (path, marker)
    # no task and no notification about a removed item (the author is told by the CONTENT_REMOVED notice, category only)
    for who in (c.creator, c.x, c.z, c.v, c.plain, c.resolver):
        for path in ("/api/v1/users/me/tasks", "/api/v1/users/me/notifications"):
            text = who.get(path).text
            assert (
                str(r_id) not in text.replace(f'"id":"{r_id}","type":"CONTENT_REMOVED"', "")
                or "CONTENT_REMOVED" in text
            )
    assert [n["kind"] for n in w_notes(w, c.creator, r_id)] in ([], ["CONTENT_REMOVED"])
    # the authorized audit view still shows both removals, with the staff actor, never a participant identity
    audit = leak.staff_member(w, "OPERATOR").get("/api/v1/staff/audit-events").json()["data"]
    actions = {(a["action"], a["target"]["id"]) for a in audit if a.get("target")}
    assert ("STAFF_MARKET_REMOVED", str(r_id)) in actions and ("STAFF_CHALLENGE_REMOVED", str(ch_r)) in actions
    # members keep their private financial receipts and settlement proofs: the refund of their stakes and the void
    for who in (c.x, c.z):
        mine = who.get("/api/v1/users/me/receipts", market_id=str(r_id)).json()["data"]
        assert mine, (who.name, "the receipts of a removed market stay readable")
        assert w.scalar("SELECT count(*) FROM receipt WHERE user_id = %s AND source_id IN (SELECT id FROM prediction WHERE market_id = %s)", who.user_id, r_id) >= 1  # fmt: skip
    # independent figures: only the kept market K (stake) and the kept challenge CK (3 YAP locked) still hold YAP
    assert w.balance(c.x) == 500 * YAP - s.STAKES["x"] - 3 * YAP
    assert w.balance(c.z) == 500 * YAP - s.STAKES["z"] - 3 * YAP
    assert w.scalar("SELECT count(*) FROM settlement WHERE market_id = %s", r_id) == 1  # the void stays on the ledger
    assert w.scalar("SELECT count(*) FROM settlement WHERE challenge_id = %s", ch_r) == 1
    del k_id, ch_k


def w_notes(w: World, user: Member, item: UUID) -> list[dict[str, Any]]:
    out = []
    for kind, payload in w.rows("SELECT kind, payload::text FROM notification WHERE user_id = %s", user.user_id):
        if str(item) in payload:
            out.append({"kind": kind})
    return out


# --- identity reveal: nowhere persisted but the account ---------------------------------------------------------------------


def text_columns(w: World) -> list[tuple[str, str, str]]:
    return [
        (str(t), str(col), str(dt))
        for t, col, dt in w.rows(
            """SELECT table_name, column_name, data_type FROM information_schema.columns
                WHERE table_schema = 'yapbet' AND data_type IN ('text', 'character varying', 'USER-DEFINED', 'json', 'jsonb', 'bytea')
                  AND table_name IN (SELECT table_name FROM information_schema.tables
                                      WHERE table_schema = 'yapbet' AND table_type = 'BASE TABLE')"""
        )
    ]


def occurrences(w: World, needle: str) -> dict[str, int]:
    """Where a string occurs in any text, jsonb or bytea column of any table of the schema (table -> rows)."""
    found: dict[str, int] = {}
    for table, col, dt in text_columns(w):
        expr = f"encode(\"{col}\", 'escape')" if dt == "bytea" else f'"{col}"::text'
        try:
            n = w.scalar(f'SELECT count(*) FROM yapbet."{table}" WHERE {expr} LIKE %s', f"%{needle}%")
        except Exception:  # noqa: S112 - a column type without a text cast cannot hold a free-form identity
            continue
        if n:
            found[f"{table}.{col}"] = found.get(f"{table}.{col}", 0) + int(n)
    return found


def test_a_revealed_identity_is_persisted_nowhere_but_the_account_not_even_in_idempotency_records(world: World) -> None:
    """D116: the response of ``staffRevealIdentity`` is the one place the identity leaves the account. After the reveal (a
    fresh key, a replay and a repeated reveal with a new key) the display name and the e-mail address occur in no column of
    any table except the member's own account row — idempotency records, audit, log, notifications and outbox included."""
    from tests.markets.a_support import Staff  # noqa: PLC0415
    from tests.moderation.test_reveal import Scene  # noqa: PLC0415

    w = world
    scene = Scene(w)
    name, email = scene.identity(scene.c.bob)
    before = {n: occurrences(w, n) for n in (name, email)}
    assert set(before[name]) == {"app_user.display_name"} and set(before[email]) == {
        "app_user.email"
    }  # the account only
    from uuid import uuid4  # noqa: PLC0415

    key = uuid4()
    assert scene.reveal(key=key).status_code == 201
    replay = scene.reveal(key=key)
    assert replay.status_code == 201 and name not in replay.text and email not in replay.text  # a reference only
    assert scene.reveal(staff=Staff(w), key=uuid4()).status_code in (201, 429)  # a new key is a new audited event
    for needle in (name, email):
        assert set(occurrences(w, needle)) == set(before[needle]), (needle, occurrences(w, needle))
    assert w.scalar("SELECT count(*) FROM idempotency_record WHERE response_body::text LIKE %s", f"%{email}%") == 0


def test_the_closure_record_and_the_progress_name_no_member_and_no_line(world: World) -> None:
    """The staff closure's response, ``getCommunityClosure``, the ``MODERATION_ACTION`` entry and its audit event carry counts and
    a kind of closer only: no member identity, no pseudonym, no stake, no market or challenge line (D117)."""
    w = world
    c = s.cast(w)
    mid = staked_market(w, c)
    close_and_propose(w, c, mid)
    assert c.x.post(f"/api/v1/markets/{mid}/disputes", CLAIM).status_code == 201
    op = leak.staff_member(w, "OPERATOR")
    resp = op.post(f"/api/v1/staff/communities/{c.cid}/closure", {"reason": "Prohibited content."})
    assert resp.status_code == 200, resp.text
    again = op.get(f"/api/v1/staff/communities/{c.cid}/closure")
    texts = [resp.text, again.text]
    entry = w.rows("SELECT convert_from(payload, 'UTF8') FROM log_entry WHERE community_id = %s AND entry_type = 'MODERATION_ACTION'", c.cid)  # fmt: skip
    texts += [str(r[0]) for r in entry]
    texts += [str(r[0]) for r in w.rows("SELECT details::text FROM audit_event WHERE action LIKE 'STAFF_COMMUNITY%%' OR community_id = %s", c.cid)]  # fmt: skip
    x_ident, _ = claimant_markers(w, c, mid)
    for member in c.members():
        email, name = w.rows("SELECT email, display_name FROM app_user WHERE id = %s", member.user_id)[0]
        for marker in (email, name, w.cmid(c.cid, member), str(member.user_id)):
            for text in texts:
                assert marker not in text, (member, marker)
    for text in texts:
        assert not lc.scan_text(text, x_ident, protected=True, where="closure")
    progress = again.json()["data"]["progress"]
    assert set(progress) == {"pending_markets", "pending_challenges", "voided_markets", "voided_challenges",
                             "escrows_holding", "waiting_for_freeze", "financially_complete"}  # fmt: skip


# --- notifications: duplicates, concurrent writers, privacy ---------------------------------------------------------------------


def snapshot_notifications(w: World) -> list[tuple[Any, ...]]:
    return w.rows("SELECT user_id, kind, dedupe_key, payload::text FROM notification ORDER BY dedupe_key, user_id")


def test_notifications_survive_duplicate_events_and_concurrent_writers_unchanged_and_private(world: World) -> None:
    """After a names-hidden market has run its whole life (proposal, dispute, vote, tally) every notification exists once per
    (kind, item, recipient). Four workers, the reminder writer and every member's reads run at once, twice: nothing is added,
    nothing changes, no key repeats, and no payload names the claimant, the voter, a stake or a vote."""
    import threading  # noqa: PLC0415

    from yapbet.notifications import inbox  # noqa: PLC0415

    w = world
    c = s.cast(w)
    mid = staked_market(w, c)
    drive(w, c, mid, "settled-by-vote")
    before = snapshot_notifications(w)
    keys = [r[2] for r in before]
    assert len(keys) == len(set(keys)) and len(keys) > 10
    errors: list[BaseException] = []

    def guarded(fn: Any) -> Any:
        def run() -> None:
            try:
                fn()
            except BaseException as exc:
                errors.append(exc)

        return run

    def reminders() -> None:
        with w.tx() as tx:
            inbox.write_due_reminders(tx)

    for _round in range(2):
        gate = threading.Barrier(4 + 1 + len(c.members()))
        jobs = [lambda g=gate: (g.wait(), w.run_worker())] * 4 + [lambda g=gate: (g.wait(), reminders())]
        jobs += [lambda g=gate, m=m: (g.wait(), m.get("/api/v1/users/me/notifications")) for m in c.members()]
        threads = [threading.Thread(target=guarded(j)) for j in jobs]
        [t.start() for t in threads]
        [t.join(30) for t in threads]
        assert not errors, errors
        assert snapshot_notifications(w) == before  # duplicates and concurrent writers changed nothing
    x_ident, _ = claimant_markers(w, c, mid)
    p_marks = voter_markers(w, c, mid)
    for uid, kind, key, payload in before:
        for mk, target in ((x_ident, c.x.user_id), (p_marks, c.plain.user_id)):
            if uid == target:
                continue  # a member's own notification may name their own result
            assert not lc.scan_text(payload, mk, protected=True, where=f"notification {kind}"), (kind, key)
        own = {c.x.user_id: s.STAKES["x"], c.z.user_id: s.STAKES["z"], c.v.user_id: s.STAKES["v"]}
        for owner, stake in own.items():  # a participant's own result may name their own amount, nobody else's
            assert owner == uid or str(stake) not in payload, (kind, key)
        assert "salt" not in payload.lower()
        if kind in ("VOTE_OPENED", "DISPUTE_OPENED", "MARKET_SETTLED"):
            assert uid != c.outsider.user_id  # recipients are active members only
    # the recipients of the position-independent kinds are exactly the active members, whoever predicted or voted
    members = {m.user_id for m in [*c.members(), c.leaver]}  # the leaver has not left in this scenario
    for kind in ("RESOLUTION_PROPOSED", "DISPUTE_OPENED", "MARKET_SETTLED"):
        got = {r[0] for r in before if r[1] == kind}
        assert got == members, (kind, len(got), len(members))


def test_timing_of_the_vote_refusal_is_reported_only(world: World, record_property: Any) -> None:
    """Report only: the refusal of ``castDisputeVote`` for a participant and for a plain non-member. The suite claims **no**
    timing independence (privacy requirements: timing channels are not eliminated); the figures go to the report."""
    import statistics  # noqa: PLC0415
    import time  # noqa: PLC0415

    w = world
    c = s.cast(w)
    mid = staked_market(w, c)
    drive(w, c, mid, "voting")

    def sample(who: Member) -> float:
        t0 = time.perf_counter()
        for _ in range(5):
            who.post(f"/api/v1/markets/{mid}/dispute/votes", {"vote": "YES"})
        return (time.perf_counter() - t0) / 5

    participant, outsider = (
        statistics.median(sample(c.x) for _ in range(3)),
        statistics.median(sample(c.outsider) for _ in range(3)),
    )
    record_property("vote_refusal_participant_ms", round(participant * 1000, 2))
    record_property("vote_refusal_outsider_ms", round(outsider * 1000, 2))
    assert participant > 0 and outsider > 0  # nothing asserted about their difference (a residual, not eliminated)


# --- the write routes: what a refusal says -------------------------------------------------------------------------------------


def test_refusals_of_every_m18_write_route_name_nobody_for_every_role_that_cannot_succeed(world: World) -> None:
    """castDisputeVote, openDispute (join), decideDispute, proposeResolution, cancelMarket, reportContent, the staff removals,
    staffRevealIdentity, staffCloseCommunity and the challenge nomination and arbiter refusal, called as every role that can
    never succeed at them in the state: status, headers and body are scanned for the claimant's and the voter's identity,
    stakes, ids and the pseudonym mapping. A refusal states the caller's own reason only (PRV-E2)."""
    from uuid import uuid4  # noqa: PLC0415

    from tests.challenges.b8_support import build_disputed_arbiter  # noqa: PLC0415
    from tests.challenges.support import pair  # noqa: PLC0415

    w = world
    c = s.cast(w)
    s.leave(c)
    mid = staked_market(w, c)
    drive(w, c, mid, "voting")  # names-hidden, X disputed, two votes cast, the reviewer was silent
    x_ident, x_staff = claimant_markers(w, c, mid)
    p_marks = voter_markers(w, c, mid)
    ghost = {"id": str(uuid4())}
    electorate = {m.user_id for m in (c.creator, c.admin, c.reviewer, c.subject, c.plain)}  # may vote: not probed
    participants = {c.z.user_id, c.v.user_id}  # may join the dispute: not probed with a join
    calls: list[tuple[str, str, dict[str, Any], set[UUID]]] = [
        ("vote", f"/api/v1/markets/{mid}/dispute/votes", {"vote": "YES"}, electorate),
        ("join", f"/api/v1/markets/{mid}/disputes", CLAIM, participants),
        ("decide", f"/api/v1/markets/{mid}/dispute/decision", {"decision": "INVALID", "reason": "Unclear."}, set()),
        ("propose", f"/api/v1/markets/{mid}/resolution", {"outcome": "YES", "evidence": NOTE}, set()),
        ("cancel", f"/api/v1/markets/{mid}/cancellation", {"reason": "The question is unresolvable."}, set()),
        ("reveal", "/api/v1/staff/identity-reveals", {"report_id": ghost["id"], "ground": "G2", "market_id": str(mid),
                                                       "pseudonym": 1, "justification": "x" * 30}, set()),
        ("removal", f"/api/v1/staff/markets/{mid}/removal", {"reason": "It breaks the house rules."}, set()),
        ("closure", f"/api/v1/staff/communities/{c.cid}/closure", {"reason": "Prohibited content."}, set()),
    ]  # fmt: skip
    p = pair(w)
    chid = build_disputed_arbiter(w, p)
    ch_calls = [
        (f"/api/v1/challenges/{chid}/decider-nomination", {"nominee_member_id": w.member_id(p.cid, p.owner)}),
        (f"/api/v1/challenges/{chid}/arbitration-refusal", {}),
        (f"/api/v1/challenges/{chid}/decision", {"decision": "INVALID", "reason": "Unclear and incomplete."}),
    ]
    findings: list[tuple[str, lc.Finding]] = []
    sent = 0
    staff_roles = [leak.staff_member(w, "MODERATOR")]  # an operator would succeed at closure and reveal: not probed
    viewers = [v for v in leak.viewers(c) if not v.staff] + [leak.Viewer("staff MODERATOR", staff_roles[0], staff=True)]
    for v in viewers:
        marks = x_staff if v.staff else x_ident
        for name, path, body, skip in calls:
            if v.member.user_id in skip or (v.staff and name == "removal"):
                continue
            r = v.member.post(path, body)
            sent += 1
            assert r.status_code < 500 and r.status_code != 503, (v.role, name, r.status_code, r.text)
            text = r.text + "\n".join(f"{k}: {x}" for k, x in r.headers.items())
            for mk in (marks, p_marks):
                findings += [(f"{v.role}: {name}", f) for f in lc.scan_text(text, mk, protected=True, where=name)]
        for path, body in ch_calls:
            r = v.member.post(path, body)
            sent += 1
            assert r.status_code < 500 and r.status_code != 503, (v.role, path, r.status_code, r.text)
            findings += [(f"{v.role}: {path}", f) for f in lc.scan_text(r.text, x_ident, protected=True, where=path)]
    assert sent >= 10 * 8
    assert findings == [], leak.describe(findings)
    # nothing the probes did changed the market: still in its vote, two votes, no settlement
    assert w.scalar("SELECT status FROM market WHERE id = %s", mid) == "DISPUTED"
    assert w.scalar("SELECT count(*) FROM dispute_vote WHERE dispute_id = (SELECT id FROM dispute WHERE market_id = %s)", mid) == 2  # fmt: skip
    assert w.scalar("SELECT count(*) FROM settlement WHERE market_id = %s", mid) == 0
