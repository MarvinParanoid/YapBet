"""Stream C (M1.5): the staff wallet console on a real PostgreSQL 18 — withdrawal rejection, grant budget, manual
freeze and unfreeze (operator only, only after a later passing reconciliation, never a ``RECONCILE_STALLED`` freeze,
alert on every unfreeze), suspense deposits (list, attribute with proof, return), the 50/day staff limit and the
audit coverage of every staff wallet action (SEC-ST5, SEC-ST9, SEC-W7, SEC-W9, SEC-W10, SEC-W12, T-SEC-56)."""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID, uuid4, uuid7

import pytest

from tests.identity.flows import *  # noqa: F403
from tests.identity.flows import DAY, Member, World, problem
from tests.support import factories as f
from tests.transfers import c_support as c
from tests.transfers.c_support import FEE_NEW, YAP, W

pytestmark = pytest.mark.db

S = "/api/v1/staff/wallet"


def _review_withdrawal(world: World, amount: int = 40 * YAP) -> tuple[Member, str]:
    m = world.sign_up("New")
    world.credit_deposit(m.user_id, 100 * YAP)
    aid = world.add_address(m)
    r = m.post(f"{W}/withdrawals", {"address_id": str(aid), "amount": str(amount), "fee": str(FEE_NEW)})
    assert r.status_code == 201 and r.json()["data"]["review_required"] is True, r.text
    return m, str(r.json()["data"]["withdrawal_id"])


def _actions(world: World, action: str) -> int:
    return int(world.scalar("SELECT count(*) FROM audit_event WHERE action = %s", (action,)))


def _reserve_pass(world: World) -> None:
    """A passing reserve reconciliation that started now (the gateway's run; the owner stands in)."""
    world.owner.execute(
        """INSERT INTO yapbet.invariant_check_run (id, kind, started_at, finished_at, ok, failures, cut_height,
                  chain_balance, mirror_balance, result, explained_low, explained_high, run_trigger)
           VALUES (%s, 'RESERVE', clock_timestamp(), clock_timestamp(), true, '[]', 7, 0, 0, 'PASS', 0, 0,
                   'SCHEDULED')""",
        (uuid7(),),
    )


# --- staffRejectWithdrawal ------------------------------------------------------------------------------------------


def test_staff_rejection_releases_the_funds_tells_the_category_only_and_is_audited(world: World) -> None:
    m, wid = _review_withdrawal(world)
    op = c.staff_member(world)
    url = f"{S}/withdrawals/{wid}/rejection"
    problem(op.post(url, {}), 400, "VALIDATION_FAILED")
    problem(op.post(f"{S}/withdrawals/{uuid4()}/rejection", {"reason": "x"}), 404, "NOT_FOUND")
    problem(m.post(url, {"reason": "x"}), 404, "NOT_FOUND")  # members: the route does not exist
    problem(c.staff_member(world, "MODERATOR").post(url, {"reason": "x"}), 404, "NOT_FOUND")  # OPERATOR only
    key = uuid4()
    reason = "address linked to a reported account (case 17)"
    r = op.post(url, {"reason": reason}, key=key)
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert (data["withdrawal"]["status"], data["withdrawal"]["end_reason"]) == ("REJECTED", "STAFF_REJECTED")
    assert UUID(data["audit_event_id"]) and world.balance(m.user_id) == 100 * YAP
    assert op.post(url, {"reason": reason}, key=key).content == r.content
    problem(op.post(url, {"reason": "again"}), 409, "INVALID_STATE")
    assert world.scalar("SELECT reason FROM audit_event WHERE action = 'STAFF_WITHDRAWAL_REJECTED'") == reason
    payload = world.scalar("SELECT payload FROM outbox_message WHERE template = 'withdrawal_rejected'")
    assert payload["end_reason"] == "STAFF_REJECTED" and reason not in str(payload)
    assert [(t, s) for t, s, _ in c.receipts_of(world, m.user_id)] == [("WITHDRAWAL", "REQUESTED"),
                                                                        ("WITHDRAWAL", "REJECTED")]  # fmt: skip
    env = m.get(f"{W}/receipts").json()["data"][0]
    c.verify(world, m.user_id, {k: env[k] for k in ("record", "key_id", "signature")}, "WITHDRAWAL")
    assert m.get(f"{W}/withdrawals/{wid}").json()["data"]["end_reason"] == "STAFF_REJECTED"


def test_staff_actions_need_the_step_up_and_count_50_a_day(world: World) -> None:
    _, wid = _review_withdrawal(world)
    op = c.staff_member(world)
    world.clock.advance(6 * 60)
    problem(op.post(f"{S}/withdrawals/{wid}/rejection", {"reason": "x"}), 403, "STEP_UP_REQUIRED")
    problem(op.get(f"{S}/grant-budget"), 403, "STEP_UP_REQUIRED")
    problem(op.get(f"{S}/suspense-deposits"), 403, "STEP_UP_REQUIRED")
    problem(op.post(f"{S}/freeze", {"scope": ["WITHDRAWALS"], "reason": "x"}), 403, "STEP_UP_REQUIRED")
    world.step_up(op)
    limited = c.client_as(c.app_with(world, YAPBET_RATE_LIMITS="staff_wallet.staff_day=2/86400"), op)
    assert limited.post(f"{S}/freeze", {"scope": ["WITHDRAWALS"], "reason": "drill"}).status_code == 200
    assert limited.post(f"{S}/freeze", {"scope": ["SETTLEMENT"], "reason": "drill"}).status_code == 200
    r = limited.post(f"{S}/withdrawals/{wid}/rejection", {"reason": "x"})
    problem(r, 429, "RATE_LIMITED")
    assert int(r.headers["Retry-After"]) >= 1 and world.scalar("SELECT status FROM withdrawal") == "COOLING_OFF"


# --- grant budget -----------------------------------------------------------------------------------------------------


def test_grant_budget_shows_funding_credits_caps_and_the_last_day(world: World) -> None:
    world.fund_grant_budget(250 * YAP)
    world.publish_grant_policy(daily_cap=5, per_inviter_cap=3)
    alice = world.sign_up("Alice")
    cid = world.grant_ready_community(alice)
    bob = world.sign_up("Bob")
    assert world.join(bob, world.invite(alice, cid)).json()["data"]["welcome_grant"]["status"] == "CREDITED"
    op = c.staff_member(world)
    data = op.get(f"{S}/grant-budget").json()["data"]
    assert (data["funded_total"], data["credited_total"], data["remaining"]) == (
        str(250 * YAP), str(100 * YAP), str(150 * YAP))  # fmt: skip
    assert data["caps"] == {"per_inviter": 3, "per_community": 0, "per_day": 5} and data["paused"] is False
    assert (data["grants_last_24h"], data["refusals_last_24h"], data["grant_amount"]) == (1, 0, str(100 * YAP))
    problem(c.staff_member(world, "MODERATOR").get(f"{S}/grant-budget"), 404, "NOT_FOUND")
    problem(bob.get(f"{S}/grant-budget"), 404, "NOT_FOUND")


# --- freeze and unfreeze (SEC-W10) ------------------------------------------------------------------------------------


def test_freeze_by_any_staff_unfreeze_by_operator_only_after_a_later_pass(world: World,
                                                                          caplog: pytest.LogCaptureFixture) -> None:  # fmt: skip
    m = world.sign_up("Member")
    mod, op = c.staff_member(world, "MODERATOR"), c.staff_member(world)
    problem(m.post(f"{S}/freeze", {"scope": ["WITHDRAWALS"], "reason": "x"}), 404, "NOT_FOUND")
    problem(mod.post(f"{S}/freeze", {"scope": ["NOTHING"], "reason": "x"}), 400, "VALIDATION_FAILED")
    r = mod.post(f"{S}/freeze", {"scope": ["WITHDRAWALS", "EXPOSURE"], "reason": "suspicious outflow"})
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["withdrawals_freeze"]["frozen"] and data["exposure_freeze"]["frozen"]
    assert data["withdrawals_freeze"]["source"] == "STAFF" and data["withdrawals_freeze"]["cause"] == "MANUAL"
    assert data["withdrawals_freeze"]["audit_event_id"] == data["audit_event_id"]
    assert data["settlement_freeze"]["frozen"] is False
    assert _actions(world, "STAFF_WALLET_FROZEN") == 1
    world.credit_deposit(m.user_id, 50 * YAP)
    aid_member = world.add_address(m)
    problem(m.post(f"{W}/withdrawals", {"address_id": str(aid_member), "amount": str(10 * YAP), "fee": str(FEE_NEW)}),
            503, "WITHDRAWALS_PAUSED")  # fmt: skip
    unfreeze = {"scope": ["WITHDRAWALS", "EXPOSURE"], "reason": "reconciled"}
    problem(mod.post(f"{S}/unfreeze", unfreeze), 404, "NOT_FOUND")  # OPERATOR only
    body = problem(op.post(f"{S}/unfreeze", unfreeze), 409, "INVALID_STATE")
    assert body["params"] == {"flag": "exposure_frozen", "cause": "MANUAL"} and "cannot be lifted" in body["detail"]
    assert world.scalar("SELECT count(*) FROM system_flag WHERE active") == 2
    _reserve_pass(world)
    caplog.set_level(logging.WARNING, logger="yapbet.transfers.staff_actions")
    r = op.post(f"{S}/unfreeze", unfreeze)
    assert r.status_code == 200, r.text
    assert r.json()["data"]["withdrawals_freeze"]["frozen"] is False
    assert world.scalar("SELECT count(*) FROM system_flag WHERE active") == 0
    assert _actions(world, "STAFF_WALLET_UNFROZEN") == 1
    assert any(getattr(rec, "event", None) == "WalletUnfrozen" or "WalletUnfrozen" in rec.getMessage()
               for rec in caplog.records)  # fmt: skip
    assert m.post(f"{W}/withdrawals", {"address_id": str(aid_member), "amount": str(10 * YAP),
                                        "fee": str(FEE_NEW)}).status_code == 201  # fmt: skip


def test_unfreeze_never_lifts_a_stalled_freeze_or_while_a_sender_is_halted(world: World) -> None:
    op = c.staff_member(world)
    world.owner.execute(  # the gateway's escalation freeze
        """INSERT INTO yapbet.system_flag (name, active, reason, cause, set_by)
           VALUES ('settlement_frozen', true, 'stalled', 'RECONCILE_STALLED', 'gateway')""")  # fmt: skip
    _reserve_pass(world)
    body = problem(op.post(f"{S}/unfreeze", {"scope": ["SETTLEMENT"], "reason": "x"}), 409, "INVALID_STATE")
    assert body["params"]["cause"] == "RECONCILE_STALLED"
    assert op.post(f"{S}/freeze", {"scope": ["WITHDRAWALS"], "reason": "halt drill"}).status_code == 200
    m = world.sign_up("M")
    world.credit_deposit(m.user_id, 50 * YAP)
    world.set_flag("withdrawals_frozen", False)
    world.clock.advance(8 * DAY)
    world.step_up(m)
    aid = world.add_address(m)
    wid = m.post(f"{W}/withdrawals", {"address_id": str(aid), "amount": str(10 * YAP),
                                      "fee": str(FEE_NEW)}).json()["data"]["withdrawal_id"]  # fmt: skip
    world.clock.advance(DAY + 1)
    c.run_worker(world)
    s = c.sign(world, wid)
    c.gateway(world).status(s, "BROADCAST", "UNKNOWN")
    world.owner.execute("UPDATE yapbet.chain_intent SET status = 'HALTED', halted_reason = 'foreign nonce use' "
                        "WHERE id = %s", (s.intent_id,))  # fmt: skip
    op2 = c.staff_member(world)
    assert op2.post(f"{S}/freeze", {"scope": ["WITHDRAWALS"], "reason": "halted"}).status_code == 200
    _reserve_pass(world)
    body = problem(op2.post(f"{S}/unfreeze", {"scope": ["WITHDRAWALS"], "reason": "x"}), 409, "INVALID_STATE")
    assert body["params"]["reason"] == "SIGNING_HALTED"
    assert world.scalar("SELECT active FROM system_flag WHERE name = 'withdrawals_frozen'") is True


# --- suspense deposits (SEC-W12) --------------------------------------------------------------------------------------


def _suspense(world: World, amount: int, memo: bytes = b"") -> tuple[UUID, str]:
    sender = f.tyap_address()
    tid = c.deposit(world, None, amount, sender=sender, memo=memo)
    did = world.scalar("SELECT id FROM deposit WHERE yap_tx_id = %s", (tid,))
    assert world.scalar("SELECT status FROM deposit WHERE id = %s", (did,)) == "SUSPENSE"
    return UUID(str(did)), sender


def test_suspense_list_attribution_with_proof_and_return(world: World) -> None:
    alice = world.sign_up("Alice")
    unknown, _ = _suspense(world, 3 * YAP, memo=b"AAAABBBBCCCCDDDD")
    plain, sender = _suspense(world, 5 * YAP)
    dust, _ = _suspense(world, 500)
    op = c.staff_member(world)
    page = op.get(f"{S}/suspense-deposits").json()
    assert [x["deposit_id"] for x in page["data"]] == [str(unknown), str(plain), str(dust)]  # oldest first
    reasons = {x["deposit_id"]: x["suspense_reason"] for x in page["data"]}
    assert reasons == {str(unknown): "UNKNOWN_CODE", str(plain): "NO_CODE", str(dust): "NO_CODE"}
    first = op.get(f"{S}/suspense-deposits", limit=1).json()
    assert op.get(f"{S}/suspense-deposits", limit=5, cursor=first["next_cursor"]).json()["data"][0]["deposit_id"] \
        == str(plain)  # fmt: skip
    problem(op.get(f"{S}/suspense-deposits", status="X"), 400, "VALIDATION_FAILED")
    url = f"{S}/suspense-deposits/{plain}/attribution"
    body = {
        "user_id": str(alice.user_id),
        "reason": "ticket 42",
        "proof": "later deposit from the sender with her code",
        "case_id": "SUP-42",
    }
    problem(op.post(url, {"user_id": str(alice.user_id), "reason": "x", "case_id": "SUP-42"}), 400,
            "VALIDATION_FAILED")  # proof needed  # fmt: skip
    problem(op.post(url, {k: v for k, v in body.items() if k != "case_id"}), 400, "VALIDATION_FAILED")  # SEC-W12
    problem(op.post(f"{S}/suspense-deposits/{uuid4()}/attribution", body), 404, "NOT_FOUND")
    problem(op.post(url, body | {"user_id": str(op.user_id)}), 404, "NOT_FOUND")  # staff hold no YAP (SEC-ST2)
    r = op.post(url, body)
    assert r.status_code == 200, r.text
    dep = r.json()["data"]["deposit"]
    assert (dep["status"], dep["credited_user_id"], dep["sender_address"]) == ("CREDITED", str(alice.user_id), sender)
    assert world.balance(alice.user_id) == 5 * YAP
    reason = world.scalar("SELECT reason FROM audit_event WHERE action = 'STAFF_DEPOSIT_ATTRIBUTED'")
    assert "ticket 42" in reason and "later deposit" in reason
    assert world.scalar("SELECT case_id FROM audit_event WHERE action = 'STAFF_DEPOSIT_ATTRIBUTED'") == "SUP-42"
    receipt = alice.get(f"{W}/receipts").json()["data"][0]
    assert receipt["record"]["attribution"] == "STAFF" and receipt["subject"] == {"type": "DEPOSIT", "id": str(plain)}
    c.verify(world, alice.user_id, {k: receipt[k] for k in ("record", "key_id", "signature")}, "DEPOSIT")
    assert world.scalar("SELECT count(*) FROM outbox_message WHERE template = 'deposit_credited'") == 1
    problem(op.post(url, body), 409, "INVALID_STATE")  # credited once
    resolved = op.get(f"{S}/suspense-deposits", status="RESOLVED").json()["data"]
    assert [x["deposit_id"] for x in resolved] == [str(plain)] and resolved[0]["resolved_at"]
    ret = f"{S}/suspense-deposits/{unknown}/return"
    problem(op.post(f"{S}/suspense-deposits/{dust}/return", {"reason": "x", "case_id": "SUP-1"}), 422,
            "WITHDRAWAL_BELOW_FEE")  # fmt: skip
    world.set_flag("withdrawals_frozen", True)
    problem(op.post(ret, {"reason": "sender asked"}), 400, "VALIDATION_FAILED")  # case id mandatory (SEC-W12)
    problem(op.post(ret, {"reason": "sender asked", "case_id": "SUP-7"}), 503, "WITHDRAWALS_PAUSED")
    world.set_flag("withdrawals_frozen", False)
    r = op.post(ret, {"reason": "sender asked", "case_id": "SUP-7"})
    assert r.status_code == 200 and r.json()["data"]["deposit"]["status"] == "SUSPENSE"
    ob = world.scalar("SELECT amount FROM chain_obligation WHERE deposit_id = %s", (unknown,))
    assert ob == 3 * YAP - f.MIN_FEE
    assert _actions(world, "STAFF_DEPOSIT_RETURNED") == 1
    assert world.scalar("SELECT case_id FROM audit_event WHERE action = 'STAFF_DEPOSIT_RETURNED'") == "SUP-7"
    problem(op.post(ret, {"reason": "again", "case_id": "SUP-7"}), 409, "INVALID_STATE")


# --- T-SEC-56: audit coverage of the wallet actions ------------------------------------------------------------------


def test_t_sec_56_each_wallet_action_writes_exactly_one_event_under_its_sec_al2_name(world: World) -> None:
    """Each audited action of the wallet writes exactly one event with its SEC-AL2 name in the action's
    transaction; nothing else is audited by it, and the event never contains a deposit code."""
    m = world.sign_up("Audited")
    world.credit_deposit(m.user_id, 100 * YAP)
    op = c.staff_member(world)

    def delta(action: str, fn: Any) -> dict[str, int]:
        before = dict(world.scalar("SELECT coalesce(jsonb_object_agg(action, n), '{}') FROM (SELECT action, count(*) n "
                                   "FROM audit_event GROUP BY action) x") or {})  # fmt: skip
        fn()
        after = dict(world.scalar("SELECT coalesce(jsonb_object_agg(action, n), '{}') FROM (SELECT action, count(*) n "
                                  "FROM audit_event GROUP BY action) x") or {})  # fmt: skip
        changed = {k: int(after[k]) - int(before.get(k, 0)) for k in after if int(after[k]) != int(before.get(k, 0))}
        assert changed == {action: 1}, (action, changed)
        return changed

    code = c.code_of(m)
    delta("DEPOSIT_CODE_ROTATED", lambda: m.post(f"{W}/deposit-code/rotation"))
    aid_box: list[UUID] = []
    delta("WITHDRAWAL_ADDRESS_ADDED", lambda: aid_box.append(world.add_address(m)))
    wid_box: list[str] = []

    def request() -> None:
        r = m.post(f"{W}/withdrawals", {"address_id": str(aid_box[0]), "amount": str(20 * YAP), "fee": str(FEE_NEW)})
        wid_box.append(r.json()["data"]["withdrawal_id"])

    delta("WITHDRAWAL_REQUESTED", request)
    delta("WITHDRAWAL_CANCELLED", lambda: m.post(f"{W}/withdrawals/{wid_box[0]}/cancellation"))
    delta("WITHDRAWAL_ADDRESS_REVOKED", lambda: m.client.delete(f"{W}/addresses/{aid_box[0]}", headers=m.headers()))
    aid2 = world.add_address(m)
    r = m.post(f"{W}/withdrawals", {"address_id": str(aid2), "amount": str(20 * YAP), "fee": str(FEE_NEW)})
    w2 = r.json()["data"]["withdrawal_id"]
    delta("STAFF_WITHDRAWAL_REJECTED", lambda: op.post(f"{S}/withdrawals/{w2}/rejection", {"reason": "r"}))
    delta("STAFF_WALLET_FROZEN", lambda: op.post(f"{S}/freeze", {"scope": ["SETTLEMENT"], "reason": "r"}))
    _reserve_pass(world)
    delta("STAFF_WALLET_UNFROZEN", lambda: op.post(f"{S}/unfreeze", {"scope": ["SETTLEMENT"], "reason": "r"}))
    did, _ = _suspense(world, 2 * YAP)
    delta(
        "STAFF_DEPOSIT_ATTRIBUTED",
        lambda: op.post(
            f"{S}/suspense-deposits/{did}/attribution",
            {"user_id": str(m.user_id), "reason": "r", "proof": "p", "case_id": "C-1"},
        ),
    )
    did2, _ = _suspense(world, 2 * YAP)
    delta(
        "STAFF_DEPOSIT_RETURNED",
        lambda: op.post(f"{S}/suspense-deposits/{did2}/return", {"reason": "r", "case_id": "C-2"}),
    )
    dump = str(world.scalar("SELECT jsonb_agg(to_jsonb(a)) FROM audit_event a"))
    assert code not in dump and code.lower() not in dump
