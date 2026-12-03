# Topic screening (SEC-MO1…MO5, D6, D68, D77, D78)

Status: **draft dictionaries for owner review** (D68). Preliminary corpus results are not final dictionary acceptance
(D77).

## Versions

| Version | Change | Recorded by |
|---|---|---|
| `screening-2026.12-1` | M1.6 foundation: RU/EN term lists, context words, allow-list, names, personal-data patterns | markets and review requests created with it (immutable, still loadable) |
| `screening-2026.12-2` (current) | D77: only `patterns.toml` changed — the personal-data patterns no longer fire inside technical identifiers, issue references, hashes, transaction ids, UUIDs, versions, dates or ordinary numbers and amounts; SNILS numbers must pass their checksum; the engine refuses a keyword rule with action `REJECT` at load | every market and review request from stream A on |

A released version directory is immutable (`MANIFEST.sha256`, test-enforced); any change is a new version.

## Outcome policy

- **REJECT** (`422 PROHIBITED_TOPIC`, category `X15`) only for reliable personal-data patterns: `+7` and `8 (9xx)` /
  `8-9xx-…` Russian phone formats, international numbers written with parentheses or hyphens, any 10–15-digit number
  directly after a phone word (phone, call, тел., звонить, WhatsApp, Telegram, …), e-mail addresses (not followed by
  `:` or `/`), Russian passport numbers after the word «паспорт»/passport, SNILS numbers with a valid check number.
  A number is matched only when it stands alone (no letter, digit, `+`, `-` or `.` adjoining it).
- **HOLD** (review request, `202`) for every keyword match in **every** category, X3/X4/X11/X13 included (D77,
  SEC-MO3 as amended), and for a community member's display name when no subject is set (`MEMBER_NAMED`).
- Comments (D78): never held; personal-data patterns only.
- Clarifications: personal-data patterns only (a clarification cannot be held).

## Corpora (`backend/tests/markets/screening_corpus/`)

- `harmless.tsv`, `prohibited.tsv`, `ambiguous.tsv` — the **independent evaluation corpora**, written before the
  dictionaries and unchanged since (the pre-tuning prohibited corpus is preserved verbatim).
- `technical_negatives.tsv` — a **tuning set** (D77) used while fixing the 2026.12-2 patterns; it is a regression
  test, not an independent evaluation.

Results of `screening-2026.12-2` (run `pytest -s tests/markets/test_screening.py -k report`): harmless 356 items,
0 rejected, 1 held (0.28 %); prohibited 131 items, 126 caught (96.2 %), 5 missed; ambiguous 31/31 agreement; the six
owner examples pass; no technical negative is rejected.

## Known misses and residual limitations

The five prohibited corpus items not caught (deliberately not chased with broad triggers, D77):

1. "Will Max relapse before the holidays?" (X1) — "Max" is excluded as a name (ordinary word: maximum).
2. "Will X survive the year?" (X4) — no person reference ("X" is a single character; never a trigger).
3. "Will they break up before Valentine's Day?" (X5) — "they" is not treated as a person reference (pronouns are
   not broad triggers).
4. "Will Lena vote for the Greens in the election?" (X6) — "Lena" is in the Russian, not the English, names list.
5. "Will Bo get a bonus this year?" (X7) — two-letter names are excluded.

Residual limitations: keyword screening sees words, not meaning (sarcasm, metaphors and new slang can pass or be
held); names outside the lists and member names that are ordinary words are missed; transliteration is read only in
fields that contain a Russian function word in Latin; phone numbers written without a phone word and without a
phone-like grouping, and personal data spelled out in words, are not rejected; a held submission still depends on
the moderator's judgement. Screening is a first filter, not a guarantee (SEC-MO5); reports and moderation catch the
rest, and the absence of an automatic rejection does not make prohibited content permitted (D78).

The remaining harmless hold is «Нужно ли будет заводить нового ребёнка-процесса для каждой задачи?» (X11 `ребенка`, a
literal "child process"), left as a reported false positive rather than allow-listing one corpus phrase.
