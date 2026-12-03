"""Stream B (M1.5): invitations (T-SEC-15, T-SEC-53, T-CONC-38), the limits of auth §6.2 for communities,
invitations, previews and joins (T-SEC-54), welcome grants at the join decision and at claims — receipts (T-SEC-55),
audit (F5), one grant per address ever (defect F6, T-CONC-44), budget exhaustion under parallel joins (T-CONC-10/11
regression) — and invitation retention with the D57 exception (DEC-7, defect D-7, T-PRV-24) on a real PostgreSQL 18.

Uses stream A's test world (``tests.identity.flows``: members signed up through the e-mail flow, the grant budget
funded as the deposit ingestion does, the test clock)."""

from __future__ import annotations

import hashlib
import threading
from typing import Any
from uuid import UUID

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg_pool import ConnectionPool
from yapbet_canonical import KeyTimeline, derive_account
from yapbet_canonical.verify.accounts import verify_account_receipt

from tests.communities.b_support import send
from tests.identity.flows import *  # noqa: F403
from tests.identity.flows import DAY, ORIGIN, YAP, Member, World, problem
from yapbet.api.app import create_app
from yapbet.communities import retention, service
from yapbet.config import load_settings
from yapbet.db.tx import transaction
from yapbet.errors import GrantUnavailable
from yapbet.evidence import account_receipts, ids, log

pytestmark = pytest.mark.db


def _ready(world: World, budget: int = 1_000 * YAP, **policy: Any) -> None:
    world.fund_grant_budget(budget)
    world.publish_grant_policy(**policy)


def _ctx(world: World) -> service.LogContext:
    return service.LogContext(world.db.cluster.log_signer(), world.settings.member_id_key, world.settings.operator_id)


def _audit(world: World, user: UUID, action: str) -> list[Any]:
    with world.pool.connection() as conn:
        return [r[0] for r in conn.execute(
            "SELECT details FROM audit_event WHERE actor_id = %s AND action = %s ORDER BY seq", (user, action))]  # fmt: skip


def _grant_receipts(world: World, user: UUID) -> list[account_receipts.AccountReceipt]:
    with world.pool.connection() as conn:
        return [r for r in account_receipts.list_for_user(conn, user_id=user, limit=10) if r.receipt_type == "GRANT"]


def _timeline(world: World) -> KeyTimeline:
    signer = world.db.cluster.log_signer()
    activated = world.scalar("SELECT activated_at FROM signing_key")
    return KeyTimeline(signer.key_id, signer.public_key.hex(), log.format_timestamp(activated))


def _verify_grant_receipt(world: World, m: Member, receipt: account_receipts.AccountReceipt) -> dict[str, Any]:
    key = world.settings.member_id_key
    assert key is not None
    result = verify_account_receipt("yapbet.grant-receipt/1", receipt.envelope, _timeline(world),
                                    operator_id=world.settings.operator_id,
                                    chain_id=world.scalar("SELECT chain_id FROM chain_network"),
                                    account=derive_account(key, str(m.user_id)))  # fmt: skip
    return dict(result.record)


def _claim(world: World, m: Member) -> dict[str, Any]:
    """``claimWelcomeGrant`` as the API will call it once CR-B2 passes ``ctx`` (the wallet router is stream C's)."""
    with transaction(world.pool, strict_lock_order=True) as tx:
        return service.claim_grant(tx, user_id=m.user_id, ctx=_ctx(world))


# --- invitations: T-SEC-15, T-SEC-53 ---------------------------------------------------------------------------------


def test_invitation_codes_expiry_use_limit_revocation_and_member_invites(world: World) -> None:
    alice, bob, carol, dave = (world.sign_up(n) for n in ("Alice", "Bob", "Carol", "Dave"))
    cid = world.grant_ready_community(alice)
    base = f"/api/v1/communities/{cid}"
    r = alice.post(f"{base}/invitations", {"max_uses": 1})
    code, iid = r.json()["data"]["code"], r.json()["data"]["invitation"]["invitation_id"]
    # SEC-I1: only the SHA-256 is stored; no column holds the code
    assert (
        world.scalar("SELECT code_hash FROM invitation WHERE id = %s", (iid,)) == hashlib.sha256(code.encode()).digest()
    )
    with world.pool.connection() as conn:
        dump = str(conn.execute("SELECT row_to_json(i)::text FROM invitation i").fetchall())
    assert code not in dump and code.lower() not in dump
    preview = world.client().get(f"/api/v1/invitations/{code}")
    assert preview.status_code == 200 and "grant" not in preview.text.lower() and "yap" not in preview.text.lower()
    problem(world.client().post(f"/api/v1/invitations/{code}/join", json={"house_rules_version": 1},
                                headers={"Origin": ORIGIN}), 401, "NOT_AUTHENTICATED")  # joining needs a login  # fmt: skip
    assert world.join(bob, code).status_code == 201
    assert problem(world.join(carol, code), 410, "INVITATION_UNAVAILABLE")["params"]["reason"] == "USED_UP"
    short = alice.post(f"{base}/invitations", {"expires_in": "PT1H"}).json()["data"]["code"]
    world.clock.advance(3601)
    assert problem(world.client().get(f"/api/v1/invitations/{short}"), 410, "INVITATION_UNAVAILABLE")["params"][
        "reason"] == "EXPIRED"  # fmt: skip
    assert problem(world.join(carol, short), 410, "INVITATION_UNAVAILABLE")["params"]["reason"] == "EXPIRED"
    # T-SEC-53: revocation is immediate; joined members stay
    multi = alice.post(f"{base}/invitations", {"max_uses": 5}).json()["data"]
    assert world.join(carol, multi["code"]).status_code == 201
    revoke = f"{base}/invitations/{multi['invitation']['invitation_id']}"
    problem(send(bob, "DELETE", revoke), 403, "FORBIDDEN")  # c3: a member revokes only their own
    assert send(alice, "DELETE", revoke, key=False).status_code == 204
    assert send(alice, "DELETE", revoke).status_code == 204  # naturally idempotent
    assert problem(world.join(dave, multi["code"]), 410, "INVITATION_UNAVAILABLE")["params"]["reason"] == "REVOKED"
    assert carol.get(base).status_code == 200
    # c2: members invite only while members_may_invite is on; then they see and revoke their own
    problem(bob.post(f"{base}/invitations", {}), 403, "FORBIDDEN")
    tag = alice.client.get(base).headers["ETag"]
    assert send(alice, "PATCH", base, {"policy": {"members_may_invite": True}}, if_match=tag).status_code == 200
    own = bob.post(f"{base}/invitations", {}).json()["data"]
    assert own["invitation"]["created_by"]["is_me"] is True
    mine = bob.get(f"{base}/invitations", status="ALL").json()["data"]
    assert [i["invitation_id"] for i in mine] == [own["invitation"]["invitation_id"]]
    everything = alice.get(f"{base}/invitations", status="ALL").json()
    assert len(everything["data"]) == 4 and everything["next_cursor"] is None
    assert {i["status"] for i in everything["data"]} == {"ACTIVE", "USED_UP", "EXPIRED", "REVOKED"}
    assert "code" not in str(everything) and own["code"] not in str(everything)
    active = alice.get(f"{base}/invitations", limit=1).json()
    assert [i["status"] for i in active["data"]] == ["ACTIVE"] and active["next_cursor"] is None
    problem(send(carol, "DELETE", f"{base}/invitations/{own['invitation']['invitation_id']}"), 403, "FORBIDDEN")
    assert send(bob, "DELETE", f"{base}/invitations/{own['invitation']['invitation_id']}").status_code == 204
    with world.pool.connection() as conn:
        types = [it["entry"]["type"] for it in log.items(conn, cid, limit=100)]
    assert types.count("INVITATION_REVOKED") == 2
    assert world.scalar("SELECT count(*) FROM audit_event WHERE action = 'INVITATION_REVOKED'") == 2


def test_joins_racing_a_revocation_and_the_last_use(world: World) -> None:
    """T-CONC-38: never more than ``max_uses`` joins, never a join after the revocation committed."""
    alice = world.sign_up("Alice")
    cid = world.grant_ready_community(alice)
    r = alice.post(f"/api/v1/communities/{cid}/invitations", {"max_uses": 3})
    code, iid = r.json()["data"]["code"], r.json()["data"]["invitation"]["invitation_id"]
    joiners = [world.sign_up(f"J{i}") for i in range(6)]
    barrier = threading.Barrier(len(joiners) + 1)
    results: list[Any] = []

    def join(m: Member) -> None:
        barrier.wait()
        results.append(world.join(m, code))

    def revoke() -> None:
        barrier.wait()
        results.append(send(alice, "DELETE", f"/api/v1/communities/{cid}/invitations/{iid}"))

    threads = [threading.Thread(target=join, args=(m,)) for m in joiners] + [threading.Thread(target=revoke)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    joined = [x for x in results if x.status_code == 201]
    refused = [x.json()["params"]["reason"] for x in results if x.status_code == 410]
    assert len(joined) + len(refused) == 6 and set(refused) <= {"REVOKED", "USED_UP"}
    uses = world.scalar("SELECT uses FROM invitation WHERE id = %s", (iid,))
    assert uses == len(joined) <= 3
    late = world.scalar(
        """SELECT count(*) FROM invitation_use u JOIN invitation i ON i.id = u.invitation_id
            WHERE i.id = %s AND u.used_at > i.revoked_at""",
        (iid,),
    )
    assert late == 0 and world.scalar("SELECT revoked_at IS NOT NULL FROM invitation WHERE id = %s", (iid,))


# --- grants: receipts, audit, exclusion, budget -------------------------------------------------------------------


def test_grant_receipts_and_audit_at_the_join_decision_and_at_a_claim(world: World) -> None:
    """T-SEC-55 (grants), F5: a credited grant yields exactly one signed receipt (verified with yapbet_canonical) for
    its user only, and the decision is audited; refusals are audited and carry no receipt."""
    _ready(world)
    alice, dave = world.sign_up("Alice"), world.sign_up("Dave")
    cid = world.grant_ready_community(alice)
    bob = world.sign_up("Bob")
    grant = world.join(bob, world.invite(alice, cid)).json()["data"]["welcome_grant"]
    assert grant["status"] == "CREDITED"
    receipts = _grant_receipts(world, bob.user_id)
    assert len(receipts) == 1
    record = _verify_grant_receipt(world, bob, receipts[0])
    gid = world.scalar("SELECT id FROM welcome_grant WHERE user_id = %s", (bob.user_id,))
    assert (record["grant_id"], record["kind"], record["amount"]) == (str(gid), "WELCOME", str(100 * YAP))
    assert _audit(world, bob.user_id, "WELCOME_GRANT_CREDITED") == [{"via": "JOIN"}]
    with world.pool.connection() as conn:  # only its owner can read it (others: None → 404)
        assert account_receipts.get(conn, user_id=alice.user_id, receipt_id=receipts[0].receipt_id) is None
    # a later join decides nothing and issues nothing
    other = world.grant_ready_community(dave)
    assert world.join(bob, world.invite(dave, other)).json()["data"]["welcome_grant"] is None
    assert len(_grant_receipts(world, bob.user_id)) == 1
    # a deferred join → claim later: the receipt is issued in the crediting claim, once
    young = world.create_community(alice, "Young")
    carol = world.sign_up("Carol")
    assert world.join(carol, world.invite(alice, young)).json()["data"]["welcome_grant"]["refusal_reason"] == \
        "COMMUNITY_TOO_NEW"  # fmt: skip
    assert _grant_receipts(world, carol.user_id) == []
    world.clock.advance(DAY + 1)
    assert _claim(world, carol)["status"] == "CREDITED"
    with pytest.raises(GrantUnavailable):
        _claim(world, carol)
    assert len(_grant_receipts(world, carol.user_id)) == 1
    _verify_grant_receipt(world, carol, _grant_receipts(world, carol.user_id)[0])
    assert _audit(world, carol.user_id, "WELCOME_GRANT_CREDITED") == [{"via": "CLAIM"}]
    # a recorded refusal is audited with its reason and has no receipt
    world.publish_grant_policy(daily_cap=0)
    erin = world.sign_up("Erin")
    world.step_up(alice)
    grant = world.join(erin, world.invite(alice, cid)).json()["data"]["welcome_grant"]
    assert (grant["status"], grant["refusal_reason"]) == ("REFUSED", "DAILY_CAP")
    assert _audit(world, erin.user_id, "WELCOME_GRANT_REFUSED") == [{"via": "JOIN", "reason": "DAILY_CAP"}]
    assert _grant_receipts(world, erin.user_id) == []


def _exclude(world: World, m: Member, *, new_email: str) -> str:
    """Stream A's e-mail change of a granted account (or the M1.9 deletion): the old address hash goes into
    ``grant_email_exclusion`` and the account moves to another address (stand-in rows, owner role)."""
    old = world.scalar("SELECT email FROM app_user WHERE id = %s", (m.user_id,))
    digest = ids.grant_email_hash(world.settings.member_id_key, old)
    # D75 (M1.6 integration): the credit itself already recorded the address as GRANTED to the account; the stand-in
    # insert is kept for accounts credited before that and is a no-op now
    world.owner.execute("""INSERT INTO yapbet.grant_email_exclusion (email_hash, user_id) VALUES (%s, %s)
                           ON CONFLICT (email_hash) DO NOTHING""", (digest, m.user_id))  # fmt: skip
    assert world.scalar("SELECT user_id FROM grant_email_exclusion WHERE email_hash = %s", (digest,)) == m.user_id
    world.owner.execute("UPDATE yapbet.app_user SET email = %s WHERE id = %s", (new_email, m.user_id))
    return str(old)


def test_one_grant_per_address_ever_after_an_email_change_or_a_deletion(world: World) -> None:
    """Defect F6 (SEC-GR1): an address that ever belonged to a granted account never yields a second grant — at the
    join decision, at a claim and in the wallet view — whatever happened to the first account."""
    _ready(world)
    alice = world.sign_up("Alice")
    cid = world.grant_ready_community(alice)
    for how in ("email-change", "deletion"):
        first = world.sign_up(f"First {how}")
        assert world.join(first, world.invite(alice, cid)).json()["data"]["welcome_grant"]["status"] == "CREDITED"
        old = _exclude(world, first, new_email=f"moved-{how}@example.org")
        if how == "deletion":
            world.owner.execute(  # the M1.9 tombstone: no address, no name
                """UPDATE yapbet.app_user SET status = 'DELETED', email = NULL, display_name = NULL,
                          webauthn_user_handle = NULL, erased_at = now() WHERE id = %s""",
                (first.user_id,),
            )
        world.step_up(alice)
        second = world.sign_up(f"Second {how}", email=old)  # the same address on a new account
        grant = world.join(second, world.invite(alice, cid)).json()["data"]["welcome_grant"]
        assert (grant["status"], grant["refusal_reason"], grant["claimable"]) == ("REFUSED", "NOT_ELIGIBLE", False)
        with pytest.raises(GrantUnavailable) as refused:
            _claim(world, second)
        assert refused.value.params["reason"] == "NOT_ELIGIBLE"
        with transaction(world.pool, strict_lock_order=True) as tx:
            status = service.grant_status(tx, second.user_id, k_member=world.settings.member_id_key)
        assert status is not None and status["refusal_reason"] == "NOT_ELIGIBLE"
        assert world.scalar("SELECT count(*) FROM welcome_grant WHERE user_id = %s", (second.user_id,)) == 0
        assert world.balance(second.user_id) == 0 and _grant_receipts(world, second.user_id) == []
    # the exclusion list holds keyed hashes only — no address
    with world.pool.connection() as conn:
        rows = str(conn.execute("SELECT row_to_json(x)::text FROM grant_email_exclusion x").fetchall())
    assert "@" not in rows


def test_parallel_first_joins_and_an_exclusion_credit_at_most_one_grant(world: World) -> None:
    """T-CONC-44: the same user's first joins through three invitations race each other and an e-mail exclusion of
    the user's address (an e-mail change committing at the same time): at most one grant, receipt and posting."""
    _ready(world)
    inviters = [world.sign_up(f"I{i}") for i in range(3)]
    cids = [world.create_community(m) for m in inviters]
    world.clock.advance(7 * DAY + 1)  # inviters and communities old enough (SEC-GR3)
    codes = [world.invite(world.log_in(m.email), c) for m, c in zip(inviters, cids, strict=True)]
    bob = world.sign_up("Bob")
    clients = [world.client() for _ in codes]
    for c in clients:
        c.cookies.set("__Host-yb_session", str(bob.client.cookies.get("__Host-yb_session")))
    tabs = [Member(c, bob.user_id, bob.email, bob.csrf) for c in clients]
    barrier = threading.Barrier(len(codes) + 1)
    results: list[Any] = []

    def join(m: Member, code: str) -> None:
        barrier.wait()
        results.append(world.join(m, code))

    def exclude() -> None:
        barrier.wait()
        digest = ids.grant_email_hash(world.settings.member_id_key, bob.email)
        with transaction(world.pool, strict_lock_order=True) as tx:
            tx.execute("INSERT INTO grant_email_exclusion (email_hash, user_id) VALUES (%s, %s)",
                       (digest, bob.user_id))  # fmt: skip

    threads = [threading.Thread(target=join, args=(t, c)) for t, c in zip(tabs, codes, strict=True)]
    threads.append(threading.Thread(target=exclude))
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert [r.status_code for r in results] == [201, 201, 201], [r.text for r in results]
    credited = world.scalar("SELECT count(*) FROM welcome_grant WHERE user_id = %s AND status = 'CREDITED'",
                            (bob.user_id,))  # fmt: skip
    assert credited <= 1
    assert (
        world.scalar("SELECT count(*) FROM posting WHERE kind = 'GRANT' AND user_id = %s", (bob.user_id,)) == credited
    )
    assert len(_grant_receipts(world, bob.user_id)) == credited
    assert [r.json()["data"]["welcome_grant"] is not None for r in results].count(True) == 1  # one first join
    with pytest.raises(GrantUnavailable):  # whatever happened, nothing more can be claimed
        _claim(world, bob)


def test_grants_against_budget_exhaustion_under_parallel_joins(world: World) -> None:
    """T-CONC-10/11 regression for grants: 5 parallel first joins against a budget of 2.5 grants — two credits, three
    BUDGET_EXHAUSTED refusals (claimable later), the budget never below zero, one receipt per credit."""
    _ready(world, budget=250 * YAP)
    alice = world.sign_up("Alice")
    cid = world.grant_ready_community(alice)
    code = world.invite(alice, cid, max_uses=5)
    joiners = [world.sign_up(f"J{i}") for i in range(5)]
    barrier = threading.Barrier(5)
    results: list[Any] = []

    def join(m: Member) -> None:
        barrier.wait()
        results.append(world.join(m, code))

    threads = [threading.Thread(target=join, args=(m,)) for m in joiners]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    grants = sorted((r.json()["data"]["welcome_grant"]["status"], r.json()["data"]["welcome_grant"]["refusal_reason"])
                    for r in results)  # fmt: skip
    assert grants == [("CREDITED", None)] * 2 + [("REFUSED", "BUDGET_EXHAUSTED")] * 3
    assert world.scalar("SELECT balance FROM ledger_account WHERE kind = 'GRANT_BUDGET'") == 50 * YAP
    assert world.scalar("SELECT count(*) FROM account_receipt WHERE receipt_type = 'GRANT'") == 2


# --- rate limits (T-SEC-54, B's rows of auth §6.2) ----------------------------------------------------------------


def _limited(world: World, spec: str, **env: str) -> FastAPI:
    settings = load_settings(world.db.env(YAPBET_RATE_LIMITS=spec, **env))
    return create_app(settings, pool=world.pool)


def _on(app: FastAPI, m: Member) -> Member:
    client = TestClient(app, base_url=ORIGIN)
    client.cookies.set("__Host-yb_session", str(m.client.cookies.get("__Host-yb_session")))
    return Member(client, m.user_id, m.email, m.csrf)


def _limited_problem(r: Any) -> None:
    body = problem(r, 429, "RATE_LIMITED")
    assert int(r.headers["Retry-After"]) >= 1 and body["params"]["retry_after_seconds"] >= 1
    assert set(body["params"]) == {"retry_after_seconds"}  # never says which key


def test_community_invitation_and_join_limits(world: World) -> None:
    app = _limited(world, "community_create.user_day=2/86400,invitation_create.user_community_day=2/86400,"
                          "join.user_day=1/86400,join.community_day=2/86400")  # fmt: skip
    alice = _on(app, world.sign_up("Alice"))
    key = UUID(int=7)
    assert alice.post("/api/v1/communities", {"name": "One", "locale": "en"}).status_code == 201
    assert alice.post("/api/v1/communities", {"name": "Two", "locale": "en"}).status_code == 201
    _limited_problem(alice.post("/api/v1/communities", {"name": "Three", "locale": "en"}, key=key))
    assert world.scalar("SELECT count(*) FROM idempotency_record") == 2  # the refused key was not consumed
    world.clock.advance(DAY + 1)
    world.step_up(alice)
    assert alice.post("/api/v1/communities", {"name": "Three", "locale": "en"}, key=key).status_code == 201
    cid = UUID(alice.get("/api/v1/communities").json()["data"][0]["community_id"])
    codes = [alice.post(f"/api/v1/communities/{cid}/invitations", {"max_uses": 5}).json()["data"]["code"]
             for _ in range(2)]  # fmt: skip
    _limited_problem(alice.post(f"/api/v1/communities/{cid}/invitations", {}))
    bob, carol, dave = (_on(app, world.sign_up(n)) for n in ("Bob", "Carol", "Dave"))
    assert world.join(bob, codes[0]).status_code == 201
    _limited_problem(world.join(bob, codes[1]))  # join.user_day = 1 (already member → limited first)
    assert world.join(carol, codes[0]).status_code == 201
    _limited_problem(world.join(dave, codes[0]))  # join.community_day = 2


def test_preview_lookups_are_limited_per_client_ip_behind_the_trusted_proxy(world: World) -> None:
    app = _limited(world, "invitation_preview_failed.ip_hour=2/3600,invitation_preview_ok.ip_hour=3/3600",
                   YAPBET_TRUSTED_PROXIES="10.0.0.1")  # fmt: skip
    alice = world.sign_up("Alice")
    cid = world.create_community(alice)
    code = world.invite(alice, cid)
    unknown = "A" * 26
    with TestClient(app, base_url=ORIGIN, client=("10.0.0.1", 443), raise_server_exceptions=False) as c:

        def ask(value: str, real: str, forged: str | None = None) -> Any:
            return c.get(f"/api/v1/invitations/{value}",
                         headers={"X-Forwarded-For": f"{forged}, {real}" if forged else real})  # fmt: skip

        assert ask(code, "198.51.100.1").status_code == 200
        assert [ask(unknown, "198.51.100.1").status_code for _ in range(2)] == [404, 404]
        _limited_problem(ask(code, "198.51.100.1"))  # failed-lookup budget spent: every lookup refused
        _limited_problem(ask(code, "198.51.100.1", forged="192.0.2.9"))  # a forged hop is never read
        assert [ask(code, "198.51.100.2").status_code for _ in range(3)] == [200, 200, 200]
        _limited_problem(ask(code, "198.51.100.2"))  # successes 3/h
        assert ask(unknown, "198.51.100.3").status_code == 404
    with TestClient(app, base_url=ORIGIN, client=("203.0.113.5", 443)) as direct:  # not a trusted proxy
        r = direct.get(f"/api/v1/invitations/{code}", headers={"X-Forwarded-For": "198.51.100.3"})
        assert r.status_code == 200  # its own key: the header of an untrusted peer is ignored


# --- retention with the D57 exception (DEC-7, D-7, T-PRV-24) --------------------------------------------------------


def _purge(maintenance_pool: ConnectionPool) -> retention.InvitationPurge:
    with maintenance_pool.connection() as conn, conn.transaction():
        return retention.purge_invitations(conn)


def test_retention_keeps_the_first_use_until_the_grant_is_decided(world: World,
                                                                   maintenance_pool: ConnectionPool) -> None:  # fmt: skip
    _ready(world, per_inviter_cap=1)
    alice, dave = world.sign_up("Alice"), world.sign_up("Dave")
    aged = world.grant_ready_community(alice)
    other = world.create_community(dave, "Other")
    young = world.create_community(alice, "Young")
    bob, carol, erin = world.sign_up("Bob"), world.sign_up("Carol"), world.sign_up("Erin")
    # Bob: deferred (community too new) — his first use is the D57 attribution
    bob_first = alice.post(f"/api/v1/communities/{young}/invitations", {"expires_in": "P1D"}).json()["data"]
    assert world.join(bob, bob_first["code"]).json()["data"]["welcome_grant"]["refusal_reason"] == "COMMUNITY_TOO_NEW"
    assert world.join(bob, world.invite(dave, other, expires_in="P1D")).status_code == 201  # a later, second use
    # Carol: credited (Alice's one grant); Erin: INVITER_CAP (final)
    assert world.join(carol, world.invite(alice, aged, expires_in="P1D")).json()["data"]["welcome_grant"][
        "status"] == "CREDITED"  # fmt: skip
    assert world.join(erin, world.invite(alice, aged, expires_in="P1D")).json()["data"]["welcome_grant"][
        "refusal_reason"] == "INVITER_CAP"  # fmt: skip
    revoked = alice.post(f"/api/v1/communities/{aged}/invitations", {}).json()["data"]["invitation"]["invitation_id"]
    assert send(alice, "DELETE", f"/api/v1/communities/{aged}/invitations/{revoked}").status_code == 204
    attribution = world.scalar("SELECT row(invitation_id, inviter_user_id)::text FROM welcome_grant WHERE user_id = %s",
                               (carol.user_id,))  # fmt: skip
    assert _purge(maintenance_pool) == retention.InvitationPurge(0, 0, 0)  # nothing has ended 90 days ago yet
    world.clock.advance(92 * DAY)
    first = _purge(maintenance_pool)
    assert (first.uses_deleted, first.invitations_deleted, first.uses_protected) == (3, 4, 1)
    uses = world.scalar("SELECT array_agg(user_id::text) FROM invitation_use")
    assert uses == [str(bob.user_id)]
    assert world.scalar("SELECT invitation_id FROM invitation_use") == UUID(bob_first["invitation"]["invitation_id"])
    assert world.scalar("SELECT count(*) FROM invitation") == 1
    assert world.scalar("SELECT row(invitation_id, inviter_user_id)::text FROM welcome_grant WHERE user_id = %s",
                        (carol.user_id,)) == attribution  # the grant row keeps the attribution  # fmt: skip
    assert _purge(maintenance_pool) == retention.InvitationPurge(0, 0, 1)  # idempotent
    # Bob's claim still finds his original attribution (Alice's cap is spent: final, and only then deletable)
    with pytest.raises(GrantUnavailable) as refused:
        _claim(world, bob)
    assert refused.value.params["reason"] == "INVITER_CAP"
    world.publish_grant_policy(per_inviter_cap=2)
    assert _claim(world, bob)["status"] == "CREDITED"
    assert world.scalar("SELECT inviter_user_id FROM welcome_grant WHERE user_id = %s", (bob.user_id,)) == alice.user_id
    last = _purge(maintenance_pool)
    assert (last.uses_deleted, last.invitations_deleted) == (1, 1)
    assert world.scalar("SELECT count(*) FROM invitation_use") == 0
    # a credited user whose uses were all deleted is not "first" again: a new join decides nothing
    alice, bob = world.log_in(alice.email), world.log_in(bob.email)
    r = world.join(bob, world.invite(alice, aged))
    assert r.status_code == 201 and r.json()["data"]["welcome_grant"] is None
    assert world.scalar("SELECT count(*) FROM posting WHERE kind = 'GRANT' AND user_id = %s", (bob.user_id,)) == 1
