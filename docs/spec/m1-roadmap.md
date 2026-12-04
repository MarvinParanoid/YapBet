# M1 Implementation Roadmap (YapChain-first closed alpha)

Status: **REVISED (M0.5.1, YapChain-first) — proposal for owner approval**. Replaces the M0.5 points-first roadmap
(M1.1–M1.9 on points, stage S0). YapChain is mandatory and native testnet YAP is the only currency
([YapChain-first](../architecture/yapchain-first.md), REQ-B1); the roadmap is therefore built from **incremental
vertical slices** that touch the real chain from the first milestone, with an **early end-to-end integration
milestone** and a final alpha acceptance on a **real YapChain network**. Each milestone is independently
reviewable and ends with **owner acceptance**. No dates are given; no performance is promised (REQ-N9). Tests named
here are defined in the [test strategy](test-strategy.md); dependency details are in the
[ecosystem dependencies](../plans/ecosystem-dependencies.md).

## 0. Proposed M1.1 scope (summary)

The **first executable milestone is M1.1 Foundation, CI and chain test harness**. It can start as soon as M0.5.1 is
accepted and needs nothing from the YapChain ecosystem that does not already exist: it uses the **isolated test
adapter** (C1) and a **YapChain localnet** (C2) built from the accepted YapChain commit **`093927a`** (M2.8.4d
accepted; protocol v2 implemented; the M2.8.4e acceptance is in progress and moves the pin later). Scope:

- `backend/` Python package (FastAPI API + worker entry points) and a separate `gateway/` package, with module
  boundaries enforced by import-linter (the application never imports gateway signing or key code, REQ-B8); pinned,
  hashed dependencies.
- PostgreSQL 18 with Alembic: baseline migration with roles (including `yapbet_gateway`), `yb_now()`, idempotency,
  outbox, worker heartbeat, audit-log and job tables; reference [DDL](schema/ddl.sql) checked against migrations for
  the tables that exist (T-MIG-01).
- Cross-cutting infrastructure: transaction helper with the lock order of
  [state machines §8.1](domain-state-machines.md#81-lock-order-deadlock-avoidance), `Idempotency-Key` middleware, RFC
  9457 error model ([API §3](api.md#3-error-model)), `server_time`, request ids, JSON logging without personal data,
  `/healthz` and `/readyz`.
- Worker skeleton: `advance_due` with `FOR UPDATE SKIP LOCKED`, heartbeat, `outbox_dispatch` to a development sink,
  failpoints.
- Canonical-format core library (pure): JCS, tagged SHA-256, Ed25519 sign/verify, `cmid`/`pmid` — reproducing the
  [crypto vectors](vectors/crypto/).
- **Chain harness**: the gateway's node-facing port (interface only), the **C1 adapter** with fault injection, the
  pin file `ops/yapchain.lock`, CI job `yapchain-images` (build `yapchain:local` / `yapchain-cometbft:local` from the
  pinned commit with YapChain's own build script; YapChain does not publish images today) and `localnet` (4 validators
  + 1 full node), the conformance suite **`T-CHAIN-CONF`** passing on C1 and C2, and a **CLI-bridge smoke**: read
  chain id and genesis hash, sign a transfer offline with explicit nonce, fee and expiry between localnet test keys,
  send it once, wait, look it up by `tx_id` and by `executed(sender, nonce)`.
- Docker Compose development stack (api, worker, postgres, Caddy, localnet) and test infrastructure
  (testcontainers, fixture builder, test clock).

## 1. Priorities, milestones and blocking status

Priority language: **P0** = the first end-to-end testnet slice; **P1** = the closed alpha; **P2** = later.

Status: **Unblocked** — can be built *and accepted* with what exists today (C1 adapter + C2 localnet from the accepted
YapChain commit). **Acceptance-blocked** — can be built now, but acceptance needs an ecosystem dependency.
**Blocked** — cannot start its defining work without an ecosystem dependency.

| Milestone | Name | Priority | Status | Ecosystem dependency that blocks it |
|---|---|---|---|---|
| **M1.1** | Foundation, CI and chain test harness | P0 | **Unblocked** | — (pin `093927a`; CI read access to the YapChain repository) |
| **M1.2** | Reserve ledger and chain gateway on localnet | P0 | **Unblocked** | — (uses YapChain's internal execution queries at the pin; see §2) |
| **M1.3** | End-to-end slice on localnet ("E2E-L") | P0 | **Unblocked** | — (localnet faucet stand-in, CLI wallets, CLI/RPC as explorer) |
| **M1.4** | First end-to-end testnet slice ("E2E-T") | P0 | **Blocked** | a reachable YapChain testnet (YapChain M5 or an owner-approved interim network); M2.8.4e acceptance (pin); the M2.8.5 integration contract **or** owner acceptance of the pinned internal interface; a faucet path (M2.11 or a manual procedure) |
| **M1.5** | Accounts, communities, invitations, grants and wallet API | P1 | **Accepted** ([report](../research/m1.5-accounts-communities-report.md)) | — |
| **M1.6** | Markets, predictions and forecasts | P1 | **Accepted — PASS WITH MINOR FINDINGS**, published `b20c7dd` (2026-12-03; D80–D87; CI 47065591931 10/10; [report](../research/m1.6-markets-predictions-report.md)) | — |
| **M1.7** | Challenges | P1 | **Accepted — PASS WITH MINOR FINDINGS**, published `13932f8` (2026-12-03; D103–D106; CI 47122454113 10/10; [report](../research/m1.7-challenges-report.md)) | — |
| **M1.8** | Resolution, disputes and settlement | P1 | **Accepted** 2026-12-04, published `4b229cf` + CI fix `805967e` (CI 47284147187 10/10; [report](../research/m1.8-resolution-disputes-report.md)) | — |
| **M1.9** | Reputation, verification, exports, anchors and reserve reports | P1 | **Unblocked** | — (anchors on localnet; on the testnet in M1.11) |
| **M1.10** | Production frontend and wallet screens | P1 | **Unblocked** | — (explorer links fall back to tx ids and CLI commands while YapScan M2.9 does not exist) |
| **M1.11** | Security, operations and testnet deployment | P1 | **Acceptance-blocked** | the same reachable testnet as M1.4 (deployment, node, rehearsals, measurements on the real network) |
| **M1.12** | Closed-alpha readiness on YapChain testnet | P1 | **Blocked** | testnet (M1.4), faucet path for users or grants-only onboarding, wallet: YapChain CLI with safe deposit and withdrawal instructions (D49 amended; YapWallet GUI not required for the first closed beta), signed daily audit heads (M1.9), legal blockers |
| **M1.13** | Closed alpha run (was M1.10 in M0.5) | P1 | after M1.12 | — |

> **Standalone alpha (D120-D126), 2026-12-04:** streams A (M1.9 essentials), B (STANDALONE mode), C (`web/`) and D (`deploy/`) are integrated on local `main` and are **complete locally, awaiting owner acceptance**; nothing is published. See [standalone-contract.md](standalone-contract.md) and [deploy/](../../deploy/README.md).

Order: M1.1 → M1.2 → M1.3, then **M1.5 → M1.10 continue without waiting for M1.4**. M1.4 is accepted as soon as its
dependencies exist (it reuses the M1.3 slice and is mostly deployment and evidence); it must be accepted before
M1.11's acceptance. If the testnet appears early, M1.4 runs right after M1.3 as planned. Sequential acceptance is
otherwise kept for a solo developer.

```mermaid
flowchart LR
  M11[M1.1 harness] --> M12[M1.2 gateway] --> M13[M1.3 E2E localnet]
  M13 --> M15[M1.5] --> M16[M1.6] --> M17[M1.7] --> M18[M1.8] --> M19[M1.9] --> M110[M1.10]
  M13 --> M14[M1.4 E2E testnet]
  NET{{reachable testnet<br/>YapChain M5}} -.blocks.-> M14
  M14 --> M111[M1.11]
  M110 --> M111 --> M112[M1.12 alpha readiness] --> M113[M1.13 alpha run]
  WAL{{wallet: CLI or YapWallet M2.10}} -.blocks.-> M112
```

## 2. Ecosystem dependencies and interim choices

Full matrix: [ecosystem dependencies](../plans/ecosystem-dependencies.md). How the roadmap handles each:

| Dependency | Status at YapChain `d56e2d7` | Interim choice | Needed for | Final |
|---|---|---|---|---|
| Protocol v2 acceptance (YapChain **M2.8.4e**) | implemented; acceptance in progress | pin the accepted `093927a`; re-pin when M2.8.4e is accepted and re-run `T-CHAIN-CONF` + `T-GW` | M1.4 (pin an accepted v2 commit) | pin of the network's release |
| Integration contract (YapChain **M2.8.5**: read contract for account state, tx and `executed` lookups; CLI `--json` and exit codes) | not started; the ABCI queries `/tx/<tx_id>` and `/executed/<address>/<nonce>` exist as an internal interface | the gateway pins the internal interface with a version check; tests marked `internal-interface` | M1.4: the contract **or** the owner's acceptance of the pinned internal interface for P0 (decision RM-2) | M1.12: the published contract (or the same owner acceptance renewed for the alpha) |
| **SDK** (M2.8.5, C++23) | not started | CLI bridge (alpha phase 1) | nothing in P0/P1 | P2: gateway on the SDK |
| **Reachable testnet** (YapChain **M5** "closed testnet", PROPOSED) | none; localnet only | localnet (C2) for M1.1–M1.3 and M1.5–M1.10 | **M1.4, M1.11, M1.12** | YapChain M5 or an interim network the owner approves (≥ 4 validators, published chain id and genesis, wallet RPC endpoint, reset policy; decision RM-1) |
| **Faucet** (YapLab **M2.11**) | genesis faucet account only (team key) | localnet: a genesis-funded test key; testnet: a manual transfer by the faucet key holder to YapBet's grant budget and to testers' wallets | M1.4 (manual is acceptable) | M1.12: grants-only onboarding needs only the budget transfer; a faucet for members' own wallets is P1-desirable, not blocking |
| **Wallet** (YapWallet **M2.10**) | not started; YapChain CLI works | CLI wallets for testers | M1.4 (CLI) | M1.12: YapWallet minimal **or** CLI for technical alpha members (D49) |
| **Explorer** (YapScan **M2.9**) | not started | **CLI/RPC queries** (`yap network tx`, `query account`, `query block`) against YapBet's own node are the explorer interface; YapBet shows `tx_id`s with the exact CLI command | nothing blocking | YapScan links when available (P1-optional, P2 otherwise) |
| **Node images** for CI | built locally by YapChain's script; not published | YapBet CI builds from the pinned commit (needs repository read access) | M1.1 | published, pinned images — a YapChain-side decision (X7) |

## 3. Naming and changes to the main roadmap

| M0.5 roadmap (points-first) | This roadmap |
|---|---|
| M1.1 Backend foundation, PostgreSQL and CI | **M1.1** Foundation, CI and chain test harness |
| M1.2 Authentication, users and communities (with points allowance) | split: minimal auth in **M1.3**, complete in **M1.5** (with grants and the wallet API instead of allowances) |
| M1.3 Markets, predictions and accounting ledger | ledger and reserve in **M1.2**; markets in **M1.3** (slice) and **M1.6** (complete) |
| M1.4 Challenges | **M1.3** (slice), **M1.7** (complete) |
| M1.5 Resolution, disputes and settlement | **M1.3** (undisputed path), **M1.8** (complete) |
| M1.6 Reputation, receipts verification and exports | **M1.9**, plus anchors and reserve reports |
| M1.7 Production frontend integration | **M1.10**, plus wallet screens |
| M1.8 Security, E2E and operational readiness | **M1.11**, plus the node, the gateway and testnet deployment |
| M1.9 Points-based closed-alpha readiness | **M1.12** Closed-alpha readiness on YapChain testnet |
| M1.10 Closed alpha run | **M1.13** Closed alpha run |
| — | **M1.2**, **M1.3**, **M1.4**: new (gateway, early end-to-end slices) |

The main [roadmap](../plans/roadmap.md) still names the points-based M1.1–M1.9 and "M1.10 Closed alpha run"; it must
be updated with this renaming (beta "depends on **M1.13** go"); decision D44 is superseded accordingly.

## 4. Common rules for every milestone

| Rule | Statement |
|---|---|
| Definition of done | all listed tests exist and pass in CI on the milestone commit (including the `localnet` job when the milestone touches chain code); the specification documents touched are updated in the same milestone (deviations recorded in a milestone report under `docs/research/`); a demo script shows the milestone's behaviour |
| Evidence | every report names the commit, PostgreSQL version, **YapChain pin** (commit and image digests) and, for testnet milestones, the network's chain id, genesis hash and the transaction ids used as evidence. Adapter (C1) results alone never accept chain behaviour ([test strategy TS-8](test-strategy.md#1-principles)) |
| Acceptance | the owner reviews the report (scope delivered, deviations, test evidence, open issues) and accepts or requests changes; acceptance is recorded with the commit hash |
| Commits and push | local commits; pushing per the owner's instructions at acceptance |
| Other repositories | YapBet never changes YapChain, YapWallet, YapScan or YapLab; needs are raised as proposals in the [ecosystem dependencies](../plans/ecosystem-dependencies.md) |
| Global stop conditions | stop and escalate to the owner when: (1) an economic, reputation or crypto vector cannot be reproduced; (2) an invariant — including the reserve identity — fails for an unexplained reason; (3) a requirement or decision proves contradictory or unimplementable without changing an accepted decision or a `REQ`; (4) anything would require holding user keys, browser transaction signing, a re-implementation of YapChain serialization, a real-money feature or a third-party script; (5) a privacy rule cannot be met on some channel; (6) YapChain behaviour at the pin differs from its documentation in a way the gateway depends on (fees, expiry, nonces, finality, query paths, CLI exit codes) — report to the YapChain side with evidence, never work around it silently; (7) estimated remaining work exceeds the original estimate by more than 50 %; (8) a dependency's licence is not permissive or compatible |
| Out of scope for all of M1 | Model B (wallet-native markets), browser signing, smart contracts, critical market checkpoints, auto-sweep, Telegram, multiple-outcome markets, Blind markets, native apps, public discovery, AMMs or order books, paid features, mainnet |

## 5. Milestones

### M1.1 Foundation, CI and chain test harness — P0, Unblocked

| Aspect | Content |
|---|---|
| Scope | §0 |
| Deliverables | `backend/` and `gateway/` packages with `pyproject.toml` (pinned, hashed); Alembic baseline; `compose.yaml` for development including a localnet profile; `ops/yapchain.lock`; C1 adapter; `T-CHAIN-CONF`; CI jobs `spec`, `backend-lint`, `backend-unit`, `backend-db`, `yapchain-images`, `localnet` ([test strategy §10](test-strategy.md#10-ci-evolution-for-m1)); measured image build time and caching decision; M1.1 report |
| Dependencies | M0.5.1 accepted; YapChain commit `093927a` readable by YapBet CI (decision RM-3: repository access or a mirror); no owner decision blocking (D17 stack approved) |
| Non-goals | any domain endpoint; authentication; ledger postings; deposits, withdrawals or intents beyond the CLI-bridge smoke; production deployment; frontend changes |
| Acceptance criteria | `docker compose up` starts api, worker, postgres, Caddy and a localnet; `/readyz` reports each check; an idempotent demo endpoint (test-only) proves key replay; the worker processes a synthetic due item exactly once with two workers; crypto vectors reproduced; `T-CHAIN-CONF` passes on C1 **and** C2 with parameters read from the same pin file; the CLI-bridge smoke passes on C2; CI green |
| Required tests | T-UNIT (canonical core), T-DB (append-only trigger, idempotency storage), T-MIG-01/05, T-CONC-03, T-CRASH-05, T-OPS (health/readiness), T-CHAIN-CONF (C1, C2), `spec` job |
| Stop conditions | YapChain images cannot be built reproducibly from the pinned commit in CI (escalate: image publication X7 or a mirror); the CLI at the pin does not support explicit nonce/fee/expiry offline signing or `--json` as documented in YapChain's `cli-network.md`; the localnet is not stable on CI runners (evidence to YapChain); PostgreSQL behaviour needed by the design differs from the specification; crypto vectors disagree between Python and the Node verifier |

### M1.2 Reserve ledger and chain gateway on localnet — P0, Unblocked

| Aspect | Content |
|---|---|
| Scope | **Ledger in yip** ([accounting invariants](accounting-invariants.md)): accounts (member, escrow, `chain_reserve` contra, `pending_withdrawal`, suspense, operator fees, operator equity incl. grant budget, network fees), balanced postings, the reserve identity, freeze flags. **Gateway** ([YapChain-first §5](../architecture/yapchain-first.md#5-chain-gateway-and-transaction-lifecycle), [state machines §11](domain-state-machines.md#11-yap-flows-deposits-withdrawals-chain-intents-grants)): obligations → intents → offline signing through the CLI bridge with explicit nonce, fee and expiry → persisted bytes → broadcast → `FINAL` / `UNKNOWN` / `NOT_EXECUTED` (proof) / `HALTED`; network identity check; independent limits (SEC-GW4); hot cap; import of offline-signed cold transfers. **Watcher**: deposits `SEEN` → `CREDITED` / `SUSPENSE` (DEP-1…5), grant-budget funding from the configured faucet address, deposit returns. **Reconciliation** job and reconcile mode; restore → reconcile (REQ-N10). Operator commands (`yapbet-admin`) drive deposits codes, withdrawals and top-ups for test users created by the fixture builder (no member API yet) |
| Deliverables | gateway service and container; watcher; `reserve_reconcile`; admin commands; migrations for chain tables; failpoints at every gateway step; M1.2 report with the internal-interface inventory (which YapChain queries the gateway uses and how they are version-checked) |
| Dependencies | M1.1; YapChain's internal execution queries at the pin (accepted for development, §2); provisional defaults for limits (SEC-W6) and the hot cap (OPS-D9), changeable later |
| Non-goals | member-facing wallet API and auth (M1.3/M1.5); anchors and reserve reports (M1.9); UI; testnet |
| Acceptance criteria | on C2: a CLI wallet deposits with a code → exactly one credit after a final block; unknown code → suspense → return obligation → `FINAL`; withdrawals to a never-funded and to an existing address → `FINAL` with the previewed fee; a cold → hot top-up imported as bytes → `FINAL`; the reserve identity holds after every step; all `T-GW` tests green on C1 and their C2 variants green; T-BAK-06 green; the application container cannot read any key file |
| Required tests | T-GW-01…13 (C1 and the C2 variants), T-CHAIN-CONF, T-PROP-06, 07 (08 nightly), T-CONC-10, 12, T-CRASH-06, T-BAK-06, T-DB (chain tables, unique keys), T-UNIT (fee preview, address and code parsing), T-OPS (gateway readiness, key isolation) |
| Stop conditions | a non-execution proof cannot be established with the queries available at the pin; `executed(sender, nonce)` or tx lookup by id is unreliable on a full node with the full-history profile; the CLI's `unknown` cannot be distinguished from a failure; the reserve identity fails for an unexplained reason; M2.8.4e changes protocol facts the gateway uses (re-pin, re-run; escalate if the design is affected) |

### M1.3 End-to-end slice on localnet ("E2E-L") — P0, Unblocked

| Aspect | Content |
|---|---|
> **Owner scope for M1.3 (2026-12-02), which prevails over the rows below:** a narrow vertical slice through the real API — email-code auth (development mail sink, never in production), a private community with invitation and membership, D56 grants, deposit instructions, wallet balance and history, **one binary market** (predictions, escrow, closure, outcome proposal, dispute window, **one dispute path** decided by a named reviewer, settlement), **one challenge**, withdrawal to an independent wallet, reconciliation; probability **forecasts are deferred**. Contracts: [M1.3 integration contracts](m1.3-integration-contracts.md).

| Scope | the thinnest member-facing path that runs **T-E2E-YAP** ([test strategy §3.14](test-strategy.md#314-end-to-end-yap-flow-t-e2e-yap)) through the API on C2: email one-time code login (development sink), sign-up with age confirmation, one community and one invitation; **welcome grant** from a grant budget funded by an on-chain transfer from a genesis-funded localnet key (the faucet stand-in); deposit code and deposit instructions; withdrawal address registration (verified by a deposit) and a withdrawal with step-up; an **Open pool market**: create, predict with stake and optional forecast, automatic close, resolver proposal with a note as evidence, dispute window passing without a dispute, settlement through the `settle()` port (WINNER, ONE_SIDED_REFUND, EVENT_VOID); a **challenge**: create, partial accept, close, propose, confirm, settle; receipts for predictions; member balance and YAP history; reconciliation; history through the explorer interface = CLI/RPC queries against the own node |
| Deliverables | API operations for the slice (subset of [the OpenAPI document](openapi/yapbet-api.yaml)); `T-E2E-YAP` in the `localnet` CI job; a demo script (API + CLI wallets) with recorded output; M1.3 report |
| Dependencies | M1.2; owner decisions: D5 (email-only is enough for the slice), D14 age threshold (configured default), D35 grant defaults (provisional: 100 YAP once per user, budget funded on chain) |
| Non-goals | production frontend (M1.10; the slice is demonstrated through the API and CLI wallets); names-hidden markets, disputes, votes, moderation, zero-stake forecasts, boards, exports, anchors, passkeys; any testnet |
| Acceptance criteria | the eight steps of T-E2E-YAP pass on C2 in CI: (1) a member obtains native localnet YAP in their own CLI wallet; (2) funds participation by a deposit, and a second member by the welcome grant; (3) both take part in the market and the challenge; (4) the outcomes are resolved; (5) the correct YAP obligations settle (economic vectors agree through the database path); (6) a member withdraws to their own CLI wallet; (7) balances and transactions reconcile (reserve identity, one-to-one mapping); (8) every deposit, withdrawal and funding transaction is found by its `tx_id` with CLI/RPC queries and matches what YapBet shows |
| Required tests | T-E2E-YAP (C2), T-ECO-01, 03, 05 (slice subset), T-API-01…03 for the slice operations, T-SEC-01…11 subset (login, CSRF, step-up), T-PRV-05, T-CONC-02, 10, 11, T-GW regression |
| Stop conditions | the slice needs an OpenAPI change that affects money or privacy rules; grant-budget funding cannot be told apart from member deposits on chain; the E2E run is unstable for reasons on the YapChain side (escalate with logs) |

### M1.4 First end-to-end testnet slice ("E2E-T") — P0, **Blocked**

| Aspect | Content |
|---|---|
| Scope | the M1.3 slice on a **real YapChain testnet**: a staging deployment (api, worker, gateway, postgres, Caddy) with **YapBet's own full node** synced from genesis ([operations §3a](deployment-and-operations.md#3a-yapchain-full-node)); reserve, anchor and cold keys created for that network (cold offline); network identity configured; grant budget funded by the faucet key holder; testers (the owner and team, test accounts only) with CLI wallets funded from the faucet path; explorer interface = CLI/RPC (YapScan if it already exists) |
| Deliverables | staging deployment configuration; T-NET evidence (tx ids, heights, chain id, genesis hash); a short runbook for funding and key creation; M1.4 report |
| Dependencies (blocking) | (a) a **reachable testnet**: YapChain M5 or an interim network the owner approves (RM-1); (b) the pin moved to an **accepted** protocol v2 commit (M2.8.4e); (c) the **M2.8.5 integration contract** or the owner's acceptance of the pinned internal interface for P0 (RM-2); (d) a **faucet path**: a manual transfer from the faucet account is acceptable (M2.11 not required); (e) wallet: **CLI** (YapWallet not required); (f) explorer: CLI/RPC |
| Non-goals | real users (legal blockers L1–L3, L5, L6 do not apply to test accounts of the team); P1 features; production hardening beyond staging; fault injection that affects other users of the network |
| Acceptance criteria | T-E2E-YAP steps 1–8 pass on the real network with recorded transaction ids; the own node, not a third-party endpoint, is the only authority for credits and payouts; the configured chain id and genesis hash match; a gateway crash during a withdrawal and an own-node restart with an unconfirmed transaction complete exactly once; reserve identity and one-to-one mapping hold at the end |
| Required tests | T-NET-01, 02, 03, 06; T-CHAIN-CONF against the testnet's parameters (read-only checks); the M1.3 suite green on the pinned commit |
| Stop conditions | the network is unreachable or unstable for reasons outside YapBet; the network is reset during the milestone; observed behaviour differs from the localnet (fees, expiry, query paths) — re-pin and re-run conformance, escalate to YapChain; the internal interface changes without notice |

### M1.5 Accounts, communities, invitations, grants and wallet API — P1, Unblocked

| Aspect | Content |
|---|---|
| Scope | complete auth: email link + code, sessions, CSRF, rate limits, optional passkeys for **login only** (passkeys never authorize YapChain transactions, REQ-B8), account settings, staff accounts and step-up (REQ-A1–A5, B4); communities complete (policy versions, roles, owner transfer, leave, remove, close flag without the void cascade) and invitations (REQ-C1–C7); **grants complete** (once per user, invited users only, per-inviter and daily caps, budget exhaustion → `REFUSED`, REQ-W5, D35); **wallet API complete**: deposit codes with rotation (DEP-5), addresses (`UNVERIFIED`/`VERIFIED`/`REVOKED`), withdrawals with step-up, 24 h cooling-off for unverified addresses, per-user limits, cancel rules (WD-1…5), YAP history with transaction ids; community-log core and `signed_heads`; audit log; `invariant_check`; RU/EN emails |
| Deliverables | API operations for auth, users, communities, invitations, memberships, grants, deposits, addresses, withdrawals, YAP history; email templates; M1.5 report |
| Dependencies | M1.3; owner decisions D5 (login methods), D14 (age, legal), D35 (grant defaults and caps), withdrawal limits (SEC-W6) |
| Non-goals | markets beyond the M1.3 slice; UI; reserve reports (M1.9) |
| Acceptance criteria | scripted demo: two users sign up by invitation, one receives a grant, re-invitation grants nothing, per-inviter cap refuses the next grant; a withdrawal to an unverified address waits 24 h (test clock), to a verified one only step-up; the community log verifies and its head is signed; audit events recorded; localnet E2E still green |
| Required tests | T-SEC-01…16, 20…25, 28; T-DB (grant key `UNIQUE(user_id)`, address states, withdrawal states); T-CONC-07, 10, 11; T-API-01…03, 05; T-PROP-05; T-PRV-05; T-E2E-YAP regression |
| Stop conditions | email enumeration or timing tests (T-SEC-02/03) cannot pass with the chosen design; step-up or cooling-off cannot be enforced server-side for every withdrawal path; the log-head lock shows contention problems even in tests |

### M1.6 Markets, predictions and forecasts — P1, Unblocked

| Aspect | Content |
|---|---|
| Scope | market creation with validation, prohibited-topic screening and hold for review (REQ-M1–M3, S1), subject consent, rules commitment and clarifications (REQ-M4), visibility `OPEN` / `NAMES_HIDDEN`; predictions with stake locking in yip, cap, balance, same-side rules (REQ-P1–P3, P5); optional forecasts and revisions (REQ-P4); **zero-stake forecasts** (REQ-W9, P3, D47); receipts (REQ-P6); private leaves for names-hidden markets with the D46 padding; automatic close with the prediction-set commitment; `hidden_aggregates`; comments with pseudonyms; creator cancel; feeds with privacy filtering |
| Deliverables | API operations for markets, predictions, forecasts, comments, receipts; M1.6 report |
| Dependencies | M1.5; owner decisions D7 (resolver/subject policy), D8 (visibility), D47 (zero-stake forecasts), privacy decisions that change guards |
| Non-goals | disputes and complete settlement (M1.8); challenges beyond the slice (M1.7); boards (M1.9) |
| Acceptance criteria | flow B and flow I up to close via the API; names-hidden responses contain no foreign identity; a zero-stake forecaster creates no posting, cannot dispute and is shown nowhere as a participant; receipts verify; ledger conservation and reserve identity hold after randomised placement sequences |
| Required tests | T-ECO-01…04, T-DB (P1–P3, M1–M6), T-CONC-01, 02, 03, 08, T-PROP-01, 02 (placement subset), 03; T-PRV-01…03, 05, 07, 09, 11; T-SEC-14, 19; T-API |
| Stop conditions | a privacy rule (PRV-T, PRV-A*) cannot be met; the D46 padding cannot be verified by members with the published formats; screening blocks normal RU/EN phrases at a rate that makes markets unusable |


**M1.5 carry-overs (owner, supplemental M1.5 review, 2026-12-02; bounded remediation, not a redesign):**

1. Revoke the unused invitations a member issued when the member leaves or is removed; completed joins, historical
   records and D57 attribution are preserved; rejoining never reactivates old invitations; concurrent invitation
   consumption vs removal is covered by a test.
2. Preserve member-removal reasons in an access-controlled audit or moderation record; private moderation text never
   enters public or member-visible canonical logs.
3. Wallet freeze events are discoverable in the appropriate staff audit view.
4. A completed but failed passkey registration verification consumes its challenge (atomically); a fresh ceremony
   remains possible.
5. Review the conservative email-exclusion behaviour for temporarily refused grants: a temporary refusal is never
   treated as a successful issuance; D56/D57, one-grant-per-address and original attribution are preserved;
   conflicting requirements are reported before eligibility semantics change.
6. `LoginLinkPreview.this_device`, without exposing the HttpOnly login handle.
7. Correct the api.md error-code counts whenever the API specification changes.

### M1.7 Challenges — P1, Unblocked

| Aspect | Content |
|---|---|
| Scope | **O2 boundary (D88):** challenge lifecycle H1–H12, H14, H15: lock of `a`, partial acceptance with `A = floor(a·F/c)` and immediate release of `a − A`, decline, withdraw, expiry (15-minute minimum window, D98), mutual cancel (refused under `settlement_frozen`, D92), close, outcome proposal, confirmation and silence, disagreement, arbiter nomination (at creation, accepted with the challenge) and decision, **the 14-day no-proposal void H9 and the arbitration timeouts H15 (48 h without an arbiter, 72 h for the arbiter) — no stranded escrow (D89)**; private probabilities (not scored, D94); global blocks, cooldown and pair cap (T-SEC-26, D93, D100); text screening with holds and revision 0010 (D96); private receipts and log entries with the D90 commitment mapping (D97) |
| Deliverables | API operations for challenges; M1.7 report |
| Dependencies | M1.6; owner decision D22 confirmed before M1.8 |
| Non-goals | the jointly chosen decider (H13), full moderation (`staffRemoveChallenge`, reports), community-closure cascade and notifications (M1.8, D88, D101) |
| Acceptance criteria | the 16 criteria of the [M1.7 plan §10](../research/m1.7-challenges-plan.md#10-proposed-acceptance-criteria): flow C through every terminal path via the API on the real localnet; challenge vectors reproduced; no reachable funded state without a safe resolution or refund path |
| Required tests | T-ECO-03, T-DB (H1–H7), T-CONC-06, T-PROP-02 (challenge actions), T-SEC-26, T-API |
| Stop conditions | partial matching in the vectors disagrees with the state machines; `TERMS_CHANGED` cannot be produced deterministically |

### M1.8 Resolution, disputes and settlement — P1, Unblocked

| Aspect | Content |
|---|---|
| Scope | evidence (links, notes, images with re-encoding, REQ-R7); resolution, admin fallback, resolver-unavailable void; disputes, decider selection, claims and votes (REQ-R3, R4) with reviewer and voter eligibility that treats any forecast revision as a position ([reputation §2.5](reputation.md#25-exclusions)); challenge jointly chosen decider (H13, D22; H8–H12, H14, H15 moved to M1.7 by D88); settlement for all kinds incl. the event-time cutoff (REQ-R5, R6); admin cancel and moderation removal as event voids; community closure cascade; reports and staff moderation; `forecast_score` rows with `stake_free`; settlement freeze; **operator corrections credited from operator equity** (REQ-R8) |
| Deliverables | API operations for resolution, evidence, disputes, votes, challenge outcomes, reports, staff actions, corrections; worker transitions; M1.8 report |
| Dependencies | M1.7; owner decisions D7, D22 |
| Non-goals | boards and profiles (M1.9); UI (M1.10) |
| Acceptance criteria | flows B, C, D, E, F, F2, I end to end through the API with the test clock; every settlement reproduces the economic vectors through the database path; a broken invariant freezes settlement; killing the worker at every failpoint leads to exactly one settlement; reserve identity holds throughout |
| Required tests | T-ECO-02, 05; T-DB (M7–M16, H8–H15); T-CONC-04, 05, 09; T-PROP-02 (full action set), 03, 06; T-CRASH-01…05; T-SEC-17, 27; T-PRV-01, 02, 07, 08, 10, 15; T-API |
| Stop conditions | database-path settlement differs from the vectors in any line; a race produces an outcome not in [state machines §8.2](domain-state-machines.md#82-races-and-their-outcomes); the vote procedure cannot satisfy the names-hidden privacy rules |

### M1.9 Reputation, verification, exports, anchors and reserve reports — P1, Unblocked

| Aspect | Content |
|---|---|
| Scope | Results (net YAP) and Forecasting boards, seasons, `season_finalise`, profiles with the stake-free count ([reputation](reputation.md)); receipt verification (inclusion proofs, log heads, community-log export, verification CLI); user data export including YAP history with transaction ids (REQ-V2); account deletion, retention, deletion journal (REQ-V3, V4); **daily community-log anchors** via the gateway (`Burn{1 yip}` + memo, [canonical formats](canonical-formats.md)); **signed reserve reports** and member balance statements with inclusion proofs (REQ-W8); **signed daily audit heads** (SEC-AL4) with independent preservation or anchoring, so that deletion of a suffix of the audit log becomes detectable — a **mandatory closed-beta readiness item** (until then audit-log tamper detection is not complete) |
| Deliverables | API operations for boards, profiles, proofs, exports, deletion, reserve reports and statements; verification CLI (verifies anchors against CLI/RPC answers of any node the member chooses); M1.9 report |
| Dependencies | M1.8; owner decisions D15 (seasons), D9 (retention), reputation R-1…R-8 |
| Non-goals | ranking by vs group; scoring challenges; public verification portal; critical market checkpoints (P2) |
| Acceptance criteria | the reputation vectors (`v2`) are reproduced by the backend; a member verifies receipts, the community log and its anchor (on C2) from an export, on a machine without access to YapBet's server; the reserve report and a member statement verify; deleting an account keeps ledger, logs and reserve identity consistent |
| Required tests | T-REP-01, T-PROP-04, T-PRV-04, 06, 12, 13, 14; T-GW-14; T-SEC-24; T-BAK-03 (small scale); T-API |
| Stop conditions | a names-hidden contribution reaches a live board; exports or anchors cannot be verified offline with the published formats; the reserve report would reveal individual balances |

### M1.10 Production frontend and wallet screens — P1, Unblocked

| Aspect | Content |
|---|---|
| Scope | [frontend integration plan](frontend-integration.md): `web/` from the prototype's reusable code, generated typed client, screens and flows A–I on the real API, new screens (login, account, consent, community creation, notifications, reports, challenge outcome, staff console) and **wallet screens** (balance, "Add YAP" with reserve address, deposit code and CLI/YapWallet instructions, withdrawal addresses, withdrawal with fee preview and status, YAP history, reserve report); explorer links: YapScan when it exists, otherwise the `tx_id` with a copyable CLI command; RU/EN; blockchain vocabulary only on wallet screens (REQ-B7); **[Product Feedback #001](../product/product-feedback-2026-12-03.md) PF-01…PF-08 (D106), backend and frontend, no later than M1.10**; challenge rules copy ([frontend integration §4.9](frontend-integration.md#49-challenge-rules-shown-to-participants)) |
| Deliverables | `web/` package; E2E suite and axe suite against the Compose stack with localnet; screenshot set; M1.10 report |
| Dependencies | M1.9 |
| Non-goals | browser signing; wallet connection protocols; native apps; push notifications. **Visual direction** (owner, 2026-12-03): the YapChain-Ecosystem landing page is the preferred visual reference for the production frontend; the Social Ledger UX (D28 baseline, not validated with users) stays valid until the frontend review |
| Acceptance criteria | flows A–I and the wallet flows pass in Chromium against the Compose stack with a localnet; axe clean in light and dark, EN and RU; mobile checks at 360/390/430 px; the owner reviews new screens; **gate (D86):** the authenticated consent-draft revision API exists and is accepted no later than M1.10 (ownership and authorization, revision history, consent bound to the exact normalized content, earlier consent invalidated by material changes, existing deadlines, race-safe revision and publication) |
| Required tests | T-E2E-A…I, F2, ERR, WIRE and the wallet flows; T-A11Y-01…04; T-API-04, 06; Vitest component tests |
| Stop conditions | a prototype interaction cannot be supported without a contract change affecting privacy or money rules; the owner rejects the new screens' direction |

### M1.11 Security, operations and testnet deployment — P1, Acceptance-blocked (testnet)

| Aspect | Content |
|---|---|
| Scope | production deployment per [deployment and operations](deployment-and-operations.md) on the testnet (staging first): own full node, gateway container with keys, network identity, TLS, headers and CSP; monitoring with the chain alerts; runbooks incl. the chain runbooks (§11a) rehearsed on the testnet with staging addresses; pgBackRest and restic; restore drills **with chain reconciliation**; security review against [auth and security](auth-and-security.md) and the threat model incl. reserve theft, foreign nonce use and insolvency (T13–T15); ZAP, dependency and image scans; manual accessibility passes; cross-browser E2E; **measurements** ([operations §12](deployment-and-operations.md#12-capacity-and-resources-measured-in-m111-not-assumed)) including whether node and application fit on one VPS |
| Deliverables | `ops/` (Compose production files, Caddyfile, Prometheus rules, Alertmanager config, backup configuration, runbooks); security review report; measurement report; restore and reconciliation drill record; M1.11 report |
| Dependencies | M1.10; **M1.4 accepted** (reachable testnet); owner decisions OPS-D1…D12 |
| Non-goals | high availability; validators; performance targets beyond what the owner sets after the measurements |
| Acceptance criteria | all CI jobs green incl. nightly; every alert fired once in staging (chain alerts on C2 or by synthetic conditions); a restore drill from the off-site copy followed by chain reconciliation succeeds and RTO and reconciliation time are recorded; T-NET-04 and T-NET-05 recorded; no open high or critical finding; measurement report with no unmeasured claims and a node-placement recommendation (OPS-D7) |
| Required tests | T-BAK-01…06, T-CRASH (nightly), T-SECREG, T-SEC-13, 18, 28, 29, T-A11Y-M, T-E2E (all browsers), T-OPS, T-NET-04, 05 |
| Stop conditions | a restore drill or reconciliation fails or cannot be verified; a high or critical finding requires an architecture change; the measurements show that the chosen hosting cannot run node and application for the alpha size the owner wants (escalate: placement or alpha size) |


**Assigned at the M1.5 review:** explicit chain-status freshness, reachability and progress semantics for
`getChainStatus` (M1.5 infers them from the watcher cursor). **Before any production deployment:** drop the obsolete
plaintext `deposit_code.code` column after verifying that every existing row is sealed (`yapbet-admin
seal-deposit-codes` reports zero remaining).
### M1.12 Closed-alpha readiness on YapChain testnet — P1, **Blocked**

| Aspect | Content |
|---|---|
| Scope | everything needed to start the alpha with real people on testnet YAP: the lightweight pre-alpha legal review of the [legal readiness policy](../product/legal-readiness.md) completed (resolving L1–L17 is not a prerequisite for the small closed alpha among personally known adults) (privacy notice, terms incl. custody statement for YAP held in YapBet, age, processors, region, abuse policy); copy review (RU native, REQ-B7, plain custody and "testnet YAP has no market value" statements); onboarding package (grants-only start; wallet instructions for the chosen wallet); faucet path for members who want YAP in their own wallets (if available); grant budget funded; testnet reset policy agreed (OPS-D11); operator runbook rehearsal (freeze, restore + reconcile, correction, moderation case, cold top-up, key rotation); alpha measurement plan; retirement of the prototype (FE-1) |
| Deliverables | go/no-go checklist with evidence links; published notices; operator handbook; M1.12 report |
| Dependencies (blocking) | M1.11; the testnet of M1.4 operating under an agreed reset policy; the integration contract (M2.8.5) or the owner's renewed acceptance of the pinned internal interface (RM-2); wallet decision D49 (YapWallet minimal or CLI-only for technical members); legal L1–L3, L5, L6 |
| Non-goals | the alpha run itself (M1.13); new features; public sign-up |
| Acceptance criteria | the owner signs the go/no-go: T-NET-01…06 pass on the release commit on the real network; all MVP-blocking threats mitigated; all `REQ` ids traced to passing tests; backups, restore and chain reconciliation verified within the last 7 days; legal items closed or accepted; the first community organiser briefed |
| Required tests | full CI and nightly green; T-NET-01…06; a final restore + reconcile drill; a dry run of flows A–I and the wallet flows by the owner on production with test accounts (deleted afterwards; their YAP returned to the grant budget by ordinary withdrawals) |
| Stop conditions | an unresolved legal blocker; a failed restore or reconciliation drill; an open privacy finding; the network is not operated under an agreed reset policy; the owner's dry run reveals a flow that does not work as specified |

### M1.13 Closed alpha run — P1

Unchanged content from the main [roadmap §3](../plans/roadmap.md#3-lightweight-closed-alpha-validation-plan) (6–8
weeks, counts and timings only), with YAP-specific observations added: deposits and withdrawals per member, grant
use, time from deposit to credit and from approval to final (observed), incidents and freezes.

## 6. P2 (after the alpha, or earlier only by owner decision)

| Item | Depends on |
|---|---|
| Gateway on the YapChain SDK (C++ local service) replacing the CLI bridge | SDK M2.8.5 accepted; the database contract unchanged |
| Payment-request deposits (address + amount + memo in one string or QR) | YapWallet M2.10 / SDK (proposal X4) |
| YapScan deep links and address pages for members and staff | YapScan M2.9 (P1-optional in M1.10 if it exists earlier) |
| Faucet service integration for members' own wallets | YapLab M2.11 |
| Auto-sweep of winnings to the member's wallet (model C2) | alpha core stable; owner decision |
| Critical market checkpoints (K1–K4) | owner decision; costs and stall behaviour evaluated |
| Re-evaluation of wallet-native markets (Model B) | an audited browser or mobile signer and an escrow primitive or contracts on YapChain |
| Off-chain proof of address ownership by message signing | a YapChain message-signing scheme (does not exist) |
| Parallelize the backend CI job (future engineering task, not blocking): on CI run 47352622962 the backend job used 59 of its 75 minutes. Options: per-worker PostgreSQL clusters with pytest-xdist, or sharding the job | alpha CI stable; owner priority |

## 7. Owner decisions by milestone

| Before | Decisions |
|---|---|
| M1.1 | RM-3: how YapBet CI reads the YapChain repository (access token, mirror, or published images — the last is a YapChain-side decision) |
| M1.2 | provisional withdrawal limits (SEC-W6) and hot cap (OPS-D9) for tests |
| M1.3 | D5 (email-only is enough for the slice); D14 age default; D35 grant defaults (provisional) |
| M1.4 | **RM-1**: which network counts as "a real YapChain testnet" for P0 (YapChain M5, or an interim network with ≥ 4 validators, published chain id and genesis, wallet RPC endpoint and reset policy); **RM-2**: accept the pinned internal execution queries for P0 if the M2.8.5 contract is not ready; faucet path (manual transfer by the faucet key holder) |
| M1.5 | D5 login methods; D35 caps; withdrawal limits; D14 (legal) |
| M1.6 | D7, D8, D47 zero-stake forecasts, privacy guard changes |
| M1.8 | D22, D7 dispute procedure |
| M1.9 | D15 seasons; D9 retention; reputation R-1…R-8 (incl. R-7 stake-free forecasts on the board) |
| M1.11 | OPS-D1…D12 (hosting, email, off-site storage, alert channel, staging, node placement, second node, limits, testnet reset policy, cold signing) |
| M1.12 | all legal items; abuse policy; D49 wallet for the alpha; RM-2 renewed or replaced by the M2.8.5 contract; alpha size and limits from M1.11 measurements |
