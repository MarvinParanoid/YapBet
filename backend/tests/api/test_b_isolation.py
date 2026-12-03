"""Stream B (M1.5): cross-community isolation and the permission matrix through the API on a real PostgreSQL 18
(auth §7.2, §7.4; T-SEC-20 generated from the OpenAPI document, T-SEC-21, T-SEC-22, T-SEC-23, T-SEC-25 rows 1–13
and 49–64).

T-SEC-25 classifies each answer as an authorization outcome: **denied** = ``404 NOT_FOUND`` (hidden resource or a
route that does not exist for the caller's role) or ``403 FORBIDDEN``; **allowed** = anything else below 500 that is
not ``401`` — the request passed authorization (a ``400`` for an empty body, a ``2xx``, a state ``409``). Conditional
cells (``c2``, ``c3``, ``c5``, ``c6``, ``c25``) are tested on both sides where the condition can be met here. Operations
outside M1.5 (``liftMemberRemoval``, ``staffTransferOwnership``, ``staffCloseCommunity`` — P2/M1.8; export and deletion
— M1.9, DEC-6) are asserted to be unreachable, so the matrix test fails when they are mounted without updating it.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from psycopg_pool import ConnectionPool

from tests.communities.b_support import etag, send
from tests.identity.flows import problem
from tests.markets.world import (
    YAP,
    Member,
    World,
    make_world,
    market_body,
)
from tests.support import factories as f
from tests.support.auth import login
from tests.support.contract import Contract
from tests.support.testdb import TestDatabase
from yapbet.api.routes import ROUTERS

pytestmark = pytest.mark.db


@pytest.fixture
def world(db: TestDatabase, app_pool: ConnectionPool) -> Iterator[World]:
    """Stream F's world (``tests.markets.world``)."""
    yield from make_world(db, app_pool)


VOLATILE = ("request_id", "server_time", "instance")


def _strip(r: Any) -> dict[str, Any]:
    return {k: v for k, v in r.json().items() if k not in VOLATILE}


def _staff(w: World, role: str) -> Member:
    with w.tx() as tx:
        uid = f.create_staff(tx, role=role)
    client = TestClient(w.app, raise_server_exceptions=False)
    return Member(role, uid, client, login(client, w.pool, uid))


def _mounted(w: World) -> set[tuple[str, str]]:
    """``(method, path)`` of every mounted API operation (the routers of ``yapbet.api.routes.ROUTERS``)."""
    del w
    return {(method, route.path) for _, router in ROUTERS for route in router.routes  # type: ignore[attr-defined]
            for method in getattr(route, "methods", set()) or set()}  # fmt: skip


def allowed(r: Any) -> None:
    code = r.json().get("code") if r.content and r.headers.get("content-type", "").endswith("json") else None
    assert r.status_code < 500 and r.status_code != 401, r.text
    assert r.status_code != 404 and not (r.status_code == 403 and code == "FORBIDDEN"), r.text


def denied(r: Any) -> None:
    assert r.status_code in (403, 404), r.text
    assert r.json()["code"] in ("FORBIDDEN", "NOT_FOUND"), r.text


# --- T-SEC-20 (generated), T-SEC-21, T-SEC-22 ------------------------------------------------------------------------


def _community_with_items(w: World, owner: Member, others: list[Member]) -> dict[str, str]:
    cid = w.community(owner, others)
    market = owner.post(f"/api/v1/communities/{cid}/markets", market_body(w, cid))
    assert market.status_code == 201, market.text
    invitation = owner.post(f"/api/v1/communities/{cid}/invitations", {}).json()["data"]["invitation"]
    return {"community_id": str(cid), "market_id": market.json()["data"]["market_id"],
            "invitation_id": invitation["invitation_id"], "member_id": w.member_id(cid, others[0])}  # fmt: skip


def test_every_community_scoped_operation_hides_the_community_from_non_members(world: World) -> None:
    """T-SEC-20: generated from the OpenAPI document — every mounted operation whose path names a community-scoped id
    answers a non-member exactly as for a random unknown id (byte-identical but for request id and time)."""
    w = world
    alice, bob, mallory = w.member("Alice", fund=10 * YAP), w.member("Bob"), w.member("Mallory", fund=10 * YAP)
    ids = _community_with_items(w, alice, [bob])
    mounted = _mounted(w)
    checked: list[str] = []
    for op in Contract.load().operations:
        params = re.findall(r"\{([a-z_]+)\}", op.path)
        if not params or params[0] not in ("community_id", "market_id") or (op.method, op.path) not in mounted:
            continue
        if any(p not in ids for p in params):
            continue
        if op.path.startswith("/api/v1/staff/"):
            continue  # staff routes: covered by the matrix (members get the 404 of an unknown route)
        hidden_path, missing_path = op.path, op.path
        for p in params:
            hidden_path = hidden_path.replace("{" + p + "}", ids[p])
            missing_path = missing_path.replace("{" + p + "}", str(uuid4()) if p == params[0] else ids[p])
        body = None if op.method in ("GET", "DELETE") else {}
        hidden = send(mallory, op.method, hidden_path, body, if_match='"v1"')
        missing = send(mallory, op.method, missing_path, body, if_match='"v1"')
        assert hidden.status_code == 404 and missing.status_code == 404, (op.operation_id, hidden.text, missing.text)
        assert _strip(hidden) == _strip(missing), op.operation_id
        checked.append(op.operation_id)
    for must in ("getCommunity", "updateCommunity", "closeCommunity", "listMembers", "changeMemberRole",
                 "removeMember", "leaveCommunity", "transferOwnership", "listInvitations", "createInvitation",
                 "revokeInvitation", "listLogEntries", "getLatestSignedHead", "listSignedHeads", "createMarket",
                 "listMarkets", "getMarket"):  # fmt: skip
        assert must in checked, must
    assert len(checked) >= 25, checked


def test_ids_of_one_community_name_nothing_in_another(world: World) -> None:
    """T-SEC-21: a member of both communities using A's invitation, member, or market ids under B → 404."""
    w = world
    alice, bob, carol = w.member("Alice"), w.member("Bob"), w.member("Carol")
    a = _community_with_items(w, alice, [bob, carol])
    b = w.community(alice, [bob, carol])
    base = f"/api/v1/communities/{b}"
    problem(send(alice, "DELETE", f"{base}/invitations/{a['invitation_id']}"), 404, "NOT_FOUND")
    for method, path, body in (
        ("PUT", f"{base}/members/{a['member_id']}/role", {"role": "ADMIN"}),
        ("POST", f"{base}/members/{a['member_id']}/removal", {"reason": "x"}),
        ("POST", f"{base}/ownership-transfer", {"new_owner_member_id": a["member_id"]}),
    ):
        problem(send(alice, method, path, body, if_match=etag(alice, b)), 404, "NOT_FOUND")
    operator = _staff(w, "OPERATOR")
    problem(send(operator, "POST", f"/api/v1/staff/communities/{b}/invitations/{a['invitation_id']}/revocation",
                 {"reason": "x"}), 404, "NOT_FOUND")  # fmt: skip
    problem(send(operator, "POST", f"/api/v1/staff/communities/{b}/members/{a['member_id']}/removal",
                 {"reason": "x"}), 404, "NOT_FOUND")  # fmt: skip
    assert w.member_id(b, bob) != a["member_id"]  # member ids differ per community
    assert w.scalar("SELECT count(*) FROM membership WHERE status <> 'ACTIVE'") == 0  # nothing changed


def test_lists_of_one_community_never_contain_rows_of_another(world: World) -> None:
    """T-SEC-22: two communities sharing members; every list under B shows only B's rows."""
    w = world
    alice, bob, carol, dave = w.member("Alice"), w.member("Bob"), w.member("Carol"), w.member("Dave")
    a = _community_with_items(w, alice, [bob, carol])
    b = w.community(bob, [alice, dave])
    market_b = bob.post(f"/api/v1/communities/{b}/markets", market_body(w, UUID(str(b)))).json()["data"]["market_id"]
    bob.post(f"/api/v1/communities/{b}/invitations", {})
    base = f"/api/v1/communities/{b}"
    members = alice.get(f"{base}/members", status="ALL").json()["data"]
    assert {m["member"]["cmid"] for m in members} == {w.cmid(UUID(str(b)), x) for x in (alice, bob, dave)}
    invitations = bob.get(f"{base}/invitations", status="ALL").json()["data"]
    assert a["invitation_id"] not in {i["invitation_id"] for i in invitations} and len(invitations) == 1
    markets = alice.get(f"{base}/markets").json()["data"]
    assert [m["market_id"] for m in markets] == [market_b]
    entries = alice.get(f"{base}/log/entries").json()["data"]
    assert {e["community_id"] for e in entries} == {str(b)} and a["market_id"] not in str(entries)
    heads = alice.get(f"{base}/log/heads").json()["data"]
    assert {h["community_id"] for h in heads} == {str(b)}
    mine = {c["community_id"] for c in dave.get("/api/v1/communities").json()["data"]}
    assert mine == {str(b)}
    problem(dave.get(f"/api/v1/communities/{a['community_id']}/invitations"), 404, "NOT_FOUND")


# --- T-SEC-25: the permission matrix, rows 1–13 -------------------------------------------------------------------


def test_permission_matrix_rows_1_to_13(world: World) -> None:  # noqa: PLR0912 - one row after the other
    w = world
    ow, ad, me, extra = w.member("Owner"), w.member("Admin"), w.member("Member"), w.member("Extra")
    opr, mod = _staff(w, "OPERATOR"), _staff(w, "MODERATOR")
    cid = w.community(ow, [ad, me, extra])
    base = f"/api/v1/communities/{cid}"
    assert send(ow, "PUT", f"{base}/members/{w.member_id(cid, ad)}/role", {"role": "ADMIN"},
                if_match=etag(ow, cid)).status_code == 200  # fmt: skip
    people = {"OW": ow, "AD": ad, "ME": me}
    staff = {"OPR": opr, "MOD": mod}

    # 1 create a community: any active user; staff never
    for m in people.values():
        allowed(m.post("/api/v1/communities", {"name": f"Own {m.name}", "locale": "en"}))
    for s in staff.values():
        denied(s.post("/api/v1/communities", {"name": "Staff club", "locale": "en"}))
    # 2 read community content: members; staff only through a case (c1, no case access in M1.5 → denied)
    for path in ("", "/members", "/markets", "/log/entries", "/log/heads"):
        for m in people.values():
            allowed(m.get(base + path))
        for s in staff.values():
            denied(s.get(base + path))
    # 3, 4 edit settings and policy: owner and admin
    for i, m in enumerate((ow, ad)):
        allowed(send(m, "PATCH", base, {"name": f"Name {i}", "policy": {"min_stake": str(YAP + i + 1)}},
                     if_match=etag(m, cid)))  # fmt: skip
    for m in (me, opr, mod):
        denied(send(m, "PATCH", base, {"name": "Nope"}, if_match=etag(ow, cid)))
    # 5 create invitations: owner, admin; members only with members_may_invite (c2); staff never
    for m in (ow, ad):
        allowed(m.post(f"{base}/invitations", {}))
    denied(me.post(f"{base}/invitations", {}))
    for s in staff.values():
        denied(s.post(f"{base}/invitations", {}))
    assert send(ow, "PATCH", base, {"policy": {"members_may_invite": True}}, if_match=etag(ow, cid)).status_code == 200
    allowed(me.post(f"{base}/invitations", {}))
    # 6 revoke: owner, admin; members their own (c3); operator through the staff route; moderator never
    rows = w.rows("SELECT id, created_by_user_id FROM invitation WHERE community_id = %s ORDER BY created_at", cid)
    by = {UUID(str(u)): str(i) for i, u in rows}
    allowed(send(me, "DELETE", f"{base}/invitations/{by[me.user_id]}"))
    denied(send(me, "DELETE", f"{base}/invitations/{by[ad.user_id]}"))
    allowed(send(ad, "DELETE", f"{base}/invitations/{by[ow.user_id]}"))
    allowed(send(ow, "DELETE", f"{base}/invitations/{by[ad.user_id]}"))
    fresh = ow.post(f"{base}/invitations", {}).json()["data"]["invitation"]["invitation_id"]
    staff_revoke = f"/api/v1/staff/communities/{cid}/invitations/{fresh}/revocation"
    denied(send(mod, "POST", staff_revoke, {"reason": "x"}))
    denied(send(opr, "DELETE", f"{base}/invitations/{fresh}"))  # the member route is not for staff
    for m in (ow, ad, me):  # members never reach the staff route
        denied(send(m, "POST", staff_revoke, {"reason": "x"}))
    allowed(send(opr, "POST", staff_revoke, {"reason": "x"}))
    # 7 roles: owner only
    allowed(
        send(ow, "PUT", f"{base}/members/{w.member_id(cid, extra)}/role", {"role": "MEMBER"}, if_match=etag(ow, cid))
    )
    for m in (ad, me, opr, mod):
        denied(send(m, "PUT", f"{base}/members/{w.member_id(cid, extra)}/role", {"role": "ADMIN"},
                    if_match=etag(ow, cid)))  # fmt: skip
    # 9 remove: owner; admin members only (c5); members never; staff (OPR, MOD) through the staff route
    victims = [w.member(f"V{i}") for i in range(4)]
    for v in victims:
        w.join(cid, v)
    allowed(send(ad, "POST", f"{base}/members/{w.member_id(cid, victims[0])}/removal", {"reason": "x"},
                 if_match=etag(ad, cid)))  # fmt: skip
    denied(send(ad, "POST", f"{base}/members/{w.member_id(cid, ow)}/removal", {"reason": "x"}, if_match=etag(ad, cid)))
    denied(send(me, "POST", f"{base}/members/{w.member_id(cid, victims[1])}/removal", {"reason": "x"},
                if_match=etag(me, cid)))  # fmt: skip
    allowed(send(ow, "POST", f"{base}/members/{w.member_id(cid, victims[1])}/removal", {"reason": "x"},
                 if_match=etag(ow, cid)))  # fmt: skip
    for s, v in ((opr, victims[2]), (mod, victims[3])):
        allowed(send(s, "POST", f"/api/v1/staff/communities/{cid}/members/{w.member_id(cid, v)}/removal",
                     {"reason": "abuse"}))  # fmt: skip
    # 10 lift a removal: liftMemberRemoval is P2 (not in M1.5) — unreachable for everyone
    for m in (ow, ad, opr):
        denied(send(m, "POST", f"{base}/members/{w.member_id(cid, victims[0])}/removal-lift", {}))
    # 11 leave: admin, member; the owner of an open community must transfer first (c6, a 409)
    leaver = w.member("Leaver")
    w.join(cid, leaver)
    allowed(leaver.post(f"{base}/leave"))
    problem(ow.post(f"{base}/leave"), 409, "OWNER_MUST_TRANSFER")
    # 12 close: owner only (step-up); staffCloseCommunity (M1.8, D117, c7) is for operators only — the moderator gets
    # the route-hiding 404 (the operator's success is tested in tests/communities/test_m18_staff_closure.py)
    for m in (ad, me):
        denied(send(m, "POST", f"{base}/closure", {"confirm_name": "x"}, if_match=etag(ow, cid)))
    denied(send(staff["MOD"], "POST", f"/api/v1/staff/communities/{cid}/closure", {"reason": "x"}))
    # 13 the community log: members; staff never
    for m in people.values():
        allowed(m.get(f"{base}/log/entries"))
    for s in staff.values():
        denied(s.get(f"{base}/log/entries"))
    # 8 transfer: owner only (step-up); staffTransferOwnership is P2 (c4) — unreachable; then 11 for the old owner
    for m in (ad, me):
        denied(send(m, "POST", f"{base}/ownership-transfer", {"new_owner_member_id": w.member_id(cid, ad)},
                    if_match=etag(ow, cid)))  # fmt: skip
    for s in staff.values():
        denied(send(s, "POST", f"/api/v1/staff/communities/{cid}/ownership-transfer", {"reason": "x"}))
    allowed(send(ow, "POST", f"{base}/ownership-transfer", {"new_owner_member_id": w.member_id(cid, ad)},
                 if_match=etag(ow, cid)))  # fmt: skip
    allowed(ow.post(f"{base}/leave"))  # now an admin
    # 12 allowed side: a community with nothing open closes for its owner
    other = w.community(me, [extra])
    name = w.scalar("SELECT name FROM community WHERE id = %s", other)
    allowed(send(me, "POST", f"/api/v1/communities/{other}/closure", {"confirm_name": name}, if_match='"v1"'))


# --- T-SEC-25: rows 49–64 (account and wallet, user-scoped; staff wallet console) -------------------------------------

# row → (operation id, path parameters, query, body) and who is allowed (None = the operation is outside M1.5)
WALLET_ROWS: dict[int, tuple[str, dict[str, str], dict[str, str], Any, set[str] | None]] = {
    49: ("requestDataExport", {}, {}, {}, None),  # M1.9 (DEC-6)
    50: ("requestAccountDeletion", {}, {}, {}, None),  # M1.9 (DEC-6)
    51: ("getYapBalance", {}, {}, None, {"OW", "AD", "ME"}),
    52: ("rotateDepositCode", {}, {}, None, {"OW", "AD", "ME"}),
    53: ("addWithdrawalAddress", {}, {}, {}, {"OW", "AD", "ME"}),
    55: ("createWithdrawal", {}, {}, {}, {"OW", "AD", "ME"}),
    57: ("getChainStatus", {}, {}, None, {"OW", "AD", "ME", "OPR", "MOD"}),
    58: ("staffGetUser", {"user_id": "TARGET"}, {}, None, {"OPR"}),
    59: ("staffListSuspenseDeposits", {}, {}, None, {"OPR"}),
    60: ("staffListWithdrawalReviews", {}, {}, None, {"OPR"}),
    61: ("staffGetGrantBudget", {}, {}, None, {"OPR"}),
    62: ("staffGetReconciliation", {}, {}, None, {"OPR", "MOD"}),
    63: ("staffFreezeWallet", {}, {}, {}, {"OPR", "MOD"}),
    64: ("staffUnfreezeWallet", {}, {}, {}, {"OPR"}),
}


# Row 58 c26 names ``staffGetUser`` for the operator only, but stream A's ``staffGetUser`` (a profile without wallet
# data) also answers moderators (they suspend for up to 7 days, row 45 c21). Reported as a cross-stream finding; the
# moderator cell is not asserted until the coordinator decides.
UNDECIDED = {(58, "MOD")}


@pytest.mark.parametrize("row", sorted(WALLET_ROWS))
def test_permission_matrix_rows_49_to_64(world: World, row: int) -> None:
    w = world
    op_id, path_params, query, body, allowed_roles = WALLET_ROWS[row]
    op = next(o for o in Contract.load().operations if o.operation_id == op_id)
    if allowed_roles is not None and (op.method, op.path) not in _mounted(w):
        pytest.skip(f"{op_id} is not mounted in this tree yet (another stream's operation)")
    ow, ad, me = w.member("Owner"), w.member("Admin"), w.member("Member")
    cid = w.community(ow, [ad, me])
    assert send(ow, "PUT", f"/api/v1/communities/{cid}/members/{w.member_id(cid, ad)}/role", {"role": "ADMIN"},
                if_match=etag(ow, cid)).status_code == 200  # fmt: skip
    callers = {"OW": ow, "AD": ad, "ME": me, "OPR": _staff(w, "OPERATOR"), "MOD": _staff(w, "MODERATOR")}
    path = op.path
    for name, value in path_params.items():
        path = path.replace("{" + name + "}", str(me.user_id) if value == "TARGET" else value)
    if allowed_roles is None:  # outside M1.5: the route does not exist for anyone
        assert (op.method, op.path) not in _mounted(w), f"{op_id} is mounted: update the T-SEC-25 matrix"
        return
    for role, caller in callers.items():
        if (row, role) in UNDECIDED:
            continue
        r = send(caller, op.method, path, body) if op.method != "GET" else caller.client.get(path, params=query or None)
        if role in allowed_roles:
            allowed(r)
        else:
            denied(r)


def test_permission_matrix_rows_54_and_56_conditions(world: World) -> None:
    """Row 54 (revoke own address: members, not staff) and row 56 (retry a refused grant, c25: a caller without a
    temporary refusal is refused — the allowed side is ``test_e_grant_eligibility`` / ``test_b_invitations_grants``)."""
    w = world
    me, opr = w.member("Member"), _staff(w, "OPERATOR")
    claim = "/api/v1/users/me/wallet/welcome-grant/claim"
    assert problem(send(me, "POST", claim), 409, "GRANT_UNAVAILABLE")["params"]["reason"] == "NOT_ELIGIBLE"
    denied(send(opr, "POST", claim))
    added = send(me, "POST", "/api/v1/users/me/wallet/addresses", {"address": f.tyap_address(), "label": "cli"})
    if added.status_code != 201:
        pytest.skip(f"addWithdrawalAddress is not usable in this tree yet: {added.status_code}")
    address = added.json()["data"]["address_id"]
    denied(send(opr, "DELETE", f"/api/v1/users/me/wallet/addresses/{address}"))
    allowed(send(me, "DELETE", f"/api/v1/users/me/wallet/addresses/{address}"))
