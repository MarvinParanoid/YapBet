"""M1.5 shared foundation (docs/spec/m1.5-integration-contracts.md): the operation list and router owners, the
client-IP resolver behind trusted proxies (spoofing), the M1.5 configuration (minimum age without silent weakening,
deposit-code keys, proxies, limits), the shared rate-limit primitive, sealed deposit codes and their migration path,
the account-receipt primitive verified with ``yapbet_canonical``, the software WebAuthn authenticator against
``py_webauthn``, and the isolation of test-only facilities."""

from __future__ import annotations

import ast
import ipaddress
import logging
import threading
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4, uuid7

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from psycopg_pool import ConnectionPool
from starlette.responses import Response
from webauthn import verify_authentication_response, verify_registration_response
from webauthn.helpers.exceptions import InvalidAuthenticationResponse, InvalidRegistrationResponse
from yapbet_canonical import KeyTimeline, VerificationError, derive_account
from yapbet_canonical.verify.accounts import verify_account_receipt

from tests.identity import flows
from tests.identity.flows import World
from tests.support import factories as f
from tests.support.testdb import TestDatabase
from tests.support.webauthn import SoftwareAuthenticator
from tests.test_m13_foundation import M13_OPERATIONS, _openapi_operations
from yapbet.api.app import create_app
from yapbet.api.client_ip import client_ip, resolve
from yapbet.api.routes import ROUTERS
from yapbet.config import ConfigError, Settings, load_settings, require_app_secrets
from yapbet.db.tx import transaction
from yapbet.evidence import account_receipts, ids
from yapbet.evidence.log import format_timestamp
from yapbet.identity import limits as identity_limits
from yapbet.identity import refusals
from yapbet.platform import limits
from yapbet.transfers.deposits import codes, sealing

world = flows.world  # stream A's API world fixture (uses this module's settings fixture)
SRC = Path(__file__).resolve().parents[1] / "src" / "yapbet"
ORIGIN = "https://yapbet.test"

# --- the M1.5 operation list (contracts §3): operationId -> owning stream ---------------------------------------------

# M1.3 operations, re-owned for M1.5: E's auth/users -> A, communities -> B, wallet and staff wallet -> C; F's stay F
# (frozen M1.3 code; markets and challenges are not M1.5 scope).
_REOWNED = {
    **dict.fromkeys(
        [
            "requestEmailLogin",
            "verifyLoginCode",
            "completeSignup",
            "getSession",
            "logout",
            "requestStepUpCode",
            "verifyStepUpCode",
            "getMe",
        ],
        "A",
    ),
    **dict.fromkeys(
        [
            "createCommunity",
            "listMyCommunities",
            "getCommunity",
            "createInvitation",
            "getInvitationPreview",
            "acceptInvitation",
            "listMembers",
        ],
        "B",
    ),
    **dict.fromkeys(
        [
            "getYapBalance",
            "listYapHistory",
            "getDepositInstructions",
            "claimWelcomeGrant",
            "listWithdrawalAddresses",
            "addWithdrawalAddress",
            "quoteWithdrawal",
            "createWithdrawal",
            "listWithdrawals",
            "getWithdrawal",
            "staffListWithdrawalReviews",
            "staffApproveWithdrawal",
            "staffGetReconciliation",
        ],
        "C",
    ),
}
M15_NEW: dict[str, str] = {
    # A: auth, sessions, passkeys, account, staff accounts
    **dict.fromkeys(
        [
            "previewLoginLink",
            "consumeLoginLink",
            "listSessions",
            "revokeSession",
            "logoutEverywhere",
            "beginPasskeyRegistration",
            "finishPasskeyRegistration",
            "beginPasskeyAuthentication",
            "finishPasskeyAuthentication",
            "listPasskeys",
            "deletePasskey",
            "updateMe",
            "requestEmailChange",
            "confirmEmailChange",
            "staffSuspendUser",
            "staffReinstateUser",
            "staffGetUser",
            "staffListAuditEvents",
            "cancelEmailChange",  # M1.5 integration change request CR-A3 (SEC-R3 cancellation from any session)
        ],
        "A",
    ),
    # B: communities, invitations, members, staff community actions, signed heads
    **dict.fromkeys(
        [
            "updateCommunity",
            "closeCommunity",
            "listInvitations",
            "revokeInvitation",
            "changeMemberRole",
            "removeMember",
            "leaveCommunity",
            "transferOwnership",
            "staffRevokeInvitation",
            "staffRemoveMember",
            "listSignedHeads",
        ],
        "B",
    ),
    # C: wallet, chain status, staff wallet
    **dict.fromkeys(
        [
            "rotateDepositCode",
            "listMyAccountReceipts",
            "revokeWithdrawalAddress",
            "cancelWithdrawal",
            "getChainStatus",
            "staffRejectWithdrawal",
            "staffGetGrantBudget",
            "staffFreezeWallet",
            "staffUnfreezeWallet",
            "staffListSuspenseDeposits",
            "staffAttributeDeposit",
            "staffReturnDeposit",
        ],
        "C",
    ),
}
M15_OPERATIONS: dict[str, str] = {op: _REOWNED.get(op, owner) for op, owner in M13_OPERATIONS.items()} | M15_NEW
ROUTER_OWNERS: dict[str, frozenset[str]] = {
    "auth": frozenset("A"),
    "users": frozenset("A"),
    "communities": frozenset("B"),
    "wallet": frozenset("C"),
    "staff": frozenset("C"),
    "markets": frozenset("F"),
    "challenges": frozenset("F"),
    "verification": frozenset({"F", "B"}),
    "staff_accounts": frozenset("A"),
    "staff_communities": frozenset("B"),
}


def test_the_m15_operation_list_is_the_m13_subset_plus_42_operations_of_the_openapi_document() -> None:
    ops = _openapi_operations()
    assert len(M15_NEW) == 42 and len(M15_OPERATIONS) == 91
    assert not set(M15_NEW) & set(M13_OPERATIONS)
    assert sorted(set(M15_OPERATIONS) - set(ops)) == []
    assert set(M15_OPERATIONS.values()) == {"A", "B", "C", "F"}
    assert sum(1 for op in M15_NEW.values() if op == "A") == 19
    assert sum(1 for op in M15_NEW.values() if op == "B") == 11
    assert sum(1 for op in M15_NEW.values() if op == "C") == 12


def test_router_registry_has_one_router_per_area_with_known_owners() -> None:
    assert [area for area, _ in ROUTERS] == list(ROUTER_OWNERS)
    assert len({id(r) for _, r in ROUTERS}) == len(ROUTERS)
    assert all(r.prefix == "/api/v1" for _, r in ROUTERS)


def test_every_mounted_route_is_an_operation_of_its_router_owner() -> None:
    """A, B and C may only mount operations of the M1.5 list, at the OpenAPI path and method, in their own router."""
    by_route = {route: op for op, route in _openapi_operations().items()}
    problems = []
    for area, router in ROUTERS:
        for route in router.routes:
            for method in getattr(route, "methods", set()) - {"HEAD"}:
                op = by_route.get((method, route.path))  # type: ignore[attr-defined]
                if op is None or M15_OPERATIONS.get(op) not in ROUTER_OWNERS[area]:
                    problems.append(f"{area}: {method} {route.path} -> {op}")  # type: ignore[attr-defined]
    assert problems == []


# --- client IP behind the reverse proxy (defect A21/R1) -------------------------------------------------------------

PROXIES = (ipaddress.ip_network("10.0.0.0/30"), ipaddress.ip_network("fd00::/64"))


@pytest.mark.parametrize(
    ("peer", "xff", "proxies", "expected"),
    [
        # no trusted proxy configured: the peer, whatever the client claims
        ("203.0.113.7", ["198.51.100.1"], (), "203.0.113.7"),
        # an untrusted peer cannot choose its key by sending X-Forwarded-For
        ("203.0.113.7", ["198.51.100.1"], PROXIES, "203.0.113.7"),
        # behind the proxy: the address the proxy appended
        ("10.0.0.1", ["198.51.100.9"], PROXIES, "198.51.100.9"),
        # a client-forged prefix is ignored: only the right-most untrusted hop counts
        ("10.0.0.1", ["1.1.1.1, 2.2.2.2, 198.51.100.9"], PROXIES, "198.51.100.9"),
        ("10.0.0.1", ["1.1.1.1", "198.51.100.9"], PROXIES, "198.51.100.9"),
        # two trusted hops (proxy chain), then the client
        ("10.0.0.1", ["9.9.9.9, 198.51.100.9, 10.0.0.2"], PROXIES, "198.51.100.9"),
        # malformed hop where the client should be: the nearest trusted proxy (shared key, never client-chosen)
        ("10.0.0.1", ["1.1.1.1, garbage"], PROXIES, "10.0.0.1"),
        ("10.0.0.1", ["198.51.100.9, unknown, 10.0.0.2"], PROXIES, "10.0.0.2"),
        # proxy without a header: the proxy itself
        ("10.0.0.1", [], PROXIES, "10.0.0.1"),
        # IPv6, ports and IPv4-mapped forms
        ("fd00::1", ["[2001:db8::5]:443"], PROXIES, "2001:db8::5"),
        ("::ffff:10.0.0.1", ["198.51.100.9:5555"], PROXIES, "198.51.100.9"),
        # a peer that is no IP address (in-process test client) is passed through
        ("testclient", ["198.51.100.9"], PROXIES, "testclient"),
    ],
)
def test_client_ip_honours_only_trusted_proxy_hops(peer: str, xff: list[str], proxies: Any, expected: str) -> None:
    assert resolve(peer, xff, proxies) == expected


def _ip_app(settings: Settings) -> FastAPI:
    app = FastAPI()
    app.state.settings = settings

    @app.get("/ip")
    async def ip(request: Request) -> Response:
        return Response(client_ip(request) or "")

    return app


def test_forwarding_headers_are_spoof_resistant_through_the_asgi_request() -> None:
    """``X-Forwarded-For`` from a non-proxy and ``Forwarded`` from anyone never change the address."""
    settings = load_settings({"YAPBET_ENVIRONMENT": "test", "YAPBET_TRUSTED_PROXIES": "10.0.0.1"})
    direct = TestClient(_ip_app(settings), client=("203.0.113.7", 1234))
    assert direct.get("/ip", headers={"X-Forwarded-For": "1.2.3.4"}).text == "203.0.113.7"
    assert direct.get("/ip", headers={"Forwarded": "for=1.2.3.4"}).text == "203.0.113.7"
    proxied = TestClient(_ip_app(settings), client=("10.0.0.1", 1234))
    assert proxied.get("/ip", headers={"X-Forwarded-For": "6.6.6.6, 198.51.100.9"}).text == "198.51.100.9"
    assert proxied.get("/ip", headers={"Forwarded": "for=6.6.6.6", "X-Forwarded-For": "198.51.100.9"}).text == (
        "198.51.100.9"
    )
    untrusted = load_settings({"YAPBET_ENVIRONMENT": "test"})
    assert (
        TestClient(_ip_app(untrusted), client=("10.0.0.1", 1))
        .get("/ip", headers={"X-Forwarded-For": "198.51.100.9"})
        .text
        == "10.0.0.1"
    )


@pytest.mark.db
def test_per_ip_login_limit_separates_clients_behind_the_proxy_and_resists_spoofing(
    db: TestDatabase, app_pool: ConnectionPool
) -> None:
    """SEC-L8 20/h per IP (defect A21): behind the proxy two clients have separate keys; a limited client cannot
    escape by forging ``X-Forwarded-For`` (the proxy appends its real address on the right)."""
    settings = load_settings(db.env(YAPBET_TRUSTED_PROXIES="10.0.0.1"))
    app = create_app(settings, pool=app_pool)
    with TestClient(app, base_url=ORIGIN, client=("10.0.0.1", 443), raise_server_exceptions=False) as c:

        def ask(n: int, real: str, forged: str | None = None) -> int:
            xff = f"{forged}, {real}" if forged else real
            r = c.post("/api/v1/auth/login-requests", json={"email": f"u{n}-{real}@example.org"},
                       headers={"Origin": ORIGIN, "X-Forwarded-For": xff})  # fmt: skip
            return r.status_code

        assert [ask(i, "198.51.100.1") for i in range(20)] == [202] * 20
        assert ask(20, "198.51.100.1") == 429
        assert ask(21, "198.51.100.1", forged="192.0.2.77") == 429
        assert ask(22, "198.51.100.2") == 202


# --- configuration --------------------------------------------------------------------------------------------------


def _keyfile(tmp_path: Path, text: str, name: str = "k_deposit.keys") -> Path:
    path = tmp_path / name
    path.write_text(text)
    path.chmod(0o600)
    return path


def test_minimum_age_is_configured_validated_and_never_silently_weakened(tmp_path: Path) -> None:
    base = {"YAPBET_ENVIRONMENT": "test"}
    assert load_settings(base).min_age == 18 and not load_settings(base).min_age_explicit
    assert load_settings(base | {"YAPBET_MIN_AGE": "21"}).min_age == 21
    for bad in ("15", "22", "17.5", "x"):
        with pytest.raises(ConfigError):
            load_settings(base | {"YAPBET_MIN_AGE": bad})
    with pytest.raises(ConfigError, match="LEGAL_BASIS"):
        load_settings(base | {"YAPBET_MIN_AGE": "16"})
    lowered = load_settings(base | {"YAPBET_MIN_AGE": "16", "YAPBET_MIN_AGE_LEGAL_BASIS": "legal memo LM-2026-07"})
    assert lowered.min_age == 16 and lowered.min_age_legal_basis == "legal memo LM-2026-07"
    # production: the threshold must be set explicitly (no reliance on a default)
    with pytest.raises(ConfigError, match="YAPBET_MIN_AGE"):
        require_app_secrets(load_settings({}))


@pytest.fixture
def settings(db: TestDatabase) -> Settings:
    """For the ``world`` fixture of stream A's flows: a deployment configured with the threshold 21."""
    return load_settings(db.env(YAPBET_MIN_AGE="21"))


@pytest.mark.db
def test_sign_up_stores_the_configured_threshold(world: World) -> None:
    member = world.sign_up("Ada")
    assert world.scalar("SELECT age_threshold FROM app_user WHERE id = %s", (member.user_id,)) == 21


def test_deposit_code_keys_trusted_proxies_and_limit_overrides(tmp_path: Path) -> None:
    base = {"YAPBET_ENVIRONMENT": "test"}
    keys = _keyfile(tmp_path, "v1:" + "11" * 32 + "\n\nv2:" + "22" * 32 + "\n")
    s = load_settings(base | {"YAPBET_DEPOSIT_CODE_KEY_FILE": str(keys)})
    assert [v for v, _ in s.deposit_code_keys] == [1, 2] and "22" * 32 not in repr(s)
    assert keys in s.secret_files()
    for bad in ("v1:" + "11" * 31, "v0:" + "11" * 32, "v1:" + "11" * 32 + "\nv1:" + "22" * 32, "1:" + "11" * 32):
        with pytest.raises(ConfigError, match="DEPOSIT_CODE_KEY_FILE"):
            load_settings(base | {"YAPBET_DEPOSIT_CODE_KEY_FILE": str(_keyfile(tmp_path, bad, "bad.keys"))})
    assert load_settings(base | {"YAPBET_TRUSTED_PROXIES": "10.0.0.1, fd00::/64"}).trusted_proxies == (
        ipaddress.ip_network("10.0.0.1/32"),
        ipaddress.ip_network("fd00::/64"),
    )
    with pytest.raises(ConfigError, match="TRUSTED_PROXIES"):
        load_settings(base | {"YAPBET_TRUSTED_PROXIES": "10.0.0.1/8"})  # host bits set: a typo, refused
    s = load_settings(base | {"YAPBET_RATE_LIMITS": "join.user_day=3/3600, link.ip_hour=60/3600"})
    rl = limits.from_settings(s)
    assert rl.rule("join.user_day") == limits.Rule(3, timedelta(hours=1))
    assert rl.limit("link.ip_hour", "link:ip:x") == limits.Limit("link:ip:x", timedelta(hours=1), 60)
    assert rl.rule("join.community_day") == limits.CATALOG["join.community_day"]
    with pytest.raises(ConfigError, match="unknown limit"):
        limits.from_settings(load_settings(base | {"YAPBET_RATE_LIMITS": "nope.limit=1/60"}))
    for bad in ("join.user_day=3", "join.user_day=3/0", "join.user_day=1/60,join.user_day=2/60"):
        with pytest.raises(ConfigError, match="RATE_LIMITS"):
            load_settings(base | {"YAPBET_RATE_LIMITS": bad})
    assert load_settings(base | {"YAPBET_WITHDRAWAL_REVIEW_YAP": "250"}).withdrawal_review_yip == 250_000_000
    assert load_settings(base).withdrawal_review_yip == 100_000_000  # D51
    assert load_settings(base).webauthn_rp_id == "yapbet.test"
    assert load_settings(base | {"YAPBET_APP_ORIGIN": "https://app.example:8443"}).webauthn_rp_id == "app.example"


def test_production_requires_the_m15_secrets_and_settings() -> None:
    with pytest.raises(ConfigError) as err:
        require_app_secrets(load_settings({}))
    for name in ("YAPBET_DEPOSIT_CODE_KEY_FILE", "YAPBET_TERMS_VERSION", "YAPBET_MIN_AGE"):
        assert name in str(err.value)


# --- the shared rate-limit primitive --------------------------------------------------------------------------------


def test_rate_limit_primitive_moved_to_platform_with_a_compatible_re_export() -> None:
    assert identity_limits.consume is limits.consume and identity_limits.Limit is limits.Limit
    assert refusals.RateLimited is limits.RateLimited
    assert limits.RateLimited(5).code == "RATE_LIMITED" and limits.RateLimited(0).retry_after == 1
    # every catalog name is namespaced and every window is whole seconds
    assert all("." in name and rule.window.total_seconds() >= 60 for name, rule in limits.CATALOG.items())


@pytest.mark.db
def test_rate_limits_are_exact_and_a_refusal_applies_nothing(db: TestDatabase, app_pool: ConnectionPool) -> None:
    lim = limits.DEFAULTS.limit("deposit_code_rotate.user_day", f"rotate:user:{uuid4()}")
    for _ in range(3):
        with transaction(app_pool, strict_lock_order=True) as tx:
            limits.consume(tx, [lim])
    with pytest.raises(limits.RateLimited) as err, transaction(app_pool, strict_lock_order=True) as tx:
        limits.consume(tx, [lim])
    assert 1 <= err.value.retry_after <= 86_401
    with app_pool.connection() as conn:
        assert conn.execute("SELECT count FROM rate_counter WHERE key = %s", (lim.key,)).fetchone() == (3,)


# --- sealed deposit codes (SEC-DC2, DEC-3) ---------------------------------------------------------------------------


def _sealer(*versions: int) -> sealing.DepositCodeSealer:
    return sealing.DepositCodeSealer(tuple((v, bytes([v]) * 32) for v in versions))


def test_sealing_round_trip_binds_the_code_id_and_detects_tampering() -> None:
    s = _sealer(1)
    code, cid = codes.generate_code(), uuid7()
    sealed = s.seal(cid, code)
    assert sealed.key_version == 1 and len(sealed.code_hmac) == 32 and 28 <= len(sealed.code_ciphertext) <= 64
    assert code.encode() not in sealed.code_ciphertext and s.unseal(cid, sealed.code_ciphertext, 1) == code
    assert s.seal(cid, code).code_ciphertext != sealed.code_ciphertext  # random nonce
    assert s.seal(cid, code).code_hmac == sealed.code_hmac  # deterministic lookup
    with pytest.raises(Exception, match="failed authentication") as err:
        s.unseal(uuid7(), sealed.code_ciphertext, 1)  # another row's id (associated data)
    assert code not in str(err.value)
    tampered = sealed.code_ciphertext[:-1] + bytes([sealed.code_ciphertext[-1] ^ 1])
    with pytest.raises(Exception, match="failed authentication"):
        s.unseal(cid, tampered, 1)
    with pytest.raises(Exception, match="not configured"):
        sealing.DepositCodeSealer(())
    assert "keys" not in repr(s) or "\\x01" not in repr(s)


def test_lookup_tries_every_key_version_current_first() -> None:
    old, new = _sealer(1), _sealer(1, 2)
    code, cid = codes.generate_code(), uuid7()
    before = old.seal(cid, code)
    assert new.current_version == 2 and new.seal(cid, code).key_version == 2
    assert new.lookup_hmacs(code) == [new.lookup_hmac(code, 2), before.code_hmac]
    assert new.unseal(cid, before.code_ciphertext, 1) == code


@pytest.mark.db
def test_existing_plaintext_codes_migrate_to_sealed_storage_without_leaking(
    db: TestDatabase, app_pool: ConnectionPool, caplog: pytest.LogCaptureFixture
) -> None:
    """The 0008 migration path on test data: rows written before 0008 (plaintext) are sealed, the plaintext is
    cleared, the run is idempotent, every code is still found through its HMAC and decrypts for its owner, and no
    code reaches a log line or the stored row in clear."""
    s = sealing.from_settings(load_settings(db.env()))
    assert s is not None
    with db.app() as app:
        users = [f.create_user(app) for _ in range(3)]
    plain: dict[Any, str] = {}
    for u in users:
        with transaction(app_pool, strict_lock_order=True) as tx:
            # a pre-switch (revision 0007) row: the code paths write sealed rows only since M1.5, so the legacy
            # plaintext row is inserted directly
            cid, code = uuid7(), codes.generate_code()
            tx.execute("INSERT INTO deposit_code (id, user_id, code) VALUES (%s, %s, %s)", (cid, u, code))
            plain[cid] = code
    caplog.set_level(logging.DEBUG)
    with transaction(app_pool, strict_lock_order=True) as tx:
        assert sealing.seal_plaintext_codes(tx, s, limit=2) == 2
    with transaction(app_pool, strict_lock_order=True) as tx:
        assert sealing.seal_plaintext_codes(tx, s) == 1
        assert sealing.seal_plaintext_codes(tx, s) == 0
    with app_pool.connection() as conn:
        rows = conn.execute("SELECT id, code, code_hmac, code_ciphertext, key_version FROM deposit_code").fetchall()
    assert len(rows) == 3
    for cid, code, mac, ct, version in rows:
        assert code is None and version == 1
        assert bytes(mac) == s.lookup_hmac(plain[cid], 1) and s.unseal(cid, bytes(ct), version) == plain[cid]
        assert plain[cid].encode() not in bytes(ct)
    logged = "\n".join(r.getMessage() + str(r.__dict__) for r in caplog.records)
    assert not any(code in logged for code in plain.values())
    with app_pool.connection() as conn, pytest.raises(Exception, match="sealed deposit code is immutable"):
        conn.execute("UPDATE deposit_code SET key_version = 2")


# --- account receipts (canonical formats §5.11) ----------------------------------------------------------------------


@pytest.fixture
def receipts_world(db: TestDatabase, app_pool: ConnectionPool) -> Iterator[dict[str, Any]]:
    settings = load_settings(db.env())
    with db.owner() as owner:
        f.setup_chain(owner)
        activated = owner.execute(
            "SELECT activated_at FROM yapbet.signing_key WHERE key_id = %s", (db.cluster.log_signer().key_id,)
        ).fetchone()
    with db.app() as app:
        alice, bob = f.create_user(app), f.create_user(app)
    signer = db.cluster.log_signer()
    yield {
        "settings": settings,
        "signer": signer,
        "alice": alice,
        "bob": bob,
        "timeline": KeyTimeline(signer.key_id, signer.public_key.hex(), format_timestamp(activated[0])),
    }


def _issue(  # noqa: PLR0917 - test helper mirroring the primitive
    app_pool: ConnectionPool, w: dict[str, Any], user: Any, kind: str, source: Any, fields: dict[str, Any]
) -> Any:
    with transaction(app_pool, strict_lock_order=True) as tx:
        return account_receipts.issue(
            tx, w["signer"], k_member=w["settings"].member_id_key, operator_id=w["settings"].operator_id,
            user_id=user, receipt_type=kind, source_id=source, fields=fields,
        )  # fmt: skip


@pytest.mark.db
def test_account_receipts_verify_with_the_canonical_library_and_are_issued_once(
    db: TestDatabase, app_pool: ConnectionPool, receipts_world: dict[str, Any]
) -> None:
    w = receipts_world
    s: Settings = w["settings"]
    account = derive_account(s.member_id_key or b"", str(w["alice"]))
    deposit_id, grant_id, wd_id = uuid7(), uuid7(), uuid7()
    tx_id = "ab" * 32
    stamp = "2026-12-02T10:00:00.000000Z"
    deposit = {"deposit_id": str(deposit_id), "tx_id": tx_id, "height": "42", "block_time": stamp,
               "sender": f.tyap_address(), "reserve_address": f.tyap_address(), "amount": "25000000",
               "attribution": "DEPOSIT_CODE"}  # fmt: skip
    first = _issue(app_pool, w, w["alice"], "DEPOSIT", deposit_id, deposit)
    again = _issue(app_pool, w, w["alice"], "DEPOSIT", deposit_id, deposit)
    assert first.created and not again.created and again.receipt_id == first.receipt_id
    assert again.envelope == first.envelope
    grant = _issue(app_pool, w, w["alice"], "GRANT", grant_id, {"grant_id": str(grant_id), "kind": "WELCOME",
                                                                "amount": "100000000"})  # fmt: skip
    to = f.tyap_address()
    requested = {"withdrawal_id": str(wd_id), "stage": "REQUESTED", "to_address": to, "from_address": None,
                 "gross": "10001000", "net": "10000000", "fee": "1000", "returned": "0", "tx_id": None,
                 "height": None, "block_time": None, "requested_at": stamp}  # fmt: skip
    final = requested | {"stage": "FINAL", "from_address": f.tyap_address(), "tx_id": "cd" * 32, "height": "50",
                         "block_time": stamp}  # fmt: skip
    req = _issue(app_pool, w, w["alice"], "WITHDRAWAL", wd_id, requested)
    fin = _issue(app_pool, w, w["alice"], "WITHDRAWAL", wd_id, final)
    assert req.receipt_id != fin.receipt_id
    for kind, receipt in (("DEPOSIT", first), ("GRANT", grant), ("WITHDRAWAL", req), ("WITHDRAWAL", fin)):
        result = verify_account_receipt(account_receipts.SCHEMAS[kind], receipt.envelope, w["timeline"],
                                        operator_id=s.operator_id, chain_id=f.CHAIN_ID, account=account)  # fmt: skip
        assert result.record["receipt_id"] == str(receipt.receipt_id)
        # the record names the account, never the user id, e-mail or the other member
        assert str(w["alice"]) not in str(receipt.envelope)
    with pytest.raises(VerificationError):  # another member's account does not verify
        verify_account_receipt(account_receipts.SCHEMAS["DEPOSIT"], first.envelope, w["timeline"],
                               operator_id=s.operator_id, chain_id=f.CHAIN_ID,
                               account=derive_account(s.member_id_key or b"", str(w["bob"])))  # fmt: skip
    # owner-only reads, newest first, keyset paging
    with app_pool.connection() as conn:
        assert account_receipts.get(conn, user_id=w["bob"], receipt_id=first.receipt_id) is None
        assert account_receipts.get(conn, user_id=w["alice"], receipt_id=first.receipt_id) is not None
        page = account_receipts.list_for_user(conn, user_id=w["alice"], limit=3)
        rest = account_receipts.list_for_user(conn, user_id=w["alice"], limit=3,
                                              before=(page[-1].created_at, page[-1].receipt_id))  # fmt: skip
        assert len(page) == 3 and len(rest) == 1
        assert {r.receipt_id for r in page + rest} == {first.receipt_id, grant.receipt_id, req.receipt_id,
                                                       fin.receipt_id}  # fmt: skip
        assert account_receipts.list_for_user(conn, user_id=w["bob"], limit=10) == []
        assert conn.execute("SELECT count(*) FROM account_receipt").fetchone() == (4,)


@pytest.mark.db
def test_account_receipt_refusals(db: TestDatabase, app_pool: ConnectionPool, receipts_world: dict[str, Any]) -> None:
    w = receipts_world
    gid = uuid7()
    with pytest.raises(VerificationError):  # identity violated (canonical validation): nothing stored
        _issue(app_pool, w, w["alice"], "GRANT", gid, {"grant_id": str(gid), "kind": "WELCOME", "amount": "0"})
    with pytest.raises(Exception, match="common fields"):
        _issue(app_pool, w, w["alice"], "GRANT", gid, {"grant_id": str(gid), "kind": "WELCOME", "amount": "1",
                                                       "account": "x"})  # fmt: skip
    with pytest.raises(Exception, match="stage"):
        _issue(app_pool, w, w["alice"], "WITHDRAWAL", gid, {"withdrawal_id": str(gid)})
    with pytest.raises(Exception, match="unknown account receipt type"):
        _issue(app_pool, w, w["alice"], "PREDICTION", gid, {})
    with app_pool.connection() as conn:
        assert conn.execute("SELECT count(*) FROM account_receipt").fetchone() == (0,)


@pytest.mark.db
def test_concurrent_issues_store_one_receipt(
    db: TestDatabase, app_pool: ConnectionPool, receipts_world: dict[str, Any]
) -> None:
    w = receipts_world
    gid = uuid7()
    fields = {"grant_id": str(gid), "kind": "WELCOME", "amount": "100000000"}
    barrier, out = threading.Barrier(4), []

    def run() -> None:
        barrier.wait()
        out.append(_issue(app_pool, w, w["alice"], "GRANT", gid, fields))

    threads = [threading.Thread(target=run) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len({r.receipt_id for r in out}) == 1 and sum(r.created for r in out) == 1
    with app_pool.connection() as conn:
        assert conn.execute("SELECT count(*) FROM account_receipt").fetchone() == (1,)


def test_grant_email_hash_is_keyed_and_case_insensitive() -> None:
    k = bytes(range(32))
    assert ids.grant_email_hash(k, "Ada@Example.org") == ids.grant_email_hash(k, "ada@example.org")
    assert ids.grant_email_hash(k, "ada@example.org") != ids.grant_email_hash(bytes(32), "ada@example.org")
    assert len(ids.grant_email_hash(k, "a@b.c")) == 32


# --- the software WebAuthn authenticator against py_webauthn 3.0.1 ---------------------------------------------------

RP, OR = "yapbet.test", "https://yapbet.test"


def _registered(uv: bool = True) -> tuple[SoftwareAuthenticator, Any]:
    a = SoftwareAuthenticator(rp_id=RP, origin=OR, user_verification=uv)
    challenge = b"c" * 32
    reg = verify_registration_response(credential=a.register(challenge=challenge, user_handle=b"u" * 64),
                                       expected_challenge=challenge, expected_rp_id=RP, expected_origin=OR,
                                       require_user_verification=True)  # fmt: skip
    return a, reg


def test_software_authenticator_registers_and_asserts_with_py_webauthn() -> None:
    a, reg = _registered()
    assert reg.credential_id == a.credentials[0].credential_id and reg.fmt == "none"
    challenge = b"a" * 32
    ok = verify_authentication_response(credential=a.assert_(challenge=challenge), expected_challenge=challenge,
                                        expected_rp_id=RP, expected_origin=OR,
                                        credential_public_key=reg.credential_public_key, credential_current_sign_count=0,
                                        require_user_verification=True)  # fmt: skip
    assert ok.new_sign_count == 1 and ok.user_verified


@pytest.mark.parametrize("case", ["origin", "rp_id", "uv", "challenge", "signature"])
def test_software_authenticator_produces_the_negative_cases(case: str) -> None:
    """T-SEC-46 building blocks: wrong origin, wrong RP ID, UV missing where required, a replayed or other challenge
    and a forged signature are each refused by py_webauthn."""
    a = SoftwareAuthenticator(rp_id=RP, origin=OR)
    good = b"g" * 32
    reg_kwargs: dict[str, Any] = {"origin": "https://evil.test"} if case == "origin" else {}
    reg_kwargs |= {"rp_id": "evil.test"} if case == "rp_id" else {}
    reg_kwargs |= {"uv": False} if case == "uv" else {}
    if case in {"origin", "rp_id", "uv"}:
        with pytest.raises(InvalidRegistrationResponse):
            verify_registration_response(credential=a.register(challenge=good, user_handle=b"u" * 64, **reg_kwargs),
                                         expected_challenge=good, expected_rp_id=RP, expected_origin=OR,
                                         require_user_verification=True)  # fmt: skip
        return
    _, reg = _registered()
    a, reg = _registered()
    assertion = a.assert_(challenge=b"old" * 11, forge_signature=case == "signature")
    expected = b"old" * 11 if case == "signature" else good
    with pytest.raises(InvalidAuthenticationResponse):
        verify_authentication_response(credential=assertion, expected_challenge=expected, expected_rp_id=RP,
                                       expected_origin=OR, credential_public_key=reg.credential_public_key,
                                       credential_current_sign_count=0, require_user_verification=True)  # fmt: skip


def test_sign_count_regression_is_visible_to_the_caller() -> None:
    """SEC-PK5: py_webauthn refuses a non-increasing non-zero count; stream A logs the event (T-SEC-46)."""
    a, reg = _registered()
    c = b"s" * 32
    with pytest.raises(InvalidAuthenticationResponse, match="sign count"):
        verify_authentication_response(credential=a.assert_(challenge=c, sign_count=3), expected_challenge=c,
                                       expected_rp_id=RP, expected_origin=OR,
                                       credential_public_key=reg.credential_public_key, credential_current_sign_count=5)  # fmt: skip


# --- isolation of test-only facilities ------------------------------------------------------------------------------


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    out: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            out.add(node.module)
    return out


def test_test_only_facilities_never_reach_the_application_package() -> None:
    """The software authenticator, the test clock SQL, mail readers and factories live under ``tests/`` and are never
    imported by ``yapbet``; ``cbor2`` (the authenticator's encoder) is not used by the application directly; the
    wheel packages ``src/yapbet`` only."""
    offenders = [
        (p.relative_to(SRC).as_posix(), m)
        for p in SRC.rglob("*.py")
        for m in _imports(p)
        if m.split(".")[0] in {"tests", "cbor2"} or "SoftwareAuthenticator" in m
    ]
    assert offenders == []
    pyproject = (SRC.parents[1] / "pyproject.toml").read_text(encoding="utf-8")
    assert 'packages = ["src/yapbet"]' in pyproject
    assert not (SRC / "testing" / "webauthn.py").exists()
