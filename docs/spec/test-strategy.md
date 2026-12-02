# Test and Acceptance Strategy

Status: **DRAFT (M0.5)**. How the MVP is verified, from pure functions to restore drills, and how the M0.5
specification artefacts themselves are validated (§9). Test ids are stable and referenced from the
[M1 roadmap](m1-roadmap.md); security test ids `T-SEC-*` are defined in
[auth and security §14](auth-and-security.md) and only placed into layers here.

## 1. Principles

| # | Principle |
|---|---|
| TS-1 | **Real PostgreSQL only.** Every test that touches the database runs on the same PostgreSQL major version as production. SQLite or in-memory substitutes are never used: locking (`FOR UPDATE`, `SKIP LOCKED`), `timestamptz`, constraints, triggers and isolation behaviour are part of what is tested. |
| TS-2 | **Independent oracles for money.** Settlement and accounting are checked against vectors produced from the accepted M0.2 reference ([economic vectors](vectors/economics/)), not against the implementation's own output. Reputation is checked against [its vectors](vectors/reputation/board-cases.json). |
| TS-3 | **Fail closed is tested.** Every invariant has a test that breaks it on purpose and observes the stop (REQ-N1). |
| TS-4 | **Privacy is tested on the wire**, on every endpoint, including error bodies and timing, not only in the UI. |
| TS-5 | **Determinism.** Tests do not depend on wall-clock time or ordering luck. Time moves only through the test clock (§2.1); randomised tests print and accept a seed. |
| TS-6 | **No unmeasured claims.** Performance tests in M1.8 *measure*; they do not assert targets the owner has not set ([operations §12](deployment-and-operations.md)). |
| TS-7 | Every requirement group maps to at least one blocking layer (§8). |

## 2. Test infrastructure

### 2.1 Test clock

All deadline comparisons in SQL go through one function, `yb_now()`, which in production is exactly
`clock_timestamp()` (TIME-1). Test databases replace it with `clock_timestamp() + (SELECT offset FROM test_clock)`;
the harness advances `test_clock.offset` and calls `advance_due`. The production readiness check
([operations §4](deployment-and-operations.md)) verifies that `yb_now()` has the production definition and that no
`test_clock` table exists. This is the only test hook in production code.

The wrapper is part of TIME-1 ([state machines §2](domain-state-machines.md#2-authoritative-time)).

### 2.2 PostgreSQL

| Context | How |
|---|---|
| Local | `testcontainers` (Python) starts a disposable PostgreSQL container per test session; each test runs in a fresh database created from a template migrated once per session |
| CI | a GitHub Actions `services: postgres` container with the pinned image digest; same template approach |
| Data checksums | test clusters are initialised with `--data-checksums` like production |
| Roles | tests connect with the application role (no DDL, append-only grants, SEC-DB1/2), never as superuser, except migration tests |

### 2.3 Fixtures

Domain objects are created through the service layer (or the API), never by inserting rows, so that ledger and log
effects always exist. A fixture builder (`community(members=4).market(close_in=…)…`) keeps tests short.

## 3. Layers

| Layer | Id prefix | Tooling | Runs | Blocking in CI from |
|---|---|---|---|---|
| L1 Unit | `T-UNIT` | pytest; Vitest | every push | M1.1 |
| L2 Economic reference | `T-ECO` | pytest reading `docs/spec/vectors/economics/*.json` | every push | M1.3 |
| L3 Reputation reference | `T-REP` | pytest reading `docs/spec/vectors/reputation/board-cases.json` | every push | M1.6 |
| L4 PostgreSQL integration | `T-DB` | pytest + real PostgreSQL | every push | M1.1 |
| L5 Concurrency | `T-CONC` | pytest, threads/processes, real PostgreSQL | every push (fast set), nightly (long set) | M1.3 |
| L6 Property-based | `T-PROP` | Hypothesis (pinned), real PostgreSQL for stateful tests | every push (bounded examples), nightly (more) | M1.3 |
| L7 API contract | `T-API` | Schemathesis (pinned) against the OpenAPI document; spectral-style lint in §9 | every push | M1.2 |
| L8 Authorization and privacy | `T-SEC`, `T-PRV` | pytest generated from the OpenAPI document and the permission matrix | every push | M1.2 (SEC), M1.3 (PRV) |
| L9 Browser E2E | `T-E2E` | Playwright (Chromium, Firefox, WebKit) against Docker Compose | every push (Chromium), nightly (all) | M1.7 |
| L10 Accessibility | `T-A11Y` | axe via Playwright; manual passes | every push (axe); before alpha (manual) | M1.7 |
| L11 Backup and restore | `T-BAK` | scripted drills against Compose | nightly in CI (small DB); monthly on the host | M1.8 |
| L12 Crash recovery | `T-CRASH` | worker/API killed with `SIGKILL` at injected points | nightly | M1.5 |
| L13 Security regression | `T-SEC`, `T-SECREG` | pytest, ZAP baseline scan (pinned), dependency audit | every push; ZAP nightly | M1.8 |
| L14 Migrations | `T-MIG` | Alembic up/down on real PostgreSQL with data | every push | M1.1 |
| L15 Operations | `T-OPS` | health/readiness, alert rules, log scan | every push (health), M1.8 drills | M1.8 |

### 3.1 L1 Unit (`T-UNIT`)

Pure functions without I/O: settlement port (`settle`), challenge matching (`A = floor(a·F/c)`), validation of
market and challenge drafts, canonical encoding (JCS) and hashing helpers, `cmid`/`pmid` derivation with fixed keys,
Brier and board ordering, time helpers (season of a timestamp), error-code mapping. Frontend: format helpers,
i18n completeness (`ru` satisfies `en`), view hooks with recorded API fixtures.

### 3.2 L2 Economic reference (`T-ECO`)

| Test | Checks |
|---|---|
| T-ECO-01 | `settle()` reproduces every case of `pool-settlement.json` exactly (kind, reason, every payout line, residual recipient) |
| T-ECO-02 | `cutoff-settlement.json`: late predictions refunded, eligible ones settled by the reference |
| T-ECO-03 | `challenge-settlement.json`: matched stakes, released remainder, winner `A + F`, voids |
| T-ECO-04 | `placement-checks.json`: min stake, cap, balance, same-side rules |
| T-ECO-05 | The same vectors through the **database path**: predictions placed through the service, market settled by the worker, postings compared line by line (L4) |
| T-ECO-06 | Frontend estimates (`domain/` port) still agree with the reference on the M0.2 fixture set (kept from the prototype) |

The vector format is described with the vectors ([economic vectors](vectors/economics/)); the generator is
[`tools/gen_economic_vectors.py`](tools/gen_economic_vectors.py), which itself cross-checks the M0.2 reference
against an independent re-implementation.

### 3.3 L4 PostgreSQL integration (`T-DB`)

Constraints and triggers (append-only rejection of `UPDATE`/`DELETE`, `CHECK`s, unique keys of
[state machines §9.2](domain-state-machines.md#92-internal-keys)); every transition of the market and challenge
tables M1–M16 and H1–H15 through the service layer, including the guard that rejects it; ledger conservation and
invariants of [accounting](accounting-invariants.md) after each test (an autouse fixture runs the invariant check at
teardown); community-log hash chain and signed heads; outbox written in the same transaction; `advance` applying
several due transitions in order; idempotency key storage and replay.

### 3.4 L5 Concurrency (`T-CONC`) and L6 property tests (`T-PROP`)

Concurrency cases are enumerated in [`vectors/economics/concurrency-cases.md`](vectors/economics/concurrency-cases.md)
(written with the accounting invariants). Each case becomes a test that starts N real connections, synchronises them
on a barrier (or an advisory lock held by the test) right before the contended statement, and asserts the outcome
table of [state machines §8.2](domain-state-machines.md#82-races-and-their-outcomes):

| Test | Race |
|---|---|
| T-CONC-01 | prediction vs close at `close_at ± 1 ms` on the test clock: accepted iff `t < close_at`, never both "accepted" and "closed before it" |
| T-CONC-02 | two predictions by one member in two sessions using the last points: exactly one `INSUFFICIENT_BALANCE`, no negative balance |
| T-CONC-03 | the same request retried concurrently with one idempotency key: one effect, identical responses |
| T-CONC-04 | two settlement workers on one market: one settlement row, one set of postings |
| T-CONC-05 | dispute vs window end; proposal vs admin fallback; decision vs moderation removal |
| T-CONC-06 | challenge accept vs withdraw vs expiry |
| T-CONC-07 | policy change vs market creation (version recorded) |
| T-CONC-08 | 20 parallel actions in one community: log index gap-free, chain valid |
| T-CONC-09 | lock order: a randomised mix of all operations for 60 s produces no deadlock errors (`40P01`) — nightly |

Property tests (Hypothesis):

| Test | Property |
|---|---|
| T-PROP-01 | for random prediction sets and outcomes, `settle()` conserves points, never pays a negative amount, and matches the reference |
| T-PROP-02 | stateful model (`RuleBasedStateMachine`) of a community: random sequences of join, predict, revise, close, propose, dispute, decide, cancel, challenge actions and clock advances against real PostgreSQL; after each step: Σ balances + Σ locked = Σ issued; no balance < 0; log chain valid; every settled item has exactly one settlement |
| T-PROP-03 | idempotency: replaying any prefix of the action sequence with the same keys changes nothing |
| T-PROP-04 | reputation: board ordering is a total preorder consistent with exact comparison; recomputation from facts equals stored `forecast_score` rows |
| T-PROP-05 | canonical encoding round-trips and hashes are stable under key reordering of the input object |

### 3.5 L7 API contract (`T-API`)

| Test | Checks |
|---|---|
| T-API-01 | Schemathesis runs every operation of the OpenAPI document with generated inputs as an authenticated member of a seeded community: no `5xx`, every response validates against its schema, documented status codes only |
| T-API-02 | every state-changing operation with a session requires `Idempotency-Key` (`400 IDEMPOTENCY_KEY_REQUIRED` without it), except the naturally idempotent and single-use-credential operations of [API §5.1](api.md#51-which-operations), where it is optional or not used; same key + same request → byte-identical replay with `Idempotent-Replayed: true`; same key + different request fingerprint → `422 IDEMPOTENCY_KEY_REUSED` |
| T-API-03 | every response has `server_time` and `X-Request-Id`; errors are `application/problem+json` objects with `type`, `title`, `status`, `code`, `detail`, `instance`, `request_id`, `server_time` (plus `params` and, for `VALIDATION_FAILED`, `errors[]`) per [API §3.1](api.md#31-problem-details), and `code` is in the enumeration documented for that operation and status |
| T-API-04 | the committed generated TypeScript client equals a fresh generation (frontend drift check) |
| T-API-05 | pagination: cursors stable under concurrent inserts; no duplicates or gaps |
| T-API-06 | every error code has EN and RU UI strings ([frontend §5](frontend-integration.md#5-errors)) |

### 3.6 L8 Authorization and privacy (`T-SEC`, `T-PRV`)

Authorization: `T-SEC-20` … `T-SEC-25` (cross-community access matrix generated from the OpenAPI document, permission
matrix allow/deny per role), plus conflict-of-interest guards (resolver/reviewer/voter eligibility) as `T-DB` cases.

Names-hidden leak tests (`T-PRV`), run against **every endpoint** with a seeded names-hidden market in a 5-member
community where member X predicted:

| Test | Checks |
|---|---|
| T-PRV-01 | No response body visible to Y ≠ X (any endpoint, any status, including `4xx` errors and validation messages) contains X's user id, cmid, display name, avatar seed or position for that market |
| T-PRV-02 | Activity feed, notifications, emails (outbox), community log export and the community-log API contain no per-prediction entry for that market (PRV-T); only opening, close and outcome |
| T-PRV-03 | Aggregates: not shown below 3 predictors; rounding and 30-minute batching respected; consecutive reads within a batch are identical |
| T-PRV-04 | Boards and profiles: names-hidden contributions absent from live boards and from other members' profile figures; present only after season finalisation ([reputation §5](reputation.md#5-names-hidden-markets-on-the-boards)) |
| T-PRV-05 | Balances of other members are not exposed by any endpoint |
| T-PRV-06 | Timing: for Y, the latency distribution of `getMarket` for a names-hidden market does not depend on whether X has a position (difference of medians within the noise of 200 paired samples; reported, not tuned to a target) |
| T-PRV-07 | Error-path equivalence: an action that would reveal membership of a position (e.g. "join dispute" by a non-participant) returns the same code and body as for a participant who cannot act for another reason, where the privacy requirements demand it |
| T-PRV-08 | Admin and owner sessions see the same as members for names-hidden markets; only the operator reveal path (SEC-ST7) shows identities and writes an audit event |

The exact rule list comes from [privacy requirements](privacy-requirements.md); every `PRV-*` rule gets at least one
`T-PRV` test. `T-PRV-09` … `T-PRV-15` (aggregate batching, reviewer and vote rules, pseudonyms, exports, deletion,
retention, notification sets) are defined in
[privacy requirements §11](privacy-requirements.md#11-acceptance-tests-privacy) and belong to this layer.

### 3.7 L9 Browser E2E (`T-E2E`) and L10 accessibility (`T-A11Y`)

| Test | Flow (owner's flows A–I, [frontend §4.2](frontend-integration.md#42-flows-ai)) |
|---|---|
| T-E2E-A … T-E2E-I | flows A–I against the real stack; two or more browser contexts with separate sessions; time moved with the test clock |
| T-E2E-F2 | dispute with nobody eligible → refund |
| T-E2E-ERR | failure states: network failure with retry using the same key, `MARKET_CLOSED` refetch, `TERMS_CHANGED`, session expiry with draft restore |
| T-E2E-WIRE | flow I records all API responses and asserts no foreign identity (T-PRV-01 from the browser's view) |
| T-A11Y-01 | axe WCAG 2.0/2.1 A/AA on every route, light and dark, EN and RU (ported from `prototype/e2e/a11y.spec.ts`) |
| T-A11Y-02 | keyboard-only flows B and C; focus moves to `#main` on navigation |
| T-A11Y-03 | fixed bars never cover primary actions at 360/390/430 px; no horizontal overflow (EN/RU/pseudo-locale) |
| T-A11Y-04 | reduced motion respected |
| T-A11Y-M | manual: keyboard pass all screens; NVDA + Firefox and VoiceOver + Safari iOS on flows A, B, C, F, H; recorded in the M1.8 report |

### 3.8 L11 Backup and restore (`T-BAK`)

| Test | Checks |
|---|---|
| T-BAK-01 | full backup + WAL archive of a seeded instance; restore to a scratch instance; row counts and invariant check pass; community-log and audit chains verify; signed heads re-issued |
| T-BAK-02 | point-in-time restore to a timestamp between two settlements: state equals the state at that time; receipts issued after it are reported as "after restore point" by the receipt cross-check ([operations §7.3](deployment-and-operations.md#73-real-restore-incident)) |
| T-BAK-03 | deletion journal re-applied after restore (`T-SEC-29`) |
| T-BAK-04 | backup staleness alert fires when archiving is stopped |
| T-BAK-05 | restore with the escrowed backup key only (no host access), from the off-site copy — performed once on the host before the alpha |

### 3.9 L12 Crash recovery (`T-CRASH`)

A failpoint mechanism (environment-enabled only in test builds) lets a test stop a process with `SIGKILL` at named
points: before commit of a settlement, after commit before outbox dispatch, during `advance_due` batch, during
`signed_heads`, during an evidence upload, during `season_finalise`.

| Test | Expectation |
|---|---|
| T-CRASH-01 | kill before settlement commit: nothing settled; after restart the worker settles exactly once |
| T-CRASH-02 | kill after commit, before notifications: settlement once; notifications sent once (outbox keys) |
| T-CRASH-03 | kill the API during a prediction: client retry with the same key yields one prediction |
| T-CRASH-04 | kill PostgreSQL (`docker kill`) during load; on restart invariants hold and no partial effects exist |
| T-CRASH-05 | two workers, one killed mid-batch: `SKIP LOCKED` lets the other proceed; no item processed twice |

### 3.10 L13 Security regression (`T-SECREG`)

All `T-SEC-*` tests of [auth and security §14](auth-and-security.md); OWASP ZAP baseline scan against the Compose
stack (nightly, findings triaged); dependency audit (`pip-audit`, `npm audit --omit=dev`) failing on known
high/critical vulnerabilities with a documented exception file; a test per fixed security bug, named after the
issue; secret scan of the repository (gitleaks, pinned).

### 3.11 L14 Migrations (`T-MIG`)

| Test | Checks |
|---|---|
| T-MIG-01 | `upgrade head` from empty equals the reference DDL ([schema](schema/ddl.sql)) — compared with `pg_dump --schema-only` normalised |
| T-MIG-02 | every migration upgrades a database filled by the fixture builder at the previous head, and the invariant check passes afterwards |
| T-MIG-03 | expand/contract: the previous application release runs its integration smoke set against the new schema (backward compatibility for rollback, [operations §8](deployment-and-operations.md)) |
| T-MIG-04 | downgrade exists and works for the last migration (development aid; production rollback does not rely on it) |
| T-MIG-05 | migrations run as the owner role; the application role still lacks DDL rights afterwards |

### 3.12 L15 Operations (`T-OPS`)

Liveness and readiness semantics (readiness fails when migrations are not at head, the signing key is missing,
`yb_now()` is not the production definition, or the invariant check has failed); each alert rule fires on its
synthetic condition; the log scan finds no email addresses, tokens or raw IPs outside the allowed fields.

## 4. Acceptance suites per milestone

Each milestone of the [M1 roadmap](m1-roadmap.md) lists its required tests. The acceptance run of a milestone is
the full CI pipeline green on the milestone commit plus the manual items listed for it, recorded in the milestone
report with commit hash, PostgreSQL version and tool versions.

## 5. Coverage expectations

Line coverage is reported, not gated. Gates are behavioural: every transition (M1–M16, H1–H15) has a positive and a
negative test; every error code is produced by at least one test; every `REQ`, `INV`/`ACC`, `PRV`, `SEC` id appears
in at least one test name or docstring (a CI script checks the id list against the specification).

## 6. Flaky tests

A flaky test is quarantined only with an issue and an owner; quarantined tests still run and report. Concurrency
tests that fail intermittently are treated as product bugs until shown otherwise.

## 7. Test data and privacy

Test data is fictional (as in the prototype). No production data is copied into test or staging environments;
restore drills run on the host into a scratch instance that is destroyed after the check.

## 8. Requirement groups to layers

● blocking coverage, ○ supporting.

| Group | L1 | L2/L3 | L4 | L5/L6 | L7 | L8 | L9/L10 | L11/L12 | L13 | L14/L15 |
|---|---|---|---|---|---|---|---|---|---|---|
| REQ-B boundaries (no chain deps, no money features, private, adults, zero rake, RU/EN, wording) | ○ | ● (B5 zero rake) | ○ | | ● (no transfer/purchase operations exist) | ● (no discovery) | ● (B6 RU/EN, B7 copy lint) | | ○ | ● (dependency check: no blockchain packages) |
| REQ-A accounts | ● | | ● | | ● | ● (T-SEC-01…11) | ● (login, account screens) | | ● | |
| REQ-C communities, invitations | ● | | ● (allowance once, re-join) | ○ | ● | ● (T-SEC-15, 20–25) | ● (flow A) | | ○ | |
| REQ-M markets | ● | | ● (M1–M16) | ● (close races) | ● | ● | ● (flows B, E) | ○ | ○ | |
| REQ-P predictions | ● | ● (placement checks) | ● | ● (balance/cap races, idempotency) | ● | ● (PRV for hidden) | ● (flows B, D) | ● (T-CRASH-03) | | |
| REQ-H challenges | ● | ● (challenge vectors) | ● (H1–H15) | ● (accept vs withdraw) | ● | ● | ● (flow C) | | ○ | |
| REQ-R resolution, disputes, settlement | ● | ● | ● | ● (settlement once) | ● | ● (eligibility) | ● (flows B, D, E, F) | ● (T-CRASH-01/02) | | |
| REQ-S moderation, safety | ● (screening) | | ● | | ● | ● (staff, T-SEC-19, 27) | ○ (report dialog) | | ● | |
| REQ-V privacy, export, deletion | ○ | | ● (retention job, tombstones) | | ● | ● (T-PRV-*) | ● (flow I, T-E2E-WIRE) | ● (T-BAK-03) | ● | ○ |
| REQ-N non-functional | ○ | ● (N1 fail closed via invariants) | ● (N2 ledger, N4 DB clock) | ● (N3 idempotency) | ● (N3) | | ● (N5 a11y, N6 mobile, N7 no third parties) | ● (N10 recovery) | | ● (N9 measured in M1.8, N10 drills) |

Reputation ([reputation](reputation.md)) belongs to REQ-P4/REQ-H6 and is covered by L3 (`T-REP-01` vectors),
`T-PROP-04`, `T-PRV-04` and flow G.

## 9. Validating the specification artefacts

The M0.5 artefacts are checked by scripts in [`docs/spec/tools/`](tools/). All commands run from the repository
root. Python scripts use the standard library unless noted; Node scripts use Node's built-in `crypto`.

| Artefact | Command | Requires | Passes when |
|---|---|---|---|
| Reference DDL ([schema/ddl.sql](schema/ddl.sql)) | `docs/spec/tools/validate_ddl.sh` | Docker; image from `PG_IMAGE` (default `postgres:18.1`) | the DDL applies to an empty database, `schema/ddl-smoke-test.sql` passes, and the DDL applies again to a second empty database; the container is removed |
| Economic vectors | `python3 docs/spec/tools/gen_economic_vectors.py && git diff --exit-code -- docs/spec/vectors/economics/` | Python ≥ 3.11; `research/economics/` | regeneration is byte-identical (the generator also cross-checks the M0.2 reference against an independent re-implementation) |
| OpenAPI ([openapi/yapbet-api.yaml](openapi/yapbet-api.yaml)) | `docs/spec/tools/validate_openapi.sh` | the validator named in the script (pinned) | the document is valid OpenAPI 3.1 and passes the script's lint rules |
| Crypto vectors ([vectors/crypto/](vectors/crypto/)) | `uv run --no-project --with rfc8785==0.1.4 --with cryptography==50.0.2 python docs/spec/tools/gen_crypto_vectors.py --check` (exact pins as in the script header) | `uv`; the two pinned packages | regeneration in memory equals the committed files and the built-in reference verifier passes |
| Crypto vectors, independent check | `node docs/spec/tools/verify_crypto_vectors.mjs` | Node ≥ 20 (built-in `crypto`, Ed25519) | a second implementation in another language reproduces every hash and verifies every signature |
| JSON Schemas ([schemas/](schemas/)) | `python3 docs/spec/tools/validate_schemas.py` | as stated in the script | every schema is valid and every example/vector instance validates against its schema |
| Reputation vectors | `python3 docs/spec/tools/gen_reputation_vectors.py --check` | Python ≥ 3.11, standard library only | the committed [board-cases.json](vectors/reputation/board-cases.json) equals a fresh generation and the hand checks of [reputation §10](reputation.md#10-worked-examples) pass |
| Links | `python3 tools/check_links.py` | Python | no broken relative link or anchor |

CI (`.github/workflows/ci.yml` has `frontend`, `browser`, `economics`, `docs` and, since M0.5, the job
**`spec`** that runs, on every push and pull request, all generators in check mode (economic, crypto,
reputation regeneration + `git diff --exit-code`), `verify_crypto_vectors.mjs`, `validate_schemas.py`,
`validate_openapi.sh` and `validate_ddl.sh` (Docker is available on GitHub-hosted Ubuntu runners). All of them are
**blocking**.

## 10. CI evolution for M1

Jobs to add (pinned actions by commit SHA, as today; timeouts on every job):

| Job | From | Content |
|---|---|---|
| `spec` | M0.5 | §9 |
| `backend-lint` | M1.1 | ruff (lint + format check), mypy `--strict` on the backend package, import-linter contracts for module boundaries (modular monolith, D16) |
| `backend-unit` | M1.1 | L1, L2, L3 |
| `backend-db` | M1.1 | L4, L14, fast L5 and bounded L6 against a `services: postgres` container (pinned image digest, `--data-checksums`) |
| `api-contract` | M1.2 | L7 (Schemathesis), T-API-04 client drift, L8 authorization and privacy |
| `web` | M1.7 | lint, typecheck, Vitest, build of `web/` |
| `e2e` | M1.7 | Docker Compose stack (api, worker, postgres, Caddy with internal CA), Playwright Chromium flows A–I and axe; Firefox and WebKit nightly |
| `nightly` (scheduled) | M1.5 | long concurrency and property runs, crash-recovery suite, backup/restore drill on a small dataset, ZAP baseline, all browsers |
| `security` | M1.8 | `pip-audit`, `npm audit`, gitleaks, container image scan (Trivy, pinned), SBOM generation |
| `images` | M1.8 | reproducible container builds (pinned base image digests), pushed only from `main` after all jobs pass |

`prototype` jobs (`frontend`, `browser`, `economics`) keep running until the prototype is retired at the end of
M1.9 ([frontend FE-1](frontend-integration.md#1-decisions-in-this-document)); `economics` stays as long as
`research/economics/` is the normative reference.
