"""Owner decision 6 of the M1.6 acceptance: the one-off backfill of GRANTED grant e-mail identifiers for accounts
credited before M1.6 (``identity.grant_email_backfill``, ``yapbet-admin backfill-grant-email-exclusions``; procedure
``docs/spec/deployment-and-operations.md`` §11a.9).

A pre-M1.6 credit is simulated by removing the GRANTED rows the M1.6 credit wrote (as the cluster superuser, past the
append-only trigger): exactly the state a revision-0008 credit left behind. Covered: success, dry run, repeated runs
(idempotent), the classification of every case (already present, changed after the credit, conflict, ambiguous,
unrecoverable, legacy M1.5 over-exclusions), rollback on a mid-run failure, no grant/posting/balance/receipt change,
no raw address, and both orders of a concurrent claim and of a concurrent address change with lock-wait proof.
"""

from __future__ import annotations

import json
import threading
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest

from tests.communities.b_support import wait_for_lock_waiter
from tests.identity.flows import *  # noqa: F403
from tests.identity.flows import DAY, Member, World
from tests.test_m16_carryovers import (
    _change_email,
    _claim,
    _granted_to,
    _grants_issued,
    _h,
    _setup,
    _temporarily_refused,
)
from yapbet.cli import admin
from yapbet.communities import service
from yapbet.db.tx import transaction
from yapbet.evidence import grant_email
from yapbet.identity import address, grant_email_backfill
from yapbet.identity.grant_email_backfill import _held_since_credit

pytestmark = pytest.mark.db


# --- helpers ---------------------------------------------------------------------------------------------------------


def _as_pre_m16_credit(world: World, m: Member) -> None:
    """Drop the GRANTED rows the M1.6 credit wrote for ``m``: the state a pre-M1.6 (revision 0008) credit left."""
    with world.db.admin() as conn:
        conn.execute("SET session_replication_role = replica")  # past the append-only trigger (test setup only)
        conn.execute("DELETE FROM yapbet.grant_email_exclusion WHERE user_id = %s", (m.user_id,))


def _credited(world: World, owner: Member, cid: UUID, name: str, email: str | None = None) -> Member:
    m = world.sign_up(name, email=email)
    world.step_up(owner)
    grant = world.join(m, world.invite(owner, cid)).json()["data"]["welcome_grant"]
    assert grant["status"] == "CREDITED", grant
    return m


def _run(world: World, *, dry_run: bool = False) -> grant_email_backfill.Report:
    with transaction(world.pool, strict_lock_order=True) as tx:
        return grant_email_backfill.backfill(tx, world.settings.member_id_key, dry_run=dry_run,
                                             operator=world.operator)  # fmt: skip


def _money(world: World) -> tuple[Any, ...]:
    """Everything a grant, posting, balance or receipt change would touch."""
    return (
        world.scalar("SELECT count(*) FROM posting"),
        world.scalar("SELECT coalesce(json_agg(json_build_array(id, balance) ORDER BY id), '[]')::text FROM ledger_account"),
        world.scalar("SELECT coalesce(json_agg(g ORDER BY g.id), '[]')::text FROM welcome_grant g"),
        world.scalar("SELECT count(*) FROM receipt"),
        world.scalar("SELECT count(*) FROM account_receipt"),
        world.scalar("SELECT count(*) FROM grant_email_provisional"),
        _grants_issued(world),
    )  # fmt: skip


def _rows(world: World) -> list[tuple[bytes, UUID]]:
    with world.pool.connection() as conn:
        rows = conn.execute("SELECT email_hash, user_id FROM grant_email_exclusion ORDER BY email_hash").fetchall()
    return [(bytes(r[0]), UUID(str(r[1]))) for r in rows]


# --- classification (pure) ------------------------------------------------------------------------------------------


def test_held_since_credit_classification() -> None:
    credit = datetime(2026, 11, 1, 12, tzinfo=UTC)
    hold = timedelta(hours=24)
    assert _held_since_credit(credit, None, None) is None  # never changed
    assert _held_since_credit(credit, credit - timedelta(hours=1) + hold, None) is None  # changed before the credit
    assert _held_since_credit(credit, credit + timedelta(seconds=1) + hold, None) == "CHANGED_AFTER_CREDIT"
    assert _held_since_credit(credit, credit + hold, None) == "CHANGE_AT_CREDIT_TIME"
    assert _held_since_credit(credit, None, credit + timedelta(days=1)) == "AUDIT_SHOWS_LATER_CHANGE"
    assert _held_since_credit(credit, credit - timedelta(days=2) + hold, credit + timedelta(days=1)) == (
        "AUDIT_SHOWS_LATER_CHANGE")  # fmt: skip
    assert _held_since_credit(credit, None, credit - timedelta(days=1)) is None


# --- success, dry run, idempotence, no money and no address ---------------------------------------------------------


def test_backfill_records_the_credit_time_address_once_and_changes_no_money(world: World) -> None:
    alice, cid = _setup(world)
    bob = _credited(world, alice, cid, "Bob")  # pre-M1.6 credit, address unchanged since: the gap
    dave = _credited(world, alice, cid, "Dave")  # credited under M1.6: already GRANTED
    carol = _credited(world, alice, cid, "Carol")  # pre-M1.6 credit, address changed after the credit
    _as_pre_m16_credit(world, bob)
    _as_pre_m16_credit(world, carol)
    old_carol = carol.email
    _change_email(world, carol, f"carol-2-{uuid4().hex[:6]}@example.org")  # the change records the old one
    assert _granted_to(world, _h(world, old_carol)) == carol.user_id
    assert _granted_to(world, _h(world, bob.email)) is None
    money, rows = _money(world), _rows(world)

    dry = _run(world, dry_run=True)
    assert dry.inserted == [str(bob.user_id)] and dry.already_present == 1 and dry.changed_after_credit == 1
    assert _rows(world) == rows and _money(world) == money  # a dry run writes nothing
    assert world.scalar(f"SELECT count(*) FROM audit_event WHERE action = '{grant_email_backfill.AUDIT_ACTION}'") == 0

    done = _run(world)
    out = done.as_json()
    assert (out["inserted"], out["already_present"], out["changed_after_credit"], out["conflicts"], out["ambiguous"],
            out["unrecoverable"], out["credited_accounts"]) == (1, 1, 1, 0, 0, 0, 3)  # fmt: skip
    assert _granted_to(world, _h(world, bob.email)) == bob.user_id
    assert _granted_to(world, _h(world, carol.email)) is None  # acquired after the credit: not an identifier of it
    assert _money(world) == money  # no grant, posting, balance, receipt or provisional change
    events = world.scalar(
        f"SELECT json_agg(json_build_array(actor_kind, actor_id, details))::text FROM audit_event "
        f"WHERE action = '{grant_email_backfill.AUDIT_ACTION}'"
    )
    counts = {k: str(v) for k, v in out.items() if isinstance(v, int) and not isinstance(v, bool)}  # strings
    assert json.loads(events) == [["STAFF", str(world.operator), counts]]
    # repeated: idempotent
    again = _run(world).as_json()
    assert (again["inserted"], again["already_present"], again["changed_after_credit"]) == (0, 2, 1)
    assert len(_rows(world)) == len(rows) + 1 and _money(world) == money
    # no raw address anywhere it wrote (the output carries account ids and counts only)
    # The stored rows are hashes: print them as hex (``str()`` of a ``bytes`` hash can contain a random ``@`` byte, which
    # made the earlier ``"@" not in str(rows)`` fail about every other run without any address being written).
    rows_text = str([(h.hex(), str(u)) for h, u in _rows(world)])
    for text in (json.dumps(out), json.dumps(again), events, rows_text):
        assert "@" not in text
        for address_ in (bob.email, carol.email, old_carol, dave.email):
            assert address_ not in text


def test_backfill_closes_the_gap_for_a_later_claim_with_the_same_identifier(world: World) -> None:
    """The D75 outcome the backfill restores: Carol used X before Bob (provisional X after a temporary refusal), Bob
    was credited (pre-M1.6) holding X; after the backfill X is GRANTED to Bob, so Carol's later claim is refused
    ``NOT_ELIGIBLE`` — without the backfill she would have been credited with X (the gap)."""
    alice, cid = _setup(world)
    carol = world.sign_up("Carol")
    _temporarily_refused(world, alice, carol)
    shared = carol.email
    _change_email(world, carol, f"carol-2-{uuid4().hex[:6]}@example.org")  # X is now carol's provisional one
    world.step_up(alice)
    bob = _credited(world, alice, cid, "Bob", email=shared)
    _as_pre_m16_credit(world, bob)
    assert _run(world).inserted == [str(bob.user_id)]
    world.clock.advance(DAY + 1)
    r = _claim(carol)
    assert r.status_code == 409 and r.json()["params"]["reason"] == "NOT_ELIGIBLE", r.text
    assert _granted_to(world, _h(world, shared)) == bob.user_id and _grants_issued(world) == 1


# --- conflicts, ambiguities, unrecoverable, legacy rows -------------------------------------------------------------


def test_backfill_reports_conflicts_and_never_overwrites(world: World) -> None:
    alice, cid = _setup(world)
    bob = _credited(world, alice, cid, "Bob")
    erin = world.sign_up("Erin")
    _as_pre_m16_credit(world, bob)
    with transaction(world.pool, strict_lock_order=True) as tx:  # an anomaly: bob's hash GRANTED to another account
        grant_email.record_granted(tx, erin.user_id, _h(world, bob.email))
    money = _money(world)
    out = _run(world).as_json()
    assert out["inserted"] == 0 and out["conflict_details"] == [
        {"user_id": str(bob.user_id), "granted_to_user_id": str(erin.user_id)}]  # fmt: skip
    assert _granted_to(world, _h(world, bob.email)) == erin.user_id and _money(world) == money
    # erin's row has no credit behind it: reported as a legacy uncredited exclusion for manual review
    assert [d["user_id"] for d in out["legacy_uncredited_details"]] == [str(erin.user_id)]


def test_backfill_reports_ambiguous_history_and_legacy_m15_over_exclusions(world: World) -> None:
    alice, cid = _setup(world)
    bob = _credited(world, alice, cid, "Bob")
    frank = world.sign_up("Frank")
    _as_pre_m16_credit(world, bob)
    credited_at = world.scalar("SELECT credited_at FROM welcome_grant WHERE user_id = %s", (bob.user_id,))
    world.owner.execute("UPDATE yapbet.app_user SET security_hold_until = %s WHERE id = %s",
                        (credited_at + address.SECURITY_HOLD, bob.user_id))  # a change at the credit's instant  # fmt: skip
    # M1.5 wrote the old address of any account with a welcome_grant row, also after a temporary refusal: that row
    # (GRANTED to an account that was never credited) is reported, never changed
    with transaction(world.pool, strict_lock_order=True) as tx:
        grant_email.record_granted(tx, frank.user_id, _h(world, "frank-old@example.org"))
    rows = _rows(world)
    out = _run(world).as_json()
    assert out["ambiguous_details"] == [{"user_id": str(bob.user_id), "reason": "CHANGE_AT_CREDIT_TIME"}]
    assert out["inserted"] == 0 and _rows(world) == rows
    assert [(d["user_id"], d["grant_status"]) for d in out["legacy_uncredited_details"]] == [
        (str(frank.user_id), "NO_GRANT_RECORD")]  # fmt: skip


def test_backfill_reports_a_credited_account_without_an_address(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """An erased account (no address, M1.9) cannot be hashed: reported, nothing guessed."""
    alice, cid = _setup(world)
    bob = _credited(world, alice, cid, "Bob")
    real = grant_email_backfill._candidates

    def erased(tx: Any) -> list[tuple[UUID, Any, str | None, Any]]:
        return [(u, c, None if u == bob.user_id else e, h) for u, c, e, h in real(tx)]

    monkeypatch.setattr(grant_email_backfill, "_candidates", erased)
    out = _run(world).as_json()
    assert out["unrecoverable_user_ids"] == [str(bob.user_id)] and out["inserted"] == 0


# --- rollback ---------------------------------------------------------------------------------------------------------


def test_backfill_is_all_or_nothing_on_a_mid_run_failure(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    alice, cid = _setup(world)
    bob, carol = _credited(world, alice, cid, "Bob"), _credited(world, alice, cid, "Carol")
    for m in (bob, carol):
        _as_pre_m16_credit(world, m)
    rows, money = _rows(world), _money(world)
    real, calls = grant_email.record_granted, []

    def failing(tx: Any, user_id: UUID, digest: bytes) -> None:
        calls.append(user_id)
        if len(calls) == 2:
            raise RuntimeError("injected failure after the first insert")
        real(tx, user_id, digest)

    monkeypatch.setattr(grant_email, "record_granted", failing)
    with pytest.raises(RuntimeError, match="injected"):
        _run(world)
    assert len(calls) == 2 and _rows(world) == rows and _money(world) == money  # the first insert rolled back too
    assert world.scalar(f"SELECT count(*) FROM audit_event WHERE action = '{grant_email_backfill.AUDIT_ACTION}'") == 0
    monkeypatch.setattr(grant_email, "record_granted", real)
    assert sorted(_run(world).inserted) == sorted([str(bob.user_id), str(carol.user_id)])


# --- concurrency (lock-wait proof) ----------------------------------------------------------------------------------


def _held_backfill(world: World, done: threading.Event, release: threading.Event, out: list[Any]) -> None:
    try:
        with transaction(world.pool, strict_lock_order=True) as tx:
            out.append(grant_email_backfill.backfill(tx, world.settings.member_id_key, dry_run=False,
                                                     operator=world.operator))  # fmt: skip
            done.set()
            release.wait(10)
    except Exception as exc:  # pragma: no cover - reported by the test
        out.append(exc)
        done.set()


def _shared_identifier(world: World) -> tuple[Member, Member, str]:
    """Carol holds X provisionally (temporary refusal, then a change); Bob was credited before M1.6 holding X."""
    alice, cid = _setup(world)
    carol = world.sign_up("Carol")
    _temporarily_refused(world, alice, carol)
    shared = carol.email
    _change_email(world, carol, f"carol-2-{uuid4().hex[:6]}@example.org")
    world.step_up(alice)
    bob = _credited(world, alice, cid, "Bob", email=shared)
    _as_pre_m16_credit(world, bob)
    world.clock.advance(DAY + 1)
    return bob, carol, shared


def test_backfill_first_then_a_claim_on_the_same_identifier_waits_and_is_refused(world: World) -> None:
    bob, carol, shared = _shared_identifier(world)
    done, release, out = threading.Event(), threading.Event(), []
    t = threading.Thread(target=_held_backfill, args=(world, done, release, out))
    t.start()
    assert done.wait(10) and not isinstance(out[0], Exception), out
    result: dict[str, Any] = {}
    claim = threading.Thread(target=lambda: result.setdefault("r", _claim(carol)))
    claim.start()
    wait_for_lock_waiter(world.db)  # the claim queues on X's advisory lock
    release.set()
    t.join(10)
    claim.join(10)
    r = result["r"]
    assert r.status_code == 409 and r.json()["params"]["reason"] == "NOT_ELIGIBLE", r.text
    assert _granted_to(world, _h(world, shared)) == bob.user_id and _grants_issued(world) == 1


def test_a_running_claim_first_then_the_backfill_waits_and_reports_the_conflict(world: World) -> None:
    bob, carol, shared = _shared_identifier(world)
    ctx = service.LogContext(world.db.cluster.log_signer(), world.settings.member_id_key, world.settings.operator_id)
    locked, release, errors = threading.Event(), threading.Event(), []

    def credit() -> None:
        try:
            with transaction(world.pool, strict_lock_order=True) as tx:
                service.claim_grant(tx, user_id=carol.user_id, ctx=ctx)
                locked.set()
                release.wait(10)
        except Exception as exc:  # pragma: no cover - reported below
            errors.append(exc)
            locked.set()

    t1 = threading.Thread(target=credit)
    t1.start()
    assert locked.wait(10) and errors == []
    out: list[Any] = []
    t2 = threading.Thread(target=lambda: out.append(_run(world)))
    t2.start()
    wait_for_lock_waiter(world.db)  # the backfill queues on X's advisory lock
    release.set()
    t1.join(10)
    t2.join(10)
    report = out[0].as_json()
    assert report["conflict_details"] == [{"user_id": str(bob.user_id), "granted_to_user_id": str(carol.user_id)}]
    assert _granted_to(world, _h(world, shared)) == carol.user_id  # never overwritten; reported for review
    assert _grants_issued(world) == 2


def _change(
    world: World,
    m: Member,
    old: str,
    new: str,
    *,
    held: threading.Event | None = None,
    release: threading.Event | None = None,
) -> None:  # fmt: skip
    with transaction(world.pool, strict_lock_order=True) as tx:
        address.lock_addresses(tx, world.settings.member_id_key, [old, new])
        assert address.set_address(tx, m.user_id, new)
        address.exclude_old_address_from_grants(tx, world.settings.member_id_key, m.user_id, old)
        if held is not None and release is not None:
            held.set()
            release.wait(10)


def test_backfill_first_then_an_address_change_of_the_same_account_waits(world: World) -> None:
    """The backfill holds X; the change waits, then records X (already bob's: no second row)."""
    alice, cid = _setup(world)
    bob = _credited(world, alice, cid, "Bob")
    _as_pre_m16_credit(world, bob)
    old, new = bob.email, f"bob-2-{uuid4().hex[:6]}@example.org"
    done, release, out = threading.Event(), threading.Event(), []
    t = threading.Thread(target=_held_backfill, args=(world, done, release, out))
    t.start()
    assert done.wait(10) and out[0].inserted == [str(bob.user_id)]
    t2 = threading.Thread(target=_change, args=(world, bob, old, new))
    t2.start()
    wait_for_lock_waiter(world.db)  # the change queues on X's advisory lock
    release.set()
    t.join(10)
    t2.join(10)
    assert _granted_to(world, _h(world, old)) == bob.user_id and _granted_to(world, _h(world, new)) is None
    assert world.scalar("SELECT email FROM app_user WHERE id = %s", (bob.user_id,)) == new


def test_an_address_change_first_then_the_backfill_waits_and_re_reads(world: World) -> None:
    """The change holds X; the backfill (which read X before) waits on X's lock, re-reads and finds the address
    changed after the credit — the change itself recorded X as GRANTED; nothing else is written."""
    alice, cid = _setup(world)
    bob = _credited(world, alice, cid, "Bob")
    _as_pre_m16_credit(world, bob)
    old, new = bob.email, f"bob-2-{uuid4().hex[:6]}@example.org"
    held, release = threading.Event(), threading.Event()
    t = threading.Thread(target=_change, args=(world, bob, old, new), kwargs={"held": held, "release": release})
    t.start()
    assert held.wait(10)
    out: list[Any] = []
    t2 = threading.Thread(target=lambda: out.append(_run(world)))
    t2.start()
    wait_for_lock_waiter(world.db)  # the backfill queues on X's advisory lock
    release.set()
    t.join(10)
    t2.join(10)
    report = out[0].as_json()
    assert (report["inserted"], report["changed_after_credit"], report["conflicts"]) == (0, 1, 0)
    assert _granted_to(world, _h(world, old)) == bob.user_id and _granted_to(world, _h(world, new)) is None


# --- the command ------------------------------------------------------------------------------------------------------


def test_the_admin_command_dry_run_and_run(world: World, capsys: pytest.CaptureFixture[str],
                                           monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    alice, cid = _setup(world)
    bob = _credited(world, alice, cid, "Bob")
    _as_pre_m16_credit(world, bob)
    for k, v in world.db.env().items():
        monkeypatch.setenv(k, v)
    args = ["backfill-grant-email-exclusions", "--operator", str(world.operator)]
    assert admin.main([*args, "--dry-run"]) == 0
    dry = json.loads(capsys.readouterr().out)
    assert (dry["dry_run"], dry["inserted"], dry["inserted_user_ids"]) == (True, 1, [str(bob.user_id)])
    assert _granted_to(world, _h(world, bob.email)) is None
    assert admin.main(args) == 0
    run = json.loads(capsys.readouterr().out)
    assert (run["dry_run"], run["inserted"]) == (False, 1) and _granted_to(world, _h(world, bob.email)) == bob.user_id
    assert admin.main(args) == 0 and json.loads(capsys.readouterr().out)["inserted"] == 0
    # only an active OPERATOR may run it
    assert admin.main(["backfill-grant-email-exclusions", "--operator", str(alice.user_id)]) == 3
