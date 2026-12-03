"""The screening engine (SEC-MO1…MO5, D6, D68): a versioned configuration of RU/EN term lists, matched on
normalised word tokens (:mod:`yapbet.markets.screening.normalize`). Pure; no I/O beyond reading the packaged data.

Outcomes (D68):

* ``REJECT`` — only for rules whose ``action`` is ``REJECT``. In ``screening-2026.12-2`` these are the structural
  personal-data patterns of X15/SEC-MO3 (phone numbers, e-mail addresses, Russian passport and SNILS numbers), which
  are not keywords. No keyword rule rejects: a keyword is a review signal (D68);
* ``HOLD`` — any keyword rule matched (the submission goes to a review request), or a community member's display
  name appears while no subject is set (SEC-MO3 soft match, category ``MEMBER_NAMED``);
* ``PASS`` — nothing matched.

For comments (``Context.COMMENT``, SEC-MO4) only ``REJECT`` rules apply: a comment is never held.

Term syntax (one string per term, tokens separated by spaces): ``word`` matches that normalised word exactly;
``stem*`` matches every word starting with ``stem`` (Russian inflection); ``(a|b*|c)`` is an alternation of those;
``...`` allows up to three arbitrary words in between. A rule may require a context (``needs``): ``person`` (a
pronoun, kinship or role word, an indefinite "someone", a common first name in any case form, or a member's display
name), ``animate`` (``person`` or an animal) or ``wager`` (a betting word). Allow-list phrases mask the words they
cover (technical senses such as "kill the process"), so a term never matches inside them.
"""

from __future__ import annotations

import re
import tomllib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum
from functools import cache
from importlib import resources
from typing import Any

from yapbet.markets.screening.normalize import Token, clean, norm_word, streams

CURRENT_VERSION = "screening-2026.12-2"  # D77: reliable personal-data patterns (2026.12-1 kept, immutable)
GAP = "..."  # written "..." in the data files (NFKC turns "…" into "...")
MAX_GAP = 3
TRANSLIT_MIN = 5  # a Russian term token is matched against transliterated Latin words only from this length
# Russian function words in Latin transliteration: a field is read as transliterated Russian only if it contains one
# (an English sentence such as "Will we abort the deployment?" is never read as Russian).
TRANSLIT_MARKERS = frozenset({"li", "budet", "ego", "eyo", "kto", "chto", "eto", "ili", "esli", "kogda", "uzhe", "ne"})


class Outcome(StrEnum):
    PASS = "PASS"  # noqa: S105 - an outcome, not a password
    HOLD = "HOLD"
    REJECT = "REJECT"


class Context(StrEnum):
    MARKET = "MARKET"  # questions, criteria, sources, clarifications, challenge claims, community descriptions
    COMMENT = "COMMENT"  # SEC-MO4: reject rules only


@dataclass(frozen=True, slots=True)
class Piece:
    """One term token: alternatives of exact words and prefixes. A Cyrillic piece also matches the Russian reading of
    an all-Latin word (``umret`` → ``умрет``) when all its alternatives are at least ``translit_min`` letters long."""

    exact: frozenset[str]
    prefixes: tuple[str, ...]
    translit: bool

    def matches(self, tok: Token) -> bool:
        readings = set(tok.alternatives)
        if tok.translit is not None and self.translit:
            readings.add(tok.translit)
        return any(r in self.exact or r.startswith(self.prefixes) for r in readings)


@dataclass(frozen=True, slots=True)
class Term:
    source: str
    pieces: tuple[Piece | None, ...]  # None = gap

    def spans(self, stream: Sequence[Token]) -> list[tuple[int, int]]:
        """Every (start, end) token span of the stream where the term matches."""
        out = []
        for start in range(len(stream)):
            end = _match(self.pieces, stream, start)
            if end is not None:
                out.append((start, end))
        return out


def _match(pieces: Sequence[Piece | None], stream: Sequence[Token], i: int) -> int | None:
    if not pieces:
        return i
    head, rest = pieces[0], pieces[1:]
    if head is None:
        for skip in range(MAX_GAP + 1):
            end = _match(rest, stream, i + skip)
            if end is not None:
                return end
        return None
    if i < len(stream) and head.matches(stream[i]):
        return _match(rest, stream, i + 1)
    return None


def _piece(text: str, translit_min: int) -> Piece:
    options = text[1:-1].split("|") if text.startswith("(") and text.endswith(")") else [text]
    exact, prefixes = set(), []
    for opt in options:
        if opt.endswith("*"):
            prefixes.append(norm_word(opt[:-1]))
        else:
            exact.add(norm_word(opt))
    cyrillic = any("Ѐ" <= ch <= "ӿ" for ch in text)
    long_enough = all(len(x) >= translit_min for x in (*exact, *prefixes))
    return Piece(frozenset(exact), tuple(prefixes), cyrillic and long_enough)


def compile_term(source: str, *, translit_min: int = TRANSLIT_MIN) -> Term:
    """A term of the data files (context words pass ``translit_min=1``: they only enable rules)."""
    pieces = tuple(None if part == GAP else _piece(part, translit_min) for part in clean(source).split())
    if not pieces or pieces[0] is None or pieces[-1] is None:
        raise ValueError(f"bad screening term {source!r}")
    return Term(source, pieces)


@dataclass(frozen=True, slots=True)
class Rule:
    id: str
    category: str
    action: Outcome
    needs: str | None
    terms: tuple[Term, ...] = ()
    regex: re.Pattern[str] | None = None
    validate: str | None = None  # a check every regex hit must pass (``snils``: the SNILS checksum), D77


@dataclass(frozen=True, slots=True)
class Match:
    rule_id: str
    category: str
    action: Outcome
    field: str
    term: str


@dataclass(frozen=True, slots=True)
class Result:
    outcome: Outcome
    categories: tuple[str, ...]
    matches: tuple[Match, ...]
    version: str


@dataclass(frozen=True)
class Config:
    version: str
    categories: Mapping[str, str]
    rules: tuple[Rule, ...]
    allow: tuple[Term, ...]
    context: Mapping[str, tuple[Term, ...]]
    names: frozenset[str]
    stats: Mapping[str, int] = field(default_factory=dict)


# --- names: case forms of common first names (Russian declension, generated) -----------------------------------------

_RU_ENDINGS = {
    "а": ("а", "ы", "и", "е", "у", "ой", "ою"),
    "я": ("я", "и", "е", "ю", "ей", "ею"),
    "й": ("й", "я", "ю", "ем", "е", "и"),
    "ь": ("ь", "я", "ю", "ем", "е", "и"),
}


def name_forms(name: str) -> set[str]:
    """The normalised case forms of a first name (Russian names declined, others as given)."""
    n = norm_word(name)
    if not any("а" <= ch <= "я" for ch in n):
        return {n}
    last = n[-1]
    if last in _RU_ENDINGS:
        return {norm_word(n[:-1] + e) for e in _RU_ENDINGS[last]}
    return {norm_word(n + e) for e in ("", "а", "у", "ом", "е")}


# --- loading ----------------------------------------------------------------------------------------------------------


def _read(version: str, name: str) -> dict[str, Any]:
    path = resources.files("yapbet.markets.screening").joinpath("data", version, name)
    return tomllib.loads(path.read_text(encoding="utf-8"))


def _rule(raw: Mapping[str, Any], default_action: str) -> Rule:
    regex = raw.get("regex")
    return Rule(
        id=str(raw["id"]),
        category=str(raw["category"]),
        action=Outcome(raw.get("action", default_action)),
        needs=None if raw.get("needs") is None else str(raw["needs"]),
        terms=tuple(compile_term(str(t)) for t in raw.get("terms", ())),
        regex=None if regex is None else re.compile(str(regex), re.IGNORECASE),
        validate=None if raw.get("validate") is None else str(raw["validate"]),
    )


def snils_valid(text: str) -> bool:
    """The SNILS check number: weights 9…1 over the first nine digits; a sum below 100 is the check number, 100 and
    101 give 00, larger sums are taken modulo 101 (100 again giving 00)."""
    digits = [int(c) for c in text if c.isdigit()]
    if len(digits) != 11:
        return False
    total = sum(d * (9 - i) for i, d in enumerate(digits[:9]))
    check = total if total < 100 else (0 if total in (100, 101) else total % 101)
    return (0 if check == 100 else check) == digits[9] * 10 + digits[10]


VALIDATORS = {"snils": snils_valid}


def _regex_hit(rule: Rule, text: str) -> bool:
    assert rule.regex is not None
    check = None if rule.validate is None else VALIDATORS[rule.validate]
    return any(check is None or check(m.group(0)) for m in rule.regex.finditer(text))


@cache
def load(version: str = CURRENT_VERSION) -> Config:
    """The configuration of ``version`` (immutable once released: a change is a new version directory)."""
    meta = _read(version, "config.toml")
    if meta.get("version") != version:
        raise ValueError(f"screening data {version}: version field mismatch")
    categories = {str(k): str(v) for k, v in meta["categories"].items()}
    rules = [_rule(raw, "HOLD") for file in meta["term_files"] for raw in _read(version, str(file))["rules"]]
    rules += [_rule(raw, "REJECT") for raw in _read(version, "patterns.toml")["patterns"]]
    if any(r.terms and r.action is Outcome.REJECT for r in rules):
        raise ValueError(f"screening data {version}: a keyword rule may only HOLD (D68, D77)")
    if any(r.validate is not None and r.validate not in VALIDATORS for r in rules):
        raise ValueError(f"screening data {version}: unknown validator")
    unknown = sorted({r.category for r in rules} - set(categories))
    if unknown or len({r.id for r in rules}) != len(rules):
        raise ValueError(f"screening data {version}: unknown categories {unknown} or a duplicate rule id")
    ctx = _read(version, "context.toml")
    context = {str(k): tuple(compile_term(str(t), translit_min=1) for t in v) for k, v in ctx["context"].items()}
    names = frozenset(f for n in [*ctx["names"]["ru"], *ctx["names"]["en"]] for f in name_forms(str(n)))
    allow = tuple(compile_term(str(t)) for t in _read(version, "allow.toml")["allow"])
    stats = {
        "rules": len(rules),
        "terms": sum(len(r.terms) for r in rules),
        "patterns": sum(1 for r in rules if r.regex is not None),
        "allow": len(allow),
        "names": len(names),
    }
    return Config(version, categories, tuple(rules), allow, context, names, stats)


# --- screening -------------------------------------------------------------------------------------------------------


def _masked(config: Config, stream: Sequence[Token]) -> set[int]:
    out: set[int] = set()
    for term in config.allow:
        for start, end in term.spans(stream):
            out.update(range(start, end))
    return out


def _has(config: Config, kind: str, all_streams: Sequence[Sequence[Token]], names: frozenset[str]) -> bool:
    terms = config.context.get(kind, ())
    for stream in all_streams:
        if kind in ("person", "animate") and any(t.alternatives & names or t.translit in names for t in stream):
            return True
        if any(term.spans(stream) for term in terms):
            return True
    return kind == "animate" and _has(config, "person", all_streams, names)


def screen(
    fields: Mapping[str, str],
    *,
    context: Context = Context.MARKET,
    member_names: Iterable[str] = (),
    config: Config | None = None,
) -> Result:
    """Screen the submitted text fields (``{"question": …, "yes_criteria": …}``). ``member_names``: the display names
    of the community's active members, passed only when no subject is set (SEC-MO3)."""
    cfg = config or load()
    member_forms = frozenset(f for n in member_names for w in n.split() if len(w) >= 3 for f in name_forms(w))
    names = cfg.names | member_forms
    per_field = {name: _gate_translit(streams(text)) for name, text in fields.items()}
    everything = [s for ss in per_field.values() for s in ss]
    needs_cache: dict[str, bool] = {}
    matches: list[Match] = []
    for name, field_streams in per_field.items():
        masks = [_masked(cfg, s) for s in field_streams]
        cleaned = clean(fields[name])
        for rule in cfg.rules:
            if context is Context.COMMENT and rule.action is not Outcome.REJECT:
                continue
            if rule.regex is not None:
                hit = "<pattern>" if _regex_hit(rule, cleaned) else None
            else:
                hit = _first_hit(rule, field_streams, masks)
            if hit is None:
                continue
            if rule.needs is not None:
                if rule.needs not in needs_cache:
                    needs_cache[rule.needs] = _has(cfg, rule.needs, everything, names)
                if not needs_cache[rule.needs]:
                    continue
            matches.append(Match(rule.id, rule.category, rule.action, name, hit))
        if (
            context is Context.MARKET
            and member_forms
            and any(t.alternatives & member_forms for s in field_streams for t in s)
        ):
            matches.append(Match("member-named", "MEMBER_NAMED", Outcome.HOLD, name, "<member name>"))
    if any(m.action is Outcome.REJECT for m in matches):
        outcome = Outcome.REJECT
        cats = {m.category for m in matches if m.action is Outcome.REJECT}
    elif matches:
        outcome = Outcome.HOLD
        cats = {m.category for m in matches}
    else:
        outcome, cats = Outcome.PASS, set()
    return Result(outcome, tuple(sorted(cats, key=_category_key)), tuple(matches), cfg.version)


def _gate_translit(field_streams: list[list[Token]]) -> list[list[Token]]:
    if any(t.text in TRANSLIT_MARKERS for stream in field_streams for t in stream):
        return field_streams
    return [[replace(t, translit=None) for t in stream] for stream in field_streams]


def _first_hit(rule: Rule, field_streams: Sequence[Sequence[Token]], masks: Sequence[set[int]]) -> str | None:
    for stream, mask in zip(field_streams, masks, strict=True):
        for term in rule.terms:
            for start, end in term.spans(stream):
                if not mask.intersection(range(start, end)):
                    return term.source
    return None


def _category_key(cat: str) -> tuple[int, str]:
    return (int(cat[1:]), cat) if cat[:1] == "X" and cat[1:].isdigit() else (99, cat)
