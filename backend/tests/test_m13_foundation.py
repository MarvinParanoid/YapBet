"""M1.3 shared foundation (docs/spec/m1.3-integration-contracts.md): sessions and the principal, the API's auth/CSRF/
Origin dependencies, the idempotent-write helper, the router registry against the OpenAPI subset, the application
log-signing key and the community-log append, the development mail sink and the production secret requirements."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import Depends, Request
from fastapi.testclient import TestClient
from psycopg_pool import ConnectionPool
from starlette.responses import Response
from yapbet_canonical import KeyTimeline, derive_cmid, key_id, record_hash
from yapbet_canonical.verify.log import verify_log

from tests.support.auth import login, new_session
from tests.support.factories import create_staff, create_user
from tests.support.testdb import TestDatabase
from yapbet.api import auth
from yapbet.api.app import create_app
from yapbet.api.common import idempotent, read_json, validate
from yapbet.config import ConfigError, Settings, load_settings, require_app_secrets
from yapbet.db.tx import transaction
from yapbet.evidence import ids, log
from yapbet.evidence.log_signing import (
    LogSigner,
    format_key_file,
    generate_key_file,
    load_signer,
    register_public_key,
)
from yapbet.identity import sessions
from yapbet.identity.sessions import AuthMethod, Principal
from yapbet.notifications.sinks import make_sink
from yapbet.platform.errors import ProblemError

REPO = Path(__file__).resolve().parents[2]
OPENAPI = REPO / "docs" / "spec" / "openapi" / "yapbet-api.yaml"

# The M1.3 operation subset (contracts §3): operationId -> owning stream. Every mounted /api/v1 route must be one of
# these operations, at the path and method the OpenAPI document gives it.
M13_OPERATIONS: dict[str, str] = {
    # E: auth, users
    "requestEmailLogin": "E",
    "verifyLoginCode": "E",
    "completeSignup": "E",
    "getSession": "E",
    "logout": "E",
    "requestStepUpCode": "E",
    "verifyStepUpCode": "E",
    "getMe": "E",
    # E: communities, invitations, members
    "createCommunity": "E",
    "listMyCommunities": "E",
    "getCommunity": "E",
    "createInvitation": "E",
    "getInvitationPreview": "E",
    "acceptInvitation": "E",
    "listMembers": "E",
    # E: wallet (tag "wallet"), staff wallet
    "getYapBalance": "E",
    "listYapHistory": "E",
    "getDepositInstructions": "E",
    "claimWelcomeGrant": "E",
    "listWithdrawalAddresses": "E",
    "addWithdrawalAddress": "E",
    "quoteWithdrawal": "E",
    "createWithdrawal": "E",
    "listWithdrawals": "E",
    "getWithdrawal": "E",
    "staffListWithdrawalReviews": "E",
    "staffApproveWithdrawal": "E",
    "staffGetReconciliation": "E",
    # F: markets, predictions, resolution, disputes, settlement
    "createMarket": "F",
    "listMarkets": "F",
    "getMarket": "F",
    "placePrediction": "F",
    "listMarketPredictions": "F",
    "proposeResolution": "F",
    "openDispute": "F",
    "getDispute": "F",
    "decideDispute": "F",
    "getMarketSettlement": "F",
    # F: challenges
    "createChallenge": "F",
    "getChallenge": "F",
    "quoteChallengeAcceptance": "F",
    "acceptChallenge": "F",
    "proposeChallengeOutcome": "F",
    "confirmChallengeOutcome": "F",
    "getChallengeSettlement": "F",
    # F: verification, receipts
    "listLogEntries": "F",
    "getLatestSignedHead": "F",
    "getVerificationKeys": "F",
    "getReceipt": "F",
}


_PATH = re.compile(r"^  (/\S*):\s*$")
_METHOD = re.compile(r"^    (get|post|put|patch|delete):\s*$")
_OPERATION = re.compile(r"^      operationId:\s*(\w+)\s*$")


def _openapi_operations() -> dict[str, tuple[str, str]]:
    """operationId -> (method, /api/v1 path), read from the ``paths`` section (no YAML dependency in the backend)."""
    out: dict[str, tuple[str, str]] = {}
    path = method = None
    in_paths = False
    for line in OPENAPI.read_text(encoding="utf-8").splitlines():
        if not line.startswith(" ") and line.strip():
            in_paths = line.startswith("paths:")
            continue
        if not in_paths:
            continue
        if m := _PATH.match(line):
            path, method = m[1], None
        elif m := _METHOD.match(line):
            method = m[1].upper()
        elif (m := _OPERATION.match(line)) and path and method:
            out[m[1]] = (method, "/api/v1" + path)
    return out


# --- the operation subset and the router registry ----------------------------------------------------------------


def test_every_m13_operation_exists_in_the_openapi_document() -> None:
    ops = _openapi_operations()
    # 165 of M0.5.1 + cancelEmailChange (M1.5 integration, SEC-R3) + get/setMyInfluenceDeclaration (M1.6, D76)
    # + getCommunityClosure and declineChallengeArbitration (M1.8, D117, D118)
    assert (
        len(ops) == 175
    )  # 170 + getCapabilities, staffGetEconomy, staffIssueInternalCurrency (Standalone alpha) + reviseMarketDraft, listMarketDraftRevisions (M1.9)
    assert sorted(set(M13_OPERATIONS) - set(ops)) == []


# The router registry and the mounted-route guard are generalised to the M1.5 operation list:
# tests/test_m15_foundation.py::test_every_mounted_route_is_an_operation_of_its_router_owner.


# --- sessions ------------------------------------------------------------------------------------------------------


@pytest.fixture
def settings(db: TestDatabase) -> Settings:
    return load_settings(db.env())


def _create(app_pool: ConnectionPool, settings: Settings, user: UUID) -> sessions.NewSession:
    with transaction(app_pool, strict_lock_order=True) as tx:
        return sessions.create_session(tx, settings.session_key, user_id=user, auth_method=AuthMethod.EMAIL_CODE)


def _resolve(app_pool: ConnectionPool, settings: Settings, token: str | None) -> Principal | None:
    with app_pool.connection() as conn:
        return sessions.resolve(conn, settings.session_key, token)


@pytest.mark.db
def test_session_round_trip_hashes_only_and_csrf(
    db: TestDatabase, app_pool: ConnectionPool, settings: Settings
) -> None:
    with db.app() as conn:
        user = create_user(conn)
    new = _create(app_pool, settings, user)
    principal = _resolve(app_pool, settings, new.token)
    assert principal is not None and principal.user_id == user and not principal.is_staff
    assert new.max_age_seconds == 60 * 86400
    with db.app() as conn:
        row = conn.execute("SELECT token_hash, csrf_token_hash FROM yapbet.user_session").fetchone()
    assert row is not None and new.token.encode() not in bytes(row[0]) and len(bytes(row[1])) == 32
    assert sessions.csrf_matches(settings.session_key, principal, new.csrf_token)
    assert not sessions.csrf_matches(settings.session_key, principal, new.token)
    assert not sessions.csrf_matches(settings.session_key, principal, None)
    assert _resolve(app_pool, settings, new.token[:-2] + "AA") is None
    assert _resolve(app_pool, settings, "not-a-token") is None
    other_key = load_settings(db.env(YAPBET_SESSION_KEY_FILE=""))  # a different k_session: nothing resolves
    assert _resolve(app_pool, other_key, new.token) is None


@pytest.mark.db
def test_session_expiry_revocation_and_account_status(
    db: TestDatabase, app_pool: ConnectionPool, settings: Settings
) -> None:
    with db.app() as conn:
        user, suspended = create_user(conn), create_user(conn)
    first, second = _create(app_pool, settings, user), _create(app_pool, settings, suspended)
    with db.app() as conn:
        conn.execute("UPDATE yapbet.app_user SET status = 'SUSPENDED' WHERE id = %s", (suspended,))
    assert _resolve(app_pool, settings, second.token) is None
    db.set_clock_offset(13 * 86400)  # within the 14-day idle window: resolving extends it (touch)
    assert _resolve(app_pool, settings, first.token) is not None
    db.set_clock_offset(26 * 86400)
    assert _resolve(app_pool, settings, first.token) is not None
    db.set_clock_offset(61 * 86400)  # beyond the 60-day absolute lifetime
    assert _resolve(app_pool, settings, first.token) is None
    db.set_clock_offset(0)
    principal = _resolve(app_pool, settings, first.token)
    assert principal is not None
    with app_pool.connection() as conn:
        assert sessions.revoke(conn, principal.session_id, "LOGOUT")
        assert not sessions.revoke(conn, principal.session_id, "LOGOUT")
    assert _resolve(app_pool, settings, first.token) is None


@pytest.mark.db
def test_staff_sessions_are_short_and_recent_auth_windows(
    db: TestDatabase, app_pool: ConnectionPool, settings: Settings
) -> None:
    with db.app() as conn:
        staff, member = create_staff(conn, role="OPERATOR"), create_user(conn)
    s_new, m_new = _create(app_pool, settings, staff), _create(app_pool, settings, member)
    s, m = _resolve(app_pool, settings, s_new.token), _resolve(app_pool, settings, m_new.token)
    assert s is not None and s.staff_role == "OPERATOR" and s_new.max_age_seconds == 12 * 3600
    assert m is not None
    with db.app() as conn:
        now = conn.execute("SELECT yb_now() + interval '6 minutes'").fetchone()[0]  # type: ignore[index]
    assert m.recently_authenticated(now) and not s.recently_authenticated(now)
    db.set_clock_offset(31 * 60)  # staff idle timeout is 30 minutes
    assert _resolve(app_pool, settings, s_new.token) is None
    assert _resolve(app_pool, settings, m_new.token) is not None


@pytest.mark.db
def test_at_most_twenty_live_sessions(db: TestDatabase, app_pool: ConnectionPool, settings: Settings) -> None:
    with db.app() as conn:
        user = create_user(conn)
    tokens = [_create(app_pool, settings, user).token for _ in range(21)]
    assert _resolve(app_pool, settings, tokens[0]) is None
    assert all(_resolve(app_pool, settings, t) is not None for t in tokens[1:])


# --- API dependencies, precedence and the idempotent helper --------------------------------------------------------


@pytest.fixture
def client(db: TestDatabase, app_pool: ConnectionPool, settings: Settings) -> Iterator[TestClient]:
    app = create_app(settings, pool=app_pool)

    @app.get("/api/v1/_t/member")
    async def member_read(principal: Principal = Depends(auth.member_reader)) -> Response:  # noqa: B008
        return Response(str(principal.user_id))

    @app.post("/api/v1/_t/member")
    async def member_write(request: Request, principal: Principal = Depends(auth.member_writer)) -> Response:  # noqa: B008
        from pydantic import BaseModel, ConfigDict  # noqa: PLC0415

        class In(BaseModel):
            model_config = ConfigDict(extra="forbid", strict=True)
            label: str

        raw = await read_json(request)
        body = validate(In, raw)

        def handler(tx: Any) -> tuple[int, Any]:
            auth.require_step_up(principal, tx.now())
            return 201, {"label": body.label, "n": str(uuid4())}

        return await idempotent(request, principal, handler, body=raw)

    @app.get("/api/v1/_t/staff")
    async def staff_read(principal: Principal = Depends(auth.staff_reader("OPERATOR"))) -> Response:  # noqa: B008
        return Response(principal.staff_role or "")

    @app.post("/api/v1/_t/public")
    async def public(_: None = Depends(auth.public_writer)) -> Response:
        return Response("ok")

    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


def _code(resp: Any) -> str:
    return str(resp.json().get("code"))


@pytest.mark.db
def test_unauthenticated_and_staff_separation(client: TestClient, db: TestDatabase, app_pool: ConnectionPool) -> None:
    assert client.get("/api/v1/_t/member").status_code == 401
    assert _code(client.get("/api/v1/_t/member")) == "NOT_AUTHENTICATED"
    assert client.get("/api/v1/_t/staff").status_code == 404  # no session: the staff route does not exist
    with db.app() as conn:
        member, staff, moderator = create_user(conn), create_staff(conn), create_staff(conn, role="MODERATOR")
    login(client, app_pool, member)
    assert client.get("/api/v1/_t/member").text == str(member)
    unknown = client.get("/api/v1/no-such-route")
    hidden = client.get("/api/v1/_t/staff")
    assert hidden.status_code == unknown.status_code == 404
    assert {k: v for k, v in hidden.json().items() if k not in {"request_id", "instance", "server_time"}} == {
        k: v for k, v in unknown.json().items() if k not in {"request_id", "instance", "server_time"}
    }
    login(client, app_pool, staff)
    assert client.get("/api/v1/_t/staff").text == "OPERATOR"
    assert client.get("/api/v1/_t/member").status_code == 404  # staff are never members (SEC-ST2)
    login(client, app_pool, moderator)
    assert client.get("/api/v1/_t/staff").status_code == 404  # wrong staff role


@pytest.mark.db
def test_csrf_origin_validation_and_idempotency(client: TestClient, db: TestDatabase, app_pool: ConnectionPool) -> None:
    with db.app() as conn:
        member = create_user(conn)
    assert client.post("/api/v1/_t/member", json={"label": "x"}).status_code == 401
    session = login(client, app_pool, member)
    key = uuid4()
    no_csrf = client.post("/api/v1/_t/member", json={"label": "x"}, headers={"Origin": session.origin})
    assert (no_csrf.status_code, _code(no_csrf)) == (403, "CSRF_FAILED")
    bad_origin = client.post(
        "/api/v1/_t/member", json={"label": "x"}, headers=session.write_headers(key=key, Origin="https://evil.test")
    )
    assert (bad_origin.status_code, _code(bad_origin)) == (403, "CSRF_FAILED")
    # CSRF precedes validation (api.md §3.2): a bad body without the token is still CSRF_FAILED
    assert _code(client.post("/api/v1/_t/member", json={"zzz": 1})) == "CSRF_FAILED"
    invalid = client.post("/api/v1/_t/member", json={"label": 1}, headers=session.write_headers(key=key))
    assert (invalid.status_code, _code(invalid)) == (400, "VALIDATION_FAILED")
    assert invalid.json()["errors"][0]["pointer"] == "/label"
    no_key = client.post("/api/v1/_t/member", json={"label": "x"}, headers=session.write_headers())
    assert _code(no_key) == "IDEMPOTENCY_KEY_REQUIRED"
    first = client.post("/api/v1/_t/member", json={"label": "x"}, headers=session.write_headers(key=key))
    again = client.post("/api/v1/_t/member", json={"label": "x"}, headers=session.write_headers(key=key))
    assert first.status_code == again.status_code == 201
    assert first.content == again.content and again.headers["Idempotent-Replayed"] == "true"
    reused = client.post("/api/v1/_t/member", json={"label": "y"}, headers=session.write_headers(key=key))
    assert _code(reused) == "IDEMPOTENCY_KEY_REUSED"
    db.set_clock_offset(11 * 60)  # authentication older than 10 minutes
    stale = client.post("/api/v1/_t/member", json={"label": "z"}, headers=session.write_headers(key=uuid4()))
    assert (stale.status_code, _code(stale)) == (403, "STEP_UP_REQUIRED")
    with db.app() as conn:
        assert conn.execute("SELECT count(*) FROM yapbet.idempotency_record").fetchone() == (1,)


@pytest.mark.db
def test_public_writes_need_the_app_origin(client: TestClient) -> None:
    assert client.post("/api/v1/_t/public", headers={"Origin": "https://yapbet.test"}).status_code == 200
    assert client.post("/api/v1/_t/public", headers={"Sec-Fetch-Site": "same-origin"}).status_code == 200
    assert client.post("/api/v1/_t/public", headers={"Origin": "https://evil.test"}).status_code == 403
    assert client.post("/api/v1/_t/public").status_code == 403


@pytest.mark.db
def test_test_double_sessions_are_real_sessions(db: TestDatabase, app_pool: ConnectionPool, settings: Settings) -> None:
    with db.app() as conn:
        user = create_user(conn)
    session = new_session(app_pool, settings, user)
    assert _resolve(app_pool, settings, session.session.token) is not None
    assert session.write_headers(key="k")["Origin"] == settings.app_origin


@pytest.mark.db
def test_staff_step_up_fails_closed_in_production(
    db: TestDatabase, app_pool: ConnectionPool, settings: Settings
) -> None:
    with db.app() as conn:
        staff, member = create_staff(conn), create_user(conn)
    s = _resolve(app_pool, settings, _create(app_pool, settings, staff).token)
    m = _resolve(app_pool, settings, _create(app_pool, settings, member).token)
    assert s is not None and m is not None
    with db.app() as conn:
        now = conn.execute("SELECT yb_now()").fetchone()[0]  # type: ignore[index]
    auth.require_staff_step_up(s, now, production=False)
    for principal, production in ((s, True), (m, False)):
        with pytest.raises(ProblemError) as err:
            auth.require_staff_step_up(principal, now, production=production)
        assert err.value.code == "STEP_UP_REQUIRED"


# --- application log-signing key ----------------------------------------------------------------------------------


def test_log_signer_file_format_and_refusals(tmp_path: Path) -> None:
    path = tmp_path / "log.key"
    signer = generate_key_file(path)
    assert path.stat().st_mode & 0o777 == 0o600
    assert load_signer(path, strict=True).key_id == signer.key_id == key_id(signer.public_key)
    with pytest.raises(FileExistsError):
        generate_key_file(path)
    env = signer.envelope({"schema": "yapbet.head/1", "community_id": str(uuid4()), "index": "0",
                           "entry_hash": "00" * 32, "signed_at": "2026-12-02T10:00:00.000000Z"})  # fmt: skip
    assert signer.verify(env) and not signer.verify({**env, "signature": "00" * 64})
    keystore = tmp_path / "keystore.json"  # a YapChain keystore (JSON) is never a log-signing key
    keystore.write_text(json.dumps({"version": 1, "kdf": "argon2id", "cipher": "xchacha20poly1305"}))
    keystore.chmod(0o600)
    with pytest.raises(ConfigError, match="not a YapBet log-signing key file"):
        load_signer(keystore, strict=True)
    lax = tmp_path / "lax.key"
    lax.write_text(format_key_file(bytes(32)))
    lax.chmod(0o644)
    with pytest.raises(ConfigError, match="group or others"):
        load_signer(lax, strict=True)
    assert load_signer(lax, strict=False).public_key == LogSigner.from_seed(bytes(32)).public_key


# --- community log append ------------------------------------------------------------------------------------------


@pytest.mark.db
def test_log_append_chains_signs_and_is_idempotent(db: TestDatabase, app_pool: ConnectionPool) -> None:
    signer = db.cluster.log_signer()
    k_member = db.cluster.member_id_key_file.read_text().strip()
    with db.app() as conn:
        owner = create_user(conn, with_account=False)
        community = uuid4()
        conn.execute(
            "INSERT INTO yapbet.community (id, name, language, created_by_user_id) VALUES (%s, 'c', 'en', %s)",
            (community, owner),
        )
    member = ids.cmid(bytes.fromhex(k_member), community, owner)
    assert member == derive_cmid(bytes.fromhex(k_member), str(community), str(owner))
    sources = [uuid4(), uuid4()]
    with transaction(app_pool, strict_lock_order=True) as tx:
        first = log.append(tx, signer, community_id=community, entry_type="MEMBER_LEFT", source_id=sources[0],
                           payload={"member": member})  # fmt: skip
    with transaction(app_pool, strict_lock_order=True) as tx:
        second = log.append(tx, signer, community_id=community, entry_type="COMMUNITY_CLOSED", source_id=sources[1],
                            payload={"closed_by": member})  # fmt: skip
        repeat = log.append(tx, signer, community_id=community, entry_type="MEMBER_LEFT", source_id=sources[0],
                            payload={"member": member})  # fmt: skip
    assert (first.index, second.index, first.created, second.created) == (0, 1, True, True)
    assert not repeat.created and repeat.entry_hash == first.entry_hash and repeat.head == first.head
    assert second.position == {"index": "1", "entry_hash": second.entry_hash}
    with app_pool.connection() as conn:
        items = log.items(conn, community)
        latest = log.latest_head(conn, community)
        key = conn.execute("SELECT activated_at FROM yapbet.signing_key WHERE key_id = %s", (signer.key_id,)).fetchone()
    assert latest == second.head and record_hash(second.head["record"]).hex()
    assert key is not None
    timeline = KeyTimeline(signer.key_id, signer.public_key.hex(), log.format_timestamp(key[0]))
    result = verify_log(items, [first.head, second.head], timeline, community_id=str(community),
                        operator_id="yapbet-test")  # fmt: skip
    assert result.verified_to == 1 and result.last_entry_hash == second.entry_hash
    with transaction(app_pool, strict_lock_order=True) as tx, pytest.raises(Exception, match="E_"):
        log.append(tx, signer, community_id=community, entry_type="MEMBER_LEFT", source_id=uuid4(),
                   payload={"member": "Not A Cmid"})  # fmt: skip


@pytest.mark.db
def test_signing_key_registration_is_owner_only_and_idempotent(db: TestDatabase) -> None:
    signer = LogSigner.from_seed(bytes(range(32)))
    with db.owner() as conn:
        conn.execute("SET search_path = yapbet")
        assert register_public_key(conn, signer)
        assert not register_public_key(conn, signer)
    with db.app() as conn, pytest.raises(Exception, match="permission denied"):
        conn.execute("SET search_path = yapbet")
        register_public_key(conn, LogSigner.from_seed(bytes(32)))


@pytest.mark.db
def test_api_loads_the_log_signer_from_settings(db: TestDatabase, app_pool: ConnectionPool) -> None:
    app = create_app(load_settings(db.env()), pool=app_pool)
    assert app.state.log_signer.key_id == db.cluster.log_signer().key_id
    assert create_app(load_settings(db.env(YAPBET_LOG_SIGNING_KEY_FILE="")), pool=app_pool).state.log_signer is None


# --- production refusals: secrets, development mail sink ------------------------------------------------------------


def test_production_requires_the_application_secrets(tmp_path: Path) -> None:
    settings = load_settings({})
    with pytest.raises(ConfigError, match="YAPBET_SESSION_KEY_FILE"):
        require_app_secrets(settings)
    require_app_secrets(load_settings({"YAPBET_ENVIRONMENT": "test"}))  # outside production: optional
    with pytest.raises(ConfigError, match="https"):
        load_settings({"YAPBET_APP_ORIGIN": "http://app.example"})
    hexkey = tmp_path / "k"
    hexkey.write_text("ab" * 32)
    hexkey.chmod(0o644)
    with pytest.raises(ConfigError, match="group or others"):
        load_settings({"YAPBET_SESSION_KEY_FILE": str(hexkey)})
    hexkey.chmod(0o600)
    logkey = tmp_path / "log.key"
    generate_key_file(logkey)
    depositkey = tmp_path / "k_deposit.keys"
    depositkey.write_text("v1:" + "cd" * 32 + "\n")
    depositkey.chmod(0o600)
    relay = tmp_path / "relay"
    relay.write_text("relay-secret")
    relay.chmod(0o600)
    full = load_settings(
        {
            # M1.9 A1: production delivers e-mail through the smtp sink only
            "YAPBET_OUTBOX_SINK": "smtp",
            "YAPBET_AUDIT_HEAD_DIR": str(tmp_path / "heads"),  # M1.9 A3
            "YAPBET_SMTP_HOST": "smtp.example.org",
            "YAPBET_SMTP_FROM": "no-reply@app.example",
            "YAPBET_SMTP_USERNAME_FILE": str(relay),
            "YAPBET_SMTP_PASSWORD_FILE": str(relay),
            "YAPBET_APP_ORIGIN": "https://app.example",
            "YAPBET_OPERATOR_ID": "yapbet-alpha",
            "YAPBET_SESSION_KEY_FILE": str(hexkey),
            "YAPBET_MEMBER_ID_KEY_FILE": str(hexkey),
            "YAPBET_LOG_SIGNING_KEY_FILE": str(logkey),
            # M1.5: k_deposit (SEC-DC2), the terms version (SEC-S1) and an explicit minimum age (D14)
            "YAPBET_DEPOSIT_CODE_KEY_FILE": str(depositkey),
            "YAPBET_DEPLOYMENT_MODE": "YAPCHAIN_BACKED",  # Standalone alpha: the asserted mode is required in production
            "YAPBET_TERMS_VERSION": "2026-12",
            "YAPBET_MIN_AGE": "18",
        }
    )
    require_app_secrets(full)
    assert "ab" * 32 not in repr(full) and "cd" * 32 not in repr(full)
    assert set(full.secret_files()) == {hexkey, logkey, depositkey, relay}


def test_development_mail_sink_is_refused_in_production(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="not allowed in production"):
        load_settings({"YAPBET_OUTBOX_SINK": "file", "YAPBET_OUTBOX_SINK_DIR": str(tmp_path)})
    with pytest.raises(ValueError, match="not available in production"):
        make_sink("file", tmp_path, production=True)
    assert make_sink("file", tmp_path, production=False).name == "file"
    assert make_sink("log", None, production=False).name == "log"
