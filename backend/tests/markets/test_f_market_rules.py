"""Stream F market operations: authorization, validation, idempotency, the PE-2 precedence, freezes, concurrency
and the dispute path's refusals (M1.3 contracts §3.2, §8, §9, §11.3)."""

from __future__ import annotations

import threading
from typing import Any
from uuid import UUID, uuid4

import pytest

from tests.markets.test_f_market_flows import close, create_market, predict, propose
from tests.markets.world import DAY, YAP, Member, World, code, market_body
from yapbet.freeze import flags

pytestmark = pytest.mark.db


def _setup(w: World, **policy: Any) -> tuple[Member, Member, Member, Member, UUID]:
    alice, bob, carol = w.member("Alice"), w.member("Bob", fund=100 * YAP), w.member("Carol", fund=100 * YAP)
    dave = w.member("Dave")
    cid = w.community(alice, [bob, carol, dave], **policy)
    return alice, bob, carol, dave, cid


def _freeze(w: World, flag: flags.FreezeFlag) -> None:
    with w.tx() as tx:
        flags.raise_freeze(tx, {flag}, cause=flags.FreezeCause.MANUAL, reason="test freeze", set_by="test")


def _lift(w: World, flag: flags.FreezeFlag) -> None:
    """An operator lifts after a reserve PASS that started after the freeze (owner stands in for the gateway)."""
    w.owner.execute(
        """INSERT INTO yapbet.invariant_check_run (id, kind, started_at, finished_at, ok, result, cut_height,
                  chain_balance, mirror_balance, explained_low, explained_high, run_trigger)
           VALUES (%s, 'RESERVE', clock_timestamp(), clock_timestamp(), true, 'PASS', 1, 0, 0, 0, 0, 'SCHEDULED')""",
        (uuid4(),),
    )
    with w.tx() as tx:
        from tests.support.factories import create_staff  # noqa: PLC0415

        operator = create_staff(tx)
        flags.lift(tx, flag, actor_user_id=operator, reason="reserve PASS after the freeze")


# --- createMarket ------------------------------------------------------------------------------------------------------


def test_create_market_authz_validation_and_idempotency(world: World) -> None:
    w = world
    alice, _bob, _carol, dave, cid = _setup(w)
    outsider = w.member("Olga")
    url = f"/api/v1/communities/{cid}/markets"
    body = market_body(w, cid, reviewer=dave)

    unknown = outsider.post(f"/api/v1/communities/{uuid4()}/markets", body)
    hidden = outsider.post(url, body)
    assert hidden.status_code == unknown.status_code == 404
    strip = ("request_id", "instance", "server_time")
    assert {k: v for k, v in hidden.json().items() if k not in strip} == {
        k: v for k, v in unknown.json().items() if k not in strip
    }
    assert alice.client.post(url, json=body).status_code == 403  # no CSRF/Origin: CSRF_FAILED
    anonymous = w.member("Anon").client
    anonymous.cookies.clear()
    assert anonymous.post(url, json=body).status_code == 401

    no_key = alice.client.post(url, json=body, headers=alice.session.write_headers())
    assert no_key.status_code == 400 and code(no_key) == "IDEMPOTENCY_KEY_REQUIRED"

    cases = [
        ({"close_at": market_body(w, cid, close_in=60)["close_at"]}, "/close_at", "TOO_EARLY"),
        # M1.6 stream A lifted the M1.3 refusals of visibility and subject; the subject rules are field rules now
        ({"subject_member_id": w.member_id(cid, alice)}, "/subject_member_id", "MUST_DIFFER"),
        ({"resolver_member_id": str(uuid4())}, "/resolver_member_id", "NOT_A_MEMBER"),
        ({"resolver_member_id": w.member_id(cid, dave)}, "/reviewer_member_id", "MUST_DIFFER"),
        ({"question": "short"}, "/question", "TOO_SHORT"),
        ({"close_at": "2027-01-01T00:00:00+01:00"}, "/close_at", "INVALID_FORMAT"),
        ({"surprise": 1}, "/surprise", "UNKNOWN_FIELD"),
    ]
    for change, pointer, field_code in cases:
        resp = alice.post(url, {**body, **change})
        assert resp.status_code == 400 and code(resp) == "VALIDATION_FAILED", (change, resp.text)
        assert {"pointer": pointer, "code": field_code} in [
            {k: e[k] for k in ("pointer", "code")} for e in resp.json()["errors"]
        ], (change, resp.text)
    assert w.scalar("SELECT count(*) FROM market") == 0

    key = uuid4()
    first = alice.post(url, body, key=key)
    assert first.status_code == 201
    replay = alice.post(url, body, key=key)
    assert replay.status_code == 201 and replay.content == first.content
    assert replay.headers["Idempotent-Replayed"] == "true"
    reused = alice.post(url, {**body, "question": "Another question entirely?"}, key=key)
    assert reused.status_code == 422 and code(reused) == "IDEMPOTENCY_KEY_REUSED"
    assert w.scalar("SELECT count(*) FROM market") == 1
    m = first.json()["data"]
    assert m["creator"]["is_me"] and m["resolver"]["member_id"] == w.member_id(cid, alice)
    assert (
        w.scalar("SELECT count(*) FROM ledger_account WHERE kind = 'MARKET_ESCROW' AND market_id = %s", m["market_id"])
        == 1
    )
    rules_hash = w.scalar(
        "SELECT payload FROM log_entry WHERE entry_type = 'MARKET_OPENED' AND source_id = %s", m["market_id"]
    )
    assert m["rules"]["rules_hash"].encode() in bytes(rules_hash)


def test_create_market_needs_two_active_members(world: World) -> None:
    w = world
    alice = w.member("Alice")
    cid = w.community(alice, [])
    resp = alice.post(f"/api/v1/communities/{cid}/markets", market_body(w, cid))
    assert resp.status_code == 422 and code(resp) == "COMMUNITY_TOO_SMALL"


# --- reads -------------------------------------------------------------------------------------------------------------


def test_reads_are_member_only_and_list_views(world: World) -> None:
    w = world
    alice, bob, carol, _dave, cid = _setup(w)
    outsider = w.member("Olga")
    market = create_market(w, alice, cid)
    mid = market["market_id"]
    assert predict(bob, mid, "YES", 2 * YAP).status_code == 201
    for path in (
        f"/api/v1/markets/{mid}",
        f"/api/v1/markets/{mid}/predictions",
        f"/api/v1/markets/{mid}/settlement",
        f"/api/v1/markets/{mid}/dispute",
        f"/api/v1/communities/{cid}/markets",
    ):
        assert outsider.get(path).status_code == 404, path
    assert bob.get("/api/v1/markets/not-a-uuid").status_code == 404
    assert bob.get(f"/api/v1/markets/{mid}/dispute").status_code == 404  # no dispute yet
    rows = carol.get(f"/api/v1/markets/{mid}/predictions").json()
    assert rows["visibility"] == "OPEN" and rows["next_cursor"] is None
    assert [(r["member"]["cmid"], r["side"], r["stake"]) for r in rows["data"]] == [
        (w.cmid(cid, bob), "YES", "2000000")
    ]
    assert carol.get(f"/api/v1/markets/{mid}/settlement").json()["data"] == {
        "state": "NOT_SETTLED",
        "item_status": "OPEN",
    }
    view = bob.get(f"/api/v1/markets/{mid}").json()["data"]
    assert view["pool"]["yes_total"] == "2000000" and view["my_position"]["total_stake"] == "2000000"
    assert view["my_position"]["predictions"][0]["receipt_id"]
    assert "PREDICT" in view["actions"]
    assert [x["market_id"] for x in bob.get(f"/api/v1/communities/{cid}/markets").json()["data"]] == [mid]
    assert bob.get(f"/api/v1/communities/{cid}/markets", view="MINE").json()["data"][0]["market_id"] == mid
    assert carol.get(f"/api/v1/communities/{cid}/markets", view="MINE").json()["data"] == []
    assert bob.get(f"/api/v1/communities/{cid}/markets", view="RESOLVED").json()["data"] == []
    assert code(bob.get(f"/api/v1/communities/{cid}/markets", cursor="abc")) == "INVALID_CURSOR"
    assert code(bob.get(f"/api/v1/communities/{cid}/markets", sort="x")) == "VALIDATION_FAILED"


# --- placePrediction ---------------------------------------------------------------------------------------------------


def test_place_prediction_refusals_follow_pe2_and_post_nothing(world: World) -> None:
    w = world
    alice, bob, carol, dave, cid = _setup(w, stake_cap=50 * YAP)
    market = create_market(w, alice, cid)
    mid = market["market_id"]
    poor = w.member("Pat", fund=2 * YAP)
    w.join(cid, poor)

    def refused(m: Member, body: dict[str, Any], status: int, expected: str) -> None:
        before = w.scalar("SELECT count(*) FROM posting")
        resp = m.post(f"/api/v1/markets/{mid}/predictions", {"influence_declaration": "NO", **body})  # D76
        assert resp.status_code == status and code(resp) == expected, resp.text
        assert w.scalar("SELECT count(*) FROM posting") == before

    refused(alice, {"side": "YES", "stake": str(YAP)}, 403, "RESOLVER_CANNOT_PREDICT")
    refused(bob, {"side": "YES", "stake": str(YAP), "probability": 100}, 400, "VALIDATION_FAILED")  # M1.6: 1..99
    refused(bob, {"side": "YES", "stake": 1000000}, 400, "VALIDATION_FAILED")  # a JSON number, not a yip string
    refused(bob, {"side": "YES", "stake": "999999"}, 422, "BELOW_MIN_STAKE")
    refused(bob, {"side": "YES", "stake": str(51 * YAP)}, 422, "OVER_STAKE_CAP")
    refused(poor, {"side": "YES", "stake": str(3 * YAP)}, 422, "INSUFFICIENT_BALANCE")
    assert predict(bob, mid, "YES", 30 * YAP).status_code == 201
    refused(bob, {"side": "NO", "stake": str(YAP)}, 422, "OTHER_SIDE")
    over = predict(bob, mid, "YES", 21 * YAP)
    assert code(over) == "OVER_STAKE_CAP" and over.json()["params"]["max_additional_stake"] == str(20 * YAP)
    ok = predict(bob, mid, "YES", 20 * YAP)  # exactly at the cap
    assert ok.status_code == 201 and ok.json()["data"]["position_total"] == str(50 * YAP)
    assert ok.json()["data"]["balance"]["available"] == str(50 * YAP)
    assert ok.json()["data"]["balance"]["locked"] == str(50 * YAP)
    _freeze(w, flags.FreezeFlag.EXPOSURE_FROZEN)
    refused(carol, {"side": "NO", "stake": str(YAP)}, 503, "RESERVE_FROZEN")
    assert dave.get(f"/api/v1/markets/{mid}").status_code == 200  # reads continue


def test_two_concurrent_predictions_against_one_balance(world: World) -> None:
    """One member, two markets, two tabs, each staking 7 of 10 YAP at the same moment: exactly one is accepted,
    the other gets INSUFFICIENT_BALANCE; the balance never goes negative (state machines §8.2, LED-15)."""
    w = world
    alice, bob, _carol, _dave, cid = _setup(w)
    poor = w.member("Pat", fund=10 * YAP)
    w.join(cid, poor)
    m1, m2 = create_market(w, alice, cid)["market_id"], create_market(w, bob, cid)["market_id"]
    tabs = [poor, w.second_client(poor)]
    barrier = threading.Barrier(2)
    results: list[Any] = [None, None]

    def go(i: int, mid: str) -> None:
        barrier.wait()
        results[i] = predict(tabs[i], mid, "YES", 7 * YAP)

    threads = [threading.Thread(target=go, args=(i, mid)) for i, mid in enumerate((m1, m2))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    statuses = sorted((r.status_code, code(r) if r.status_code != 201 else "") for r in results)
    assert statuses == [(201, ""), (422, "INSUFFICIENT_BALANCE")]
    assert w.balance(poor) == 3 * YAP
    assert w.scalar("SELECT count(*) FROM prediction WHERE user_id = %s", poor.user_id) == 1


# --- resolution and dispute ------------------------------------------------------------------------------------------


def test_propose_resolution_rules(world: World) -> None:
    w = world
    alice, bob, carol, _dave, cid = _setup(w)
    market = create_market(w, alice, cid)
    mid = market["market_id"]
    assert predict(bob, mid, "YES", 2 * YAP).status_code == 201
    early = propose(alice, mid, "YES")
    assert early.status_code == 409 and code(early) == "INVALID_STATE"
    close(w, market)
    assert code(propose(carol, mid, "YES")) == "NOT_ELIGIBLE"
    url = f"/api/v1/markets/{mid}/resolution"
    for body, pointer in (
        ({"outcome": "YES", "evidence": []}, "/evidence"),
        ({"outcome": "YES", "evidence": [{"kind": "IMAGE", "upload_id": str(uuid4())}]}, "/evidence/0/kind"),
        ({"outcome": "YES", "evidence": [{"kind": "LINK", "url": "ftp://x.org"}]}, "/evidence/0/url"),
        ({"outcome": "YES", "evidence": [{"kind": "LINK", "url": "https://u:p@x.org"}]}, "/evidence/0/url"),
        (
            {
                "outcome": "YES",
                "evidence": [{"kind": "NOTE", "text": "ok"}],
                "event_time": "2099-01-01T00:00:00Z",
            },  # M1.8: accepted, but not after close_at
            "/event_time",
        ),
        ({"outcome": "YES", "evidence": [{"kind": "NOTE", "text": "ok"}], "note": "hi"}, "/note"),
    ):
        resp = alice.post(url, body)
        assert resp.status_code == 400 and resp.json()["errors"][0]["pointer"] == pointer, resp.text
    ok = alice.post(
        url,
        {
            "outcome": "YES",
            "evidence": [
                {"kind": "LINK", "url": "https://example.org/r"},
                {"kind": "NOTE", "text": "Confirmed on stage."},
            ],
        },
    )
    assert ok.status_code == 201, ok.text
    res = ok.json()["data"]["resolution"]
    assert [e["kind"] for e in res["evidence"]] == ["LINK", "NOTE"] and res["proposer_role"] == "RESOLVER"
    logged = w.rows("SELECT payload FROM log_entry WHERE entry_type = 'RESOLUTION_PROPOSED'")
    assert all(e["content_hash"].encode() in bytes(logged[0][0]) for e in res["evidence"])
    assert code(propose(alice, mid, "NO")) == "INVALID_STATE"


def test_dispute_refusals_window_and_no_decider(world: World) -> None:
    w = world
    alice, bob, carol, dave, cid = _setup(w)
    erin = w.member("Erin")
    market = create_market(w, alice, cid, reviewer=dave)
    mid = market["market_id"]
    no_reviewer = create_market(w, alice, cid)["market_id"]
    third = create_market(w, alice, cid)["market_id"]  # no named reviewer either: disputed below (D107)
    for m in (mid, no_reviewer, third):
        assert predict(bob, m, "YES", 2 * YAP).status_code == 201
        assert predict(carol, m, "NO", 2 * YAP).status_code == 201
    w.advance_clock(21 * 60)
    w.run_worker()
    for m in (mid, no_reviewer, third):
        assert propose(alice, m, "NO").status_code == 201
    claim = {"ground": "WRONG_OUTCOME", "reason": "It was YES."}
    assert code(alice.post(f"/api/v1/markets/{mid}/disputes", claim)) == "NOT_ELIGIBLE"  # the proposer
    assert code(dave.post(f"/api/v1/markets/{mid}/disputes", claim)) == "NOT_PARTICIPANT"
    assert erin.post(f"/api/v1/markets/{mid}/disputes", claim).status_code == 404  # not a member
    bad = bob.post(f"/api/v1/markets/{mid}/disputes", {"ground": "MAYBE", "reason": "x"})
    assert bad.status_code == 400
    before = w.scalar("SELECT count(*) FROM dispute")
    # D107: a market without a named reviewer still supports disputes. Only Dave is eligible to vote (the proposer
    # and both stakers are not), fewer than two: the dispute has no decider step and the next cycle voids the market
    none = bob.post(f"/api/v1/markets/{third}/disputes", claim)
    assert none.status_code == 201, none.text
    assert w.scalar("SELECT count(*) FROM dispute") == before + 1
    assert w.scalar("SELECT decider_step FROM dispute WHERE market_id = %s", third) is None
    assert w.scalar("SELECT status FROM market WHERE id = %s", third) == "DISPUTED"
    w.run_worker()
    assert w.scalar("SELECT status FROM market WHERE id = %s", third) == "SETTLED"
    assert w.scalar("SELECT void_cause FROM settlement WHERE market_id = %s", third) == "NO_ELIGIBLE_REVIEWER"
    assert w.postings(market_id=UUID(third))[-1] == ("REFUND", {"escrow": -4 * YAP, "Bob": 2 * YAP, "Carol": 2 * YAP})
    assert w.scalar("SELECT status FROM market WHERE id = %s", no_reviewer) == "PROPOSED"
    assert bob.post(f"/api/v1/markets/{mid}/disputes", claim).status_code == 201
    again = bob.post(f"/api/v1/markets/{mid}/disputes", claim)
    assert again.status_code == 409 and code(again) == "ALREADY_CLAIMANT"
    # carol cannot decide (not the named reviewer); decision field rules; then the window of the other market
    decision = f"/api/v1/markets/{mid}/dispute/decision"
    assert code(carol.post(decision, {"decision": "CONFIRM", "reason": "ok"})) == "NOT_ELIGIBLE"
    assert code(alice.post(decision, {"decision": "CONFIRM", "reason": "ok"})) == "NOT_ELIGIBLE"
    for body, pointer, field_code in (
        ({"decision": "CHANGE", "reason": "x"}, "/outcome", "REQUIRED"),
        ({"decision": "CHANGE", "outcome": "NO", "reason": "x"}, "/outcome", "MUST_DIFFER"),
        ({"decision": "CONFIRM", "outcome": "YES", "reason": "x"}, "/outcome", "NOT_ALLOWED"),
    ):
        resp = dave.post(decision, body)
        assert resp.status_code == 400 and resp.json()["errors"][0] == {
            **resp.json()["errors"][0],
            "pointer": pointer,
            "code": field_code,
        }
    w.advance_clock(DAY)
    late = carol.post(f"/api/v1/markets/{no_reviewer}/disputes", claim)
    assert late.status_code == 409 and code(late) == "DISPUTE_WINDOW_CLOSED"
    assert w.scalar("SELECT status FROM market WHERE id = %s", no_reviewer) == "SETTLED"  # by that request's advance
    assert w.postings(market_id=UUID(no_reviewer))[-1] == ("SETTLEMENT", {"escrow": -4 * YAP, "Carol": 4 * YAP})
    # the disputed market does not settle at the window end; the reviewer decides INVALID: event void
    w.run_worker()
    assert w.scalar("SELECT status FROM market WHERE id = %s", mid) == "DISPUTED"
    ok = dave.post(decision, {"decision": "INVALID", "reason": "The question was ambiguous."})
    assert ok.status_code == 200, ok.text
    assert w.postings(market_id=UUID(mid))[-1] == ("REFUND", {"escrow": -4 * YAP, "Bob": 2 * YAP, "Carol": 2 * YAP})


def test_settlement_frozen_refuses_the_decision_and_it_settles_unchanged_after_the_lift(world: World) -> None:
    w = world
    alice, bob, carol, dave, cid = _setup(w)
    market = create_market(w, alice, cid, reviewer=dave)
    mid = market["market_id"]
    assert predict(bob, mid, "YES", 3 * YAP).status_code == 201
    assert predict(carol, mid, "NO", 1 * YAP).status_code == 201
    close(w, market)
    assert propose(alice, mid, "NO").status_code == 201
    assert bob.post(f"/api/v1/markets/{mid}/disputes", {"ground": "OTHER", "reason": "YES."}).status_code == 201
    _freeze(w, flags.FreezeFlag.SETTLEMENT_FROZEN)
    key = uuid4()
    body = {"decision": "CHANGE", "outcome": "YES", "reason": "The source says YES."}
    frozen = dave.post(f"/api/v1/markets/{mid}/dispute/decision", body, key=key)
    assert frozen.status_code == 503 and code(frozen) == "SETTLEMENT_FROZEN"
    assert w.scalar("SELECT count(*) FROM dispute_verdict") == 0
    assert w.scalar("SELECT status FROM market WHERE id = %s", mid) == "DISPUTED"
    _lift(w, flags.FreezeFlag.SETTLEMENT_FROZEN)
    ok = dave.post(f"/api/v1/markets/{mid}/dispute/decision", body, key=key)
    assert ok.status_code == 200, ok.text
    assert w.postings(market_id=UUID(mid))[-1] == ("SETTLEMENT", {"escrow": -4 * YAP, "Bob": 4 * YAP})


def test_settlement_frozen_stops_the_worker_until_the_lift(world: World) -> None:
    w = world
    alice, bob, carol, _dave, cid = _setup(w)
    market = create_market(w, alice, cid)
    mid = market["market_id"]
    assert predict(bob, mid, "YES", 3 * YAP).status_code == 201
    assert predict(carol, mid, "NO", 1 * YAP).status_code == 201
    close(w, market)
    assert propose(alice, mid, "YES").status_code == 201
    _freeze(w, flags.FreezeFlag.SETTLEMENT_FROZEN)
    w.advance_clock(DAY)
    assert w.run_worker() == 0
    assert w.scalar("SELECT status FROM market WHERE id = %s", mid) == "PROPOSED"
    # a request that does not document SETTLEMENT_FROZEN continues on the unsettled item
    assert bob.get(f"/api/v1/markets/{mid}").json()["data"]["status"] == "PROPOSED"
    _lift(w, flags.FreezeFlag.SETTLEMENT_FROZEN)
    assert w.run_worker() == 1
    assert w.postings(market_id=UUID(mid))[-1] == ("SETTLEMENT", {"escrow": -4 * YAP, "Bob": 4 * YAP})


def test_member_ids_match_stream_e_construction(world: World) -> None:
    """One member, one ``MemberRef`` across E's and F's responses: both use ``evidence.ids`` (M1.3 integration), and
    the value is the documented construction recomputed here independently."""
    w = world
    alice, bob = w.member("Alice"), w.member("Bob")
    cid = w.community(alice, [bob])
    communities = pytest.importorskip("yapbet.communities.service")
    import hashlib  # noqa: PLC0415
    from uuid import UUID  # noqa: PLC0415

    from yapbet.evidence import ids  # noqa: PLC0415
    from yapbet.resolution.common import avatar_hue_of, member_id_of  # noqa: PLC0415

    c = w.cmid(cid, bob)
    digest = hashlib.sha256(b"yapbet/v1/member-id" + c.encode("ascii")).digest()
    assert ids.member_id_of(c) == UUID(bytes=digest[:16], version=8)
    hue = int.from_bytes(hashlib.sha256(b"yapbet/v1/avatar-hue" + c.encode("ascii")).digest()[:2]) % 360
    assert ids.avatar_hue_of(c) == hue
    assert member_id_of(c) == communities.member_id(c)
    assert avatar_hue_of(c) == communities.avatar_hue(c)
    view = alice.post(f"/api/v1/communities/{cid}/markets", market_body(w, cid, resolver=bob)).json()["data"]
    assert view["resolver"]["member_id"] == str(communities.member_id(c))
