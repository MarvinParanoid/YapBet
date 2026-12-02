"""Response rendering: the ``{data, server_time}`` envelope (api.md §1.1, §7) and RFC 9457 problems (api.md §3).

Every JSON body is rendered deterministically (sorted keys, no whitespace, UTF-8), so a stored idempotent response
is replayed byte-identically (api.md §5 ID-4) even though ``idempotency_record.response_body`` is ``jsonb``.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from http import HTTPStatus
from typing import Any

from starlette.responses import Response

PROBLEM_MEDIA_TYPE = "application/problem+json"
JSON_MEDIA_TYPE = "application/json; charset=utf-8"


def render(body: Any) -> bytes:
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def format_time(value: datetime) -> str:
    """TM-2: RFC 3339 UTC with ``Z`` and microsecond precision."""
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def envelope(data: Any, server_time: datetime) -> dict[str, Any]:
    return {"data": data, "server_time": format_time(server_time)}


def json_response(status: int, body: Any, headers: dict[str, str] | None = None) -> Response:
    return Response(content=render(body), status_code=status, media_type=JSON_MEDIA_TYPE, headers=headers)


def problem_body(
    *,
    status: int,
    code: str,
    detail: str,
    request_id: str,
    server_time: datetime,
    params: dict[str, Any] | None = None,
    errors: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "type": "about:blank",
        "title": HTTPStatus(status).phrase,
        "status": status,
        "code": code,
        "detail": detail,
        "instance": f"urn:yapbet:request:{request_id}",
        "request_id": request_id,
        "server_time": format_time(server_time),
        "params": params or {},
    }
    if code == "VALIDATION_FAILED":
        body["errors"] = errors or []
    return body


def problem_response(body: dict[str, Any], headers: dict[str, str] | None = None) -> Response:
    return Response(
        content=render(body), status_code=int(body["status"]), media_type=PROBLEM_MEDIA_TYPE, headers=headers
    )
