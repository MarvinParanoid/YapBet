"""SEC-X4 item-text normalisation (owner decision 4 of the M1.6 acceptance): the exact character classes of
``item_common.normalize_item_text`` — bidi spoofing, invisible characters, multi-line text, multilingual text and
emoji sequences — and the proof that a subject market's stored text, consent-draft hash input, committed rules record
and API output are the same normalised content, normalised before screening. Display names keep refusing (M1.5)."""

from __future__ import annotations

import unicodedata
from typing import Any
from uuid import UUID

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from yapbet_canonical import record_hash

from tests.markets.a_support import consent, create, draft_hash, problem, setup, subject_market
from tests.markets.world import World
from yapbet.api.routes.item_common import normalize_item_text as norm
from yapbet.markets import declarations, drafts, lifecycle
from yapbet.markets.core import get

# --- the classes, unit level ------------------------------------------------------------------------------------------

FAMILY = "\U0001f468\u200d\U0001f469\u200d\U0001f467"  # ZWJ sequence
RAINBOW = "\U0001f3f3\ufe0f\u200d\U0001f308"  # VS16 + ZWJ
THUMB = "\U0001f44d\U0001f3fd"  # skin-tone modifier
SCOTLAND = "\U0001f3f4\U000e0067\U000e0062\U000e0073\U000e0063\U000e0074\U000e007f"  # emoji tag sequence
KEYCAP = "1\ufe0f⃣"
PERSIAN = "می\u200cخواهم"  # ZWNJ inside a Persian word
HINDI = "क\u094d\u200dष"  # ZWJ in Devanagari
HEBREW_MIXED = "שלום 2026\u200f!"  # RLM after a number in RTL text
ARABIC = "مرحبا\u061c 5"  # ALM
KANJI_IVS = "葛\U000e0100"  # an ideographic variation sequence
JAPANESE = "日本語のテキスト"
RUSSIAN = "Ёлка и йод"


@pytest.mark.parametrize(
    "kept",
    [FAMILY, RAINBOW, THUMB, SCOTLAND, KEYCAP, PERSIAN, HINDI, HEBREW_MIXED, ARABIC, KANJI_IVS, JAPANESE, RUSSIAN,
     "\u0600١٢", "a\tb", "line one\nline two\n\nline four", "non\u00a0breaking\u2009thin", "café"],
)  # fmt: skip
def test_legitimate_formatting_scripts_and_emoji_are_kept(kept: str) -> None:
    assert norm(kept) == unicodedata.normalize("NFC", kept)


@pytest.mark.parametrize(
    ("dirty", "clean"),
    [
        # bidi spoofing: embeddings, overrides, isolates (the "invoice exe.txt" trick)
        ("invoice\u202etxt.exe", "invoicetxt.exe"),
        ("a\u202ab\u202bc\u202cd\u202de", "abcde"),
        ("\u2066x\u2067y\u2068z\u2069", "xyz"),
        # invisible characters
        ("ar\u200brest", "arrest"),
        ("ar\u2060rest", "arrest"),
        ("\ufeffstart", "start"),
        ("soft\u00adhyphen", "softhyphen"),
        ("mon\u180egolian", "mongolian"),
        ("f\u2061(x)\u2062y\u2063z\u2064", "f(x)yz"),
        ("dep\u206a\u206b\u206c\u206d\u206e\u206frecated", "deprecated"),
        ("an\ufff9no\ufffata\ufffbtion", "annotation"),
        ("blank\u3164filler\uffa0", "blankfiller"),
        # orphan tag characters (hidden ASCII) and the language tag; a valid flag survives
        ("hi\U000e0001\U000e0069\U000e0067\U000e006e\U000e006f\U000e0072\U000e0065", "hi"),
        (SCOTLAND + "\U000e0041", SCOTLAND),
        ("\U0001f3f4\U000e0041\U000e0042\U000e007f", "\U0001f3f4"),
        # runs of variation selectors (data smuggling) collapse to the first one
        ("\U0001f600\ufe0f\ufe0e\ufe01" + "\U000e0101" * 20, "\U0001f600\ufe0f"),
        # control characters; line breaks unified
        ("bell\x07esc\x1bnul\x00del\x7f", "bellescnuldel"),
        ("one\r\ntwo\rthree\x85four\u2028five\u2029six", "one\ntwo\nthree\nfour\nfive\nsix"),
        # NFC
        ("cafe\u0301", "café"),
        ("cafe\u200b\u0301", "café"),  # stripping first, then NFC composes
    ],
)
def test_stripped_classes(dirty: str, clean: str) -> None:
    assert norm(dirty) == clean


@settings(max_examples=400, deadline=None)
@given(st.text(alphabet=st.characters(codec=None, exclude_categories=("Cs",)), max_size=60))
def test_normalisation_is_idempotent_and_leaves_no_stripped_class(text: str) -> None:
    once = norm(text)
    assert norm(once) == once
    assert unicodedata.is_normalized("NFC", once)
    assert not any(unicodedata.category(ch) == "Cc" and ch not in "\n\t" for ch in once)
    assert not any(0x202A <= ord(ch) <= 0x202E or 0x2066 <= ord(ch) <= 0x2069 for ch in once)
    assert not any(ch in "\u200b\u2060\ufeff\u00ad\u180e\u3164\uffa0\r\u0085\u2028\u2029" for ch in once)


# --- API: every item text, and the consent/commitment binding ---------------------------------------------------------

DIRTY_Q = "Will Bob\u202e's team\u200b ship the 🏴\U000e0067\U000e0062\U000e0065\U000e006e\U000e0067\U000e007f build?"
CLEAN_Q = "Will Bob's team ship the 🏴\U000e0067\U000e0062\U000e0065\U000e006e\U000e0067\U000e007f build?"
DIRTY_Y = "Line one\r\nשלום\u200f \u2066x\u2069 " + FAMILY + "\u2028" + PERSIAN + "\x07"
CLEAN_Y = "Line one\nשלום\u200f x " + FAMILY + "\n" + PERSIAN
DIRTY_S = "Release\ufeff notes\U000e0041\U000e0042 " + RAINBOW + "\ufe0f\ufe0f"
CLEAN_S = "Release notes " + RAINBOW + "\ufe0f"  # the run of two collapses to one


@pytest.mark.db
def test_subject_market_stored_hashed_consented_committed_and_returned_text_is_one_normalised_content(
    world: World,
) -> None:
    w = world
    (alice, bob, carol, _dave), cid = setup(w)
    data = subject_market(w, cid, alice, bob, question=DIRTY_Q, yes_criteria=DIRTY_Y, source=DIRTY_S)
    mid = UUID(data["market_id"])
    expected = (CLEAN_Q, CLEAN_Y, CLEAN_S)
    # what the creator gets back and what the subject reads before consenting
    assert (data["question"], data["rules"]["yes_criteria"], data["rules"]["source"]) == expected
    seen = bob.get(f"/api/v1/markets/{mid}").json()["data"]
    assert (seen["question"], seen["rules"]["yes_criteria"], seen["rules"]["source"]) == expected
    # the stored draft is the same text, and the draft hash is computed over exactly that text
    stored = w.rows("SELECT question, yes_means, source_text, version FROM market_draft WHERE market_id = %s", mid)
    assert [tuple(r[:3]) for r in stored] == [expected]
    with w.tx() as tx:
        m = get(tx, mid)
        assert m is not None
        terms = lifecycle._terms(m, int(stored[0][3]), expected, declarations.Value.NO)
    assert drafts.draft_hash(terms).hex() == seen["consent_draft"]["draft_hash"] == draft_hash(w, str(mid))
    # consent to that hash opens the market; the committed rules record holds byte-identical text
    r = consent(bob, str(mid), seen["consent_draft"]["draft_hash"])
    assert r.status_code == 200, r.text
    rules = w.rows(
        "SELECT question, yes_means, source_text, salt, commitment_hash FROM market_rules WHERE market_id = %s", mid
    )
    assert [tuple(x[:3]) for x in rules] == [expected]
    opened_at = w.scalar("SELECT opened_at FROM market WHERE id = %s", mid)
    with w.tx() as tx:
        m = get(tx, mid)
        assert m is not None
        record = lifecycle._rules_record(tx, w.ctx, m, expected, subject_consented_at=opened_at, opened_at=opened_at,
                                         salt=bytes(rules[0][3]))  # fmt: skip
    assert (record["question"], record["yes_means"], record["source"]) == expected
    assert record_hash(record) == bytes(rules[0][4])
    # what every member reads after opening is the consented text
    shown = carol.get(f"/api/v1/markets/{mid}").json()["data"]
    assert (shown["question"], shown["rules"]["yes_criteria"], shown["rules"]["source"]) == expected
    for text in expected:
        assert text.encode() == norm(text).encode()


@pytest.mark.db
def test_comments_clarifications_and_reasons_keep_multiline_multilingual_and_emoji(world: World) -> None:
    w = world
    (alice, *_), cid = setup(w, 2)
    r = create(alice, w, cid)
    assert r.status_code == 201, r.text
    mid = r.json()["data"]["market_id"]
    text = "Привет 👋🏽\n" + PERSIAN + " · " + HEBREW_MIXED + "\n\t" + FAMILY + " " + SCOTLAND + " " + KEYCAP
    k = alice.post(f"/api/v1/markets/{mid}/comments", {"text": text + "\u202e\u200b"})
    assert k.status_code == 201 and k.json()["data"]["text"] == text, k.text
    assert w.scalar("SELECT body FROM market_comment WHERE id = %s", UUID(k.json()["data"]["comment_id"])) == text
    c = alice.post(f"/api/v1/markets/{mid}/clarifications", {"text": "\u2067" + ARABIC + "\u2069\r\n" + JAPANESE})
    assert c.status_code == 201 and c.json()["data"]["text"] == ARABIC + "\n" + JAPANESE, c.text


@pytest.mark.db
def test_screening_sees_the_normalised_text(world: World) -> None:
    """Normalised before screening: a held term split by stripped invisible characters is still held."""
    w = world
    (alice, *_), cid = setup(w, 4)
    plain = create(alice, w, cid, question="Will Ivan be arrested this year?")
    hidden = create(alice, w, cid, question="Will Ivan be ar\u200bres\u2060ted\u00ad this year?\u202e")
    assert plain.status_code == hidden.status_code == 202, (plain.text, hidden.text)


@pytest.mark.db
def test_display_names_keep_refusing_control_and_bidi_characters(world: World) -> None:
    w = world
    (alice, *_), _cid = setup(w, 2)
    for bad in ("Al\u202eice", "Al\u2066ice", "Al\x07ice"):
        body: Any = problem(alice.client.patch("/api/v1/users/me", json={"display_name": bad},
                                               headers=alice.session.write_headers()), 400, "VALIDATION_FAILED")  # fmt: skip
        assert body["errors"][0]["pointer"] == "/display_name"
