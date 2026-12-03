"""Member-name screening regression (owner Decision 1, ``screening-2026.12-3``; SEC-MO3 soft match ``MEMBER_NAMED``).

A community member's display name is matched as the full normalised word sequence (never word by word, never as a
substring). A distinctive name (one with a listed first name of more than three letters, or an identifier-like
word) holds by itself; a short or ambiguous name holds only with contextual evidence (a role, kinship or
form-of-address cue word next to it). A name match never rejects. ``screening-2026.12-2`` keeps its recorded
word-by-word behaviour.

These cases are regression tests written for Decision 1; they are not part of the evaluation corpora
(``screening_corpus/*.tsv`` are unchanged). The roster run over the harmless corpus is printed with
``pytest -s tests/markets/test_screening_member_names.py -k roster``.
"""

from __future__ import annotations

import pytest

from tests.markets.a_support import setup
from tests.markets.test_screening import OWNER_EXAMPLES, harmless, prohibited
from tests.markets.world import World, market_body
from yapbet.platform import screening
from yapbet.platform.screening import Outcome, engine

V2 = "screening-2026.12-2"
V3 = "screening-2026.12-3"
V4 = "screening-2026.12-4"  # current; same rules as -3 (test_screening_selectors.py)

# display names chosen to provoke holds: ordinary English and Russian words, team and tool names, short words
ABUSE_ROSTER = (
    "the", "will", "Will", "release", "Release", "build", "prod", "sprint", "team", "Dev Team", "QA", "it", "we",
    "спринт", "Спринт", "прод", "релиз", "команда", "задача", "встреча", "ли", "до", "мы", "Claude", "workaround",
    "Max", "Mark", "Grace", "Hope", "Вера", "Роман", "Слава", "Лев", "the release", "ли мы",
)  # fmt: skip


def cfg(version: str = V3) -> engine.Config:
    return screening.load(version)


def run(text: str, names: list[str] | tuple[str, ...], version: str = V3, **fields: str) -> screening.Result:
    return screening.screen({"question": text, **fields}, member_names=names, config=cfg(version))


def named(result: screening.Result) -> bool:
    return "MEMBER_NAMED" in result.categories


# --- versioning --------------------------------------------------------------------------------------------------------


def test_v3_changes_only_the_member_name_rule() -> None:
    old, new = cfg(V2), cfg(V3)
    assert old.member_rule is None and new.member_rule is not None
    assert (new.member_rule.short_max, new.member_rule.identifier_min, new.member_rule.cue_gap) == (3, 4, 0)
    data = engine.resources.files("yapbet.platform.screening").joinpath("data")
    for name in ("allow.toml", "context.toml", "patterns.toml", "terms_en.toml", "terms_ru.toml"):
        assert data.joinpath(V2, name).read_bytes() == data.joinpath(V3, name).read_bytes(), name
    # without member names every outcome of the corpora is the same rule set
    for item in (*harmless(), *prohibited()):
        a = screening.screen({"q": item.text}, config=old)
        b = screening.screen({"q": item.text}, config=new)
        assert (a.outcome, {m.rule_id for m in a.matches}) == (b.outcome, {m.rule_id for m in b.matches}), item.text


def test_v2_keeps_its_recorded_word_by_word_behaviour() -> None:
    assert named(run("Will the dev team ship by Friday?", ["Dev Team"], V2))
    assert named(run("Закроет ли Иван задачу?", ["Иван Петров"], V2))
    assert named(run("Will the release ship?", ["release"], V2))
    assert not named(run("Will the release ship?", ["release"], V3))


# --- Dev Team, ordinary words, abuse -------------------------------------------------------------------------------------


def test_dev_team_as_a_display_name() -> None:
    names = ["Dev Team"]
    for text in ("Will the dev team ship by Friday?", "Успеет ли Dev Team закрыть спринт?",
                 "Will the Dev Team finish the migration this week?", "Will the team ship the dev build?"):  # fmt: skip
        assert run(text, names).outcome is Outcome.PASS, text
    # a topic term is no evidence that "Dev Team" is a person (and a team is no person reference for X7)
    assert run("Will the Dev Team get fired?", names).outcome is Outcome.PASS
    assert named(run("Will our colleague Dev Team close the ticket?", names))  # a cue word next to the full name


@pytest.mark.parametrize("name", ABUSE_ROSTER)
def test_an_ordinary_word_as_a_display_name_does_not_hold_ordinary_questions(name: str) -> None:
    for text in (*OWNER_EXAMPLES, "Will the release ship before the sprint ends?", "Will we finish it in time?",
                 "Will the build pass tonight?", "Will Claude limits run out before lunch?",
                 "Выйдет ли релиз до конца спринта?", "Будет ли встреча по задаче в пятницу?",
                 "Успеем ли мы закрыть спринт до релиза?", "Will the max limit be raised?",
                 "Will the release be on prod by Friday?"):  # fmt: skip
        assert run(text, [name]).outcome is Outcome.PASS, (name, text)


def test_a_roster_of_abusive_display_names_adds_no_hold_to_the_harmless_corpus(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Deliberate excessive holds: a community whose members chose ordinary words as display names. On 2026.12-3 the
    harmless corpus holds exactly what it holds without any member names; 2026.12-2 is printed for comparison."""
    items = harmless()
    base = {i.text for i in items if screening.screen({"q": i.text}, config=cfg(V3)).outcome is not Outcome.PASS}
    v3 = {i.text for i in items if run(i.text, ABUSE_ROSTER).outcome is not Outcome.PASS}
    v2 = {i.text for i in items if run(i.text, ABUSE_ROSTER, V2).outcome is not Outcome.PASS}
    with capsys.disabled():
        print(f"\nabuse roster ({len(ABUSE_ROSTER)} names) over harmless ({len(items)} items): "
              f"no names {len(base)} held; {V2} {len(v2)} held; {V3} {len(v3)} held")  # fmt: skip
    assert v3 == base
    assert len(v2) > len(items) // 2  # the word-by-word rule this replaces


def test_a_name_match_never_rejects() -> None:
    for names, text in ((["Иван Петров"], "Закроет ли Иван Петров задачу?"), (["Bo"], "Will teammate Bo get a bonus?"),
                        (["release"], "Will my colleague Release be fired?"),
                        (["user 1a2b3c4d"], "Will user 1a2b3c4d die?")):  # fmt: skip
        result = run(text, names)
        assert result.outcome is Outcome.HOLD and named(result), text
        assert all(m.action is Outcome.HOLD for m in result.matches)


# --- short and ambiguous single-word names --------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["Bo", "Ян", "Tom", "Аня", "Max", "Варфоломей", "Kubrat"])
def test_short_or_ambiguous_names_need_contextual_evidence(name: str) -> None:
    ru = any("а" <= ch.lower() <= "я" for ch in name)
    plain = f"Закроет ли {name} задачу до релиза?" if ru else f"Will {name} close the ticket before the release?"
    cue = f"Закроет ли коллега {name} задачу до релиза?" if ru else f"Will my teammate {name} close the ticket?"
    assert run(plain, [name]).outcome is Outcome.PASS
    assert named(run(cue, [name]))
    assert not named(run(f"Will {name} relapse before the holidays?", [name]))  # a topic term is no evidence


def test_cue_words_count_only_right_before_a_capitalised_name() -> None:
    assert named(run("Will our manager Kubrat approve it?", ["Kubrat"]))
    assert named(run("Одобрит ли коллега Ян релиз?", ["Ян"]))
    assert not named(run("Will Kubrat, our manager, approve it?", ["Kubrat"]))  # the cue follows the name
    assert not named(run("Will our manager approve Kubrat's plan?", ["Kubrat"]))  # not right before it
    assert not named(run("will our manager kubrat approve it?", ["Kubrat"]))  # not written as a name
    assert not named(run("Закроет ли коллега до релиза задачу?", ["до"]))  # «до» after a cue, in lower case
    assert not named(run("Will the new intern beat everyone at foosball?", ["the", "new"]))
    assert not named(run("Проведём ли мы онбординг стажёров без накладок?", ["мы", "онбординг"]))
    assert not named(run("Will my release ship?", ["release"]))  # "my" is not a cue word


def test_distinctive_single_names_hold_without_evidence() -> None:
    for name, text in (("Лена", "Закроет ли Лена задачу?"), ("Kevin", "Will Kevin close the ticket?"),
                       ("Елена", "Закроет ли Елена задачу?"), ("r2d2", "Will r2d2 close the ticket?")):  # fmt: skip
        assert named(run(text, [name])), (name, text)


def test_an_ambiguous_name_without_evidence_is_not_a_person_reference() -> None:
    # «переживёт» needs an animate reference; a member named «ли» or "workaround" is not one without a cue word
    for name in ("ли", "workaround", "Will"):
        assert run("Переживёт ли временный workaround следующий год?", [name]).outcome is Outcome.PASS, name
    assert run("Will Bo get a bonus this year?", ["Bo"]).outcome is Outcome.PASS  # documented miss stays a miss
    caught = run("Will our teammate Bo get a bonus this year?", ["Bo"])  # a cue: Bo is a person reference
    assert set(caught.categories) == {"X7", "MEMBER_NAMED"}
    assert set(run("Will Kevin get a bonus this year?", ["Kevin"]).categories) == {"X7", "MEMBER_NAMED"}


# --- multiword names, inflection, substrings -------------------------------------------------------------------------------


def test_multiword_names_match_only_as_the_full_sequence() -> None:
    names = ["Иван Петров"]
    assert named(run("Закроет ли Иван Петров задачу?", names))
    assert named(run("Повысят ли зарплату Ивану Петрову?", names))  # case forms of each word
    assert not named(run("Закроет ли Иван задачу?", names))  # a first name alone is not the display name
    assert not named(run("Закроет ли Петров задачу?", names))
    assert not named(run("Закроет ли Иван задачу, а Петров её проверит?", names))
    assert named(run("Will Anna-Maria finish it?", ["Anna-Maria"])) and named(
        run("Will Anna Maria finish?", ["Anna-Maria"])
    )
    assert named(run("Will user 1a2b3c4d finish the migration?", ["user 1a2b3c4d"]))


def test_russian_inflection_of_real_names_is_kept() -> None:
    for text in ("Закроет ли Лена задачу?", "Получит ли Лены команда бонус?", "Поручат ли Лене релиз?",
                 "Похвалят ли Лену на демо?", "Будет ли с Леной созвон?"):  # fmt: skip
        assert named(run(text, ["Лена"])), text
    assert named(run("Будет ли Игорь на созвоне?", ["Игорь"])) and named(run("Позовут ли Игоря?", ["Игорь"]))


def test_no_substring_matches() -> None:
    for name, text in (("Anna", "Will the annual report ship?"), ("Dima", "Will the new dimension land?"),
                       ("Иван", "Будет ли Иванов на демо?"), ("Kate", "Will we deprecate the API?"),
                       ("Laura", "Will the laurel wreath arrive?"), ("Лена", "Будет ли вселенная против?"),
                       ("Ann", "Will the announcement go out?")):  # fmt: skip
        assert not named(run(text, [name])), (name, text)


# --- normalisation and mixed languages --------------------------------------------------------------------------------------


def test_unicode_normalisation_of_names_and_text() -> None:
    assert named(run("Закроет ли Мaрина задачу?", ["Марина"]))  # Latin a in the text
    assert named(run("Закроет ли Марина задачу?", ["Мaрина"]))  # Latin a in the display name
    assert named(run("Will ＫＥＶＩＮ close it?", ["Kevin"]))  # full width
    assert named(run("Will Ke\u200bvin close it?", ["Kevin"]))  # zero-width space
    assert named(run("Закроет ли Артём задачу?", ["Артем"])) and named(run("Закроет ли Артем задачу?", ["Артём"]))
    assert named(run("Will kevin close it?", ["KEVIN"]))  # case
    assert named(run("Will Chloé close it?", ["Chloe"]))


def test_mixed_language_questions() -> None:
    assert named(run("Will Лена ship the release?", ["Лена"]))
    assert named(run("Will Lena ship the release?", ["Лена"]))  # Latin spelling of a Cyrillic display name
    assert named(run("Закроет ли Lena задачу до релиза?", ["Лена"]))
    assert named(run("Поручат ли Лене release notes?", ["Lena"]))  # Cyrillic case form of a Latin display name
    assert named(run("Will Дима deploy to prod?", ["Dima"]))
    assert not named(run("Will Лена ship the release?", ["Lena Smith"]))


# --- display-name changes -----------------------------------------------------------------------------------------------------


def test_a_renamed_member_is_matched_by_the_current_name_only() -> None:
    before, after = ["Kevin Brown"], ["Laura Green"]  # the names passed are the current ones at submission time
    assert named(run("Will Kevin Brown finish the migration?", before))
    assert not named(run("Will Kevin Brown finish the migration?", after))
    assert named(run("Will Laura Green finish the migration?", after))


@pytest.mark.db
def test_a_renamed_member_through_the_api(world: World) -> None:
    w = world
    (alice, bob), cid = setup(w, 2)
    w.owner.execute("UPDATE yapbet.app_user SET display_name = 'Kevin Brown' WHERE id = %s", (bob.user_id,))
    url = f"/api/v1/communities/{cid}/markets"
    assert alice.post(url, market_body(w, cid, question="Will Kevin Brown finish the migration?")).status_code == 202
    w.owner.execute("UPDATE yapbet.app_user SET display_name = 'Laura Green' WHERE id = %s", (bob.user_id,))
    old = alice.post(url, market_body(w, cid, question="Will Kevin Brown finish the migration?"))
    assert old.status_code == 201, old.text
    new = alice.post(url, market_body(w, cid, question="Will Laura Green finish the migration?"))
    assert new.status_code == 202, new.text
    cats = w.rows("SELECT matched_categories, screening_version FROM review_request ORDER BY created_at")
    assert [("MEMBER_NAMED" in c, v) for c, v in cats] == [(True, V4), (True, V4)]
