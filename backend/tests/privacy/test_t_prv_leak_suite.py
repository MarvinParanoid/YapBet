"""The T-PRV leak suite of M1.6 (stream C; owner-mandated, M1.6 integration contracts §5.5, §7.1 item 1, §8, §10;
privacy §2, §11; D63, D70, D72, D76, D79).

In a names-hidden market of a 12-person cast, the target member X predicts (a distinctive stake), revises the forecast,
declares an outcome influence (D76) and comments; others stake and give zero-stake forecasts. Every mounted ``GET``
route — enumerated from the app, so A's and B's routes join as they land — is driven as every other role (owner and
creator, admin, resolver, reviewer, a zero-stake forecaster, another staker, a plain member, the subject of another
market, a non-member, a former member, operator and moderator staff) in every lifecycle state the code supports
(open before and after a published batch, closed, settled, refunded, creator-cancelled), and every response — status,
headers, body, ``4xx`` bodies and the decoded pagination cursors — is scanned for X's user id, e-mail, display name,
cmid, member id, pmid, pseudonym-to-identity mapping, prediction/revision/receipt ids, X's stake and X's payout, and for
participant declaration fields. Indirect channels: application log records, outbox rows, audit events and the community
log (DB), differential crawls (an action of X changes nothing any other member sees before the next batch; a batch
changes only the aggregates), twin markets (with and without X's participation: identical responses and error bodies,
T-PRV-07), held/rejected submissions (D79) and markets awaiting consent. Cases that need a stream A/B feature that is not
mounted yet are ``xfail`` with the reason "pending stream A/B" (never skipped silently)."""

from __future__ import annotations

import json
import logging
import re
import statistics
import time
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

from tests.markets.world import YAP, Member, World
from tests.privacy import leak
from tests.privacy import scenario as s
from tests.support import leak_crawler as lc
from tests.test_m13_foundation import _openapi_operations
from tests.test_m16_foundation import M16_OPERATIONS
from yapbet.identity.sessions import MEMBER_RECENT_AUTH

pytestmark = pytest.mark.db

STATES = ("open", "open-after-batch", "closed", "settled", "refunded", "cancelled")


# --- route coverage ------------------------------------------------------------------------------------------------


def test_every_mounted_get_route_is_classified(world: World) -> None:
    """A mounted GET route the suite does not classify fails here (so no new feed escapes the crawl)."""
    mounted = lc.get_routes(world.app)
    assert sorted(set(mounted) - set(leak.ROUTES)) == []


def _m16_get_operations() -> list[tuple[str, str]]:
    ops = _openapi_operations()
    return sorted((op, path) for op, (method, path) in ops.items() if method == "GET" and op in M16_OPERATIONS)


@pytest.mark.parametrize(("operation", "path"), _m16_get_operations())
def test_every_get_operation_of_m16_is_mounted_and_crawled(world: World, operation: str, path: str) -> None:
    owner = M16_OPERATIONS[operation]
    assert path in leak.ROUTES, f"{operation} is not classified"
    assert path in lc.get_routes(world.app), f"{operation} ({owner}) is not mounted"


# --- the scenario --------------------------------------------------------------------------------------------------


@pytest.fixture
def logs(caplog: pytest.LogCaptureFixture) -> Iterator[pytest.LogCaptureFixture]:
    caplog.set_level(logging.DEBUG)
    yield caplog


def _hidden_activity(w: World, c: s.Cast, mid: UUID) -> None:
    """X: stake, probability, a declaration, a revision, a comment; Y: zero-stake forecast; Z, V: stakes."""
    assert s.predict(c.x, mid, "YES", s.STAKES["x"], probability=61, declare="YES").status_code == 201
    assert s.forecast(c.x, mid, 64, declare=None).status_code == 201
    assert s.forecast(c.y, mid, 35).status_code == 201
    assert s.predict(c.z, mid, "NO", s.STAKES["z"], probability=30).status_code == 201
    assert s.predict(c.v, mid, "YES", s.STAKES["v"]).status_code == 201
    assert s.comment(c.x, mid, "x thinks this will happen").status_code == 201


def _drive(w: World, c: s.Cast, mid: UUID, state: str) -> None:
    if state == "open":
        return
    if state == "cancelled":
        resp = c.creator.post(f"/api/v1/markets/{mid}/cancellation", {"reason": "Asked the wrong question."})
        assert resp.status_code == 200, resp.text
        return
    s.to_next_boundary(w)
    s.run_aggregates(w)
    if state == "open-after-batch":
        return
    w.advance_clock(3 * 3600 + 60)
    w.run_worker()
    assert w.scalar("SELECT status FROM market WHERE id = %s", mid) == "CLOSED"
    if state == "closed":
        return
    resp = s.propose(c.resolver, mid, "YES" if state == "settled" else "INVALID")
    assert resp.status_code in (200, 201), resp.text
    w.advance_clock(2 * 86400)
    w.run_worker()
    assert w.scalar("SELECT status FROM market WHERE id = %s", mid) == "SETTLED"


def _db_channels(w: World, c: s.Cast, mid: UUID, t: leak.Target, since: dict[str, Any]) -> list[tuple[str, lc.Finding]]:
    """Outbox, audit and community log rows written since the market opened, scanned as protected text."""
    out: list[tuple[str, lc.Finding]] = []
    for (payload,) in w.rows("SELECT payload::text FROM outbox_message WHERE created_at >= %s", since["t"]):
        out += [("outbox", f) for f in lc.scan_text(payload, t.identity, protected=True, where="outbox")]
    for action, details in w.rows("SELECT action, details::text FROM audit_event WHERE seq > %s", since["audit"]):
        out += [("audit", f) for f in lc.scan_text(details, t.staff, protected=True, where=f"audit {action}")]
    for etype, payload in w.rows(
        "SELECT entry_type, convert_from(payload, 'UTF8') FROM log_entry WHERE community_id = %s AND idx > %s",
        c.cid, since["log"],
    ):  # fmt: skip
        out += [("log", f) for f in lc.scan_text(payload, t.identity, protected=True, where=f"log {etype}")]
    types = {r[0] for r in w.rows("SELECT entry_type FROM log_entry WHERE community_id = %s AND idx > %s",
                                  c.cid, since["log"])}  # fmt: skip
    allowed = {
        "MARKET_OPENED",
        "MARKET_CLOSED",
        "RESOLUTION_PROPOSED",
        "MARKET_SETTLED",
        "MEMBER_LEFT",
        "MEMBER_JOINED",
    }
    for extra in sorted(types - allowed):
        out.append(("log", lc.Finding("community log", 0, "LOG_ENTRY_TYPE", f"{extra} appended for the market")))
    return out


def _app_logs(logs: pytest.LogCaptureFixture, t: leak.Target) -> list[tuple[str, lc.Finding]]:
    out: list[tuple[str, lc.Finding]] = []
    for record in logs.records:
        if not record.name.startswith("yapbet"):
            continue  # the test client's own request lines (httpx) are not application output
        text = record.getMessage() + " " + json.dumps({k: str(v) for k, v in record.__dict__.items()}, default=str)
        out += [("app log", f) for f in lc.scan_text(text, t.identity, protected=True, where=f"log {record.name}")]
    return out


def _since(w: World, c: s.Cast) -> dict[str, Any]:
    return {
        "t": w.now(),
        "audit": int(w.scalar("SELECT coalesce(max(seq), 0) FROM audit_event")),
        "log": int(w.scalar("SELECT max(idx) FROM log_entry WHERE community_id = %s", c.cid)),
    }


@pytest.mark.parametrize("state", STATES)
def test_t_prv_01_no_identity_or_hidden_fact_of_x_reaches_anyone_else(
    world: World, logs: pytest.LogCaptureFixture, state: str
) -> None:
    """T-PRV-01 (every mounted GET, all statuses, every role, every state) + T-PRV-02 (log, outbox, audit, app logs)
    + D76 (no participant declaration field)."""
    c = s.cast(world)
    since = _since(world, c)
    mid, _ = s.names_hidden_market(world, c.creator, c.cid, resolver=c.resolver, reviewer=c.reviewer)
    s.leave(c)
    _hidden_activity(world, c, mid)
    _drive(world, c, mid, state)
    t = leak.target(world, c, mid)
    prm = leak.params(c, mid, world)
    findings: list[tuple[str, lc.Finding]] = []
    visited = 0
    for v in leak.viewers(c):
        report = leak.crawl(world, v.member, prm, t.staff if v.staff else t.identity)
        assert report.skipped == [], report.skipped  # every path parameter is supplied: nothing skipped silently
        visited += len(report.visited)
        findings += [(v.role, f) for f in report.findings]
    findings += _db_channels(world, c, mid, t, since)
    findings += _app_logs(logs, t)
    assert visited >= 11 * 40
    assert findings == [], leak.describe(findings)
    # X itself sees its own data (the suite would otherwise pass vacuously)
    own = c.x.get(f"/api/v1/markets/{mid}").json()["data"]
    assert own["my_position"]["total_stake"] == str(s.STAKES["x"])


# --- differential crawls (diff attacks) ------------------------------------------------------------------------------


def _snapshot(world: World, c: s.Cast, mid: UUID, t: leak.Target, who: list[leak.Viewer]) -> dict[str, Any]:
    prm = leak.params(c, mid, world)
    for i, name in enumerate(("receipt_id", "challenge_id", "evidence_id", "export_id", "report_id", "withdrawal_id")):
        prm[name] = str(UUID(int=i + 1))  # the same URLs in every snapshot
    out: dict[str, Any] = {}
    for v in who:
        snap: dict[str, tuple[int, Any]] = {}
        leak.crawl(world, v.member, prm, t.staff if v.staff else t.identity, snapshot=snap)
        out[v.role] = snap
    return out


def _diff(a: dict[str, Any], b: dict[str, Any], *, verbose: bool = False) -> list[str]:
    out = []
    for role, responses in a.items():
        for key in responses:
            if "/invitations/" in key and 429 in (responses[key][0], b[role].get(key, (0,))[0]):
                continue  # the public preview's per-IP limit (all test clients share one address), not a hidden fact
            if key.startswith("/api/v1/staff/audit-events?"):
                continue  # grows with the crawl's own audited staff reads (STAFF_VIEWED); hidden actions: see below
            if key.startswith("/api/v1/verification/keys?"):
                continue  # the key-set statement is signed at each request (issued_at, signature): public, no facts
            if responses[key] != b[role].get(key):
                out.append(f"[{role}] {key}" + (f" {responses[key]} != {b[role].get(key)}" if verbose else ""))
    return out


def test_hidden_actions_change_nothing_any_other_member_sees_until_the_next_batch(world: World) -> None:
    """PRV-T, PRV-A3, D76: X adds a stake, revises, corrects the declaration; Y revises a zero-stake forecast; Z
    stakes — every GET response of every other role is byte-identical (modulo request ids, server time and cursor
    issue time) before the next boundary; after it, only the aggregates (and quotes derived from them) change."""
    c = s.cast(world)
    mid, _ = s.names_hidden_market(world, c.creator, c.cid, resolver=c.resolver, reviewer=c.reviewer)
    _hidden_activity(world, c, mid)
    # Session responses carry clock-relative fields: ``last_seen_at``/``expires_at`` move on the first request that finds
    # the session idle for 5 minutes, ``step_up_until`` turns ``null`` 10 minutes after the login. A member session
    # whose thresholds fall inside the crawl would differ between two snapshots seconds apart (a few percent of runs,
    # depending on the wall-clock position of the next boundary and on load). Age the member sessions past both
    # thresholds first: the first request of the first snapshot then settles them, and the next threshold is five
    # minutes after it, far beyond any crawl (the clock only moves by this test). Staff sessions are created below.
    world.advance_clock((MEMBER_RECENT_AUTH + timedelta(seconds=1)).total_seconds())
    s.to_next_boundary(world, extra=5)
    s.run_aggregates(world)
    t = leak.target(world, c, mid)
    who = [v for v in leak.viewers(c) if v.member is not c.z and v.member is not c.y]
    before = _snapshot(world, c, mid, t, who)
    seq = int(world.scalar("SELECT coalesce(max(seq), 0) FROM audit_event"))
    outbox = int(world.scalar("SELECT count(*) FROM outbox_message"))
    assert s.predict(c.x, mid, "YES", 9 * YAP, declare="UNSURE").status_code == 201  # stake + declaration change
    assert s.forecast(c.x, mid, 80, declare=None).status_code == 201
    assert s.forecast(c.y, mid, 75, declare=None).status_code == 201
    assert s.predict(c.z, mid, "NO", 2 * YAP).status_code == 201
    assert world.rows("SELECT action FROM audit_event WHERE seq > %s", seq) == []  # no audit event per hidden action
    assert int(world.scalar("SELECT count(*) FROM outbox_message")) == outbox  # no notification or e-mail (PRV-N1)
    after = _snapshot(world, c, mid, t, who)
    assert _diff(before, after) == [], _diff(before, after, verbose=True)[:3]
    s.to_next_boundary(world, extra=5)
    s.run_aggregates(world)
    batch = _snapshot(world, c, mid, t, who)
    changed = [  # 30 minutes later: the market's and community's routes, member sessions (staff sessions idle out)
        k for k in _diff(after, batch) if (str(mid) in k or str(c.cid) in k) and not k.startswith("[staff")
    ]
    assert changed, "the next batch must publish the new figures"
    allowed = (f"/api/v1/markets/{mid}?", f"/api/v1/markets/{mid}/quote?", f"/api/v1/communities/{c.cid}/markets?")
    assert [k for k in changed if not k.split("] ", 1)[1].startswith(allowed)] == []
    for role in after:
        if role.startswith("staff"):
            continue
        for key in after[role]:
            old, new = after[role][key], batch[role][key]
            if old == new or not key.startswith(f"/api/v1/markets/{mid}?") or old[0] != 200:
                continue
            o, n = dict(old[1]["body"]["data"]), dict(new[1]["body"]["data"])
            o.pop("aggregates"), n.pop("aggregates")
            assert o == n, f"[{role}] more than the aggregates changed"


def test_t_prv_07_twin_markets_answer_identically_with_and_without_x(world: World) -> None:
    """T-PRV-07, PRV-E1, PE-1: two names-hidden markets that differ only in whether X participated (stake,
    revision, declaration). Every GET and a set of refused writes, as every other role, give the same status, code,
    body and headers (ids and times normalised)."""
    c = s.cast(world)
    m1, _ = s.names_hidden_market(world, c.creator, c.cid, resolver=c.resolver, reviewer=c.reviewer)
    m2, _ = s.names_hidden_market(world, c.creator, c.cid, resolver=c.resolver, reviewer=c.reviewer)
    assert s.predict(c.x, m1, "YES", s.STAKES["x"], probability=61, declare="YES").status_code == 201
    assert s.forecast(c.x, m1, 70, declare=None).status_code == 201
    s.to_next_boundary(world)
    s.run_aggregates(world)

    def probes(m: Member, mid: UUID) -> list[Any]:
        p = f"/api/v1/markets/{mid}"
        out = [m.get(p + sub) for sub in ("", "/predictions", "/settlement", "/dispute", "/comments",
                                          "/inclusion-proofs", "/my-influence-declaration")]  # fmt: skip
        out.append(m.get(p + "/quote", side="YES", stake="1000000"))
        out.append(s.predict(m, mid, "YES", 1))  # below the minimum stake
        out.append(m.post(p + "/disputes", {"ground": "OTHER", "reason": "r"}))
        out.append(m.post(p + "/resolution", {"outcome": "YES", "evidence": []}))
        out.append(m.post(p + f"/comments/{uuid4()}/hide", {"reason": "r"}))
        out.append(m.post(p + "/cancellation", {"reason": "r"}))
        return out

    def norm(resp: Any, mid: UUID) -> Any:
        text = resp.text.replace(str(mid), "<market>")
        text = _HASH.sub('"rules_hash": "<hash>"', text.replace('"rules_hash":', '"rules_hash": '))
        # M1.8: owners and admins now really void the twin they probe (M7), so the second twin's settlement entry sits
        # one position later in the log; the position of an entry is global bookkeeping, not a fact about X
        text = _LOG_INDEX.sub('"log_index": "<i>"', text)
        body = leak.normalise(text)
        body = json.loads(_TIMES.sub('"<t>"', json.dumps(body)))
        return resp.status_code, body

    for v in leak.viewers(c):
        if v.member is c.creator:
            continue  # the creator's cancel probe would succeed on one twin and change it (A's T-PRV-28 covers it)
        # an owner's or admin's cancel probe (M7) now succeeds on both twins with the same normalised answer
        a = [norm(r, m1) for r in probes(v.member, m1)]
        b = [norm(r, m2) for r in probes(v.member, m2)]
        diffs = [(i, x, y) for i, (x, y) in enumerate(zip(a, b, strict=True)) if x != y]
        assert diffs == [], f"[{v.role}] responses differ between the twins: {diffs[:2]}"


_LOG_INDEX = re.compile(r'"log_index": ?[0-9]+')
_TIMES = re.compile(r'"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.]+Z"')
_HASH = re.compile(r'"rules_hash": "[0-9a-f]{64}"')


# --- markets awaiting consent and held submissions (D69, D79) -----------------------------------------------------------


def test_pending_consent_market_reaches_nobody_but_creator_and_subject(world: World) -> None:
    c = s.cast(world)
    question = "Will X accept this marker-question-7d1f?"
    pending, _ = s.pending_consent_market(world, c.creator, c.x, c.cid, question=question)
    marker = lc.Markers().add("QUESTION", "marker-question-7d1f", lc.Scope.GLOBAL)
    marker.add("MARKET_ID", str(pending), lc.Scope.GLOBAL)
    prm = leak.params(c, pending, world)
    findings: list[tuple[str, lc.Finding]] = []
    for v in leak.viewers(c):
        if v.member is c.creator:
            continue  # the creator and the subject (X) see it by design
        report = leak.crawl(world, v.member, prm, marker)
        findings += [(v.role, f) for f in report.findings if not v.staff]
    assert findings == [], leak.describe(findings)
    assert question in c.x.get(f"/api/v1/markets/{pending}").text  # the subject sees it


@pytest.mark.parametrize("status", ["PENDING", "REJECTED", "EXPIRED"])
def test_d79_held_rejected_and_expired_submissions_appear_in_no_member_visible_output(
    world: World, status: str
) -> None:
    c = s.cast(world)
    staff = leak.staff_member(world, "OPERATOR")
    log_before = int(world.scalar("SELECT max(idx) FROM log_entry WHERE community_id = %s", c.cid))
    rid = s.held_submission(world, c.plain, c.cid, question=f"Held marker-d79-{status}?", status=status,
                            staff=staff.user_id)  # fmt: skip
    marker = lc.Markers().add("HELD_QUESTION", f"marker-d79-{status}", lc.Scope.GLOBAL)
    marker.add("REVIEW_REQUEST_ID", str(rid), lc.Scope.GLOBAL)
    findings: list[tuple[str, lc.Finding]] = []
    mid = s.open_market(world, c.creator, c.cid)
    for v in leak.viewers(c):
        if v.staff:
            continue  # the staff review queue shows held submissions by design (row 44)
        report = leak.crawl(world, v.member, leak.params(c, mid, world), marker)
        findings += [(v.role, f) for f in report.findings
                     if not (v.member is c.plain and "/users/me/review-requests" in f.route)]  # fmt: skip
    submitter = leak.crawl(world, c.plain, leak.params(c, mid, world), marker)
    findings += [("submitter", f) for f in submitter.findings if "/users/me/review-requests" not in f.route]
    assert findings == [], leak.describe(findings)
    types = [r[0] for r in world.rows("SELECT entry_type FROM log_entry WHERE community_id = %s AND idx > %s",
                                      c.cid, log_before)]  # fmt: skip
    assert types == ["MARKET_OPENED"]  # only the unrelated open market: nothing for the submission


# --- creation through the API (stream A) ---------------------------------------------------------------------------


def test_names_hidden_creation_through_the_api(world: World) -> None:
    c = s.cast(world)
    mid, seeded = s.names_hidden_market(world, c.creator, c.cid, resolver=c.resolver)
    assert not seeded  # createMarket accepts NAMES_HIDDEN (stream A, integrated)
    assert world.scalar("SELECT visibility FROM market WHERE id = %s", mid) == "NAMES_HIDDEN"


def test_d76_own_declaration_reaches_its_author_only(world: World) -> None:
    c = s.cast(world)
    mid, _ = s.names_hidden_market(world, c.creator, c.cid, resolver=c.resolver)
    assert s.predict(c.x, mid, "YES", 2 * YAP, declare="YES").status_code == 201
    own = c.x.get(f"/api/v1/markets/{mid}/my-influence-declaration")
    assert own.status_code == 200 and '"YES"' in own.text
    other = c.plain.get(f"/api/v1/markets/{mid}/my-influence-declaration")
    assert '"YES"' not in other.text


def test_d76_creator_declaration_follows_creator_visibility_on_both_visibilities(world: World) -> None:
    """SEC-MA2/D76: the creator's declaration is shown with the creator (a public role) in both visibilities."""
    spec = Path(_spec_path()).read_text(encoding="utf-8")
    base = spec[spec.index("    MarketBase:") : spec.index("    OpenPool:")]
    assert "influence" in base  # the creator declaration is in the OpenAPI MarketBase (D76)
    c = s.cast(world)
    for mid in (s.names_hidden_market(world, c.creator, c.cid, resolver=c.resolver)[0],
                s.open_market(world, c.creator, c.cid)):  # fmt: skip
        for viewer in (c.plain, c.creator, c.outsider):
            resp = viewer.get(f"/api/v1/markets/{mid}")
            if viewer is c.outsider:
                assert resp.status_code == 404
            else:
                assert resp.json()["data"]["creator_influence_declaration"] == "NO"


def _spec_path() -> str:
    from tests.test_m13_foundation import OPENAPI  # noqa: PLC0415

    return str(OPENAPI)


# --- T-PRV-06 (report only) ------------------------------------------------------------------------------------------


def test_t_prv_06_get_market_latency_does_not_depend_on_x_report(world: World, record_property: Any) -> None:
    """Report only (test strategy T-PRV-06): Y's ``getMarket`` latency on twin markets with and without X's position,
    200 paired samples; the difference of medians is recorded, not asserted (residual: PE-6)."""
    c = s.cast(world)
    m1, _ = s.names_hidden_market(world, c.creator, c.cid, resolver=c.resolver)
    m2, _ = s.names_hidden_market(world, c.creator, c.cid, resolver=c.resolver)
    assert s.predict(c.x, m1, "YES", 2 * YAP).status_code == 201
    with_x: list[float] = []
    without: list[float] = []
    for i in range(200):
        for mid, bucket in ((m1, with_x), (m2, without)) if i % 2 else ((m2, without), (m1, with_x)):
            t0 = time.perf_counter()
            assert c.y.get(f"/api/v1/markets/{mid}").status_code == 200
            bucket.append(time.perf_counter() - t0)
    diff_ms = (statistics.median(with_x) - statistics.median(without)) * 1000
    spread_ms = statistics.pstdev(without) * 1000
    record_property("t_prv_06_median_difference_ms", round(diff_ms, 3))
    record_property("t_prv_06_stdev_ms", round(spread_ms, 3))
    print(f"T-PRV-06: median(with X) - median(without X) = {diff_ms:.3f} ms; stdev {spread_ms:.3f} ms")


def test_the_suite_is_not_vacuous_it_finds_x_in_an_open_market(world: World) -> None:
    """Self-check: the same scenario in an ``OPEN`` market, where identities are public, must produce findings on the
    market's routes and the linkage check (otherwise a names-hidden pass would prove nothing)."""
    c = s.cast(world)
    mid = s.open_market(world, c.creator, c.cid, close_in=3 * 3600, resolver=c.resolver)
    assert s.predict(c.x, mid, "YES", s.STAKES["x"], declare="YES").status_code == 201
    assert s.comment(c.x, mid, "named").status_code == 201
    t = leak.target(world, c, mid)
    report = leak.crawl(world, c.plain, leak.params(c, mid, world), t.identity)
    kinds = {(f.kind, f.route.split("?")[0].replace(str(mid), "{m}")) for f in report.findings}
    assert ("MEMBER_ID", "GET /api/v1/markets/{m}/predictions") in kinds
    assert ("PREDICTION_ID", "GET /api/v1/markets/{m}/predictions") in kinds
    assert any(k == "IDENTITY_LINKED_TO_MARKET" for k, _ in kinds)  # the activity item "X predicted"


def test_d76_a_creators_hidden_participation_never_changes_the_shown_creator_declaration(world: World) -> None:
    c = s.cast(world)
    mid, _ = s.names_hidden_market(world, c.creator, c.cid, resolver=c.resolver)
    shown = c.plain.get(f"/api/v1/markets/{mid}").json()["data"]["creator_influence_declaration"]
    other = "YES" if shown != "YES" else "UNSURE"
    # finding F-2, fixed by CR-C2: a differing value is refused (the same answer in both visibilities) ...
    for resp in (
        s.predict(c.creator, mid, "YES", 2 * YAP, declare=other),
        s.forecast(c.creator, mid, 40, declare=other),
    ):
        assert resp.status_code == 422, resp.text
        assert resp.json()["code"] == "INFLUENCE_DECLARATION_CONFLICT"
        assert resp.json()["params"]["reason"] == "USE_DECLARATION_ENDPOINT"
    # ... an equal value (or none) is a no-op, and the hidden participation never changes the shown declaration
    assert s.predict(c.creator, mid, "YES", 2 * YAP, declare=shown).status_code == 201
    assert s.forecast(c.creator, mid, 40).status_code == 201
    assert c.plain.get(f"/api/v1/markets/{mid}").json()["data"]["creator_influence_declaration"] == shown
    opened = s.open_market(world, c.creator, c.cid, resolver=c.resolver)
    refused = s.predict(c.creator, opened, "YES", 2 * YAP, declare=other)
    assert refused.status_code == 422 and refused.json()["code"] == "INFLUENCE_DECLARATION_CONFLICT"
    # the creator corrects through setMyInfluenceDeclaration only
    corrected = c.creator.client.put(f"/api/v1/markets/{mid}/my-influence-declaration",
                                     json={"influence_declaration": other},
                                     headers=c.creator.session.write_headers(key=uuid4()))  # fmt: skip
    assert corrected.status_code == 200, corrected.text
    assert c.plain.get(f"/api/v1/markets/{mid}").json()["data"]["creator_influence_declaration"] == other


PROBLEM_KEYS = {"type", "title", "status", "code", "detail", "instance", "request_id", "server_time", "params"}


def _stable(resp: Any) -> dict[str, Any]:
    body = resp.json()
    return {k: v for k, v in body.items() if k not in ("instance", "request_id", "server_time")}


def test_d76_influence_declaration_conflict_body_carries_only_the_callers_own_data(world: World) -> None:
    """Owner decision 3 (M1.6 acceptance): ``422 INFLUENCE_DECLARATION_CONFLICT`` is the same RFC 9457 problem on
    ``placePrediction`` and ``reviseForecast`` in both visibilities, with ``params = {reason: USE_DECLARATION_ENDPOINT}``
    only. The body never carries another participant's declaration, identity, prediction or participation status:
    it is byte-for-byte the same (apart from the request id and time) whether other members participated and declared
    or not (twin markets, T-PRV-07 style)."""
    c = s.cast(world)
    quiet, _ = s.names_hidden_market(world, c.creator, c.cid, resolver=c.resolver, question="Will the quiet one pass?")
    busy, _ = s.names_hidden_market(world, c.creator, c.cid, resolver=c.resolver, question="Will the busy one pass?")
    for key, who, side, declare in (("x", c.x, "YES", "YES"), ("z", c.z, "NO", "UNSURE"), ("v", c.v, "YES", "NO")):
        assert s.predict(who, busy, side, s.STAKES[key], declare=declare).status_code == 201
    assert s.forecast(c.y, busy, 55, declare="YES").status_code == 201  # a zero-stake forecaster
    opened = s.open_market(world, c.creator, c.cid, resolver=c.resolver)
    assert s.predict(c.x, opened, "YES", s.STAKES["x"], declare="YES").status_code == 201
    others = [c.x, c.y, c.z, c.v, c.plain, c.admin, c.resolver]
    markers = [str(p.user_id) for p in others] + [p.name for p in others] + [str(v) for v in s.STAKES.values()]
    bodies = []
    for mid in (quiet, busy, opened):
        shown = c.plain.get(f"/api/v1/markets/{mid}").json()["data"]["creator_influence_declaration"]
        other = "YES" if shown != "YES" else "UNSURE"
        for resp in (s.predict(c.creator, mid, "YES", 2 * YAP, declare=other),
                     s.forecast(c.creator, mid, 40, declare=other)):  # fmt: skip
            assert resp.status_code == 422, resp.text
            assert resp.headers["content-type"].startswith("application/problem+json")
            body = resp.json()
            assert set(body) == PROBLEM_KEYS
            assert (body["status"], body["code"], body["params"]) == (
                422, "INFLUENCE_DECLARATION_CONFLICT", {"reason": "USE_DECLARATION_ENDPOINT"})  # fmt: skip
            assert not any(marker in resp.text for marker in markers), resp.text
            bodies.append(_stable(resp))
    # identical for both operations, both visibilities and with or without other participants
    assert all(b == bodies[0] for b in bodies), bodies
    # nothing was written by the refusals: the creator has no prediction, revision or new declaration row
    for table in ("prediction", "forecast_revision"):
        assert world.scalar(f"SELECT count(*) FROM {table} WHERE user_id = %s", c.creator.user_id) == 0
    assert world.scalar("SELECT count(*) FROM market_influence_declaration WHERE user_id = %s",
                        c.creator.user_id) == 3  # the three creation-time declarations only  # fmt: skip
