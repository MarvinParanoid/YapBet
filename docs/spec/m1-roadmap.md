# M1 Implementation Roadmap (points-based closed alpha)

Status: **DRAFT (M0.5) — proposal for owner approval**. Breaks the M1 build of the points-only MVP (stage S0) into
nine milestones, M1.1–M1.9. Each is independently reviewable, ends with **owner acceptance**, and starts only after
the previous one is accepted (as in the [main roadmap](../plans/roadmap.md)). **Nothing in M1 depends on YapChain**,
YapWallet, YapScan or any blockchain library (REQ-B1). No dates are given; no performance is promised (REQ-N9).
Tests named here are defined in the [test strategy](test-strategy.md).

## 0. Proposed M1.1 scope (summary)

M1.1 delivers a running, tested, empty backend skeleton on real PostgreSQL with CI, plus the pure canonical-format
core that every later milestone signs and hashes with:

- `backend/` Python package (FastAPI API + worker entry points) with module boundaries of the modular monolith
  (D16) enforced by import-linter; pinned dependencies with hashes.
- PostgreSQL 18 with Alembic: baseline migration creating the roles, extensions, `yb_now()`, the idempotency,
  outbox, worker-heartbeat, audit-log and job tables; the reference [DDL](schema/ddl.sql) checked against
  migrations from day one for the tables that exist (T-MIG-01).
- Cross-cutting infrastructure: transaction helper with the lock order of [state machines §8.1](domain-state-machines.md#81-lock-order-deadlock-avoidance),
  `Idempotency-Key` middleware, error model (RFC 9457 problem objects with `code`, `detail`, `params`, `request_id`, [API §3](api.md#3-error-model)), `server_time` on every response,
  request ids, JSON logging without personal data, `/healthz` and `/readyz`.
- Worker skeleton: `advance_due` loop with `FOR UPDATE SKIP LOCKED` (no domain transitions yet), heartbeat,
  `outbox_dispatch` to a development email sink, failpoint hooks for crash tests.
- Canonical-format core library (pure): JCS encoding, tagged SHA-256, Ed25519 sign/verify, `cmid`/`pmid`
  derivation — reproducing the [crypto vectors](vectors/crypto/).
- Docker Compose development stack (api, worker, postgres, Caddy) and test infrastructure (testcontainers, fixture
  builder, test clock).
- CI jobs `spec`, `backend-lint`, `backend-unit`, `backend-db` (real PostgreSQL service), all blocking; the
  prototype jobs unchanged.

## 1. Naming and changes to the main roadmap

Before M0.5 the [main roadmap](../plans/roadmap.md) used **M1.0 Closed alpha build** and **M1.1 Closed alpha run**.
The renaming below (D44) is applied in the main roadmap as a proposal:

| Old | New |
|---|---|
| M1.0 Closed alpha build (S0) | **M1.1–M1.9** as below (M1.9 = closed-alpha readiness, go/no-go to start the run) |
| M1.1 Closed alpha run (6–8 weeks) | **M1.10 Closed alpha run** (unchanged content: [roadmap §3](../plans/roadmap.md#3-lightweight-closed-alpha-validation-plan)) |
| M2.3 Beta "depends on M1.1 go" | "depends on **M1.10** go" |

## 2. Ordering decisions

| Change vs the suggested order | Reason |
|---|---|
| **Canonical-format core in M1.1** (pure library only) | every later milestone creates log entries or receipts; the library is pure, has its own vectors and is cheapest to get right before any state depends on it |
| **Ledger core and community-log core in M1.2**, not M1.3 | joining a community issues the allowance (REQ-C4) — a ledger posting — and community-level events (policy and role changes, member removal, SEC-ST5) are log entries; every state change must commit with its ledger and log effects ([state machines §1](domain-state-machines.md#1-principles)). M1.3 then adds stake postings and prediction receipts on top |
| **Challenge outcome (H8–H15) in M1.5**, not M1.4 | proposing, confirming and disputing a challenge outcome share the evidence module, dispute-window mechanics, decider logic and the settlement transaction with markets; M1.4 covers the challenge lifecycle up to close (H1–H7) |
| **Data export and account deletion in M1.6** | the export bundle uses the same verification format as receipts and log exports built in M1.6 |
| Frontend after the API (M1.7) | the API contract is fixed in M0.5; the frontend integrates against a complete, tested backend; component tests use recorded responses validated against the OpenAPI document. Earlier milestones are demonstrated through API tests and a scripted demo |

Dependency chain: M1.1 → M1.2 → M1.3 → M1.4 → M1.5 → M1.6 → M1.7 → M1.8 → M1.9. M1.4 could run in parallel with
late M1.3 work, but sequential acceptance is kept for a solo developer.

## 3. Common rules for every milestone

| Rule | Statement |
|---|---|
| Definition of done | all listed tests exist and pass in CI on the milestone commit; the specification documents touched are updated in the same milestone (deviations recorded in a milestone report under `docs/research/`); a demo script shows the milestone's behaviour |
| Acceptance | the owner reviews the report (scope delivered, deviations, test evidence, open issues) and accepts or requests changes; acceptance is recorded in the roadmap acceptance table with the commit hash |
| Commits and push | local commits; pushing per the owner's instructions at acceptance |
| Global stop conditions | stop and escalate to the owner when: (1) an economic or crypto vector cannot be reproduced; (2) an invariant fails for an unexplained reason; (3) a requirement or decision in the specification proves contradictory or unimplementable without changing an accepted decision (D1–D34) or a `REQ`; (4) anything would require a blockchain dependency, real-money feature or third-party script; (5) a privacy rule cannot be met on some channel; (6) estimated remaining work for the milestone exceeds the original estimate by more than 50 %; (7) a dependency's licence is not permissive or compatible (GPL-only server components need an owner decision) |
| Out of scope for all of M1 | YAP, chain gateway, anchoring, wallets (S1+); Telegram; multiple-outcome markets; Blind markets; native apps; public discovery; AMMs or order books; paid features |

## 4. Milestones

### M1.1 Backend foundation, PostgreSQL and CI

| Aspect | Content |
|---|---|
| Scope | §0 |
| Deliverables | `backend/` package and `pyproject.toml` with pinned, hashed dependencies; Alembic baseline; `compose.yaml` for development; `ops/` skeleton (Caddyfile for development); canonical core library; CI jobs; M1.1 report |
| Dependencies | M0.5 accepted; owner decisions: none blocking (D17 stack approved) |
| Non-goals | any domain endpoint (users, communities, markets); authentication; production deployment; frontend changes |
| Acceptance criteria | `docker compose up` starts api, worker, postgres and Caddy locally; `/readyz` reports each check; an idempotent demo endpoint (test-only) proves key replay; the worker processes a synthetic due item exactly once with two workers running; crypto vectors reproduced; CI green with real PostgreSQL |
| Required tests | T-UNIT (canonical core against crypto vectors), T-DB (append-only trigger, idempotency storage), T-MIG-01/05, T-CONC-03 (idempotency race on the demo endpoint), T-CRASH-05 (two workers), T-OPS (health/readiness), `spec` job (§9 of the test strategy) |
| Stop conditions | PostgreSQL behaviour needed by the design (e.g. `SKIP LOCKED` semantics, `timestamptz` precision) differs from the specification; crypto vectors disagree between Python and the Node verifier; CI cannot run a PostgreSQL service |

### M1.2 Authentication, users and communities

| Aspect | Content |
|---|---|
| Scope | email one-time login (link + code), sign-up with age confirmation (REQ-A1, A2, B4), sessions, CSRF, rate limits, optional passkeys (D5), account settings (name, language, email change), staff accounts and step-up (REQ-A5); communities (create, policy versions, roles, owner transfer, leave, remove, close as a flag without the void cascade), invitations (REQ-C1–C7); **ledger core** (accounts, balanced postings, allowance issuance once per membership, balance query, conservation invariant); **community-log core** (append with hash chain under the head lock, community-level entries, `signed_heads` job); audit log (SEC-AL*); `invariant_check` job for ledger and log; outbox emails (login, invitation) localised RU/EN |
| Deliverables | API operations for auth, users, communities, invitations, memberships, points history; migrations; email templates; M1.2 report |
| Dependencies | M1.1; owner decisions **D5** (login methods), **D24** (points per community), minimum age threshold (D14, legal); development uses an email sink, production provider decided by M1.8 (OPS-D2) |
| Non-goals | markets, predictions, challenges; community closure cascade (needs settlement, M1.5); data export and deletion (M1.6); UI (M1.7) |
| Acceptance criteria | a scripted demo: two users sign up, one creates a community and an invitation, the other joins and receives exactly one allowance; re-join grants nothing; policy change with `If-Match` and `VERSION_CONFLICT`; the community log verifies and its head is signed; every audit action listed in SEC-AL2 for these features is recorded |
| Required tests | T-SEC-01…16, T-SEC-20…25 (for existing endpoints), T-SEC-28; T-DB (ledger conservation, allowance key `allowance:{community}:{user}`); T-CONC-07 (policy vs creation, prepared for M1.3); T-API-01…03, 05 for the new operations; T-PROP-05 |
| Stop conditions | email enumeration or timing tests (T-SEC-02/03) cannot be passed with the chosen design; passkey library unsuitable (escalate D5: ship email-only); the log-head lock shows contention problems even in tests |

### M1.3 Markets, predictions and accounting ledger

| Aspect | Content |
|---|---|
| Scope | market creation with validation, prohibited-topic screening and hold for review (REQ-M1–M3, S1), subject consent (M2–M4), rules commitment and clarifications (REQ-M4), visibility `OPEN`/`NAMES_HIDDEN` (D8, D30); predictions with stake locking, cap, balance, same-side rules (REQ-P1–P3, P5), optional forecast and revisions (REQ-P4, D29), receipts (REQ-P6), private leaves for names-hidden markets; automatic close (M5) with the prediction-set commitment; `hidden_aggregates` job (PRV-A*); comments with pseudonyms (REQ-M7, PRV-C*); creator cancel before the first prediction (M6, nothing to refund); market feed, activity feed with privacy filtering; "waiting for you" tasks |
| Deliverables | API operations for markets, predictions, forecasts, comments, receipts list; `settle()` pure port (used for estimates and prepared for M1.5) reproducing the economic vectors; migrations; M1.3 report |
| Dependencies | M1.2; owner decisions **D8** (visibility modes), **D7** resolver/subject policy defaults (needed for the guards), privacy decisions of [privacy §10](privacy-requirements.md#10-decisions-needing-approval-or-review) that change guards (named reviewer may not predict in names-hidden markets, pseudonym assignment) |
| Non-goals | resolution, disputes, settlement, admin cancel with refunds (M1.5); challenges (M1.4); boards (M1.6) |
| Acceptance criteria | scripted demo of flow B up to close and of flow I up to close; names-hidden market responses contain no foreign identity; receipts verify with the canonical core; ledger conservation holds after randomised placement sequences |
| Required tests | T-ECO-01…04 (pure), T-DB (P1, P2 guards, M1–M6), T-CONC-01, 02, 03, 08, T-PROP-01, 02 (placement subset), 03; T-PRV-01…03, 05, 07, 09, 11 for the new endpoints; T-SEC-14, 19; T-API for new operations |
| Stop conditions | a privacy rule (PRV-T, PRV-A*) cannot be met without changing D29/D30/D31 behaviour; screening produces false-positive rates that block normal use in tests with real-world RU/EN phrases (escalate the term-list approach) |

### M1.4 Challenges

| Aspect | Content |
|---|---|
| Scope | challenge creation with lock of `a` (H1), partial acceptance with `A = floor(a·F/c)` and immediate release of `a − A` (H2, REQ-H2, D32 confirmation echo `terms_version` and `A`), decline, withdraw, expiry (H3–H5), mutual cancel (H6), close (H7); arbiter nomination at creation and acceptance; optional probabilities recorded on receipts (not scored, [reputation §3](reputation.md#3-challenges)); challenge block/cooldown rules (T-SEC-26); receipts and log entries |
| Deliverables | API operations for challenges; challenge settlement pure function (vectors) ready for M1.5; M1.4 report |
| Dependencies | M1.3 (ledger stake locks, receipts, screening); owner decision **D22** (disagreement procedure) confirmed before M1.5, not blocking here |
| Non-goals | outcome proposal, confirmation, disagreement, arbiter decision, settlement (M1.5) |
| Acceptance criteria | flow C up to close via API; challenge vectors reproduced; no terminal state holds points |
| Required tests | T-ECO-03, T-DB (H1–H7), T-CONC-06, T-PROP-02 (challenge actions added), T-SEC-26, T-API for new operations |
| Stop conditions | partial matching semantics in the vectors disagree with the state machines; `TERMS_CHANGED` cannot be produced deterministically for tests |

### M1.5 Resolution, disputes and settlement

| Aspect | Content |
|---|---|
| Scope | evidence (links, notes, image upload with re-encoding and metadata removal, REQ-R7); market resolution (M9), admin fallback and resolver-unavailable void (M10, REQ-R2), disputes, joining, decider selection, reviewer decisions, claims and votes (M11–M16, REQ-R3, R4); challenge outcome (H8–H15, REQ-H5, D22); the settlement transaction for all kinds incl. event-time cutoff (REQ-R5, R6), admin cancel and moderation removal as event voids (M7, M8, REQ-M5, S3), community closure cascade (REQ-C8); reports and the staff moderation API (REQ-S2, SEC-ST*); `forecast_score` rows at settlement ([reputation §8.1](reputation.md#81-forecast_score-rows)); settlement freeze and maintenance switches; operator corrections (issuance only, REQ-R8); invariant check freezes settlement on failure |
| Deliverables | API operations for resolution, evidence, disputes, votes, challenge outcomes, reports, staff actions, corrections; worker transitions for all deadlines; failpoints; M1.5 report |
| Dependencies | M1.4; owner decisions **D7** (resolution/dispute defaults), **D22** (challenge disagreement), the written abuse policy is not needed yet (identity reveal can ship disabled until M1.9) |
| Non-goals | boards and profiles (M1.6), exports (M1.6), UI (M1.7) |
| Acceptance criteria | flows B, C, D, E, F, F2 and I complete end to end through the API with the test clock; every settlement reproduces the economic vectors through the database path; a deliberately broken invariant freezes settlement and alerts in the log; killing the worker at every failpoint leads to exactly one settlement |
| Required tests | T-ECO-02, 05; T-DB (M7–M16, H8–H15); T-CONC-04, 05, 09; T-PROP-02 (full action set), 03; T-CRASH-01…05; T-SEC-17, 27; T-PRV for dispute, vote and settlement endpoints (T-PRV-01, 02, 07, 08, 10, 15); T-API for new operations |
| Stop conditions | settlement through the database path differs from the vectors in any line; a race in [state machines §8.2](domain-state-machines.md#82-races-and-their-outcomes) produces an outcome not in the table; the vote procedure cannot satisfy the privacy rules for names-hidden markets |

### M1.6 Reputation, receipts verification and exports

| Aspect | Content |
|---|---|
| Scope | results and forecasting boards, seasons, `season_finalise`, profiles ([reputation](reputation.md)); receipt verification: inclusion proofs for private leaves and settlement lines, log heads, community-log export, a verification tool (CLI in the repository and the browser view in M1.7) ([canonical formats](canonical-formats.md)); user data export (REQ-V2); account deletion with grace period and tombstones, retention job, deletion journal (REQ-V3, V4) |
| Deliverables | API operations for boards, profiles, proofs, exports, deletion; verification CLI; M1.6 report |
| Dependencies | M1.5; owner decisions **D15** (seasons; default calendar quarters UTC), **D9** (retention and deletion), reputation decisions R-1…R-6 |
| Non-goals | ranking by vs group; scoring challenges; public verification portal; anchoring (S1) |
| Acceptance criteria | the reputation vectors are reproduced by the backend; a member verifies their receipts and the community log from an export with the CLI on a machine without access to the server; deleting an account leaves ledger and logs consistent and the deleted user's name absent from every response |
| Required tests | T-REP-01 (vectors), T-PROP-04, T-PRV-04, 06, 12, 13, 14; T-SEC-24; T-BAK-03 (deletion journal, small scale); T-API for new operations |
| Stop conditions | a names-hidden contribution reaches a live board through any path; exports cannot be verified offline with the published formats; legal input on deletion contradicts the append-only design (escalate: tombstone semantics) |

### M1.7 Production frontend integration

| Aspect | Content |
|---|---|
| Scope | [frontend integration plan](frontend-integration.md): `web/` from the prototype's reusable code, generated typed client, TanStack Query, path router, screens 1–20 and flows A–I on the real API, new screens (login, account, consent, community creation, notifications, reports, challenge outcome, staff console), error mapping, session-expiry drafts, idempotent retries, `server_time` countdowns, RU/EN |
| Deliverables | `web/` package; production E2E suite (Playwright) and axe suite; screenshot set for the owner; M1.7 report |
| Dependencies | M1.6 |
| Non-goals | visual redesign (D28 baseline kept); native apps; push notifications; WebSocket/SSE |
| Acceptance criteria | flows A–I pass in Chromium against the Compose stack; axe clean in light and dark, EN and RU; mobile fixed-bar checks pass at 360/390/430 px; the owner reviews new screens and the screenshot set |
| Required tests | T-E2E-A…I, F2, ERR, WIRE; T-A11Y-01…04; T-API-04, 06; Vitest component tests with schema-validated fixtures |
| Stop conditions | a prototype interaction cannot be supported by the API without a contract change that affects privacy or money rules; the owner rejects new screens' direction |

### M1.8 Security, E2E and operational readiness

| Aspect | Content |
|---|---|
| Scope | production deployment per [deployment and operations](deployment-and-operations.md) on the chosen VPS (staging first); TLS, headers and CSP verified; monitoring and all alerts with runbooks; pgBackRest and restic with off-site copies; restore drills (weekly automated, pre-alpha manual on a separate VPS); security review of the implementation against [auth and security](auth-and-security.md) and the threat model's MVP blockers (T1, T2, T4, T7, T9, T16, T17, T20); ZAP baseline, dependency and image scans; manual keyboard and screen-reader passes; cross-browser E2E; **capacity measurements** ([operations §12](deployment-and-operations.md#12-capacity-measured-in-m18-not-assumed)) |
| Deliverables | `ops/` (Compose production file, Caddyfile, Prometheus rules, Alertmanager config, backup configuration, runbooks); security review report with findings and fixes; measurement report; restore drill record; M1.8 report |
| Dependencies | M1.7; owner decisions **OPS-D1…D5** (provider and region after legal review, email provider, off-site storage, alert channel, staging) |
| Non-goals | high availability, multi-host deployment, autoscaling, performance targets beyond what the owner sets after the measurements |
| Acceptance criteria | all CI jobs green incl. nightly; every alert fired once in staging by a synthetic condition; restore drill from the off-site copy with only escrowed keys succeeds and RTO is recorded; no open high/critical security finding; manual accessibility passes recorded; measurement report delivered with no unmeasured claims |
| Required tests | T-BAK-01…05, T-CRASH (nightly), T-SECREG (ZAP, audits, gitleaks), T-SEC-13, 18, 28, 29, T-A11Y-M, T-E2E in Firefox and WebKit, T-OPS (alerts, log scan) |
| Stop conditions | a restore drill fails or cannot be verified; a high/critical finding requires an architecture change; measurements show the per-community serialisation or the VPS class cannot serve the alpha size the owner wants (escalate: alpha size or design) |

### M1.9 Points-based closed-alpha readiness

| Aspect | Content |
|---|---|
| Scope | everything needed to start the alpha run with real people on points: legal blockers cleared or explicitly accepted by the owner (privacy notice, terms, age threshold, processor agreements, region, abuse policy for identity reveal); copy review (native RU, play-money statements, REQ-B7 wording); house-rules template; operator runbook rehearsal (freeze, restore, correction, moderation case, identity reveal disabled or enabled per policy); alpha measurement plan limited to counts and timings ([roadmap §3](../plans/roadmap.md#3-lightweight-closed-alpha-validation-plan)); onboarding package for the first community organiser; data deletion plan for after the alpha; retirement of the prototype (FE-1) |
| Deliverables | go/no-go checklist with evidence links; published privacy notice and terms (owner/legal); operator handbook; final prototype tag and CI cleanup; M1.9 report |
| Dependencies | M1.8; owner and legal sign-off |
| Non-goals | the alpha run itself (M1.10); new features; marketing; public sign-up |
| Acceptance criteria | owner signs the go/no-go checklist: all MVP-blocking threats mitigated, all `REQ` ids traced to passing tests, backups and restore verified within the last 7 days, legal items closed or accepted, first community organiser briefed |
| Required tests | full CI and nightly green on the release commit; a final restore drill; a dry run of flows A–I by the owner on production with test accounts (deleted afterwards) |
| Stop conditions | an unresolved legal blocker; a failed restore drill; an open privacy finding; the owner's own dry run reveals a flow that does not work as specified |

## 5. Owner decisions by milestone

| Before | Decisions |
|---|---|
| M1.2 | D5 login methods; D24 balance scope; age threshold (D14, legal) |
| M1.3 | D7 policy defaults (resolver/subject may predict); D8 visibility modes; privacy §10 guard changes |
| M1.5 | D22 challenge disagreement; D7 dispute procedure |
| M1.6 | D15 seasons (R-1); D9 retention and deletion; reputation R-2…R-6 |
| M1.8 | OPS-D1…D5 (hosting region, email, off-site storage, alert channel, staging) |
| M1.9 | all legal items; abuse policy for identity reveal; alpha size from M1.8 measurements |
