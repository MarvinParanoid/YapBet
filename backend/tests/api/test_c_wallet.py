"""Stream C (M1.5): the wallet API on a real PostgreSQL 18 with the production ledger, withdrawal and deposit code —
withdrawal cancellation in every state (WD-4, T-CONC-42), address revocation (SEC-W5), the step-up table of every
withdrawal path (T-SEC-48), the SEC-W8 security hold (T-SEC-49), suspension and the SEC-W7 anomaly flag, the D51
review threshold (defect D-8), account receipts verified with ``yapbet_canonical`` (T-SEC-55, T-PROP-05),
``listMyAccountReceipts``, ``getChainStatus``, the wallet rate limits (T-SEC-54), other members' ids (T-SEC-42,
T-PRV-05), T-SEC-35 and the history cursor under concurrent inserts (T-API-05). The gateway is the owner-role
stand-in of the M1.2 withdrawal tests (fake chain); the ledger invariants, the audit chain and every community log are
verified at each test's teardown."""

from __future__ import annotations

import random
import threading
from typing import Any
from uuid import UUID, uuid4, uuid7

import httpx
import pytest
from yapbet_canonical import canonicalize, parse_canonical_value

from tests.identity.flows import *  # noqa: F403
from tests.identity.flows import DAY, Member, World, problem, without_volatile
from tests.support import factories as f
from tests.transfers import c_support as c
from tests.transfers.c_support import FEE_NEW, YAP, W
from yapbet import failpoints
from yapbet.db.tx import transaction
from yapbet.errors import InvalidState
from yapbet.transfers import receipts as wallet_receipts
from yapbet.transfers.withdrawals import service, views

pytestmark = pytest.mark.db


def _withdraw(m: Member, address_id: UUID | str, amount: int, fee: int = f.MIN_FEE,
              key: UUID | None = None) -> httpx.Response:  # fmt: skip
    return m.post(f"{W}/withdrawals", {"address_id": str(address_id), "amount": str(amount), "fee": str(fee)},
                  key=key or uuid4())  # fmt: skip


def _cancel(m: Member, wid: str, key: UUID | None = None) -> httpx.Response:
    return m.post(f"{W}/withdrawals/{wid}/cancellation", key=key or uuid4())


def _ready(world: World, amount: int = 300 * YAP, name: str = "Ready") -> tuple[Member, UUID, str]:
    """A member older than 7 days with ``amount`` credited by code from a withdrawal address verified more than 24 h
    after its registration: withdrawals to it need step-up only (no cooling-off, no review up to 100 YAP)."""
    m = world.sign_up(name)
    sender = f.tyap_address()
    aid = world.add_address(m, sender)
    world.clock.advance(2 * DAY)
    c.deposit(world, m, amount, sender=sender)
    world.clock.advance(7 * DAY)
    world.step_up(m)
    return m, aid, sender


def _status(world: World, wid: str) -> str:
    return str(world.scalar("SELECT status FROM withdrawal WHERE id = %s", (wid,)))


# --- cancelWithdrawal (WD-4) ------------------------------------------------------------------------------------------


def test_cancel_withdrawal_in_every_state_releases_only_without_a_signed_attempt(world: World) -> None:
    m, aid, _ = _ready(world)
    w1 = _withdraw(m, aid, 10 * YAP).json()["data"]
    assert w1["status"] == "REQUESTED" and w1["review_required"] is False
    key = uuid4()
    r = _cancel(m, w1["withdrawal_id"], key)
    assert r.status_code == 200, r.text
    assert (r.json()["data"]["status"], r.json()["data"]["end_reason"]) == ("REJECTED", "MEMBER_CANCELLED")
    assert world.balance(m.user_id) == 300 * YAP
    replay = _cancel(m, w1["withdrawal_id"], key)
    assert replay.content == r.content and replay.headers["Idempotent-Replayed"] == "true"
    problem(_cancel(m, w1["withdrawal_id"]), 409, "INVALID_STATE")

    w2 = _withdraw(m, aid, 10 * YAP).json()["data"]  # APPROVED, nothing signed: released at once
    c.run_worker(world)
    assert _status(world, w2["withdrawal_id"]) == "APPROVED"
    assert _cancel(m, w2["withdrawal_id"]).status_code == 200
    assert world.scalar("SELECT cancel_state FROM chain_obligation WHERE withdrawal_id = %s", (w2["withdrawal_id"],)) \
        == "CANCELLED"  # fmt: skip

    w3 = _withdraw(m, aid, 10 * YAP).json()["data"]  # signed: CANCEL_PENDING_PROOF, the funds stay locked
    c.run_worker(world)
    s3 = c.sign(world, w3["withdrawal_id"])
    r = _cancel(m, w3["withdrawal_id"])
    assert r.status_code == 202 and r.json()["data"]["status"] == "CANCEL_PENDING_PROOF"
    assert r.json()["data"]["cancel_reason"] == "MEMBER_CANCELLED" and r.json()["data"]["cancel_requested_at"]
    assert _cancel(m, w3["withdrawal_id"]).status_code == 202  # repeatable
    c.run_worker(world)
    assert world.balance(m.user_id) == 290 * YAP and _status(world, w3["withdrawal_id"]) == "CANCEL_PENDING_PROOF"
    c.gateway(world).prove(s3)
    assert c.run_worker(world).released == 1
    assert world.balance(m.user_id) == 300 * YAP and _status(world, w3["withdrawal_id"]) == "REJECTED"

    w4 = _withdraw(m, aid, 10 * YAP).json()["data"]  # executed: too late
    c.run_worker(world)
    s4 = c.sign(world, w4["withdrawal_id"])
    c.gateway(world).execute(s4)
    problem(_cancel(m, w4["withdrawal_id"]), 409, "WITHDRAWAL_ALREADY_FINAL")
    c.run_worker(world)
    assert _status(world, w4["withdrawal_id"]) == "FINAL" and world.balance(m.user_id) == 290 * YAP

    other = world.sign_up("Other")
    hidden = problem(_cancel(other, w4["withdrawal_id"]), 404, "NOT_FOUND")
    assert without_volatile(hidden) == without_volatile(problem(_cancel(other, str(uuid4())), 404, "NOT_FOUND"))
    stages = [(t, s) for t, s, _ in c.receipts_of(world, m.user_id)]
    assert stages == [("DEPOSIT", "CREDITED"), *[("WITHDRAWAL", "REQUESTED"), ("WITHDRAWAL", "REJECTED")] * 3,
                      ("WITHDRAWAL", "REQUESTED"), ("WITHDRAWAL", "FINAL")]  # fmt: skip
    templates = world.scalar(
        "SELECT array_agg(template ORDER BY created_at) FROM outbox_message WHERE user_id = %s AND template LIKE "
        "'withdrawal_%%'", (m.user_id,))  # fmt: skip
    assert templates.count("withdrawal_requested") == 4 and templates.count("withdrawal_rejected") == 3
    assert templates.count("withdrawal_final") == 1


def test_t_conc_42_cancel_races_signing_and_approval_and_never_releases_a_signed_attempt(world: World) -> None:
    """State machines §11.5: cancel vs nonce allocation/signing (both orders, concurrently: the cancel holds the
    obligation lock while the gateway tries to sign, or the gateway signs first) and cancel vs worker approval. Funds
    are released iff no attempt exists; the gateway cannot sign after a committed cancel."""
    m, aid, _ = _ready(world, 900 * YAP)
    outcomes: set[tuple[str, bool]] = set()
    for i in range(6):
        cancel_first = i % 2 == 0
        world.step_up(m)
        wid = _withdraw(m, aid, 10 * YAP).json()["data"]["withdrawal_id"]
        c.run_worker(world)  # APPROVED with its obligation
        signed: list[Any] = []
        cancelling = threading.Event()

        def gw(wid: str = wid, signed: list[Any] = signed, cancelling: threading.Event = cancelling,
               cancel_first: bool = cancel_first) -> None:  # fmt: skip
            if cancel_first:
                cancelling.wait(5)
                threading.Event().wait(0.1)  # the cancel now sleeps holding the obligation lock
            try:
                signed.append(c.sign(world, wid))
            except Exception:
                signed.append(None)

        def member(wid: str = wid, cancelling: threading.Event = cancelling, cancel_first: bool = cancel_first) -> None:
            if not cancel_first:
                threading.Event().wait(0.05)
            cancelling.set()
            r = _cancel(m, wid)
            assert r.status_code in (200, 202), r.text

        failpoints.configure("withdrawal.cancel.after_obligation_lock=sleep:0.4" if cancel_first else "",
                             enabled=cancel_first)  # fmt: skip
        try:
            threads = [threading.Thread(target=gw), threading.Thread(target=member)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        finally:
            failpoints.configure("", enabled=False)
        status = _status(world, wid)
        attempts = int(world.scalar(
            """SELECT count(*) FROM chain_intent_attempt x JOIN chain_intent i ON i.id = x.intent_id
                 JOIN chain_obligation o ON o.id = i.obligation_id WHERE o.withdrawal_id = %s""", (wid,)))  # fmt: skip
        assert (status == "REJECTED") == (attempts == 0), (status, attempts)
        outcomes.add((status, signed[0] is not None))
        if status == "CANCEL_PENDING_PROOF":
            c.gateway(world).prove(signed[0])
            c.run_worker(world)
            assert _status(world, wid) == "REJECTED"
            c.gateway(world).status(signed[0], "CANCELLED")  # the gateway frees the nonce for the next obligation
    assert outcomes == {("REJECTED", False), ("CANCEL_PENDING_PROOF", True)}
    assert world.balance(m.user_id) == 900 * YAP
    for _ in range(3):  # cancel vs the worker's approval
        world.step_up(m)
        wid = _withdraw(m, aid, 10 * YAP).json()["data"]["withdrawal_id"]
        barrier = threading.Barrier(2)

        def approve(barrier: threading.Barrier = barrier) -> None:
            barrier.wait()
            c.run_worker(world)

        def cancel(wid: str = wid, barrier: threading.Barrier = barrier) -> None:
            barrier.wait()
            assert _cancel(m, wid).status_code == 200

        threads = [threading.Thread(target=approve), threading.Thread(target=cancel)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert _status(world, wid) == "REJECTED"
    assert world.balance(m.user_id) == 900 * YAP


def test_concurrent_withdrawals_and_cancels_against_one_balance(world: World) -> None:
    m, aid, _ = _ready(world, 100 * YAP)
    twins = [c.client_as(world.app, m) for _ in range(6)]
    first = _withdraw(m, aid, 30 * YAP).json()["data"]["withdrawal_id"]
    barrier = threading.Barrier(len(twins) + 1)
    codes: list[int] = []

    def request(member: Member) -> None:
        barrier.wait()
        codes.append(_withdraw(member, aid, 30 * YAP).status_code)

    def cancel() -> None:
        barrier.wait()
        codes.append(_cancel(m, first).status_code)

    threads = [threading.Thread(target=request, args=(t,)) for t in twins] + [threading.Thread(target=cancel)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    open_gross = int(
        world.scalar(
            "SELECT coalesce(sum(gross), 0) FROM withdrawal WHERE user_id = %s AND status <> 'REJECTED'", (m.user_id,)
        )
    )
    assert codes.count(200) == 1 and set(codes) <= {200, 201, 422}  # fmt: skip
    assert open_gross <= 100 * YAP and world.balance(m.user_id) == 100 * YAP - open_gross
    assert codes.count(201) == open_gross // (30 * YAP)


# --- revokeWithdrawalAddress (SEC-W5) ---------------------------------------------------------------------------------


def test_revoking_an_address_cancels_its_open_withdrawals(world: World) -> None:
    m, aid, _ = _ready(world)
    queued = _withdraw(m, aid, 10 * YAP).json()["data"]["withdrawal_id"]
    signed = _withdraw(m, aid, 20 * YAP).json()["data"]["withdrawal_id"]
    with transaction(world.pool, strict_lock_order=True) as tx:  # only the second one gets approved
        service.approve_tx(tx, UUID(signed))
    s = c.sign(world, signed)
    other = world.sign_up("Other")
    problem(other.client.delete(f"{W}/addresses/{aid}", headers=other.headers()), 404, "NOT_FOUND")
    key = uuid4()
    r = m.client.delete(f"{W}/addresses/{aid}", headers=m.headers(key))
    assert r.status_code == 204 and r.content == b""
    assert _status(world, queued) == "REJECTED" and _status(world, signed) == "CANCEL_PENDING_PROOF"
    assert world.scalar("SELECT reject_reason FROM withdrawal WHERE id = %s", (queued,)) == "ADDRESS_REVOKED"
    assert world.balance(m.user_id) == 280 * YAP  # the signed 20 YAP stay locked until the proof
    again = m.client.delete(f"{W}/addresses/{aid}", headers=m.headers(key))
    assert again.status_code == 204 and again.headers.get("Idempotent-Replayed") == "true"
    assert m.client.delete(f"{W}/addresses/{aid}", headers=m.headers()).status_code == 204  # no key: a no-op
    assert world.scalar("SELECT count(*) FROM audit_event WHERE action = 'WITHDRAWAL_ADDRESS_REVOKED'") == 1
    problem(_withdraw(m, aid, 10 * YAP), 409, "INVALID_STATE")
    listed = m.get(f"{W}/addresses").json()["data"]
    assert listed[-1]["status"] == "REVOKED" and listed[-1]["revoked_at"]
    c.gateway(world).prove(s)
    c.run_worker(world)
    assert _status(world, signed) == "REJECTED" and world.balance(m.user_id) == 300 * YAP


def test_revocation_racing_a_request_never_leaves_an_approvable_withdrawal(world: World) -> None:
    """A request and a revocation of its address serialise on the address row; whichever commits second, the
    withdrawal ends cancelled (or is refused) and the worker never approves it."""
    m, aid, _ = _ready(world)
    for _ in range(4):
        world.step_up(m)
        aid = world.add_address(m)
        barrier = threading.Barrier(2)
        out: list[int] = []

        def req(aid: UUID = aid, barrier: threading.Barrier = barrier, out: list[int] = out) -> None:
            barrier.wait()
            out.append(_withdraw(m, aid, 5 * YAP, fee=FEE_NEW).status_code)

        def rev(aid: UUID = aid, barrier: threading.Barrier = barrier) -> None:
            barrier.wait()
            assert m.client.delete(f"{W}/addresses/{aid}", headers=m.headers()).status_code == 204

        threads = [threading.Thread(target=req), threading.Thread(target=rev)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert out[0] in (201, 409, 422)
        c.run_worker(world)
        world.clock.advance(DAY + 1)
        c.run_worker(world)
        assert world.scalar(
            "SELECT count(*) FROM withdrawal WHERE address_id = %s AND status <> 'REJECTED'", (aid,)) == 0  # fmt: skip
    assert world.balance(m.user_id) == 300 * YAP


# --- step-up on every withdrawal path (T-SEC-48) ----------------------------------------------------------------------


def test_t_sec_48_step_up_table_of_every_withdrawal_path(world: World) -> None:
    m, aid, _ = _ready(world)
    wid = _withdraw(m, aid, 10 * YAP).json()["data"]["withdrawal_id"]
    wid2 = _withdraw(m, aid, 10 * YAP).json()["data"]["withdrawal_id"]
    world.clock.advance(11 * 60)  # the recent authentication (10 min) is over
    table = {
        "addWithdrawalAddress": (m.post(f"{W}/addresses", {"address": f.tyap_address()}), 403),
        "createWithdrawal": (_withdraw(m, aid, 10 * YAP), 403),
        "quoteWithdrawal": (m.get(f"{W}/withdrawal-quote", address_id=str(aid), amount=str(10 * YAP)), 200),
        "cancelWithdrawal": (_cancel(m, wid), 200),
        "revokeWithdrawalAddress": (m.client.delete(f"{W}/addresses/{aid}", headers=m.headers()), 204),
    }
    for op, (r, status) in table.items():
        assert r.status_code == status, (op, r.text)
        if status == 403:
            assert r.json()["code"] == "STEP_UP_REQUIRED", op
    assert _status(world, wid2) == "REJECTED"  # cancelled by the revocation
    assert world.scalar("SELECT count(*) FROM withdrawal WHERE user_id = %s", (m.user_id,)) == 2


# --- SEC-W8 security hold, suspension, anomaly flag, D51 threshold ---------------------------------------------------


def _hold(world: World, user_id: UUID, hours: float = 24) -> Any:
    world.owner.execute(  # stream A writes it at an e-mail change or reassignment; the owner stands in
        "UPDATE yapbet.app_user SET security_hold_until = yapbet.yb_now() + make_interval(hours => %s) WHERE id = %s",
        (hours, user_id),
    )
    return world.scalar("SELECT security_hold_until FROM app_user WHERE id = %s", (user_id,))


def test_t_sec_49_security_hold_forces_cooling_off_even_to_a_verified_address(world: World) -> None:
    m, aid, _ = _ready(world)
    hold = _hold(world, m.user_id)
    w = _withdraw(m, aid, 10 * YAP).json()["data"]
    assert (w["status"], w["cooling_off_reason"]) == ("COOLING_OFF", "SECURITY_HOLD")
    assert w["cooling_off_until"] == views.ts(hold)
    q = m.get(f"{W}/withdrawal-quote", address_id=str(aid), amount=str(10 * YAP)).json()["data"]
    assert q["cooling_off_until"] == w["cooling_off_until"]
    # a verification during the hold does not lift it: a second address verified by a deposit now
    sender = f.tyap_address()
    other = world.add_address(m, sender)
    world.clock.advance(2 * 3600)
    c.deposit(world, m, 5 * YAP, sender=sender)
    assert m.get(f"{W}/addresses").json()["data"][0]["status"] == "VERIFIED"
    world.step_up(m)
    w2 = _withdraw(m, other, 5 * YAP).json()["data"]
    assert (w2["status"], w2["cooling_off_reason"]) == ("COOLING_OFF", "SECURITY_HOLD")
    c.run_worker(world)
    assert _status(world, w["withdrawal_id"]) == "COOLING_OFF" and _status(world, w2["withdrawal_id"]) == "COOLING_OFF"
    world.clock.advance(DAY)
    c.run_worker(world)
    assert _status(world, w["withdrawal_id"]) == "APPROVED" and _status(world, w2["withdrawal_id"]) == "APPROVED"
    # a hold set after the request blocks the approval until it ends
    world.step_up(m)
    w3 = _withdraw(m, aid, 10 * YAP).json()["data"]
    assert w3["status"] == "REQUESTED"
    _hold(world, m.user_id, 1)
    c.run_worker(world)
    assert _status(world, w3["withdrawal_id"]) == "REQUESTED"
    with transaction(world.pool, strict_lock_order=True) as tx, pytest.raises(InvalidState, match="security hold"):
        service.approve_tx(tx, UUID(w3["withdrawal_id"]))
    world.clock.advance(3601)
    c.run_worker(world)
    assert _status(world, w3["withdrawal_id"]) == "APPROVED"


def test_suspended_account_cannot_withdraw_and_its_open_withdrawals_are_not_approved(world: World) -> None:
    m, aid, _ = _ready(world)
    wid = _withdraw(m, aid, 10 * YAP).json()["data"]["withdrawal_id"]
    world.owner.execute("UPDATE yapbet.app_user SET status = 'SUSPENDED' WHERE id = %s", (m.user_id,))
    with pytest.raises(service.AccountSuspended):
        service.request(world.pool, user_id=m.user_id, address_id=aid, gross=YAP, address_exists=True, strict=True)
    c.run_worker(world)
    assert _status(world, wid) == "REQUESTED"
    world.owner.execute("UPDATE yapbet.app_user SET status = 'ACTIVE' WHERE id = %s", (m.user_id,))
    c.run_worker(world)
    assert _status(world, wid) == "APPROVED"


def test_d8_review_threshold_is_the_configured_100_yap_and_the_anomaly_flag_forces_review(world: World) -> None:
    m, aid, _ = _ready(world, 500 * YAP)
    exactly = _withdraw(m, aid, 100 * YAP).json()["data"]
    above = _withdraw(m, aid, 100 * YAP + 1).json()["data"]
    assert exactly["review_required"] is False and above["review_required"] is True
    assert m.get(f"{W}/withdrawal-quote", address_id=str(aid), amount=str(100 * YAP + 1)).json()["data"][
        "review_expected"] is True  # fmt: skip
    op = c.staff_member(world)
    reviews = op.get("/api/v1/staff/wallet/withdrawal-reviews").json()["data"]
    assert [(x["withdrawal"]["withdrawal_id"], x["review_reasons"]) for x in reviews] == [
        (above["withdrawal_id"], ["AMOUNT_ABOVE_THRESHOLD"])]  # fmt: skip
    configured = c.client_as(c.app_with(world, YAPBET_WITHDRAWAL_REVIEW_YAP="250"), m)
    assert _withdraw(configured, aid, 200 * YAP).json()["data"]["review_required"] is False
    # anomaly flag (staff tooling sets it; minimal storage app_user.anomaly_flagged_at, DEC-9)
    pending = _withdraw(m, aid, YAP).json()["data"]["withdrawal_id"]
    world.owner.execute("UPDATE yapbet.app_user SET anomaly_flagged_at = now() WHERE id = %s", (m.user_id,))
    flagged = _withdraw(m, aid, YAP).json()["data"]
    assert flagged["review_required"] is True
    report = c.run_worker(world)
    assert report.flagged == 3 and _status(world, pending) == "REQUESTED"  # flagged after the request: reviewed
    reasons = {x["withdrawal"]["withdrawal_id"]: x["review_reasons"]
               for x in op.get("/api/v1/staff/wallet/withdrawal-reviews").json()["data"]}  # fmt: skip
    assert reasons[flagged["withdrawal_id"]] == ["ANOMALY_FLAG"] and reasons[pending] == ["ANOMALY_FLAG"]


# --- account receipts (T-SEC-55, T-PROP-05) and listMyAccountReceipts --------------------------------------------------


def test_t_sec_55_every_balance_change_yields_one_verifiable_receipt_for_its_owner_only(world: World) -> None:
    m, aid, sender = _ready(world)
    w = _withdraw(m, aid, 50 * YAP, key=(key := uuid4())).json()["data"]
    _withdraw(m, aid, 50 * YAP, key=key)  # a replay issues nothing
    c.run_worker(world)
    s = c.sign(world, w["withdrawal_id"])
    c.gateway(world).execute(s)
    c.run_worker(world)
    c.run_worker(world)  # a worker re-run issues nothing either
    c.ingest_all(world)
    page = m.get(f"{W}/receipts").json()
    data = page["data"]
    assert [(x["type"], x["record"].get("stage")) for x in data] == [
        ("WITHDRAWAL", "FINAL"), ("WITHDRAWAL", "REQUESTED"), ("DEPOSIT", None)]  # fmt: skip
    for item in data:
        env = {"record": item["record"], "key_id": item["key_id"], "signature": item["signature"]}
        result = c.verify(world, m.user_id, env, item["type"])
        assert result.record["receipt_id"] == item["receipt_id"] and item["subject"]["id"]
        assert str(m.user_id) not in str(item) and m.email not in str(item)
    final, requested, dep = (x["record"] for x in data)
    assert (dep["attribution"], dep["amount"], dep["sender"]) == ("DEPOSIT_CODE", str(300 * YAP), sender)
    assert requested["gross"] == str(50 * YAP) and requested["fee"] == str(f.MIN_FEE) and requested["returned"] == "0"
    assert final["tx_id"] == s.yap_tx_id.hex() and final["from_address"] == world.reserve.hot
    assert int(final["gross"]) == int(final["net"]) + int(final["fee"]) + int(final["returned"])
    assert [x["type"] for x in m.get(f"{W}/receipts", type="DEPOSIT").json()["data"]] == ["DEPOSIT"]
    first = m.get(f"{W}/receipts", limit=2).json()
    rest = m.get(f"{W}/receipts", limit=2, cursor=first["next_cursor"]).json()
    assert [x["receipt_id"] for x in first["data"] + rest["data"]] == [x["receipt_id"] for x in data]
    problem(m.get(f"{W}/receipts", type="PREDICTION"), 400, "VALIDATION_FAILED")
    other = world.sign_up("Other")
    assert other.get(f"{W}/receipts").json()["data"] == []
    problem(other.get(f"{W}/receipts", cursor=first["next_cursor"]), 400, "INVALID_CURSOR")
    with pytest.raises(Exception, match="E_CONTEXT_MISMATCH"):  # another member's account never verifies (T-SEC-35)
        c.verify(world, other.user_id, {"record": dep, "key_id": data[2]["key_id"],
                                        "signature": data[2]["signature"]}, "DEPOSIT")  # fmt: skip
    assert world.scalar("SELECT count(*) FROM account_receipt WHERE user_id = %s", (m.user_id,)) == 3


class _Rollback(Exception):  # noqa: N818 - control flow of the property test
    pass


def test_t_prop_05_seeded_round_trip_of_account_receipt_records(world: World) -> None:
    """Seeded random deposits and withdrawal stages through the C builders: each stored JCS body re-parses and
    re-canonicalises to the same bytes, satisfies the §5.11 identities and verifies with ``yapbet_canonical``.
    The synthetic rows are rolled back (they would not balance the ledger)."""
    rng = random.Random(20261202)
    issuer = c.issuer(world)
    member = world.sign_up("Prop")
    for i in range(12):
        amount = rng.randrange(1, 10**12)
        tid = f.record_chain_tx(world.owner, sender=f.tyap_address(), recipient=world.reserve.hot, amount=amount)
        gross = rng.randrange(2_000_000, 10**15)
        fee = rng.choice([f.MIN_FEE, FEE_NEW])
        made: list[Any] = []
        with pytest.raises(_Rollback), transaction(world.pool, strict_lock_order=True) as tx:
            dep_id = uuid7()
            tx.execute("INSERT INTO deposit (id, yap_tx_id, purpose, status, user_id) VALUES (%s, %s, 'MEMBER', "
                       "'CREDITED', %s)", (dep_id, tid, member.user_id))  # fmt: skip
            attribution = rng.choice(sorted(wallet_receipts.ATTRIBUTIONS))
            made.append(("DEPOSIT", wallet_receipts.deposit_credited(tx, issuer, dep_id, attribution=attribution)))
            w = wallet_receipts.WithdrawalFacts(uuid7(), member.user_id, f.tyap_address(), gross, fee, gross - fee,
                                                False, tx.now())  # fmt: skip
            for stage in ("REQUESTED", "REJECTED"):
                made.append(("WITHDRAWAL", wallet_receipts.withdrawal_stage(tx, issuer, w, stage)))
            raise _Rollback
        for kind, receipt in made:
            assert receipt is not None and receipt.created
            body = canonicalize(receipt.envelope["record"])
            assert canonicalize(parse_canonical_value(body)) == body
            c.verify(world, member.user_id, receipt.envelope, kind)
        rec = made[0][1].envelope["record"]
        assert (rec["amount"], rec["attribution"]) == (str(amount), attribution), i
        req, rej = made[1][1].envelope["record"], made[2][1].envelope["record"]
        assert int(req["gross"]) == int(req["net"]) + int(req["fee"]) and req["returned"] == "0"
        assert int(rej["gross"]) == int(rej["net"]) + int(rej["fee"]) == int(rej["returned"]) == gross
    assert world.scalar("SELECT count(*) FROM account_receipt") == 0


# --- getChainStatus, rate limits, privacy of ids ----------------------------------------------------------------------


def test_chain_status_shows_the_own_node_view_and_pauses(world: World) -> None:
    m = world.sign_up("Chain")
    data = m.get("/api/v1/chain/status").json()["data"]
    assert data["network"]["chain_id"] == f.CHAIN_ID and data["last_block_height"] is None
    assert data["stalled"] is True and data["node_reachable"] is False and data["deposits_delayed"] is True
    assert data["withdrawals"] == {"paused": False, "reason": None, "queued": True}
    world.owner.execute("UPDATE yapbet.chain_network SET cursor_height = 42, cursor_updated_at = yapbet.yb_now()")
    world.set_flag("withdrawals_frozen", True)
    data = m.get("/api/v1/chain/status").json()["data"]
    assert data["last_block_height"] == 42 and data["stalled"] is False and data["node_reachable"] is True
    assert data["withdrawals"] == {"paused": True, "reason": "OPERATOR_PAUSE", "queued": False}
    assert c.staff_member(world, "MODERATOR").get("/api/v1/chain/status").status_code == 200  # auth §7.2 row 57
    problem(world.client().get("/api/v1/chain/status"), 401, "NOT_AUTHENTICATED")
    problem(m.get("/api/v1/chain/status", x="1"), 400, "VALIDATION_FAILED")


_LIMITS = ("wallet_read.user_minute=2/3600,withdrawal_quote.user_hour=1/3600,withdrawal_request.user_day=1/86400,"
           "withdrawal_address_add.user_day=1/86400,wallet_protective.user_day=2/86400,"
           "deposit_code_rotate.user_day=1/86400,grant_claim.user_day=1/86400")  # fmt: skip


def test_t_sec_54_wallet_limits_answer_429_with_retry_after_and_consume_no_idempotency_key(world: World) -> None:
    m, aid, _ = _ready(world)
    w = c.client_as(c.app_with(world, YAPBET_RATE_LIMITS=_LIMITS), m)
    reads = [w.get(W), w.get(f"{W}/history"), w.get("/api/v1/chain/status")]
    assert [r.status_code for r in reads] == [200, 200, 429]
    body = reads[2].json()
    assert int(reads[2].headers["Retry-After"]) >= 1 and body["params"] == {"retry_after_seconds": int(
        reads[2].headers["Retry-After"])} and "wallet" not in body["detail"]  # fmt: skip
    assert w.get(f"{W}/withdrawal-quote", address_id=str(aid), amount=str(YAP)).status_code == 200
    assert w.get(f"{W}/withdrawal-quote", address_id=str(aid), amount=str(YAP)).status_code == 429
    assert _withdraw(w, aid, YAP).status_code == 201
    key = uuid4()
    problem(_withdraw(w, aid, YAP, key=key), 429, "RATE_LIMITED")
    assert world.scalar("SELECT count(*) FROM idempotency_record WHERE key = %s", (key,)) == 0
    assert w.post(f"{W}/addresses", {"address": f.tyap_address()}).status_code == 201
    problem(w.post(f"{W}/addresses", {"address": f.tyap_address()}), 429, "RATE_LIMITED")
    assert w.post(f"{W}/deposit-code/rotation").status_code == 201
    problem(w.post(f"{W}/deposit-code/rotation"), 429, "RATE_LIMITED")
    wid = world.scalar("SELECT id FROM withdrawal WHERE user_id = %s", (m.user_id,))
    assert _cancel(w, str(wid)).status_code == 200
    second = world.add_address(m)
    assert w.client.delete(f"{W}/addresses/{second}", headers=w.headers()).status_code == 204
    problem(_cancel(w, str(wid)), 429, "RATE_LIMITED")  # protective actions share 30/day (here 2)
    assert w.post(f"{W}/welcome-grant/claim").status_code == 409  # counted only when applied: a refusal rolls back
    problem(w.get(f"{W}/withdrawal-quote", address_id=str(uuid4()), amount=str(YAP)), 404, "NOT_FOUND")  # 404 first


def test_t_sec_42_other_members_ids_are_the_same_404_everywhere(world: World) -> None:
    """A foreign id is answered exactly like an unknown id of the same kind (api.md §8.2, PRV-T5)."""
    m, aid, _ = _ready(world)
    wid = _withdraw(m, aid, 10 * YAP).json()["data"]["withdrawal_id"]
    other = world.sign_up("Other")
    world.step_up(other)
    nobody = str(uuid4())
    pairs = [
        (other.get(f"{W}/withdrawals/{wid}"), other.get(f"{W}/withdrawals/{nobody}")),
        (_cancel(other, wid), _cancel(other, nobody)),
        (other.client.delete(f"{W}/addresses/{aid}", headers=other.headers()),
         other.client.delete(f"{W}/addresses/{nobody}", headers=other.headers())),
        (other.get(f"{W}/withdrawal-quote", address_id=str(aid), amount=str(10 * YAP)),
         other.get(f"{W}/withdrawal-quote", address_id=nobody, amount=str(10 * YAP))),
        (_withdraw(other, aid, 10 * YAP), _withdraw(other, nobody, 10 * YAP)),
    ]  # fmt: skip
    for foreign, unknown in pairs:
        assert without_volatile(problem(foreign, 404, "NOT_FOUND")) == without_volatile(
            problem(unknown, 404, "NOT_FOUND"))  # fmt: skip
    assert _status(world, wid) == "REQUESTED"


def test_t_sec_35_another_members_deposit_never_verifies_an_address(world: World) -> None:
    alice, bob = world.sign_up("Alice"), world.sign_up("Bob")
    shared = f.tyap_address()
    world.add_address(bob, shared)
    c.deposit(world, alice, 5 * YAP, sender=shared)  # Alice's code from an address Bob registered
    assert world.balance(alice.user_id) == 5 * YAP and world.balance(bob.user_id) == 0
    assert bob.get(f"{W}/addresses").json()["data"][0]["status"] == "UNVERIFIED"
    assert world.scalar("SELECT count(*) FROM outbox_message WHERE template = 'wallet_address_verified'") == 0


def test_t_api_05_history_cursor_is_stable_under_concurrent_inserts(world: World) -> None:
    m = world.sign_up("Hist")
    for _ in range(6):
        world.credit_deposit(m.user_id, YAP)
    before = {x["entry_id"] for x in m.get(f"{W}/history", limit=100).json()["data"]}
    seen: list[str] = []
    stop = threading.Event()

    def writer() -> None:
        while not stop.is_set():
            world.credit_deposit(m.user_id, YAP)

    t = threading.Thread(target=writer)
    t.start()
    try:
        page = m.get(f"{W}/history", limit=2).json()
        seen += [x["entry_id"] for x in page["data"]]
        while page["next_cursor"]:
            page = m.get(f"{W}/history", limit=2, cursor=page["next_cursor"]).json()
            seen += [x["entry_id"] for x in page["data"]]
    finally:
        stop.set()
        t.join()
    assert len(seen) == len(set(seen))  # no duplicates
    assert before <= set(seen)  # every row that existed before the first page is returned once


def test_wallet_notices_and_audit_of_address_and_request(world: World) -> None:
    m, aid, _ = _ready(world)
    wid = _withdraw(m, aid, 10 * YAP).json()["data"]["withdrawal_id"]
    rows = dict(world.scalar(
        "SELECT array_agg(ARRAY[template, payload::text]) FROM outbox_message WHERE user_id = %s AND template "
        "IN ('wallet_address_added','wallet_address_verified','withdrawal_requested')", (m.user_id,)))  # fmt: skip
    assert set(rows) == {"wallet_address_added", "wallet_address_verified", "withdrawal_requested"}
    addr = world.scalar("SELECT address FROM withdrawal_address WHERE id = %s", (aid,))
    assert addr not in rows["withdrawal_requested"] and addr[:10] in rows["withdrawal_requested"]
    for action in ("WITHDRAWAL_ADDRESS_ADDED", "WITHDRAWAL_ADDRESS_VERIFIED", "WITHDRAWAL_REQUESTED"):
        assert world.scalar("SELECT count(*) FROM audit_event WHERE action = %s", (action,)) == 1, action
    assert world.scalar("SELECT target_id FROM audit_event WHERE action = 'WITHDRAWAL_REQUESTED'") == UUID(wid)
