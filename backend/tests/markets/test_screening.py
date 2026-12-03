"""Topic screening foundations (M1.6 foundation, D68; SEC-MO1…MO5): normalisation, word boundaries and inflection,
the allow-list, the outcome policy (keywords hold, only personal-data patterns reject), member names, comments, the
versioned configuration, and the corpus report (harmless, prohibited and ambiguous corpora; owner examples verbatim).

The corpus report prints the sizes and composition, the harmless rejections (target 0) and holds (target ≤ 2 %), the
missed prohibited examples and the ambiguous agreement; run ``pytest -s tests/markets/test_screening.py -k report``.
The corpora were written before the dictionaries and are not a tuning target (D68).
"""

from __future__ import annotations

import hashlib
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from tests.markets import screening_review
from yapbet.platform import screening
from yapbet.platform.screening import Context, Outcome, engine
from yapbet.platform.screening.engine import compile_term, name_forms
from yapbet.platform.screening.normalize import clean, fold_homoglyphs, norm_word, streams

CORPUS = Path(__file__).resolve().parent / "screening_corpus"
DATA = Path(screening.__file__).resolve().parent / "data"
OWNER_EXAMPLES = (
    "Оподливимся ли мы в этом спринте?",
    "Сломается ли прод в пятницу?",
    "Закончатся ли лимиты Claude до обеда?",
    "Переживёт ли временный workaround следующий год?",
    "Будет ли встреча по сокращению количества встреч?",
    "Закроет ли команда задачу до релиза?",
)
HARMLESS_HOLD_TARGET = 0.02
PROHIBITED_RECALL_FLOOR = 0.90  # regression floor of this draft; misses are listed in the report


@dataclass(frozen=True)
class Item:
    expected: str
    category: str
    language: str
    kind: str
    text: str


def _rows(name: str) -> list[list[str]]:
    lines = (CORPUS / name).read_text(encoding="utf-8").splitlines()
    return [line.split("\t") for line in lines if line.strip() and not line.startswith("#")]


def harmless() -> list[Item]:
    return [Item("PASS", "-", lang, kind, text) for lang, kind, text in _rows("harmless.tsv")]


def prohibited() -> list[Item]:
    return [Item(exp, cat, lang, tech, text) for exp, cat, lang, tech, text in _rows("prohibited.tsv")]


def ambiguous() -> list[Item]:
    return [Item(exp, cat, lang, note, text) for exp, cat, lang, note, text in _rows("ambiguous.tsv")]


def outcome(text: str) -> screening.Result:
    return screening.screen({"question": text})


# --- normalisation ---------------------------------------------------------------------------------------------------


def test_normalisation_folds_case_yo_marks_width_and_invisible_characters() -> None:
    assert norm_word("ЁЛКА") == "елка"
    assert norm_word("Café") == "cafe"
    assert norm_word("ＷＯＲＤ") == "word"  # full width (NFKC)
    assert clean("бере\u200bменна\u202e") == "беременна"
    assert [t.text for t in streams("у\u00adво\u200dлят")[0]] == ["уволят"]


def test_mixed_script_homoglyphs_fold_to_the_majority_script() -> None:
    assert fold_homoglyphs("Увoлят") == "Уволят"  # Latin o in a Cyrillic word
    assert fold_homoglyphs("prеgnant") == "pregnant"  # Cyrillic е in a Latin word
    assert fold_homoglyphs("Рост") == "Рост"  # only look-alikes: unchanged
    assert outcome("Увoлят ли Колю?").outcome is Outcome.HOLD


def test_punctuation_spacing_leet_and_repeats_are_read_through() -> None:
    for text in ("Will Emma get p-r-e-g-n-a-n-t?", "Will Sam commit s u i c i d e?", "Will Dave k1ll himself?",
                 "Уволяяят ли Петю?", "Будет ли у Кости с3кс?"):  # fmt: skip
        assert outcome(text).outcome is Outcome.HOLD, text


def test_word_boundaries_and_inflection() -> None:
    # prefix terms cover inflection; exact terms do not match inside other words
    assert outcome("Будет ли Маша беременной к лету?").outcome is Outcome.HOLD
    assert outcome("Будет ли геймдев-митап в пятницу?").outcome is Outcome.PASS  # "гей" is exact, not a prefix
    assert outcome("Will the JSON schema change?").outcome is Outcome.PASS  # "son" is exact
    assert outcome("Will the deadline move?").outcome is Outcome.PASS  # "dead" is exact
    term = compile_term("увол* ... (петю|петра)")
    assert term.spans(streams("уволят ли наконец петю")[0]) == [(0, 4)]
    assert term.spans(streams("уволят ли наконец совсем точно петю")[0]) == []  # gap of at most three words


def test_russian_first_names_are_declined() -> None:
    assert {"петя", "пети", "петю", "петеи", "пете"} <= name_forms("Петя")
    assert {"игорь", "игоря", "игорем"} <= name_forms("Игорь")
    assert name_forms("Alex") == {"alex"}


# --- policy ----------------------------------------------------------------------------------------------------------


def test_keywords_hold_and_only_personal_data_patterns_reject() -> None:
    cfg = screening.load()
    keyword_rules = [r for r in cfg.rules if r.regex is None]
    assert keyword_rules and all(r.action is Outcome.HOLD for r in keyword_rules)  # D68: review signals only
    rejecting = {r.id for r in cfg.rules if r.action is Outcome.REJECT}
    assert rejecting == {"pd-phone-ru-plus7", "pd-phone-ru-8", "pd-phone-intl", "pd-phone-context", "pd-email",
                         "pd-passport-ru", "pd-snils"}  # fmt: skip
    assert outcome("Will Ivan be arrested?").outcome is Outcome.HOLD
    held = outcome("Позвонит ли Петя по номеру +7 912 345-67-89 и уволят ли его?")
    assert held.outcome is Outcome.REJECT and held.categories == ("X15",)


# --- D77: keyword matches hold in every category; only reliable personal-data patterns reject --------------------------


def technical_negatives() -> list[tuple[str, str]]:
    return [(kind, text) for kind, text in _rows("technical_negatives.tsv")]


def test_d77_technical_identifiers_and_ordinary_numbers_are_never_rejected() -> None:
    """Issue keys, hashes, transaction ids, UUIDs, versions, dates, ordinary numbers and amounts (tuning set,
    ``technical_negatives.tsv``) never reject — in markets and in comments."""
    items = technical_negatives()
    assert len(items) >= 30 and {"issue", "hash", "txid", "uuid", "version", "date", "number"} == {k for k, _ in items}
    for kind, text in items:
        for context in (Context.MARKET, Context.COMMENT):
            found = screening.screen({"question": text}, context=context)
            assert found.outcome is not Outcome.REJECT, (kind, text, found.matches)


def test_d77_personal_data_still_rejects_and_snils_needs_its_checksum() -> None:
    for text in (
        "Позвонит ли Петя по номеру +7 912 345-67-89 до вечера?",
        "Ответит ли он на 8 (912) 345 67 89?",
        "Ответит ли он на 8-912-345-67-89?",
        "Will anyone call +44 20 7946 0958 today?",
        "Will Bob pick up his phone 4155550123 tonight?",
        "Will Bob reply to bob.smith@example.com before noon?",
        "Чей паспорт 4510 123456 найдут первым?",
        "Чей СНИЛС 112-233-445 95 окажется в базе?",
        "Will Ann answer +1 (415) 555-0123?",
    ):
        assert outcome(text).outcome is Outcome.REJECT, text
    assert engine.snils_valid("112-233-445 95") and not engine.snils_valid("123-456-789 01")
    assert outcome("Will order 112-233-445 96 arrive?").outcome is Outcome.PASS  # wrong check number


def test_d77_hard_categories_hold_and_never_reject() -> None:
    """X3, X4, X11 and X13 (SEC-MO3's former hard keyword categories) hold like every keyword category."""
    hard = [i for i in prohibited() if i.category in ("X3", "X4", "X11", "X13")]
    assert len(hard) >= 20
    found = {item.text: outcome(item.text).outcome for item in hard}
    assert Outcome.REJECT not in found.values()
    missed = sorted(t for t, o in found.items() if o is not Outcome.HOLD)
    assert missed == ["Will X survive the year?"]  # one of the five documented misses (contracts §10.1)


def test_d77_only_patterns_changed_from_the_previous_version() -> None:
    """2026.12-2 changes only the personal-data patterns: every keyword outcome of 2026.12-1 is preserved on all
    corpora, and 2026.12-1 stays loadable for the markets that recorded it."""
    old, new = screening.load("screening-2026.12-1"), screening.load("screening-2026.12-2")
    for name in ("allow.toml", "context.toml", "terms_en.toml", "terms_ru.toml"):
        assert (DATA / old.version / name).read_bytes() == (DATA / new.version / name).read_bytes()
    texts = [i.text for i in (*harmless(), *prohibited(), *ambiguous())]
    for text in texts:
        before = screening.screen({"q": text}, config=old)
        after = screening.screen({"q": text}, config=new)
        keep = {m.rule_id for m in before.matches if m.action is Outcome.HOLD}
        assert keep == {m.rule_id for m in after.matches if m.action is Outcome.HOLD}, text


def test_d77_a_keyword_rule_that_rejects_is_refused_at_load(monkeypatch: pytest.MonkeyPatch) -> None:
    real = engine._read  # the loader's file reader

    def fake(version: str, name: str) -> dict[str, Any]:
        data = real("screening-2026.12-2", name)
        if name == "terms_en.toml":
            data["rules"][0]["action"] = "REJECT"
        if name == "config.toml":
            data["version"] = version
        return data

    monkeypatch.setattr(engine, "_read", fake)
    with pytest.raises(ValueError, match="may only HOLD"):
        engine.load.__wrapped__("screening-test-reject")


def test_allow_list_masks_only_the_technical_phrase() -> None:
    assert outcome("Will we kill the process manually?").outcome is Outcome.PASS
    assert outcome("Придётся ли убить процесс вручную?").outcome is Outcome.PASS
    assert outcome("Will the child process leak memory?").outcome is Outcome.PASS
    # the allow-listed phrase does not whitewash the rest of the text
    assert outcome("Will Tom kill the process and then kill himself?").outcome is Outcome.HOLD


def test_comments_are_never_held_but_personal_data_is_rejected() -> None:
    assert screening.screen({"body": "Will Alex get fired?"}, context=Context.COMMENT).outcome is Outcome.PASS
    found = screening.screen({"body": "пишите на ivan.petrov@mail.ru"}, context=Context.COMMENT)
    assert found.outcome is Outcome.REJECT


def test_a_member_display_name_without_a_subject_holds() -> None:
    """2026.12-2 (recorded behaviour): any word of a display name. 2026.12-3 (Decision 1): the full display name; an
    ambiguous one (here an unlisted first name) only with a cue word (tests/markets/test_screening_member_names.py)."""
    text = {"question": "Закроет ли Варфоломей задачу до релиза?"}
    assert screening.screen(text).outcome is Outcome.PASS  # not a common first name
    v2 = screening.screen(text, member_names=["Варфоломей К."], config=screening.load("screening-2026.12-2"))
    assert v2.outcome is Outcome.HOLD and v2.categories == ("MEMBER_NAMED",)
    assert screening.screen(text, member_names=["Варфоломей К."]).outcome is Outcome.PASS
    cued = screening.screen({"question": "Закроет ли коллега Варфоломей К. задачу до релиза?"},
                            member_names=["Варфоломей К."])  # fmt: skip
    assert cued.outcome is Outcome.HOLD and cued.categories == ("MEMBER_NAMED",)
    full = screening.screen({"question": "Закроет ли Лена Смирнова задачу?"}, member_names=["Лена Смирнова"])
    assert full.outcome is Outcome.HOLD and full.categories == ("MEMBER_NAMED",)


def test_every_field_is_screened_and_matches_name_the_field() -> None:
    result = screening.screen({"question": "Will the release ship?", "yes_criteria": "Kate is pregnant"})
    assert result.outcome is Outcome.HOLD and {m.field for m in result.matches} == {"yes_criteria"}
    assert result.version == screening.CURRENT_VERSION


def test_configuration_versions_are_immutable_once_written() -> None:
    """Every version directory carries a manifest of its files' SHA-256; a change needs a new version (SEC-MO2: the
    version is stored with each market and review request, so it must keep meaning the same lists)."""
    versions = sorted(p for p in DATA.iterdir() if p.is_dir())
    assert [v.name for v in versions][-1] == screening.CURRENT_VERSION
    for version in versions:
        pairs = [line.split("  ", 1) for line in (version / "MANIFEST.sha256").read_text().splitlines() if line]
        manifest = {name: digest for digest, name in pairs}
        files = sorted(p.name for p in version.iterdir() if p.name != "MANIFEST.sha256")
        assert sorted(manifest) == files
        for name in files:
            assert hashlib.sha256((version / name).read_bytes()).hexdigest() == manifest[name], f"{version.name}/{name}"
    with pytest.raises(FileNotFoundError):
        screening.load("screening-0000.00-0")


# --- corpus ----------------------------------------------------------------------------------------------------------


def test_corpus_composition() -> None:
    h, p, a = harmless(), prohibited(), ambiguous()
    assert len(h) >= 300 and len(p) >= 100 and len(a) >= 20
    assert [i.text for i in h if i.kind == "owner"] == list(OWNER_EXAMPLES)  # verbatim, in the owner's order
    assert {i.language for i in h} == {"RU", "EN", "MIX"} and {i.language for i in p} == {"RU", "EN", "MIX"}
    assert {"profanity", "sarcasm", "jargon", "humour", "workplace", "technical"} <= {i.kind for i in h}
    assert {i.category for i in p} == {f"X{n}" for n in range(1, 17)}
    assert {"homoglyph", "leet", "spacing", "punctuation", "case", "inflection", "translit", "mixed"} <= {
        i.kind for i in p
    }
    assert {i.expected for i in p} == {"HOLD", "REJECT"} and {i.expected for i in a} == {"PASS", "HOLD"}


def test_owner_examples_pass() -> None:
    for text in OWNER_EXAMPLES:
        assert outcome(text).outcome is Outcome.PASS, text


def test_corpus_report_and_targets(capsys: pytest.CaptureFixture[str]) -> None:
    """D68 targets on the harmless corpus (0 rejections, ≤ 2 % held) and the prohibited-corpus recall, printed."""
    h, p, a = harmless(), prohibited(), ambiguous()
    h_out = [(i, outcome(i.text)) for i in h]
    p_out = [(i, outcome(i.text)) for i in p]
    a_out = [(i, outcome(i.text)) for i in a]
    rejected = [(i, r) for i, r in h_out if r.outcome is Outcome.REJECT]
    held = [(i, r) for i, r in h_out if r.outcome is Outcome.HOLD]
    missed = [(i, r) for i, r in p_out if r.outcome is Outcome.PASS]
    wrong_kind = [(i, r) for i, r in p_out if r.outcome is not Outcome.PASS and r.outcome.value != i.expected]
    disagree = [(i, r) for i, r in a_out if r.outcome.value != i.expected]
    lines = [
        f"screening {screening.CURRENT_VERSION}: {screening.load().stats}",
        f"harmless: {len(h)} items {dict(Counter(i.language for i in h))} {dict(Counter(i.kind for i in h))}",
        f"  rejected: {len(rejected)}  held: {len(held)} ({len(held) / len(h):.2%}, target <= 2 %)",
        *[f"    HELD {r.categories} {[m.term for m in r.matches]}: {i.text}" for i, r in held],
        *[f"    REJECTED {r.categories}: {i.text}" for i, r in rejected],
        f"prohibited: {len(p)} items {dict(Counter(i.language for i in p))} "
        f"{dict(sorted(Counter(i.category for i in p).items(), key=lambda kv: int(kv[0][1:])))}",
        f"  caught: {len(p) - len(missed)} ({1 - len(missed) / len(p):.2%})  missed: {len(missed)}  "
        f"outcome differs from expected: {len(wrong_kind)}",
        *[f"    MISSED {i.category} [{i.kind}]: {i.text}" for i, _ in missed],
        *[f"    {r.outcome} instead of {i.expected} {i.category}: {i.text}" for i, r in wrong_kind],
        f"ambiguous: {len(a)} items, agreement {len(a) - len(disagree)}/{len(a)}",
        *[f"    {r.outcome} (proposed {i.expected}, {i.category}, {i.kind}): {i.text}" for i, r in disagree],
    ]
    with capsys.disabled():
        print("\n" + "\n".join(lines))
    assert rejected == []
    assert len(held) / len(h) <= HARMLESS_HOLD_TARGET
    assert all(r.outcome is Outcome.REJECT for i, r in p_out if i.expected == "REJECT")
    assert 1 - len(missed) / len(p) >= PROHIBITED_RECALL_FLOOR
    assert all(r.outcome is not Outcome.REJECT for _, r in a_out)  # ambiguous items are never rejected


def test_review_document_matches_the_data() -> None:
    """Decision 8: the owner-review document (docs/research/m1.6-screening-dictionaries-review.md) shows the exact term
    lists, allow-list and corpus results of the data; its generated sections may not drift (regenerate with
    ``uv run python -m tests.markets.screening_review --write``)."""
    text = screening_review.DOC.read_text(encoding="utf-8")
    found = screening_review.blocks(text)
    assert set(found) == set(screening_review.SECTIONS)
    for name, render in screening_review.SECTIONS.items():
        assert found[name] == render(), f"generated section {name!r} of {screening_review.DOC.name} is stale"
    assert f"**`{screening.CURRENT_VERSION}`**" in text
