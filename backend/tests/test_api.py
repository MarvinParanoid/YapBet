"""API surface: envelope, RFC 9457 problems, request ids, validation mapping and idempotency semantics."""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from psycopg_pool import ConnectionPool

from tests.support.testdb import TestDatabase
from yapbet import failpoints
from yapbet.api.app import create_app
from yapbet.config import load_settings
from yapbet.platform.idempotency import purge_expired

pytestmark = pytest.mark.db

EFFECTS = "/api/v1/test/effects"
PROBLEM_MEMBERS = {
    "type",
    "title",
    "status",
    "code",
    "detail",
    "instance",
    "request_id",
    "server_time",
    "params",
}
TIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}Z$")


@pytest.fixture
def client(db: TestDatabase, app_pool: ConnectionPool) -> Iterator[TestClient]:
    app = create_app(load_settings(db.env()), pool=app_pool)
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


def _post(client: TestClient, body: Any, key: UUID | str | None = None, **headers: str) -> Any:
    h = dict(headers)
    if key is not None:
        h["Idempotency-Key"] = str(key)
    return client.post(EFFECTS, json=body, headers=h)


def _count(pool: ConnectionPool, table: str) -> int:
    with pool.connection() as conn:
        row = conn.execute(f"SELECT count(*) FROM {table}").fetchone()  # type: ignore[arg-type]
    assert row is not None
    return int(row[0])


def _assert_problem(resp: Any, status: int, code: str) -> dict[str, Any]:
    assert resp.status_code == status, resp.text
    assert resp.headers["content-type"] == "application/problem+json"
    body: dict[str, Any] = resp.json()
    expected = PROBLEM_MEMBERS | ({"errors"} if code == "VALIDATION_FAILED" else set())
    assert set(body) == expected
    assert body["type"] == "about:blank"
    assert body["status"] == status and body["code"] == code
    assert body["request_id"] == resp.headers["x-request-id"]
    assert body["instance"] == f"urn:yapbet:request:{body['request_id']}"
    assert TIME_RE.match(body["server_time"])
    return body


def test_healthz(client: TestClient) -> None:
    resp = client.get("/healthz")
    assert resp.status_code == 200 and resp.json() == {"status": "ok"}
    assert UUID(resp.headers["x-request-id"]).version == 7


def test_success_envelope_and_server_time_from_the_database(client: TestClient, db: TestDatabase) -> None:
    db.set_clock_offset(10 * 86400)
    resp = _post(client, {"label": "a"}, uuid4())
    assert resp.status_code == 201
    assert resp.headers["content-type"] == "application/json; charset=utf-8"
    assert resp.headers["cache-control"] == "no-store"
    body = resp.json()
    assert set(body) == {"data", "server_time"}
    assert body["data"]["label"] == "a"
    server_time = datetime.strptime(body["server_time"], "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=UTC)
    assert server_time - datetime.now(UTC) > timedelta(days=9)  # the (test) database clock, not the app clock


def test_request_id_is_accepted_or_generated(client: TestClient) -> None:
    rid = "0190F3A4-1C2B-7D3E-8F4A-5B6C7D8E9F01"
    resp = _post(client, {"label": "a"}, None, **{"X-Request-Id": rid})
    body = _assert_problem(resp, 400, "IDEMPOTENCY_KEY_REQUIRED")
    assert body["request_id"] == rid.lower()
    resp = client.get("/healthz", headers={"X-Request-Id": "not-a-uuid\ninjected"})
    assert UUID(resp.headers["x-request-id"]).version == 7


def test_missing_and_malformed_keys(client: TestClient) -> None:
    _assert_problem(_post(client, {"label": "a"}), 400, "IDEMPOTENCY_KEY_REQUIRED")
    body = _assert_problem(_post(client, {"label": "a"}, "nope"), 400, "VALIDATION_FAILED")
    assert body["errors"] == [{"pointer": "#header/Idempotency-Key", "code": "INVALID_FORMAT", "message": "not a UUID"}]


@pytest.mark.parametrize(
    ("payload", "pointer", "code"),
    [
        ({}, "/label", "REQUIRED"),
        ({"label": "a", "extra": 1}, "/extra", "UNKNOWN_FIELD"),
        ({"label": 5}, "/label", "INVALID_TYPE"),
        ({"label": ""}, "/label", "TOO_SHORT"),
        ({"label": "x" * 65}, "/label", "TOO_LONG"),
        ({"label": "a", "delay_ms": 10_001}, "/delay_ms", "OUT_OF_RANGE"),
        ({"label": "a", "fail_with": "OTHER"}, "/fail_with", "NOT_ALLOWED"),
    ],
)
def test_validation_errors_map_to_validation_failed(
    client: TestClient, payload: dict[str, Any], pointer: str, code: str
) -> None:
    body = _assert_problem(_post(client, payload, uuid4()), 400, "VALIDATION_FAILED")
    assert [(e["pointer"], e["code"]) for e in body["errors"]] == [(pointer, code)]


def test_malformed_json_unknown_query_media_type_and_size(client: TestClient) -> None:
    resp = client.post(
        EFFECTS,
        content=b"{bad",
        headers={"Content-Type": "application/json", "Idempotency-Key": str(uuid4())},
    )
    body = _assert_problem(resp, 400, "VALIDATION_FAILED")
    assert body["errors"][0]["code"] == "INVALID_FORMAT"
    resp = client.post(EFFECTS + "?x=1", json={"label": "a"}, headers={"Idempotency-Key": str(uuid4())})
    assert _assert_problem(resp, 400, "VALIDATION_FAILED")["errors"][0] == {
        "pointer": "#query/x",
        "code": "UNKNOWN_FIELD",
        "message": "unknown",
    }
    resp = client.post(EFFECTS, content=b"label=a", headers={"Content-Type": "application/x-www-form-urlencoded"})
    _assert_problem(resp, 415, "UNSUPPORTED_MEDIA_TYPE")
    resp = client.post(EFFECTS, content=b"{" + b" " * 70_000 + b"}", headers={"Content-Type": "application/json"})
    _assert_problem(resp, 413, "PAYLOAD_TOO_LARGE")


def test_unknown_route_and_method(client: TestClient) -> None:
    _assert_problem(client.get("/api/v1/nothing"), 404, "NOT_FOUND")
    _assert_problem(client.get(EFFECTS), 404, "NOT_FOUND")


def test_replay_is_byte_identical_and_applies_once(client: TestClient, app_pool: ConnectionPool) -> None:
    key = uuid4()
    first = _post(client, {"label": "once"}, key)
    second = _post(client, {"label": "once"}, key)
    assert first.status_code == second.status_code == 201
    assert "idempotent-replayed" not in first.headers
    assert second.headers["idempotent-replayed"] == "true"
    assert first.content == second.content
    assert _count(app_pool, "test_effect") == 1
    assert _count(app_pool, "outbox_message") == 1
    assert _count(app_pool, "idempotency_record") == 1


def test_key_reuse_with_another_request(client: TestClient) -> None:
    key = uuid4()
    assert _post(client, {"label": "a"}, key).status_code == 201
    _assert_problem(_post(client, {"label": "b"}, key), 422, "IDEMPOTENCY_KEY_REUSED")


def test_fingerprint_ignores_member_order_and_whitespace(client: TestClient) -> None:
    key = uuid4()
    headers = {"Content-Type": "application/json", "Idempotency-Key": str(key)}
    a = client.post(EFFECTS, content=b'{"label":"a","delay_ms":0}', headers=headers)
    b = client.post(EFFECTS, content=b'{ "delay_ms": 0,  "label": "a" }', headers=headers)
    assert a.status_code == 201 and b.headers.get("idempotent-replayed") == "true"


def test_errors_are_not_stored(client: TestClient, app_pool: ConnectionPool) -> None:
    key = uuid4()
    for _ in range(2):
        _assert_problem(_post(client, {"label": "x", "fail_with": "INVALID_STATE"}, key), 409, "INVALID_STATE")
    assert _count(app_pool, "test_effect") == 0
    assert _count(app_pool, "idempotency_record") == 0
    assert _count(app_pool, "outbox_message") == 0


def test_keys_are_scoped_to_the_principal(client: TestClient, app_pool: ConnectionPool) -> None:
    key = uuid4()
    for principal in (uuid4(), uuid4()):
        resp = _post(client, {"label": "a"}, key, **{"X-Test-Principal": str(principal)})
        assert resp.status_code == 201 and "idempotent-replayed" not in resp.headers
    assert _post(client, {"label": "a"}, key).status_code == 201  # anonymous principal: a third scope
    assert _count(app_pool, "test_effect") == 3


def test_records_expire_after_24_hours_and_are_purged(
    client: TestClient, db: TestDatabase, app_pool: ConnectionPool, maintenance_pool: ConnectionPool
) -> None:
    key = uuid4()
    assert _post(client, {"label": "a"}, key).status_code == 201
    other = uuid4()
    assert _post(client, {"label": "a"}, other).status_code == 201
    db.set_clock_offset(24 * 3600 + 1)
    resp = _post(client, {"label": "a"}, key)  # expired: a new request
    assert resp.status_code == 201 and "idempotent-replayed" not in resp.headers
    assert _count(app_pool, "test_effect") == 3
    with maintenance_pool.connection() as conn:
        conn.autocommit = True
        assert purge_expired(conn) == 1  # `other`; the renewed `key` record is fresh
    assert _count(app_pool, "idempotency_record") == 1


def test_unexpected_error_is_internal_error_and_rolls_back(client: TestClient, app_pool: ConnectionPool) -> None:
    failpoints.configure("api.effect.before_commit=raise", enabled=True)
    try:
        body = _assert_problem(_post(client, {"label": "a"}, uuid4()), 500, "INTERNAL_ERROR")
    finally:
        failpoints.configure("", enabled=False)
    assert body["params"] == {}
    assert _count(app_pool, "test_effect") == 0


def test_test_endpoint_exists_only_in_test_mode(db: TestDatabase, app_pool: ConnectionPool) -> None:
    app = create_app(load_settings(db.env(YAPBET_ENVIRONMENT="development")), pool=app_pool)
    with TestClient(app) as c:
        _assert_problem(_post(c, {"label": "a"}, uuid4()), 404, "NOT_FOUND")


def test_readyz_in_test_mode(client: TestClient) -> None:
    resp = client.get("/readyz")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "ready" and body["failed"] == []
    assert set(body["checks"]) == {"database", "migrations", "mode", "clock"}
    assert body["checks"]["clock"]["detail"] == "skipped (environment test)"
