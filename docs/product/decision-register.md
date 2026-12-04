# Product Decision Register

Canonical list of YapBet product decisions (M0.1 D-series; M0.2 working decisions D-M1…D-M10 and proposals
P-1…P-5 are cross-referenced in §M0.2). Statuses: **APPROVED** (owner, with date) · **OPEN** (recommendation
given, awaiting decision) · **DEFERRED** (decided in a named later milestone) · **REJECTED** (option excluded).

Last updated: 2026-12-04 (**M1.8 accepted; Standalone alpha D120–D126**; **M1.8 authorization, D107–D119; D22 approved; D42 principles approved**; **M1.7 acceptance, D103–D106**; **M1.7 decisions D88–D101, legal F1–F4, D38, D39, D42 principle, deployment context**; **M1.6 final acceptance decisions D80–D87**; earlier 2026-12-02: **M0.5.1 YapChain-first realignment**: owner decision recorded below; supersedes D2 (MVP), D4, D27 and the points model; new D3′, D25′, D26′, D46–D55 proposed in [MVP decisions](../spec/decisions.md). Earlier: M0.5 specification: recommended MVP defaults for D5, D6 detail, D7, D8, D9, D15, D22, D23 formats, D24 and new D35–D46 in [MVP decisions](../spec/decisions.md), awaiting the owner; M0.4 and M0.4.1 accepted at `b09b8c5`, D28–D34 accepted as working defaults; earlier: M0.4 prototype complete, D28–D34 added; M0.3 accepted at `a903e49` with targeted
clarifications; see "M0.3 acceptance" below. Earlier: M0.1 accepted at `2d74c42`, M0.2 accepted at `609031f`).

## M1.8 acceptance and Standalone alpha authorization (owner, 2026-12-04)

**M1.8 accepted** at `4b229cf` (17/17 criteria; [report](../research/m1.8-resolution-disputes-report.md)) and published as
a fast-forward `13932f8..4b229cf`. Research and experimental branches are not published. Remote CI run 47278805395 on `4b229cf`: 9/10 jobs passed (real localnet 50 passed, F5 skipped by design) and the backend
job was cancelled at its 40-minute budget (1 977 tests); narrow fix `805967e` (backend budget 75 minutes, no test or check
changed) published as a fast-forward; **CI run 47284147187 on `805967e`: 10/10 passed** (backend 1 977 passed in 36 min;
real localnet 50 passed, 1 skipped). M1.8 is remotely accepted.

| # | Decision |
|---|---|
| D120 | **Permanent STANDALONE deployment mode approved in principle** beside YAPCHAIN_BACKED: bounded internal issuance **into the grant budget only**; an **immutable issuance cap** for the initial alpha; a persistent, database-sealed deployment mode that configuration may assert but never change; fail-closed initialization and posting; shared ledger, product logic and settlement engine; no blockchain process, gateway process or signing keys required; no external deposits or withdrawals; no fabricated blockchain evidence; existing YapChain-backed guarantees preserved and proven unchanged by differential tests; no generic plugin framework. |
| D121 | **Issuance invariant amended precisely:** YapBet cannot mint native YapChain YAP. A STANDALONE deployment may issue isolated internal game currency under its own bounded accounting rules (applies to accounting-invariants §ACC and the M1 roadmap stop condition; YAPCHAIN_BACKED unchanged). |
| D122 | **Alpha product decisions:** dark-only production frontend in the YapChain-Ecosystem graphite and acid-lime identity; fresh production database; **P0:** PF-01/PF-02 participant exclusions, a basic leaderboard, the D86 consent-draft API, real e-mail transport, essential signed audit-head integrity, tested backup and restoration; advanced reputation analytics and elaborate verification UI P1 or later. Normal gameplay UI infrastructure-agnostic; Standalone currency disclosed accurately in onboarding, participant rules and technical verification views. Supersedes D106's "no later than M1.10" for PF-01/02 (now P0). |
| D123 | **Schedule:** the February admission date is not the target. The 57 P0 requirements and 28 screens are re-reviewed (already satisfied / small increments / chain-only / during alpha); separate engineering-ready and participant-admission-ready dates; no invented counsel duration; the actual legal and privacy questions of a small closed noncommercial Standalone game (no external transfers, fiat, prizes or redemption) identified; unresolved D42 items and admission gates preserved with proportionate closure or explicit owner-reviewed deferral; target engineering readiness before the end of December if the dependencies support it. |
| D124 | **Migration:** the PoC is feasibility evidence, not production acceptance; its experimental branch is preserved and never merged. Before alpha admission the migration is demonstrated with the actually implemented Standalone mode and a representative dataset on a real localnet (balances, escrow, identifiers, timestamps, receipts, reputation, history; reserve funding, accounting transition, provenance, reconciliation; the operator funding marker kept). Production migration tooling and operational acceptance before the YapChain-backed beta. No promise of unconditional future conversion to native YAP. |
| D125 | **Blanket authorization of the approved alpha engineering scope** in parallel streams — A M1.9 Alpha Essentials, B Standalone core and migration feasibility, C minimal production frontend (integration only against frozen contracts), D deployment preparation and resource validation — after M1.8 publication and the mode contract freeze; isolated worktrees, explicit contracts, independent reviews, milestone-level integration gates; only affected streams stop on a material decision. Not participant admission or deployment; no VPS changes, purchases, external accounts, YapChain/pin changes, publication of later milestones without acceptance, or screening research. |
| D126 | **Benchmark:** overnight results accepted as preliminary proxy evidence; candidate host 1 vCPU / 2 GiB / 30 GB; application budget **768 MiB** (1024 MiB fallback); representative benchmarks repeated on the real Standalone implementation; one 24-hour soak on the selected configuration with co-hosting interference, restart recovery, settlement and reconciliation; raw evidence preserved outside temporary storage. |

## M1.8 authorization (owner, 2026-12-03)

M1.7 is **remotely accepted** (`13932f8`, CI 47122454113 10/10); the backend CI time budget of 40 minutes is accepted.
The [M1.8 plan](../research/m1.8-resolution-disputes-plan.md) at `cf662c5` is **accepted** subject to the decisions below;
**M1.8 implementation is authorized**, local only until the next acceptance gate.

| # | Decision |
|---|---|
| D107 (Q1) | **Market dispute decider chain B:** the named reviewer decides within 72 h; otherwise eligible members vote within 48 h; otherwise the market is void (exact refunds). The administrator-claim stage is removed. A market without a named reviewer still supports disputes and goes straight to the voting stage. Voting eligibility, quorum, ties, conflicts of interest, deadline origins and terminal outcomes follow the existing accepted specification; no new governance mechanism. |
| D108 (Q2a) | **Two additive deciding-entry rows in canonical formats §5.8a**, existing encoding unchanged: a challenge voided by moderation removal → the `MODERATION_ACTION` log entry that removed it; a challenge voided by community closure → the `COMMUNITY_CLOSED` log entry. The exact text is recorded in §5.8a before implementation. |
| D109 (Q2b) | **No new market-settlement receipt type**; members use the existing settlement view and their member-specific proof. |
| D110 (Q3) | **Community closure:** owners cannot close a community with open obligations (D60 refusal kept); authorized staff closure performs the specified void-and-refund cascade, safe under concurrency, retry and partial processing, and is not reported as financially complete while obligations remain. |
| D111 (Q4) | **Notifications N1:** in-app tasks and notifications only, deduplicated and privacy-safe, prioritising actionable events (proposal required, confirmation or dispute required, arbiter/reviewer decision required, joint decider selection, voting required, approaching deadlines, final settlement or refund). E-mail deferred until D38; no push infrastructure. |
| D112 (Q5) | **Evidence:** links and text notes only, bounded and safely rendered; the backend never fetches external evidence URLs; image uploads deferred. |
| D113 (Q6) | **Reports:** one staff report-review queue; no community-admin routing. |
| D114 | **Market time exits (stranded-escrow correction):** CLOSED markets without a proposal, DISPUTED markets without a timely reviewer decision, markets without a named reviewer and unresolved or inconclusive votes all get the accepted timeout paths; revision 0011 repairs affected rows and enforces a time-exit invariant without manufacturing historical financial effects; due-row paging so frozen or blocked obligations never starve unrelated eligible work; the INVALID-proposal confirmation defect is fixed. Database-clock semantics, transactional locking and timeout precedence as in M1.7. |
| D115 | **D22 approved** in the submitted full wording ([blocking decisions §1.2](../research/m1.7-blocking-decisions.md#12-formulation-proposed-for-approval-no-new-rule-the-existing-text-made-complete)): evidence-backed proposals; the creation-time dispute-window policy; confirmation by silence; a named arbiter decides within 72 h; otherwise a jointly selected eligible decider within 48 h who decides within 72 h; the 14-day no-proposal void; exact refunds for INVALID and void outcomes; zero rake; D103 freeze behaviour. The forced-void residual (no effective arbiter or agreed decider) is accepted. No compulsory arbitration or community voting for challenges. H13 is implemented; arbiter refusal is handled within the accepted lifecycle without unnecessary states or unbounded deadlines. **The operator never determines the winner of a challenge:** authorized moderation and community closure may void a challenge and refund its stakes but never select a winning party; participant-facing rules explain this. |
| D116 | **D42: core identity-disclosure principles approved; the complete policy stays ACCEPTED PROVISIONALLY** (not closed) pending the pre-admission decisions: authority and jurisdiction verification, final retention schedule, external-disclosure review arrangements, data-incident procedure, exceptional notification restrictions, final legal and privacy review. Amendments to the [draft](d42-identity-disclosure-policy.md): identities hidden from members, community admins, creators, resolvers, reviewers and ordinary moderators; operator technical access disclosed, no anonymity promised; routine processing separate from exceptional reveals; G1 needs verified authority, jurisdiction and legal basis; G2 allows proportionate investigation, not automatic external disclosure; G3 never exposes another member; G4 narrow — ordinary settlement, moderation and disputes run without identities; losing a dispute, a community role or a request for explanation is never a ground; operator-only decision, a second reviewer desirable for external disclosure but no permanent reviewer account or organization required; external disclosure needs a legal basis and documented necessity, uncertain basis → suspend and escalate; implementation: only a case-scoped, re-authenticated, audited operator reveal with case id, ground and justification, no bulk export, no identities through moderation, notification, settlement or dispute endpoints; direct database access documented as an operator capability and residual risk with proportionate restriction and manual logging; the 24-month minimum retention is **not** approved (pre-admission decision); minimal duplication of sensitive data in audit records; in-app member notification, e-mail after D38; justified notification exceptions with review dates; a lightweight quarterly review of disclosure activity and a six-month policy review; no policy-management platform; no claim of legal compliance. |

### M1.8 follow-up decisions (owner, 2026-12-03)

| # | Decision |
|---|---|
| D117 (Q-B1) | **Staff community closure** is logged as `MODERATION_ACTION` with the additive `target_type` value `COMMUNITY` (M1.5 precedent: staff have no membership, so `COMMUNITY_CLOSED.closed_by` cannot name them); owner closures keep `COMMUNITY_CLOSED`. **D108 amended:** the deciding entry of a community-closure void is that closure entry (the `MODERATION_ACTION` with `target_type COMMUNITY` for a staff closure). Existing canonical encoding preserved; the specification, the independent verifier and the affected vectors are updated consistently. The closure has an unambiguous commitment reference; every resulting market or challenge void links to its authorizing closure action; retries and worker restarts cannot duplicate refunds or closure effects; financial freezes are respected; a closure is never reported financially complete while obligations remain; closure records expose no names-hidden identity or private financial detail. |
| D118 (Q-B2) | **Arbiter refusal** is recorded in the restricted audit log only; no new canonical entry type. D22 deadline and fallback semantics are preserved (the dispute continues as a no-arbiter dispute with a bounded agreement window, joint decider or void); no stranded escrow and no unbounded lifecycle. Verification limitation documented: an outside verifier cannot see from the community log why such a void occurred before the arbiter's 72 h. |
| D119 | **Coordinator decisions accepted:** (1) revealed names and e-mail addresses are never persisted in idempotency records, and replays never bypass current authorization or re-authentication; (2) zero-stake forecasts count as positions for fallback-proposer eligibility (no change to their financial semantics); (3) jointly chosen decider decisions are exposed as `DECIDER`; (4) §5.8a corrected to match the DDL and the independent CH-E12 vector after confirming their consistency. |

## M1.7 acceptance (owner, 2026-12-03)

M1.7 Challenges at `87fea1a` is **accepted as PASS WITH MINOR FINDINGS**, subject to successful remote acceptance
([report](../research/m1.7-challenges-report.md)): all 16 acceptance criteria; 1 604 backend tests; real localnet 49
passed with the one documented F5 skip; 36 challenges with zero remaining challenge escrow; reconciliation `PASS`
(945 000 000 yip); 13 settlement commitments recomputed independently; 132 receipts and 123 log entries verified; 956
privacy-crawl requests without a finding. All documented limitations are preserved; M1.7 is not reopened without
evidence of a material defect.

| # | Decision |
|---|---|
| D103 (O3) | **Approved.** If an arbitration deadline expires during a financial freeze, the existing freeze protections stay; the exact refund (event void) is executed when settlement becomes permissible. No decided-but-not-settled state. The behaviour is stated in the participant-facing rules ([frontend integration §4.9](../spec/frontend-integration.md#49-challenge-rules-shown-to-participants)). |
| D104 | **Minor deviations accepted:** no receipt for the first mutual-cancel consent (no funds move); the pair-cap refusal uses the block-like `NOT_ELIGIBLE`; cosmetic error-code differences (D1); additive API changes without canonical-format changes. |
| D105 | **`screening-2026.12-4` and D102 accepted.** Automated keyword screening stays a best-effort moderation aid; no further adversarial screening research or dictionary expansion. |
| D106 | **Product Feedback #001** recorded ([product feedback](product-feedback-2026-12-03.md)); the backend and frontend changes it implies are scheduled no later than M1.10 and are not implemented in M1.8 unless its accepted scope already requires them. Product positioning: YapBet is a social gaming economy for small communities, not merely a prediction-market platform. |

**Publication (2026-12-03):** M1.7 published as a fast-forward `ad1aa41..13932f8` (the published public demo kept);
remote CI run **47122454113** on `13932f8`: **10/10 jobs passed** — backend 1 604 passed; real localnet 49 passed, 1
skipped (F5, by design), M1.7 acceptance included and its evidence uploaded. The backend job's time budget was raised
from 20 to 40 minutes for the larger suite (it ran 24 min).

The exact D22 wording ([blocking decisions §1.2](../research/m1.7-blocking-decisions.md#12-formulation-proposed-for-approval-no-new-rule-the-existing-text-made-complete))
and the written D42 policy draft ([draft](d42-identity-disclosure-policy.md)) are submitted for separate owner review;
neither is approved by this acceptance.

## M1.7 decisions (owner, 2026-12-03)

Recorded at the start of M1.7, after M1.6 publication (`b20c7dd`, CI 47065591931) and the public demo publication
(`ad1aa41`). Inputs: the [M1.7 plan](../research/m1.7-challenges-plan.md) (P1–P16) and the
[blocking decisions](../research/m1.7-blocking-decisions.md).

| # | Decision |
|---|---|
| D88 (P1) | **M1.7/M1.8 boundary: option O2.** M1.7: creation, full and partial acceptance, decline, withdrawal, expiry, mutual cancellation, closing, outcome proposal, agreement and disagreement, arbiter nomination (at creation, accepted with the challenge) and decision, the H9 no-proposal void, the arbitration timeouts, refund and void paths, financial receipts and verification, reusing the existing escrow, settlement and canonical infrastructure. M1.8 keeps the jointly chosen decider (H13), full moderation, the community-closure cascade, reports and notifications. No new canonical entry type without owner approval. |
| D89 (P3) | **No stranded escrow.** The published `CLOSED` challenge without an outcome proposal is a required M1.7 correction: the 14-day no-proposal void (H9) and the arbitration timeouts (48 h without an arbiter, 72 h for the arbiter to decide) are implemented with exact timer origins, eligibility conditions and deadline boundaries on the authoritative database clock. Every state holding funds has a documented, executable terminal path, subject only to explicit financial safety freezes; no challenge retains funds indefinitely because a participant or arbiter stops responding. Timeout processing is durable, idempotent and recoverable after worker downtime; races between timeouts, participant actions and decisions are deterministic. The settlement freeze is not weakened. |
| D90 (P5) | **Settlement commitments of the new paths: approved in principle**, provided the existing canonical format and independently verifiable settlement semantics remain sufficient: deciding-entry mapping of [blocking decisions §2](../research/m1.7-blocking-decisions.md#2-p5-settlement-commitment-clarification); no new entry type, field or tag. |
| D91 | **Financial invariants.** Exact integer yip; `A = floor(a × F / c)`, exactly `a − A` released to the proposer; invalid amounts, overflow, zero effective acceptance and inconsistent escrow rejected; no rake; every settlement and refund path conserves funds exactly; atomic postings and state transitions; no duplicate settlement, refund or release of the unaccepted portion; independently computed reference cases, not production arithmetic alone, as the oracle. |
| D92 (P6) | Mutual cancellation is **refused while settlement is frozen**; every existing financial freeze protection is preserved. |
| D93 (P7) | User blocks are **global** (per user pair, as in the DDL); they prevent new prohibited interactions without preventing existing obligations from being resolved or refunded. |
| D94 (P8) | Challenge probabilities are **private** and excluded from reputation scoring; never leaked through receipts of others, activity, exports or derived aggregates. |
| D95 (P9) | **No influence declarations** for challenges. |
| D96 (P10) | **Full challenge text screening with holds** and schema revision 0010; the shared screening layer is extracted without changing accepted market and comment behaviour; the frozen M1.6 corpus and regression tests are retained. Ambiguous keyword and name matches hold, never reject automatically. |
| D97 (P11) | **Expanded private financial receipts** with existing canonical formats; visibility and verification semantics documented for each terminal path. |
| D98 (P12) | **Minimum acceptance window of 15 minutes**, with exact deadline semantics. |
| D99 (P13) | **Dispute reasons** visible only to the involved parties and the authorized arbiter, subject to the existing narrowly scoped staff audit and moderation access. |
| D100 (P14) | **Pair caps and cooldowns enforced transactionally** with a documented deterministic lock order and concurrency tests. |
| D101 (P15, P16) | Full moderation and notifications remain in **M1.8**; API responses and read models expose authorized users' current state, required actions and deadlines. |
| D102 | **Narrow screening fix `screening-2026.12-4` (owner, 2026-12-03).** Variation selectors (U+FE00–U+FE0F, U+E0100–U+E01EF) and U+034F are removed from the **internal screening representation only** (a `fold_selectors` flag of the new version's `config.toml`); stored and displayed text (SEC-X4), `screening-2026.12-1`…`-3` (immutable) and canonical formats are unchanged; corpus delta zero. **General guidance:** keyword screening is a best-effort moderation aid, not a security boundary: simple rules, documented false negatives accepted, reports and manual moderation for deliberate evasion; no extensive Unicode adversarial research, dictionary expansion or extra audit cycles; accepted milestones are not reopened solely for keyword-filter bypasses; straightforward issues are fixed opportunistically. Reliable personal-data detection, moderation policies and reporting are preserved. The relaxation applies only to automated content screening: financial correctness, authorization, privacy, cryptography and consensus safety keep strict acceptance. |

**P4 (arbiter semantics):** not separately decided; M1.7 follows the existing specification (the proposer names the
arbiter at creation, the opponent accepts it by accepting the challenge, the arbiter is not asked; no new consent flow).

**D22 status.** The owner approved the M1.7 mechanics above (D88, D89): arbiter decision, the 48 h and 72 h
arbitration timeouts and the 14-day no-proposal void. The complete D22 formulation
([blocking decisions §1.2](../research/m1.7-blocking-decisions.md#12-formulation-proposed-for-approval-no-new-rule-the-existing-text-made-complete))
is **not yet approved** and stays **ACCEPTED PROVISIONALLY** (M0.5.1); the register's former "PROPOSED" was stale
(explanation: blocking decisions §1.5). It blocks the alpha in its own entry.

**Legal readiness (owner, 2026-12-03).** Recorded decisions; they do not establish legal compliance or complete legal
readiness ([F1–F4 document](legal-f1-f4-decision.md)):
- **F1:** more than 30 participants or three communities triggers a mandatory review before further expansion — an
  internal escalation threshold, not a legal exemption.
- **F2:** separate escalation triggers for possible under-age participation, complaints, authority requests, data
  incidents, employer-run communities and operation outside considered jurisdictions.
- **F3:** D38, D39, D42 and D6 are explicit items of the admission checklist.
- **F4:** a minimal, access-controlled invitation list; no identity documents or unnecessary personal information.
- **D39:** EU hosting preferred; exact provider and region subject to owner approval.
- **D38:** the e-mail processor is still to be selected; it requires appropriate data-processing terms, with
  unnecessary tracking disabled.
- **D42:** the principle is accepted — names-hidden participation is concealment from other participants, not
  anonymity from the operator; identity disclosure is exceptional, justified, minimized and audited. The exact written
  policy is prepared for separate owner approval before participant admission.

**Deployment context (owner, 2026-12-03).** YapChain's owner selected a single-VPS deployment for the initial
experimental testnet and the YapBet closed beta; physical host independence and a second independent financial
observation node are deferred. YapBet's existing second-observer financial safeguards are not removed; a separate
admission decision with conservative limits for the affected operations is prepared when the actual testnet exists.
No YapChain change or pin upgrade during M1.7 without separate approval. The public browser demo is not the beta.

## M1.6 final acceptance decisions (owner, 2026-12-03)

M1.6 at `05bd288` accepted in principle as **PASS WITH MINOR FINDINGS**, subject to the narrow corrections below and
successful remote CI ([report](../research/m1.6-markets-predictions-report.md)). The four-times-size randomized run is
**inconclusive** (timeout); no further long run is mandatory without a concrete reason.

**Publication (2026-12-03):** after the corrections and the acceptance regression (report §17), M1.6 was published as a
fast-forward `fcb9e4b..b20c7dd` to `origin/main`; remote CI run **47065591931** on `b20c7dd`: **10/10 jobs passed**,
including the real-localnet job with the M1.6 acceptance.

| # | Decision |
|---|---|
| D80 | **Member-name screening.** Normalized full-display-name matching with token boundaries replaces matching of individual display-name words; no broad global stop-word list as the primary solution; short or ambiguous single-token names need additional contextual evidence before a name-based hold; a name match alone never rejects; reporting and manual moderation stay for what screening cannot identify. New screening version; regression coverage for ordinary-word names ("Dev Team"), short/ambiguous, multiword, Unicode normalization, mixed language, substrings, display-name changes and deliberate hold flooding. |
| D81 | **Hidden-pool payout preview.** No 5 % substitution when a rounded share is 0 %: an explicit unavailable estimate (`basis = NONE` with a reason) instead; the frontend shows e.g. "Insufficient data for a payout estimate"; own stake, maximum possible loss and payout rules stay visible; no exact pool values and no extra precision, timing or differencing leak. Open-market previews unchanged. |
| D82 | **`INFLUENCE_DECLARATION_CONFLICT`** approved, with consistent HTTP semantics and documentation; the response never exposes another participant's declaration, identity, prediction or participation; the names-hidden creator-declaration fix is preserved. |
| D83 | **Control and bidi characters (SEC-X4).** Display names: strict validation (refuse). Market and comment texts: safe normalization with exactly documented character classes; legitimate formatting, supported languages and emoji sequences preserved; not every Unicode format character is stripped. Normalization precedes screening, canonical hashing, consent binding and persistence; displayed content equals the content consented to. Regression tests for bidi spoofing, invisible characters, multiline, multilingual text and emoji. |
| D84 | **Review decisions: author-facing reasons.** The submitter receives a private, understandable reason sufficient to understand or correct the submission; safe author-facing reasons are separate from restricted staff notes and internal moderation details; raw staff notes, reporter identities, personal data and sensitive detection details are never exposed automatically. Approval and rejection stay in the restricted operator audit log; rejected unpublished submissions produce no member-visible log entry, counter or feed activity (D79). |
| D85 | **Legacy grant email exclusions.** Inspect legacy records and determine the exact gap for accounts credited before M1.6; a narrowly scoped one-off administrative backfill (idempotent, transactional, dry-run, no grants, postings or balance changes, no extra raw email retention or longer retention, D75 semantics preserved, conflicts never overwritten, ambiguous ownership reported for manual review, safe under concurrent claims and email changes with deterministic locking and the existing uniqueness). If history cannot establish a correct exclusion without guessing or violating privacy policy, stop and report. Command and pre-alpha procedure ready before M1.6 publication; never run by the agent against external or production databases. |
| D86 | **Consent-draft revision API.** An authenticated draft-revision API is required before the production frontend: carry-over with an acceptance gate no later than **M1.10**. Preserves draft ownership and authorization, revision history, consent binding to exact normalized content, invalidation of earlier consent after material changes, existing deadlines, and race-safe publication and revision. Not implemented in M1.6. |
| D87 | **Screening dictionaries.** Corpus results provisionally accepted; final acceptance of the exact RU/EN term lists pending owner review. No broad triggers for ordinary pronouns, single-character tokens or short names merely for recall. The pre-tuning prohibited corpus and the six harmless owner examples are preserved; after D80 the corpus is rerun and the delta reported; dictionaries, misses, the false positive and the ambiguous cases provided as review material; the version stays explicit. |

Legal: F1–F4 remain **unapproved** proposals ([owner decision document](legal-f1-f4-decision.md)); they are not
implemented and the closed-beta legal policy is not reinterpreted. D42 (identity-disclosure policy) remains pending
explicit owner approval before alpha admission.

## M1.6 foundation follow-up decisions (owner, 2026-12-02)

| # | Decision |
|---|---|
| D76 | **Outcome-influence declarations (SEC-MA2/MA3).** Creator before publication; every participant before their first prediction or forecast, zero-stake included; values `YES` / `NO` / `UNSURE`, no silent default; about the ability to directly influence the outcome, not knowledge. Transparency signals only — no participation restriction, scoring modifier or financial rule; `YES`/`UNSURE` never block. Not in the canonical rules hash; no canonical-format change. Open markets: shown next to an identity that is already legitimately visible. Names-hidden: no individual, pseudonym-linked, counted, distributed or derived participant declaration; creator visibility rules unchanged. Own declaration visible to the participant; staff under existing privacy and audit policies. Corrections while active keep previous values and timestamps in a restricted history. No identity-disclosure exception; no fabricated declarations for existing markets or predictions (migration compatibility documented). |
| D77 | **Screening (D68, SEC-MO3).** Every keyword match, hard categories included, triggers review, not rejection; SEC-MO3 amended. Automatic rejection only for sufficiently reliable personal-data patterns, with negative tests for technical identifiers, issue references, hashes, transaction ids and ordinary numbers. Preliminary corpus results are not final dictionary acceptance; no broad triggers for short names, pronouns or single characters to chase recall; the five misses and residual limitations documented; the six owner examples unchanged; the pre-tuning prohibited corpus preserved and tuning examples kept separate from independent evaluation examples. |
| D78 | **Comments.** No pre-publication keyword review holds; automatic rejection only for reliable personal-data patterns; reporting, authorized post-publication moderation and abuse restrictions preserved. Absence of automated rejection does not make prohibited content permitted. |
| D79 | **Moderation audit vs community log (SEC-ST5, SEC-MO6).** Held submissions: no member-visible log entry. Approved: normal publication and lifecycle entries. Rejected unpublished submissions: no member-visible log entry, feed item, counter or export. Approval and rejection both recorded in the restricted operator audit log (actor, reason, target, timestamp); the submitter receives a private decision status with a reason. SEC-ST5 and SEC-MO6 aligned. |

Also: Hypothesis stays test-only; its integrity rests on hash pins (no PyPI provenance attestation for the pinned
version). No visual redesign, no new canonical rules format, no M1.7/M1.8 expansion.

## M1.6 gap-analysis acceptance (owner, 2026-12-02)

Gap analysis [m1.6-gap-analysis.md](../research/m1.6-gap-analysis.md) accepted at `69416d8`; foundation step (sole
owner of revision `0009` and the shared contracts), three streams (market lifecycle and moderation; predictions,
forecasts, receipts and commitments; privacy surfaces and leakage testing) and integration (with the seven M1.5
carry-overs) approved. Decisions (D63–D75 = M1.6 DEC-1…13):

| # | Decision |
|---|---|
| D63 (DEC-1) | Settlement, refund and cancellation paths are made names-hidden-safe in M1.6: no participant identities or individual payout lines in member-visible logs, feeds, API responses, public exports or other application-controlled surfaces; individual receipt verification, accounting invariants and authorized operator access preserved. Names-hidden = concealment from other participants, **not** anonymity from the operator. Full dispute and resolution workflow stays in M1.8. |
| D64 (DEC-2) | Zero-stake forecasts count toward the community probability and eligible forecast scoring, never toward pool totals, pool shares, payout multipliers, escrow or settlement entitlements; accepted revision and scoring semantics preserved. |
| D65 (DEC-3) | D7, D8, D36, D37, D42 recorded as provisionally accepted for implementation and experimental alpha/beta validation (here and in [decisions.md](../spec/decisions.md)); scope not expanded; both visibility modes with all accepted guards. |
| D66 (DEC-4) | Staff (admin) market cancellation deferred to M1.8; the M1.6 API states explicitly that it is unavailable in this version; no partial administrative cancellation, no settlement bypass. |
| D67 (DEC-5) | Review requests in M1.6: minimum complete workflow to list, review, approve and reject held markets, with authorization, audit, reasons and transactional lifecycle checks; approval never bypasses subject consent, closing-time restrictions or other eligibility requirements. |
| D68 (DEC-6) | Topic screening: the agent drafts versioned RU/EN dictionaries and a test corpus for owner review before final acceptance; D6 policy unchanged; humour, profanity, sarcasm, jargon and workplace humour are not grounds for rejection; keyword matches are review signals, not the sole basis for automatic rejection; no external AI moderation. Coverage: RU and EN, Unicode normalization, case and punctuation, word boundaries and inflections, technical false positives, mixed language, ambiguous context, representative prohibited topics. Initial target on the harmless corpus: 0 outright rejections, ≤ 2 % held (a target, not a production accuracy guarantee); report corpus size, composition, false positives and missed prohibited examples; no tuning solely to the harmless corpus. Owner-supplied examples that should pass: «Оподливимся ли мы в этом спринте?», «Сломается ли прод в пятницу?», «Закончатся ли лимиты Claude до обеда?», «Переживёт ли временный workaround следующий год?», «Будет ли встреча по сокращению количества встреч?», «Закроет ли команда задачу до релиза?». |
| D69 (DEC-7) | Draft model for subject consent: a market awaiting consent is not open and accepts no predictions or stakes; immutable rules v1 is created atomically at opening; consent deadline = min(creation + 72 h, close − 15 min); impossible deadlines rejected; no opening after expiry; consent bound to the exact draft content, material changes invalidate it; concurrency of consent, draft change, moderation approval and expiry covered. |
| D70 (DEC-8) | Pseudonyms in a separate table: random, market-scoped, stable within a market, independent across markets, not derived from user ids, not sequential, never reused, race-safe, sufficient namespace (no fixed 99-participant limit), no unauthorized identity mapping access; a numeric label suffices; residual limitations (timing, small cohorts, collusion) stay documented. |
| D71 (DEC-9) | SEC-MA2 is kept: a minimal explicit declaration of whether the relevant actor can directly influence the outcome, per the accepted applicability; a transparency signal, not a prohibition; subject-consent and resolver-conflict rules unchanged; never exposed per participant in names-hidden markets; ambiguity is reported before inventing policy. |
| D72 (DEC-10) | M1.6 feeds: market lists, community activity, my predictions — with consistent visibility rules across pagination, filters, counts and cached responses. In-app notifications and the task list: M1.8. |
| D73 (DEC-11) | Eligible forecast scores are written in the existing atomic settlement transaction (exact scoring rules, last eligible forecast before close, revision history, idempotence, no scoring where invalid/cancelled outcomes prohibit it, forecasting accuracy separate from financial returns); reputation presentation and rankings stay in their milestones. |
| D74 (DEC-12) | Documentation corrections approved (pool rounding, permission-matrix row 22, SEC-GR2), aligned with the accepted economic and grant contracts; no unrelated policy change. |
| D75 (DEC-13) | Grant email exclusion: first successful issuance wins. A temporary refusal is never an issuance; provisional exclusion records never permanently block an otherwise eligible account; issuance atomically establishes the credited exclusion identifiers; a competing claim on an already credited identifier is refused without a second grant. D56, D57, one grant per account and per exclusion identifier, budget and inviter limits, atomic checks, no liability before issuance, privacy and retention preserved; no raw historical addresses stored; deterministic lock ordering and database uniqueness; concurrent regression tests for every listed order and race. Unresolved conflicts are reported before further policy change. |

Acceptance additions: complete names-hidden leakage suite including indirect channels (comments, receipts, settlement,
cancellation, feeds, counts, aggregates); randomized financial placement scenarios with the reserve identity; real
PostgreSQL for concurrency; the integrated real-localnet scenario; canonical verifier compatibility changes reported;
screening dictionaries and corpus results in the report. M1.6 stays local; stop for owner acceptance after the report.

## M1.5 acceptance (owner, 2026-12-02)

M1.5 accepted at `c2af864` (implementation `8817883`) as **PASS WITH MINOR FINDINGS**: account, authentication,
community, grant, wallet, receipt and audit functionality, the eight defect fixes, cross-stream regression coverage and
the integrated real-localnet acceptance. Publication is authorized after the publication corrections and the gate.

- **D60 (deferred grants after closure, accepted):** closure alone does not invalidate an otherwise eligible welcome
  grant deferred before closure. Preserved: original invitation attribution, every D56 and D57 rule, atomic
  re-evaluation, inviter limits and suspension checks, budget, daily-cap and freeze restrictions, grant uniqueness, no
  liability or reservation before successful issuance. New invitations and memberships in a closed community are
  refused.
- **API (accepted):** mandatory `case_id` on staff deposit attribution and return; `cancelEmailChange`;
  `403 STAFF_ENROLMENT_CODE_INVALID`; the `notifications/templates/yap/` directory. **Changed:** staff invitation
  revocation is an explicit `POST` action with a mandatory reason, not a `DELETE` with a required body.
- **Staff action attribution:** a staff invitation revocation must be distinguishable from a member action in the
  community log, with the smallest backward-compatible representation, historical records, hashes and verification
  unchanged, and no private staff identity exposed to members; a substantial canonical-format redesign needs the
  owner first.
- **D49 (amended, see the table):** a full YapWallet GUI is not a prerequisite for the first experimental closed beta.
- **Legal readiness:** F1–F4 are **not** accepted decisions; they stay separately identified proposals
  ([legal readiness §5](legal-readiness.md)). The accepted proportionate closed-alpha policy is unchanged.
- **Audit truncation:** deletion of a suffix of the audit log is not detectable without a separately trusted signed
  checkpoint. Signed daily audit heads (SEC-AL4) with independent preservation or anchoring stay in **M1.9** and are a
  **mandatory closed-beta readiness item**; complete audit-log tamper detection is not claimed before then.
- **Supplemental review (same day):** acceptance unchanged; the evidence (Bob 110 YAP, grant budget 400 YAP, operator
  fees 20 YAP, reconciliation 530 YAP with zero discrepancy) and the `cbor2` rationale confirmed. Seven bounded
  carry-overs are assigned to M1.6, chain-status semantics to M1.11, and the plaintext deposit-code column drop to
  before production deployment ([M1 roadmap](../spec/m1-roadmap.md)).
- **Localnet timing:** the M1.1 conformance test that expired after an idle heartbeat must be fixed for the pinned
  consensus-time and hybrid block production semantics, without retries, removed assertions, unbounded TTLs, YapChain
  changes or weaker non-execution proofs.

## M1.5 dependency verification (coordinator, 2026-12-02)

`webauthn==3.0.1` (py_webauthn, PyPI wheel and sdist uploaded 2026-09-25, hashes in `backend/uv.lock`) and
`cbor2==6.3.0` (MIT, PyPI, uploaded 2026-11-13, 66 files, hashes in the lock): no known vulnerabilities in OSV
(queried 2026-12-02; also `cryptography` 50.0.2). **Material finding:** `cbor2` is **not** test-only — `webauthn`
3.0.1 requires `cbor2>=6.1.2` at runtime, so `cbor2` 6.3.0 is in the production dependency closure and parses
authenticator-supplied CBOR; it is kept (not downgraded for recency, per the owner) and declared as an explicit
runtime pin. `pyOpenSSL`, `pyasn1` and `pyasn1-modules` also enter production through `webauthn`. The software WebAuthn
authenticator lives under `backend/tests/` and is not packaged (the wheel contains `src/yapbet` only; tested).

**Publication re-verification (2026-12-02).** Why `cbor2` moved from test-only to an explicit runtime pin: the gap
analysis (DEC-4) assumed `cbor2` would be needed only by the test software authenticator; resolution showed that
`webauthn` 3.0.1 itself declares `cbor2>=6.1.2` as a runtime requirement and uses it to decode authenticator data and
attestation objects. It was therefore already in the production closure transitively; the explicit runtime pin at the
same version only makes that visible and keeps it from drifting (the `uv.lock` change moves `cbor2` from the `dev` group
to the runtime list; no version changed). The application never imports `cbor2` directly. Checks: `uv lock --check`
passes; the production closure (`uv export --no-dev`) is 31 packages and OSV reports no known vulnerabilities for any
of them; every `sha256` in `uv.lock` for `cbor2` 6.3.0, `webauthn` 3.0.1 and `cryptography` 50.0.2 matches PyPI (the lock
omits only wheels for Python < 3.14 and PyPy, which `requires-python >= 3.14` excludes); PyPI provenance attestations
exist for `cbor2` 6.3.0 and `cryptography` 50.0.2 but not for `webauthn` 3.0.1, whose provenance rests on the
upstream PyPI project and the hash pins. The test-only WebAuthn authenticator (`backend/tests/support/`) and the
other test facilities are not referenced from `backend/src/` and are not in the wheel. No
deployment image exists yet; the image build must install from the lock without the `dev` group (deployment
acceptance item).

## M1.3 acceptance and beta-first roadmap (owner, 2026-12-02)

M1.3 accepted at `e64a7fc0bb2ca19d33427273a6eb12d0cb450e35` with minor findings. **Accepted:** the market and challenge
settlement commitments (canonical formats §5.6a/§5.8a); migration 0007; `chain_tx.observed_at` on the database clock;
the OpenAPI reason codes and freeze error details; HTTP 404 for staff sessions on member-only operations; the
operator-only audited `publish-grant-policy` and `raise-freeze` commands. **Decided (D58):** a failed Origin/CSRF
validation answers `403 CSRF_FAILED` without private session or security details; `FORBIDDEN` stays for ordinary
authorization failures. Freeze-lifting conditions unchanged.

**Roadmap decision (D59, YapBet-first):** the near-term objective is an experimental closed YapBet beta on native YAP
on a real YapChain testnet. Full YapWallet GUI, YapScan explorer and comprehensive YapLab tooling are deferred until
after the first closed beta; the beta needs only stable YapChain integration contracts, the CLI wallet, independent
wallet ownership and withdrawal instructions, a minimal faucet, CLI/RPC transaction inspection, and node deployment,
monitoring, backup and recovery tooling. The long-term ecosystem architecture is preserved. M1.4 readiness: a
reachable testnet and its operational prerequisites before M1.4 starts; the integrated scenario on that testnet is an
M1.4 acceptance criterion; the production-intended pin and read contract are explicitly accepted before testnet use
(pinned internal queries need renewed acceptance); staff review is never presented as independent second-node
verification (any temporary alternative documented and explicitly approved).

## Legal readiness (owner, 2026-12-02, at M1.2 acceptance)

**Owner-approved policy** ([legal readiness](legal-readiness.md)): personally known adults by invitation only; small,
non-commercial experiment; no token sales, fiat payments, monetary prizes, redemption promises or investment
marketing; native YAP transfers and withdrawals to own wallets remain; short participation rules, privacy notice and
custody/loss/reset disclosures; minimal personal data; proportionate legal review before admitting participants;
suspension on material legal or safety concerns; escalation triggers as listed. Comprehensive resolution of L1–L17
is **deferred** for this alpha — not waived, not resolved. No separate legal milestone.

## M0.5.1 acceptance (owner, 2026-12-02, review of `21447c7`)

The YapChain-first direction is **accepted**; **Model A** (strictly reserve-backed native YAP ledger with an
independent self-custody exit) is **accepted** for the initial testnet alpha. **Accepted:** D3′, D20, D24, D35
(100 YAP grant, 10 000 YAP initial budget, invitation and daily caps, no automatic replenishment), D47, D48, D49,
D50, D51, D25′, D53, D54, D26′, D52, D55 (with public aggregate reserve reporting, API-D13 revised), D46. **Accepted
provisionally** as working defaults: all other recommended product and operational defaults in
[MVP decisions](../spec/decisions.md), with API-D13 and API-D20 revised. **Owner approval still required before the
alpha:** legal decisions (L1–L17), the exact prohibited-topic list (D6), the identity-disclosure policy (D42) and
testnet operational agreements (RM-1, OPS-D11). There is no separate production points economy. YapChain interface
facts at the pin `093927a` were verified on a real localnet and accepted (item F,
[YapChain interface at the pin](../spec/yapchain-pinned-interface.md)).

## YapChain-first owner decision (2026-12-02, after review of M0.5 at `0c65b68`)

The owner rejected the points-first direction of M0.5. **Decided:** YapChain is a mandatory component; native YAP is
the only production currency; the first closed alpha uses real YapChain testnet YAP; mock points only for
demonstrations, isolated development and automated tests; no separate production points economy and no
points-to-YAP migration; no YapBet token; no community currencies; users can withdraw YAP to independently
controlled wallets; no fiat conversion, purchases, redemption for money or real-value prizes; existing legal
blockers remain. YapBet is to be the first flagship consumer of YapChain, YapWallet and YapScan, with the blockchain
providing real product functionality. Architecture proposal: [YapChain-first](../architecture/yapchain-first.md);
report: [M0.5.1](../research/m0.5.1-yapchain-first-report.md).

Superseded by this decision: D2 "points-only MVP, no wallet"; D4 "prototype and alpha before the SDK" on points;
D27 (obsolete); the M0.5 proposals for D24 (points per community) and D35 (no replenishment of points); the
baseline items "1 000 non-convertible points" and "points never converted" (there are no production points).
Still valid: the M0.2 mechanisms, resolution and reputation rules, privacy rules, verification direction (D23),
architecture style and stack (D16, D17), YapWallet independence (D19).

## Approved product baseline (owner, at M0.3 authorization, 2026-12-01)

- Private social prediction markets for existing communities; adult-only play money; no real-money trading,
  cash redemption or material prizes.
- Binary markets; **user-funded pari-mutuel pools** and **two-person challenges**; **zero YapBet rake**; **no
  operator-funded liquidity**. No AMM, LMSR, order book, position trading or fixed-odds house in the MVP.
  Confidence pools remain a future research candidate.
- **Separate** economic-performance and forecasting-skill leaderboards; **Brier score** as the initial skill
  metric. Relative Brier is **not assumed reliable in two-person markets**. Time-weighted scores: later research,
  not MVP.
- Valid one-sided markets refund stakes but **keep** forecasting scores; cancelled events refund stakes and
  produce **no** forecasting scores.
- Configurable community-level stake caps; minimum community size **two**.
- RU and EN initial language candidates; Telegram first chat candidate, not an alpha dependency; Yapped deferred.
- Points-based prototype permitted before the YapChain SDK; initial allowance **1 000 non-convertible points**;
  no conversion promise from points to YAP.

## M0.3 acceptance (owner, 2026-12-01)

Reviewed HEAD `a903e49a6fd6bd62bfd323fb2500d7fd7651abc7`; accepted subject to targeted clarifications, which are
recorded in the architecture documents.

- **Approved architectural direction:** modular monolith (D16); Python/FastAPI, PostgreSQL, React/TypeScript
  (D17); a separate chain gateway when blockchain integration is introduced; YapWallet as an independent product
  (D19); points-only initial MVP (D2 for the MVP, D4); operator-signed receipts and verifiable community logs
  (D23, direction); separate economic and forecasting reputation (D-M6).
- **D3: H1 accepted as the planned integration direction**, with constraints: no user-facing YAP liabilities
  before a working withdrawal mechanism exists; points never migrated or converted; wallet-native integration a
  possible future alternative, not a rejected long-term direction.
- **Revised stages:** S0 non-convertible points · S1 blockchain anchoring · S2 reserve-backed YAP ledger,
  deposits and withdrawals introduced together · S3 improved wallet UX and integration automation · S4 optional
  research into more decentralized mechanisms ([chain integration §5](../architecture/chain-integration.md#5-recommendation-and-staged-path)).
- **Anchoring:** periodic log anchors distinguished from critical market checkpoints; limitations and candidate
  checkpoint transitions documented; cost verified (1 001 yip per anchor on testnet-2)
  ([verifiable markets §3.2–3.3](../architecture/verifiable-markets.md#32-periodic-anchors-vs-critical-market-checkpoints)).
  Not implemented.
- **Privacy terminology:** "Anonymous" renamed **Hidden Identity**; a three-predictor minimum is not an anonymity
  guarantee; small-group inference, collusion and differencing documented
  ([privacy model §3.1](../architecture/privacy-model.md#31-inference-risks-in-hidden-identity-mode)).
- **Transaction recovery:** transaction-level vs obligation-level at-most-once distinguished; replacement
  transactions must not fulfil an obligation twice
  ([accounting §6.3](../architecture/accounting-and-settlement.md#63-transaction-level-vs-obligation-level-guarantees)).
- **YapChain dependencies:** D20 stays open; D21 deferred until the SDK and explorer integration contracts are
  reviewed; YapScan evaluated as a possible history provider, never trusted alone for critical settlement
  ([chain integration §6.1](../architecture/chain-integration.md#61-incoming-transfer-history-for-deposit-attribution)).
  No new YapChain functionality requested.

## M0.2 decisions and proposal dispositions

Source: [M0.2 recommendation §14](../research/m0.2-recommendation.md#14-decision-register). The M0.2 text
mentions a "concierge alpha (M0.3)"; that plan predates the M0.3 assignment and is superseded by the roadmap.

| ID | Item | Status |
|---|---|---|
| D-M1 | Pari-mutuel markets + two-person challenges | **APPROVED** (baseline) |
| D-M2 | Visible aggregate pool totals by default | **APPROVED** for Open markets; interaction with Hidden Identity/Blind modes: see D8 |
| D-M3 | Community-configurable stake caps | **APPROVED** (defaults open) |
| D-M4 | 1 000 non-convertible points for the prototype | **APPROVED** |
| D-M5 | Binary markets in the initial UI | **APPROVED** |
| D-M6 | Separate leaderboards; Brier initial skill metric | **APPROVED** |
| D-M7 | Account-creation surcharge payer | **DEFERRED** to M0.3 → see D25 |
| D-M8 | Minimum community size two | **APPROVED** |
| D-M9 | Integration architecture decided in M0.3 | → D3 |
| D-M10 | No operator-funded liquidity | **APPROVED** |
| P-1 | `operator_pays` payout-fee float with minimum on-chain payout | **PROVISIONAL candidate**; final fee policy depends on architecture (D3); also investigate eventual withdrawal of accumulated small obligations |
| P-2 | Challenge lifecycle incl. partial matching and mutual cancellation | **APPROVED** |
| P-3 | One shared escrow/reserve address | **CANDIDATE**, not an approved architecture |
| P-4 | Skill board thresholds (≥ 10, provisional < 20, tiers, n shown) | **APPROVED provisionally** for product validation |
| P-5 | Score the last valid forecast before close; keep revision history | **APPROVED** |

## M0.1 acceptance clarifications (owner, 2026-12-01)

Recorded for subsequent milestones; they do not start any work.

- Keep **YapBet** as the product name (D12).
- **RU and EN** are the initial language candidates (D10).
- The initial product remains an **adult-only play-money** experience (D14).
- **Yapped integration is deferred** (D13).
- **Telegram** is the first chat integration *candidate*, **not a mandatory alpha dependency** (D11).
- Keep **economic performance and forecasting skill separate** (A3, leaderboard views).
- Keep **wallet and chain integration architecture undecided until M0.3** (D2, D3).
- **Market visibility modes** to explore in M0.3 and M0.4 (D8): **Open** — identities and predictions visible
  within the community; **Anonymous** — aggregate information visible, identities hidden *in the interface*;
  **Blind** — predictions hidden until the market closes. Interface-level privacy (the operator still knows
  who predicted what) must be distinguished from cryptographic anonymity, which none of these modes provides.
- Operator-signed receipts or signed logs alone do **not** prevent equivocation; they provide evidence and
  tamper detection under specific assumptions. **M0.3 investigates** public anchoring, commitment timing,
  completeness, equivocation detection and verification limitations.

## Summary

| ID | Decision | Status | Needed by |
|---|---|---|---|
| D1 | Product direction | **APPROVED** 2026-12-01 | — |
| D2 | Wallet requirement for core use | **SUPERSEDED** 2026-12-02 (YapChain-first): YAP from the first alpha; users' own wallets for deposits and withdrawals; YapBet never holds user keys | — |
| D3 | Chain integration model | **APPROVED** 2026-12-01 as planned direction, with constraints: H1, revised stages S0–S4, no YAP liabilities before withdrawals, points never converted, wallet-native a future alternative (I3 excluded) | — |
| D4 | Prototype and alpha before the YapChain SDK | **SUPERSEDED** 2026-12-02: the alpha uses real testnet YAP; development may proceed against a test adapter and a localnet | — |
| D5 | Login methods | **PROPOSED (M0.5 default)**: email one-time link + code, optional passkeys, implemented in the app (alternative: self-hosted Ory Kratos); Telegram later ([MVP decisions](../spec/decisions.md)) | owner (M0.5 acceptance) |
| D6 | Markets about community members | **APPROVED** 2026-12-01 (category list: OPEN detail) | — |
| D7 | Default resolution and dispute process | **ACCEPTED PROVISIONALLY** 2026-12-02 — implementation authorized at the M1.6 gap-analysis acceptance for experimental alpha/beta validation; not a final product decision; scope unchanged: M0.3 procedure with resolver positions off by default, exact grace periods, no appeals ([MVP decisions](../spec/decisions.md)) | owner (M0.5 acceptance) |
| D8 | Market visibility modes | **ACCEPTED PROVISIONALLY** 2026-12-02 — implementation authorized at the M1.6 gap-analysis acceptance for experimental alpha/beta validation; not a final product decision; scope unchanged: Open + Names hidden (interface-level) with server-enforced rules on every channel; Blind later ([privacy requirements](../spec/privacy-requirements.md)) | owner (M0.5 acceptance) |
| D9 | Data retention and deletion | **PROPOSED (M0.5 default)**: retention table and deletion workflow in [privacy requirements §5](../spec/privacy-requirements.md#5-data-inventory-and-retention); legal review required | owner + legal |
| D10 | Languages | **CLARIFIED**: RU and EN are the initial candidates | M1.1 |
| D11 | First chat platform | **CLARIFIED**: Telegram is the first candidate, not an alpha dependency | M2.1 |
| D12 | Product name "YapBet" | **APPROVED** 2026-12-01: keep YapBet | — |
| D13 | Yapped integration scope | **DEFERRED** (owner, 2026-12-01) | later |
| D14 | Minimum age and eligibility | **APPROVED** 2026-12-01: adult-only (exact age threshold subject to legal review) | — |
| D15 | Market mechanism, starting balances, seasons vs balances | **APPROVED** (mechanism and 1 000-point prototype allowance per baseline); seasons vs balances **PROPOSED (M0.5)**: quarterly leaderboard seasons, balances never reset | owner (seasons) |
| D16 | Architecture style | **APPROVED** 2026-12-01: modular monolith; separate chain gateway when chain integration is introduced | — |
| D17 | Technology stack | **APPROVED** 2026-12-01: Python/FastAPI, PostgreSQL, React/TypeScript | — |
| D18 | Reserve key and withdrawal-limit policy | **REFINED** as D51 (M0.5.1) | owner |
| D19 | Wallet approach and YapWallet relationship | **APPROVED** 2026-12-01: YapWallet is an independent product; YapBet integrates by address | — |
| D20 | Source of YAP for grants and the operator fee float | **ACCEPTED** 2026-12-02 for the alpha: testnet faucet allocation moved on chain into YapBet's reserve; mainnet open | owner |
| D21 | Request an incoming-transfer history interface from YapChain | **DEFERRED** (owner, 2026-12-01) until the SDK and explorer integration contracts are reviewed; nothing requested | S2 |
| D22 | Two-person challenge disagreement procedure | **APPROVED** 2026-12-03 (D115) in the full wording of [blocking decisions §1.2](../research/m1.7-blocking-decisions.md#12-formulation-proposed-for-approval-no-new-rule-the-existing-text-made-complete): arbiter → jointly accepted member within 48 h (decides within 72 h) → event void; no proposal within 14 days → void; the operator never picks a winner | owner (M0.5 acceptance) |
| D23 | Minimum verification mechanism and anchoring | **APPROVED direction** 2026-12-01; **formats specified in M0.5** ([canonical formats](../spec/canonical-formats.md)), awaiting confirmation; anchoring S1, not implemented | owner (formats) / S1 |
| D24 | Balance scope | **ACCEPTED** 2026-12-02: one YAP balance per user; community statistics separate | owner |
| D25 | Account-creation surcharge payer (D-M7) | **REFINED** as D25′ (M0.5.1) | owner |
| D26 | Residual obligations and shutdown policy | **REFINED** as D26′ for the testnet alpha (M0.5.1); mainnet open | owner |
| D27 | YAP communities vs points communities | **OBSOLETE** 2026-12-02 (no production points) | — |
| D28 | Visual direction | **ACCEPTED AS WORKING DEFAULT** 2026-12-02: "Social Ledger", an evolution of Ledger & Ink (not empirically validated) | real-user validation |
| D29 | Forecast entry (M0.2 H-P1) | **ACCEPTED AS WORKING DEFAULT** 2026-12-02: optional probability; predictions without one are not scored; required and separate-step modes kept as prototype experiments (not empirically validated) | real-user validation |
| D30 | Name of the interface-level hidden mode (refines D8) | **ACCEPTED AS WORKING DEFAULT** 2026-12-02: "Names hidden" / «Имена скрыты» (not empirically validated) | real-user validation |
| D31 | Pool display | **ACCEPTED AS WORKING DEFAULT** 2026-12-02: pool shares and current payout multipliers (both), labelled separately from the group forecast (not empirically validated) | real-user validation |
| D32 | Challenge acceptance confirmation | **ACCEPTED AS WORKING DEFAULT** 2026-12-02: confirmation step retained (not empirically validated) | real-user validation |
| D33 | Receipt detail | **ACCEPTED AS WORKING DEFAULT** 2026-12-02: concise receipt, technical details expandable (not empirically validated) | real-user validation |
| D34 | Forecasting board ordering | **ACCEPTED AS WORKING DEFAULT** 2026-12-02: everyone with ≥ 10 scored forecasts ordered by Brier, "provisional" label below 20; fewer than 10 listed separately (not empirically validated) | real-user validation |
| D35 | Welcome grants and replenishment | **ACCEPTED** 2026-12-02: 100 YAP once per invited user from a 10 000 YAP faucet-funded budget, caps; no automatic replenishment | owner |
| D36 | Scoring edge cases | **ACCEPTED PROVISIONALLY** 2026-12-02 — implementation authorized at the M1.6 gap-analysis acceptance for experimental alpha/beta validation; not a final product decision; scope unchanged: challenge probabilities not scored; subject's forecast never scored | owner |
| D37 | Names-hidden results on boards | **ACCEPTED PROVISIONALLY** 2026-12-02 — implementation authorized at the M1.6 gap-analysis acceptance for experimental alpha/beta validation; not a final product decision; scope unchanged: finalised season totals only | owner |
| D38 | Email delivery | **OPEN** (owner 2026-12-03): processor still to be selected; appropriate data-processing terms required, unnecessary tracking disabled (M0.5 proposal: transactional provider, EU region, tracking off) | owner + legal |
| D39 | Hosting region | **EU hosting preferred** (owner 2026-12-03); exact provider and region subject to owner approval — alpha blocker | owner + legal |
| D40 | Operator corrections | **PROPOSED (M0.5)**: issuance-only credits with a logged reason; never debit or re-settle | owner |
| D41 | Prototype after M1 | **PROPOSED (M0.5)**: freeze; reuse code in `web/`; retire after M1.9 | owner |
| D42 | Identity reveal in names-hidden markets | **ACCEPTED PROVISIONALLY** — core principles approved 2026-12-03 (D116); complete written policy pending the pre-admission decisions (authority/jurisdiction verification, retention, external-disclosure review, incident procedure, notification restrictions, legal and privacy review); [draft](d42-identity-disclosure-policy.md) | owner |
| D43 | Member-key rotation | **PROPOSED (M0.5)**: only on compromise | owner |
| D44 | M1 milestone naming | **PROPOSED (M0.5)**: M1.1–M1.9 build, M1.10 alpha run | owner |
| D45 | API deprecation notice | **PROPOSED (M0.5)**: ≥ 30 days in the alpha, ≥ 90 days after | owner |
| D56 | Retryable welcome-grant refusals | **APPROVED** 2026-12-02: refusals for `PAUSED`, `DAILY_CAP` and temporary `BUDGET_EXHAUSTED`, and transient technical failures, stay claimable later; `INVITER_CAP` refusals stay final; a credited grant is never issued twice; a deferred claim is not a liability, reserved balance or promise of funding; every retry re-evaluates eligibility, caps, budget and freeze state atomically | — |
| D57 (G-3) | Grant eligibility separate from membership | **APPROVED** 2026-12-02: a permitted join with unmet grant eligibility (inviter account age, community age, temporary inviter suspension) makes no terminal grant decision; claimable later with atomic re-evaluation, original invitation attribution, D56 retry rules, final inviter cap, no duplicate or cap bypass, no liability before success; neutral machine-readable reason | — |
| D58 | Origin/CSRF failure code | **APPROVED** 2026-12-02: `403 CSRF_FAILED` for failed Origin/CSRF validation (incl. public login operations), no private details; `FORBIDDEN` for ordinary authorization failures | — |
| D59 | YapBet-first beta roadmap | **APPROVED** 2026-12-02: closed beta on native YAP on a real testnet first; full YapWallet, YapScan and YapLab after the first closed beta; minimum supporting infrastructure only ([roadmap](../plans/roadmap.md), [dependencies](../plans/ecosystem-dependencies.md)) | — |
| D60 | Community closure in M1.5 | **APPROVED** 2026-12-02: closure refused while unresolved markets, challenges or other community obligations exist; no void cascade before M1.8; guard enforced transactionally against concurrent creation. **Extended** 2026-12-02 (M1.5 acceptance): a welcome grant deferred before closure stays claimable after closure under every D56/D57 rule; new invitations and memberships in a closed community are refused | — |
| D61 | Account deletion timing | **APPROVED** 2026-12-02: deletion stays in M1.9 — deferred from M1.5, still a closed-beta readiness requirement | — |
| D62 (DEC-4) | Initial staff passkey enrolment | **APPROVED** 2026-12-02: one-time operator-issued CLI code — CSPRNG, bound to one staff account and the enrolment purpose, valid 10 min, stored only as a keyed hash, atomic single use (also under concurrency), rate-limited and replay-protected, never in logs/audit/evidence, WebAuthn user verification required, audited issuance/revocation/enrolment without secrets, never usable as ordinary staff authentication or step-up; enrolment kept distinct from credential recovery (no implicit recovery bypass); `webauthn==3.0.1` accepted subject to dependency verification; no custom WebAuthn cryptography | — |
| D63–D75 | M1.6 gap-analysis decisions (DEC-1…13) | **APPROVED** 2026-12-02 — names-hidden-safe settlement, zero-stake forecasts, provisional D7/D8/D36/D37/D42, staff cancel in M1.8, review requests, screening drafts for owner review, consent drafts, random pseudonyms, SEC-MA2 kept, feeds, scores at settlement, doc fixes, first-issuance-wins exclusion ([details](#m16-gap-analysis-acceptance-owner-2026-12-02)) | — |
| D76–D79 | M1.6 foundation follow-up | **APPROVED** 2026-12-02 — influence declarations (creator and participants, YES/NO/UNSURE, names-hidden protected), keyword matches only review, comments without holds, review decisions audit-only ([details](#m16-foundation-follow-up-decisions-owner-2026-12-02)) | — |
| D80–D87 | M1.6 final acceptance | **APPROVED** 2026-12-03 — full-display-name screening, no 0 % clamp (unavailable estimate), `INFLUENCE_DECLARATION_CONFLICT`, SEC-X4 classes, author-facing review reasons, legacy grant-exclusion backfill, draft-revision API by M1.10, dictionaries provisionally accepted ([details](#m16-final-acceptance-decisions-owner-2026-12-03)) | — |
| D46 | Post-close metadata in names-hidden markets | **ACCEPTED** 2026-12-02: padding to a power of two (min 8), hash-sorted leaves and payout lines, no `seq`/`first_seq` | owner |
| D3′ | Integration model for the testnet alpha | **ACCEPTED** 2026-12-02: Model A — reserve-backed YAP ledger with self-custody exit | owner |
| D25′ | Withdrawal fees | **ACCEPTED** 2026-12-02: deducted from the withdrawal, incl. the 1 YAP account-creation surcharge for new addresses | owner |
| D26′ | Insolvency and shutdown (testnet) | **ACCEPTED** 2026-12-02: freeze + notice + owner remedy, no silent haircut; ≥ 30 days' shutdown notice | owner |
| D47 | Zero-stake forecasts | **ACCEPTED** 2026-12-02: allowed and scored; no economic effect | owner |
| D48 | Chain gateway implementation | **ACCEPTED** 2026-12-02: separate process; YapChain CLI bridge first, SDK service later | owner |
| D49 | Alpha wallet | **ACCEPTED** 2026-12-02: minimal YapWallet for non-technical cohorts; CLI for E2E and technical testers. **AMENDED** 2026-12-02 (M1.5 acceptance, with D59): a full YapWallet GUI is **not** a prerequisite for the first experimental closed beta; the YapChain CLI wallet, independent wallet ownership, safe deposit and withdrawal instructions and the minimal supporting infrastructure remain mandatory; full YapWallet and YapScan are deferred until after the first closed beta | owner |
| D50 | Alpha network | **ACCEPTED** 2026-12-02: a closed YapChain testnet (YapChain M5) with YapBet's own full node | owner |
| D51 | Reserve topology and limits | **ACCEPTED** 2026-12-02: hot (cap 5 000 YAP) / cold / anchor addresses; 1 000 YAP per user per day; review above 100 YAP | owner |
| D52 | Anchoring in the alpha | **ACCEPTED** 2026-12-02: daily periodic anchors; critical checkpoints deferred | owner |
| D53 | Withdrawal addresses | **ACCEPTED** 2026-12-02: verified by a deposit; otherwise step-up + 24 h cooling-off | owner |
| D54 | Deposit attribution | **ACCEPTED** 2026-12-02: random rotatable deposit code in the memo; suspense otherwise | owner |
| D55 | Reserve reports | **ACCEPTED** 2026-12-02: daily signed consistency report with per-member inclusion proofs; not a solvency proof | owner |

## Details

### D1 — Product direction — APPROVED (2026-12-01)

- Options: **A** private social prediction markets for existing communities · **B** play-money forecasting and
  reputation platform · **C** Web3-native social prediction platform with verifiable history · **D** team
  forecasting without stakes · **E** chat-bot-only product ([positioning](positioning.md)).
- **Decision:** A — private social prediction markets for existing communities — is the primary direction.
  Future public communities are **not excluded**.
- Elements of B (forecasting skill) and D (probability-only markets) remain candidate features; their role in
  retention is a hypothesis to validate (A3, A6). C's verifiability depends on D3.
- Dependencies: none. Unblocks M0.2.

### D2 — Wallet requirement for core use — APPROVED for the MVP (2026-12-01)

- Owner: points-only initial MVP; no wallet. From S2 (revised stages), external user-controlled wallets for
  deposits and withdrawals, introduced together with YAP balances.
- M0.3 proposal (stage numbers before revision): no wallet in S0–S2 (play needs none); passkeys only for login; S3 supports external
  user-controlled wallets for deposits and withdrawals ([wallet design §6](../architecture/wallet-design.md#6-recommended-wallet-approach)).

M0.1 text:

- Options: (a) external wallet required for every prediction (I1) · (b) embedded wallet created automatically
  with user-controlled keys (I4) · (c) no wallet; in-app balance only (I0/I2) · (d) no wallet to start, optional
  wallet later.
- Recommendation: for the closed alpha, (c) — no wallet, follows from D4. For the product after alpha, decide
  together with D3: in any case **no separate wallet installation and no crypto vocabulary** should be needed
  to join and make a first prediction.
- Dependencies: D3, A2, client-side SDK availability (for b).

### D3 — Chain integration model — APPROVED as planned direction, with constraints (2026-12-01)

- Owner: H1 accepted as the planned direction. Constraints: no user-facing YAP liabilities before a working
  withdrawal mechanism exists; points never migrated or converted; wallet-native integration remains a possible
  future alternative. Stages revised: S0 points · S1 anchoring · S2 YAP ledger with deposits and withdrawals ·
  S3 wallet UX and automation · S4 optional research.

- M0.3 recommendation: **H1** — reserve-backed internal ledger for play, self-custody exit, public reserve,
  daily anchoring; stages S0 points → S1 anchoring → S2 YAP communities → S3 exit → S4 optional research;
  points never migrated ([chain integration §5](../architecture/chain-integration.md#5-recommendation-and-staged-path),
  ADR-0004). Rejected as production direction: I1 (onboarding), I4 (privacy, per-member surcharge, key
  custody in a web page), I2 alone (no exit), H2. I3 excluded by the owner.

M0.1 text:

- Options: **I0** off-chain points · **I1** external wallet per prediction · **I2** backed custodial ledger ·
  **I3** operator-held user keys · **I4** wallet-native with embedded client-side wallet · hybrids
  ([chain integration concepts](../architecture/chain-integration-concepts.md)).
- Status: **I0 acceptable for product validation; I3 rejected for the initial product; I2 not approved as final;
  final choice among I1, I2, I4 or a hybrid deferred to M0.3.**
- Recommendation: none final. M0.3 should compare I2, I4 and an I2/I4 hybrid using the M0.2 mechanism, alpha
  evidence (A3, A7), the availability of a client-side SDK (A10) and a reviewed recovery design.
- Dependencies: M0.2, YapChain M2.8.5 SDK (and a client-side variant for I4), M2.10 YapWallet (I1).

### D4 — Prototype and closed alpha before the SDK — APPROVED (2026-12-01)

- Options: wait for the SDK · build on I0 before the SDK.
- **Decision:** an off-chain, points-based prototype and closed alpha are permitted before SDK availability.
  Points **must not be represented as YAP**. YapBet **must not promise conversion, redemption or future
  monetary value** of points.
- Dependencies: none. Consequence: alpha copy says "points"; no "migrates to YAP later" statements.

### D5 — Login methods — PROPOSED (M0.3)

- M0.3 proposal: email magic link + optional passkeys (WebAuthn) as **login only**; Telegram Login later; step-up
  re-authentication for withdrawals ([system design §5](../architecture/system-design.md#5-authentication-and-authorization)).

M0.1 text:

- Options: email magic link · Telegram Login · Discord OAuth · Google / Microsoft OAuth · passkeys.
- Recommendation: email magic link + Telegram Login for the alpha; evaluate passkeys together with I4 (D3).
- Dependencies: D11, D3, M0.4 (stack), data-protection review for OAuth providers.

### D6 — Markets about community members — APPROVED (2026-12-01)

- Options: banned entirely · allowed with the member's consent · allowed without consent.
- **Decision:** member-specific markets that are otherwise permitted require that member's **consent**.
  **Sensitive, humiliating and harmful personal topics remain prohibited regardless of consent.**
- Open detail: the exact prohibited category list. Proposal in
  [product risks §8](product-risks.md#8-harassment-and-sensitive-personal-markets) for owner confirmation.
- Dependencies: none; legal review item 10 (operator liability).

### D7 — Default resolution and dispute process — PROPOSED (M0.3)

- M0.3 proposal: [resolution and disputes §7](../architecture/resolution-and-disputes.md#7-defaults-proposed-for-the-mvp-d7):
  position-based reviewer eligibility; named reviewer → eligible admin → eligible-member vote → event void;
  48 h window; no appeals; operator correction only for bugs or proven fraud.

M0.1 text:

- Options: resolver = creator / designated member / admin / community vote; dispute window 24 h / 48 h / 72 h /
  community-configurable; dispute decided by admins other than the resolver / vote of non-participants /
  original resolver.
- Recommendation: designated resolver (default: creator, warned if they predict); 48 h window, configurable;
  disputes decided by admins other than the resolver, falling back to a vote of members without a position;
  cancel-and-refund as a first-class outcome.
- Dependencies: D15 (refund and cancellation semantics depend on the mechanism).

### D8 — Market visibility modes — PROPOSED (M0.3)

- Terminology (owner, M0.3 acceptance): use honest wording for interface-level identity hiding; the mode is
  renamed **Hidden Identity**; a minimum of three predictors does not guarantee anonymity
  ([privacy model §3.1](../architecture/privacy-model.md#31-inference-risks-in-hidden-identity-mode)).
- M0.3 proposal: Open (default) and interface-level Anonymous (now Hidden Identity) (communities ≥ 4 members, aggregates after ≥ 3
  predictors, coarsened, batched) in the MVP; Blind and cryptographic techniques later
  ([privacy model](../architecture/privacy-model.md), ADR-0009). Two-person challenges are always named between
  the parties.

Earlier text:

- Modes to explore (owner, 2026-12-01): **Open** (identities and predictions visible within the community) ·
  **Anonymous** (aggregate information visible, participant identities hidden in the interface) · **Blind**
  (predictions hidden until the market closes). Per-community or per-market choice is part of the exploration.
- Constraint: these are **interface-level privacy** modes; the operator still holds identities and
  predictions, and on-chain models (I1/I4) may expose stakes publicly. None of them is cryptographic
  anonymity, and product copy must not suggest otherwise.
- M0.1 recommendation superseded: Open by default with Blind as an option remains a candidate, not a decision.
- Dependencies: D15 (a visible price conflicts with Blind), D3 (on-chain exposure), A5.

### D9 — Data retention and deletion — OPEN

- Options: keep forever · fixed retention period · deletion on request · combination.
- Recommendation: member export and deletion on request; community history retained for a fixed period after
  community deletion (proposal: 12 months); nothing personal on chain.
- Dependencies: data-protection review (risks §13 item 6), D3 (on-chain data cannot be deleted).

### D10 — Languages — CLARIFIED (2026-12-01)

- Options: EN only · RU + EN · RU only.
- Owner: **RU and EN are the initial language candidates.**
- Dependencies: alpha cohorts.

### D11 — First chat platform — CLARIFIED (2026-12-01)

- Options: Telegram · Discord · Microsoft Teams · Slack · none.
- Owner: **Telegram is the first chat integration candidate, not a mandatory alpha dependency.** The alpha
  must work without any chat integration.
- Dependencies: A8, D5.

### D12 — Product name — APPROVED (2026-12-01)

- Options: keep "YapBet" · rename · keep as brand with a neutral product sub-name for workplaces.
- **Decision: keep YapBet.** Alpha hypothesis H8 remains useful as feedback, not as a naming gate.
- Dependencies: alpha evidence; legal/app-store review (risks §13 item 8).

### D13 — Yapped integration scope — DEFERRED (2026-12-01)

- Options: none · deep link "make it a market" · shared identity · shared achievements.
- Owner: **Yapped integration is deferred.** M0.1 note kept for later: deep link only; no markets created
  automatically about quoted people.
- Dependencies: D6, Yapped roadmap.

### D14 — Minimum age and eligibility — APPROVED (2026-12-01)

- Options: no minimum · 16+ · 18+.
- **Decision: the initial product is an adult-only play-money experience.** The exact age threshold per
  jurisdiction is subject to legal review.
- Dependencies: legal review (risks §13 item 7), app-store policies.

### D15 — Market mechanism, starting balances, seasons vs balances — APPROVED (mechanism), partly open

- **Decision (owner, 2026-12-01):** user-funded pari-mutuel pools and two-person challenges, zero rake, no
  operator liquidity; 1 000 non-convertible points for the prototype. Open: how seasons interact with balances;
  source of real YAP for allowances (if YAP replaces points).

M0.1 text, kept for history:

- Candidate mechanisms (non-exhaustive): parimutuel pools · peer-to-peer fixed odds · CPMM · LMSR ·
  probability-only forecasts scored with a proper scoring rule.
- Status: **undecided; M0.1 makes no recommendation.**
- Dependencies: D1; inputs in [research/economics](../../research/economics/README.md).

## M0.3 architecture decisions (proposed 2026-12-01)

Details in `docs/architecture/` and the [ADRs](../architecture/adr/README.md).

### D16 — Architecture style — APPROVED (2026-12-01): modular monolith
- Options: modular monolith · small service-oriented architecture.
- Recommendation: modular monolith with one chain-gateway process (ADR-0002). Depends on: —.

### D17 — Technology stack — APPROVED (2026-12-01): Python/FastAPI, PostgreSQL, React/TypeScript
- Options: Python/FastAPI · Python/Django · TypeScript full stack (Next.js + Prisma) · Go; PostgreSQL in all.
- Recommendation: PostgreSQL + Python/FastAPI/SQLAlchemy/Alembic + React/TypeScript/Vite PWA + Caddy (ADR-0003);
  main alternative TypeScript full stack. Depends on: D16.

### D18 — Reserve key and withdrawal-limit policy — PROPOSED
- Proposal: hot/cold/anchor addresses; hot balance cap (≤ 5 % of liabilities or fixed); per-user and daily
  withdrawal limits enforced by the gateway; cooling-off for new withdrawal addresses; gateway key unlock method
  (unattended vs manual) is an owner trade-off. Depends on: D3.

### D19 — Wallet approach and YapWallet relationship — APPROVED (2026-12-01): YapWallet independent
- Options: YapWallet independent first · YapBet as first embedded consumer.
- Recommendation: YapWallet independent; YapBet integrates by address and memo deposit codes; embedded wallet only
  as S4 research, preferably owned by YapWallet; no roadmap change (ADR-0005). Depends on: D3.

### D20 — Source of YAP for allowances and fee float — OPEN (reaffirmed 2026-12-01)
- Options: faucet allocation · treasury grant (YapChain governance) · owner's YAP · no allowances (deposits only).
- No recommendation from M0.3 (economic/ecosystem decision). Needed by S1 (anchor fees: 0.365 YAP/year plus
  1.001 YAP once on testnet-2) and S2. Under the revised stages, allowance YAP is withdrawable from the first day
  of S2.

### D21 — YapChain interface request — DEFERRED (owner, 2026-12-01)
- Need: per-address incoming-transfer history with memo (deposit attribution, S2). Today only block scanning via
  CometBFT RPC. Options: request it for the M2.8.5/M2.9 interface · rely on block scanning · use YapScan.
- Owner: deferred until the SDK and explorer integration contracts are reviewed; no new YapChain functionality is
  requested. YapScan is evaluated as a discovery/display provider that is never trusted alone for credits,
  finality or non-execution ([chain integration §6.1](../architecture/chain-integration.md#61-incoming-transfer-history-for-deposit-attribution)).

### D22 — Two-person challenge disagreement — APPROVED (owner 2026-12-03, D115; wording: M1.7 blocking decisions §1.2)
- Proposal: mutual confirmation; optional arbiter agreed at acceptance; otherwise a jointly accepted eligible
  member; otherwise event void (ADR-0010).

### D23 — Minimum verification mechanism — APPROVED direction (2026-12-01)
- Approved: operator-signed receipts and verifiable community logs. Proposal details: per-community hash-chained
  log with signed heads + commitments C1–C5 + export + open verification tool; S1 daily periodic anchor
  (`Burn{1 yip}` with memo); critical market checkpoints a later candidate (ADR-0008). Formats: M0.5.

### D24 — Balance scope — PROPOSED
- Options: per community · per user global · both.
- Proposal: points per user per community; YAP per user globally (ADR-0006).

### D25 — Account-creation surcharge payer (from D-M7) — PROPOSED
- Under H1 the surcharge never arises in play; on a withdrawal to a never-funded address it is deducted from the
  withdrawal and shown before confirmation. (Under I4 it would be unavoidable per member.)

### D26 — Residual obligations and shutdown — PROPOSED, owner choices open
- Proposal: balances ≥ fee + 1 yip always withdrawable; at shutdown ≥ 90 days' notice and the operator pays the
  network fee of each member's final withdrawal. Open: treatment of unclaimed balances after the window (keep
  claimable / return to last deposit sender / burn) and of insolvency (top-up vs pro rata).

### D27 — YAP communities vs points communities — OPEN
- Options: new YAP communities · new YAP seasons inside existing communities (asset fixed per season).
- Constraint: no balance migration either way (D4).
- If seasons are chosen, ADR-0006's "asset fixed per community" becomes "asset fixed per season".

### D28–D34 — UX decisions from the M0.4 prototype

**M0.4 acceptance (owner, 2026-12-02): M0.4 and M0.4.1 accepted at `b09b8c5e1ee877486516fb1fdb145470f5378cb3`.
D28–D34 are accepted as working product defaults, subject to future real-user validation. They are design
choices, not empirical findings.**

**M0.4.1 (owner, 2026-12-01): recorded as provisional UX defaults pending owner interaction and real-user
validation** — D28 Social Ledger; D29 optional probability; D30 Names hidden; D31 pool shares and current payout
multipliers; D32 challenge confirmation retained; D33 concise receipt with expandable technical details; D34 Brier
ordering with provisional status. The alternatives stay available as prototype switches where applicable.

M0.4 text:

- D28 visual direction: "Ledger & Ink" selected over "Group Chat" and "Scoreboard"
  ([visual identity](../design/visual-identity.md)). PROPOSED.
- D29–D33 correspond to experiments X2, X8, X1, X3, X9 ([UX experiments](../design/ux-experiments.md)); each has a
  prototype switch and a default that is a design choice, not a finding. Decide after the owner-led validation round
  ([script](../research/m0.4-validation-script.md)).
- D34: ranked members are listed above provisional ones regardless of Brier (P-4), which can look unfair; options:
  keep with an explanation, sort by tier, or show personal calibration before rank. OPEN.


### D35–D55 — MVP decisions (M0.5, revised in M0.5.1)

Full text (question, recommended choice, alternatives, consequences, whether it blocks implementation or the alpha)
of every open decision is in [MVP decisions](../spec/decisions.md). The specification follows
the recommended defaults; none is approved until the owner says so. Legal questions L1–L11 are listed there and in
[auth and security §13](../spec/auth-and-security.md#13-technical-requirements-vs-unresolved-legal-requirements).


### Standalone alpha final decisions (owner, 2026-12-04)

- **Currency identity.** "YAP" is the ordinary user-facing currency name and symbol in both modes; the temporary
  "YAP credits" / "YC" branding is removed. 6 decimals and integer yip accounting are unchanged. Provenance and
  deployment identity stay machine-readable (`/capabilities` mode, `economy.id`, `economy.backed`, `external_value`);
  Standalone receipts are never conflated with chain-backed receipts. Onboarding, participant rules and technical
  views state that YAP here is an internal game currency isolated to this deployment, with no deposits or withdrawals,
  not native YapChain YAP, with no guaranteed conversion, redemption or monetary value; the same name does not mean
  the same asset. Ordinary gameplay stays infrastructure-agnostic.
- **Issuance.** The cap is set at `init-mode` (production 10,000 YAP = 10 000 000 000 yip, an argument and not code);
  the welcome grant is 100 YAP; issuance goes into the grant budget only, with no automatic replenishment and no
  arbitrary member balance creation. No second operator is required; instead issuance needs explicit operator
  confirmation (`confirm_amount` echoes `amount`), fresh privileged authentication (step-up) and durable audit
  evidence. The admin CLI is dev/test only: it needs `--confirm-amount` and refuses `YAPBET_ENVIRONMENT=production`.
- **Economy statement:** deferred; no canonical change.
- **Exclusions (PF-01/PF-02):** approved; tests prove they cannot be bypassed (stakes, forecasts including zero-stake,
  dispute claims and votes, replayed and concurrent requests); comments stay allowed.
- **D126 revised.** The 24 h soak is DEFERRED as an explicit owner-approved deferral, not a pass; it is replaced by a
  short representative benchmark inside the 512 MiB budget. Target: the existing VPS (1 vCPU, 1 GiB RAM, 15 GB disk),
  512 MiB budget.
- **D124 migration demonstration:** DEFERRED as an alpha prerequisite; still required before the YapChain-backed beta.
- **Scope freeze.** Only fixes for the alpha publication; no new features. Publication is not participant admission.
