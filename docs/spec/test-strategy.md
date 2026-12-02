# Test and Acceptance Strategy

Status: **REVISED (M0.5.1, YapChain-first), awaiting owner acceptance**. How the MVP is verified, from pure
functions to restore drills and real YapChain networks, and how the specification artefacts themselves are validated
(§9). Test ids are stable and referenced from the [M1 roadmap](m1-roadmap.md); security test ids `T-SEC-*` are
defined in [auth and security §14](auth-and-security.md) and only placed into layers here.

M0.5.1 adds the **chain layers** (§2.4): an isolated in-process test adapter for unit and integration tests, a real
YapChain localnet in CI, and acceptance on a real YapChain testnet, which is **mandatory for alpha acceptance**
([YapChain-first](../architecture/yapchain-first.md), REQ-B1). Gateway and reserve tests: §3.13–§3.15.

## 1. Principles

| # | Principle |
|---|---|
| TS-1 | **Real PostgreSQL only.** Every test that touches the database runs on the same PostgreSQL major version as production. SQLite or in-memory substitutes are never used: locking (`FOR UPDATE`, `SKIP LOCKED`), `timestamptz`, constraints, triggers and isolation behaviour are part of what is tested. |
| TS-2 | **Independent oracles for money.** Settlement and accounting are checked against vectors produced from the accepted M0.2 reference ([economic vectors](vectors/economics/)), not against the implementation's own output. Reputation is checked against [its vectors](vectors/reputation/board-cases.json). |
| TS-3 | **Fail closed is tested.** Every invariant has a test that breaks it on purpose and observes the stop (REQ-N1). |
| TS-4 | **Privacy is tested on the wire**, on every endpoint, including error bodies and timing, not only in the UI. |
| TS-5 | **Determinism.** Tests do not depend on wall-clock time or ordering luck. Time moves only through the test clock (§2.1); randomised tests print and accept a seed. |
| TS-6 | **No unmeasured claims.** Performance tests in M1.11 *measure*; they do not assert targets the owner has not set ([operations §12](deployment-and-operations.md)). |
| TS-7 | Every requirement group maps to at least one blocking layer (§8). |
| TS-8 | **Mocks are never acceptance evidence for chain behaviour.** The isolated test adapter (§2.4) makes unit and integration tests fast and deterministic; every chain-facing behaviour it simulates is also tested against real YapChain (localnet in CI), and alpha acceptance runs on a real YapChain testnet. A milestone that touches the gateway is not accepted on adapter results alone. |
| TS-9 | **Pinned YapChain.** Every chain test names the YapChain commit (and image digests) it ran against; the pin changes only by an explicit commit in YapBet, with the conformance suite (T-CHAIN-CONF) re-run. |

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
effects always exist. A fixture builder (`community(members=4).market(close_in=…)…`) keeps tests short. YAP enters
a test only the way it enters production: a deposit observed by the watcher or a welcome grant from a grant budget
funded by an observed on-chain transfer (REQ-B9). There is no fixture that sets a balance.

### 2.4 Chain test environments

| Layer | What it is | Used for | Never used for |
|---|---|---|---|
| **C1 Isolated test adapter** | an in-process fake chain implementing the gateway's **node-facing port** (status with chain id and genesis hash, latest block time, account query, submit bytes, tx by id, `executed(sender, nonce)`, final-block stream with transactions to and from watched addresses) with YapChain v2 rules modelled: sequential nonces, failed transactions do not consume the nonce, admission window `[expires_at_ms − max_tx_ttl_ms, expires_at_ms]` by block time, `min_fee`, account-creation surcharge, memo ≤ 128 bytes, single-slot finality. Fault injection: lost responses, delayed or withheld inclusion, mempool loss, stalls (no blocks), a foreign transaction on a gateway nonce, wrong chain id or genesis hash. Signing is a fake signer producing deterministic opaque bytes | unit and integration tests of the gateway state machine, the watcher, reconciliation and the application above them (fast, deterministic, every push) | serialization and signature correctness (it never sees real YCS bytes); any acceptance decision |
| **C2 YapChain localnet in CI** | the real `yapd` + CometBFT from a **pinned YapChain commit**, started with YapChain's own tooling (`scripts/ops/yapnode.py localnet`, `deploy/compose/localnet.yml` and `fullnode.yml` in the YapChain repository): 4 validators (quorum 3 of 4) + 1 full node that plays YapBet's own node; the gateway uses the real `yap` CLI bridge against the full node; genesis-funded localnet keys stand in for the faucet | conformance of C1 (T-CHAIN-CONF), real signing and serialization through the CLI bridge, the gateway fault suite (T-GW) with real stalls, restarts and mempool loss, the end-to-end YAP flow on a real chain (T-E2E-YAP) | claims about a public network (latency, peers, operators) |
| **C3 Real YapChain testnet** | a reachable YapChain testnet operated outside YapBet (YapChain M5 "closed testnet", PROPOSED; or an interim network the owner approves) with YapBet's own full node, the production gateway configuration and the agreed faucet path | alpha acceptance (T-NET), operational rehearsals, the first end-to-end testnet slice | fault injection that affects other users of the network (only YapBet-side faults: own node restart, own gateway crash, own connectivity loss) |

Images for C2: the YapChain project builds `yapchain:local` and `yapchain-cometbft:local` **locally** with its build
script; it does not publish them today. YapBet CI therefore **builds them from the pinned YapChain commit** (checkout
at the pinned SHA, YapChain's own build script, cache keyed by commit SHA) or, once available, **pulls pinned
published images by digest**. Whether and where YapChain publishes images (registry, signing, tags, retention) is a
**YapChain-side decision**, recorded in the [ecosystem dependencies](../plans/ecosystem-dependencies.md); until then
YapBet CI also needs read access to the YapChain repository. Build time is not estimated here: YapChain's own CI
records it for its runners; YapBet measures it in M1.1 and decides on caching from that measurement.

The pin (`ops/yapchain.lock` in the implementation: commit SHA, image digests after build, protocol version, expected
`max_memo_bytes`, `min_fee`, `account_creation_fee`, `max_tx_ttl_ms`) is the single source for C1's modelled
parameters: the adapter reads the same file, and T-CHAIN-CONF fails if C1 and C2 disagree.

Initial pin: the accepted YapChain commit `093927a` (M2.8.4d accepted, protocol v2 implemented; the M2.8.4e acceptance
is in progress at the time of writing). The pin moves to the M2.8.4e and then the M2.8.5 accepted commits when
they exist. Until M2.8.5 publishes the integration contract, the ABCI queries `/tx/<tx_id>` and
`/executed/<address>/<nonce>` are an **internal YapChain interface**; tests that depend on them are marked
`internal-interface` and re-run on every pin change.

## 3. Layers

| Layer | Id prefix | Tooling | Runs | Blocking in CI from |
|---|---|---|---|---|
| L1 Unit | `T-UNIT` | pytest; Vitest | every push | M1.1 |
| L2 Economic reference | `T-ECO` | pytest reading `docs/spec/vectors/economics/*.json` | every push | M1.3 |
| L3 Reputation reference | `T-REP` | pytest reading `docs/spec/vectors/reputation/board-cases.json` | every push | M1.9 |
| L4 PostgreSQL integration | `T-DB` | pytest + real PostgreSQL | every push | M1.1 |
| L5 Concurrency | `T-CONC` | pytest, threads/processes, real PostgreSQL | every push (fast set), nightly (long set) | M1.2 |
| L6 Property-based | `T-PROP` | Hypothesis (pinned), real PostgreSQL for stateful tests, C1 adapter for chain steps | every push (bounded examples), nightly (more) | M1.2 |
| L7 API contract | `T-API` | Schemathesis (pinned) against the OpenAPI document; spectral-style lint in §9 | every push | M1.3 |
| L8 Authorization and privacy | `T-SEC`, `T-PRV` | pytest generated from the OpenAPI document and the permission matrix | every push | M1.3 (SEC subset), M1.5 (SEC), M1.6 (PRV) |
| L9 Browser E2E | `T-E2E` | Playwright (Chromium, Firefox, WebKit) against Docker Compose | every push (Chromium), nightly (all) | M1.10 |
| L10 Accessibility | `T-A11Y` | axe via Playwright; manual passes | every push (axe); before alpha (manual) | M1.10 |
| L11 Backup and restore | `T-BAK` | scripted drills against Compose (with C2 localnet for T-BAK-06) | nightly in CI (small DB); monthly on the host | M1.2 (T-BAK-06), M1.11 (rest) |
| L12 Crash recovery | `T-CRASH` | worker/API/gateway killed with `SIGKILL` at injected points | nightly | M1.2 |
| L13 Security regression | `T-SEC`, `T-SECREG` | pytest, ZAP baseline scan (pinned), dependency audit | every push; ZAP nightly | M1.11 |
| L14 Migrations | `T-MIG` | Alembic up/down on real PostgreSQL with data | every push | M1.1 |
| L15 Operations | `T-OPS` | health/readiness, alert rules, log scan | every push (health), M1.11 drills | M1.1 (health), M1.11 |
| L16 Chain adapter and gateway | `T-GW` (C1), `T-PROP-06…08` | pytest + real PostgreSQL + C1 adapter with fault injection | every push | M1.2 |
| L17 YapChain localnet | `T-CHAIN-CONF`, `T-GW` (C2 variants), `T-E2E-YAP` | pytest driving the real gateway, CLI bridge and a pinned 4-validator + 1 full-node localnet | conformance and smoke on every push to `main` and on pull requests that touch the gateway, the pin or the chain tables; full fault suite nightly | M1.1 (smoke), M1.2 (gateway), M1.3 (E2E) |
| L18 Real testnet acceptance | `T-NET` | scripted acceptance run against a real YapChain testnet with YapBet's own full node; manual items recorded | per milestone acceptance and before the alpha (not in CI) | M1.4, M1.12 |

### 3.1 L1 Unit (`T-UNIT`)

Pure functions without I/O: settlement port (`settle`), challenge matching (`A = floor(a·F/c)`), validation of
market and challenge drafts, canonical encoding (JCS) and hashing helpers, `cmid`/`pmid` derivation with fixed keys,
Brier and board ordering, time helpers (season of a timestamp), error-code mapping, yip ↔ YAP formatting and parsing
(no floating point; 6 decimals; decimal strings in the API), deposit-code generation and parsing, Bech32m `tyap1…`
address validation with the network HRP, withdrawal fee preview (`min_fee` + creation surcharge), memo length. Frontend: format helpers,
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
| T-CONC-02 | two predictions by one member in two sessions using the last YAP: exactly one `INSUFFICIENT_BALANCE`, no negative balance |
| T-CONC-03 | the same request retried concurrently with one idempotency key: one effect, identical responses |
| T-CONC-04 | two settlement workers on one market: one settlement row, one set of postings |
| T-CONC-05 | dispute vs window end; proposal vs admin fallback; decision vs moderation removal |
| T-CONC-06 | challenge accept vs withdraw vs expiry |
| T-CONC-07 | policy change vs market creation (version recorded) |
| T-CONC-08 | 20 parallel actions in one community: log index gap-free, chain valid |
| T-CONC-09 | lock order: a randomised mix of all operations for 60 s produces no deadlock errors (`40P01`) — nightly |
| T-CONC-10 | withdrawal request vs prediction using the same last YAP; two withdrawal requests vs the daily limit ([state machines §11.5](domain-state-machines.md#115-races-added-by-yap-flows)) |
| T-CONC-11 | grant on two parallel sign-up completions: one grant; grant vs budget exhaustion: never below zero |
| T-CONC-12 | reconciliation failure while a withdrawal is being approved: nothing is signed |

Property tests (Hypothesis):

| Test | Property |
|---|---|
| T-PROP-01 | for random prediction sets and outcomes, `settle()` conserves yip, never pays a negative amount, and matches the reference |
| T-PROP-02 | stateful model (`RuleBasedStateMachine`) of a community: random sequences of join, grant, deposit (via C1), predict, revise, zero-stake forecast, close, propose, dispute, decide, cancel, challenge, withdraw actions and clock advances against real PostgreSQL; after each step: ledger balanced, no balance < 0 except `chain_reserve`, log chain valid, every settled item has exactly one settlement, and the reserve identity of T-PROP-06 holds |
| T-PROP-03 | idempotency: replaying any prefix of the action sequence with the same keys changes nothing |
| T-PROP-04 | reputation: board ordering is a total preorder consistent with exact comparison; recomputation from facts equals stored `forecast_score` rows |
| T-PROP-05 | canonical encoding round-trips and hashes are stable under key reordering of the input object |
| T-PROP-06 | **reserve identity** ([accounting invariants](accounting-invariants.md)): for random interleavings of deposits (valid code, unknown code, below minimum, failed code ≠ 0), grants, budget funding, stakes, settlements, withdrawals (final, ambiguous then final, not executed then re-signed with the same nonce), anchors and fees, executed on C1 with random fault injection: at every reconciliation point the on-chain hot + cold balances equal Σ user available + Σ escrow + Σ pending withdrawals + suspense + operator fees + operator equity, with in-flight intents accounted by state; the identity never holds "by luck" after a fault (the test also checks each term against an independent model) |
| T-PROP-07 | **one-to-one mapping**: every reserve transaction on the (adapter) chain maps to exactly one obligation, every fulfilled obligation to exactly one executed transaction; no obligation ever has two executed transactions; no nonce is allocated twice |
| T-PROP-08 | **adapter conformance by differential testing** (nightly, C1 vs C2): the same random sequence of signed transfers (valid, duplicate, wrong nonce, expired, to new and existing accounts, oversize memo) gives the same accept/execute outcomes, nonces and balances on C1 and on localnet |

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
| T-PRV-05 | Balances, deposit codes, withdrawal addresses and YapChain transaction ids of other members are not exposed by any endpoint; no deposit or withdrawal memo or amount is tied to a market |
| T-PRV-06 | Timing: for Y, the latency distribution of `getMarket` for a names-hidden market does not depend on whether X has a position (difference of medians within the noise of 200 paired samples; reported, not tuned to a target) |
| T-PRV-07 | Error-path equivalence: an action that would reveal membership of a position (e.g. "join dispute" by a non-participant) returns the same code and body as for a participant who cannot act for another reason, where the privacy requirements demand it |
| T-PRV-08 | Admin and owner sessions see the same as members for names-hidden markets; only the operator reveal path (SEC-ST7) shows identities and writes an audit event |

The exact rule list comes from [privacy requirements](privacy-requirements.md); every `PRV-*` rule gets at least one
`T-PRV` test. `T-PRV-09` … `T-PRV-15` (aggregate batching, reviewer and vote rules, pseudonyms, exports, deletion,
retention, notification sets) are defined in
[privacy requirements §11](privacy-requirements.md#11-acceptance-tests-privacy) and belong to this layer, as do the
updated `T-PRV-13` (deletion by closing), `T-PRV-21` and `T-PRV-22` (account deletion with YAP: fee-free final
withdrawal, `KEEP_CLAIMABLE`, opt-in `FORFEIT`, deposits after execution to suspense; ledger side in vector `LED-17`)
and `T-SEC-44` (public reserve reads without a session: address publication, reserve status `PASS` / `INCONCLUSIVE` /
`SHORTFALL` / `SURPLUS`, reports with `publication = PUBLIC` only, merged totals, cohort minimums) from
[auth and security](auth-and-security.md).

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
| T-A11Y-M | manual: keyboard pass all screens; NVDA + Firefox and VoiceOver + Safari iOS on flows A, B, C, F, H; recorded in the M1.11 report |

### 3.8 L11 Backup and restore (`T-BAK`)

| Test | Checks |
|---|---|
| T-BAK-01 | full backup + WAL archive of a seeded instance; restore to a scratch instance; row counts and invariant check pass; community-log and audit chains verify; signed heads re-issued |
| T-BAK-02 | point-in-time restore to a timestamp between two settlements: state equals the state at that time; receipts issued after it are reported as "after restore point" by the receipt cross-check ([operations §7.3](deployment-and-operations.md#73-real-restore-incident)) |
| T-BAK-03 | deletion journal re-applied after restore (`T-SEC-29`) |
| T-BAK-04 | backup staleness alert fires when archiving is stopped |
| T-BAK-05 | restore with the escrowed backup key only (no host access), from the off-site copy — performed once on the host before the alpha |
| T-BAK-06 | **restore → reconcile with the chain** (C2): take a backup, then credit a deposit, sign and broadcast one withdrawal and finalise another; restore to the backup point; on restart the gateway is in reconcile mode, withdrawals are frozen; the watcher re-derives the deposit from its restored cursor (one credit); intents lost by the restore are detected because `nonce(sender)` on chain exceeds the highest persisted nonce; every reserve transaction after the restored cursor is matched to an obligation or reported as unmatched; withdrawals resume only after zero unmatched transactions and a passing reserve identity (REQ-N10). Unmatched outflows are never resolved automatically |

### 3.9 L12 Crash recovery (`T-CRASH`)

A failpoint mechanism (environment-enabled only in test builds) lets a test stop a process with `SIGKILL` at named
points: before commit of a settlement, after commit before outbox dispatch, during `advance_due` batch, during
`signed_heads`, during an evidence upload, during `season_finalise`, and at every gateway step (T-GW-01).

| Test | Expectation |
|---|---|
| T-CRASH-01 | kill before settlement commit: nothing settled; after restart the worker settles exactly once |
| T-CRASH-02 | kill after commit, before notifications: settlement once; notifications sent once (outbox keys) |
| T-CRASH-03 | kill the API during a prediction: client retry with the same key yields one prediction |
| T-CRASH-04 | kill PostgreSQL (`docker kill`) during load; on restart invariants hold and no partial effects exist |
| T-CRASH-05 | two workers, one killed mid-batch: `SKIP LOCKED` lets the other proceed; no item processed twice |
| T-CRASH-06 | kill the gateway and the full node together (C2) while intents are `BROADCAST` and a deposit is in an unprocessed final block: after restart each intent ends `FINAL` once, the deposit is credited once |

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
`yb_now()` is not the production definition, or the invariant check has failed); the API stays ready while the chain
is stalled (REQ-N12); gateway readiness fails on a node chain id or genesis hash mismatch, a missing or
world-readable key file, or `HALTED`; each alert rule — including the chain alerts of
[operations §6](deployment-and-operations.md#6-monitoring-and-alerting) — fires on its synthetic condition (on C2 for
stall, lag and halt); the log scan finds no email addresses, tokens, raw IPs, keystore passwords or signed
transaction bytes outside the allowed fields; the application container has no access to any gateway key file.

### 3.13 Chain conformance (`T-CHAIN-CONF`) and gateway tests (`T-GW`)

The ledger-side chain, crash and concurrency cases **T-CHAIN-01…24**, **T-CRASH-12…18** and **T-CONC-21…37**
(gateway crash points around signing, journal and broadcast, ambiguous broadcast, expiry with nonce proof, CheckTx
`ERR_EXPIRED` not a proof, both transaction identifiers, gateway fee ceiling and decoded-bytes verification, foreign
nonce → `HALTED`, chain stall, double observation, restore with later deposits and with journal entries newer than the
database, cancellation of withdrawals, returns and sweeps against nonce allocation, signing, broadcast, execution and
replacement, nonce re-binding, consistent reconciliation cuts, `INCONCLUSIVE` bounds, `SURPLUS`, `SHORTFALL`,
escalation and the freeze table, grant caps, the fee-free final withdrawal, and the YAP races of [state machines §11.5](domain-state-machines.md#11-yap-flows-deposits-withdrawals-chain-intents-grants))
are defined in [concurrency cases](vectors/economics/concurrency-cases.md) and run in L4 (PostgreSQL + C1) and, where
they involve the chain, again in L17 (C2).

`T-CHAIN-CONF` is one suite run against both C1 and C2 (TS-8, TS-9): chain id and genesis hash reported; `min_fee`
enforced; a transfer to a non-existent account requires the creation surcharge and creates it; sequential nonces; a
transaction failing in a block does not consume the nonce; the admission window by block time (too early, inside,
after expiry); memo of 128 bytes accepted and 129 rejected; `executed(sender, nonce)` and tx lookup by id; finality of
a committed block; identical bytes submitted twice execute once.

Gateway tests run on C1 (every push) and, where marked **C2**, on the pinned localnet (pull requests touching the
gateway; full set nightly). Each test asserts at the end: exactly-once per obligation, one ledger posting per
fulfilled obligation, no new nonce for an obligation while an earlier attempt could execute, and the reserve
identity.

| Test | Scenario | Expected |
|---|---|---|
| T-GW-01 | **crash at each step** (C1 and C2): `SIGKILL` after the obligation row; after nonce allocation; after signing before the bytes are persisted; after persisting before the first broadcast; after broadcast before recording it; after observing `FINAL` before the ledger posting; during the posting | on restart the gateway resumes at the recorded step; bytes never persisted were never broadcast, so re-signing the **same** nonce is allowed only in that case; otherwise only identical bytes are re-sent; one execution, one posting |
| T-GW-02 | **ambiguous broadcast** (C1; C2 by cutting the gateway ↔ node connection after the request is sent): timeout, lost response, empty index | intent `UNKNOWN`, never `NOT_EXECUTED` or failed; resolved to `FINAL` by the same `tx_id`; the withdrawal stays `SENT` meanwhile; the CLI bridge's `unknown` (exit 8) maps to `UNKNOWN` |
| T-GW-03 | **expiry and non-execution proof** (C1, C2): bytes withheld from the network until after expiry | `NOT_EXECUTED` only after a final block with `T > expires_at_ms` **and** trusted `nonce(sender) ≤ n`; then re-signed with the **same nonce** and a fresh window; one execution. Negative cases: an empty index before expiry, or a stalled chain whose last block time is before expiry, never yield `NOT_EXECUTED` |
| T-GW-04 | **foreign nonce** (C1; C2 by signing a transfer with the hot key outside the gateway, test-only) | `nonce(sender) > n` with our `tx_id` not executed → `HALTED`; all signing by that sender stops; alert; no ledger posting for the obligation; the withdrawal stays `SENT` for staff action; restart does not clear `HALTED` |
| T-GW-05 | **chain stall / quorum loss** (C2: stop 2 of 4 validators; C1: stall injection) | no blocks; intents stay `BROADCAST`/`UNKNOWN` (no proof possible without blocks); predictions and settlements continue internally (REQ-N12); deposits stay "on its way"; new withdrawals queue after 15 min (WD-5); stall alerts fire at the thresholds of [operations §6](deployment-and-operations.md#6-monitoring-and-alerting); after quorum returns everything completes exactly once |
| T-GW-06 | **node restart losing the mempool** (C2: stop the validators' quorum so the transaction stays unconfirmed, restart the full node and validators; C1: mempool-loss injection) | the transaction is gone from every mempool; the gateway re-sends the **identical persisted bytes**; one execution; no re-signing |
| T-GW-07 | **duplicate submission**: identical bytes sent twice, concurrently and after execution | one execution; "already known" / "already executed" are not errors |
| T-GW-08 | **deposit watcher double observation** (C1, C2): two watcher instances; cursor rewound and blocks re-scanned; the same deposit seen via a node restart | one `deposit` row and one credit (`UNIQUE(tx_id)`); a transaction with code ≠ 0 in a block credits nothing; a mempool sighting credits nothing; unknown or missing code → `SUSPENSE`; above the DEP-4 threshold with the second node unavailable → stays `SEEN` |
| T-GW-09 | **restore-from-backup reconciliation** — T-BAK-06 (C2) | as T-BAK-06 |
| T-GW-10 | **network identity**: the node reports a different chain id or genesis hash than configured (C1; C2 by pointing the gateway at a second localnet) | the gateway refuses to start and refuses to sign; alert; nothing is broadcast |
| T-GW-11 | **fees and account creation** (C2): withdrawal to a never-funded address; the address funded by someone else between preview and signing | first: fee includes the surcharge, net amount as previewed, address created; second: only `min_fee` signed and posted, the difference stays with the member (WD-2) |
| T-GW-12 | **hot reserve cap and top-up** (C1, C2): withdrawals exceeding the hot balance; an offline-signed cold → hot transfer imported as bytes | withdrawals queue (not rejected); the imported transfer is tracked to `FINAL` with the same rules; an unregistered transaction from the cold address raises the foreign-transaction alert |
| T-GW-13 | **limits enforced in the gateway** (A11): an `APPROVED` withdrawal row above the per-user daily limit or the hot cap is written directly into the database (bypassing the application) | the gateway refuses it and alerts; nothing is signed |
| T-GW-14 | **anchor** (C2): daily anchor obligation → `Burn{1 yip}` with the anchor memo of [canonical formats](canonical-formats.md) (≤ `max_memo_bytes`) | one burn per period; memo decodes to the committed root; crash and stall behave as T-GW-01/05 |

### 3.14 End-to-end YAP flow (`T-E2E-YAP`)

One scripted scenario, run on **C2** in CI (L17) and on **C3** for acceptance (L18, T-NET). It drives the API as two
members plus the YapChain CLI as their independent wallets:

| Step | Action | Checked |
|---|---|---|
| 1 | each member creates a CLI wallet; member 1 obtains YAP from the faucet path (C2: a genesis-funded localnet key; C3: the YapLab faucet, or the interim faucet procedure the owner approves) | on-chain balance via the node |
| 2 | member 1 deposits with their deposit code; member 2 receives the welcome grant (grant budget funded beforehand by an on-chain faucet transfer to the reserve) | deposit `CREDITED` only after a final block on the own node; grant once; reserve identity |
| 3 | both members take part in a market (opposite sides) and in a challenge | stakes locked; receipts verify |
| 4 | the outcome is proposed, the dispute window passes (test clock on C2; a short policy window on C3) | settlement once; economic vectors agree for the same inputs |
| 5 | settlement | correct YAP obligations: payouts, refunds, residual; Results board in YAP |
| 6 | member 1 registers their address and withdraws to it | `REQUESTED → SENT → FINAL` with `tx_id`; fee as previewed |
| 7 | reconciliation | reserve identity holds; every reserve transaction maps to one obligation; member's statement includes them |
| 8 | history visible through the available explorer interface | the deposit, withdrawal, grant funding and anchor transactions are found by id with `yap network tx`, `query account` and block queries against the own node (**YapScan M2.9 is not available yet; CLI/RPC queries are the explorer interface until it is**); YapBet's displayed tx ids and amounts match |

### 3.15 Real testnet acceptance (`T-NET`)

| Test | Checks |
|---|---|
| T-NET-01 | T-E2E-YAP on C3 with the production-like deployment (own full node synced from genesis, gateway in its own container, real keys created for the network) |
| T-NET-02 | network identity pinned: configured chain id and genesis hash equal the network's; a misconfigured staging gateway refuses to sign |
| T-NET-03 | YapBet-side faults only: gateway `SIGKILL` during a withdrawal; own full node restart with an unconfirmed transaction; connectivity loss between gateway and node → exactly once |
| T-NET-04 | watcher and reconciliation run unattended for an agreed period (owner sets the length; nothing is claimed beyond what is observed), with zero unmatched reserve transactions and no missed deposit |
| T-NET-05 | runbook rehearsals on the real network: cold → hot top-up, key rotation by moving funds to a new address, DB restore → reconcile (on a staging instance with its own addresses) |
| T-NET-06 | explorer visibility: as T-E2E-YAP step 8; when YapScan exists, the same transactions are visible there (convenience only, never an authority, REQ-N11) |

Faults that would disturb other users of a shared testnet (stopping validators, flooding) are run only on C2.

## 4. Acceptance suites per milestone

Each milestone of the [M1 roadmap](m1-roadmap.md) lists its required tests. The acceptance run of a milestone is
the full CI pipeline green on the milestone commit plus the manual items listed for it, recorded in the milestone
report with commit hash, PostgreSQL version, **YapChain pin** and tool versions. A milestone whose scope touches the
gateway or reserve needs C2 evidence; the milestones that the roadmap marks as testnet milestones need C3 evidence
(T-NET). Mocks alone (C1) are never sufficient for acceptance (TS-8).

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
| REQ-B boundaries (native YAP only, no money features, no app-held user keys, private, adults, zero rake, RU/EN, wording) | ○ | ● (B5 zero rake) | ○ | | ● (no transfer/purchase/member-to-member operations exist) | ● (no discovery) | ● (B6 RU/EN, B7 copy lint) | | ○ | ● (B8: no user-key storage or transaction-signing code in `backend/` or `web/`; signing only in the gateway; B1/B9 via L16–L18) |
| REQ-A accounts | ● | | ● | | ● | ● (T-SEC-01…11) | ● (login, account screens) | | ● | |
| REQ-C communities, invitations | ● | | ● (allowance once, re-join) | ○ | ● | ● (T-SEC-15, 20–25) | ● (flow A) | | ○ | |
| REQ-M markets | ● | | ● (M1–M16) | ● (close races) | ● | ● | ● (flows B, E) | ○ | ○ | |
| REQ-P predictions | ● | ● (placement checks) | ● | ● (balance/cap races, idempotency) | ● | ● (PRV for hidden) | ● (flows B, D) | ● (T-CRASH-03) | | |
| REQ-H challenges | ● | ● (challenge vectors) | ● (H1–H15) | ● (accept vs withdraw) | ● | ● | ● (flow C) | | ○ | |
| REQ-R resolution, disputes, settlement | ● | ● | ● | ● (settlement once) | ● | ● (eligibility) | ● (flows B, D, E, F) | ● (T-CRASH-01/02) | | |
| REQ-S moderation, safety | ● (screening) | | ● | | ● | ● (staff, T-SEC-19, 27) | ○ (report dialog) | | ● | |
| REQ-V privacy, export, deletion | ○ | | ● (retention job, tombstones) | | ● | ● (T-PRV-*) | ● (flow I, T-E2E-WIRE) | ● (T-BAK-03) | ● | ○ |
| REQ-N non-functional | ○ | ● (N1 fail closed via invariants) | ● (N2 ledger, N4 DB clock) | ● (N3 idempotency) | ● (N3) | | ● (N5 a11y, N6 mobile, N7 no third parties) | ● (N10 recovery, T-BAK-06) | | ● (N9 measured in M1.11, N10 drills, N11 own node, N12 stall) |
| REQ-W YAP balance, deposits, withdrawals, grants, gateway | ● (fee preview, codes, addresses) | ● (T-ECO in yip) | ● (deposit, withdrawal, intent, grant tables and keys) | ● (T-CONC-10…12, T-PROP-06…08) | ● | ● (step-up, cooling-off, other members' balances and addresses never exposed) | ● (wallet flows) | ● (T-CRASH-06, T-BAK-06) | ● (key isolation) | ● (L16 T-GW, L17 T-CHAIN-CONF and T-E2E-YAP, L18 T-NET) |

Reputation ([reputation](reputation.md)) belongs to REQ-P4/REQ-H6/REQ-W9 and is covered by L3 (`T-REP-01` vectors,
including zero-stake forecasts and Results in yip), `T-PROP-04`, `T-PRV-04` and flow G.

## 9. Validating the specification artefacts

The specification artefacts (M0.5, revised in M0.5.1) are checked by scripts in [`docs/spec/tools/`](tools/). All
commands run from the repository root. Python scripts use the standard library unless noted; Node scripts use Node's
built-in `crypto`. None of them needs YapChain: the specification states YapChain facts read at a named commit
([README](README.md#units-and-number-types)); real chain behaviour is tested from M1.1 on (§2.4), not here. A
generator or verifier added by another M0.5.1 document is listed here with its own row when it is committed.

| Artefact | Command | Requires | Passes when |
|---|---|---|---|
| Reference DDL ([schema/ddl.sql](schema/ddl.sql)) | `docs/spec/tools/validate_ddl.sh` | Docker; image from `PG_IMAGE` (default `postgres:18.1`) | the DDL applies to an empty database, `schema/ddl-smoke-test.sql` passes, and the DDL applies again to a second empty database; the container is removed |
| Economic vectors | `python3 docs/spec/tools/gen_economic_vectors.py && git diff --exit-code -- docs/spec/vectors/economics/` | Python ≥ 3.11; `research/economics/` | regeneration is byte-identical (the generator also cross-checks the M0.2 reference against an independent re-implementation) |
| OpenAPI ([openapi/yapbet-api.yaml](openapi/yapbet-api.yaml)) | `docs/spec/tools/validate_openapi.sh` | the validator named in the script (pinned) | the document is valid OpenAPI 3.1 and passes the script's lint rules |
| Crypto vectors ([vectors/crypto/](vectors/crypto/)) | `uv run --no-project --with rfc8785==0.1.4 --with cryptography==50.0.2 python docs/spec/tools/gen_crypto_vectors.py --check` (exact pins as in the script header) | `uv`; the two pinned packages | regeneration in memory equals the committed files and the built-in reference verifier passes |
| Crypto vectors, independent check | `node docs/spec/tools/verify_crypto_vectors.mjs` | Node ≥ 20 (built-in `crypto`, Ed25519) | a second implementation in another language reproduces every hash and verifies every signature |
| JSON Schemas ([schemas/](schemas/)) | `python3 docs/spec/tools/validate_schemas.py` | as stated in the script | every schema is valid and every example/vector instance validates against its schema |
| Reputation vectors (format `v2` since M0.5.1: yip amounts, zero-stake forecasts) | `python3 docs/spec/tools/gen_reputation_vectors.py --check` | Python ≥ 3.11, standard library only | the committed [board-cases.json](vectors/reputation/board-cases.json) equals a fresh generation and the hand checks of [reputation §10](reputation.md#10-worked-examples) pass |
| Links | `python3 tools/check_links.py` | Python | no broken relative link or anchor (including links to [YapChain-first](../architecture/yapchain-first.md) and the [ecosystem dependencies](../plans/ecosystem-dependencies.md)) |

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
| `backend-lint` | M1.1 | ruff (lint + format check), mypy `--strict` on the backend and gateway packages, import-linter contracts for module boundaries (modular monolith, D16) **and** "the application never imports the gateway's signing or key modules" (REQ-B8) |
| `backend-unit` | M1.1 | L1, L2, L3 |
| `backend-db` | M1.1 | L4, L14, fast L5 and bounded L6, L16 (C1 adapter) against a `services: postgres` container (pinned image digest, `--data-checksums`) |
| `yapchain-images` | M1.1 | build `yapchain:local` and `yapchain-cometbft:local` from the commit in `ops/yapchain.lock` with YapChain's own build script, or pull published images by digest once YapChain publishes them (§2.4); cache keyed by the YapChain commit; records the image digests and build time in the job summary |
| `localnet` | M1.1 (smoke), M1.2 (gateway) | L17 on the cached images: 4 validators + 1 full node; `T-CHAIN-CONF`, CLI-bridge smoke, `T-GW` C2 subset, `T-E2E-YAP` from M1.3; on pushes to `main` and on pull requests that touch the gateway, chain tables or the pin; logs of every node uploaded as artefacts on failure |
| `api-contract` | M1.3 | L7 (Schemathesis), T-API-04 client drift, L8 authorization and privacy |
| `web` | M1.10 | lint, typecheck, Vitest, build of `web/` |
| `e2e` | M1.10 | Docker Compose stack (api, worker, gateway, postgres, Caddy with internal CA, localnet), Playwright Chromium flows A–I and the wallet flows, axe; Firefox and WebKit nightly |
| `nightly` (scheduled) | M1.2 | long concurrency and property runs (incl. T-PROP-06…08), crash-recovery suite, full `T-GW` fault suite on localnet (stall, quorum loss, mempool loss, restore reconciliation), backup/restore drill on a small dataset, ZAP baseline, all browsers |
| `security` | M1.11 | `pip-audit`, `npm audit`, gitleaks, container image scan (Trivy, pinned), SBOM generation |
| `images` | M1.11 | reproducible container builds (pinned base image digests; the gateway image copies the `yap` binary from the pinned YapChain image and checks it against YapChain's `SHA256SUMS`), pushed only from `main` after all jobs pass |

L18 (`T-NET`) is not a CI job: it needs a real network, real keys and the operator; it runs at the acceptance of
M1.4 and M1.12 and its record is part of the milestone report.

`prototype` jobs (`frontend`, `browser`, `economics`) keep running until the prototype is retired at the end of
M1.12 ([frontend FE-1](frontend-integration.md#1-decisions-in-this-document)); `economics` stays as long as
`research/economics/` is the normative reference.
