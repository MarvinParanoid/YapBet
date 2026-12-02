"""Contract check of API responses against the OpenAPI document (``docs/spec/openapi/yapbet-api.yaml``).

:class:`Contract` matches a request (method + path) to the documented operation and checks the response: its status
is documented for the operation, its media type is one the operation documents for that status, and its JSON body
validates against the documented schema (Draft 2020-12, ``$ref`` resolved inside the document; problem responses
against their ``Problem``-based schema). Requests outside the document (``/api/v1/_t/*`` probes, ``/healthz``, unknown
routes) are not checked.

:func:`install` (called by ``tests/conftest.py``) wraps ``starlette.testclient.TestClient.request`` so every response
any test produces through a ``TestClient`` is checked; mismatches are collected in :data:`MISMATCHES` with the test
file and line that sent the request, and the autouse fixture ``_contract_check`` of ``tests/conftest.py`` fails the
producing test at its teardown.
"""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Iterator
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from types import FrameType
from typing import Any
from urllib.parse import urlsplit

import yaml
from jsonschema import Draft202012Validator
from jsonschema.exceptions import best_match
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012
from starlette.testclient import TestClient

REPO = Path(__file__).resolve().parents[3]
OPENAPI = REPO / "docs" / "spec" / "openapi" / "yapbet-api.yaml"
BASE = "urn:yapbet:openapi"
METHODS = ("get", "put", "post", "delete", "patch")


@dataclass(frozen=True, slots=True)
class Operation:
    operation_id: str
    method: str
    path: str  # with the server prefix, e.g. /api/v1/markets/{market_id}
    regex: re.Pattern[str]
    templated: int  # number of path parameters (fewer wins when two paths match)
    responses: dict[str, Any]


@dataclass
class Stats:
    responses: int = 0
    operations: dict[str, set[int]] = field(default_factory=dict)


class Contract:
    def __init__(self, doc: dict[str, Any]) -> None:
        self.doc = doc
        self.registry: Registry[Any] = Registry().with_resource(BASE, Resource(contents=doc, specification=DRAFT202012))
        prefix = doc["servers"][0]["url"].rstrip("/")
        ops: list[Operation] = []
        for path, item in doc["paths"].items():
            pattern = re.sub(r"\\\{[^}]+\\\}", "[^/]+", re.escape(prefix + path))
            for method in METHODS:
                op = item.get(method)
                if isinstance(op, dict):
                    regex = re.compile(f"^{pattern}$")
                    ops.append(
                        Operation(
                            op["operationId"], method.upper(), prefix + path, regex, path.count("{"), op["responses"]
                        )
                    )
        self.operations = ops
        self.stats = Stats()
        self._validators: dict[tuple[str, str, str], Draft202012Validator] = {}

    @staticmethod
    @cache
    def load(path: Path = OPENAPI) -> Contract:
        loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
        with path.open(encoding="utf-8") as fh:
            return Contract(yaml.load(fh, Loader=loader))  # noqa: S506 (a safe loader)

    def match(self, method: str, url: str) -> Operation | None:
        path = urlsplit(url).path
        found = [op for op in self.operations if op.method == method.upper() and op.regex.match(path)]
        return min(found, key=lambda op: op.templated) if found else None

    def _response(self, ref_or_response: dict[str, Any]) -> dict[str, Any]:
        r = ref_or_response
        while "$ref" in r:
            r = self.doc["components"]["responses"][r["$ref"].rsplit("/", 1)[-1]]
        return r

    def _validator(self, op: Operation, status: str, media: str, schema: dict[str, Any]) -> Draft202012Validator:
        key = (op.operation_id, status, media)
        if key not in self._validators:
            self._validators[key] = Draft202012Validator(
                _absolute(schema), registry=self.registry, format_checker=Draft202012Validator.FORMAT_CHECKER
            )
        return self._validators[key]

    def errors(self, op: Operation, status: int, content_type: str | None, body: bytes) -> Iterator[str]:
        """Every way the response differs from the document (empty when it conforms)."""
        documented = op.responses.get(str(status)) or op.responses.get(f"{str(status)[0]}XX")
        if documented is None:
            code = _code(body)
            yield f"status {status}{f' ({code})' if code else ''} is not documented (documented: {sorted(op.responses)})"
            return
        content: dict[str, Any] = self._response(documented).get("content") or {}
        if not content:
            if body:
                yield f"status {status} documents no body, got {body[:200]!r}"
            return
        media = (content_type or "").split(";", 1)[0].strip().lower()
        if media not in content:
            yield f"media type {media or '(none)'} is not documented for {status} (documented: {sorted(content)})"
            return
        schema = content[media].get("schema")
        if schema is None or not media.endswith("json"):
            return
        try:
            instance = json.loads(body)
        except ValueError:
            yield f"body is not JSON: {body[:200]!r}"
            return
        errs = list(self._validator(op, str(status), media, schema).iter_errors(instance))
        if errs:
            yield _describe(best_match(errs))

    def check(self, method: str, url: str, status: int, content_type: str | None, body: bytes) -> list[str]:
        """Check one exchange; returns its mismatches (``[]`` also when the route is not in the document)."""
        op = self.match(method, url)
        if op is None:
            return []
        self.stats.responses += 1
        self.stats.operations.setdefault(op.operation_id, set()).add(status)
        where = f"{op.operation_id} ({method.upper()} {urlsplit(url).path})"
        return [f"{where} → {e}" for e in self.errors(op, status, content_type, body)]


def _absolute(node: Any) -> Any:
    """The schema with document-local ``$ref`` s made absolute against the registered document."""
    if isinstance(node, dict):
        return {
            k: BASE + v if k == "$ref" and isinstance(v, str) and v.startswith("#") else _absolute(v)
            for k, v in node.items()
        }
    if isinstance(node, list):
        return [_absolute(v) for v in node]
    return node


def _code(body: bytes) -> str | None:
    try:
        data = json.loads(body)
    except ValueError:
        return None
    return str(data["code"]) if isinstance(data, dict) and "code" in data else None


def _describe(err: Any) -> str:
    where = "/" + "/".join(str(p) for p in err.absolute_path)
    text = f"body{where}: {err.message[:300]}"
    for sub in sorted(err.context or [], key=lambda e: len(e.absolute_path), reverse=True)[:3]:
        text += f"\n      - {'/' + '/'.join(str(p) for p in sub.absolute_path)}: {sub.message[:200]}"
    return text


# --- the TestClient hook --------------------------------------------------------------------------------------------

MISMATCHES: list[str] = []
_ORIGINAL_REQUEST = TestClient.request


def _caller() -> str:
    """``file:line`` of the test-module frame that sent the request."""
    frame: FrameType | None = sys._getframe(2)
    while frame is not None:
        name = Path(frame.f_code.co_filename).name
        if name.startswith("test_"):
            return f"{name}:{frame.f_lineno}"
        frame = frame.f_back
    return "?"


def _checked_request(self: TestClient, method: str, url: Any, *args: Any, **kwargs: Any) -> Any:
    response = _ORIGINAL_REQUEST(self, method, url, *args, **kwargs)
    found = Contract.load().check(
        method, str(url), response.status_code, response.headers.get("content-type"), response.content
    )
    MISMATCHES.extend(f"{_caller()}: {m}" for m in found)
    return response


def install() -> None:
    TestClient.request = _checked_request  # type: ignore[method-assign]


def uninstall() -> None:
    TestClient.request = _ORIGINAL_REQUEST  # type: ignore[method-assign]


def summary() -> str | None:
    """The terminal-summary line (``None`` if no documented operation was called)."""
    if not Contract.load.cache_info().currsize:
        return None
    stats = Contract.load().stats
    return f"OpenAPI contract check: {stats.responses} responses of {len(stats.operations)} operations validated"
