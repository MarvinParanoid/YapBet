# ruff: noqa: F811
"""M1.8 D117 (with D110, D108 as amended): ``staffCloseCommunity`` and ``getCommunityClosure``.

The closure is one short transaction (one ``MODERATION_ACTION`` entry with ``target_type COMMUNITY``, audit, member
notifications); the cascade is the time engine's: every market and challenge of the community is voided with exact
refunds, the deciding entry of a challenge void is the closure entry (commitments recomputed here with
``yapbet_canonical``), retries and workers cannot duplicate anything, freezes make the voids wait. Real PostgreSQL 18;
expected figures are independent."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from uuid import UUID, uuid4

import pytest
from yapbet_canonical import parse_canonical_value

from tests.challenges.b8_support import (
    STATES,
    A,
    b8world,  # noqa: F401 - the fixture
    build_accepted,
    build_closed,
    build_disputed_arbiter,
    build_disputed_open,
    build_open,
    build_proposed,
    entry_of,
    verify_challenge_commitments,
)
from tests.challenges.b_support import ledger, problem, status_of
from tests.challenges.support import Pair, accept, create, freeze_settlement, lift_settlement
from tests.markets.a_support import Staff
from tests.markets.s0_support import (
    YAP,
    Cast,
    cast,
    close_market,
    make_market,
    place,
    settlement,
    status,
    verify_settled,
)
from tests.markets.test_b_predictions import predict
from tests.markets.world import World
from tests.moderation.support import disputed, propose
from yapbet import failpoints
from yapbet.challenges import jobs as challenge_jobs
from yapbet.failpoints import FailpointError
from yapbet.markets import jobs as market_jobs

pytestmark = pytest.mark.db

FUND = 1000 * YAP
CLOSURE = "/api/v1/staff/communities/{}/closure"
ESCROWS = "('MARKET_ESCROW', 'CHALLENGE_ESCROW')"


@pytest.fixture
def failpoint() -> Iterator[Any]:
    def arm(spec: str) -> None:
        failpoints.configure(spec, enabled=True)

    yield arm
    failpoints.configure("", enabled=False)


def pair_of(c: Cast) -> Pair:
    return Pair(c.w, c.cid, c.alice, c.bob, c.carol, c.dave)


def build_world(w: World) -> tuple[Cast, dict[str, Any]]:
    """Markets OPEN/CLOSED/PROPOSED/DISPUTED in both visibilities and challenges OPEN/ACCEPTED/CLOSED/PROPOSED/DISPUTED
    (arbiter, and without a decider) in one community, through the real operations. The states that need the clock are
    built first, the long-deadline ones last, so that nothing has moved on when the community is closed."""
    c = cast(w, fund=FUND)
    p = pair_of(c)
    items: dict[str, Any] = {"markets": {}, "challenges": {}}
    # (market, expected refund lines by member name — independent figures)
    for vis in ("OPEN", "NAMES_HIDDEN"):
        items["markets"][("DISPUTED", vis)] = (disputed(w, c, visibility=vis), {"Bob": 30 * YAP, "Carol": 20 * YAP})
    for vis, (b, k) in (("OPEN", (7, 4)), ("NAMES_HIDDEN", (6, 5))):
        m = make_market(w, c.alice, c.cid, visibility=vis)
        place(m, c.bob, "YES", b * YAP)
        place(m, c.carol, "NO", k * YAP)
        close_market(w, m)
        assert propose(c.alice, m.id, "NO").status_code == 201
        items["markets"][("PROPOSED", vis)] = (m, {"Bob": b * YAP, "Carol": k * YAP})
    for vis, (b, k) in (("OPEN", (3, 2)), ("NAMES_HIDDEN", (9, 8))):
        m = make_market(w, c.alice, c.cid, visibility=vis)
        place(m, c.dave, "YES", b * YAP)
        place(m, c.carol, "NO", k * YAP)
        close_market(w, m)
        items["markets"][("CLOSED", vis)] = (m, {"Dave": b * YAP, "Carol": k * YAP})
    items["challenges"]["DISPUTED_ARBITER"] = build_disputed_arbiter(w, p)
    items["challenges"]["DISPUTED_NO_DECIDER"] = build_disputed_open(w, p)
    items["challenges"]["PROPOSED"] = build_proposed(w, p)
    items["challenges"]["CLOSED"] = build_closed(w, p)
    items["challenges"]["ACCEPTED"] = build_accepted(w, p)
    items["challenges"]["OPEN"] = build_open(w, p)
    for vis, (b, k) in (("OPEN", (11, 12)), ("NAMES_HIDDEN", (13, 14))):
        m = make_market(w, c.alice, c.cid, visibility=vis, close_in=30 * 86400)
        place(m, c.bob, "YES", b * YAP)
        place(m, c.dave, "NO", k * YAP)
        items["markets"][("OPEN", vis)] = (m, {"Bob": b * YAP, "Dave": k * YAP})
    return c, items


def untouched(w: World, items: dict[str, Any]) -> None:
    """Every market and challenge is in the state it was built in (nothing moved on while the test built them)."""
    for (state, _vis), (m, _) in items["markets"].items():
        assert status(w, m) == state, (state, status(w, m))
    for key, chid in items["challenges"].items():
        want = "DISPUTED" if key.startswith("DISPUTED") else key
        assert status_of(w, chid) == want, (key, status_of(w, chid))


def staff_close(staff: Staff, cid: UUID, **kw: Any) -> Any:
    return staff.post(CLOSURE.format(cid), {"reason": "Prohibited content."}, **kw)


def progress(staff: Staff, cid: UUID) -> dict[str, Any]:
    resp = staff.get(CLOSURE.format(cid))
    assert resp.status_code == 200, resp.text
    data: dict[str, Any] = resp.json()["data"]["progress"]
    return data


def entries_of(w: World, cid: UUID, entry_type: str) -> list[dict[str, Any]]:
    out = []
    for (payload,) in w.rows("SELECT payload FROM log_entry WHERE community_id = %s AND entry_type = %s ORDER BY idx",
                             cid, entry_type):  # fmt: skip
        body = parse_canonical_value(bytes(payload))
        assert isinstance(body, dict)
        out.append(body)
    return out


def deadlocks(w: World) -> int:
    return int(w.scalar("SELECT deadlocks FROM pg_stat_database WHERE datname = current_database()"))


# --- the closure record ----------------------------------------------------------------------------------------------


def test_the_closure_appends_one_moderation_action_entry_audits_and_notifies(b8world: World) -> None:
    w = b8world
    c = cast(w, fund=FUND)
    staff = Staff(w, "OPERATOR")
    before = w.scalar("SELECT count(*) FROM log_entry WHERE community_id = %s", c.cid)
    resp = staff_close(staff, c.cid)
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["community_id"] == str(c.cid) and data["closed_by"] == "STAFF" and data["log_index"] == before
    assert data["progress"] == {
        "pending_markets": 0, "pending_challenges": 0, "voided_markets": 0, "voided_challenges": 0,
        "escrows_holding": 0, "waiting_for_freeze": False, "financially_complete": True,
    }  # fmt: skip
    # exactly one entry, canonical, naming the community and nobody else
    (payload,) = entries_of(w, c.cid, "MODERATION_ACTION")
    assert set(payload) == {"case_id", "target_type", "target_id", "action", "reason_code"}
    assert (payload["target_type"], payload["target_id"], payload["action"], payload["reason_code"]) == (
        "COMMUNITY", str(c.cid), "REMOVE", "STAFF_CLOSURE")  # fmt: skip
    assert entries_of(w, c.cid, "COMMUNITY_CLOSED") == []  # owner closures only
    assert w.scalar("SELECT count(*) FROM log_entry WHERE community_id = %s", c.cid) == before + 1
    assert w.scalar("SELECT closed_at IS NOT NULL FROM community WHERE id = %s", c.cid)
    # the audit event (restricted): the staff reason and the same case id; the log carries neither staff nor reason
    audit = w.rows(
        "SELECT actor_kind, actor_id, reason, case_id, details FROM audit_event WHERE action = 'STAFF_COMMUNITY_CLOSED'"
    )
    assert len(audit) == 1 and audit[0][:4] == ("STAFF", staff.user_id, "Prohibited content.", payload["case_id"])
    assert audit[0][4]["log_index"] == str(before)
    raw = json.dumps(payload)
    assert str(staff.user_id) not in raw and "Prohibited" not in raw
    # members are told, privacy-safe: the title only, once each
    notes = w.rows("SELECT user_id, payload FROM notification WHERE kind = 'COMMUNITY_CLOSED' ORDER BY user_id")
    assert {u for u, _ in notes} == {m.user_id for m in (c.alice, c.bob, c.carol, c.dave, c.erin, c.frank)}
    assert all(set(p["params"]) == {"title"} and p["ref"]["type"] == "COMMUNITY" for _, p in notes)
    # the progress read: a moderator may read it, members and strangers get the route-hiding 404
    assert Staff(w, "MODERATOR").get(CLOSURE.format(c.cid)).json()["data"] == {
        k: v for k, v in data.items() if k != "audit_event_id"
    }
    assert c.bob.get(CLOSURE.format(c.cid)).status_code == 404
    assert Staff(w, "MODERATOR").post(CLOSURE.format(c.cid), {"reason": "x"}).status_code == 404  # operators only
    assert staff.get(CLOSURE.format(uuid4())).status_code == 404


def test_a_retry_appends_nothing_and_an_open_community_has_no_closure(b8world: World) -> None:
    w = b8world
    c = cast(w, fund=FUND)
    staff = Staff(w, "OPERATOR")
    assert staff.get(CLOSURE.format(c.cid)).status_code == 404  # not closed: nothing to report
    key = uuid4()
    first = staff_close(staff, c.cid, key=key)
    assert first.status_code == 200
    replay = staff_close(staff, c.cid, key=key)  # the lost response
    assert replay.status_code == 200 and replay.content == first.content and replay.headers["Idempotent-Replayed"]
    again = staff_close(staff, c.cid)  # another key, another operator session
    other = staff_close(Staff(w, "OPERATOR"), c.cid)
    assert again.status_code == other.status_code == 200
    assert (
        again.json()["data"]
        == first.json()["data"]
        == other.json()["data"] | {"audit_event_id": first.json()["data"]["audit_event_id"]} | {}
    )
    assert len(entries_of(w, c.cid, "MODERATION_ACTION")) == 1
    assert w.scalar("SELECT count(*) FROM audit_event WHERE action = 'STAFF_COMMUNITY_CLOSED'") == 1
    assert w.scalar("SELECT count(*) FROM notification WHERE kind = 'COMMUNITY_CLOSED'") == 6


def test_concurrent_closers_write_one_entry(b8world: World) -> None:
    w = b8world
    c = cast(w, fund=FUND)
    staffers = [Staff(w, "OPERATOR") for _ in range(3)]
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(lambda s: staff_close(s, c.cid), staffers))
    assert [r.status_code for r in results] == [200, 200, 200], [r.text for r in results]
    assert len(entries_of(w, c.cid, "MODERATION_ACTION")) == 1
    assert w.scalar("SELECT count(*) FROM notification WHERE kind = 'COMMUNITY_CLOSED'") == 6


def test_an_owner_closure_keeps_its_own_entry_and_is_not_a_staff_closure(b8world: World) -> None:
    from tests.api.test_b_communities import governance_close_api  # noqa: PLC0415

    w = b8world
    c = cast(w, fund=FUND)
    resp = governance_close_api(w, c.alice, c.cid)
    assert resp.status_code == 200, resp.text
    assert len(entries_of(w, c.cid, "COMMUNITY_CLOSED")) == 1 and entries_of(w, c.cid, "MODERATION_ACTION") == []
    assert w.scalar("SELECT count(*) FROM notification WHERE kind = 'COMMUNITY_CLOSED'") == 6
    staff = Staff(w, "OPERATOR")
    problem(staff_close(staff, c.cid), 409, "INVALID_STATE")  # already closed by its owner
    read = staff.get(CLOSURE.format(c.cid)).json()["data"]
    assert read["closed_by"] == "OWNER" and read["progress"]["financially_complete"] is True


def test_the_owner_is_still_refused_with_open_obligations_and_the_staff_may_close(b8world: World) -> None:
    from tests.api.test_b_communities import governance_close_api  # noqa: PLC0415

    w = b8world
    c = cast(w, fund=FUND)
    build_open(w, pair_of(c))
    problem(governance_close_api(w, c.alice, c.cid), 409, "INVALID_STATE")  # D60/D110 unchanged
    assert w.scalar("SELECT closed_at FROM community WHERE id = %s", c.cid) is None
    assert entries_of(w, c.cid, "COMMUNITY_CLOSED") == []
    assert staff_close(Staff(w), c.cid).status_code == 200
    assert progress(Staff(w), c.cid)["pending_challenges"] == 1


# --- the cascade -----------------------------------------------------------------------------------------------------


def test_the_cascade_voids_every_market_and_challenge_with_exact_refunds_and_linked_commitments(b8world: World) -> None:
    w = b8world
    c, items = build_world(w)
    staff = Staff(w, "OPERATOR")
    untouched(w, items)
    n_markets, n_challenges = len(items["markets"]), len(items["challenges"])
    assert (n_markets, n_challenges) == (8, 6)
    resp = staff_close(staff, c.cid)
    assert resp.status_code == 200, resp.text
    first = resp.json()["data"]
    assert first["progress"] | {"waiting_for_freeze": False} == {
        "pending_markets": 8, "pending_challenges": 6, "voided_markets": 0, "voided_challenges": 0,
        "escrows_holding": 14, "waiting_for_freeze": False, "financially_complete": False,
    }  # fmt: skip
    untouched(w, items)  # the closure itself touched no item (state machines §8.1)
    # partial processing: one market and one challenge, each in its own transaction, then retries of the same items
    some_market = items["markets"][("DISPUTED", "OPEN")][0]
    some_challenge = items["challenges"]["PROPOSED"]
    assert market_jobs._advance_one(w.pool, w.ctx, some_market.id, c.cid, True) == 1
    assert challenge_jobs._advance_one(w.pool, w.ctx, UUID(some_challenge), c.cid, True) == 1
    assert market_jobs._advance_one(w.pool, w.ctx, some_market.id, c.cid, True) == 0
    assert challenge_jobs._advance_one(w.pool, w.ctx, UUID(some_challenge), c.cid, True) == 0
    mid = progress(staff, c.cid)
    assert (mid["pending_markets"], mid["pending_challenges"], mid["voided_markets"], mid["voided_challenges"]) == (
        7, 5, 1, 1)  # fmt: skip
    assert mid["financially_complete"] is False and mid["escrows_holding"] == 12
    # the rest, in pages of one; then nothing is left
    while market_jobs.run_once(w.pool, w.ctx, strict_lock_order=True, limit=1) or challenge_jobs.run_once(
        w.pool, w.ctx, strict_lock_order=True, limit=1
    ):  # fmt: skip
        pass
    done = progress(staff, c.cid)
    assert done == {
        "pending_markets": 0, "pending_challenges": 0, "voided_markets": 8, "voided_challenges": 6,
        "escrows_holding": 0, "waiting_for_freeze": False, "financially_complete": True,
    }  # fmt: skip
    assert w.run_worker() == 0
    # exact refunds from independent figures; every member is whole
    for who in (c.bob, c.carol, c.dave):
        assert w.balance(who) == FUND
    assert w.scalar(f"SELECT coalesce(sum(balance), 0) FROM ledger_account WHERE kind IN {ESCROWS}") == 0
    assert w.scalar("SELECT count(*) FROM settlement") == 14
    for (state, vis), (m, lines) in items["markets"].items():
        row = settlement(w, m)
        assert (row["kind"], row["outcome"], row["void_cause"], row["scored"]) == (
            "EVENT_VOID", "CANCELLED", "COMMUNITY_CLOSED", False), (state, vis)  # fmt: skip
        assert row["total"] == sum(lines.values())
        if vis == "OPEN":
            verify_settled(w, m, outcome="CANCELLED", void_cause="COMMUNITY_CLOSED", amounts=lines)
        else:  # the lines of a names-hidden market are not in the log; the ledger pays each their own stake back
            got = dict(
                w.rows(
                    "SELECT sl.user_id, sl.amount FROM settlement_line sl"
                    " JOIN settlement s ON s.id = sl.settlement_id WHERE s.market_id = %s", m.id)
            )  # fmt: skip
            names = {mem.user_id: mem.name for mem in w.members.values()}
            assert {names[u]: a for u, a in got.items()} == lines, (state, vis)
    # challenges: exact lines, and the commitments recomputed with the library against the CLOSURE entry (D108/D117)
    for key, chid in items["challenges"].items():
        _, total, (pay_p, pay_o) = STATES[key]
        settled = verify_challenge_commitments(w, c.cid, chid, "MODERATION_ACTION", c.cid)
        assert (settled["outcome"], settled["decided_by"], settled["void_cause"]) == (
            "CANCELLED", "NONE", "COMMUNITY_CLOSED")  # fmt: skip
        assert (settled["payout_proposer"], settled["payout_opponent"]) == (str(pay_p), str(pay_o)), key
        assert w.scalar("SELECT total FROM settlement WHERE challenge_id = %s", UUID(chid)) == total
        assert [k for k, _ in ledger(w, chid)].count("REFUND") == 1
    hash_, payload = entry_of(w, c.cid, "MODERATION_ACTION", c.cid)
    assert payload["target_type"] == "COMMUNITY" and hash_
    w.assert_invariants()
    # the progress read and the closure record never carry a name, an id of a member, an item or a line
    blob = json.dumps(staff.get(CLOSURE.format(c.cid)).json()) + json.dumps(first)
    for needle in ("Alice", "Bob", "Carol", "Dave", "pmid", "cmid", "display_name", "email"):
        assert needle not in blob, needle
    assert not {str(m.user_id) for m in (c.alice, c.bob, c.carol, c.dave)} & set(blob.split('"'))
    for chid in items["challenges"].values():
        assert chid not in blob
    # the settlement view of a voided challenge names the closure entry
    view = c.bob.get(f"/api/v1/challenges/{items['challenges']['ACCEPTED']}/settlement").json()["data"]
    assert view["deciding_entry"]["entry_type"] == "MODERATION_ACTION" and view["deciding_entry"]["entry_hash"] == hash_


def test_two_workers_and_retries_void_each_item_exactly_once(b8world: World) -> None:
    w = b8world
    c, _items = build_world(w)
    staff_close(Staff(w), c.cid)
    with ThreadPoolExecutor(max_workers=2) as pool:
        counts = list(pool.map(lambda _: w.run_worker(), range(2)))
    assert sum(counts) == 14, counts
    assert w.scalar("SELECT count(*) FROM settlement") == 14
    assert w.scalar("SELECT count(*) FROM posting WHERE kind = 'REFUND'") == 14
    assert w.run_worker() == 0 and staff_close(Staff(w), c.cid).status_code == 200  # a retry after completion
    assert w.scalar("SELECT count(*) FROM settlement") == 14 and len(entries_of(w, c.cid, "MODERATION_ACTION")) == 1
    assert progress(Staff(w), c.cid)["financially_complete"] is True
    for who in (c.bob, c.carol, c.dave):
        assert w.balance(who) == FUND
    w.assert_invariants()


def test_a_closure_under_settlement_frozen_waits_and_completes_identically_after_the_lift(b8world: World) -> None:
    w = b8world
    c, items = build_world(w)
    staff = Staff(w, "OPERATOR")
    freeze_settlement(w)
    assert staff_close(staff, c.cid).status_code == 200  # the closure moves no YAP: not refused by a freeze
    assert w.run_worker() == 0
    untouched(w, items)
    stuck = progress(staff, c.cid)
    assert stuck["waiting_for_freeze"] is True and stuck["financially_complete"] is False
    assert (stuck["pending_markets"], stuck["pending_challenges"], stuck["escrows_holding"]) == (8, 6, 14)
    w.advance_clock(30 * 86400)  # every own deadline passes: closure still wins, only the freeze delays the voids
    assert w.run_worker() == 0 and w.scalar("SELECT count(*) FROM settlement") == 0
    lift_settlement(w)
    assert w.run_worker() == 14
    staff = Staff(w, "OPERATOR")  # the clock moved a month: a new session
    done = progress(staff, c.cid)
    assert done["financially_complete"] is True and done["waiting_for_freeze"] is False
    assert (done["voided_markets"], done["voided_challenges"]) == (8, 6)
    causes = w.rows("SELECT DISTINCT void_cause, outcome FROM settlement")
    assert causes == [("COMMUNITY_CLOSED", "CANCELLED")]
    for who in (c.bob, c.carol, c.dave):
        assert w.balance(who) == FUND
    for chid in items["challenges"].values():
        verify_challenge_commitments(w, c.cid, chid, "MODERATION_ACTION", c.cid)
    w.assert_invariants()


def test_a_crash_in_the_middle_of_the_cascade_loses_nothing_and_the_restart_completes_it(
    b8world: World, failpoint: Any
) -> None:
    w = b8world
    c = cast(w, fund=FUND)
    p = pair_of(c)
    chids = [build_disputed_arbiter(w, p), build_proposed(w, p)]
    m = make_market(w, c.alice, c.cid, close_in=30 * 86400)
    place(m, c.bob, "YES", 5 * YAP)
    staff = Staff(w, "OPERATOR")
    staff_close(staff, c.cid)
    # the market job runs first in a worker pass: a crash after the market's settlement row leaves nothing of it
    failpoint("market.settle.after_settlement=raise")
    with pytest.raises(FailpointError):
        w.run_worker()
    assert status(w, m) == "OPEN" and {status_of(w, chid) for chid in chids} == {"DISPUTED", "PROPOSED"}
    assert w.scalar("SELECT count(*) FROM settlement") == 0
    assert w.scalar("SELECT count(*) FROM posting WHERE kind = 'REFUND'") == 0
    assert progress(staff, c.cid)["financially_complete"] is False
    # a crash after a challenge's settlement row leaves nothing of the challenges; the market of that pass committed
    failpoint("challenge.settle.after_settlement=raise")
    with pytest.raises(FailpointError):
        w.run_worker()
    assert status(w, m) == "SETTLED" and {status_of(w, chid) for chid in chids} == {"DISPUTED", "PROPOSED"}
    assert w.scalar("SELECT count(*) FROM settlement") == 1
    assert w.scalar("SELECT count(*) FROM posting WHERE kind = 'REFUND'") == 1
    mid = progress(staff, c.cid)
    assert (mid["pending_markets"], mid["pending_challenges"], mid["financially_complete"]) == (0, 2, False)
    failpoint("")
    assert w.run_worker() == 2 and w.run_worker() == 0  # the restart: only the two challenges were left
    assert w.scalar("SELECT count(*) FROM posting WHERE kind = 'REFUND'") == 3
    assert progress(staff, c.cid)["financially_complete"] is True
    assert w.balance(c.bob) == FUND and w.balance(c.carol) == FUND
    for chid in chids:
        verify_challenge_commitments(w, c.cid, chid, "MODERATION_ACTION", c.cid)
    w.assert_invariants()


def test_member_actions_racing_the_closure_never_deadlock_and_every_amount_comes_back(b8world: World) -> None:
    w = b8world
    c = cast(w, fund=FUND)
    p = pair_of(c)
    market = make_market(w, c.alice, c.cid, close_in=30 * 86400)
    open_ch = str(
        create(w, p.proposer, p.cid, p.opponent, a=A, c=600_000, accept_in=86400, close_in=2 * 86400)["challenge_id"]
    )
    staff = Staff(w, "OPERATOR")
    base = deadlocks(w)
    start = threading.Barrier(5, timeout=30)

    def stake(who: Any, side: str, amount: int) -> int:
        start.wait()
        return int(predict(who, market.id, side, amount).status_code)

    def close() -> int:
        start.wait()
        return int(staff_close(staff, c.cid).status_code)

    def worker() -> int:
        start.wait()
        return int(w.run_worker())

    def accepting() -> int:
        start.wait()
        return int(accept(p.opponent, open_ch, 250_000, 416_666).status_code)

    with ThreadPoolExecutor(max_workers=5) as pool:
        futures = [
            pool.submit(stake, c.bob, "YES", 5 * YAP), pool.submit(stake, c.dave, "NO", 4 * YAP),
            pool.submit(close), pool.submit(accepting), pool.submit(worker),
        ]  # fmt: skip
        codes = [f.result() for f in futures]
    assert codes[2] == 200, codes
    http = [codes[0], codes[1], codes[3]]  # the two stakes and the acceptance (codes[4] is the worker's count)
    assert all(code in (200, 201, 409) for code in http), codes  # the losers get a documented conflict, never 5xx
    assert deadlocks(w) == base  # zero 40P01 (lock order held)
    w.run_worker()
    w.run_worker()
    assert status(w, market) == "SETTLED" and status_of(w, open_ch) in ("SETTLED", "EXPIRED")
    assert progress(staff, c.cid)["financially_complete"] is True
    for who in (c.bob, c.carol, c.dave):
        assert w.balance(who) == FUND
    w.assert_invariants()


def test_financially_complete_is_false_while_an_escrow_or_a_void_is_pending(b8world: World) -> None:
    w = b8world
    c = cast(w, fund=FUND)
    p = pair_of(c)
    chid = build_accepted(w, p)
    staff = Staff(w, "OPERATOR")
    staff_close(staff, c.cid)
    assert progress(staff, c.cid)["financially_complete"] is False
    assert w.run_worker() == 1
    after = progress(staff, c.cid)
    assert after["financially_complete"] is True and after["escrows_holding"] == 0
    assert status_of(w, chid) == "SETTLED"
