# YapBet: STANDALONE and YAPCHAIN_BACKED deployment modes (architecture research)

Status: research and planning only. No production code, test, schema or other document is changed by this
document. Baseline: branch `research/standalone-arch` from `5f9de1a` (M1.8 complete locally). Date: 2026-12-04.

Owner direction (2026-12-04): YapBet supports two permanent deployment modes.

- **STANDALONE**: a persistent internal game currency on the existing PostgreSQL ledger and settlement engine; all
  applicable gameplay; no external deposits or withdrawals; no blockchain infrastructure, signing keys or gateway
  process; no fabricated blocks, transaction ids or blockchain proofs; an independent economy per deployment; an
  explicit bounded internal issuance and grant budget.
- **YAPCHAIN_BACKED**: the existing real-chain architecture, unweakened.
- Shared product logic, accounting, settlement and ordinary user-facing interfaces. Smallest viable change. No generic
  blockchain plugin framework, no multiple currencies, no federation, no cross-instance transfers. A configuration
  flag alone must never convert internal currency into chain-backed currency.

## 0. How to read this document

Every statement carries one of three labels.

- **[V] Verified fact**: read in the code, schema or spec at this commit; the citation is `path:line`. Paths are
  relative to the repository root. `ddl 0003` means `backend/migrations/sql/0003_reserve_ledger_schema.up.sql`
  (the revision generated from `docs/spec/schema/ddl.sql`).
- **[A] Assumption**: not verified in code; stated so the owner can confirm or reject it.
- **[R] Recommendation**: a design choice proposed here.

Short names: `inv` = `backend/src/yapbet/ledger/invariants.py`; `flags` = `backend/src/yapbet/freeze/flags.py`;
`cfg` = `backend/src/yapbet/config.py`; `worker` = `backend/src/yapbet/worker/main.py`.

---

## 1. Verified-facts inventory

### 1.1 Summary of findings (what is mandatory, what is incidental)

| # | Finding | Kind |
|---|---|---|
| F1 | The chain gateway is a separate package and process that never imports the application and that the application never imports. The backend API and worker start without any chain process or chain key. | [V] incidental coupling is small |
| F2 | The only structural chain dependencies of the **ledger** are: the `CHAIN_RESERVE` and `NETWORK_FEES` accounts, the posting kinds that name a `chain_tx`, and the invariants ACC-2, ACC-4, ACC-15..18, ACC-23, ACC-24, ACC-26. | [V] mandatory in BACKED, absent-able in STANDALONE |
| F3 | **No** account can go negative except `CHAIN_RESERVE`. Double entry (ACC-1) therefore has no source for newly created internal currency without a new contra account. A standalone issuance account needs a schema change (account kind, two CHECKs, `posting_check` branch). | [V] hard blocker |
| F4 | The welcome grant is chain-independent in logic, but its **receipt** calls `chain_id()`, which raises `InternalError` when no `chain_network` row exists. `chain_id` is a required field of the signed `yapbet.grant-receipt/1` record. A grant cannot be credited in a deployment without a chain row. | [V] hard blocker |
| F5 | `freeze.lift_blockers` requires a passing `RESERVE` run for every freeze lift. Without a gateway there is never a `RESERVE` run, so an invariant freeze could never be lifted. | [V] hard blocker |
| F6 | `getDepositInstructions`, `getChainStatus`, withdrawal quote and the other wallet reads read `chain_network` / `reserve_address` and raise `TransientError` / `InvalidState` ("not configured") when absent. They degrade into 503/409 rather than a clean "not available" answer. | [V] incidental, must be gated |
| F7 | `require_app_secrets` demands `YAPBET_DEPOSIT_CODE_KEY_FILE` in production. A standalone deployment would otherwise be forced to provision a chain-only secret. | [V] incidental |
| F8 | The worker runs `chain_ingest` and `withdrawals` unconditionally every `chain_poll_seconds`. With no chain rows they are no-ops, but they are chain-related scheduled work and must be selected by mode. | [V] incidental |
| F9 | Community log, receipts for markets and challenges, signed heads, inclusion proofs and the audit chain use the **application** Ed25519 key and no chain data. They remain fully meaningful in STANDALONE. | [V] reusable as is |
| F10 | Anchoring of community-log heads to the chain is **not implemented** at this commit: `log_anchor` exists in the schema, no application or gateway code writes it. | [V] nothing to disable yet; spec endpoints must be gated when built |
| F11 | The gateway "fake chain" C1, the fake signer, the test factories that insert `chain_*` rows as owner, `e2e_driver` and the withdrawal test driver are test-only. None is production-reusable. | [V] see section 1.12 |
| F12 | There is no Compose file in the repository; topology is specified in `docs/spec/deployment-and-operations.md`. | [V] ops change is a spec change plus a later Compose profile |

### 1.2 Startup and configuration

| Process | What it does at start | Chain dependency | Cite |
|---|---|---|---|
| `yapbet-api` | `start("api","app",app_secrets=True)` then `create_app` | none: no chain call, no gateway call | `backend/src/yapbet/cli/api.py:18-19`; `cli/common.py:26-38` |
| `/readyz` | database role, `alembic_version == EXPECTED_HEAD ("0011")`, production clock, secret files; chain state is explicitly **not** a condition | none | `api/readiness.py:3-14`, `:32-73`; `db/schema_version.py:EXPECTED_HEAD` |
| `yapbet-worker` | `require_app_secrets`, loads the application log-signing key, deposit-code sealer, receipt issuer | `FundingConfig`, `sealer` and chain steps are constructed unconditionally | `worker/main.py:127-134`, `:345-366` |
| `yapbet-migrate` | bootstrap roles and run revisions; creates the `yapbet_gateway` group role and its login | role provisioned regardless of mode | `db/bootstrap.py:30-38` |
| `yapbet-admin` | `bootstrap-ledger` creates **seven** singleton accounts including `CHAIN_RESERVE` and `NETWORK_FEES`; `register-network` / `register-reserve` are the only writers of `chain_network` / `reserve_address` (owner role; `ensure_singleton_accounts` has no mode parameter and creates every `SINGLETON_ACCOUNT_KINDS` kind: shared code, test fallout) | chain setup is opt-in steps, not automatic | `cli/admin.py:109-134`, `:152-157`; `ledger/posting.py:152-154`; `ledger/contracts.py:29-39` |
| `yapbet-gateway` | `check` (own node vs pin), `serve` (watcher, second node, service, reconciliation), restore tools; signing is "dev/test wallet only" at this commit | entirely chain | `gateway/src/yapbet_gateway/cli.py:1-30`; `gateway/src/yapbet_gateway/config.py:37-39`, `:147-162` |

Environment variables (`cfg` docstring `:7-61`):

| Variable | Needed in STANDALONE? | Cite |
|---|---|---|
| `YAPBET_ENVIRONMENT`, `LOG_LEVEL`, database URLs and password files, `API_*`, `WORKER_*`, `JOB_*`, `OUTBOX_*`, `RETENTION_*`, `APP_ORIGIN`, `OPERATOR_ID`, `SESSION_KEY_FILE`, `MEMBER_ID_KEY_FILE`, `LOG_SIGNING_KEY_FILE`, `MIN_AGE*`, `TERMS_VERSION`, `TRUSTED_PROXIES`, `RATE_LIMITS`, `SIGNED_HEADS_INTERVAL_SECONDS`, `INVARIANT_INTERVAL_SECONDS` | yes (product, auth and evidence) | `cfg:9-61`, `:474-493` |
| `YAPBET_DEPOSIT_CODE_KEY_FILE` | **no**; production currently refuses to start without it | `cfg:48-50`, `:486` |
| `YAPBET_CHAIN_POLL_SECONDS`, `YAPBET_WITHDRAWAL_AUTO_APPROVE`, `YAPBET_WITHDRAWAL_REVIEW_YAP`, `YAPBET_FUNDING_ADDRESSES`, `YAPBET_GRANT_FUNDING_MEMO`, `YAPBET_FEE_FLOAT_FUNDING_MEMO`, `YAPBET_EQUITY_FUNDING_MEMO` | **no** | `cfg:32-38`, `:134-141`, `:416-427` |
| `YAPBET_GATEWAY_DATABASE_*`, `YAPBET_GATEWAY_DEV_SIGNING`, gateway config file (network identity, keystore, journal) | **no** (gateway only) | `gateway/src/yapbet_gateway/cli.py:25-26`, `config.py:37` |

Observation [V]: `LOG_SIGNING_KEY_FILE` is documented as "not a YapChain key" and the log-signing module states that
YapChain keys are held by the gateway process alone (`cfg:45-47`; `evidence/log_signing.py:1-14`). The app keys
(`SESSION_KEY_FILE`, `MEMBER_ID_KEY_FILE`, `LOG_SIGNING_KEY_FILE`) are therefore all kept in STANDALONE.

### 1.3 Ledger accounts and reserve assumptions

| Item | Fact | Cite |
|---|---|---|
| Account kinds | 11 kinds incl. `CHAIN_RESERVE`, `NETWORK_FEES`; domain and enum must match | `ddl 0003:56-57`; `ledger/contracts.py:14-25` |
| Sign rule | `CHECK (kind = 'CHAIN_RESERVE' OR balance >= 0)` and `CHECK (kind <> 'CHAIN_RESERVE' OR balance <= 0)`; one row per singleton kind via a partial unique index | `ddl 0003:1411-1412`, `:1423-1424` |
| Only chain kinds credit the reserve | posting shapes: `GRANT_BUDGET_FUNDING = chain_reserve -> grant_budget`, `OPERATOR_FUNDING`, `DEPOSIT_*`, `WITHDRAWAL_FINAL` all name `cr_neg`/`cr_pos` | `ddl 0003:1607-1632` |
| Unknown posting kind | `shape_ok ... ELSE false` rejects any kind not listed | `ddl 0003:1632` |
| Chain boundary kinds need `yap_tx_id` | CHECK constraints; `CHAIN_TX_KINDS` | `ddl 0003:1505-1508`; `ledger/contracts.py:87-98` |
| `actor_user_id`/`reason` CHECK enumerates exact kinds | a new operator-decided kind needs this CHECK changed | `ddl 0003:1512` |
| Reserve identity | `mirror = -(chain_reserve + network_fees)` equals liabilities plus operator funds; `ledger_totals`, `mirror_at` (Q20), `expected_nonces` (Q21) | `ledger/accounts.py:77-166` |
| Reserve postings are only funded by an executed chain tx | `post_deposit_funding` reads the amount from `chain_tx` and debits `CHAIN_RESERVE` | `ledger/boundary.py:30-59` |
| Operator-to-operator moves | `OPERATOR_TRANSFER` already moves between equity, grant budget and fees | `ledger/operator.py:28-57` |
| "No unbacked creation" | the spec lists it as a ledger guarantee: no issuance account, `chain_reserve` debited only by arrival kinds backed by an executed inbound `chain_tx` (ACC-2) | `docs/spec/accounting-invariants.md:953` |
| Historical note | an earlier design (points) had a per-community `ISSUANCE` account; it was removed by the YapChain-first decision | `docs/spec/accounting-invariants.md:52`; `docs/architecture/domain-model.md:209` |

### 1.4 Invariant checks (`invariant_check`, `inv`)

The job runs ACC-1..26 plus ACC-10 (settlement determinism), the audit chain (`AUDIT`) and every community log
(`LOG`) on one `REPEATABLE READ` snapshot (`inv:1-17`, `:511-525`, `:550-606`).

| Check | Chain dependent? | Behaviour with an empty chain schema | Cite |
|---|---|---|---|
| ACC-1 (sum of balances is 0) | no | holds; needs a source for issuance (F3) | `inv:71` |
| ACC-2 (reserve debits only by arrival kinds backed by a chain tx) | yes | vacuous | `inv:72-83` |
| ACC-3, 5, 6, 7, 8, 9, 11, 12, 13, 14, 19, 22 | no | unchanged | `inv:84-195`, `:251-266` |
| ACC-4 (non-reserve balance >= 0; reserve <= 0) | account-kind specific | **would flag a negative issuance account** | `inv:89-94` |
| ACC-15 (chain tx posted; reserve entries have a `yap_tx_id`) | yes; reads `chain_network.cursor_height` | vacuous (NULL scalar) | `inv:196-206` |
| ACC-16 deposits, ACC-17 withdrawals, ACC-18 intents, ACC-23 obligations, ACC-24 reserve transfers, ACC-26 fee waiver | yes | vacuous; ACC-26 reads `chain_network.min_fee` | `inv:207-250`, `:268-322` |
| ACC-25 grant caps and `budget >= 0` | no | unchanged | `inv:298-308` |
| ACC-10, AUDIT, LOG | no | unchanged | `inv:352-508` |
| Q20, Q21 | yes | not checks; gateway inputs | `ledger/accounts.py:141-153` |

On failure: a failed `invariant_check_run`, `settlement_frozen` + `withdrawals_frozen` (cause `INVARIANT`), an audit
event and a critical log (`inv:537-542`, `:575-604`). The run is scheduled hourly and at worker start
(`worker/main.py:318-320`).

### 1.5 Freezes

| Fact | Cite |
|---|---|
| Three flags: `settlement_frozen`, `withdrawals_frozen`, `exposure_frozen`; causes `INVARIANT`, `RESERVE_SHORTFALL`, `RECONCILE_STALLED`, `MANUAL` | `flags:58-68` |
| Who raises: the invariant job (settlement + withdrawals, `INVARIANT`); the gateway reconciliation (all three, `RESERVE_SHORTFALL` / `RECONCILE_STALLED`); an operator (`MANUAL`) | `flags:4-11`; `gateway/src/yapbet_gateway/reconcile/job.py:1-25` |
| The application refuses to raise reserve causes | `flags:210-211` |
| `exposure_frozen` blocks `STAKE`, `CHALLENGE_LOCK`, `CHALLENGE_ACCEPT`, `GRANT`, `UNCLAIMED_*`; DB backstop in `posting_check` | `flags:118-123`; `ddl 0003:1752-1756`; `ledger/contracts.py:100-102` |
| Lift is an operator action after a passing run; **`lift_blockers` always requires a `RESERVE` PASS after the freeze** | `flags:253-266` |
| `RESERVE` runs are written only by the gateway role; the `system_flag_guard` trigger lets the gateway lift only `RECONCILE_STALLED` | `ddl 0003:2140-2160`, `:2162-2180` |
| User-facing refusal wording is reserve-specific: `ExposureFrozen` code `RESERVE_FROZEN`, message "new exposure is frozen while the reserve is unresolved" | `errors.py:126-127`; `flags:173-174` |

### 1.6 Grant funding and issuance

| Fact | Cite |
|---|---|
| Welcome grant posting: `grant_budget -> member`, once per user; defaults 100 YAP, 20 per UTC day, 20 per inviter | `ledger/grants.py:40-43`, `:184-191` |
| Order of refusals: `PAUSED`, `INVITER_CAP`, `DAILY_CAP`, `BUDGET_EXHAUSTED` (never an overdraft); temporary refusals stay claimable (D56, D57) | `ledger/grants.py:106-127`, `:130-169` |
| The DB re-enforces caps, one-per-user and `grant <=> posting` under the budget account lock | `ddl 0003:1008-1038` |
| `exposure_frozen` refuses grants | `ledger/grants.py:134` |
| The budget is funded only by `GRANT_BUDGET_FUNDING` from an executed inbound chain tx whose sender is a configured funding address and memo (the testnet faucet) | `ledger/boundary.py:30-59`; `cfg:35-38`, `:419-427` |
| Decision D35: 100 YAP once per invited user from a 10 000 YAP faucet-funded budget, caps, **no automatic replenishment**; D56/D57 retry rules | `docs/product/decision-register.md:423`, `:434-435` |
| The grant **receipt** is issued in the crediting transaction and needs `chain_network.chain_id` | `communities/service.py:798-810`; `evidence/account_receipts.py:100-105`, `:140-149` |
| `chain_id` is a required field of the signed grant, deposit and withdrawal receipt schemas | `libs/canonical/src/yapbet_canonical/records.py:393-430` (grant receipt at `:408`; `:393` is the deposit receipt); `docs/spec/canonical-formats.md:59`, `:601` |
| Staff grant-budget view reads `GRANT_BUDGET_FUNDING` totals | `transfers/staff_actions.py:96-131` |

### 1.7 Worker jobs and scheduling

| Job | Chain related? | Cite |
|---|---|---|
| `invariant_check` (hourly, advisory lock) | no (its content is partly chain; section 1.4) | `worker/main.py:263-276`, `:318-320` |
| `chain_ingest` (inbound `chain_tx` to deposits, returns finalisation) | **yes** | `worker/main.py:229-234`, `:321-324` |
| `withdrawals` (approve, SENT, FINAL, cancellations, reserve-transfer fees, anomaly flags) | **yes** | `worker/main.py:236-242`, `:323` |
| `signed_heads` (daily, application key) | no | `worker/main.py:210-227`, `:325-327` |
| `advance_due` (markets, challenges, consent, review, hidden aggregates, reminders) | no | `worker/main.py:244-261` |
| `account_lifecycle`, due `jobs`, `outbox`, `retention` | no | `worker/main.py:156-208`, `:328-338` |

The retention parts contain nothing chain related (`worker/main.py:167-174`).

### 1.8 Gateway dependencies

[V] The gateway reads obligations and writes `chain_tx`, intents, attempts, the watcher cursor, nonce allocation,
`RESERVE` runs and freeze raises (`gateway/src/yapbet_gateway/db.py:1-12`). It holds the hot and anchor keys; the
backend never reads them (`evidence/log_signing.py:5-6`). Production signing is not implemented at this commit:
`SIGNING_MODES = ("disabled", "dev-test-wallet")` and real keys are refused (`gateway/src/yapbet_gateway/config.py:37-39`,
`:147-162`). The gateway has a single-instance lock and a ready file (`docs/spec/deployment-and-operations.md:133`, `:160-163`).
The application reads from the gateway's tables only through SQL (`identity/yap.py:179-214`).

### 1.9 Receipts, commitments and verification

| Artefact | Key | Chain data in the record? | Meaningful in STANDALONE? | Cite |
|---|---|---|---|---|
| Community log entries, signed heads, `yapbet.receipt/1` (market and challenge), inclusion proofs, `yapbet.export/1`, key set | app log-signing key | no (`chain_id` appears only in the schemas listed below) | **yes**, unchanged | `libs/canonical/.../records.py:380-393`; `api/routes/verification.py:43-210` |
| Account receipts: deposit, grant, withdrawal | app log-signing key | **yes** (`chain_id`; deposit and final withdrawal also `tx_id`, `height`, addresses) | grant receipt: needs a change (F4); deposit and withdrawal: never issued | `evidence/account_receipts.py:36-44`; `records.py:393-430` |
| Anchor, anchor proof, address publication, reserve report | anchor key (gateway) / app | yes | **not applicable** | `records.py:432-480` |
| Audit chain and community log verification inside `invariant_check` | none (hash chain) / app key | no | yes | `inv:397-508` |
| Anchoring job | n/a | yes | not implemented at this commit (F10) | no writer of `log_anchor` in `backend/src`, `gateway/src`; table at `ddl 0003:1039` |

The signed key set (`GET /verification/keys`) contains `operator_id` and the registered log-signing keys and is chain-free
(`api/routes/verification.py:138-151`).

### 1.10 API capabilities and response contracts

| Operation | Behaviour without a chain at this commit | Cite |
|---|---|---|
| `GET /users/me/wallet` (balance) | works; `pending_deposits` sums `deposit` rows (0); `chain_delayed` is **true** when there is no `chain_network` row; the field is `required` in the OpenAPI | `identity/yap.py:59-81`; `api/routes/yap.py:195-210`; `docs/spec/openapi/yapbet-api.yaml:17704` |
| `GET /users/me/wallet/history` | works; `yap_tx_id` null | `identity/yap.py:84-133` |
| `GET .../deposit-instructions`, `POST .../deposit-code/rotation` | `TransientError` 503 "chain network or hot reserve address is not configured" | `identity/yap.py:136-176` |
| `GET /chain/status` | `TransientError` 503 | `identity/yap.py:179-214`; `api/routes/yap.py:506-517` |
| Addresses, withdrawal quote and requests, cancellation, staff withdrawal review | read `chain_network` / `reserve_address`; unusable | `identity/yap.py`; `transfers/withdrawals/views.py:115-122`; `api/routes/yap.py:277-500`; `api/routes/staff.py:127-171` |
| `POST /users/me/wallet/welcome-grant/claim` | works only if the grant receipt can be issued (F4) | `api/routes/yap.py:256-274` |
| Staff reconciliation | returns `last_run: null` without a `RESERVE` run | `api/routes/staff.py:217-290` |
| Staff grant budget, freeze, unfreeze, suspense deposits | grant-budget view works; suspense-deposit endpoints are chain only | `api/routes/staff.py:298-420` |
| Spec-only (no code at this commit): `/reserve/reports*`, `/public/reserve/*`, `/users/me/wallet/balance-statement`, `/verification/addresses` | not mounted; only the OpenAPI contract exists | `docs/spec/openapi/yapbet-api.yaml:11411-11633`, `:12549`; `grep` finds them only in `backend/tests/privacy/leak.py` |
| Mode discovery | none: no capabilities or config endpoint; only `/healthz`, `/readyz` (not in the schema) | `api/app.py:231-237` |
| Error taxonomy | `NOT_FOUND` (404) exists; no "not available in this deployment" code | `errors.py:56-60` |

Account deletion (`/users/me/deletion`) is specified but has no route at this commit; `deletion_request.remainder_handling`
defaults to `WITHDRAW` (`ddl 0003:2264`) and `FORFEIT` is already implemented in the ledger (`ledger/unclaimed.py:1-30`).

### 1.11 Deployment and operational dependencies

| Item | Fact | Cite |
|---|---|---|
| Compose, images | the spec names `api`, `worker`, `migrate`, `db`, `gateway` (own uid, keys mounted read-only into it only), `yapd`, `cometbft`, monitoring; no Compose file in the repository | `docs/spec/deployment-and-operations.md:31-87`, `:124-136`, `:186-188` |
| Pinned chain | `ops/yapchain.lock` pins a YapChain commit and image digests (gateway/CI only) | `ops/yapchain.lock:1-20` |
| Secrets | DB password files, `k_session`, `k_member`, log-signing key, `k_deposit` (chain only); gateway keystores and passphrases (chain only); cold key offline | `cfg:474-493`; `docs/spec/deployment-and-operations.md:186-188` |
| Roles | `yapbet_gateway` role and login created for every deployment | `db/bootstrap.py:30-38` |
| Backup and restore | PostgreSQL based; the three-step restore reimports gateway journals (chain only) | `docs/spec/deployment-and-operations.md:293-336`, `:466-487`; `gateway/.../cli.py:15-24` |

### 1.12 Existing fake and test adapters: reusable or test-only (strict)

| Component | Verdict | Why | Cite |
|---|---|---|---|
| `FakeChain` (C1) | **test-only** | deterministic in-process chain whose blocks are produced "only when the test says so"; it fabricates blocks, tx ids and hashes; used by no non-test gateway code path | `gateway/src/yapbet_gateway/fake_chain.py:1-17`, `:36-45`; `grep` shows no import outside `testing/` and tests |
| `fake_signer` | **test-only** | "NON-cryptographic signature", accepted only by the fake chain | `gateway/src/yapbet_gateway/testing/fake_signer.py:1-8` |
| Localnet adapter and `yapchain_localnet.py` | test and development tooling for the **real** chain; irrelevant to STANDALONE | `gateway/src/yapbet_gateway/localnet.py`; `gateway/localnet/yapchain_localnet.py` |
| Backend test factories inserting `chain_network`, `reserve_address`, `chain_tx` as owner | **test-only**: "tests stand in for the gateway with the owner, which bypasses" the guards | `backend/tests/support/factories.py:6`, `:89-103` |
| `yapbet.cli.e2e_driver` | **test-only**: refuses outside `YAPBET_ENVIRONMENT=test`; not a console script | `backend/src/yapbet/cli/e2e_driver.py:1-12`, `:191`; `backend/pyproject.toml:21-25` |
| `transfers/withdrawals/testing.py` | **test-only** (same guard) | `transfers/withdrawals/testing.py:130` |
| `api/testing.py`, `worker/testing.py`, `platform/testing.py` | test-only | `api/app.py:250-253`; `worker/main.py:91-97` |
| `yb_now()` test clock | test-only; readiness refuses it in production | `db/clock.py:1-5`; `api/readiness.py:49-51` |

**Conclusion [V]:** nothing in the existing fake chain stack may be reused for STANDALONE. A standalone deployment
issues credits by an explicit, labelled internal ledger posting, not by a simulated chain. No part of the gateway
package, fake chain or test factories should be shipped in the standalone image.

### 1.13 Additional chain touchpoints (reviewer additions, verified)

| Touchpoint | Fact | Classification | Cite |
|---|---|---|---|
| Reserve loss | `record_reserve_loss` reads `chain_tx`, posts to `CHAIN_RESERVE`/`NETWORK_FEES` | BACKED only; refuse in STANDALONE | `ledger/operator.py:78-121` |
| Pending-deposit read | `deposit` join `deposit_code` join `chain_tx` sum | incidental; 0 with empty tables | `resolution/common.py:209` |
| Reserve-transfer obligations | `reserve_address` lookup | BACKED only | `transfers/obligations.py:199` |
| Withdrawal receipt data | reads the reserve address | BACKED only | `transfers/receipts.py:88` |
| Staff HOT address and cap | `reserve_address` read in reconciliation | BACKED only; gate | `api/routes/staff.py:258` |
| Corrections | draw on `OPERATOR_EQUITY`; error text "fund it on chain first (OPERATOR_FUNDING)" | shared; text mode-aware; equity funded by `OPERATOR_TRANSFER` | `ledger/corrections.py:69` |
| Posting key naming | `deposit_arrival` for funding kinds | BACKED only | `ledger/naming.py:22` |
| Freeze operation | `DEPOSIT_INGEST` never blocks | harmless | `freeze/flags.py:100` |
| Gateway grants | 11 `GRANT ... yapbet_gateway` statements in 0003: the **group role must exist in every deployment**; only the login can be skipped | shared schema | `ddl 0003` (grep); `db/bootstrap.py:30-46` |
| Bootstrap ordering | `yapbet-migrate bootstrap` runs before any mode row exists: needs a bootstrap-time `--mode` input | design in 2.2 | `db/bootstrap.py:66-84` |
| Test fixtures | 8 backend test files insert chain rows as owner | fallout of a fail-closed seal | `backend/tests/support/factories.py:6`, `:89-103` and seven more |

**Spec conflict, stated openly.** `docs/spec/accounting-invariants.md:953` lists "no issuance account" as the guarantee
against unbacked creation, and `docs/architecture/domain-model.md:209` (also `accounting-invariants.md:52`) records that the
`ISSUANCE` account was removed because "the operator can print points". STANDALONE deliberately **reintroduces an issuance
account**. Those statements must be qualified by mode (BACKED unchanged; STANDALONE: bounded issuance within a recorded
cap, and the operator can create currency within it and says so).

## 2. Architecture proposal (revision 2, after independent review)

Reviewer points were each checked against the code; all were confirmed unless stated otherwise in the text.
Revision summary: simplified (cap in the immutable INIT row, issuance target `GRANT_BUDGET` only, minimal mode seal,
no grant receipts in v0.1); hardened (fail-closed seal, zero-ledger `init-mode`, differential test of `posting_check`);
migration closing posting designed now.

### 2.1 Principle [R]

Two modes, one schema, one engine. The mode is a **fact stored in the database**, written once by the owner role at
initialisation, immutable thereafter (against app roles), and **asserted, never selected, by configuration**. Code asks
one function, `deployment.mode()`. Database guards are defence in depth against bugs and app-role compromise.

**Threat model of the seal [R].** The seal protects against application roles (`yapbet_app`, `yapbet_maintenance`,
`yapbet_gateway`) and application bugs. It does **not** protect against `yapbet_owner` or a superuser: either can
disable or drop triggers, edit the mode row or the cap, or rewrite the ledger. This is the same trust level as the
existing ledger guarantees (the owner already bypasses every guard; `tests/support/factories.py:6`). Over-issuance by
the owner is therefore not preventable, only **externally detectable** (2.3, "external visibility").

### 2.2 The mode switch

**Table [R]** (new, revision 0012), written only by the owner role through `yapbet-admin init-mode`:

```
deployment_mode_event
  seq               smallint PRIMARY KEY CHECK (seq = 1)       -- 0012 allows exactly one INIT row
  kind              text NOT NULL CHECK (kind = 'INIT')        -- a later revision relaxes this for the one-way migration
  mode              text NOT NULL CHECK (mode IN ('STANDALONE','YAPCHAIN_BACKED'))
  operator_id       text NOT NULL
  economy_id        uuid NOT NULL
  issuance_cap      yip                                        -- STANDALONE: lifetime cap, NOT NULL; BACKED: NULL (CHECK)
  provenance        text NOT NULL                              -- 'ADMIN_INIT' | 'REVISION_0012_BACKFILL'
  provenance_detail jsonb NOT NULL                             -- tool version, image id, ledger facts at init (all zero for ADMIN_INIT)
  created_at        timestamptz NOT NULL DEFAULT clock_timestamp()
```

- **Immutability:** an append-only trigger of the existing `*_append_only` kind (`ddl 0003:2306-2328`; the column-level
  pattern is `forbid_column_change`, `ddl 0003:72`; there is no `forbid_update_delete` trigger, my first draft was
  wrong) plus no write grant to any role except `yapbet_owner`. Read grants: `yapbet_app`, `yapbet_maintenance`,
  `yapbet_readonly` and **`yapbet_gateway`** (the gateway needs the mode to refuse to start; the schema grants it
  per table, `ddl 0003` GRANT statements, so an explicit `GRANT SELECT` is added; test that the gateway role can read it).
- **`init-mode` requires a zero ledger:** both `STANDALONE` and `YAPCHAIN_BACKED` init refuse unless there are no
  postings, no entries, all `ledger_account` balances are 0, and no chain rows (`chain_network`, `reserve_address`,
  `chain_tx`, `deposit`, `withdrawal`, `chain_obligation`). A non-empty database can therefore never be stamped. The
  facts checked are stored in `provenance_detail`. Exception: the 0012 backfill (below).
- **0012 backfill:** on an existing database with a `chain_network` row or any `CHAIN_RESERVE` entry, 0012 inserts
  `YAPCHAIN_BACKED`, `provenance = 'REVISION_0012_BACKFILL'`. On an empty database it inserts nothing.
- **No mode row, no postings [R]:** every guard fails **closed**: without a row all postings are refused, never "treated as
  BACKED". `/readyz` reports `mode: missing` and the application refuses to start (`cli/common.start`).
- **0012 down** refuses to run when a mode row exists (no downgrade below 0012 with data). The down script exists only
  for an empty-database development rollback.
- **Env assertion:** `YAPBET_DEPLOYMENT_MODE` required in production for api, worker, admin; mismatch with the row or a
  missing row stops the process (`cli/common.py:26-38`, `api/readiness.py:32-73`).
- **Bootstrap ordering:** `yapbet-migrate bootstrap` and `yapbet-admin bootstrap-ledger` run before any mode row exists.
  Bootstrap takes an explicit `--mode` input (used only to decide whether to create the `yapbet_gateway_login`; the
  `yapbet_gateway` **group** role must exist in both modes because 0003 grants to it, section 1.13). `init-mode` then
  creates the singletons for the mode in the same owner transaction as the mode row, so singletons never exist before
  the mode. `ensure_singleton_accounts` (`posting.py:152-154`) is changed to take the kind set explicitly: shared code,
  hence test fallout (accounted for in section 3).

**Mode seal, minimal [R], evaluated per review.** The first draft attached `assert_mode` to 11 chain tables. Evaluated:
the tables are written by the gateway role or by the app role through services that STANDALONE never calls; the money
safety is entirely in the ledger. Adopted: seal **only** (a) `chain_network` and `reserve_address` inserts (owner-only
anyway: `transfers/chain_setup.py:3-5`; cheap and makes "no chain identity in STANDALONE" a DB fact) and (b) `posting_check`
(the single choke point of all ledger writes). Rows in `chain_tx` or `deposit` cannot reach the ledger without a
posting, and a chain-shaped posting is refused by (b); the `SA-1` invariant additionally reports stray chain rows.
This is equally safe for the economy and removes 9 triggers and their test matrix. Residual risk: stray chain rows in a
STANDALONE database are detected (`SA-1`) rather than prevented.

**Hot path [R]:** `posting_check` reads the mode once per transaction: a `SELECT mode FROM deployment_mode_event` into a
transaction-local setting (`set_config('yapbet.mode', ..., true)`), reused by later postings of that transaction; the
cost is one single-row index read per transaction; benchmarked in the test plan (target: < 2 % on the existing posting
throughput test). Fail closed if the row is missing.

### 2.3 Standalone issuance and the bounded budget

**Problem [V]:** every credit needs a debit; no non-reserve account may be negative (F3).

**Design [R].**

- New singleton account kind `ISSUANCE` (contra: `balance <= 0`), created only by `init-mode STANDALONE`.
  `ledger_account` CHECKs are widened (`kind IN ('CHAIN_RESERVE','ISSUANCE') OR balance >= 0`, and the mirror CHECK) in
  place of `ddl 0003:1411-1412`; domain `account_kind` (`ddl 0003:56-57`), singleton index (`:1423-1424`), `AccountKind` and
  `SINGLETON_ACCOUNT_KINDS` (`ledger/contracts.py:14-39`).
- New posting kind `ISSUANCE_FUNDING`: `issuance -> grant_budget` **only** (simplification adopted: no operator-equity
  target). Corrections that need operator equity use the existing `OPERATOR_TRANSFER` from grant budget to equity
  (`ledger/operator.py:28-57`; `ledger/corrections.py:69` message becomes mode-aware). Cost of the simplification: equity
  consumes grant budget, so the two budgets are not separately visible; acceptable for v0.1 (decision O3).
  Shape in `posting_check`: `n = 2 AND iss_neg = 1 AND gb_pos = 1`; requires `actor_user_id` OPERATOR and a reason
  (the `actor_user_id/reason` CHECK at `ddl 0003:1512` and Q13 at `inv:173-184` gain the kind); no `yap_tx_id`, deposit,
  withdrawal or obligation.
- **Cap [R], simplified:** stored in the immutable INIT row (`deployment_mode_event.issuance_cap`). The check in
  `posting_check`: `-balance(ISSUANCE) <= cap`, evaluated under a row lock on the `ISSUANCE` account (the existing
  `ledger_lock_accounts` path via `lock_accounts`, `posting.py:157`; the check in the DB function takes
  `FOR UPDATE` on the account row itself so a service that forgot the lock is still serialised, as `welcome_grant_caps`
  does for the grant budget, `ddl 0003:1008-1038`). **Raising the cap requires a new revision** (a reviewed, versioned
  migration that adds a `CAP_RAISE` event kind), not an app-writable table. This trades operational flexibility for
  immutability; if the owner wants runtime raises, the alternative is an owner-only `CAP_RAISE` event row inserted by
  `yapbet-admin` (still owner role, two-operator confirmation) (decision O1). Not an app-writable table in either case.
- **Budgets, outside to inside:** lifetime issuance cap; grant budget balance (D35/D56/D57 and the existing caps
  unchanged: `ledger/grants.py:106-127`); no automatic replenishment.
- **Who issues:** `ledger/issuance.py::issue_internal_currency`, same conventions as `operator_transfer`
  (`require_operator`, reason 20..2000, amount, idempotency key, audit event `LEDGER_ISSUANCE` in the same transaction
  after the ledger locks: `ledger/operator.py:28-76`). Entry points: `yapbet-admin issue-internal-currency` and
  `POST /staff/wallet/grant-budget/issuance` (OPERATOR, **step-up required**, a **rate limit** entry in
  `platform.limits.CATALOG`, and a **second operator confirmation** for amounts above a threshold [R]; the audit event is
  part of the audit chain verified by `AUDIT` in `invariant_check`, `inv:397-416`). Not blocked by a manual
  `exposure_frozen` (owner remedy) but blocked by `settlement_frozen` caused by `INVARIANT`/`SA-*`: while the ledger is
  failing its own checks nobody may print more [R].
- **Invariants replacing the reserve identity [R].** Corrected after review: my earlier `SA-2` (conservation) was
  **tautological** (it restates ACC-1 and ACC-9 and cannot fail independently) and is dropped.
  - `SA-1` no entry on `CHAIN_RESERVE`/`NETWORK_FEES`; no posting with `yap_tx_id`, `deposit_id`, `withdrawal_id` or
    `obligation_id`; no row in `chain_network`, `reserve_address`, `chain_tx`, `deposit`, `withdrawal`, `chain_obligation`.
  - `SA-2` every entry on `ISSUANCE` belongs to a posting of kind `ISSUANCE_FUNDING` with an operator actor and a reason,
    and every `ISSUANCE_FUNDING` posting has exactly the two entries (`iss -> grant_budget`). (This is the only
    non-tautological issuance-shape check.)
  - `SA-3` `-balance(ISSUANCE) <= cap` from the INIT row.
  - `SA-4` the `ISSUANCE` singleton exists exactly once; `GRANT_BUDGET.balance >= 0` is already ACC-25.
  - ACC-4 gets a STANDALONE variant admitting the contra balance; ACC-2, 15, 16, 17, 18, 23, 24, 26 are not run in
    STANDALONE (subsumed by `SA-1`).
- **What this does and does not prove [R, stated openly]:** over-issuance detection relies on the cap stored **in the same
  database**. The owner or a superuser can change the cap, the postings and the checks; there is no external anchor in
  STANDALONE. Honest wording in the spec and in `capabilities`: "the operator can create currency up to a recorded cap;
  this is not independently verifiable".
- **External visibility [R].** Include `issued_total`, `cap`, and a ledger summary (`total_liabilities`, number of
  postings, last posting id) in the **signed community-log head**-adjacent record published with the daily signed heads
  (`worker/main.py:210-227`, `evidence/heads_job.py`) as a new signed record `yapbet.economy-statement/1`. A silent rewrite
  of issuance history then contradicts statements members and third parties have already stored. Open question
  (O9): canonical-formats change cost (~2-3 pd, included in the estimate as an optional line).
- **BACKED provably unchanged [R].**
  1. `posting_check` is **one PL/pgSQL function replaced as a whole** (`CREATE OR REPLACE`, `ddl 0003:1558-`), so an
     "additive branch" is not a textual guarantee. Required: (a) a golden SHA-256 of the **pre-existing** function body and
     a test that the new body equals the old body plus an exactly specified diff (the mode preamble and the new `WHEN`
     branch); (b) a **differential test** that runs every existing posting kind (all 23 of `PostingKind` less the new
     one) through the old function (kept in the test tree as a frozen copy) and the new function on identical fixtures, in
     a BACKED-seeded database, and compares accept/refuse and the error message; (c) the whole existing ledger, transfers,
     freeze and gateway integration suites unchanged.
  2. `QUERIES` (`inv:70-322`) is not edited; golden hash of every `Check.sql`.
  3. Additive BACKED-only invariant `BK-1`: no `ISSUANCE` account and no entry on one. (An extra check in BACKED; it does
     not alter ACC-1..26.)
  4. 0012 up/down tested on a **populated** BACKED database (balances, deposits, withdrawals, intents): upgrade
     preserves all rows and balances, backfills BACKED, all existing suites pass; down refuses.
  5. Mode-aware `lift_blockers` has an explicit BACKED matrix: (flag x cause x {RESERVE pass, no pass, stale pass} x
     {INVARIANT pass, fail, none}) equals the old function's output for every combination (differential test).
  6. Fail-closed seal means **every BACKED suite needs a mode-seeding fixture**: 8 test files insert chain rows as owner
     (`tests/support/factories.py:6`, `:89-103` and seven more); the fixture inserts the `YAPCHAIN_BACKED` row once per test
     database. Included in the effort.

### 2.4 Disabled operations and API behaviour

Unchanged from revision 1 in substance: gated by a `requires_capability(...)` dependency, **404 `NOT_FOUND` with
`params = {reason: "NOT_AVAILABLE_IN_MODE", mode, capability}`** for deposits, withdrawal addresses/quote/requests,
chain status, staff withdrawal review, suspense deposits, `record_reserve_loss`, reserve-transfer obligations, staff HOT
address view (`staff.py:258`); wire shapes of balance and history kept (`pending_deposits = "0"`, `chain_delayed = false`,
`yap_tx_id` null). `claimWelcomeGrant` works. Spec-only reserve endpoints are never mounted in STANDALONE.
`exposure_frozen` keeps the code `RESERVE_FROZEN` for wire compatibility, which is **confusing** in STANDALONE (there is no
reserve): add `params.reason = "OPERATOR_PAUSE"` (or `LEDGER_CHECK_FAILED` for `SA-*`) and a mode-aware message
(`flags.py:173-174`, `errors.py:126-127`); introducing a new alias code is deferred to the next API version (O10).
OpenAPI: one `NotAvailableInMode` component and an `x-capability` annotation per operation; a test cross-checks the
annotations against runtime gating.

### 2.5 Freeze semantics in STANDALONE

| Flag | Raised by | Notes |
|---|---|---|
| `settlement_frozen`, `withdrawals_frozen` | `invariant_check` failure (cause `INVARIANT`, unchanged); operator (`MANUAL`) | `withdrawals_frozen` is meaningless to users but kept (flag set and `system_flag` CHECK unchanged: `ddl 0003:2127-2128`) |
| `exposure_frozen` | operator (`MANUAL`); any `SA-*` failure raises all three flags with cause `INVARIANT` [R] | standalone analogue of reserve shortfall |
| `RESERVE_SHORTFALL`, `RECONCILE_STALLED` | never | `flags.py:210-211` already refuses them for the app |

**Lift [R].** `lift_blockers` (`flags.py:253-266`) is mode-aware: STANDALONE replaces the `RESERVE`-pass condition
(`:256-258`) by the existing `INVARIANT` condition (`:260-263`). Without it freezes are permanent (F5). The BACKED branch is
the old code, verified by the differential matrix (2.3, item 5).

### 2.6 Worker job selection

| Step | STANDALONE | BACKED |
|---|---|---|
| `invariant_check` (mode-specific set), `signed_heads`, `advance_due`, `account_lifecycle`, due jobs, `outbox`, `retention` | on | on |
| `chain_ingest`, `withdrawals` | not scheduled; `FundingConfig`, sealer, withdrawal receipts not constructed (`worker/main.py:127-134`) | on, unchanged |

### 2.7 Receipts, log, commitments and labelling

Kept and meaningful: community log, signed heads, market/challenge receipts, proofs, exports, key set, audit chain
(F9). Disabled: deposit/withdrawal receipts, anchoring, address publication, reserve reports.

**Grant receipt, simplified [R] (evaluated per review).** Options: (1) **issue no account receipts in STANDALONE v0.1**;
the grant is still in the ledger, history (`reason = WELCOME_GRANT`), audit event and notice. Requires making
`_record_outcome` skip `account_receipts.issue` when the mode is STANDALONE (`communities/service.py:798-810`) and the
OpenAPI `listMyAccountReceipts` to return an empty list: ~0.5 pd, **no canonical-format change**. (2) `grant-receipt/2`
with `economy` and no `chain_id`: 3-5 pd. (3) sentinel `chain_id`: rejected (a chain verifier could accept it).
**Adopted: option 1 for v0.1**, with option 2 scheduled with the migration design (a standalone grant receipt becomes
valuable as provenance evidence only once value can be claimed against it). The `economy-statement` (2.3) covers the
external-visibility need that receipts would otherwise partly serve.

Labelling: `capabilities.economy.backed = false`, `external_value = false`, `verification.anchored = false`
(driven by anchoring state, not mode alone; true statement in BACKED until F10 is built). No block height, tx id,
reserve figure or the word "deposit" in standalone clients.

### 2.8 Capabilities endpoint

`GET /api/v1/capabilities` (`getCapabilities`), public, `Cache-Control: public, max-age=300`, rate-limited per IP.
**Revised for security:** the public document contains **no** `issued_total` or `cap_total`; those are staff-only
(`getStaffEconomy`, OPERATOR, step-up) and, in coarse form, in the signed `economy-statement`.

```json
{"data": {"mode": "STANDALONE", "mode_since": "...",
  "economy": {"id": "uuid", "backed": false, "external_value": false,
              "currency": {"code": "yip", "decimals": 6, "display_name": "...", "symbol": "..."},
              "issuance_bounded": true},
  "capabilities": {"deposits": false, "withdrawals": false, "chain_status": false, "reserve_reports": false,
                   "welcome_grants": true, "account_receipts": false, "community_log": true, "anchoring": false},
  "verification": {"log_signing": true, "anchored": false}},
 "server_time": "..."}
```

Clients use `capabilities.*`, not mode strings. Field names are for the frontend owner to confirm.

### 2.9 Startup checks per mode

| Check | STANDALONE | BACKED |
|---|---|---|
| Env assertion equals DB row; row exists | required | required |
| Chain environment (`FUNDING_ADDRESSES`, `*_FUNDING_MEMO`, `DEPOSIT_CODE_KEY_FILE`, gateway variables) | refuse to start if any is set | `DEPOSIT_CODE_KEY_FILE` required (`config.py:486`) |
| `ISSUANCE` singleton exists; no `CHAIN_RESERVE`/`NETWORK_FEES` | required | `ISSUANCE` must not exist (`BK-1`) |
| `chain_network` / HOT address | must be absent | not checked today (lazy, `identity/yap.py:137-140`); optional informational `/readyz` field |
| `yapbet-gateway check`/`serve` | refuses unless the DB mode is `YAPCHAIN_BACKED` (reads the mode table via an explicit `GRANT SELECT`) | unchanged |
| `yapbet-migrate bootstrap --mode` | skips only the gateway **login**; group role always created | unchanged |
| `yapbet-admin` | `register-network`, `register-reserve`, `seal-deposit-codes`, `restore-obligations` refused | unchanged |

### 2.10 Operations

Backup/restore mechanics unchanged. STANDALONE restore ends with a full `invariant_check` (`full=True`) with `SA-*`; no
gateway journal import. The database is the sole source of truth of the economy, so backup/PITR retention is the economy's
durability guarantee. Standalone Compose profile: `db`, `migrate`, `api`, `worker`, proxy, monitoring; no `gateway`, `yapd`,
`cometbft`, no chain keys, no `ops/yapchain.lock` in the build context. One application image serves both modes.

---

## 3. Concrete change list and effort (revised)

Reviewer estimate: 40-55 person-days. After adopting the simplifications (cap in INIT row, one issuance target, minimal
seal, no grant receipts) and accounting for the added verification burden (differential testing of `posting_check`,
mode-seeding fixtures in 8 files, populated-DB migration tests, `ensure_singleton_accounts` fallout), my judgement is
**36-50 person-days**, i.e. close to the reviewer's range; the review was right that revision 1 under-counted verification.

| # | Area | Main files | Change | pd |
|---|---|---|---|---|
| 1 | Mode record, `init-mode`, zero-ledger check, bootstrap `--mode`, env assertion, readiness, gateway refusal and grant | `ddl.sql`; revision 0012 (+gen tool); `config.py`; `cli/common.py`, `admin.py`, `migrate.py`, `db/bootstrap.py`; `api/readiness.py`; gateway `cli.py`/`db.py` | as 2.2, 2.9 | 5-7 |
| 2 | Issuance ledger: kind, account, CHECK widening, cap check with lock, `issuance.py`, audit, key naming, `ensure_singleton_accounts` per mode | `ddl.sql`; `ledger/*` | 2.3 | 5-7 |
| 3 | `posting_check` change plus differential-test harness (frozen old function copy, all kinds) and hot-path caching and benchmark | `ddl.sql`; `tests/ledger` | 2.3 item 1 | 4-6 |
| 4 | Invariants: STANDALONE set, `SA-1..4`, ACC-4 variant, `BK-1`, mode selection; mode-aware `lift_blockers` with BACKED differential matrix; wording/`params.reason` | `inv`; `flags.py`; `errors.py` | 2.3, 2.5 | 4-5 |
| 5 | Worker selection; no funding/sealer in STANDALONE | `worker/main.py` | 2.6 | 1 |
| 6 | API: gating dependency, 404 handling, capabilities, issuance endpoint (step-up, rate limit, second-operator rule), staff economy view, mode-aware grant-budget/reconciliation views, OpenAPI `x-capability` and test | `api/routes/*`; `staff_actions.py`; OpenAPI; `api.md` | 2.4, 2.8 | 6-8 |
| 7 | No account receipts in STANDALONE v0.1; `economy-statement/1` signed record (optional, O9) | `communities/service.py`; `libs/canonical`; vectors; heads job | 2.7, 2.3 | 1 (+3 optional) |
| 8 | Test-suite fallout: mode-seeding fixture across BACKED suites (8 files), `ensure_singleton_accounts` callers, a `standalone_funds` fixture; parametrise ledger/property suites by mode | `backend/tests/**` | section 3.1 | 6-8 |
| 9 | 0012 migration tests on populated BACKED DB (up, down-refuses, backfill) and seal/threat tests | `tests/test_migrations.py` | 2.2 | 2-3 |
| 10 | Migration seam: closing posting kind, ACC-2/ACC-15 clause, one-transaction cutover procedure spec (section 4); spec only, plus the DDL seams (new kind reserved in the CHECK domain, event kinds) | `docs/spec`; ddl | 4 | 2-3 |
| 11 | Spec and docs: accounting qualified by mode (`accounting-invariants.md:953`, `:52`; `domain-model.md:209`), deployment, canonical formats, decision register, runbooks | `docs/spec`, `docs/architecture` | | 3-4 |
| 12 | Ops/CI: standalone Compose profile (when a Compose file exists), standalone e2e job | | | 1-2 |
| | **Total** | | | **40-58 raw sum (incl. the optional 3 pd); adopted: 36-50** (7-10 working weeks for one developer) |

Note on the arithmetic: the row ranges sum to 40-58 with the optional line included; rows 3, 8 and 9 overlap on shared fixtures,
which is the basis of the lower 36-50 range. Critical path: rows 2, 3, 4 and 8.

### 3.1 Tests to add

- Mode record: single insert, no update/delete for any role (owner may bypass: documented, tested as a documented non-goal),
  `init-mode` refuses on non-empty ledger and on chain rows, both modes; no mode row fails closed for postings and startup;
  env mismatch refuses in api, worker, admin and gateway; gateway role can `SELECT` the mode table; 0012 down refuses
  with a mode row.
- BACKED regression: golden hashes (all `Check.sql`, old `posting_check` body), differential `posting_check` test over all
  kinds, differential `lift_blockers` matrix, `BK-1`, populated-DB 0012 migration, all existing suites with the seeding fixture.
- STANDALONE ledger: issuance shape; cap enforced under concurrency (two operators racing past the cap; both entry paths:
  service and direct SQL by the app role); grants consume the budget; `BUDGET_EXHAUSTED` then claimable (D56); negative
  issuance balance passes the STANDALONE ACC-4 and fails the BACKED ACC-4; `SA-1..4` each with a crafted violation;
  `OPERATOR_TRANSFER` equity funding for corrections; property suites parametrised by mode.
- Seal: `chain_network`/`reserve_address` insert refused in STANDALONE; `ISSUANCE_FUNDING` refused in BACKED; chain-shaped
  posting refused in STANDALONE.
- Freeze: STANDALONE lift needs only `INVARIANT`; BACKED lift still needs `RESERVE`.
- API matrix: operation x mode from `x-capability`; capabilities leaks nothing numeric (privacy/leak suite).
- Worker: chain steps scheduled only in BACKED.
- Benchmark: `posting_check` with mode lookup versus baseline.

### 3.2 Risks

| Risk | Impact | Mitigation |
|---|---|---|
| Replacing `posting_check` as a whole function | high | golden hash, differential test, frozen old copy, existing suites |
| Fail-closed seal breaks every test database | medium | seeding fixture, done first |
| Widening `ledger_account` CHECKs on a live BACKED database | medium | weaker supersets; `lock_timeout` as in 0011; populated-DB test |
| Operator/owner over-issues or edits cap | high, inherent | cap in immutable row, audit, step-up, second operator, `economy-statement` for external visibility; stated openly as a trust limit |
| Confusion between currencies (legal/trust) | high | display name, `external_value=false`, O7 legal review |
| `RESERVE_FROZEN` wording in a reserve-less economy | low | `params.reason`, message |
| Gateway production signing absent at this commit (`dev-test-wallet` only) | none for STANDALONE | note |

---

## 4. Migration seams, now including the closing posting (designed here, executed elsewhere)

The migration is a separate, one-way, operator-funded owner procedure. Promise it can keep: **N internal yip become N
chain-backed yip (1:1) after the operator has funded the reserve with N**; there is no member-by-member chain provenance
and no claim that a given balance "came from" a given chain transaction.

1. **Closing posting [R]:** new kind `ISSUANCE_CLOSE` with entries `CHAIN_RESERVE (-N)` and `ISSUANCE (+N)` where
   `N = -balance(ISSUANCE)` at the cut and the posting names the **funding deposit's** executed `chain_tx` (an inbound
   transfer of exactly N from an operator funding address to a reserve address, the same facts as `post_deposit_funding`,
   `ledger/boundary.py:37-59`). Existing ACC-2 allows reserve debits only for the four arrival kinds (`inv:72-83`): the
   migration revision adds `ISSUANCE_CLOSE` to ACC-2's kind list with the same `chain_tx`/deposit equality clause, and to
   the ACC-15 clause (reserve entries need a `yap_tx_id`, `inv:196-206`) and to the `posting_check` shape
   (`cr_neg = 1 AND iss_pos = 1`, amount equals `chain_tx.amount`). After it `ISSUANCE` is 0 and the reserve identity
   `mirror = liabilities + operator funds` holds from that moment (`ledger/accounts.py:77-137`).
2. **One owner transaction, never flip before funding:** (a) freeze all three flags (cause `MANUAL`); (b) final STANDALONE
   `invariant_check` passes; (c) register network and reserve addresses; (d) the gateway has observed and the app has
   recorded the funding deposit (purpose `OPERATOR_EQUITY` or a dedicated one) for N; (e) post `ISSUANCE_CLOSE`; (f) insert
   the `MIGRATION` mode event with the cut facts (`cut_posting_id`, `issued_total` = N, `economy_id`, invariant run id,
   funding `yap_tx_id`); (g) verify `reserve_reconcile` PASS before lifting. If (d) is missing the transaction aborts and
   nothing flips: the mode event insert is the **last** statement and its CHECK requires the closing posting to exist.
3. **Mode history, not a flag:** `deployment_mode_event.kind` gains `MIGRATION` only in that revision; `from_mode =
   STANDALONE`, `to_mode = YAPCHAIN_BACKED` is the only allowed pair (CHECK forbids the reverse).
4. **`ledger_account.currency_origin` decision, taken now [R]: not added.** Under a 1:1 N-for-N funded close, all
   standalone balances become fully backed claims and member-level provenance has no use; the per-economy `economy_id`
   in the mode row plus the cut posting is sufficient and the `posting` hot table is not widened. Revisit only if coexistence
   of unbacked and backed balances in one ledger is ever wanted (that would break the single-currency scope and is out of
   scope by owner direction).
5. **Recorded from day one:** issuance postings (actor, reason, key), the cap in the INIT row, `economy_id`, audit events,
   signed `economy-statement` history, `provenance_detail` of init.
6. `ISSUANCE_FUNDING` is refused in BACKED by `posting_check`; a migrated deployment cannot issue again; `ISSUANCE` stays
   as an empty historical account (`BK-1` is relaxed by the migration revision to allow a zero-balance `ISSUANCE`).

---

## 5. Open product decisions for the owner

| # | Decision | Options | Recommendation |
|---|---|---|---|
| O1 | Cap size and how it can be raised | immutable in INIT, raise = revision; owner-only `CAP_RAISE` event with two operators | immutable at init, raise by reviewed revision for v0.1; cap mandatory, no default, start at the D35 scale (10 000 YAP-equivalent) |
| O2 | Currency display name | "YAP" vs distinct (for example "YAP credits") | distinct |
| O3 | Issuance target | grant budget only; plus equity | grant budget only; equity via `OPERATOR_TRANSFER` |
| O4 | Grant receipts in STANDALONE | none in v0.1; `/2` later; sentinel | none in v0.1, `/2` with the migration design |
| O5 | Deletion remainder | remove `WITHDRAW` in STANDALONE | remove; the DB default `WITHDRAW` (`ddl 0003:2264`) changes when the deletion API is built |
| O6 | `currency_origin` | add; do not add | do not add (section 4.4) |
| O7 | Public promise and legal | state "no external value, durable only as operator backups"; legal review | yes |
| O8 | `SA-*` failure freezes | settlement+withdrawals; all three | all three |
| O9 | Signed `economy-statement/1` for external visibility | include in v0.1; defer | include (3 pd) |
| O10 | Alias for `RESERVE_FROZEN` | keep code, add `params.reason`; new code | keep code now, new code in the next API version |

---

## 6. Labelled summary

**Verified [V]:** sections 1.1-1.13. Review-confirmed corrections: no `forbid_update_delete` trigger (patterns are
`forbid_column_change` `ddl 0003:72` and `*_append_only` `:2306-2328`); grant receipt schema at `records.py:408`;
`ensure_singleton_accounts` is mode-agnostic shared code; extra chain touchpoints (1.13); spec conflict at
`accounting-invariants.md:953` and `domain-model.md:209`; `posting_check` is one function replaced whole; 8 test files insert chain rows.
**Assumptions [A]:** monitoring spec not read; operator second-confirmation threshold and `economy-statement` field set are for the owner.
**Recommendations [R]:** everything in sections 2-5, in particular a fail-closed mode seal limited to `posting_check` and
the chain identity tables, an immutable INIT-row cap, issuance into the grant budget only, no grant receipts in v0.1, an
`economy-statement` for external visibility, and the migration closing posting `ISSUANCE_CLOSE`.
