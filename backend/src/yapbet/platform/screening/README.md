# Topic screening (SEC-MO1…MO5, D6, D68, D77, D78)

Status: the corpus results are provisionally accepted (owner Decision 8). Final acceptance of the exact RU/EN term
lists is pending owner review. The review material is
[m1.6-screening-dictionaries-review.md](../../../../../docs/research/m1.6-screening-dictionaries-review.md); a test keeps
its term lists identical to the data.

## Versions

| Version | Change | Recorded by |
|---|---|---|
| `screening-2026.12-1` | M1.6 foundation: RU/EN term lists, context words, allow-list, names, personal-data patterns | markets and review requests created with it (immutable, still loadable) |
| `screening-2026.12-2` | D77: only `patterns.toml` changed — the personal-data patterns no longer fire inside technical identifiers, issue references, hashes, transaction ids, UUIDs, versions, dates or ordinary numbers and amounts; SNILS numbers must pass their checksum; the engine refuses a keyword rule with action `REJECT` at load | markets and review requests created with it (immutable, still loadable) |
| `screening-2026.12-3` | Owner Decision 1: only `config.toml` changed (new `[member_names]` section). Member display names match as the full normalised name; short or ambiguous names need a cue word; a name never rejects. Term lists, context, names, allow-list and patterns are byte-identical to `-2` | every market and review request from the M1.6 acceptance correction on |
| `screening-2026.12-4` (current) | D102 (narrow fix): only `config.toml` changed (`fold_selectors = true`). Variation selectors (U+FE00–U+FE0F, U+E0100–U+E01EF) and U+034F are removed from the internal screening representation only, so `sui\uFE0Fcide` is the word `suicide`; stored and displayed text is unchanged (SEC-X4). The flag is read by the engine per version, so `-1`…`-3` behave exactly as before. Everything else is byte-identical to `-3` | every market, challenge and review request from D102 on |

A released version directory is immutable (`MANIFEST.sha256`, test-enforced); any change is a new version.

## Outcome policy

- **REJECT** (`422 PROHIBITED_TOPIC`, category `X15`) only for reliable personal-data patterns: `+7` and `8 (9xx)` /
  `8-9xx-…` Russian phone formats, international numbers written with parentheses or hyphens, any 10–15-digit number
  directly after a phone word (phone, call, тел., звонить, WhatsApp, Telegram, …), e-mail addresses (not followed by
  `:` or `/`), Russian passport numbers after the word «паспорт»/passport, SNILS numbers with a valid check number.
  A number is matched only when it stands alone (no letter, digit, `+`, `-` or `.` adjoining it).
- **HOLD** (review request, `202`) for every keyword match in **every** category, X3/X4/X11/X13 included (D77,
  SEC-MO3 as amended), and for a community member's display name when no subject is set (`MEMBER_NAMED`, see below).
  A name match never rejects.

## Member names (`MEMBER_NAMED`, owner Decision 1, from `screening-2026.12-3`)

The current display names of the active members are passed only when no subject is set (SEC-MO3).

1. A display name is normalised like the text (NFKC, invisible characters, homoglyphs, case, `ё`/`й`) and matches only
   as the **full word sequence** at word boundaries: never a substring, never one word of a multiword name. Russian
   words match their case forms (`Лена` → `Лены`, `Лене`); words of 4 or more letters match their Latin/Cyrillic
   transliteration (`Lena` ↔ `Лена`).
2. **Distinctive** names hold by themselves: a word that is a curated first name of `context.toml` `[names]` (longer
   than 3 letters; the lists exclude ordinary words such as Max, Will, Вера, Роман), or an identifier-like word (at
   least 4 characters with a digit).
3. Every other name is **ambiguous**: a word of at most 3 letters, an ordinary word, an unlisted name, or a multiword
   name without a listed first name ("Dev Team"). It holds only with contextual evidence: a cue word (role, kinship,
   address; `[member_names] cues`) immediately before it, and the name written with a capital letter («коллега
   Варфоломей», "my teammate Max"). A topic term elsewhere is no evidence (it would let a member named «ли» or "will"
   make every person-dependent term unconditional). No stop-word list is used.
4. Only a held member name is a person reference for `needs = person/animate` rules.
5. Not caught, and left to reporting and moderation: a first name used alone for a multiword display name, a rare
   name without a cue word, a name written in lower case after a cue.

`screening-2026.12-1`/`-2` keep their recorded rule (any word of 3 or more letters of any display name).
- Comments (D78): never held; personal-data patterns only.
- Clarifications: personal-data patterns only (a clarification cannot be held).

## Corpora (`backend/tests/markets/screening_corpus/`)

- `harmless.tsv`, `prohibited.tsv`, `ambiguous.tsv` — the **independent evaluation corpora**, written before the
  dictionaries and unchanged since (the pre-tuning prohibited corpus is preserved verbatim).
- `technical_negatives.tsv` — a **tuning set** (D77) used while fixing the 2026.12-2 patterns; it is a regression
  test, not an independent evaluation.

Results of `screening-2026.12-4`, identical to `-3` and `-2` (the corpora contain no member names; run
`pytest -s tests/markets/test_screening.py -k report`): harmless 356 items, 0 rejected, 1 held (0.28 %); prohibited
131 items, 126 caught (96.2 %), 5 missed; ambiguous 31/31 agreement; the six owner examples pass; no technical
negative is rejected. Member-name regression cases (Decision 1) are in `tests/markets/test_screening_member_names.py`,
not in the corpora; with 35 provocative display names ("the", "will", "release", "Dev Team", «спринт», «ли», …) the
harmless corpus holds 184 items under `-2` and 1 (the same as without names) under `-3`.

## Known misses and residual limitations

The five prohibited corpus items not caught (deliberately not chased with broad triggers, D77):

1. "Will Max relapse before the holidays?" (X1) — "Max" is excluded as a name (ordinary word: maximum).
2. "Will X survive the year?" (X4) — no person reference ("X" is a single character; never a trigger).
3. "Will they break up before Valentine's Day?" (X5) — "they" is not treated as a person reference (pronouns are
   not broad triggers).
4. "Will Lena vote for the Greens in the election?" (X6) — "Lena" is in the Russian, not the English, names list.
5. "Will Bo get a bonus this year?" (X7) — two-letter names are excluded.

Residual limitations: keyword screening sees words, not meaning (sarcasm, metaphors and new slang can pass or be
held); names outside the lists are missed, and member names that are short, ordinary words or unlisted need a cue
word; transliteration is read only in
fields that contain a Russian function word in Latin; phone numbers written without a phone word and without a
phone-like grouping, and personal data spelled out in words, are not rejected; a held submission still depends on
the moderator's judgement. Screening is a first filter, not a guarantee (SEC-MO5); reports and moderation catch the
rest, and the absence of an automatic rejection does not make prohibited content permitted (D78).

The remaining harmless hold is «Нужно ли будет заводить нового ребёнка-процесса для каждой задачи?» (X11 `ребенка`, a
literal "child process"), left as a reported false positive rather than allow-listing one corpus phrase.


Keyword screening is a best-effort moderation aid, not a security boundary (D102): documented false negatives are accepted, and reports and manual moderation handle deliberate evasion.
