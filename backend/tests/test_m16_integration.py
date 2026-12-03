"""M1.6 integration: the cross-stream check list (M1.6 integration contracts §7.1) and the integration change requests
that span streams, through the API on PostgreSQL 18 with the real worker wiring (``worker.main.Worker``) and the test
clock. Streams' own suites cover each module; these tests join them:

* names hidden end to end — A creates, B predicts (staked, zero-stake, revisions), C comments, the worker publishes the
  boundary batch, closes and settles; members verify their own receipts and inclusion proofs with
  ``yapbet_canonical``; nobody else learns anything (leak crawler as every other member and a non-member); the
  names-hidden creator cancel before the first boundary;
* zero-stake isolation (D64), prediction vs closure at the millisecond (T-CONC-01/46), consent vs approval vs expiry
  (D69, D67), screening vs review and technical false positives (D67, D68, D77), the pseudonym race across comment,
  forecast and prediction (D70), D76 declaration privacy (zero-stake participation included), historical
  compatibility of markets and positions without declarations, D79 moderation audit visibility;
* integration change requests: CR-A10 (SEC-MA1 for challenges), CR-B5 (evidence by pseudonym), CR-C5 (RL-2 headers),
  B's T-CONC-02 variant (prediction vs withdrawal), the worker wiring (``hidden_aggregates``, review-request and consent
  expiry, retention).
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from psycopg_pool import ConnectionPool
from yapbet_canonical import merkle_root, record_hash
from yapbet_canonical.verify import InclusionContext, verify_inclusion

from tests.markets.a_support import Staff, consent, decide, draft_hash, held, problem, setup
from tests.markets.test_b_predictions import frozen_clock, parallel, verified_receipt
from tests.markets.world import YAP, Member, World, make_world, market_body
from tests.privacy import leak
from tests.privacy import scenario as s
from tests.support import factories as f
from tests.support import leak_crawler as lc
from tests.support.testdb import TestDatabase
from yapbet.errors import InternalError
from yapbet.markets import lifecycle
from yapbet.resolution import proposals
from yapbet.transfers.withdrawals import service as withdrawals
from yapbet.worker.main import Worker

pytestmark = pytest.mark.db


@pytest.fixture
def world(db: TestDatabase, app_pool: ConnectionPool) -> Iterator[World]:
    yield from make_world(db, app_pool)


def _worker(w: World, maintenance_pool: ConnectionPool | None = None) -> Worker:
    return Worker(w.settings, w.pool, maintenance_pool)


def _entry(w: World, cid: UUID, entry_type: str, source: UUID) -> tuple[int, dict[str, Any]]:
    idx, payload = w.rows("SELECT idx, payload FROM log_entry WHERE community_id = %s AND entry_type = %s "
                          "AND source_id = %s", cid, entry_type, source)[0]  # fmt: skip
    return int(idx), json.loads(bytes(payload))


def _all_pages(m: Member, path: str, **params: Any) -> list[dict[str, Any]]:
    page = m.get(path, **params).json()
    out = list(page["data"])
    while page.get("next_cursor"):
        page = m.get(path, **params, cursor=page["next_cursor"]).json()
        out += page["data"]
    return out


def _crawl_others(w: World, c: s.Cast, mid: UUID) -> list[tuple[str, lc.Finding]]:
    t = leak.target(w, c, mid)
    prm = leak.params(c, mid, w)
    findings: list[tuple[str, lc.Finding]] = []
    for v in leak.viewers(c):
        report = leak.crawl(w, v.member, prm, t.staff if v.staff else t.identity)
        findings += [(v.role, f) for f in report.findings]
    return findings


# --- 1. names hidden end to end (D63) -----------------------------------------------------------------------------


def test_names_hidden_end_to_end_create_predict_comment_batch_close_settle_verify(world: World) -> None:
    w, c = world, s.cast(world)
    worker = _worker(w)
    mid, seeded = s.names_hidden_market(w, c.creator, c.cid, resolver=c.resolver, reviewer=c.reviewer)
    assert not seeded
    receipts: list[str] = []
    for resp in (s.predict(c.x, mid, "YES", 4 * YAP, probability=62, declare="YES"),
                 s.forecast(c.x, mid, 66, declare=None),
                 s.forecast(c.y, mid, 35, declare="UNSURE"),  # zero-stake forecaster
                 s.predict(c.z, mid, "NO", 3 * YAP, probability=30),
                 s.predict(c.v, mid, "YES", 2 * YAP, probability=55)):  # fmt: skip
        assert resp.status_code == 201, resp.text
        if resp.json()["data"].get("receipt"):
            receipts.append(resp.json()["data"]["receipt"]["receipt_id"])
    assert s.comment(c.x, mid, "I think so").status_code == 201
    # the worker publishes the boundary batch (wiring: aggregates.run_once in advance_due)
    s.to_next_boundary(w)
    assert worker.run_advance_due() >= 1
    shown = c.plain.get(f"/api/v1/markets/{mid}").json()["data"]
    agg = shown["aggregates"]
    assert agg["shown"] is True and agg["predictors"] == "RANGE_3_4" and agg["final"] is False
    assert agg["community_probability_pct"] is not None  # 4 forecasters, the zero-stake one included (PRV-ZF3)
    # close and settle through the worker (advance_due), the resolver proposes in between
    w.advance_clock(3 * 3600)
    worker.run_advance_due()
    assert w.scalar("SELECT status FROM market WHERE id = %s", mid) == "CLOSED"
    final = c.plain.get(f"/api/v1/markets/{mid}").json()["data"]["aggregates"]
    assert final["final"] is True
    assert s.propose(c.resolver, mid, "YES").status_code in (200, 201)
    w.advance_clock(2 * 86400)
    worker.run_advance_due()
    assert w.scalar("SELECT status FROM market WHERE id = %s", mid) == "SETTLED"
    settled_idx, settled = _entry(w, c.cid, "MARKET_SETTLED", mid)
    assert settled["lines"] == [] and settled["settlement"]["visibility"] == "NAMES_HIDDEN"
    _, closed = _entry(w, c.cid, "MARKET_CLOSED", mid)
    cp = closed["checkpoint"]
    # X's own data is complete: receipts (both kinds), proofs of every own leaf against the logged root, own line
    mine = _all_pages(c.x, "/api/v1/users/me/receipts", market_id=str(mid))
    assert sorted(r["kind"] for r in mine) == ["FORECAST_REVISION", "PREDICTION"]
    ctx = InclusionContext("PREDICTION_SET", str(c.cid), str(mid), tree_size=int(cp["tree_size"]),
                           visibility="NAMES_HIDDEN")  # fmt: skip
    proofs = _all_pages(c.x, f"/api/v1/markets/{mid}/inclusion-proofs")
    assert len(proofs) == 2
    for p in proofs:
        leaf = verified_receipt(w, c.x, p["receipt_id"], c.cid, mid)["leaf"]
        assert verify_inclusion(p["record"], cp["root"], ctx).item == leaf
    line = c.x.get(f"/api/v1/markets/{mid}/settlement").json()["data"]
    assert line["my_line"]["outcome"] == "WON" and int(line["my_line"]["payout"]) > 4 * YAP
    assert c.y.get(f"/api/v1/markets/{mid}/settlement").json()["data"]["my_line"] is None  # zero-stake: no line
    # forecast scores written in the settlement transaction (D73), the zero-stake forecaster included (Z1)
    scored = {UUID(str(u)) for (u,) in w.rows("SELECT user_id FROM forecast_score WHERE market_id = %s", mid)}
    assert scored == {c.x.user_id, c.y.user_id, c.z.user_id, c.v.user_id}
    # feeds: only opened/closed/settled for this market (PRV-F1), counts only as ranges
    activity = _all_pages(c.plain, f"/api/v1/communities/{c.cid}/activity")
    kinds = {a["kind"] for a in activity if (a.get("item") or {}).get("id") == str(mid)}
    assert kinds <= {"MARKET_OPENED", "MARKET_CLOSED", "MARKET_SETTLED"}, kinds
    # nobody else learns anything: every mounted GET as every other member, staff and a non-member
    assert _crawl_others(w, c, mid) == []
    assert settled_idx > 0


def test_names_hidden_creator_cancel_before_the_first_boundary_refunds_and_reveals_nothing(world: World) -> None:
    w, c = world, s.cast(world)
    mid, _ = s.names_hidden_market(w, c.creator, c.cid, resolver=c.resolver)
    balance = w.balance(c.x)
    assert s.predict(c.x, mid, "YES", 3 * YAP, declare="NO").status_code == 201
    assert s.forecast(c.y, mid, 20).status_code == 201
    w.advance_clock(1)
    r = c.creator.post(f"/api/v1/markets/{mid}/cancellation", {"reason": "Asked the wrong question."})
    assert r.status_code == 200, r.text
    assert w.balance(c.x) == balance  # refunded by the event void
    _, settled = _entry(w, c.cid, "MARKET_SETTLED", mid)
    assert settled["lines"] == [] and settled["resolution"]["void_cause"] == "CREATOR_CANCELLED"
    assert w.scalar("SELECT count(*) FROM forecast_score WHERE market_id = %s", mid) == 0  # nothing scored (D73)
    assert _crawl_others(w, c, mid) == []
    # after the first boundary the same refusal whether or not anyone predicted (T-PRV-28)
    empty, _ = s.names_hidden_market(w, c.creator, c.cid, resolver=c.resolver)
    used, _ = s.names_hidden_market(w, c.creator, c.cid, resolver=c.resolver)
    assert s.predict(c.x, used, "YES", YAP).status_code == 201
    s.to_next_boundary(w)
    bodies = []
    for m in (empty, used):
        resp = c.creator.post(f"/api/v1/markets/{m}/cancellation", {"reason": "Too late."})
        body = problem(resp, 409, "INVALID_STATE", "AFTER_FIRST_BATCH")
        bodies.append({k: v for k, v in body.items() if k not in ("request_id", "instance", "server_time")})
    assert bodies[0] == bodies[1]


# --- 2. zero-stake isolation (D64, F4, T-PRV-26) ------------------------------------------------------------------


def test_zero_stake_forecasts_never_touch_pool_escrow_postings_or_settlement(world: World) -> None:
    w, c = world, s.cast(world)
    mid = s.open_market(w, c.creator, c.cid, close_in=3 * 3600, resolver=c.resolver)
    assert s.predict(c.x, mid, "YES", 2 * YAP, probability=70).status_code == 201
    before = w.rows("SELECT id FROM posting ORDER BY id")
    escrow = w.scalar("SELECT balance FROM ledger_account WHERE kind = 'MARKET_ESCROW' AND market_id = %s", mid)
    pool0 = c.plain.get(f"/api/v1/markets/{mid}").json()["data"]["pool"]
    w.owner.execute("""INSERT INTO yapbet.system_flag (name, active, reason, cause, set_by)
                       VALUES ('exposure_frozen', true, 'test', 'MANUAL', 'test')
                       ON CONFLICT (name) DO UPDATE SET active = true""")  # fmt: skip
    try:
        assert s.forecast(c.y, mid, 20).status_code == 201  # accepted while exposure_frozen (it moves no YAP)
        assert s.forecast(c.y, mid, 30, declare=None).status_code == 201
        problem(s.predict(c.z, mid, "NO", YAP), 503, "RESERVE_FROZEN")  # a stake is refused
    finally:
        w.owner.execute("UPDATE yapbet.system_flag SET active = false WHERE name = 'exposure_frozen'")
    assert w.rows("SELECT id FROM posting ORDER BY id") == before
    assert w.scalar("SELECT balance FROM ledger_account WHERE kind = 'MARKET_ESCROW' AND market_id = %s", mid) == escrow
    assert w.scalar("SELECT count(*) FROM market_position WHERE market_id = %s AND user_id = %s", mid,
                    c.y.user_id) == 0  # fmt: skip
    pool1 = c.plain.get(f"/api/v1/markets/{mid}").json()["data"]["pool"]
    for k in ("yes_total", "no_total", "total", "yes_predictors", "no_predictors", "yes_multiplier", "no_multiplier"):
        assert pool1[k] == pool0[k], k
    assert pool1["community_probability"] == {"num": 50, "den": 1} and pool1["forecast_count"] == 2  # (70 + 30) / 2
    w.advance_clock(3 * 3600 + 60)
    w.run_worker()
    assert s.propose(c.resolver, mid, "NO").status_code in (200, 201)
    w.advance_clock(2 * 86400)
    w.run_worker()
    lines = w.rows("SELECT user_id FROM settlement_line l JOIN settlement t ON t.id = l.settlement_id "
                   "WHERE t.market_id = %s", mid)  # fmt: skip
    assert [UUID(str(u)) for (u,) in lines] == [c.x.user_id]  # no line for the zero-stake forecaster
    assert (
        w.scalar("SELECT brier_e4 FROM forecast_score WHERE market_id = %s AND user_id = %s", mid, c.y.user_id) == 900
    )  # fmt: skip  (0.30 forecast, outcome NO: 0.3^2 = 0.09)
    # a zero-stake forecaster cannot dispute (not a participant)
    other = s.open_market(w, c.creator, c.cid, close_in=3 * 3600, resolver=c.resolver)
    assert s.predict(c.x, other, "YES", YAP).status_code == 201
    assert s.forecast(c.y, other, 40).status_code == 201
    w.advance_clock(3 * 3600 + 60)
    w.run_worker()
    assert s.propose(c.resolver, other, "YES").status_code in (200, 201)
    body = {"ground": "WRONG_OUTCOME", "reason": "No.", "evidence": [{"kind": "NOTE", "text": "x"}]}
    problem(c.y.post(f"/api/v1/markets/{other}/disputes", body), 403, "NOT_PARTICIPANT")


# --- 3. prediction vs closure at close_at ± 1 ms (T-CONC-01/46) --------------------------------------------------


@pytest.mark.parametrize("visibility", ["OPEN", "NAMES_HIDDEN"])
def test_prediction_at_close_at_minus_and_plus_one_millisecond(world: World, visibility: str) -> None:
    w, c = world, s.cast(world)
    if visibility == "OPEN":
        mid = s.open_market(w, c.creator, c.cid, close_in=3 * 3600, resolver=c.resolver)
    else:
        mid, _ = s.names_hidden_market(w, c.creator, c.cid, resolver=c.resolver)
    close_at = w.rows("SELECT close_at FROM market WHERE id = %s", mid)[0][0]
    with frozen_clock(w, close_at - timedelta(milliseconds=1)):
        early = s.predict(c.x, mid, "YES", YAP)
    assert early.status_code == 201, early.text
    with frozen_clock(w, close_at):
        late = s.predict(c.z, mid, "NO", YAP)
    problem(late, 409, "MARKET_CLOSED")
    w.advance_clock(3 * 3600 + 60)
    w.run_worker()
    _, closed = _entry(w, c.cid, "MARKET_CLOSED", mid)
    receipt = verified_receipt(w, c.x, early.json()["data"]["receipt"]["receipt_id"], c.cid, mid)
    if visibility == "OPEN":
        assert closed["checkpoint"]["leaf_count"] == "1"
        assert closed["checkpoint"]["root"] == merkle_root([record_hash(receipt["leaf"])]).hex()  # the one leaf
    else:
        proofs = c.x.get(f"/api/v1/markets/{mid}/inclusion-proofs").json()["data"]
        ctx = InclusionContext("PREDICTION_SET", str(c.cid), str(mid),
                               tree_size=int(closed["checkpoint"]["tree_size"]), visibility="NAMES_HIDDEN")  # fmt: skip
        assert verify_inclusion(proofs[0]["record"], closed["checkpoint"]["root"], ctx).item == receipt["leaf"]
    assert w.scalar("SELECT count(*) FROM prediction WHERE market_id = %s", mid) == 1  # never both, never lost


# --- 4. consent vs approval vs expiry vs draft change (D69, D67) --------------------------------------------------


def test_approved_held_subject_market_needs_consent_and_consent_races_expiry(world: World) -> None:
    w = world
    (alice, bob, carol, _dave), cid = setup(w)
    worker = _worker(w)
    rr = held(alice, w, cid, subject_member_id=w.member_id(cid, bob))
    operator = Staff(w)
    r = decide(operator, rr["review_request_id"], "APPROVE", "fine with consent")
    assert r.status_code == 200, r.text
    mid = r.json()["data"]["created_item"]["id"]
    assert w.scalar("SELECT status FROM market WHERE id = %s", UUID(mid)) == "PENDING_CONSENT"  # never OPEN
    assert carol.get(f"/api/v1/markets/{mid}").status_code == 404
    # a material change invalidates the hash the subject saw
    seen = draft_hash(w, mid)
    with w.tx() as tx:
        lifecycle.revise_draft(tx, w.ctx, market_id=UUID(mid), user_id=alice.user_id,
                               question="Will Bob ship the release this month?", yes_criteria="Shipped.",
                               source="Release notes")  # fmt: skip
    problem(consent(bob, mid, seen), 409, "INVALID_STATE", "DRAFT_CHANGED")
    # consent at the deadline is refused; the worker expires the market (nothing logged)
    deadline = w.rows("SELECT consent_deadline FROM market WHERE id = %s", UUID(mid))[0][0]
    logs = w.scalar("SELECT count(*) FROM log_entry WHERE community_id = %s", cid)
    with frozen_clock(w, deadline):
        problem(consent(bob, mid, draft_hash(w, mid)), 409, "INVALID_STATE", "CONSENT_EXPIRED")
    w.advance_clock((deadline - w.now()).total_seconds() + 1)
    worker.run_advance_due()
    assert w.scalar("SELECT status FROM market WHERE id = %s", UUID(mid)) == "REJECTED"
    assert w.scalar("SELECT count(*) FROM log_entry WHERE community_id = %s", cid) == logs
    # a race of consent and the worker's expiry right at the deadline: exactly one wins, never an opening after it
    other = s.pending_consent_market(w, alice, bob, cid, question="Will Bob present on Friday?")[0]
    deadline = w.rows("SELECT consent_deadline FROM market WHERE id = %s", other)[0][0]
    h = draft_hash(w, str(other))
    w.advance_clock((deadline - w.now()).total_seconds() - 0.05)
    out = parallel(lambda: consent(bob, str(other), h), worker.run_advance_due)
    status = w.scalar("SELECT status FROM market WHERE id = %s", other)
    if out[0].status_code == 200:
        assert status == "OPEN" and w.scalar("SELECT opened_at < consent_deadline FROM market WHERE id = %s", other)
    else:
        assert out[0].json()["params"]["reason"] == "CONSENT_EXPIRED"
        w.advance_clock(1)
        worker.run_advance_due()
        assert w.scalar("SELECT status FROM market WHERE id = %s", other) == "REJECTED"


# --- 5. screening vs review; technical false positives (D67, D68, D77, D78) ------------------------------------------


def test_screening_holds_create_nothing_and_technical_identifiers_are_never_rejected(world: World) -> None:
    w = world
    (alice, bob, *_), cid = setup(w)
    before = (w.scalar("SELECT count(*) FROM market"), w.scalar("SELECT count(*) FROM posting"),
              w.scalar("SELECT count(*) FROM log_entry WHERE community_id = %s", cid))  # fmt: skip
    rr = held(alice, w, cid)
    assert rr["status"] == "PENDING"
    after = (w.scalar("SELECT count(*) FROM market"), w.scalar("SELECT count(*) FROM posting"),
             w.scalar("SELECT count(*) FROM log_entry WHERE community_id = %s", cid))  # fmt: skip
    assert after == before  # no market, no YAP, no log entry
    assert bob.get("/api/v1/users/me/review-requests").json()["data"] == []  # invisible to others
    assert w.scalar("SELECT screening_version FROM review_request WHERE id = %s",
                    UUID(rr["review_request_id"])) == "screening-2026.12-4"  # fmt: skip
    for _ in range(2):
        held(alice, w, cid)
    problem(
        alice.post(
            f"/api/v1/communities/{cid}/markets",
            market_body(w, cid, close_in=3 * 86400, question="Will Ivan be arrested next week?"),
        ),
        400,
        "VALIDATION_FAILED",
    )  # fmt: skip  (a fourth pending submission: TOO_MANY)
    # technical identifiers, issue references, hashes, transaction ids and numbers are not personal data (D77)
    texts = [
        "Will PR #12345 merge before release 2.14.7?",
        "Will tx 0x9f2c4b7e1d3a5f60718293a4b5c6d7e8f9012345 confirm by 2026-12-24?",
        "Will JIRA-4821 and issue 1234567890 close this sprint?",
        "Will the build 7b3e9a1c pass with 98765 tests?",
    ]
    for text in texts:
        r = bob.post(f"/api/v1/communities/{cid}/markets", market_body(w, cid, question=text))
        assert r.status_code == 201, (text, r.text)
        mid = r.json()["data"]["market_id"]
        k = bob.post(f"/api/v1/markets/{mid}/comments", {"text": f"Ref {text} sha 4f1e0c9d8b7a6"})
        assert k.status_code == 201, k.text
        assert w.scalar("SELECT screening_version FROM market WHERE id = %s", UUID(mid)) == "screening-2026.12-4"
    # a real personal-data pattern is rejected, in a market and in a comment
    problem(bob.post(f"/api/v1/communities/{cid}/markets",
                     market_body(w, cid, question="Will Ivan answer at +7 916 123-45-67 today?")),
            422, "PROHIBITED_TOPIC")  # fmt: skip
    problem(bob.post(f"/api/v1/markets/{mid}/comments", {"text": "write to ivan.petrov@example.org"}), 422,
            "PROHIBITED_TOPIC")  # fmt: skip


# --- 6. pseudonym race across comment, zero-stake forecast and prediction (D70, T-PRV-29) ---------------------------


def test_one_member_racing_comment_forecast_and_prediction_converges_on_one_label(world: World) -> None:
    w, c = world, s.cast(world)
    mid, _ = s.names_hidden_market(w, c.creator, c.cid, resolver=c.resolver)
    a, b = w.second_client(c.y), w.second_client(c.y)
    out = parallel(lambda: s.comment(c.y, mid, "first"), lambda: s.forecast(a, mid, 40),
                   lambda: s.predict(b, mid, "NO", YAP))  # fmt: skip
    assert [r.status_code for r in out] == [201, 201, 201], [r.text for r in out]
    labels = w.rows("SELECT label FROM market_pseudonym WHERE market_id = %s AND user_id = %s", mid, c.y.user_id)
    assert len(labels) == 1
    comments = c.plain.get(f"/api/v1/markets/{mid}/comments").json()["data"]
    assert comments[0]["author_pseudonym"] == labels[0][0]
    # many members at once: distinct labels
    out = parallel(*[lambda m=m: s.comment(m, mid, "hi") for m in (c.x, c.z, c.v, c.plain, c.admin)])
    assert all(r.status_code == 201 for r in out)
    assert w.scalar("SELECT count(DISTINCT label) = count(*) FROM market_pseudonym WHERE market_id = %s", mid) is True


# --- 7. D76: declarations, names-hidden privacy, zero-stake participation ---------------------------------------------


def test_d76_declarations_are_required_once_private_in_names_hidden_and_audited_for_staff(world: World) -> None:
    w, c = world, s.cast(world)
    mid, _ = s.names_hidden_market(w, c.creator, c.cid, resolver=c.resolver)
    problem(s.forecast(c.y, mid, 30, declare=None), 422, "INFLUENCE_DECLARATION_REQUIRED")  # zero-stake included
    assert s.forecast(c.y, mid, 30, declare="YES").status_code == 201  # YES never blocks
    assert s.forecast(c.y, mid, 35, declare="UNSURE").status_code == 201  # a correction (own history)
    own = c.y.get(f"/api/v1/markets/{mid}/my-influence-declaration").json()["data"]
    assert own["current"] == "UNSURE" and [h["value"] for h in own["history"]] == ["YES", "UNSURE"]
    for viewer in (c.plain, c.x, c.creator, c.resolver):
        for path in (f"/api/v1/markets/{mid}", f"/api/v1/communities/{c.cid}/markets",
                     f"/api/v1/markets/{mid}/predictions", f"/api/v1/communities/{c.cid}/activity"):  # fmt: skip
            text = viewer.get(path).text
            assert '"UNSURE"' not in text, (path, text[:200])
            assert '"influence_declaration"' not in text or path.endswith("/predictions"), path
    assert c.plain.get(f"/api/v1/markets/{mid}/my-influence-declaration").json()["data"]["current"] is None
    # an Open market shows a participant's value next to the identity it already shows
    om = s.open_market(w, c.creator, c.cid, resolver=c.resolver)
    assert s.predict(c.x, om, "YES", YAP, declare="YES").status_code == 201
    rows = c.plain.get(f"/api/v1/markets/{om}/predictions").json()["data"]
    assert rows[0]["influence_declaration"] == "YES"
    # staff read the history only with an audit event
    from yapbet.markets import declarations  # noqa: PLC0415

    with w.tx() as tx:
        history = declarations.staff_history(tx, mid, staff_user_id=c.admin.user_id, reason="dispute case 7")
    assert {h["value"] for h in history} >= {"YES", "UNSURE"}
    assert w.scalar("SELECT count(*) FROM audit_event WHERE action = 'STAFF_INFLUENCE_DECLARATIONS_READ'") == 1


# --- 8. historical compatibility: markets and positions without declarations ---------------------------------------


def test_markets_and_positions_from_before_0009_without_declarations_read_and_settle(world: World) -> None:
    """D76 "no fabricated declarations": rows as a pre-0009 database has them (no declaration for the creator or the
    positions; the owner removes them with the append-only trigger disabled) still read, list and settle; a member
    who predicts again must declare first."""
    w, c = world, s.cast(world)
    mid = s.open_market(w, c.creator, c.cid, close_in=3 * 3600, resolver=c.resolver)
    assert s.predict(c.x, mid, "YES", 2 * YAP).status_code == 201
    assert s.predict(c.z, mid, "NO", YAP).status_code == 201
    w.owner.execute(
        "ALTER TABLE yapbet.market_influence_declaration DISABLE TRIGGER market_influence_declaration_append_only"
    )
    try:
        w.owner.execute("DELETE FROM yapbet.market_influence_declaration WHERE market_id = %s", (mid,))
    finally:
        w.owner.execute(
            "ALTER TABLE yapbet.market_influence_declaration ENABLE TRIGGER market_influence_declaration_append_only"
        )
    view = c.plain.get(f"/api/v1/markets/{mid}").json()["data"]
    assert view["creator_influence_declaration"] is None
    rows = c.plain.get(f"/api/v1/markets/{mid}/predictions").json()["data"]
    assert [r["influence_declaration"] for r in rows] == [None, None]
    problem(s.forecast(c.x, mid, 50, declare=None), 422, "INFLUENCE_DECLARATION_REQUIRED")
    assert s.predict(c.x, mid, "YES", YAP, declare="NO").status_code == 201
    w.advance_clock(3 * 3600 + 60)
    w.run_worker()
    assert s.propose(c.resolver, mid, "YES").status_code in (200, 201)
    w.advance_clock(2 * 86400)
    w.run_worker()
    assert w.scalar("SELECT status FROM market WHERE id = %s", mid) == "SETTLED"
    assert c.x.get(f"/api/v1/markets/{mid}").json()["data"]["my_position"]["outcome"] == "WON"
    lines = c.plain.get(f"/api/v1/markets/{mid}/settlement").json()["data"]["lines"]
    assert len(lines) == 2  # an Open settlement names both positions, both without a declaration on record


# --- 9. D79: moderation audit vs community log ---------------------------------------------------------------------


def test_d79_review_decisions_are_audit_only_and_visible_to_operators_and_moderators(world: World) -> None:
    w = world
    (alice, bob, *_), cid = setup(w)
    logs = w.scalar("SELECT count(*) FROM log_entry WHERE community_id = %s", cid)
    a, b = held(alice, w, cid), held(alice, w, cid, question="Will Ivan be arrested this month?")
    operator, moderator = Staff(w), Staff(w, "MODERATOR")
    assert decide(moderator, a["review_request_id"], "REJECT", "about a named person", rejection_category="X8"
                  ).status_code == 200  # fmt: skip
    assert decide(operator, b["review_request_id"], "APPROVE", "a public figure, fine").status_code == 200
    # the approval logs the normal publication only; the rejection nothing (no MODERATION_ACTION either)
    types = [r[0] for r in w.rows("SELECT entry_type FROM log_entry WHERE community_id = %s AND idx >= %s", cid, logs)]
    assert types == ["MARKET_OPENED"]
    for staff in (operator, moderator):
        events = staff.get("/api/v1/staff/audit-events", limit=100).json()["data"]
        found = {e["action"]: e for e in events if e["target"]["type"] == "REVIEW_REQUEST"}
        assert set(found) == {"STAFF_REVIEW_REQUEST_APPROVED", "STAFF_REVIEW_REQUEST_REJECTED"}
        assert found["STAFF_REVIEW_REQUEST_REJECTED"]["reason"] == "about a named person"
    assert bob.get("/api/v1/staff/audit-events").status_code == 404
    mine = {r["review_request_id"]: r for r in alice.get("/api/v1/users/me/review-requests").json()["data"]}
    assert mine[a["review_request_id"]]["status"] == "REJECTED"
    assert mine[a["review_request_id"]]["rejection_category"] == "X8"
    assert mine[b["review_request_id"]]["status"] == "APPROVED"
    assert bob.get(f"/api/v1/communities/{cid}/activity").json()["data"] is not None


# --- integration change requests ----------------------------------------------------------------------------------


def test_cr_a10_three_rejections_pause_challenge_creation_too(world: World) -> None:
    w = world
    (alice, bob, *_), cid = setup(w)
    operator = Staff(w)
    for _ in range(3):
        rr = held(alice, w, cid)
        assert decide(operator, rr["review_request_id"], "REJECT", "no", rejection_category="X8").status_code == 200
    now = w.now()
    body = {
        "opponent_member_id": w.member_id(cid, bob), "claim": "The 9:05 bus is on time.", "yes_criteria": "By 09:06.",
        "source": "Transit board", "proposer_side": "YES", "proposer_stake": str(YAP), "asked_stake": str(YAP),
        "accept_deadline": (now + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
        "close_at": (now + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
        "prohibited_categories_confirmed": True,
    }  # fmt: skip
    problem(alice.post(f"/api/v1/communities/{cid}/challenges", body), 403, "CREATION_RESTRICTED")
    assert w.scalar("SELECT count(*) FROM challenge") == 0
    assert bob.post(f"/api/v1/communities/{cid}/challenges",
                    {**body, "opponent_member_id": w.member_id(cid, alice)}).status_code == 201  # fmt: skip
    w.advance_clock(7 * 86400 + 60)
    body["accept_deadline"] = (w.now() + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    body["close_at"] = (w.now() + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    assert alice.post(f"/api/v1/communities/{cid}/challenges", body).status_code == 201


def test_cr_b5_evidence_is_attributed_by_pseudonym_in_names_hidden_markets() -> None:
    author = uuid4()
    rows = [{"id": uuid4(), "kind": "NOTE", "url": None, "note": "see", "user_id": author,
             "t": datetime(2026, 12, 1, tzinfo=UTC),
             "content_hash": "00" * 32}]  # fmt: skip
    items = proposals.evidence_view(rows, {}, "DISPUTE_CLAIM", None, pseudonyms={author: 123456})
    assert items[0]["added_by"] == {"author_kind": "PSEUDONYM", "pseudonym": 123456}
    with pytest.raises(InternalError):
        proposals.evidence_view(rows, {}, "DISPUTE_CLAIM", None, pseudonyms={})
    named = proposals.evidence_view(rows, {author: {"member_id": "m"}}, "RESOLUTION", None)
    assert named[0]["added_by"] == {"author_kind": "MEMBER", "member": {"member_id": "m"}}


def test_cr_c5_rl2_ratelimit_headers_on_user_keyed_limits_only(world: World) -> None:
    w, c = world, s.cast(world)
    mid = s.open_market(w, c.creator, c.cid, close_in=3 * 3600, resolver=c.resolver)
    first = s.predict(c.x, mid, "YES", YAP)
    second = s.predict(c.x, mid, "YES", YAP)
    for resp in (first, second):
        assert resp.status_code == 201
        policy = resp.headers["RateLimit-Policy"]
        assert '"prediction.user_minute";q=60;w=60' in policy and '"prediction.user_day";q=500;w=86400' in policy
    r1 = dict(part.split(";", 1) for part in first.headers["RateLimit"].split(", "))
    r2 = dict(part.split(";", 1) for part in second.headers["RateLimit"].split(", "))
    left = lambda v: int(v.split(";")[0].removeprefix("r="))  # noqa: E731
    assert left(r2['"prediction.user_minute"']) == left(r1['"prediction.user_minute"']) - 1
    # a refused request carries them too, with 0 left on the exhausted limit and nothing counted
    now = w.now()
    w.advance_clock(60 - now.second - now.microsecond / 1e6 + 0.2)
    for _ in range(10):
        assert s.comment(c.x, mid, "x").status_code == 201
    refused = s.comment(c.x, mid, "eleventh")
    assert refused.status_code == 429 and "Retry-After" in refused.headers
    assert '"comment.user_minute";r=0;' in refused.headers["RateLimit"]
    # reads and writes without a user-keyed limit advertise nothing (no IP, address or community counter)
    assert "RateLimit" not in c.plain.get(f"/api/v1/markets/{mid}").headers
    preview = c.plain.client.post("/api/v1/auth/login-links/preview", json={"token": "x" * 43},
                                  headers={"Origin": "https://yapbet.test"})  # fmt: skip
    assert "RateLimit" not in preview.headers and "RateLimit-Policy" not in preview.headers


def test_t_conc_02_prediction_vs_withdrawal_on_one_available_balance_both_orders(world: World) -> None:
    """B's finding: a withdrawal request reserves available balance (WITHDRAWAL_REQUEST posting) under the same member
    ledger-account lock a stake takes; whichever is queued first wins, the other is refused ``INSUFFICIENT_BALANCE``;
    never an overdraft (ACC invariants at teardown). Lock-wait proof: a third transaction holds the member account
    until both actors queue."""
    w = world
    (alice, bob, *_), cid = setup(w)
    with w.tx() as tx:  # a deposit whose chain transaction verifies the withdrawal address (M1.2 SEC-W1 stand-in)
        dep = f.credit_member_deposit(tx, w.owner, w.reserve, bob.user_id, YAP)
    aid = withdrawals.register_address(w.pool, user_id=bob.user_id, address=f.tyap_address(), strict=True)
    w.owner.execute("""UPDATE yapbet.withdrawal_address SET status = 'VERIFIED', verified_at = now(),
                              verified_by_yap_tx_id = %s WHERE id = %s""", (dep.yap_tx_id, aid))  # fmt: skip
    for first in ("prediction", "withdrawal"):
        _race_stake_and_withdrawal(w, alice, bob, cid, aid=aid, first=first)


def _race_stake_and_withdrawal(w: World, alice: Member, bob: Member, cid: UUID, *, aid: UUID, first: str) -> None:
    mid = s.open_market(w, alice, cid, close_in=3 * 3600)
    balance = w.balance(bob)
    stake = balance // 2 + YAP
    member_account = w.scalar("SELECT id FROM ledger_account WHERE kind = 'MEMBER' AND user_id = %s", bob.user_id)
    held_ev, release = threading.Event(), threading.Event()
    out: dict[str, Any] = {}

    def hold() -> None:  # the owner role (the application role locks accounts only through ledger_lock_accounts)
        with w.db.owner() as conn, conn.transaction():
            conn.execute("SELECT 1 FROM yapbet.ledger_account WHERE id = %s FOR UPDATE", (member_account,))
            held_ev.set()
            release.wait(10)

    def predict() -> None:
        out["prediction"] = s.predict(bob, mid, "YES", stake)

    def withdraw() -> None:
        try:
            out["withdrawal"] = withdrawals.request(w.pool, user_id=bob.user_id, address_id=aid, gross=stake,
                                                    address_exists=True, strict=True)  # fmt: skip
        except Exception as exc:
            out["withdrawal"] = exc

    h = threading.Thread(target=hold)
    h.start()
    assert held_ev.wait(5)
    a, b = (predict, withdraw) if first == "prediction" else (withdraw, predict)
    ta = threading.Thread(target=a)
    ta.start()
    _wait_waiters(w, 1)
    tb = threading.Thread(target=b)
    tb.start()
    _wait_waiters(w, 2)
    release.set()
    for t in (h, ta, tb):
        t.join(20)
    pred_ok = out["prediction"].status_code == 201
    wd_ok = not isinstance(out["withdrawal"], Exception)
    assert (pred_ok, wd_ok) == ((True, False) if first == "prediction" else (False, True)), out
    if not pred_ok:
        assert out["prediction"].json()["code"] == "INSUFFICIENT_BALANCE"
    else:
        assert getattr(out["withdrawal"], "code", None) == "INSUFFICIENT_BALANCE"
    assert w.balance(bob) == balance - stake >= 0  # never an overdraft
    w.assert_invariants()


def _wait_waiters(w: World, n: int) -> None:
    import time  # noqa: PLC0415

    deadline = time.monotonic() + 5
    with w.db.admin() as conn:
        conn.autocommit = True
        while time.monotonic() < deadline:
            row = conn.execute("SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock' AND datname = %s",
                               (w.db.name,)).fetchone()  # fmt: skip
            if row is not None and int(row[0]) >= n:
                return
            time.sleep(0.02)
    raise AssertionError(f"fewer than {n} backends waited for the lock")


def test_worker_wiring_batches_expiries_and_retention(world: World, maintenance_pool: ConnectionPool) -> None:
    w, c = world, s.cast(world)
    worker = _worker(w, maintenance_pool)
    mid, _ = s.names_hidden_market(w, c.creator, c.cid, resolver=c.resolver)
    rr = held(c.x, w, c.cid)
    pending = s.pending_consent_market(w, c.creator, c.subject, c.cid, question="Will the subject agree soon?")[0]
    s.to_next_boundary(w)
    worker.run_advance_due()
    assert w.scalar("SELECT count(*) FROM market_published_aggregate WHERE market_id = %s", mid) == 1
    as_of = w.scalar("SELECT as_of FROM market_published_aggregate WHERE market_id = %s", mid)
    worker.run_advance_due()  # the same boundary is not republished
    assert w.scalar("SELECT as_of FROM market_published_aggregate WHERE market_id = %s", mid) == as_of
    w.advance_clock(73 * 3600)
    worker.run_advance_due()
    assert w.scalar("SELECT status FROM review_request WHERE id = %s", UUID(rr["review_request_id"])) == "EXPIRED"
    assert w.scalar("SELECT status FROM market WHERE id = %s", pending) == "REJECTED"
    # retention: 30 days after the rejection the drafts, consents and the decided request go
    assert w.scalar("SELECT count(*) FROM market_draft WHERE market_id = %s", pending) == 1
    w.advance_clock(31 * 86400)
    worker.run_retention()
    assert w.scalar("SELECT count(*) FROM market_draft WHERE market_id = %s", pending) == 0
    assert w.scalar("SELECT count(*) FROM review_request WHERE id = %s", UUID(rr["review_request_id"])) == 0
    assert w.scalar("SELECT status FROM market WHERE id = %s", pending) == "REJECTED"  # the market row stays
