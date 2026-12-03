"""M1.7 integration (stream G): what no single stream could test — the receipts of every path across the streams' modules
(contracts §7.2, O1), the cooldown's counted endings (§5.1, SEC-CH4), the accept/withdraw race, the ``actions`` of the
read model against the mounted operations for every state and role, and the activity feed of challenge events (§7.3)."""

from __future__ import annotations

from typing import Any
from uuid import UUID, uuid5

import pytest

from tests.challenges.a_support import post, setup
from tests.challenges.b_support import cancel_consent, decline, receipts_of, status_of, withdraw
from tests.challenges.c_support import decide, disagree
from tests.challenges.support import (
    Pair,
    Scenario,
    accept,
    accepted,
    closed,
    create,
    matched,
    open_dispute,
    pair,
    propose,
)
from tests.communities.b_support import wait_for_lock_waiter
from tests.markets.a_support import hold_open, in_thread
from tests.markets.world import YAP, World
from yapbet.api.routes import ROUTERS
from yapbet.challenges import exits, lifecycle

pytestmark = pytest.mark.db

A, C, F = 1_000_000, 600_000, 250_000
DAY = 86400


# --- receipts: exactly the table of contracts §7.2, no duplicate, no gap --------------------------------------------------


def _receipt_labels(w: World, p: Pair, chid: str) -> list[tuple[str, str]]:
    """``(member name, what the receipt is for)`` of every CHALLENGE receipt of the challenge, sorted."""
    cid = UUID(chid)
    resolution = w.scalar("SELECT id FROM resolution WHERE challenge_id = %s", chid)
    dispute = w.scalar("SELECT id FROM dispute WHERE challenge_id = %s", chid)
    named = {cid: "create/accept", **{uuid5(cid, x): x for x in
             ("decline", "withdraw", "released", "accept-released", "cancel-consent", "settled", "confirm", "decide")}}  # fmt: skip
    if resolution is not None:
        named[UUID(str(resolution))] = "propose"
    if dispute is not None:
        named[UUID(str(dispute))] = "disagree"
    who = {p.proposer.user_id: "proposer", p.opponent.user_id: "opponent", p.third.user_id: "arbiter"}
    out = [(who[r["user_id"]], named[r["source_id"]]) for r in receipts_of(w, chid)]
    assert len(out) == len(set(out)), f"duplicate receipt in {sorted(out)}"  # also guaranteed by UNIQUE
    return sorted(out)


BOTH_SETTLED = [("opponent", "settled"), ("proposer", "settled")]
# the opponent's is the acceptance receipt; the proposer's ``accept-released`` is the release of a − A (O1; here a − A > 0)
CREATED = [("proposer", "create/accept"), ("opponent", "create/accept"), ("proposer", "accept-released")]


def _expect(*items: tuple[str, str]) -> list[tuple[str, str]]:
    return sorted(items)


def _replay_everything(w: World) -> None:
    assert w.run_worker() == 0  # a duplicate worker run changes nothing and issues nothing


def test_receipts_of_every_path_are_exactly_the_contract_table(world: World) -> None:
    w = world
    p = pair(w)

    # H3 decline: the opponent's action, the proposer's release; the creation receipt only
    c = str(create(w, p.proposer, p.cid, p.opponent, a=A, c=C)["challenge_id"])
    assert decline(p.opponent, c).status_code == 200
    assert _receipt_labels(w, p, c) == _expect(("proposer", "create/accept"), ("opponent", "decline"),
                                               ("proposer", "released"))  # fmt: skip

    # H4 withdraw: the proposer's withdraw receipt covers the release
    c = str(create(w, p.proposer, p.cid, p.opponent, a=A, c=C)["challenge_id"])
    assert withdraw(p.proposer, c).status_code == 200
    assert _receipt_labels(w, p, c) == _expect(("proposer", "create/accept"), ("proposer", "withdraw"))

    # H5 expiry (time): the proposer's release receipt, nothing for the opponent (the other direction of the pair, so
    # that the two counted endings above and here do not start the cooldown of SEC-CH4)
    back = Pair(w, p.cid, p.owner, p.opponent, p.proposer, p.third)
    c = str(create(w, back.proposer, back.cid, back.opponent, a=A, c=C)["challenge_id"])
    w.advance_clock(3600 + 1)
    assert w.run_worker() == 1
    assert _receipt_labels(w, back, c) == _expect(("proposer", "create/accept"), ("proposer", "released"))
    _replay_everything(w)

    # H6 mutual cancel: the first consent has NO receipt (no log entry); the completing consent and both refunds do
    s = accepted(p, a=A, c=C, f=F)
    assert cancel_consent(p.proposer, s.chid).status_code == 200
    assert _receipt_labels(w, p, s.chid) == _expect(*CREATED)
    assert cancel_consent(p.opponent, s.chid).status_code == 200
    assert status_of(w, s.chid) == "CANCELLED_MUTUAL"
    assert _receipt_labels(w, p, s.chid) == _expect(*CREATED, ("opponent", "cancel-consent"), *BOTH_SETTLED)

    # H7 close alone: no receipt; H8 propose: the proposing party's receipt (source = resolution.id)
    s = closed(p, a=A, c=C, f=F)
    assert _receipt_labels(w, p, s.chid) == _expect(*CREATED)
    assert propose(p.proposer, s.chid, "YES").status_code == 200
    assert _receipt_labels(w, p, s.chid) == _expect(*CREATED, ("proposer", "propose"))
    # H10 confirm: the confirming party and both settlement receipts
    assert w.second_client(p.opponent).post(f"/api/v1/challenges/{s.chid}/confirmation").status_code == 200
    assert _receipt_labels(w, p, s.chid) == _expect(*CREATED, ("proposer", "propose"), ("opponent", "confirm"),
                                                    *BOTH_SETTLED)  # fmt: skip

    # H11 (time): the proposal's receipt and both settlement receipts
    s = closed(p, a=A, c=C, f=F)
    assert propose(p.opponent, s.chid, "NO").status_code == 200
    w.advance_clock(2 * DAY + 1)
    assert w.run_worker() == 1
    assert _receipt_labels(w, p, s.chid) == _expect(*CREATED, ("opponent", "propose"), *BOTH_SETTLED)

    # H12 disagree (source = dispute.id), then H14 decide: the arbiter's receipt and both settlement receipts
    s = closed(p, a=A, c=C, f=F, arbiter=p.third)
    assert propose(p.proposer, s.chid, "YES").status_code == 200
    assert disagree(p.opponent, s.chid).status_code == 200
    assert _receipt_labels(w, p, s.chid) == _expect(*CREATED, ("proposer", "propose"), ("opponent", "disagree"))
    assert decide(p.third, s.chid, "CONFIRM").status_code == 200
    assert _receipt_labels(w, p, s.chid) == _expect(*CREATED, ("proposer", "propose"), ("opponent", "disagree"),
                                                    ("arbiter", "decide"), *BOTH_SETTLED)  # fmt: skip

    # H15 (time): the dispute ends as a void without the arbiter's receipt
    s = closed(p, a=A, c=C, f=F, arbiter=p.third)
    assert propose(p.proposer, s.chid, "YES").status_code == 200
    open_dispute(p, s.chid, disputer=p.opponent)
    w.advance_clock(3 * DAY + 60)
    assert w.run_worker() == 1
    assert _receipt_labels(w, p, s.chid) == _expect(*CREATED, ("proposer", "propose"), ("opponent", "disagree"),
                                                    *BOTH_SETTLED)  # fmt: skip

    # H9 (time, last: it moves the clock 14 days, past the sessions): both parties' settlement receipt, nothing else
    s = closed(p, a=A, c=C, f=F)
    w.advance_clock(14 * DAY + 1)
    assert w.run_worker() == 1
    assert _receipt_labels(w, p, s.chid) == _expect(*CREATED, *BOTH_SETTLED)
    _replay_everything(w)


def test_the_acceptance_release_receipt_goes_to_the_proposer_only_when_yap_moved_and_is_idempotent(
    world: World,
) -> None:
    w = world
    p = pair(w)
    # partial acceptance: a − A > 0 moves back to the proposer, who gets a private receipt for it
    s = accepted(p, a=A, c=C, f=F)
    assert s.a_matched < A
    assert _receipt_labels(w, p, s.chid) == _expect(*CREATED)
    rows = [r for r in receipts_of(w, s.chid) if r["source_id"] == uuid5(UUID(s.chid), "accept-released")]
    assert [r["user_id"] for r in rows] == [p.proposer.user_id]  # nobody else sees or holds it
    # a worker run issues nothing new (the issuer skips an existing receipt: UNIQUE per user and source)
    _replay_everything(w)
    assert _receipt_labels(w, p, s.chid) == _expect(*CREATED)
    # full acceptance: nothing is released, so no such receipt
    full = accepted(p, a=A, c=C, f=C)
    assert full.a_matched == A
    assert _receipt_labels(w, p, full.chid) == _expect(("proposer", "create/accept"), ("opponent", "create/accept"))


# --- cooldown (SEC-CH4): DECLINED and EXPIRED count, WITHDRAWN and CANCELLED_MUTUAL do not -----------------------------


def _ends(w: World, kind: str, proposer: Any, cid: UUID, opponent: Any) -> None:
    """One challenge of the pair that ends as ``kind``."""
    if kind == "EXPIRED":
        c = post(proposer, w, cid, opponent, accept_in=1000, close_in=2000).json()["data"]["challenge_id"]
        w.advance_clock(1001)
        assert w.run_worker() >= 1
    elif kind == "DECLINED":
        c = post(proposer, w, cid, opponent).json()["data"]["challenge_id"]
        assert decline(opponent, c).status_code == 200
    elif kind == "WITHDRAWN":
        c = post(proposer, w, cid, opponent).json()["data"]["challenge_id"]
        assert withdraw(proposer, c).status_code == 200
    else:
        c = post(proposer, w, cid, opponent).json()["data"]["challenge_id"]
        assert accept(opponent, c, YAP, YAP).status_code == 200
        assert cancel_consent(proposer, c).status_code == 200
        assert cancel_consent(opponent, c).status_code == 200
    assert status_of(w, c) == kind


@pytest.mark.parametrize(
    ("first", "second", "cooldown"),
    [
        ("DECLINED", "DECLINED", True),
        ("DECLINED", "EXPIRED", True),
        ("EXPIRED", "EXPIRED", True),
        ("WITHDRAWN", "WITHDRAWN", False),
        ("CANCELLED_MUTUAL", "CANCELLED_MUTUAL", False),
        ("WITHDRAWN", "CANCELLED_MUTUAL", False),
        ("DECLINED", "WITHDRAWN", False),  # one counted ending is not two
        ("EXPIRED", "CANCELLED_MUTUAL", False),
    ],
)
def test_the_cooldown_counts_declined_and_expired_endings_only(
    world: World, first: str, second: str, cooldown: bool
) -> None:
    w = world
    (_alice, bob, carol, *_), cid = setup(w)
    _ends(w, first, bob, cid, carol)
    _ends(w, second, bob, cid, carol)
    resp = post(bob, w, cid, carol)
    if cooldown:
        assert resp.status_code == 403 and resp.json()["code"] == "NOT_ELIGIBLE"
    else:
        assert resp.status_code == 201, resp.text


# --- accept vs withdraw: the first lock wins, the other is queued behind it (proof of waiting) --------------------------


def test_withdraw_vs_accept_both_orders_with_proof_of_waiting(world: World) -> None:
    w = world
    p = pair(w)
    first = str(create(w, p.proposer, p.cid, p.opponent, a=A, c=C)["challenge_id"])
    second = str(create(w, p.proposer, p.cid, p.opponent, a=A, c=C)["challenge_id"])
    # order 1: the withdrawal holds the challenge lock and commits first; the accept waits and is refused
    release, t, out = hold_open(
        w, lambda tx: exits.withdraw(tx, w.ctx, challenge_id=UUID(first), user_id=p.proposer.user_id)
    )
    assert not isinstance(out[0], Exception), out
    th, res = in_thread(lambda: accept(p.opponent, first, F, matched(A, C, F)))
    wait_for_lock_waiter(w.db)
    release.set()
    t.join()
    th.join()
    assert (res[0].status_code, res[0].json()["code"]) == (409, "INVALID_STATE")
    assert status_of(w, first) == "WITHDRAWN"
    assert w.scalar("SELECT balance FROM ledger_account WHERE kind = 'CHALLENGE_ESCROW' AND challenge_id = %s",
                    UUID(first)) == 0  # fmt: skip
    # order 2: the accept commits first; the withdrawal waits and is refused
    release, t, out = hold_open(
        w,
        lambda tx: lifecycle.accept(
            tx,
            w.ctx,
            challenge_id=UUID(second),
            user_id=p.opponent.user_id,
            f=F,
            terms_version=1,
            matched_stake=matched(A, C, F),
        ),
    )
    assert not isinstance(out[0], Exception), out
    th, res = in_thread(lambda: withdraw(p.proposer, second))
    wait_for_lock_waiter(w.db)
    release.set()
    t.join()
    th.join()
    assert (res[0].status_code, res[0].json()["code"]) == (409, "INVALID_STATE")
    assert status_of(w, second) == "ACCEPTED"
    assert _receipt_labels(w, p, first) == _expect(("proposer", "create/accept"), ("proposer", "withdraw"))


# --- the read model's ``actions`` against the mounted operations -----------------------------------------------------------

ACTION_ROUTE = {
    "ACCEPT": "acceptance",
    "DECLINE": "decline",
    "WITHDRAW": "withdrawal",
    "CONSENT_TO_CANCEL": "cancel-consent",
    "PROPOSE_OUTCOME": "outcome-proposal",
    "CONFIRM": "confirmation",
    "DISAGREE": "disagreement",
    "DECIDE": "decision",
    "DECLINE_ARBITRATION": "arbitration-refusal",  # D118
}


def _body(route: str) -> dict[str, Any] | None:
    return {
        "acceptance": {
            "amount": str(F),
            "terms": {"terms_version": 1, "matched_stake": str(matched(A, C, F))},
            "accept_arbiter": True,
        },
        "outcome-proposal": {"outcome": "YES", "evidence": [{"kind": "NOTE", "text": "n"}]},
        "disagreement": {"reason": "no"},
        "decision": {"decision": "CONFIRM", "reason": "r"},
    }.get(route)


def _states(w: World, p: Pair) -> dict[str, Scenario]:
    """One challenge per status (10 creations: the proposer's daily limit), each naming ``p.third`` as the arbiter,
    through the real operations."""
    out: dict[str, Scenario] = {}

    def fresh(**kw: Any) -> Scenario:
        ch = create(w, p.proposer, p.cid, p.opponent, a=A, c=C, arbiter_member_id=w.member_id(p.cid, p.third), **kw)
        return Scenario(p, str(ch["challenge_id"]), A, C, F, matched(A, C, F))

    out["EXPIRED"] = fresh(accept_in=1000)
    for name in ("DECLINED", "WITHDRAWN"):
        out[name] = fresh()
        who = p.opponent if name == "DECLINED" else p.proposer
        assert (decline if name == "DECLINED" else withdraw)(who, out[name].chid).status_code == 200
    for name in ("CANCELLED_MUTUAL", "CLOSED", "PROPOSED", "DISPUTED", "SETTLED"):
        out[name] = fresh()
        assert accept(p.opponent, out[name].chid, F, out[name].a_matched, accept_arbiter=True).status_code == 200
    assert cancel_consent(p.proposer, out["CANCELLED_MUTUAL"].chid).status_code == 200
    assert cancel_consent(p.opponent, out["CANCELLED_MUTUAL"].chid).status_code == 200
    # created now (before the second counted ending starts the cooldown of SEC-CH4); the clock passes only the others'
    out["OPEN"] = fresh(accept_in=20_000, close_in=30_000)
    out["ACCEPTED"] = fresh(accept_in=20_000, close_in=30_000)
    assert (
        accept(p.opponent, out["ACCEPTED"].chid, F, out["ACCEPTED"].a_matched, accept_arbiter=True).status_code == 200
    )
    w.advance_clock(7200 + 1)  # EXPIRED lapses; the accepted ones close (H5, H7)
    assert w.run_worker() == 5
    for name in ("PROPOSED", "DISPUTED", "SETTLED"):
        assert propose(p.proposer, out[name].chid, "YES").status_code == 200
    assert disagree(p.opponent, out["DISPUTED"].chid).status_code == 200
    assert w.second_client(p.opponent).post(f"/api/v1/challenges/{out['SETTLED'].chid}/confirmation").status_code == 200
    return out


def test_actions_are_exactly_the_operations_a_role_may_call_in_every_state(world: World) -> None:
    w = world
    p = pair(w)
    states = _states(w, p)
    roles = {"proposer": p.proposer, "opponent": p.opponent, "arbiter": p.third, "other": p.owner}
    mounted = {
        (m, r.path)  # type: ignore[attr-defined]
        for _, router in ROUTERS
        for r in router.routes
        for m in getattr(r, "methods", ())
    }
    assert {st: status_of(w, s.chid) for st, s in states.items()} == {
        "OPEN": "OPEN", "DECLINED": "DECLINED", "WITHDRAWN": "WITHDRAWN", "EXPIRED": "EXPIRED",
        "ACCEPTED": "ACCEPTED", "CANCELLED_MUTUAL": "CANCELLED_MUTUAL", "CLOSED": "CLOSED", "PROPOSED": "PROPOSED",
        "DISPUTED": "DISPUTED", "SETTLED": "SETTLED",
    }  # fmt: skip
    seen: set[str] = set()
    for state, s in states.items():
        for role, member in roles.items():
            view = member.get(f"/api/v1/challenges/{s.chid}")
            assert view.status_code == 200, (state, role, view.text)
            listed = set(view.json()["data"]["actions"])
            for action in listed:  # every listed action is a mounted operation
                assert ("POST", f"/api/v1/challenges/{{challenge_id}}/{ACTION_ROUTE[action]}") in mounted, action
            seen |= listed
            for action, route in ACTION_ROUTE.items():
                if action in listed:
                    continue  # the success path of every action is covered by its stream's tests
                resp = member.post(f"/api/v1/challenges/{s.chid}/{route}", _body(route))
                assert (resp.status_code in (400, 403, 404, 409, 422) and resp.status_code != 404) or state == "x", (
                    state, role, action, resp.status_code, resp.text)  # fmt: skip
                assert resp.status_code != 200, (state, role, action)
            assert status_of(w, s.chid) == state, (state, role)  # a refused call changes nothing
    assert seen == set(ACTION_ROUTE)  # the matrix exercised every action at least once


# --- the activity feed (contracts §7.3): ids and names, never reasons, probabilities or claim text -------------------------


def test_the_activity_feed_shows_challenge_events_by_names_and_ids_only(world: World) -> None:
    w = world
    p = pair(w)
    secret_reason = "My private reason: the timetable shows 09:05."
    secret_claim = "The bus arrives before nine tomorrow."
    ch = create(w, p.proposer, p.cid, p.opponent, a=A, c=C, probability=77,
                arbiter_member_id=w.member_id(p.cid, p.third))  # fmt: skip
    chid = str(ch["challenge_id"])
    bob, carol = w.member_id(p.cid, p.proposer), w.member_id(p.cid, p.opponent)
    assert accept(p.opponent, chid, F, matched(A, C, F), accept_arbiter=True).status_code == 200
    w.advance_clock(7200 + 1)
    w.run_worker()
    assert propose(p.proposer, chid, "YES").status_code == 200
    assert disagree(p.opponent, chid, secret_reason).status_code == 200
    # a held challenge never appears (D79): a soft screening match is held, no log entry, no feed item
    held = post(p.proposer, w, p.cid, p.opponent, claim="Ivan will be arrested this year")
    assert held.status_code == 202
    assert decide(p.third, chid, "CONFIRM").status_code == 200

    feed: list[dict[str, Any]] = []
    cursor = None
    while True:
        params: dict[str, Any] = {"limit": 50, **({"cursor": cursor} if cursor else {})}
        page = p.third.get(f"/api/v1/communities/{p.cid}/activity", **params)
        assert page.status_code == 200, page.text
        feed += page.json()["data"]
        cursor = page.json()["next_cursor"]
        if cursor is None:
            break
    mine = [i for i in feed if i["ref"] == {"type": "CHALLENGE", "id": chid}]
    assert [(i["kind"], i.get("actor", {}).get("member_id")) for i in reversed(mine)] == [
        ("CHALLENGE_OFFERED", bob),
        ("CHALLENGE_ACCEPTED", None),
        ("RESOLUTION_PROPOSED", bob),
        ("DISPUTE_OPENED", carol),
        ("CHALLENGE_SETTLED", None),
    ]  # no item for CHALLENGE_CLOSED (a pure time transition)
    assert all(set(i) <= {"activity_id", "kind", "at", "ref", "actor"} for i in mine)  # no title, side or outcome
    text = str(feed)
    for secret in (secret_reason, secret_claim, "probability", "Ivan", "evidence", "reason"):
        assert secret not in text, secret
    assert (
        held.json()["data"]["review_request_id"] not in text
    )  # the review request of the held challenge is not in the feed
    assert not [i for i in feed if i["ref"]["type"] == "CHALLENGE" and i["ref"]["id"] != chid]  # only the published one
