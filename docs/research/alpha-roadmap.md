# Closed STANDALONE alpha: dependency-aware roadmap to first admission

Status: **RESEARCH / PLANNING PROPOSAL (2026-12-04) for owner review.** No code, test, schema or other document is
changed by it. Nothing here is decided. Baseline: branch `research/alpha-roadmap` from `5f9de1a` (M1.8 complete locally).

Inputs (read in full, read-only): [standalone architecture](../../../YapBet-standalone-arch/docs/research/standalone-architecture.md)
(`arch`, revision 2, O1-O10), [migration design](../../../YapBet-migration-poc/docs/research/standalone-migration-design.md)
(`mig`, D1-D10), [alpha scope matrix](../../../YapBet-alpha-scope/docs/research/alpha-scope-matrix.md) (`mx`, 99 rows, 57 P0,
decisions O-1..O-7), [frontend alpha plan](../../../YapBet-alpha-scope/docs/research/frontend-alpha-plan.md) (`fe`, 28 screens),
this repo's `docs/spec/m1-roadmap.md`, `docs/plans/roadmap.md`, `docs/product/decision-register.md`, and the git history.
The paths above are sibling worktrees, not files of this branch.

Labels: **[V]** verified in the inputs, the code or git history at `5f9de1a` (cited); **[A]** assumption; **[R]** recommendation.
Nothing in the inputs is re-verified in code here except where a [V] cites it; statements that merely repeat an input say "per `arch`".

---

## 1. One effort scale

### 1.1 The mismatch [V]

- `arch` §3 counts **person-days** (human-equivalent, one developer): 36-50 adopted (row sum 40-58, incl. 3 optional).
- `mx` §7 and `fe` §11 count **agent-assisted working days**: Standalone core (A-M1.9-S) 4-8, alpha essentials 5-9, migration spike
  3-6, frontend 33-54 (one developer) or 22-36 (two streams), deployment 5-9, readiness 4-7 plus owner/counsel time.
- `mx` and `fe` both state that owner review, counsel and external providers are **outside** their ranges.

### 1.2 Calibration from this repository's history [V, git timestamps of `5f9de1a`]

| Milestone | From (plan/gap analysis) | To | Wall time | What it delivered |
|---|---|---|---|---|
| M1.5 | 12-02 16:33 (gap analysis) | 19:03 complete locally; accepted 20:29 | 2.5 h build, ~4 h to acceptance | accounts, communities, invitations, grants, wallet API |
| M1.6 | 12-02 21:51 | 12-03 02:45 complete; final acceptance 09:20 | ~5 h build, ~11.5 h to acceptance (overnight) | markets, predictions, forecasts, screening, revision 0009 |
| M1.7 | 12-03 09:48 | 13:55 report; accepted 15:04 | ~4 h build, ~5.3 h to acceptance | challenges, revision 0010, real-localnet acceptance |
| M1.8 | 12-03 15:43 | 23:40 complete (00:03 last fix) | ~8 h build, acceptance pending | resolution, disputes, votes, reports, removals, revision 0011 |

M1.1 to M1.8 together took about 53 hours from the first commit (12-01 18:53). Each milestone was a pre-planned, additive
slice with three parallel agent streams, a written gap analysis and integration contract, and an owner who reviewed within
hours. **One milestone-sized chunk therefore took roughly 0.4-0.5 calendar days end to end, including its review gate.**

### 1.3 The adopted scale [R]

**ECD** = *engineering calendar days*: calendar days of agent-assisted work on a stream's chain of tasks, **excluding** waiting
for an owner decision or counsel, **including** one internal review and rework cycle. Three columns everywhere:

| Column | Basis |
|---|---|
| Optimistic (O) | the M1.5-M1.8 pace, i.e. about 40 % of the realistic figure; every gate answered within a day; no rework of the money logic |
| Realistic (R) | the `mx`/`fe` agent-day figures, taken as ECD. They are about 3-4x slower than the historical pace, which is deliberate: [A] M1.5-M1.8 were additive; Standalone **replaces `posting_check` as a whole** (`arch` 2.3), needs differential tests, populated-database migration tests and a mode-seeding fixture in 8 test files, and the frontend has visual and copy review that M1.x never had |
| Pessimistic (P) | about 1.75x realistic: a failed differential test or invariant rework, slow reviews, one stream lost |

Conversion for backend work [R]: `arch` person-days x 0.11-0.16 = realistic ECD (36-50 pd = 4-8 ECD, which is exactly `mx`'s
4-8 for A-M1.9-S, so the two documents agree once the unit is made explicit). Frontend: `fe` days are used as ECD for **one**
stream; parallel streams divide the build part (not W1 foundation, not W8 quality) by about 1.4 for two and 1.8 for three [A].

Converting ECD to calendar dates adds owner latency and weekends: x1.0 (O), x1.4 (R), x2.0 (P) on the engineering chain. Owner
and counsel items are **calendar items** and are stated in days/weeks separately (section 8).

---

## 2. Streams, tasks, acceptance and effort

Common acceptance for every task [V from the M1 roadmap rules]: tests in CI, spec and OpenAPI updated, `validate_ddl.sh` and
`validate_openapi.sh` pass, no change to BACKED behaviour unless stated (SA-08, `mx`).

### 2.1 Stream B: STANDALONE currency backend and migration

Realistic total: **S0 1-2 ECD, core 4-8 ECD, spike 3-6 ECD, production migration later (not on the admission path).**
Row numbers refer to `arch` §3 (person-days).

| ID | Task | Arch rows (pd) | ECD O / R / P | Acceptance | Depends on |
|---|---|---|---|---|---|
| B0 | **S0 spec**: accounting amendment qualified by mode (`accounting-invariants.md:953`, `:52`, `domain-model.md:209`), capabilities document, API-by-mode and error shape, mode-neutral history rule, disclosure inputs for LEG-03, migration contract (sections 4 and 14 of `arch`/`mig`). Produces freeze CF1 (section 3) | 11, 10 part (3-5) | 0.7 / 1.5 / 2.5 | spec merged; owner accepts O-1, O1, O3, capabilities field names | Gate G0 |
| B1 | **Mode record first**: revision 0012 (`deployment_mode_event`, fail-closed, backfill, down refuses), `init-mode` with zero-ledger check, bootstrap `--mode`, env assertion, `/readyz` mode, gateway refusal and `GRANT SELECT`; **the mode-seeding fixture in the 8 chain-row test files lands in the same PR** so every other stream rebases onto it early | 1, 8 part, 9 (13-18) | 0.8 / 1.7 / 3 | `init-mode` refuses non-empty ledger and chain rows; no row = all postings refused; env mismatch stops api/worker/admin; populated-BACKED upgrade test | B0 |
| B2 | **Issuance ledger**: `ISSUANCE` kind and singleton, CHECK widening, `ISSUANCE_FUNDING`, cap in the INIT row with lock, `issuance.py`, audit event, `ensure_singleton_accounts` per mode; **`posting_check` replaced with golden hash of the old body, frozen old copy and differential test over all 23 kinds, hot-path mode cache and benchmark** | 2, 3 (9-13) | 1.2 / 2.2 / 4 | differential test equal for every existing kind; cap enforced under concurrent racing operators on both entry paths; `<2 %` posting-throughput cost | B1 |
| B3 | **Invariants and freezes**: `SA-1..4`, ACC-4 variant, `BK-1`, mode-selected set, mode-aware `lift_blockers` with BACKED differential matrix, wording and `params.reason` | 4 (4-5) | 0.5 / 0.9 / 1.5 | each `SA-*` fails on a crafted violation; BACKED `Check.sql` golden hashes unchanged; Standalone freeze lifts on an `INVARIANT` pass only | B2 |
| B4 | **Worker selection** (no chain steps, funding or sealer in STANDALONE) and startup refusal when chain env is set | 5 (1) | 0.1 / 0.2 / 0.4 | chain steps scheduled only in BACKED | B1 |
| B5 | **API**: `requires_capability` gate, 404 `NOT_AVAILABLE_IN_MODE` shape, `getCapabilities`, issuance endpoint (step-up, rate limit, second-operator rule), staff economy view, mode-aware grant-budget and reconciliation views, `x-capability` annotations with cross-check test, member-visible freeze read (fe G9, [R] one small `getSession` field; not the cached capabilities document) | 6 (6-8) | 0.8 / 1.3 / 2.2 | operation x mode matrix green; capabilities leaks nothing numeric (privacy/leak suite); balance and history wire shapes identical in both modes | B1; CF1 |
| B6 | **External visibility**: signed `yapbet.economy-statement/1` with the daily heads, vectors, verifier. Grant receipts: none in v0.1 (O4) | 7 (1 + 3) | 0.15 / 0.6 / 1 | statement verifies with the unchanged verifier; contradiction test | B2; O9 decided |
| B7 | **Remaining test fallout**: `standalone_funds` fixture, property suites parametrised by mode, seal and threat tests | 8, 9 rest (overlaps rows 3, 8, 9: `arch` bases its 36-50 on that) | 0.6 / 1.2 / 2 | both modes green in CI | B2 |
| B8 | **Docs and CI**: deployment spec, canonical formats, register entries, standalone e2e job (Compose part belongs to D) | 11, 12 (4-6) | 0.3 / 0.7 / 1 | docs merged | B5 |
| B9 | **Migration spike (SA-09)**: runs on an **experimental stand-in revision `0099`, never merged** (`mig` 16.2) in parallel with B1-B3, on a disposable real localnet with the pinned images; experiments E1-E11 and criteria C1-C8 of `mig` 16.4/16.5; output = evidence file plus the written contract for the real tool and a list of findings against `mig` (ACC-2 equivalence, ACC-15 unchanged, `pending_arrivals` marker) | none in `arch` | 1.5 / 3-4 / 7 | C1-C8 met on the dataset of `mig` 16.3; contract reconciled with the merged B2 | stand-in only; reconcile after B2 |
| B10 | **Production migration (later, P2, off the admission path)**: revision with `MIGRATION` kind and marker table, deferred cut trigger, amended ACC-2, `MIG-1..4`, journal, manifest (M-A), driver, testnet rehearsal | none | [A] 3-6 ECD | `mig` criteria on the testnet | alpha report go; M1.4 testnet; gateway production signing (F-M6) |

Totals [R]: **B0-B8 = 5-9 ECD realistic including S0 (O 4-5, P 9-15)**; B9 in parallel. Critical sub-chain: B0 -> B1 -> B2 -> B3/B5.

### 2.2 Stream A: M1.9 Alpha Essentials (backend)

`mx` 5-9 ECD realistic. Starts only after B0 for anything that touches the contract; A1, A4 and A5 do not need B.

| ID | Task (matrix rows) | ECD O / R / P | Acceptance | Depends on |
|---|---|---|---|---|
| A1 | **E-mail transport** (OPS-17): adapter behind the existing outbox, provider-neutral SMTP first, permanent failure into the existing `dead` state, locale templates (exist), tracking off. [V] only `log`/`file` sinks exist (`notifications/sinks.py:1`, `config.py:28`) | 0.5 / 1.2 / 2 | a login code and a link reach a real mailbox through the chosen processor; bounce path tested; `EmailDeliveryFailures` metric | D38 chosen (the adapter may be built first, the credentials need the choice) |
| A2 | **D86 consent-draft revision API** (AU-05): ownership and authorization, revision history, consent bound to normalized content, invalidation after material change, race-safe publication. New revision and OpenAPI operations. [V] not in OpenAPI or routes (`mx` 6) | 0.8 / 2.0 / 3.5 | the D86 properties each have a test; privacy leak suite; accepted by the owner (gate "no later than M1.10", D86) | none technically; **CF2 freeze** early because S09 depends on it |
| A3 | **Signed daily audit-log head with independent preservation** (AUD-02, SEC-AL4 in Standalone form). [V] `yapbet.audit-head/1` exists as a record schema (`records.py`) but `grep` finds **no job producing it** in `backend/src`; the daily job, a write to an object-locked off-site location and a copy to the operator, plus `AuditHeadMissing` | 0.4 / 1.0 / 1.8 | head produced daily, verified from the off-site copy by an independent script, missing head alerts; operator-trust disclosure agreed | O-2; D3 off-site storage; D (backup bucket) |
| A4 | **Drop `deposit_code.code`** (OPS-08): revision that refuses to run unless every row is sealed, then drops the column; `ddl.sql` updated | 0.2 / 0.4 / 0.7 | T-MIG-01 catalog equals `ddl.sql`; refuses on an unsealed row | none (O-7 fresh DB makes it trivial) |
| A5 | **Export and deletion as audited admin commands** (DR-01, DR-03): per-person export; closing and erasure with the deletion journal re-applied after restore (SEC-B4); remainder never swept (L17). [V] none of the 8 self-service operations exists (`mx` 6) and they stay P1 | 0.6 / 1.2 / 2 | runbook rehearsed once on a restored database; deletion keeps ledger, logs and ACC-1 consistent | O-3, DR-03 / arch O5 |
| A6 | **Retention check and carry-overs** (LEG-06, CO-01, GR-03): [V] retention parts exist for auth, invitations, rate counters, outbox, markets, grant identifiers (`worker/main.py:167-174`); confirm IP and token periods against D9 with tests; checklist for M1.5 carry-overs 1-7; D85 `--dry-run` on the fresh database | 0.3 / 0.8 / 1.4 | a written checklist where each line cites its test; D85 zero-row evidence | D9 approved |
| A7 | **Small items**: AC-04 audited correction command check (REQ-R8), PF-01/PF-02 specification only (P1 build later), CO-06 register hygiene | 0.2 / 0.6 / 1 | runbook entry; spec merged | none |

Totals: **A = 2.4 O / 7.2 R / 12.4 P** (the raw sum of rows sits at the top of `mx`'s 5-9; the realistic figure after overlap is **6-9**).

### 2.3 Stream C: production frontend

`fe` §11: **33-54 days one developer, 22-36 with two streams**, excluding backend gaps G1-G11. Screens: 28 (26 at admission).
Package split for three streams [R]:

| Stream | Work packages (`fe` §11) | Days (`fe`) | Needs |
|---|---|---|---|
| C-core | W1 foundation (client generated from OpenAPI, TanStack Query, error and bigint money modules, theme, RU/EN scaffolding, CI) then W2 auth/onboarding (S01-S04, S06, S23 shell) | 8-13 | CF1 + OpenAPI snapshot; theme decision |
| C-play | W4 markets (S09, S10), W5 challenges (S11, S12, PF-05/06/07), W3 communities | 14-22 | W1; **A2/CF2 for S09 about a member**; screening and consent behaviour exist [V, M1.6/1.8] |
| C-ops | W6 money and trust (S13-S17), W7 staff console (T01-T04), then W8 quality across all (axe matrix, E2E, wire assertions, owner review round) | 11-19 | W1; **B5 contract for S15-S17, T04** (against a stub until B5 merges) |

Realistic ECD (two streams): **22-36**; with three streams and the W1/W8 serial parts unchanged [A]: about **18-30**. Optimistic **12-16**
(three streams, dark theme only, S10 adapted from `demo/` as planned: `fe` says the low end holds only then); pessimistic **40-55**.

Acceptance (admission scope): all 26 admission screens implemented; E2E flows against the **Compose stack in STANDALONE** in Chromium;
axe clean (blocking, 360/390/430 px, EN and RU, theme(s) chosen); wire-level assertion that no chain vocabulary and no hidden-market
leak appears (`fe` 10, T-PRV); the UI **never branches on mode** for ordinary rows (`fe` principle 3); owner review of new screens.
Not in scope (P1, A-M1.13): boards S19, profile S20 (behind a capability), PF-01 UI, passkey sign-in UI, export/deletion forms.

### 2.4 Stream D: resource benchmark and deployment preparation (single VPS)

`mx` A-M1.11 5-9 ECD realistic. [V] There is **no Compose file and no `ops/` content other than `yapchain.lock`** in the repository
(`arch` F12; `ls ops`).

| ID | Task | ECD O / R / P | Acceptance | Depends on |
|---|---|---|---|---|
| D1 | **Resource benchmark** (OPS-11, subset of operations §12): 20 simulated participants, bursts near market close, one 20-predictor settlement, hourly `invariant_check` and heads job on a realistic ledger; record CPU, memory, disk growth, p95 latency, DB size per 1000 postings; no targets, only the sizing basis for the VPS plan. Engine is mode-neutral, so it starts **before B** using owner-role seeded funds, and is repeated once on the merged Standalone | 0.5 / 1.2 / 2 | measurement report with no unmeasured claims; VPS size recommendation with headroom | harness on `main`; repeat after B2 |
| D2 | **Production Compose and image**: services `db`, `migrate`, `api`, `worker`, Caddy, monitoring; **no gateway, node, chain keys, `ops/yapchain.lock`**; image built from the lockfile without the dev group; secrets as files; TLS, HSTS, CSP, headers; `init-mode STANDALONE` in the provisioning script | 0.8 / 1.7 / 3 | stack comes up from empty; `/readyz` green; refuses to start with any chain env set (B4) | B1 for init-mode; D39 hosting |
| D3 | **Backups**: pgBackRest with WAL archive, daily full, local plus encrypted off-site repository, 35-day retention, deletion journal exported, key escrow | 0.7 / 1.3 / 2.2 | `BackupStale` alert fires and clears; key escrow verified | D3/D39 off-site account |
| D4 | **Restore drills**: weekly automated `verify-restore` (migrations at head, `invariant_check` with `SA-*`, log chains, audit chain; no gateway import) and **one manual full drill on a separate machine from escrowed key** (OPS-03, T-BAK-05); RTO recorded | 0.6 / 1.2 / 2 | drill record signed off; second drill after the final release candidate | D2, D3, a second machine (short-lived) |
| D5 | **Monitoring essentials** (OPS-04): Prometheus, Alertmanager, rules as code, e-mail, external dead-man's switch: `InvariantCheckFailed`, `SettlementOverdue`, `SettlementFrozen`, `WorkerDown`, `ApiNotReady`, `ErrorRate`, `BackupStale`, `RestoreDrillStale`, `DiskSpace`, `CertExpiry`, `EmailDeliveryFailures`, `ClockStep`, `SignedHeadMissing`, `GrantBudgetLow`, `ExternalHeartbeatMissed`, `AuditHeadMissing` | 0.6 / 1.2 / 2 | each alert fired once in staging or synthetically; a runbook per alert | D2; A1 for the e-mail path; D4 alert channel |
| D6 | **Light security review** (OPS-14): dependency and image scans, ZAP baseline against the drill stack, header/CSP check, threat-model delta (T1-T12; T13-T15 inapplicable) | 0.4 / 0.9 / 1.5 | no open high or critical finding | D2; C for CSP |
| D7 | **Operator handbook, rehearsed once** (OPS-07, AC-04): freeze/unfreeze, restore, correction, moderation case, D42 reveal case, grant pause and cap change, suspension and reinstatement, community closure, upgrade and rollback, incident procedure, key rotation, **suspension drill** (LEG-01 item 6) | 0.4 / 0.8 / 1.4 | rehearsal record | B3, B5, A5 |
| D8 | **Release gate plumbing**: both-mode CI on every commit (SA-08, the `localnet` job stays green), standalone e2e job, chain-vocabulary scan outside P2 code (`mx` §9) | 0.3 / 0.6 / 1 | CI green on a release candidate | B1, B8 |

Totals: **D = 4.3 O / 8.9 R / 15 P**, run beside the other streams; the realistic engineering overlap puts D at the matrix's **5-9 ECD** wall time
because D1, D3 and the monitoring skeleton start immediately and only D2, D4, D5 finalisation wait for B and A.

---

## 3. Shared interfaces, contract freezes, integration points

### 3.1 Contract freezes [R]

| Freeze | Content | When | Who consumes | Rule after the freeze |
|---|---|---|---|---|
| **CF1 mode/capabilities contract** (from B0) | `GET /capabilities` document and **field names** (`arch` 2.8, to be confirmed by the frontend owner), `NOT_AVAILABLE_IN_MODE` as 404 with `params`, `x-capability` annotations per operation, balance and history wire shapes (`pending_deposits = "0"`, `chain_delayed = false`, `yap_tx_id` null) kept, `RESERVE_FROZEN` kept with `params.reason` (O10), STANDALONE OpenAPI view (chain operations absent from the generated client types, `fe` 4), `staffGetReconciliation` and `staffGetGrantBudget` mode-aware shapes, member-visible freeze read | end of B0 (about day 3-6) | C-core W1 (client generation), C-ops (S15-S17, T04), D | additive-only; any change goes through a **change-request commit** (the pattern already used in M1.8, e.g. `c595da5`, `a9a2586`) |
| **CF2 D86 and consent contract** | OpenAPI operations and error codes of the draft-revision API; wording of "consent invalidated" for S09 | A2 spec step (about day 3-5), before A2 code is finished | C-play S09 | additive-only |
| **CF3 staff economy/issuance operations** | `getStaffEconomy`, issuance endpoint (step-up, second operator), grant-budget view | with B5 | C-ops T04 (the issuance action stays CLI/API-only in the alpha console, per `mx` FE-08) | additive-only |
| **CF4 mode-neutral history rows** | one row-kind set in both modes; `ISSUANCE_FUNDING` is an operator-account posting and **never** a member history row; the welcome grant is `reason = WELCOME_GRANT` in both modes; deposit and withdrawal kinds appear only after a later migration | in B0; enforced by a golden test (`SA-06`) | C (no mode branch), B-MIG | a test fails if a Standalone-only kind reaches member history |
| **CF5 canonical formats and vectors** | only if O9 (economy statement) is accepted; otherwise nothing | with B6 | verifier | a new record needs vectors first |
| **CF6 database revisions** | numbering and ownership (3.3) | day 0 | all | table in 3.3 |

### 3.2 Integration points

| Point | Streams | Happens when | Evidence |
|---|---|---|---|
| IP1 mode-seeding fixture lands | B -> A, D | B1 (first PR) | all stream branches rebased, suites green in both modes |
| IP2 OpenAPI snapshot for the client | B/A -> C | CF1/CF2; regenerated per merge, CI fails on drift (`fe` 4) | generated file diff empty |
| IP3 `init-mode STANDALONE` in provisioning | B -> D | B1 + D2 | the stack starts from empty |
| IP4 e-mail transport on the real stack | A1 -> C, D | A1 + D2 | login completed through a real mailbox |
| IP5 audit-head off-site | A3 <-> D3 | A3 + D3 | independent verification of the preserved head |
| IP6 Standalone ledger on the benchmark | B <-> D1 | B2 | second D1 run |
| IP7 full-stack E2E (frontend on the Compose stack) | B, A, C, D | when C-ops finishes W7 and B5, D2 are merged | Playwright flows A-I minus wallet flows; axe |
| IP8 migration contract reconciled | B9 <-> B2 | after B2 merges | contract text matches the merged kinds and invariants |

### 3.3 Merge-conflict risks and migration numbering

[V] Current head is revision **0011**; `EXPECTED_HEAD = "0011"` in `db/schema_version.py` and a test asserts it equals the head of
`backend/migrations`. Revisions are generated from `docs/spec/schema/ddl.sql` (3,036 lines) by one-shot `gen_00NN_from_ddl.py`
tools and `T-MIG-01` proves that head equals `ddl.sql` (`backend/migrations/tools` docstring). OpenAPI is one 18,603-line file.

| Shared file | Who edits | Risk | Rule |
|---|---|---|---|
| `ddl.sql` and revisions 0012+ | B (modes, ledger), A (drafts, column drop) | two streams generating the same number; textual conflicts in one file; T-MIG-01 | **pre-allocated numbers below; each stream edits only its own region; B merges first; one integrator rebases and regenerates** |
| `posting_check`, `PostingKind`, `inv.QUERIES`, `flags.py` | **B only** | `arch` 2.3 requires a golden hash of the old body: any other edit breaks the differential test | **A, C, D must not touch them.** No A task adds a posting kind (all are runbook commands, a job, a column drop, a draft table) |
| `docs/spec/openapi/yapbet-api.yaml` | B (capabilities, staff, `x-capability`), A (D86), C (none) | 18.6k lines; the client is generated from it | additive change-request commits only after CF1/CF2; run `validate_openapi.sh`; one merge queue |
| `backend/tests/support/factories.py` and the 7 other chain-row test files | B (seeding), everyone's tests | every stream's tests break at once when the seal goes in | B1 first, announced; others rebase before writing new tests |
| `config.py`, `cli/common.py`, `db/readiness` | B (mode, chain-env refusal), A (e-mail settings) | docstring and `require_app_secrets` collisions | A adds its settings as a separate block; B owns `require_app_secrets` |
| `worker/main.py` | B (selection), A (audit-head job) | same function | A adds one job; merge after B4 |
| `docs/product/decision-register.md` | all | duplicate decision numbers [A: last is D119] | ranges: **B D120-D129, A D130-D139, C D140-D149, D D150-D159**; owner decisions recorded by the integrator |
| `check_error_counts.py` constants and error tables | B (new reasons), A (D86 errors) | count drift | each stream updates counts in its PR; integrator reruns |
| `docs/spec/deployment-and-operations.md`, `accounting-invariants.md`, `m1-roadmap.md` | D, B, integrator | prose conflicts | B owns accounting, D owns deployment; roadmap re-cut by the integrator at G0 |

**Revision numbering [R]:**

| Rev | Owner | Content |
|---|---|---|
| 0012 | B | `deployment_mode_event` + backfill + gateway `SELECT` + mode functions (B1) |
| 0013 | B | `ISSUANCE`, `ISSUANCE_FUNDING`, widened CHECKs, `posting_check` replacement (B2) |
| 0014 | A | D86 draft revision tables (A2) |
| 0015 | A | drop `deposit_code.code` (A4), **numbered last among pre-admission revisions** so it can assert the seal state |
| 0016 | reserved | optional: anything B3/B6 needs (SA-checks are code, not DDL, per `arch`) |
| 0017+ | after admission only | A-M1.13 items; **B10 migration revision** (`MIGRATION` kind, marker table, cut trigger). Applied to a **live populated** Standalone database, so each needs the populated-database test `arch` 3.1 requires |

If B slips, A's 0014/0015 do not wait: numbers are fixed, the integrator orders the **files** by number and each revision is tested
alone on the 0011 head and on the full chain. A revision that would need to change the mode record or `posting_check` is B's by rule.

---

## 4. Critical path, parallelism, milestones and gates

### 4.1 Dependency graph [R]

```
G0 owner gate (accept M1.8, re-cut, O-1/O1/O3, theme, authorise streams)
  -> B0 S0 spec + CF1 -----------------+--------------------------------> C-core W1 ... (starts at CF1)
       -> B1 mode record + fixture --+-> A (A2,A3,A6,A7) rebased on fixture
            -> B2 issuance + posting_check + differential
                 -> B3 invariants/freeze    -> B5 API/capabilities (CF3) -> C-ops S15-S17,T04 contract
                 -> B6 statement (if O9)    -> IP8 migration contract
A1, A4, A5, D1, D3 skeleton, B9 spike (stand-in) start at G0 without B.
D2 Compose needs B1; D4/D5/D6/D7 need D2 + A1 + B3/B5 -> IP7 full-stack E2E -> A-M1.12 readiness -> go/no-go
Calendar-bound, starting NOW and not behind any engineering: D38 processor, D39 hosting, D42 + six D116 items, LEG-07 review,
 D9 retention, D6 list review, LEG-03 rules + native RU read, F4 invitation list, off-site storage account, DNS/domain
```

### 4.2 Critical path [R]

**Engineering:** G0 -> B0 (CF1) -> **C-core W1 -> C-play/C-ops (W2-W7) -> W8 quality on the Compose stack (IP7)**. The frontend is the longest engineering chain
(22-36 ECD realistic) and starts at CF1, not at the end of B. B (5-9 ECD) and A (6-9 ECD) finish well inside it. B2 is the only
backend item that can stretch the plan (differential test failure on `posting_check`): it gates IP7 and the migration contract, not W1.

**Calendar:** the legal/owner chain (D116 six decisions, LEG-07 proportionate review, D38/D39 choices, LEG-03 rules with native RU read,
D42 policy completion) is **independent** of engineering and, realistically, as long as the frontend. Admission = max(engineering-ready, owner/counsel-ready) plus the
final restore drill, dry run and go/no-go.

### 4.3 Parallelisation

- At G0 start together: B0, A1, A4, A5, D1 (on the mode-neutral engine), D3 skeleton, B9 (stand-in), and **all calendar-bound items**.
- At CF1: C-core, C-play (non-S09 screens), C-ops foundations; B1 and A2 continue.
- A and B only collide on files (3.3), not on logic, so they run as two agent streams with the integrator.
- C uses three streams after W1; W8 quality is serial.
- D1 benchmark is mode-neutral and can run beside everything; its second run follows B2.

### 4.4 Proposed milestone boundaries and gates [R, keeping the repository rule that every milestone starts only after owner approval]

| Milestone | Content | Exit gate (owner) |
|---|---|---|
| **A-M1.8** | accept and publish M1.8 (remote CI incl. real localnet) | acceptance (`mx`: 0.5-1 day) |
| **G0** | accept this re-cut; O-1 (issuance amendment), O1 cap mechanism, O3 target, capabilities field names, theme, stream authorisation (ask for one blanket authorisation of the in-plan milestones to avoid per-milestone waits) | owner reply |
| **A-M1.9-S** (B0-B8) | stream B core with CF1/CF3 | both modes CI green; differential tests; SA invariants; owner accepts the S0 spec and, later, the code |
| **A-M1.9-A** (A1-A7) | stream A | each task's test; D86 accepted (hard gate before the production frontend is accepted) |
| **A-M1.9-M** (B9) | migration spike | evidence file; contract accepted |
| **A-M1.10** | stream C | IP7 green; owner review of screens |
| **A-M1.11** | stream D | alerts fired, drills passed, scans clean |
| **A-M1.12** | readiness and legal checklist (section 6), dry run with test accounts | owner signs go/no-go |
| **A-M1.13** | alpha run, P1 items | alpha report |
| **B-** milestones | B10 and the chain work | after the alpha report |

Boundaries differ from `mx` in three ways [R]: (1) B0 is a named, separately accepted S0 step because it releases the frontend;
(2) the migration spike is parallel and gates **admission**, not C; (3) D starts at G0 (benchmark and backups need no code from B).

---

## 5. Consolidated owner decisions

Deduplicated from `arch` O1-O10, `mig` D1-D10, `mx` O-1..O-7 and its P0 notes, and `fe` options. "Blocks" names the streams; "Need by" is the latest
moment that does not delay the critical path.

| # | Decision | Sources | Recommendation | Blocks | Need by |
|---|---|---|---|---|---|
| 1 | Accept bounded internal issuance in STANDALONE (amends an accepted invariant; M1 roadmap stop condition) | mx O-1, arch 2.3 | accept | **B, C** | G0 |
| 2 | Cap size and raise mechanism; budget split; grant defaults for 10-20 people | arch O1, mx GR-04/SA-07, mx O-1 | immutable cap in the INIT row, raise only by a reviewed revision; D35 scale; size set before the first grant | B2 (parameter), admission (value) | S0 spec / first `init-mode` |
| 3 | Issuance target: grant budget only; equity via `OPERATOR_TRANSFER` | arch O3 | grant budget only | **B2** | G0 |
| 4 | Capabilities field names and the `economy.*` labels | arch 2.8, fe G2 | confirm `arch` 2.8 | **B5, C** | end of B0 (CF1) |
| 5 | Currency display name | arch O2 | a distinct name (not bare "YAP") | C copy, LEG-03 | before onboarding copy; placeholder meanwhile |
| 6 | Grant receipts: none in v0.1 | arch O4 | none; `/2` with the migration design | B (scope) | G0 |
| 7 | Signed `economy-statement/1` | arch O9 | include (1 + 3 pd, about 0.8 ECD); it is the only external check on issuance | **B6**, CF5 | S0 |
| 8 | `SA-*` failure freezes all three flags; alias for `RESERVE_FROZEN` | arch O8, O10 | all three; keep code + `params.reason` | B3 | S0 |
| 9 | Deletion remainder in STANDALONE; manual export/deletion as the alpha form of D61 | arch O5, mx O-3, DR-03 | remove `WITHDRAW` in STANDALONE; manual runbook | **A5**, LEG-03 | before A5 |
| 10 | Audit integrity in STANDALONE form and its disclosure | mx O-2 | accept (daily signed head preserved off-site, operator still trusted) | **A3**, LEG-03 | before A3 |
| 11 | Production database starts fresh (no D85 run, trivial column drop) | mx O-7, GR-03 | fresh | A4, A6 | G0 |
| 12 | `currency_origin`: not added | arch O6 | do not add | B (migration seam) | S0 |
| 13 | PF-01/PF-02 exclusions as P1; boards as P1 | mx O-4, O-5 | P1 (spec in A7, UI behind a capability) | **C scope** | G0 |
| 14 | Migration spike before admission, or only before the beta | mx SA-09 P0 | keep it a pre-admission gate, but parallel; accept defaults of rows 22-24 for the spike | admission (not C) | G0 |
| 15 | Frontend theme: derived light variant or dark only | fe 2.2, 12 | dark only for the alpha saves 3-5 days of re-theming and the light axe runs; decide at G0 | **C-core W1** | G0 |
| 16 | Frontend capacity: one, two or three agent streams | fe 11 | three streams after W1 | C | G0 |
| 17 | E-mail processor and data-processing terms (D38; OPS-D2) | mx LEG-04, register D38 | provider with EU region, tracking off; SMTP-compatible | A1 credentials, D5, **admission** | week 2 |
| 18 | Hosting provider and region (D39; OPS-D1) and a short-lived second machine for the drill | mx LEG-05, OPS-09 | EU, one VPS | **D2, D4**, admission | week 2 |
| 19 | Off-site backup storage (OPS-D3) and alert channel (OPS-D4) | mx OPS-13 | object-locked bucket in another region/provider | A3, D3, D5 | week 2 |
| 20 | Retention periods (D9) | mx LEG-06 | approve the M0.5 defaults after a read | A6, admission | before A6 |
| 21 | Alpha legal set: D6 list review (D87), D42 complete policy + six D116 items, proportionate review L1-L11 and L17, LEG-03 rules/privacy text incl. native RU read, F4 invitation list, escalation triggers | mx MOD-02/03, LEG-01..09, register D116 | start now, in this order: counsel engagement, D42 items, rules text | **admission only** (calendar-bound) | start G0 |
| 22 | Migration D1 operator accounts at the cut; D2 no equity top-up in the funding | mig D1, D2 | retire first; never | spike contract, B10 | before the spike's cut experiment |
| 23 | Migration D3 deadlines (T1), D4 manifest format (M-A), D5 funding memo, D6 two-operator approval, D10 up to 8 funding txs | mig D3-D6, D10 | as `mig` recommends | spike (defaults suffice), B10 | spike / B10 |
| 24 | Migration D7 no in-log marker, D8 activation order, D9 redeemable-balance terms | mig D7-D9 | as `mig` recommends | B10 only | before the beta |
| 25 | Authorisation of each milestone start (repository rule) | m1-roadmap §4, roadmap | one blanket authorisation of A-M1.9-S/A/M, A-M1.10, A-M1.11 inside this plan | all | G0 |

**Blocking engineering start:** rows 1, 3, 15, 25 (and 13, 16 for scope). **Blocking admission only:** rows 5, 17-21. Everything else can have a stated default.

---

## 6. Go/no-go checklist for admission [R]

Engineering (each with evidence link):
1. Both-mode CI green on the release commit, including the `localnet` job and the BACKED differential tests (SA-08).
2. `invariant_check` with `SA-1..4` passes on the production database; settlement freeze and lift tested; cap and grant budget set; economy statement publishing (if O9).
3. Hidden-market leak and permission suites green; frontend wire assertion shows no chain vocabulary; mode never branches on ordinary rows.
4. Real login through the chosen e-mail processor from the production domain; bounce path shown.
5. D86 API accepted; PF-05/06/07 present; axe clean on the chosen themes and viewports; owner review of all 26 screens.
6. Backups running; **manual full restore on a separate machine within 7 days** with RTO recorded; weekly drill green; `BackupStale`, `RestoreDrillStale` clear.
7. Every essential alert fired once; external heartbeat arrives; `AuditHeadMissing` and the off-site head verified independently.
8. `deposit_code.code` dropped; D85 zero-row evidence on the fresh database; M1.5 carry-over checklist complete.
9. Operator handbook rehearsed, including the **suspension drill** and one export-and-erase drill on a restored copy.
10. Migration spike evidence accepted (C1-C8) and the contract merged.
11. Light security review: no open high or critical finding.

Owner and counsel (calendar-bound): 12. D42 complete policy and the six D116 items closed (authority and jurisdiction, retention schedule,
external-disclosure review, incident procedure, notification restrictions, final review). 13. D38 and D39 in place; processing terms signed. 14. D6 list
review recorded. 15. Participation rules, privacy notice and STANDALONE disclosures in RU and EN (currency internal, no external value, no withdrawal, reset/pause/end with 30 days'
notice, one-way later conversion possible, names-hidden concealment is from members, not the operator); native RU read done. 16. Proportionate legal
review recorded (L1-L3, L5-L11, L17); F1-F4 satisfied (below 30 participants and three communities); escalation triggers are runbook entries. 17. Invitation list with
legal basis, retention and notice line. 18. Dry run with test accounts by the owner on production; accounts deleted afterwards. 19. Owner signs.

---

## 7. Risks to the schedule [R unless cited]

| Risk | Effect | Mitigation |
|---|---|---|
| `posting_check` differential test fails or reveals a BACKED regression (`arch` 3.2, high) | +1-2 weeks on B; gates IP7 | B2 starts immediately after B1; C proceeds against CF1 and a stub |
| Frontend longer than 36 ECD (`fe`: low end needs `demo/` reuse for S10) | admission moves 1:1 | dark only; P1 screens behind capabilities; three streams |
| Counsel/owner chain longer than engineering | admission moves 1:1 | start now; legal does not wait for G0 |
| Year-end holidays [A] | slower owner and counsel replies | stated in the pessimistic case only |
| Two modes double the test matrix (`mx` 9) | CI time | one engine, mode edges only; CI timeout already raised once (40 min for M1.7) [V, `13932f8`] |
| Reusing demo code reintroduces fabricated chain artefacts (`mx` 9) | breach of SA-04 | vocabulary scan in D8 |
| Operator trust is inherent in Standalone (`arch` 2.1) | trust, not schedule | cap, audit, statement, disclosure; not a plan item to remove |

---

## 8. Dates to first admission (start 2026-12-04, Friday)

### 8.1 Assumptions [A]

- One owner; agent streams as in M1.6-M1.8; owner gate latency: O 1 day, R 2-3 days, P 5+ days.
- Engineering ECD from the tables above converted to calendar days with x1.0 / x1.4 / x2.0.
- Counsel and owner chain starts 2026-12-04 and runs in parallel. Its length is **not in any input**; the figures are guesses: O 3 weeks, R 6-8 weeks, P 12-14 weeks.
- First admission = max(engineering-ready, calendar-ready) + restore drill, dry run, go/no-go (O 3 days, R 5-7, P 10).
- M1.8 acceptance is not counted separately (about a day; it overlaps G0).

### 8.2 Engineering time, separated from owner/counsel time

| Event | Optimistic | Realistic | Pessimistic |
|---|---|---|---|
| G0 answered | 12-05 | 12-08 | 12-14 |
| B0 spec + CF1 (1-2 ECD + review) | 12-07 | 12-12 | 12-23 |
| B core done (B1-B8) | 12-12 (4-5 ECD) | 12-24 (7 ECD x1.4 = 10 d, after S0) | 01-17 (12 ECD x2) |
| A done | 12-13 | 12-24 | 01-12 |
| C frontend build done (starts CF1) | 12-20 (12-16 ECD) | 01-17 (26 ECD x1.4 = 36 d from 12-12) | 03-04 (about 70 d from 12-23: 45 ECD x1.5 effective) |
| D done incl. drills on the near-final build | 12-22 | 01-20 | 02-27 |
| IP7 full-stack E2E, fixes, owner review round (W8 inside) | 12-25 | 01-24 | 03-10 |
| **Engineering-ready** | **2026-12-26** | **2027-01-24** | **2027-03-10** |
| **Owner/counsel-ready** (rows 17-21 closed, rules text approved) | 2026-12-28 | 2027-01-29 | 2027-03-12 |
| Final drill, dry run, go/no-go | 3 days | 5-7 days | 10 days |
| **First admission** | **2026-12-31 to 2027-01-04** | **2027-02-03 to 2027-02-10** | **2027-03-22 to 2027-04-10** |

The realistic frontend date uses 26 ECD (middle of `fe`'s 22-36 for two streams) x1.4 for weekends and review latency, from CF1 on 12-12.
The pessimistic frontend date uses about 45 ECD with an effective 1.5 factor (streams overlap, so the full x2.0 is not applied to the whole chain) [A].

### 8.3 Reading the range

- **Optimistic** needs everything at once: answers within a day, no `posting_check` rework, dark-only theme, three frontend streams, a counsel opinion in three weeks over the year-end. [A] unlikely; treat as a lower bound, not a plan.
- **Realistic: first admission early February 2027.** Engineering finishes in late January; counsel and rules text finish about the same time, so neither side has slack.
- **Pessimistic: late March to April 2027.** The calendar chain, not the code, is the more likely cause of a miss.
- **Largest lever on engineering:** the frontend (theme decision, reuse of `demo/`, stream count). **Largest lever on calendar:** starting counsel and D38/D39 immediately.
- Compared with `mx` §7 "8 to 14 working weeks to first admission": that range (late January to mid-March) brackets the realistic case here; the history-based optimistic case is faster, and the plan adds explicit separation of owner/counsel time.

---

## 9. What this plan deliberately does not add

No generic chain-plugin framework, no multiple currencies, no federation, no image evidence, no self-service export/deletion before admission,
no productised migration tool before the alpha report, no new canonical record unless O9 is accepted, no `currency_origin`, no new frontend scope beyond `fe` §5.
Items classed P1 in `mx` stay in A-M1.13. The plan changes no accepted decision; every amendment is listed in section 5 for the owner.

## 10. Labelled summary

**[V]** history timings (1.2); head revision 0011 and `EXPECTED_HEAD`; no `ops/` Compose; no audit-head job in `backend/src` (only a record schema); e-mail sinks are `log`/`file`;
OpenAPI and `ddl.sql` sizes; retention parts list; the change-request commit pattern; the numbers in the four inputs as quoted.
**[A]** calibration factors and the person-day to ECD conversion; stream-count speed-ups; ECD per sub-task (inputs give only totals per row/package); counsel duration; decision numbering ranges;
B10 estimate; year-end effects; that the last decision number is D119.
**[R]** the stream split, freezes CF1-CF6, revision numbers 0012-0017, merge rules, milestone boundaries, gates, checklist, dates.
