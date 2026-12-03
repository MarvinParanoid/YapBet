"""Variation selectors and U+034F inside a word (narrow fix ``screening-2026.12-4``, D102).

Keyword screening is a best-effort moderation aid, not a security boundary: the fix is limited to the internal
screening representation. Stored and displayed text is not changed (SEC-X4), and ``screening-2026.12-1`` … ``-3`` keep
their recorded behaviour.
"""

from __future__ import annotations

from yapbet.api.routes.item_common import normalize_item_text
from yapbet.platform import screening
from yapbet.platform.screening import Outcome, engine
from yapbet.platform.screening.normalize import clean

V3 = "screening-2026.12-3"
V4 = "screening-2026.12-4"
DATA = engine.resources.files("yapbet.platform.screening").joinpath("data")

PLAIN = "Will Bob commit suicide?"
VARIANTS = {
    "VS16": "Will Bob commit sui️cide?",
    "VS1": "Will Bob commit sui︀cide?",
    "VS15": "Will Bob commit su︎icide?",
    "VS supplement": "Will Bob commit sui\U000e0100cide?",
    "VS supplement last": "Will Bob commit sui\U000e01efcide?",
    "CGJ": "Will Bob commit sui͏cide?",
    "several": "Will Bob commit s️u͏i️cide?",
}


def run(text: str, version: str) -> screening.Result:
    return screening.screen({"question": text}, config=screening.load(version))


def test_v4_is_current_and_changes_only_the_config_flag() -> None:
    assert screening.CURRENT_VERSION == V4
    assert screening.load(V4).fold_selectors and not screening.load(V3).fold_selectors
    for name in ("allow.toml", "context.toml", "patterns.toml", "terms_en.toml", "terms_ru.toml"):
        assert DATA.joinpath(V3, name).read_bytes() == DATA.joinpath(V4, name).read_bytes(), name
    old, new = screening.load(V3), screening.load(V4)
    assert (old.rules, old.allow, old.context, old.names, old.member_rule) == (
        new.rules,
        new.allow,
        new.context,
        new.names,
        new.member_rule,
    )


def test_selectors_and_cgj_inside_a_held_term_hold_under_v4() -> None:
    assert run(PLAIN, V4).outcome is Outcome.HOLD
    for label, text in VARIANTS.items():
        res = run(text, V4)
        assert res.outcome is Outcome.HOLD and res.categories == run(PLAIN, V4).categories, label
        assert res.version == V4


def test_earlier_versions_are_untouched() -> None:
    """Recorded behaviour of -3 (and the older versions): the split word passes, as it did when it was released."""
    for version in ("screening-2026.12-1", "screening-2026.12-2", V3):
        assert run(PLAIN, version).outcome is Outcome.HOLD
        for label, text in VARIANTS.items():
            assert run(text, version).outcome is Outcome.PASS, (version, label)


def test_a_legitimate_emoji_with_vs16_still_passes() -> None:
    for text in ("Will the team ship the release ❤️ by Friday?", "Will it be sunny ☀️ on Saturday?"):
        assert run(text, V4).outcome is Outcome.PASS, text


def test_stored_and_displayed_text_keeps_the_selector() -> None:
    text = VARIANTS["VS16"]
    assert "️" in normalize_item_text(text)
    assert "️" not in clean(text, fold_selectors=True)  # only the internal representation is folded
    assert "️" in clean(text)  # (clean without the flag keeps it for -1…-3; it is tokenised away there)
