"""Stream E: staff accounts (``yapbet-admin create-staff``) and the staff wallet subset — withdrawal reviews, approval,
reconciliation (M1.3 contracts §3.1, §6.5; auth SEC-ST1–ST5, SEC-W7, SEC-UP1) — on a real PostgreSQL 18."""

from __future__ import annotations

import json
from uuid import UUID, uuid4, uuid7

import pytest

from tests.identity.flows import *  # noqa: F403
from tests.identity.flows import DAY, ORIGIN, YAP, Member, World, problem, without_volatile
from tests.support import factories as f
from yapbet.api import auth
from yapbet.cli import admin
from yapbet.db.tx import transaction
from yapbet.errors import Forbidden, InvalidState
from yapbet.identity import staff
from yapbet.identity.sessions import AuthMethod, Principal
from yapbet.platform.errors import ProblemError
from yapbet.transfers.withdrawals import worker

pytestmark = pytest.mark.db

REVIEWS = "/api/v1/staff/wallet/withdrawal-reviews"
RECON = "/api/v1/staff/wallet/reconciliation"


def _staff(world: World, role: str = "OPERATOR") -> Member:
    email = f"{role.lower()}-{uuid4().hex[:6]}@staff.example.org"
    with transaction(world.pool, strict_lock_order=True) as tx:
        staff.create_staff(tx, email=email, display_name=role.title(), role=role, granted_by=world.operator)
    return world.log_in(email)


def _review_withdrawal(world: World) -> tuple[Member, str]:
    m = world.sign_up("New")
    world.credit_deposit(m.user_id, 100 * YAP)
    aid = world.add_address(m)
    r = m.post("/api/v1/users/me/wallet/withdrawals", {"address_id": str(aid), "amount": str(40 * YAP),
                                                      "fee": str(f.MIN_FEE + f.ACCOUNT_CREATION_FEE)})  # fmt: skip
    assert r.status_code == 201 and r.json()["data"]["review_required"] is True, r.text
    return m, str(r.json()["data"]["withdrawal_id"])


# --- create-staff -----------------------------------------------------------------------------------------------------


def test_create_staff_rules(world: World) -> None:
    alice = world.sign_up("Alice")
    world.create_community(alice)
    with transaction(world.pool, strict_lock_order=True) as tx, pytest.raises(InvalidState, match="community member"):
        staff.create_staff(tx, email=alice.email, display_name="A", role="OPERATOR", granted_by=world.operator)
    with transaction(world.pool, strict_lock_order=True) as tx, pytest.raises(Forbidden):
        staff.create_staff(tx, email="x@staff.example.org", display_name="X", role="MODERATOR", granted_by=None)
    with transaction(world.pool, strict_lock_order=True) as tx, pytest.raises(Forbidden):
        staff.create_staff(tx, email="y@staff.example.org", display_name="Y", role="MODERATOR",
                           granted_by=alice.user_id)  # fmt: skip
    with transaction(world.pool, strict_lock_order=True) as tx:
        made = staff.create_staff(tx, email="Mod@Staff.Example.org", display_name="Mod", role="MODERATOR",
                                  granted_by=world.operator)  # fmt: skip
    with transaction(world.pool, strict_lock_order=True) as tx:
        again = staff.create_staff(tx, email="mod@staff.example.org", display_name="Mod", role="MODERATOR",
                                   granted_by=world.operator)  # fmt: skip
    assert made.created and not again.created and again.user_id == made.user_id
    assert world.scalar("SELECT count(*) FROM ledger_account WHERE user_id = %s", (made.user_id,)) == 0
    assert world.scalar("SELECT count(*) FROM audit_event WHERE action = 'STAFF_GRANTED'") == 1


def test_create_staff_command_bootstraps_the_first_operator(db: object, settings: object, capsys: pytest.CaptureFixture[str],
                                                            monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    env = db.env()  # type: ignore[attr-defined]
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    assert admin.main(["create-staff", "--email", "root@staff.example.org", "--display-name", "Root",
                       "--role", "OPERATOR"]) == 0  # fmt: skip
    out = json.loads(capsys.readouterr().out)
    assert out["role"] == "OPERATOR" and out["created"] is True
    # an operator exists now: a further grant needs --granted-by
    assert admin.main(["create-staff", "--email", "two@staff.example.org", "--display-name", "Two",
                       "--role", "MODERATOR"]) == 3  # fmt: skip
    assert admin.main(["create-staff", "--email", "two@staff.example.org", "--display-name", "Two",
                       "--role", "MODERATOR", "--granted-by", out["user_id"]]) == 0  # fmt: skip


# --- routes exist only for staff ----------------------------------------------------------------------------------------


def test_staff_routes_are_404_for_everyone_else(world: World) -> None:
    alice = world.sign_up("Alice")
    unknown = problem(alice.get("/api/v1/staff/wallet/no-such-route"), 404, "NOT_FOUND")
    for who in (alice.client, world.client()):
        for r in (who.get(REVIEWS), who.get(RECON)):
            assert without_volatile(problem(r, 404, "NOT_FOUND")) == without_volatile(unknown)
    r = alice.post(f"/api/v1/staff/wallet/withdrawals/{uuid4()}/approval", {"reason": "x"})
    problem(r, 404, "NOT_FOUND")
    mod = _staff(world, "MODERATOR")
    problem(mod.get(REVIEWS), 404, "NOT_FOUND")  # OPERATOR only
    assert mod.get(RECON).status_code == 200  # OPERATOR and MODERATOR (OpenAPI staffSession)


# --- reviews and approval -----------------------------------------------------------------------------------------------


def test_review_list_approval_and_worker_approval_after_cooling_off(world: World) -> None:
    member, wid = _review_withdrawal(world)
    op = _staff(world)
    page = op.get(REVIEWS).json()
    assert len(page["data"]) == 1 and page["next_cursor"] is None
    review = page["data"][0]
    assert review["withdrawal"]["withdrawal_id"] == wid and review["user_id"] == str(member.user_id)
    assert review["review_reasons"] == ["NEW_ACCOUNT"] and review["address_status"] == "UNVERIFIED"
    assert review["amount_withdrawn_24h"] == str(40 * YAP)
    url = f"/api/v1/staff/wallet/withdrawals/{wid}/approval"
    problem(op.post(url, {}), 400, "VALIDATION_FAILED")  # the reason is mandatory (SEC-ST5)
    key = uuid4()
    r = op.post(url, {"reason": "known member, first withdrawal"}, key=key)
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert UUID(data["audit_event_id"]) and data["withdrawal"]["delay"] is None
    assert world.scalar("SELECT review_decision FROM withdrawal WHERE id = %s", (wid,)) == "APPROVED"
    assert world.scalar("SELECT reason FROM audit_event WHERE action = 'WITHDRAWAL_REVIEW_APPROVED'") == (
        "known member, first withdrawal"
    )
    replay = op.post(url, {"reason": "known member, first withdrawal"}, key=key)
    assert replay.content == r.content and replay.headers["Idempotent-Replayed"] == "true"
    problem(op.post(url, {"reason": "again"}), 409, "INVALID_STATE")
    assert op.get(REVIEWS).json()["data"] == []
    world.clock.advance(DAY + 1)  # the cooling-off of the unverified address ends
    worker.run_once(world.pool, strict=True, auto_approve=True)
    assert member.get(f"/api/v1/users/me/wallet/withdrawals/{wid}").json()["data"]["status"] == "APPROVED"


def test_approval_needs_a_recent_step_up_and_never_overrides_a_freeze(world: World) -> None:
    _, wid = _review_withdrawal(world)
    op = _staff(world)
    url = f"/api/v1/staff/wallet/withdrawals/{wid}/approval"
    problem(op.post(f"/api/v1/staff/wallet/withdrawals/{uuid4()}/approval", {"reason": "x"}), 404, "NOT_FOUND")
    world.clock.advance(6 * 60)  # staff: 5 minutes (SEC-UP1)
    key = uuid4()
    problem(op.post(url, {"reason": "checked"}, key=key), 403, "STEP_UP_REQUIRED")
    problem(op.get(REVIEWS), 403, "STEP_UP_REQUIRED")
    problem(op.get(RECON), 403, "STEP_UP_REQUIRED")
    world.step_up(op)
    world.set_flag("withdrawals_frozen", True)
    problem(op.post(url, {"reason": "checked"}, key=key), 503, "WITHDRAWALS_PAUSED")
    assert world.scalar("SELECT review_decision FROM withdrawal WHERE id = %s", (wid,)) is None
    world.set_flag("withdrawals_frozen", False)
    assert op.post(url, {"reason": "checked"}, key=key).status_code == 200


def test_staff_step_up_fails_closed_in_production_without_a_passkey(world: World) -> None:
    now = world.scalar("SELECT yb_now()")
    p = Principal(world.operator, uuid7(), "ACTIVE", "OPERATOR", AuthMethod.EMAIL_CODE, now, b"")
    auth.require_staff_step_up(p, now, production=False)
    with pytest.raises(ProblemError) as exc:
        auth.require_staff_step_up(p, now, production=True)
    assert exc.value.code == "STEP_UP_REQUIRED"


# --- reconciliation ---------------------------------------------------------------------------------------------------


def test_reconciliation_shows_the_gateway_runs_and_freezes(world: World) -> None:
    op = _staff(world)
    empty = op.get(RECON).json()["data"]
    assert empty["last_run"] is None and empty["runs_without_pass"] == 0
    assert empty["withdrawals_freeze"] == {"frozen": False, "source": None, "cause": None, "since": None,
                                           "audit_event_id": None}  # fmt: skip
    failures = [{"type": "cut", "address": world.reserve.hot, "role": "HOT", "balance": 5_000, "nonce": 0,
                 "exists": True, "height": 7}]  # fmt: skip
    world.owner.execute(  # the gateway's reserve run (owner stands in for the gateway role)
        """INSERT INTO yapbet.invariant_check_run (id, kind, started_at, finished_at, ok, failures, cut_height,
                  chain_balance, mirror_balance, result, explained_low, explained_high, run_trigger)
           VALUES (%s, 'RESERVE', yapbet.yb_now(), yapbet.yb_now(), true, %s, 7, 5000, 5000, 'PASS', 5000, 5000,
                   'SCHEDULED')""",
        (uuid7(), json.dumps(failures)),
    )
    world.set_flag("withdrawals_frozen", True)
    data = op.get(RECON).json()["data"]
    assert data["last_run"]["status"] == "PASS" and data["last_run"]["height"] == 7
    assert data["last_run"]["difference"] == "0" and data["last_run"]["findings"][0]["kind"] == "CUT"
    assert data["last_pass_at"] and data["runs_without_pass"] == 0
    assert data["withdrawals_freeze"]["frozen"] is True and data["withdrawals_freeze"]["source"] == "STAFF"
    assert data["gateway"]["hot_balance"] == "5000" and data["gateway"]["intents_unknown"] == 0
    assert ORIGIN  # same-origin staff console
