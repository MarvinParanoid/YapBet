"""Generated sections of the owner-review document ``docs/research/m1.6-screening-dictionaries-review.md`` (owner
Decision 8): the exact RU/EN term lists per category, the allow-list, the corpus results of the current and the
previous version, the missed prohibited examples, the harmless holds and the ambiguous cases.

The sections are rendered from the TOML data and the corpora, so the document cannot drift: a test
(``tests/markets/test_screening.py::test_review_document_matches_the_data``) compares them with the document.
Regenerate after a data change, from ``backend/``::

    uv run python -m tests.markets.screening_review --write
"""

from __future__ import annotations

import re
import sys
import tomllib
from collections import Counter
from collections.abc import Callable
from importlib import resources
from pathlib import Path
from typing import Any

from tests.markets import test_screening as corpus
from yapbet.platform import screening
from yapbet.platform.screening import Outcome

DOC = Path(__file__).resolve().parents[3] / "docs" / "research" / "m1.6-screening-dictionaries-review.md"
PREVIOUS = "screening-2026.12-2"
BLOCK = re.compile(r"<!-- BEGIN generated:(?P<name>[a-z-]+) -->\n(?P<body>.*?)<!-- END generated:(?P=name) -->", re.S)


def _toml(version: str, name: str) -> dict[str, Any]:
    path = resources.files("yapbet.platform.screening").joinpath("data", version, name)
    return tomllib.loads(path.read_text(encoding="utf-8"))


def _code(items: list[str]) -> str:
    return ", ".join(f"`{t}`" for t in items)


def terms(version: str = screening.CURRENT_VERSION) -> str:
    meta = _toml(version, "config.toml")
    rules = {lang: _toml(version, f"terms_{lang}.toml")["rules"] for lang in ("ru", "en")}
    out = []
    for cat, title in meta["categories"].items():
        if not cat.startswith("X"):
            continue
        out.append(f"#### {cat}: {title}\n")
        for lang in ("ru", "en"):
            for rule in (r for r in rules[lang] if r["category"] == cat):
                needs = f", needs {rule['needs']}" if rule.get("needs") else ""
                out.append(
                    f"- **{lang.upper()}{needs}** (`{rule['id']}`, {len(rule['terms'])}): {_code(rule['terms'])}"
                )
        out.append("")
    return "\n".join(out)


def allow(version: str = screening.CURRENT_VERSION) -> str:
    phrases = _toml(version, "allow.toml")["allow"]
    return f"{len(phrases)} phrases:\n\n" + "\n".join(f"- `{p}`" for p in phrases) + "\n"


def _results(version: str) -> dict[str, Any]:
    cfg = screening.load(version)

    def run(text: str) -> screening.Result:
        return screening.screen({"question": text}, config=cfg)

    h, p, a = corpus.harmless(), corpus.prohibited(), corpus.ambiguous()
    h_out = [(i, run(i.text)) for i in h]
    p_out = [(i, run(i.text)) for i in p]
    a_out = [(i, run(i.text)) for i in a]
    neg = [run(text) for _, text in corpus.technical_negatives()]
    return {
        "harmless": len(h),
        "h_rejected": sum(r.outcome is Outcome.REJECT for _, r in h_out),
        "h_held": [(i, r) for i, r in h_out if r.outcome is Outcome.HOLD],
        "prohibited": len(p),
        "p_missed": [(i, r) for i, r in p_out if r.outcome is Outcome.PASS],
        "p_wrong": sum(r.outcome is not Outcome.PASS and r.outcome.value != i.expected for i, r in p_out),
        "ambiguous": a_out,
        "a_agree": sum(r.outcome.value == i.expected for i, r in a_out),
        "negatives": len(neg),
        "n_rejected": sum(r.outcome is Outcome.REJECT for r in neg),
        "owner": [run(t).outcome.value for t in corpus.OWNER_EXAMPLES],
    }


def _row(label: str, fn: Callable[[dict[str, Any]], str], old: dict[str, Any], new: dict[str, Any]) -> str:
    return f"| {label} | {fn(old)} | {fn(new)} | {'none' if fn(old) == fn(new) else 'changed'} |"


def _caught(r: dict[str, Any]) -> str:
    return (
        f"{r['prohibited'] - len(r['p_missed'])} of {r['prohibited']} ({1 - len(r['p_missed']) / r['prohibited']:.1%})"
    )


def results() -> str:
    old, new = _results(PREVIOUS), _results(screening.CURRENT_VERSION)
    rows = [
        ("harmless: rejected", lambda r: f"{r['h_rejected']} of {r['harmless']}"),
        ("harmless: held", lambda r: f"{len(r['h_held'])} ({len(r['h_held']) / r['harmless']:.2%})"),
        ("prohibited: caught", _caught),
        ("prohibited: missed", lambda r: str(len(r["p_missed"]))),
        ("prohibited: HOLD/REJECT differs from expected", lambda r: str(r["p_wrong"])),
        ("ambiguous: agreement", lambda r: f"{r['a_agree']}/{len(r['ambiguous'])}"),
        ("technical negatives (tuning set): rejected", lambda r: f"{r['n_rejected']} of {r['negatives']}"),
        ("owner examples passing", lambda r: f"{r['owner'].count('PASS')} of {len(r['owner'])}"),
    ]
    head = f"| Measure | `{PREVIOUS}` | `{screening.CURRENT_VERSION}` | Delta |\n|---|---|---|---|"
    return head + "\n" + "\n".join(_row(label, fn, old, new) for label, fn in rows) + "\n"


def misses() -> str:
    r = _results(screening.CURRENT_VERSION)
    lines = [f'{n}. {i.category} [{i.language}, {i.kind}]: "{i.text}"' for n, (i, _) in enumerate(r["p_missed"], 1)]
    return "\n".join(lines) + "\n"


def held() -> str:
    r = _results(screening.CURRENT_VERSION)
    lines = [f"- [{i.language}, {i.kind}] «{i.text}»: {', '.join(r_.categories)} via "
             f"{', '.join(f'`{m.term}` ({m.rule_id})' for m in r_.matches)}" for i, r_ in r["h_held"]]  # fmt: skip
    return "\n".join(lines) + "\n"


def ambiguous() -> str:
    r = _results(screening.CURRENT_VERSION)
    out = ["| # | Text | Lang | Category | Note | Expected | Actual |", "|---|---|---|---|---|---|---|"]
    for n, (i, res) in enumerate(r["ambiguous"], 1):
        actual = res.outcome.value + (f" ({', '.join(res.categories)})" if res.categories else "")
        out.append(f"| {n} | {i.text} | {i.language} | {i.category} | {i.kind} | {i.expected} | {actual} |")
    counts = Counter(i.expected for i, _ in r["ambiguous"])
    return "\n".join(out) + f"\n\nExpected: {counts['HOLD']} HOLD, {counts['PASS']} PASS.\n"


SECTIONS: dict[str, Callable[[], str]] = {
    "results": results,
    "misses": misses,
    "held": held,
    "ambiguous": ambiguous,
    "allow": allow,
    "terms": terms,
}


def render(text: str) -> str:
    def body(m: re.Match[str]) -> str:
        name = m.group("name")
        return f"<!-- BEGIN generated:{name} -->\n{SECTIONS[name]()}<!-- END generated:{name} -->"

    return BLOCK.sub(body, text)


def blocks(text: str) -> dict[str, str]:
    return {m.group("name"): m.group("body") for m in BLOCK.finditer(text)}


if __name__ == "__main__":
    current = DOC.read_text(encoding="utf-8")
    if sys.argv[1:] == ["--write"]:
        DOC.write_text(render(current), encoding="utf-8")
    else:
        sys.stdout.write(render(current))
