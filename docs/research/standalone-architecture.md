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
| `yapbet-admin` | `bootstrap-ledger` creates **seven** singleton accounts including `CHAIN_RESERVE` and `NETWORK_FEES`; `register-network` / `register-reserve` are the only writers of `chain_network` / `reserve_address` (owner role) | chain setup is opt-in steps, not automatic | `cli/admin.py:109-134`, `:152-157`; `ledger/posting.py:152-154`; `ledger/contracts.py:29-39` |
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
| `chain_id` is a required field of the signed grant, deposit and withdrawal receipt schemas | `libs/canonical/src/yapbet_canonical/records.py:393-413`; `docs/spec/canonical-formats.md:59`, `:601` |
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

---

## 2. Architecture proposal

### 2.1 Principle [R]

Two modes, one schema, one engine. The mode is a **fact stored in the database**, written once by the owner role
at deployment initialisation, immutable thereafter, and **asserted** (never selected) by configuration. Every code
path that behaves differently asks one function, `deployment.mode()`, backed by that row. Database triggers enforce
the mode as defence in depth, so a bug or a wrong environment variable cannot post chain-shaped or issuance-shaped
entries into the wrong economy.

### 2.2 The mode switch

**Where it lives [R].** A new table `deployment_mode_event` (fact table, append-only) written by a new owner-role
admin step `yapbet-admin init-mode --mode STANDALONE|YAPCHAIN_BACKED ...` (same pattern as `register-network`, which
only the owner can write: `transfers/chain_setup.py:3-5`).

```
deployment_mode_event
  seq              smallint PRIMARY KEY CHECK (seq = 1)      -- revision 0012: exactly one INIT row
  kind             text NOT NULL CHECK (kind = 'INIT')       -- a later revision relaxes this for the one-way migration
  mode             text NOT NULL CHECK (mode IN ('STANDALONE','YAPCHAIN_BACKED'))
  operator_id      text NOT NULL                              -- deployment id, as in the community log
  economy_id       uuid NOT NULL                              -- random id of this economy (never reused across deployments)
  provenance       text NOT NULL                              -- 'ADMIN_INIT' | 'REVISION_0012_BACKFILL'
  provenance_detail jsonb NOT NULL                            -- tool version, image id, operator note, ledger facts at init
  created_at       timestamptz NOT NULL DEFAULT clock_timestamp()
```

- Immutable: a `forbid_update_delete` trigger (the schema already has `forbid_column_change`, `ddl 0003:~735`) and no
  grant of write privileges to `yapbet_app`, `yapbet_gateway` or `yapbet_maintenance`. Only `yapbet_owner` inserts.
- Current mode = the row with the highest `seq`. In revision 0012 there is exactly one row. The later one-way
  migration (designed elsewhere) adds `kind = 'MIGRATION'` rows by a new revision, so this table is the seam
  (section 4). Nothing in 0012 allows a second row.
- **Backfill [R]:** revision 0012 inserts `YAPCHAIN_BACKED` with `provenance = 'REVISION_0012_BACKFILL'` when a
  `chain_network` row or any `CHAIN_RESERVE` entry exists. For an empty or never-bootstrapped database it inserts nothing:
  the operator runs `init-mode`. This keeps the existing testnet alpha behaviour byte-compatible.
- Environment variable `YAPBET_DEPLOYMENT_MODE` (`STANDALONE` | `YAPCHAIN_BACKED`), **required in production** for
  api, worker and admin. It is an assertion: the process refuses to start if it differs from the database row, or if the
  row is missing. A flag therefore cannot change the economy; it can only prevent starting against the wrong database.
- `Settings.deployment_mode` is parsed in `cfg:load_settings`; the database check runs in `cli/common.start()` after
  `require()` (`cli/common.py:26-38`) and in `check_readiness` (new `mode` condition, `api/readiness.py:32-73`).

**Mode seal in the database [R].** A single trigger function `assert_mode(required text)` is attached with
`BEFORE INSERT` to the chain tables (`chain_network`, `reserve_address`, `chain_tx`, `deposit`, `deposit_code`,
`withdrawal`, `withdrawal_address`, `chain_obligation`, `chain_intent`, `chain_intent_attempt`, `log_anchor`) requiring `YAPCHAIN_BACKED`, and
inside `posting_check` for the new issuance kind requiring `STANDALONE`. So: no chain row can exist in a STANDALONE
database and no issuance can happen in a BACKED one, whatever the application does.

### 2.3 Standalone issuance and the bounded budget

**Problem [V]:** every credit needs a debit; no non-reserve account may be negative (F3).

**Proposal [R]: one contra account and one posting kind.**

- New account kind `ISSUANCE` (singleton, created only in STANDALONE): the cumulative internal issuance, a contra
  (non-positive) balance. Constraints: `CHECK (kind IN ('CHAIN_RESERVE','ISSUANCE') OR balance >= 0)` and
  `CHECK (kind NOT IN ('CHAIN_RESERVE','ISSUANCE') OR balance <= 0)` replacing `ddl 0003:1411-1412`; add the kind to the
  `account_kind` domain (`ddl 0003:56-57`), the singleton partial index (`ddl 0003:1423-1424`) and `AccountKind` /
  `SINGLETON_ACCOUNT_KINDS` (`ledger/contracts.py:14-39`).
- New posting kind `ISSUANCE_FUNDING`: `issuance -> grant_budget` or `issuance -> operator_equity`, with
  `actor_user_id` (an `OPERATOR`) and a reason of 20..2000 characters, no `yap_tx_id`, no `deposit_id`. Shape in
  `posting_check`: `n = 2 AND (iss_neg = 1) AND (gb_pos + oe_pos) = 1`. The `actor_user_id/reason` CHECK
  (`ddl 0003:1512`) and Q13 (`inv:173-184`) gain the kind. Operator equity is a target because corrections draw on it
  ([A] `ledger/corrections.py`, not read in detail); transfers between operator accounts already exist
  (`ledger/operator.py:28-57`).
- **Cap, recorded and append-only:** table `issuance_cap_version (version, cap_total yip, set_by_user_id, reason,
  created_at)`, versions only increase and a new version may not be below the amount already issued. `posting_check`,
  for `ISSUANCE_FUNDING`, under the issuance account lock, requires `-issuance.balance <= latest cap`. The cap is
  therefore enforced by the database, not by the service alone (compare how `welcome_grant_caps` enforces the grant
  caps under the budget lock, `ddl 0003:1008-1038`).
- **The explicit budgets, from outside to inside:** (1) lifetime issuance cap (operator-set, mandatory at
  `init-mode --issuance-cap`, no default); (2) the grant budget balance (the existing `GRANT_BUDGET` account:
  100 YAP per grant, daily and per-inviter caps, D35/D56/D57 unchanged, `BUDGET_EXHAUSTED` stays claimable and never
  overdrafts: `ledger/grants.py:106-127`); (3) no automatic replenishment (D35): the budget is topped up only by an
  explicit audited operator action.
- **Who can issue:** `issue_internal_currency(tx, actor, target, amount, reason)` in a new `ledger/issuance.py`, same
  conventions as `operator_transfer` (`require_operator`, `require_reason`, `require_amount`, audit event
  `LEDGER_ISSUANCE`, idempotency key `issuance:{id}`; `ledger/operator.py:28-76`). Entry points: `yapbet-admin
  issue-internal-currency` and a staff endpoint `POST /staff/wallet/grant-budget/issuance` (OPERATOR, step-up, like
  `staffGetGrantBudget`, `api/routes/staff.py:298-309`). Not frozen by `exposure_frozen` (owner remedy, as the
  existing operator postings: `ledger/operator.py:21-22`) [R]; a MANUAL `exposure_frozen` should still allow it so an
  operator can refill after an incident; the cap is the control.
- **Invariants replacing the reserve identity [R]** (new checks in the STANDALONE invariant set, ids `SA-*`):
  - `SA-1` no entry on `CHAIN_RESERVE` or `NETWORK_FEES`, no posting with `yap_tx_id`, `deposit_id`, `withdrawal_id` or
    `obligation_id`, no row in any chain table.
  - `SA-2` issuance conservation: `-balance(ISSUANCE) = Σ amount of ISSUANCE_FUNDING postings = Σ balances of all other
    accounts` (a restatement of ACC-1/ACC-9 that names issuance as the only source of currency). Every entry on
    `ISSUANCE` belongs to an `ISSUANCE_FUNDING` posting with an operator actor and a reason.
  - `SA-3` `-balance(ISSUANCE) <= latest issuance cap`, and `issuance_cap_version` is monotonic.
  - `SA-4` the singleton `ISSUANCE` exists exactly once; `GRANT_BUDGET.balance >= 0` (already ACC-25).
- **Unchanged checks:** ACC-1, 3, 5..9, 10..14, 19, 22, 25 and `AUDIT`/`LOG` run as they are. ACC-4 needs a STANDALONE
  variant admitting the contra balance (`kind NOT IN ('CHAIN_RESERVE','ISSUANCE')`). ACC-2, 15, 16, 17, 18, 23, 24, 26 are
  not run in STANDALONE (they are subsumed by `SA-1`).
- **BACKED byte-for-byte [R]:** `QUERIES` (`inv:70-322`) is not edited. New names: `BACKED_QUERIES = QUERIES` (the same
  object) and `STANDALONE_QUERIES` built from selected members of `QUERIES` plus the replaced ACC-4 and the `SA-*` rows.
  `check_snapshot` and `violations` pick the set by mode (`inv:511-525`, `:609-623`). A regression test pins the SHA-256
  of every BACKED `Check.sql` and the `shape_ok` `WHEN` branches of the existing kinds. In `posting_check` the
  change is purely additive (new `WHEN 'ISSUANCE_FUNDING'` branch and its counters); existing branches are not touched.
  The only edits to existing objects are the widened `ledger_account` CHECKs, the `actor_user_id/reason` CHECK and
  the `account_kind`/`posting_kind` domains, each of which behaves identically for every existing kind.
- `LedgerTotals` gains an `issuance` field defaulting to 0 (`ledger/accounts.py:77-137`); the BACKED properties
  (`mirror`, `coverage_base`) are unchanged.

### 2.4 Disabled operations and their API behaviour

[R] Gating is one dependency `requires_capability("deposits")` (FastAPI dependency evaluated before the handler, reading
the cached mode row). Disabled operations answer **404 `NOT_FOUND` with `params = {"reason": "NOT_AVAILABLE_IN_MODE",
"mode": "STANDALONE", "capability": "..."}`**: no new taxonomy code, no new status, existing error model
(`errors.py:56-60`). Checking is done before authentication detail leaks and before any DB chain read.

| Operation | STANDALONE | BACKED |
|---|---|---|
| `getDepositInstructions`, `rotateDepositCode` | 404 `NOT_AVAILABLE_IN_MODE` | unchanged |
| Withdrawal addresses, quote, create, list, get, cancel | 404 `NOT_AVAILABLE_IN_MODE` | unchanged |
| `GET /chain/status` | 404 `NOT_AVAILABLE_IN_MODE` | unchanged |
| `listMyAccountReceipts` | works; returns grant receipts only | unchanged |
| `getYapBalance` | works; wire shape unchanged: `pending_deposits = "0"`, `pending_withdrawals = "0"`, `chain_delayed = false` (truthful: nothing to wait for; the field is required by the schema, `yapbet-api.yaml:17704`); `identity/yap.chain_delayed` (`:59-65`) returns `false` in STANDALONE | unchanged (true when no chain row) |
| `listYapHistory` | works; `yap_tx_id` always null; reasons `DEPOSIT*`/`WITHDRAWAL*` never occur | unchanged |
| `claimWelcomeGrant` | works (receipt change, section 2.7) | unchanged |
| Staff: withdrawal reviews/approval/rejection, suspense deposits (list/attribute/return) | 404 `NOT_AVAILABLE_IN_MODE` | unchanged |
| Staff: reconciliation | returns an `INTERNAL` reconciliation view (last invariant run, issuance totals) instead of `RESERVE` data | unchanged |
| Staff: grant-budget | works; `funded_total` is the total issued into the budget; plus `issuance` block | unchanged |
| Staff: freeze/unfreeze | works; scope `WITHDRAWALS` rejected (`VALIDATION_FAILED`, nothing to freeze) | unchanged |
| Staff: issuance (new) | works | 404 `NOT_AVAILABLE_IN_MODE` |
| Spec-only endpoints (`/reserve/*`, `/public/reserve/*`, `balance-statement`, `/verification/addresses`) | never mounted in STANDALONE when they are built | as built |
| `exposure_frozen` refusal | same code `RESERVE_FROZEN` (wire compatible); message and `params.reason` say "new activity is paused by the operator" in STANDALONE | unchanged text |

[R] The OpenAPI file documents the 404 variant per operation using a shared `NotAvailableInMode` response component
(one component, referenced), and marks every chain-only operation with `x-capability: deposits|withdrawals|chain|reserve`
so the capability matrix is generated from the spec and cross-checked by a test.

### 2.5 Freeze semantics in STANDALONE

| Flag | Who raises in STANDALONE | Notes |
|---|---|---|
| `settlement_frozen`, `withdrawals_frozen` | `invariant_check` failure (`INVARIANT`, unchanged: `inv:537-542`); operator (`MANUAL`) | `withdrawals_frozen` is meaningless to users but is kept so the flag set and the `system_flag` CHECK (`ddl 0003:2127-2128`) do not change |
| `exposure_frozen` | operator (`MANUAL`); **additionally [R] any `SA-*` failure** (issuance cap exceeded, chain row or chain posting found, issuance not conserved) raises all three flags with cause `INVARIANT` | in BACKED this flag is raised by the gateway's reserve reconciliation; the standalone analogue of a reserve shortfall is an issuance-conservation or cap violation |
| `RESERVE_SHORTFALL`, `RECONCILE_STALLED` | never (no gateway, no `RESERVE` runs) | `flags.raise_freeze` already refuses them for the application (`flags:210-211`) |

**Lift [R]:** `lift_blockers` (`flags:253-266`) becomes mode-aware: in BACKED the code is byte-identical; in STANDALONE
the "RESERVE pass after freeze" requirement (`flags:256-258`) is replaced by "latest `INVARIANT` run passed and started
after the freeze" (already required for cause `INVARIANT`, `flags:260-263`). Without this change every freeze would be
permanent (F5). The `system_flag_guard` trigger only concerns the gateway login (`ddl 0003:2140-2160`) and needs no change.

### 2.6 Worker job selection

[R] `Worker.run()` (`worker/main.py:303-342`) selects steps from `settings.deployment_mode` after the startup check:

| Step | STANDALONE | BACKED |
|---|---|---|
| `invariant_check` (mode-specific set) | on | on |
| `signed_heads` | on | on |
| `advance_due`, `account_lifecycle`, due `jobs`, `outbox`, `retention` | on | on |
| `chain_ingest`, `withdrawals` | **not scheduled**; `FundingConfig`, sealer and withdrawal receipts not constructed | on (unchanged) |

No new job is needed in STANDALONE. (A "low issuance budget" alert can be added to the existing monitoring as a metric
from `grant_budget` balance; [A] monitoring spec not read in detail.)

### 2.7 Receipts, log, commitments and labelling

Kept, unchanged and meaningful in STANDALONE (F9): the application-signed community log, signed heads, market and
challenge receipts, inclusion proofs, export bundles, the key set and the audit chain. They prove the **operator's
records are internally consistent and signed by the operator's key**; they never claimed chain facts.

Disabled: deposit and withdrawal receipts (never issued, no chain), anchoring and anchor proofs, address publications,
reserve reports, `/public/reserve/*`.

**Grant receipt [R].** F4 shows `chain_id` cannot be filled honestly. Options:

1. *(recommended)* New schema `yapbet.grant-receipt/2` in `libs/canonical` with an `economy` object
   `{mode: "STANDALONE", economy_id}` and no `chain_id`; `/1` is untouched and used in BACKED. Receipts then carry their
   own non-chain provenance permanently, which also serves the migration seam (section 4). Cost: canonical records,
   vectors, canonical-formats section 5.11, the verifier and the OpenAPI schema.
2. A reserved sentinel `chain_id` (for example `none`). Smaller, but a verifier that treats `chain_id` as a chain
   identifier could accept a standalone receipt as chain-backed. Rejected for that reason.

`yapbet.deposit-receipt/1` and `yapbet.withdrawal-receipt/1` stay BACKED-only.

**Labelling [R]:** the capabilities document (2.8) carries `economy.backed = false`, `economy.external_value = false`
and a `verification.statement` string; the community-log and receipt verification texts say "signed by this
operator's key; not anchored to any external ledger". This is also true in BACKED until anchoring is implemented (F10);
the statement is driven by `verification.anchored`, not by the mode alone. Nothing in STANDALONE shows a block height,
a transaction id, a reserve figure or the word "reserve" or "deposit".

### 2.8 Capabilities endpoint

[R] New public, unauthenticated, cacheable operation `GET /api/v1/capabilities` (`getCapabilities`, tag `meta`),
`Cache-Control: public, max-age=300`, no cookies, rate-limited per IP like `/verification/keys`
(`api/routes/verification.py:138-151`). It is the single place a client learns the mode.

```json
{
  "data": {
    "mode": "STANDALONE",
    "mode_since": "2026-12-04T10:00:00Z",
    "economy": {
      "id": "0191...-uuid",
      "backed": false,
      "external_value": false,
      "currency": {"code": "yip", "decimals": 6, "display_name": "...", "symbol": "..."},
      "issuance": {"bounded": true, "cap_total": "10000000000", "issued_total": "2500000000"}
    },
    "capabilities": {
      "deposits": false, "withdrawals": false, "chain_status": false, "reserve_reports": false,
      "welcome_grants": true, "receipts": ["GRANT"], "community_log": true, "anchoring": false
    },
    "verification": {"log_signing": true, "anchored": false}
  },
  "server_time": "..."
}
```

`issuance` is omitted in BACKED; `capabilities` in BACKED reports what is built (`anchoring` stays false until built).
No user data. The frontend uses `capabilities.*` to hide screens, never `mode` string comparisons, so a later mode
needs no client change. The field names are [R] and open to the frontend owner.

### 2.9 Startup checks per mode

| Check | STANDALONE | BACKED |
|---|---|---|
| `YAPBET_DEPLOYMENT_MODE` equals the `deployment_mode_event` row; row exists | required | required (backfilled by 0012 for existing deployments) |
| Chain environment (`FUNDING_ADDRESSES`, `*_FUNDING_MEMO`, `DEPOSIT_CODE_KEY_FILE`, gateway variables) | **refuse to start if any is set** (a leftover chain configuration signals a wrong deployment) | `DEPOSIT_CODE_KEY_FILE` required as today (`cfg:486`) |
| `ISSUANCE` singleton, `GRANT_BUDGET`, issuance cap row | required (`init-mode` creates them) | `ISSUANCE` must not exist |
| Chain tables empty; no `CHAIN_RESERVE` entries | required (also `SA-1`) | n/a |
| `chain_network` row and an active HOT `reserve_address` | not allowed | not checked today (`identity/yap.py:137-140` checks lazily); [R, optional hardening] add to `/readyz` as an informational field only, so BACKED is not weakened or made flaky |
| `yapbet-gateway check` / `serve` | refuses to start when the database mode is not `YAPCHAIN_BACKED` (gateway reads `deployment_mode_event`; gets `SELECT` on it); no gateway process exists in STANDALONE | unchanged |
| `yapbet-migrate bootstrap` | does not create the `yapbet_gateway_login` role or password (`db/bootstrap.py:32-38`) when the mode is STANDALONE [R] | unchanged |
| `yapbet-admin bootstrap-ledger` | creates the singletons for the mode (no `CHAIN_RESERVE`/`NETWORK_FEES` in STANDALONE; no `ISSUANCE` in BACKED) | unchanged (seven singletons) |
| `register-network`, `register-reserve`, `seal-deposit-codes`, `restore-obligations` | refused (`NOT_AVAILABLE_IN_MODE`) | unchanged |

### 2.10 Operations

Backup and restore are unchanged in mechanics (PostgreSQL dump and PITR; `docs/spec/deployment-and-operations.md:293-336`).
In STANDALONE there is no reconciliation against an external ledger, so the restore drill ends with a **full**
`invariant_check` (`full=True`, `inv:550-575`) plus `SA-*`; there is no gateway journal reimport (`gateway ... restore-export`
and `reimport-journal` are BACKED only). The database is the sole source of truth of the economy; consequently backup
frequency and PITR retention are the economy's durability guarantee and should be stated in the standalone runbook as
such [R]. Standalone Compose profile: `db`, `migrate`, `api`, `worker`, reverse proxy, monitoring; **no** `gateway`,
`yapd`, `cometbft`, no key mounts other than the application keys; no `ops/yapchain.lock` pin in the standalone image build
context [R]. Runbooks `11a.1..11a.8` are BACKED only; grant-budget exhaustion (11a.8) becomes "issue more under the cap".
The same application image serves both modes (the mode is data), which keeps the BACKED artefact unchanged.

---

## 3. Concrete change list

All sizes are person-days of a developer who knows the codebase; ranges include review and spec updates but not owner
decisions. The spec is source-first: schema changes start in `docs/spec/schema/ddl.sql` and are then frozen into a revision
with a `gen_0012_from_ddl.py` (the pattern of `backend/migrations/tools/gen_0011_from_ddl.py`).

| # | Area | Files / modules | Change | Effort |
|---|---|---|---|---|
| 1 | Mode record and startup | `docs/spec/schema/ddl.sql`; `backend/migrations/sql/0012_*.up/.down.sql`; `versions/0012_*.py`; `tools/gen_0012_from_ddl.py`; `db/schema_version.py` (`EXPECTED_HEAD = "0012"`); `config.py`; new `deployment/mode.py`; `cli/common.py`; `api/readiness.py`; `cli/admin.py` (`init-mode`); `cli/worker.py`; `gateway/.../cli.py`, `db.py` (mode check) | `deployment_mode_event`, backfill, `Settings.deployment_mode`, env assertion, startup and readiness checks, per-mode singleton bootstrap, gateway refusal | 3-4 |
| 2 | Issuance ledger | `ddl.sql`; revision 0012; `ledger/contracts.py`; new `ledger/issuance.py`; `ledger/posting.py` (singletons by mode); `ledger/accounts.py` (`LedgerTotals.issuance`); `ledger/naming.py` (key); `audit` action | `ISSUANCE` kind, `ISSUANCE_FUNDING` kind, widened CHECKs, additive `posting_check` branch, `issuance_cap_version`, mode seal triggers, service, audit | 5-7 |
| 3 | Invariants | `ledger/invariants.py`; `freeze/flags.py` (`lift_blockers` by mode, wording); `errors.py` message | `STANDALONE_QUERIES`, `SA-1..4`, ACC-4 variant, mode-aware selection, SA failure raises all flags, mode-aware lift | 3-4 |
| 4 | Worker | `worker/main.py` | job selection by mode; do not build funding/sealer/withdrawal receipts in STANDALONE | 0.5-1 |
| 5 | API | `api/routes/yap.py`, `staff.py`, `verification.py` or new `meta.py`; `api/auth.py`/new `api/capabilities.py`; `identity/yap.py` (`chain_delayed`); `transfers/staff_actions.py` (grant budget, reconciliation, issuance); `docs/spec/openapi/yapbet-api.yaml`; `docs/spec/api.md` | `requires_capability` dependency, 404 `NOT_AVAILABLE_IN_MODE`, `getCapabilities`, issuance endpoint, mode-aware staff views, OpenAPI components and `x-capability`, generated capability matrix | 4-5 |
| 6 | Receipts | `libs/canonical/.../records.py`, vectors under `docs/spec/vectors`, `docs/spec/canonical-formats.md` §5.11, `evidence/account_receipts.py` (`chain_id` only when BACKED, `economy` otherwise), `communities/service.py:798-810`, OpenAPI `Receipt` schemas, verifier | `yapbet.grant-receipt/2` | 3-5 (0.5 if the owner accepts the rejected sentinel option, not recommended) |
| 7 | Dependencies and packaging | `backend/pyproject.toml` (no change expected); image build; `db/bootstrap.py` | no new runtime dependency; the gateway package is not installed in the standalone image | 0.5 |
| 8 | Tests (section 3.1) | `backend/tests/**`, `backend/tests/support/factories.py` | see below | 5-7 |
| 9 | Spec and docs | `accounting-invariants.md` (new section "Standalone economy"; §12 table), `deployment-and-operations.md` (standalone topology and runbooks), `decisions.md`/`decision-register.md` (new decision), `canonical-formats.md`, `domain-state-machines.md` (freeze table), `api.md` | write once, referenced by code | 2-3 |
| 10 | Ops and CI | Compose profile (when a Compose file exists), CI job "standalone e2e" | standalone profile and an end-to-end run without gateway or chain | 1-2 |
| | **Total** | | | **~27-39 person-days** (about 6-8 working weeks for one developer; items 2, 3 and 6 are the critical path) |

### 3.1 Tests to add

- **Mode record:** insert once; second insert, update and delete refused for all roles; backfill on a database with a
  chain row yields `YAPCHAIN_BACKED`; env/DB mismatch refuses to start in api, worker, admin and gateway.
- **BACKED unchanged:** hash of every `Check.sql` in `QUERIES`; hash of `shape_ok` branches of existing kinds (golden
  files); the full existing suites (`backend/tests/ledger`, `transfers`, gateway integration) run unchanged in BACKED and
  must stay green (these suites double as the byte-for-byte regression).
- **STANDALONE ledger:** issuance posting shape (only operator actor, reason, target set); cap enforced by the database
  under concurrency (two operators racing past the cap, lock order test as `tests/test_lock_order.py`); grants consume the
  budget, `BUDGET_EXHAUSTED` then claimable after issuance (D56); a negative issuance balance passes the STANDALONE
  ACC-4 variant and fails the BACKED one; `SA-1..4` each with a crafted violation; property tests of the existing
  settlement/ledger suites parametrised by mode with a `standalone_funds` fixture (issuance instead of chain deposits).
- **Mode seal:** inserting into every chain table in STANDALONE fails; `ISSUANCE_FUNDING` in BACKED fails; a chain-shaped
  posting in STANDALONE fails.
- **Freeze:** invariant failure freezes; lift works with only an `INVARIANT` pass in STANDALONE; BACKED lift still demands
  a `RESERVE` pass (existing `tests/freeze`).
- **API matrix:** table-driven over every operation x mode (capability expectation from the OpenAPI `x-capability`),
  asserting 404 `NOT_AVAILABLE_IN_MODE`, unchanged wire shapes (`getYapBalance`, history), privacy/leak suite
  (`tests/privacy`) including the capabilities endpoint.
- **Receipts:** grant receipt `/2` round-trips and verifies; a standalone receipt cannot pass chain-receipt verification;
  vectors added to `docs/spec/vectors`.
- **Worker:** chain steps not scheduled in STANDALONE; scheduled in BACKED (`tests/test_processes.py`).
- **Static check:** import-linter contract that the application never imports the gateway (exists, `tests/test_boundaries.py`)
  extended so the standalone worker path does not import `transfers.deposits` / `transfers.withdrawals` at module load
  [R, optional].

### 3.2 Risks

| Risk | Impact | Mitigation |
|---|---|---|
| Editing `posting_check` (large PL/pgSQL function) could disturb BACKED | high | additive branch only, golden hash of existing branches, existing suites, review by the ledger owner |
| Widening the `ledger_account` CHECKs and domains on a live BACKED database | medium | metadata-only for existing rows (the new constraints are weaker supersets); `lock_timeout` as in 0011 |
| Grant receipt format change (`/2`) touches canonical library, spec and any external verifier | medium | additive new schema; `/1` frozen; vectors first |
| 404 gating drifts from the spec | medium | `x-capability` generated matrix test |
| Operators confuse a standalone deployment with a backed one (labels, currency name) | high (trust, legal) | capabilities `economy.backed=false`, distinct currency display name (decision O2), no chain vocabulary in standalone UI |
| Issuance misuse by a malicious or mistaken operator | high | database-enforced cap, reason, audit, step-up, cap-raise as a separate audited action, `SA-3` |
| Persistent internal currency has real or perceived value | product/legal | owner decision O2/O5; `docs/product/legal-readiness.md` review |
| Gateway production signing is not built at this commit (`dev-test-wallet` only) | none for STANDALONE; BACKED roadmap unaffected | note only |

---

## 4. Seams for the later one-way migration (not designed here)

The migration is a separate, one-way, operator-funded procedure. The aim of 0012 is that a migration can be exact and
that nothing in a standalone economy can be mistaken for chain value afterwards.

1. **Mode history, not a flag:** `deployment_mode_event` is an append-only history keyed by `seq`. Revision 0012 allows
   only `INIT`. The migration revision adds `kind = 'MIGRATION'` rows (`from_mode = STANDALONE`, `to_mode =
   YAPCHAIN_BACKED` only; a CHECK forbids the reverse) written by the owner role with a recorded ledger cut. `mode()`
   reads the latest row.
2. **Exact cut facts recorded on every issuance:** every `ISSUANCE_FUNDING` posting keeps actor, reason and idempotency
   key, and `issuance_cap_version` keeps the full cap history. At the cut, `-balance(ISSUANCE)` is the exact amount of
   internal currency ever created; the claim to cover is `coverage_base` (members + escrow + pending + suspense +
   unclaimed, `ledger/accounts.py:105-107`), computed by the same ledger code.
3. **Provenance on the economy, not on each posting [R]:** `economy_id` (uuid) in the mode row and in the grant receipt
   `/2` (section 2.7) identifies the internal-currency epoch permanently. A per-posting epoch column is not needed if
   the migration row stores `cut_posting_id`/`cut_at` and the `invariant_check_run` id that passed at the cut [A: if the
   owner later wants chain value and internal value to coexist in one ledger, a `ledger_account.currency_origin` column
   would be needed; this is the one decision with real cost if deferred, see O6].
4. **The issuance account is never deleted or reused:** after a migration it stays as the historical contra-account;
   post-migration invariants are defined by the migration design. `ISSUANCE_FUNDING` is refused in BACKED by the mode seal,
   so a migrated deployment cannot issue again.
5. **Account receipts and log entries are self-describing:** `yapbet.grant-receipt/2` names the economy; community-log
   entries and market receipts carry no economy flag and need none (they are settlement records, valid in both).
6. **Audit events:** `DEPLOYMENT_MODE_INITIALISED` now; `DEPLOYMENT_MODE_MIGRATED` later, under the existing audit chain.
7. **Operator funding step is explicit:** because chain tables cannot be written in STANDALONE (mode seal), the migration
   must run as owner, register the network and reserve addresses, and insert the funded reserve proof in one reviewed
   procedure; a configuration flag cannot do it.

---

## 5. Open product decisions for the owner

Only material ones; [R] gives a recommendation.

| # | Decision | Options | Recommendation |
|---|---|---|---|
| O1 | Lifetime issuance cap and who may raise it | fixed at init; raise by OPERATOR with audit; raise only by a second operator | cap mandatory at `init-mode`, no default; raising is a separate OPERATOR action with reason and audit; start at the D35 scale (10 000 YAP-equivalent) |
| O2 | Name of the internal currency in UI, receipts and docs | keep "YAP" (also the chain asset in BACKED); distinct name (for example "YAP credits") | distinct display name in STANDALONE through `economy.currency`, same internal `yip` unit; avoids implying a tradable chain asset |
| O3 | Operator equity as an issuance target (for corrections) | grant budget only (use `OPERATOR_TRANSFER` for equity); both targets | both targets, one cap |
| O4 | Grant receipt format | `grant-receipt/2` with `economy`; sentinel `chain_id` | `/2` |
| O5 | Account deletion remainder in STANDALONE | `WITHDRAW` removed; `FORFEIT` and `KEEP_CLAIMABLE` only | remove `WITHDRAW`; the DB default `WITHDRAW` (`ddl 0003:2264`) must change when the deletion API is built |
| O6 | Provenance model for migration | economy id plus cut row (above); per-account `currency_origin` | economy id plus cut row now; revisit only if coexistence of both currencies in one ledger is ever wanted |
| O7 | Persistence promise | state publicly that balances are durable only as the operator's database backups and that STANDALONE credits have no external value or redemption | yes, and surface it in `capabilities.economy` and terms; legal review (`docs/product/legal-readiness.md`) |
| O8 | Does an `SA-*` failure raise `exposure_frozen` too | settlement + withdrawals only (as today); all three | all three for `SA-*` (issuance inflation is the standalone analogue of reserve shortfall) |

---

## 6. Labelled summary

**Verified facts [V]:** sections 1.1 to 1.12 (every row has a citation). The strongest: no non-reserve account may be
negative, so issuance needs a new contra account (F3); the grant receipt requires `chain_network` (F4); freeze lift
requires a `RESERVE` pass (F5); chain-only worker steps, wallet operations and secrets are incidental and gateable (F6,
F7, F8); app-signed log and receipts are chain-free (F9); anchoring is unimplemented (F10); all fake chain code is
test-only (F11).

**Assumptions [A]:** corrections draw on operator equity as the spec says but `ledger/corrections.py` was not read line by
line; monitoring specs were not read; the estimate assumes the same developer reviews ledger SQL; `capabilities` field names
are for the frontend owner to confirm.

**Recommendations [R]:** database-recorded immutable mode with an environment assertion; `ISSUANCE` contra account and
`ISSUANCE_FUNDING` kind with a database-enforced cap; additive-only change to existing BACKED objects with golden-hash
regression tests; mode-aware invariant sets and freeze lift; 404 `NOT_AVAILABLE_IN_MODE` gating with a public
`GET /capabilities`; `grant-receipt/2`; worker job selection by mode; no gateway, node or chain secrets in the standalone
deployment; migration seams as an append-only mode history, recorded issuance totals and a per-economy id.
