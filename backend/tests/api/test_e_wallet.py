"""Stream E: the wallet API — balance, history, deposit instructions, the welcome-grant claim (D56), withdrawal
addresses, quotes and withdrawals (M1.3 contracts §3.1, §9.1, §9.4; auth SEC-W1–W11, SEC-UP3; state machines §11)
— on a real PostgreSQL 18, with the production M1.2 ledger and withdrawal primitives."""

from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
import pytest

from tests.identity.flows import *  # noqa: F403
from tests.identity.flows import DAY, YAP, Member, World, problem, without_volatile
from tests.support import factories as f
from yapbet.db.tx import transaction
from yapbet.transfers.withdrawals import service, worker

pytestmark = pytest.mark.db

W = "/api/v1/users/me/wallet"
CLAIM = f"{W}/welcome-grant/claim"
FEE_NEW = f.MIN_FEE + f.ACCOUNT_CREATION_FEE  # an address unknown to the own node pays the surcharge (§9.4)


def _postings(world: World, kind: str, user: UUID) -> int:
    return int(world.scalar("SELECT count(*) FROM posting WHERE kind = %s AND user_id = %s", (kind, user)))


def _invited(world: World, *, fund: int | None = 1_000 * YAP, **policy: object) -> tuple[Member, UUID]:
    """Alice's community, old enough for grants (SEC-GR3); the grant budget funded and the policy published."""
    if fund:
        world.fund_grant_budget(fund)
    world.publish_grant_policy(**policy)
    alice = world.sign_up("Alice")
    return alice, world.grant_ready_community(alice)


def _funded(world: World, amount: int = 100 * YAP) -> Member:
    m = world.sign_up("Funded")
    world.credit_deposit(m.user_id, amount)
    return m


def _withdraw(m: Member, address_id: UUID, amount: int, fee: int = FEE_NEW, key: UUID | None = None) -> httpx.Response:
    return m.post(f"{W}/withdrawals", {"address_id": str(address_id), "amount": str(amount), "fee": str(fee)},
                  key=key or uuid4())  # fmt: skip


def _next_utc_noon(world: World) -> float:
    now = datetime.now(UTC) + timedelta(seconds=world.clock.offset)
    target = (now + timedelta(days=1)).replace(hour=12, minute=0, second=0, microsecond=0)
    return (target - now).total_seconds()


# --- balance, history, deposit instructions ---------------------------------------------------------------------------


def test_balance_history_and_deposit_instructions_are_the_callers_own(world: World) -> None:
    alice, cid = _invited(world)
    bob = world.sign_up("Bob")
    assert world.join(bob, world.invite(alice, cid)).status_code == 201
    world.credit_deposit(bob.user_id, 25 * YAP)
    r = bob.get(W)
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["balance"] == {"available": str(125 * YAP), "locked": "0", "pending_deposits": "0",
                               "pending_withdrawals": "0", "total": str(125 * YAP)}  # fmt: skip
    assert data["welcome_grant"]["status"] == "CREDITED" and isinstance(data["chain_delayed"], bool)
    hist = bob.get(f"{W}/history").json()
    assert [(h["reason"], h["delta"], h["available_after"]) for h in hist["data"]] == [
        ("DEPOSIT", str(25 * YAP), str(125 * YAP)),
        ("WELCOME_GRANT", str(100 * YAP), str(100 * YAP)),
    ]
    assert hist["data"][0]["yap_tx_id"] and hist["data"][1]["ref"]["type"] == "WELCOME_GRANT"
    page = bob.get(f"{W}/history", limit=1).json()
    assert len(page["data"]) == 1 and page["next_cursor"]
    rest = bob.get(f"{W}/history", limit=1, cursor=page["next_cursor"]).json()
    assert rest["data"][0]["reason"] == "WELCOME_GRANT" and rest["next_cursor"] is None
    problem(alice.get(f"{W}/history", cursor=page["next_cursor"]), 400, "INVALID_CURSOR")
    assert alice.get(f"{W}/history").json()["data"] == []  # Alice never sees Bob's movements (PRV-T5)
    first = bob.get(f"{W}/deposit-instructions").json()["data"]
    again = bob.get(f"{W}/deposit-instructions").json()["data"]
    assert first["deposit_code"] == again["deposit_code"] and len(first["deposit_code"]) == 16
    assert first["reserve_address"] == world.reserve.hot and first["network"]["chain_id"] == f.CHAIN_ID
    assert first["deposit_code"] in first["cli_example"] and first["network_fee"] == str(f.MIN_FEE)
    assert alice.get(f"{W}/deposit-instructions").json()["data"]["deposit_code"] != first["deposit_code"]
    problem(world.client().get(W), 401, "NOT_AUTHENTICATED")
    problem(bob.get(W, x="1"), 400, "VALIDATION_FAILED")


# --- welcome grant: D56 retryable refusals (owner negative cases) -------------------------------------------------------


def test_duplicate_welcome_grant_is_refused(world: World) -> None:
    alice, cid = _invited(world)
    bob = world.sign_up("Bob")
    assert world.join(bob, world.invite(alice, cid)).json()["data"]["welcome_grant"]["status"] == "CREDITED"
    body = problem(bob.post(CLAIM), 409, "GRANT_UNAVAILABLE")
    assert body["params"]["reason"] == "ALREADY_CREDITED"
    assert _postings(world, "GRANT", bob.user_id) == 1 and world.balance(bob.user_id) == 100 * YAP


def test_paused_grant_at_join_then_successful_retry(world: World) -> None:
    alice, cid = _invited(world)
    world.set_flag("exposure_frozen", True)
    bob = world.sign_up("Bob")
    r = world.join(bob, world.invite(alice, cid))
    assert r.status_code == 201, r.text  # the join itself succeeds while exposure is frozen
    grant = r.json()["data"]["welcome_grant"]
    assert (grant["status"], grant["refusal_reason"], grant["claimable"]) == ("REFUSED", "PAUSED", True)
    assert _postings(world, "GRANT", bob.user_id) == 0
    problem(bob.post(CLAIM), 503, "RESERVE_FROZEN")  # nothing committed, retryable
    world.set_flag("exposure_frozen", False)
    key = uuid4()
    r = bob.post(CLAIM, key=key)
    assert r.status_code == 201, r.text
    assert r.json()["data"]["status"] == "CREDITED"
    replay = bob.post(CLAIM, key=key)
    assert replay.status_code == 201 and replay.content == r.content and replay.headers["Idempotent-Replayed"] == "true"
    problem(bob.post(CLAIM), 409, "GRANT_UNAVAILABLE")
    assert _postings(world, "GRANT", bob.user_id) == 1 and world.balance(bob.user_id) == 100 * YAP


def test_paused_grant_policy_refusal_is_recorded_and_credited_after_unpausing(world: World) -> None:
    alice, cid = _invited(world, paused=True)
    bob = world.sign_up("Bob")
    grant = world.join(bob, world.invite(alice, cid)).json()["data"]["welcome_grant"]
    assert (grant["status"], grant["refusal_reason"], grant["claimable"]) == ("REFUSED", "PAUSED", True)
    assert world.scalar("SELECT status FROM welcome_grant WHERE user_id = %s", (bob.user_id,)) == "REFUSED"
    body = problem(bob.post(CLAIM), 409, "GRANT_UNAVAILABLE")
    assert body["params"]["reason"] == "PAUSED"
    world.publish_grant_policy(paused=False)
    assert bob.post(CLAIM).json()["data"]["status"] == "CREDITED"
    assert bob.get(W).json()["data"]["welcome_grant"]["status"] == "CREDITED"


def test_daily_cap_refusal_then_a_later_retry_succeeds(world: World) -> None:
    alice, cid = _invited(world, daily_cap=1)
    bob, carol = world.sign_up("Bob"), world.sign_up("Carol")
    assert world.join(bob, world.invite(alice, cid)).json()["data"]["welcome_grant"]["status"] == "CREDITED"
    grant = world.join(carol, world.invite(alice, cid)).json()["data"]["welcome_grant"]
    assert (grant["status"], grant["refusal_reason"], grant["claimable"]) == ("REFUSED", "DAILY_CAP", True)
    body = problem(carol.post(CLAIM), 409, "GRANT_UNAVAILABLE")  # same UTC day: still capped
    assert body["params"]["reason"] == "DAILY_CAP"
    assert world.balance(carol.user_id) == 0
    world.clock.advance(_next_utc_noon(world))  # the next UTC day, by the test clock
    r = carol.post(CLAIM)
    assert r.status_code == 201 and r.json()["data"]["status"] == "CREDITED"
    assert world.balance(carol.user_id) == 100 * YAP and _postings(world, "GRANT", carol.user_id) == 1


def test_budget_exhausted_refusal_is_credited_after_funding(world: World) -> None:
    alice, cid = _invited(world, fund=50 * YAP)
    bob = world.sign_up("Bob")
    grant = world.join(bob, world.invite(alice, cid)).json()["data"]["welcome_grant"]
    assert (grant["status"], grant["refusal_reason"]) == ("REFUSED", "BUDGET_EXHAUSTED")
    problem(bob.post(CLAIM), 409, "GRANT_UNAVAILABLE")
    world.fund_grant_budget(100 * YAP)
    assert bob.post(CLAIM).json()["data"]["status"] == "CREDITED"


def test_inviter_cap_refusal_is_final_and_never_joined_is_not_eligible(world: World) -> None:
    alice, cid = _invited(world, per_inviter_cap=1)
    bob, carol, dave = world.sign_up("Bob"), world.sign_up("Carol"), world.sign_up("Dave")
    assert world.join(bob, world.invite(alice, cid)).status_code == 201
    grant = world.join(carol, world.invite(alice, cid)).json()["data"]["welcome_grant"]
    assert (grant["refusal_reason"], grant["claimable"]) == ("INVITER_CAP", False)
    assert problem(carol.post(CLAIM), 409, "GRANT_UNAVAILABLE")["params"]["reason"] == "INVITER_CAP"
    assert problem(dave.post(CLAIM), 409, "GRANT_UNAVAILABLE")["params"]["reason"] == "NOT_ELIGIBLE"
    assert bob.get(W).json()["data"]["welcome_grant"]["status"] == "CREDITED"
    assert dave.get(W).json()["data"]["welcome_grant"] is None


# --- withdrawal addresses ---------------------------------------------------------------------------------------------


def test_add_withdrawal_address_rules(world: World) -> None:
    m = world.sign_up("Addr")
    good = f.tyap_address()
    r = m.post(f"{W}/addresses", {"address": f"  {good.upper()}  ", "label": "phone"})
    assert r.status_code == 201, r.text
    data = r.json()["data"]
    assert data["address"] == good and data["status"] == "UNVERIFIED" and data["label"] == "phone"
    assert data["cooling_off_until"] and data["verified_at"] is None
    assert problem(m.post(f"{W}/addresses", {"address": good}), 409, "ADDRESS_ALREADY_REGISTERED")
    bad = {
        "MALFORMED": "not an address",
        "WRONG_NETWORK": "yap1q" + good[6:],
        "BAD_CHECKSUM": good[:-1] + ("q" if good[-1] != "q" else "p"),
        "RESERVE_ADDRESS": world.reserve.hot,
    }
    for reason, address in bad.items():
        body = problem(m.post(f"{W}/addresses", {"address": address}), 422, "ADDRESS_INVALID")
        assert body["params"]["reason"] == reason, (reason, body)
    problem(m.post(f"{W}/addresses", {"address": good[:10] + good[10:].upper()}), 422, "ADDRESS_INVALID")
    for _ in range(4):
        world.add_address(m)
    body = problem(m.post(f"{W}/addresses", {"address": f.tyap_address()}), 400, "VALIDATION_FAILED")
    assert body["errors"][0]["code"] == "TOO_MANY"
    listed = m.get(f"{W}/addresses").json()["data"]
    assert len(listed) == 5 and listed[-1]["address"] == good  # newest first
    other = world.sign_up("Other")
    assert other.get(f"{W}/addresses").json()["data"] == []
    # the same address registered by another member is not revealed (SEC-W4 / addWithdrawalAddress)
    assert other.post(f"{W}/addresses", {"address": good}).status_code == 201


# --- quotes and withdrawals -------------------------------------------------------------------------------------------


def test_quote_previews_the_fee_from_own_node_facts(world: World) -> None:
    m = _funded(world)
    fresh = world.add_address(m)
    known_address = f.tyap_address()
    f.record_chain_tx(world.owner, sender=known_address, recipient=world.reserve.hot, amount=5)
    known = world.add_address(m, known_address)
    q = m.get(f"{W}/withdrawal-quote", address_id=str(fresh), amount=str(10 * YAP)).json()["data"]
    assert q["fees"] == {"network_fee": str(f.MIN_FEE), "account_creation_fee": str(f.ACCOUNT_CREATION_FEE),
                         "operator_paid_fee": "0", "fee": str(FEE_NEW)}  # fmt: skip
    assert q["address_exists_on_chain"] is False and q["net_amount"] == str(10 * YAP - FEE_NEW)
    assert q["cooling_off_until"] and q["limits"]["available"] == str(100 * YAP) and q["preview"] is True
    q2 = m.get(f"{W}/withdrawal-quote", address_id=str(known), amount=str(10 * YAP)).json()["data"]
    assert q2["address_exists_on_chain"] is True and q2["fees"]["fee"] == str(f.MIN_FEE)
    problem(m.get(f"{W}/withdrawal-quote", address_id=str(uuid4()), amount="10"), 404, "NOT_FOUND")
    problem(m.get(f"{W}/withdrawal-quote", address_id=str(fresh), amount="1000"), 422, "WITHDRAWAL_BELOW_FEE")
    problem(m.get(f"{W}/withdrawal-quote", address_id=str(fresh), amount=str(101 * YAP)), 422,
            "INSUFFICIENT_BALANCE")  # fmt: skip
    problem(m.get(f"{W}/withdrawal-quote", address_id=str(fresh)), 400, "VALIDATION_FAILED")
    problem(m.get(f"{W}/withdrawal-quote", address_id=str(fresh), amount="0"), 400, "VALIDATION_FAILED")
    other = world.sign_up("Other")
    problem(other.get(f"{W}/withdrawal-quote", address_id=str(fresh), amount="10"), 404, "NOT_FOUND")


def test_create_withdrawal_moves_gross_to_pending_and_replays(world: World) -> None:
    m = _funded(world)
    aid = world.add_address(m)
    key = uuid4()
    r = _withdraw(m, aid, 40 * YAP, key=key)
    assert r.status_code == 201, r.text
    data = r.json()["data"]
    assert data["status"] == "COOLING_OFF" and data["cooling_off_reason"] == "UNVERIFIED_ADDRESS"
    assert data["net_amount"] == str(40 * YAP - FEE_NEW) and data["fees"]["fee"] == str(FEE_NEW)
    assert data["review_required"] is True and data["delay"] == "AWAITING_REVIEW"  # first withdrawal, new account
    assert world.balance(m.user_id) == 60 * YAP
    bal = m.get(W).json()["data"]["balance"]
    assert bal["pending_withdrawals"] == str(40 * YAP) and bal["total"] == str(100 * YAP)
    replay = _withdraw(m, aid, 40 * YAP, key=key)
    assert replay.status_code == 201 and replay.content == r.content and replay.headers["Idempotent-Replayed"] == "true"
    problem(_withdraw(m, aid, 41 * YAP, key=key), 422, "IDEMPOTENCY_KEY_REUSED")
    assert world.scalar("SELECT count(*) FROM withdrawal") == 1
    wid = data["withdrawal_id"]
    assert m.get(f"{W}/withdrawals/{wid}").json()["data"] == data
    assert m.get(f"{W}/withdrawals").json()["data"][0]["withdrawal_id"] == wid
    other = world.sign_up("Other")
    hidden = problem(other.get(f"{W}/withdrawals/{wid}"), 404, "NOT_FOUND")
    missing = problem(other.get(f"{W}/withdrawals/{uuid4()}"), 404, "NOT_FOUND")
    assert without_volatile(hidden) == without_volatile(missing)
    assert other.get(f"{W}/withdrawals").json()["data"] == []
    hist = m.get(f"{W}/history").json()["data"][0]
    assert (hist["reason"], hist["delta"]) == ("WITHDRAWAL_REQUEST", str(-40 * YAP))


def test_withdrawal_needs_a_recent_step_up_and_applies_nothing_without(world: World) -> None:
    m = _funded(world)
    aid = world.add_address(m)
    world.clock.advance(11 * 60)
    key = uuid4()
    problem(_withdraw(m, aid, 10 * YAP, key=key), 403, "STEP_UP_REQUIRED")
    assert world.scalar("SELECT count(*) FROM withdrawal") == 0 and world.balance(m.user_id) == 100 * YAP
    world.step_up(m)
    assert _withdraw(m, aid, 10 * YAP, key=key).status_code == 201


def test_insufficient_balance_for_withdrawal(world: World) -> None:
    m = _funded(world, 10 * YAP)
    aid = world.add_address(m)
    problem(_withdraw(m, aid, 10 * YAP + 1), 422, "INSUFFICIENT_BALANCE")
    assert world.scalar("SELECT count(*) FROM withdrawal") == 0
    assert world.scalar("SELECT count(*) FROM posting WHERE kind = 'WITHDRAWAL_REQUEST'") == 0
    assert world.balance(m.user_id) == 10 * YAP


def test_withdrawal_during_freeze_is_paused_and_nothing_committed(world: World) -> None:
    m = _funded(world)
    aid = world.add_address(m)
    world.set_flag("withdrawals_frozen", True)
    key = uuid4()
    body = problem(_withdraw(m, aid, 10 * YAP, key=key), 503, "WITHDRAWALS_PAUSED")
    assert body["params"]["reason"] == "OPERATOR_PAUSE"
    assert world.scalar("SELECT count(*) FROM withdrawal") == 0 and world.balance(m.user_id) == 100 * YAP
    world.set_flag("withdrawals_frozen", False)
    assert _withdraw(m, aid, 10 * YAP, key=key).status_code == 201  # retryable with the same key


def test_fee_echo_limits_and_address_state(world: World) -> None:
    m = _funded(world, 1_500 * YAP)
    aid = world.add_address(m)
    body = problem(_withdraw(m, aid, 10 * YAP, fee=f.MIN_FEE), 409, "FEE_CHANGED")
    assert body["params"]["current_fee"] == str(FEE_NEW)
    problem(_withdraw(m, aid, 1_000), 422, "WITHDRAWAL_BELOW_FEE")
    problem(_withdraw(m, uuid4(), 10 * YAP), 404, "NOT_FOUND")
    assert _withdraw(m, aid, 900 * YAP).status_code == 201
    body = problem(_withdraw(m, aid, 101 * YAP), 422, "WITHDRAWAL_LIMIT_EXCEEDED")
    assert body["params"] == {"daily_limit": str(1_000 * YAP), "remaining": str(100 * YAP)}
    body = problem(m.get(f"{W}/withdrawal-quote", address_id=str(aid), amount=str(101 * YAP)), 422,
                   "WITHDRAWAL_LIMIT_EXCEEDED")  # fmt: skip
    assert body["params"]["remaining"] == str(100 * YAP)
    assert _withdraw(m, aid, 100 * YAP).status_code == 201
    world.clock.advance(DAY + 1)  # rolling 24 h
    world.step_up(m)
    assert _withdraw(m, aid, 10 * YAP).status_code == 201
    service.revoke_address(world.pool, user_id=m.user_id, address_id=aid, strict=True)  # M1.2 service
    problem(_withdraw(m, aid, 10 * YAP), 409, "INVALID_STATE")
    problem(m.get(f"{W}/withdrawal-quote", address_id=str(aid), amount=str(10 * YAP)), 409, "INVALID_STATE")


def test_verified_address_skips_cooling_off_and_large_amounts_need_review(world: World) -> None:
    m = _funded(world, 600 * YAP)
    sender = f.tyap_address()
    aid = world.add_address(m, sender)
    world.clock.advance(2 * DAY)  # verified more than 24 h after registration (SEC-W7 third rule does not apply)
    world.step_up(m)
    tid = f.record_chain_tx(world.owner, sender=sender, recipient=world.reserve.hot, amount=5)
    with transaction(world.pool, strict_lock_order=True) as tx:  # the deposit ingestion verifies the address
        assert service.verify_address_by_deposit(tx, user_id=m.user_id, sender=sender, yap_tx_id=tid) == [aid]
    world.clock.advance(7 * DAY)  # the account is no longer new (SEC-GR5)
    world.step_up(m)
    small = _withdraw(m, aid, 10 * YAP, fee=f.MIN_FEE).json()["data"]
    assert (small["status"], small["review_required"], small["cooling_off_until"]) == ("REQUESTED", False, None)
    big = _withdraw(m, aid, 251 * YAP, fee=f.MIN_FEE).json()["data"]
    assert big["review_required"] is True and big["delay"] == "AWAITING_REVIEW"


def test_concurrent_withdrawal_requests_against_the_same_balance(world: World) -> None:
    m = _funded(world, 100 * YAP)
    aid = world.add_address(m)
    second = world.client()
    second.cookies.set("__Host-yb_session", str(m.client.cookies.get("__Host-yb_session")))
    twin = Member(second, m.user_id, m.email, m.csrf)
    results: list[int] = []
    barrier = threading.Barrier(2)

    def go(member: Member) -> None:
        barrier.wait()
        results.append(_withdraw(member, aid, 60 * YAP).status_code)

    threads = [threading.Thread(target=go, args=(x,)) for x in (m, twin)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(results) == [201, 422]  # serialised by the member account lock (state machines §11.5)
    assert world.balance(m.user_id) == 40 * YAP
    assert world.scalar("SELECT count(*) FROM withdrawal") == 1
    pending = world.scalar(
        """SELECT sum(a.balance) FROM ledger_account a JOIN withdrawal w ON w.id = a.withdrawal_id
            WHERE a.kind = 'PENDING_WITHDRAWAL'"""
    )
    assert pending == 60 * YAP


def test_worker_approves_after_the_cooling_off_by_the_test_clock(world: World) -> None:
    m = _funded(world)
    world.clock.advance(8 * DAY)  # not a new account any more: no review
    world.step_up(m)
    aid = world.add_address(m)
    wid = _withdraw(m, aid, 10 * YAP).json()["data"]
    assert (wid["status"], wid["review_required"]) == ("COOLING_OFF", False)
    worker.run_once(world.pool, strict=True, auto_approve=True)
    assert m.get(f"{W}/withdrawals/{wid['withdrawal_id']}").json()["data"]["status"] == "COOLING_OFF"
    world.clock.advance(DAY + 1)
    worker.run_once(world.pool, strict=True, auto_approve=True)
    assert m.get(f"{W}/withdrawals/{wid['withdrawal_id']}").json()["data"]["status"] == "APPROVED"
