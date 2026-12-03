#!/usr/bin/env python3
"""Recompute the "Operations" column of api.md §3.3 from the OpenAPI document (M1.6 integration, O7).

For every operation, the set of error codes its contract lists is collected from the ``code`` enums of its error
responses (``4xx``/``5xx``; shared ``#/components/responses/...`` references resolved); a code's count is the number of
operations listing it. The table in api.md §3.3 must state exactly these counts, and every code of the YAML must have a
row (and every row's code must be listed by some operation, or carry 0).

    python3 docs/spec/tools/check_error_counts.py          # exit 1 and print the differences
    python3 docs/spec/tools/check_error_counts.py --fix    # rewrite the counts in api.md

Needs PyYAML (run by validate_openapi.sh with its pinned version, and by backend/tests/test_m16_integration.py).
"""

from __future__ import annotations

import argparse
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[3]
SPEC = ROOT / "docs" / "spec" / "openapi" / "yapbet-api.yaml"
API_MD = ROOT / "docs" / "spec" / "api.md"
METHODS = {"get", "post", "put", "patch", "delete"}
ROW = re.compile(r"^\| `(?P<code>[A-Z0-9_]+)` \| (?P<http>\d{3}) \|(?P<mid>.*)\| (?P<count>\d+) \|$")


def _resolve(doc: dict[str, Any], node: Any) -> Any:
    while isinstance(node, dict) and "$ref" in node:
        ref = str(node["$ref"])
        if not ref.startswith("#/"):
            raise SystemExit(f"external reference {ref}")
        target: Any = doc
        for part in ref[2:].split("/"):
            target = target[part]
        node = target
    return node


def _codes(doc: dict[str, Any], schema: Any, out: set[str]) -> None:
    schema = _resolve(doc, schema)
    if isinstance(schema, dict):
        props = schema.get("properties")
        if isinstance(props, dict) and isinstance(props.get("code"), dict):
            code = _resolve(doc, props["code"])
            out.update(str(c) for c in code.get("enum", []))
            if "const" in code:
                out.add(str(code["const"]))
        for key in ("allOf", "oneOf", "anyOf"):
            for sub in schema.get(key, []) or []:
                _codes(doc, sub, out)


def compute(doc: dict[str, Any]) -> tuple[Counter[str], dict[str, int]]:
    """Per code: the number of operations listing it; and per code: its HTTP status."""
    counts: Counter[str] = Counter()
    status_of: dict[str, int] = {}
    for item in doc["paths"].values():
        for method, op in item.items():
            if method not in METHODS:
                continue
            listed: set[str] = set()
            for status, resp in (op.get("responses") or {}).items():
                if not str(status)[0] in "45":
                    continue
                resp = _resolve(doc, resp)
                for media in (resp.get("content") or {}).values():
                    found: set[str] = set()
                    _codes(doc, media.get("schema"), found)
                    for c in found:
                        status_of.setdefault(c, int(status))
                    listed |= found
            counts.update(listed)
    return counts, status_of


def check(fix: bool = False) -> list[str]:
    with SPEC.open(encoding="utf-8") as fh:
        doc = yaml.load(fh, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))  # noqa: S506 - a safe loader
    counts, status_of = compute(doc)
    lines = API_MD.read_text(encoding="utf-8").split("\n")
    start = lines.index("### 3.3 Error codes")
    end = next(i for i in range(start + 1, len(lines)) if lines[i].startswith("### "))
    problems: list[str] = []
    seen: set[str] = set()
    for i in range(start, end):
        m = ROW.match(lines[i])
        if m is None:
            continue
        code, stated = m["code"], int(m["count"])
        seen.add(code)
        actual = counts.get(code, 0)
        if code in status_of and status_of[code] != int(m["http"]):
            problems.append(f"{code}: api.md says HTTP {m['http']}, the OpenAPI document {status_of[code]}")
        if stated != actual:
            problems.append(f"{code}: api.md says {stated} operations, the OpenAPI document lists it in {actual}")
            if fix:
                lines[i] = f"| `{code}` | {m['http']} |{m['mid']}| {actual} |"
    for code in sorted(set(counts) - seen):
        problems.append(f"{code}: listed by {counts[code]} operations but has no row in api.md §3.3")
    if fix:
        API_MD.write_text("\n".join(lines), encoding="utf-8")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--fix", action="store_true", help="rewrite the counts in api.md")
    args = parser.parse_args(argv)
    problems = check(fix=args.fix)
    for p in problems:
        print(p)
    if not problems:
        print("api.md §3.3 operation counts match the OpenAPI document")
    return 1 if problems and not args.fix else 0


if __name__ == "__main__":
    sys.exit(main())
