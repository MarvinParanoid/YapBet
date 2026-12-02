"""The names-hidden leak crawler (T-PRV-01 and the indirect channels of D63/D72; M1.6 integration contracts §5.5) —
**shared M1.6 test primitive, frozen** (extend through the marker list, never by weakening a check).

It drives every mounted ``GET`` route of the app (feeds, lists, logs, receipts, exports — whatever is mounted when the
test runs, so new operations are covered automatically) as **another member**, and scans every response — status,
headers and body, including ``4xx`` bodies — for identity markers of the target member:

* **global markers** (``USER_ID``, ``EMAIL``, and any marker added with ``scope=GLOBAL``) must never appear in any
  response to anyone else;
* **scoped markers** (``CMID``, ``MEMBER_ID``, ``DISPLAY_NAME``, ``PMID`` …) must not appear in responses of the
  *protected* routes — by default every route whose path names the protected market, plus routes listed by the test
  (activity feeds, logs, exports); a community member list may legitimately name the target;
* a **pseudonym mapping**: the target's pseudonym label may appear, but never in the same JSON object (or the same
  log/text line) as one of the target's identity markers.

Text channels outside HTTP (application log records, outbox payloads, audit details) are scanned with
:func:`scan_text`. The crawler reports every finding; :func:`assert_clean` fails with all of them at once.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from fastapi import FastAPI
from fastapi.routing import APIRoute

_PARAM = re.compile(r"\{([a-z_]+)\}")


class Scope(StrEnum):
    GLOBAL = "GLOBAL"  # never in any response to another member
    PROTECTED = "PROTECTED"  # never in a protected route's response


@dataclass(frozen=True, slots=True)
class Marker:
    kind: str  # USER_ID, EMAIL, CMID, MEMBER_ID, DISPLAY_NAME, PMID, ... (extensible)
    value: str
    scope: Scope


@dataclass
class Markers:
    """The identity markers of one target member (extensible: :meth:`add`)."""

    markers: list[Marker] = field(default_factory=list)
    pseudonym: int | None = None

    def add(self, kind: str, value: str | None, scope: Scope) -> Markers:
        if value:
            self.markers.append(Marker(kind, str(value), scope))
            if kind == "USER_ID":  # also the hyphen-less hex form
                self.markers.append(Marker(kind, str(value).replace("-", ""), scope))
        return self

    @classmethod
    def member(
        cls,
        *,
        user_id: Any,
        email: str | None,
        display_name: str | None,
        cmid: str | None = None,
        member_id: str | None = None,
        pmid: str | None = None,
        pseudonym: int | None = None,
    ) -> Markers:
        m = cls(pseudonym=pseudonym)
        m.add("USER_ID", str(user_id), Scope.GLOBAL).add("EMAIL", email, Scope.GLOBAL)
        m.add("CMID", cmid, Scope.PROTECTED).add("MEMBER_ID", member_id, Scope.PROTECTED)
        m.add("DISPLAY_NAME", display_name, Scope.PROTECTED).add("PMID", pmid, Scope.PROTECTED)
        return m

    def identity_values(self) -> list[str]:
        return [x.value for x in self.markers]


@dataclass(frozen=True, slots=True)
class Finding:
    route: str
    status: int
    kind: str
    detail: str


@dataclass
class CrawlReport:
    visited: list[tuple[str, int]] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)


def _api_routes(routes: Iterable[Any]) -> Iterator[APIRoute]:
    for r in routes:
        if isinstance(r, APIRoute):
            yield r
        elif hasattr(r, "original_router"):  # an included router (FastAPI wraps it; its routes carry the prefix)
            yield from _api_routes(r.original_router.routes)


def get_routes(app: FastAPI, prefix: str = "/api/v1") -> list[str]:
    """Every mounted ``GET`` route path under ``prefix`` (sorted)."""
    return sorted({r.path for r in _api_routes(app.routes) if "GET" in r.methods and r.path.startswith(prefix)})


def _objects(value: Any) -> Iterable[Any]:
    """Every JSON object and array of a document (for the pseudonym-mapping check)."""
    yield value
    if isinstance(value, dict):
        for v in value.values():
            yield from _objects(v)
    elif isinstance(value, list):
        for v in value:
            yield from _objects(v)


def _pseudonym_in(obj: Any, label: int) -> bool:
    if isinstance(obj, dict):
        return any(v == label or v == str(label) for v in obj.values()) or str(label) in json.dumps(
            {k: v for k, v in obj.items() if isinstance(v, str)}, ensure_ascii=False
        )
    return False


def scan_text(text: str, markers: Markers, *, protected: bool, where: str, status: int = 0) -> list[Finding]:
    """Findings in one text (a response body, a header block, a log line, an outbox payload)."""
    out = [
        Finding(where, status, m.kind, f"{m.kind} of the target appears")
        for m in markers.markers
        if m.value in text and (m.scope is Scope.GLOBAL or protected)
    ]
    if markers.pseudonym is not None:
        try:
            doc = json.loads(text)
        except ValueError:
            doc = None
        identity = markers.identity_values()
        if doc is not None:
            for obj in _objects(doc):
                if _pseudonym_in(obj, markers.pseudonym) and any(
                    v in json.dumps(obj, ensure_ascii=False) for v in identity
                ):
                    out.append(Finding(where, status, "PSEUDONYM_MAPPING", "pseudonym next to an identity marker"))
        else:
            for line in text.splitlines():
                if re.search(rf"(?<!\d){markers.pseudonym}(?!\d)", line) and any(v in line for v in identity):
                    out.append(Finding(where, status, "PSEUDONYM_MAPPING", "pseudonym next to an identity marker"))
    return out


def crawl(
    app: FastAPI,
    get: Callable[[str, Mapping[str, str] | None], Any],
    *,
    params: Mapping[str, str],
    markers: Markers,
    protected: Callable[[str, str], bool],
    queries: Mapping[str, list[dict[str, str]]] | None = None,
    exclude: Iterable[str] = (),
) -> CrawlReport:
    """Call every mounted ``GET`` route with ``get(url, query)`` (a member's client) and scan the responses.

    ``params`` fills the path parameters (``{"community_id": …, "market_id": …}``); a route with a parameter that has
    no value is reported in ``skipped`` (the test decides whether that is acceptable). ``protected(template, url)``
    says whether scoped markers are forbidden for that route. ``queries`` adds query-string variants per route
    template (list views, cursors, filters)."""
    report = CrawlReport()
    excluded = set(exclude)
    for template in get_routes(app):
        if template in excluded:
            continue
        names = _PARAM.findall(template)
        if any(n not in params for n in names):
            report.skipped.append(template)
            continue
        url = _PARAM.sub(lambda m: params[m[1]], template)
        for query in (queries or {}).get(template, [{}]):
            resp = get(url, query or None)
            report.visited.append((url, resp.status_code))
            is_protected = protected(template, url)
            where = f"GET {url}{'?' + json.dumps(query) if query else ''}"
            headers = "\n".join(f"{k}: {v}" for k, v in resp.headers.items())
            report.findings += scan_text(headers, markers, protected=is_protected, where=where, status=resp.status_code)
            report.findings += scan_text(
                resp.text, markers, protected=is_protected, where=where, status=resp.status_code
            )
    return report


def assert_clean(report: CrawlReport) -> None:
    assert report.findings == [], "\n".join(f"{f.route} [{f.status}] {f.kind}: {f.detail}" for f in report.findings)
