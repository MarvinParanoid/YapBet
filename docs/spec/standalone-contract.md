# Standalone deployment mode: contract (CF1)

Status: **contract freeze CF1** of Stream B (alpha), decisions D120-D126 of the
[decision register](../product/decision-register.md). Design input: the revised Standalone architecture research
(`standalone-architecture.md`, adopted with the deviations listed in §11) and the migration design's seam list. Other
streams (A essentials, C frontend, D deployment) may depend on §§1, 2, 6, 7, 8, 9 and 10 as written; a change needs a
change request to Stream B. Existing code is the source of truth where this text and the code disagree, and the
disagreement is recorded here.

Words: **mode** is the deployment mode stored in the database. **BACKED** is `YAPCHAIN_BACKED` (the existing
architecture, unchanged). **Standalone** is `STANDALONE`. **yip** is the integer unit of the ledger (1 000 000 yip = 1 unit
in the UI); the ledger is one asset, one unit, in both modes.

## 1. The mode record

A deployment has exactly one mode, **stored in the database**, written once, and only **asserted** (never selected) by
configuration. Code asks one function, `deployment.mode()`.

Table `deployment_mode_event` (revision 0012), append-only, written only by `yapbet_owner` through
`yapbet-admin init-mode` (or by the revision 0012 backfill):

| Column | Type | Meaning |
|---|---|---|
| `seq` | smallint, primary key, `CHECK (seq = 1)` | exactly one INIT row in 0012; a later revision relaxes this for the one-way migration (§10) |
| `kind` | text, `CHECK (kind = 'INIT')` | event kind; `MIGRATION` is added only by the migration revision |
| `mode` | text, `STANDALONE` or `YAPCHAIN_BACKED` | the mode |
| `operator_id` | text | the operator identity at initialisation (`YAPBET_OPERATOR_ID`) |
| `economy_id` | uuid | identity of this economy (random, stored once; part of `GET /capabilities`) |
| `issuance_cap` | yip, nullable | STANDALONE: the lifetime issuance cap in yip, `NOT NULL` and `> 0`; BACKED: `NULL` (CHECK) |
| `provenance` | text | `ADMIN_INIT` or `REVISION_0012_BACKFILL` |
| `provenance_detail` | jsonb | tool version and the ledger facts checked at initialisation (all zero for `ADMIN_INIT`) |
| `created_at` | timestamptz | `mode_since` of the capabilities document |

Semantics (D120):

- **Persistent and sealed.** No role may update or delete the row (append-only trigger plus no write grant to any role
  except the owner); `yapbet_app`, `yapbet_maintenance`, `yapbet_readonly` and `yapbet_gateway` may read it.
  The seal protects against application roles and application bugs. It does **not** protect against `yapbet_owner` or
  a superuser (they can already rewrite the ledger); over-issuance by them is detectable, not preventable (§3, SA-3).
- **Configuration asserts, never changes.** `YAPBET_DEPLOYMENT_MODE` (`STANDALONE` or `YAPCHAIN_BACKED`) is required in
  production and optional elsewhere; when set it must equal the row. A missing row or a mismatch stops api, worker, admin
  (except `init-mode` itself) and the gateway.
- **Fail closed.** With no row, `posting_check` refuses every posting (it never treats "no row" as BACKED), `/readyz`
  reports `mode: "missing"` (not ready), and the processes refuse to start.
- **`init-mode`** (`yapbet-admin init-mode --mode STANDALONE --issuance-cap <yip>` | `--mode YAPCHAIN_BACKED`)
  requires a **zero ledger**: no postings, no entries, every balance 0, no row in `chain_network`, `reserve_address`,
  `chain_tx`, `deposit`, `withdrawal`, `chain_obligation`. It creates the singleton accounts for the mode in the same
  transaction as the row (Standalone: `ISSUANCE` and no `CHAIN_RESERVE`/`NETWORK_FEES`; BACKED: the existing seven). A
  database with data can never be stamped. The zero-ledger rule also covers `chain_intent` and `chain_intent_attempt`, and
  **STANDALONE additionally refuses a database that has any `CHAIN_RESERVE`, `NETWORK_FEES` or `SUSPENSE_DEPOSIT` account,
  even at balance 0** (a pre-0012 `bootstrap-ledger` leaves them behind, and SA-1 would freeze the deployment for good).
  The application check (`ledger/mode_init.py`) and the database trigger (`deployment_mode_event_guard`) both refuse.
  Remedy for such a database: initialise it as `YAPCHAIN_BACKED`, or start from a fresh database (production starts fresh,
  D122; no operation deletes a ledger account). `singleton_kinds()` takes the mode explicitly from `init-mode` and
  otherwise raises `ModeMissingError` when no mode is recorded (it never falls back to the BACKED set).
- **Revision 0012 backfill.** An existing database (a `chain_network` row or any `CHAIN_RESERVE` entry) gets a
  `YAPCHAIN_BACKED` row with provenance `REVISION_0012_BACKFILL`; an empty database gets no row. The 0012 down
  script refuses to run when a mode row exists (no downgrade below 0012 with data).
- **Seal on chain identity.** In STANDALONE, inserts into `chain_network` and `reserve_address` are refused. The other
  chain tables are not sealed (they are written by the gateway or by services Standalone never calls); stray rows are
  reported by SA-1.
- **No downgrade, no conversion.** There is no operation that changes the mode. The only designed change is the
  one-way STANDALONE to BACKED migration (§10), a later reviewed revision, never a configuration flag.

## 2. Currency and the issuance model (STANDALONE)

- **One ledger, one engine.** Same accounts, postings, settlement, grants and invariants as BACKED, except the
  differences in this section.
- **`ISSUANCE` account.** A singleton contra account (`balance <= 0`), created only by `init-mode STANDALONE`. Its
  negated balance is the **issued total**.
- **`ISSUANCE_FUNDING` posting kind.** `ISSUANCE -> GRANT_BUDGET`, two entries, an operator actor and a reason (20 to 2000
  characters); no `yap_tx_id`, deposit, withdrawal or obligation. Issuance goes **into the grant budget only** (D120).
  Corrections and other operator needs that use operator equity use the existing `OPERATOR_TRANSFER` from the grant budget.
- **Immutable cap.** `issuance_cap` of the INIT row. A posting that would make `-balance(ISSUANCE) > cap` is refused by
  the database (`posting_check`, under a row lock on the `ISSUANCE` account). Raising the cap needs a new reviewed
  revision; there is no runtime operation for it (alpha).
- **Budgets, outside to inside:** the lifetime cap; the grant budget balance with its existing caps and rules (D35,
  D56, D57; no automatic replenishment); the per-grant amount.
- **Who issues.** An `OPERATOR` staff user with step-up through `staffIssueInternalCurrency`
  (`POST /staff/wallet/grant-budget/issuance`): explicit confirmation (`confirm_amount` echoes `amount`), fresh
  privileged authentication, idempotency key, reason, audit event `LEDGER_ISSUANCE` in the same transaction; a rate
  limit of 10 per day per operator. No second operator is required (owner decision 2026-12-04). The admin CLI
  `yapbet-admin issue-internal-currency` (dev/test only) needs `--confirm-amount` equal to `--amount` and is refused when
  `YAPBET_ENVIRONMENT=production`. The production cap (10,000 YAP = 10 000 000 000 yip) is an `init-mode` argument, not
  code; the welcome grant default is 100 YAP. Refused while `settlement_frozen`
  with cause `INVARIANT` (a ledger failing its own checks never issues more), allowed under a manual freeze.
- **No chain.** No deposits, no withdrawals, no chain process, no gateway, no signing keys, no fabricated transaction
  ids, blocks, addresses or proofs (D120). No account receipts are issued in Standalone (the welcome grant is in the
  ledger, the history, the audit chain and a notice; the signed `yapbet.grant-receipt/1` needs a chain id and is not
  issued: D120, architecture O4).
- **Honest statement.** The operator can create currency up to a recorded cap, and this is not independently verifiable:
  the cap lives in the same database. The currency has no external value and cannot be redeemed.

## 3. Invariants

D121 (amended issuance invariant): **YapBet cannot mint native YapChain YAP. A STANDALONE deployment may issue isolated
internal game currency under its own bounded accounting rules** (applies to accounting-invariants §12 and the M1 roadmap
stop condition; YAPCHAIN_BACKED unchanged).

Qualification of the existing statements by mode:

| Statement | BACKED | STANDALONE |
|---|---|---|
| accounting-invariants §12 "no issuance account", "Nothing in the ledger can mint YAP" (§2 "Removed") | unchanged | not applicable: the `ISSUANCE` account exists and funds only the grant budget within the cap (SA-2, SA-3) |
| domain-model §209 "the operator can print points" (an older, removed points design) | historical | the operator can create isolated internal currency up to the cap and says so (§2); it is **not** YAP |
| ACC-2 (reserve debits backed by an inbound chain tx), ACC-15, ACC-16, ACC-17, ACC-18, ACC-23, ACC-24, ACC-26 | run, unchanged | not run (subsumed by SA-1) |
| ACC-4 (no negative balance except the reserve) | unchanged | the `ISSUANCE` contra balance (`<= 0`) is admitted |
| ACC-1, 3, 5-14, 19, 22, 25, ACC-10, AUDIT, LOG | run | run |
| reserve identity (§9), `reserve_reconcile`, Q20, Q21 | applies | not applicable |

New checks (run in `invariant_check`, the BACKED `QUERIES` text is unchanged):

- **SA-1** (Standalone) no `CHAIN_RESERVE`, `NETWORK_FEES` or `SUSPENSE_DEPOSIT` account (so no entry on one); no posting with `yap_tx_id`,
  `deposit_id`, `withdrawal_id` or `obligation_id`; no row in `chain_network`, `reserve_address`, `chain_tx`, `deposit`,
  `withdrawal`, `chain_obligation`, `chain_intent`, `chain_intent_attempt`.
- **SA-2** (Standalone) every entry on `ISSUANCE` belongs to a posting of kind `ISSUANCE_FUNDING` with an actor who held an
  OPERATOR `staff_grant` **at the posting time** (`granted_at <= t` and not revoked before `t`) and a reason; every
  `ISSUANCE_FUNDING` posting has exactly the two entries `ISSUANCE` to `GRANT_BUDGET`. `posting_check` enforces the same
  time-aware grant condition at commit, so a direct posting by the application role without an operator grant is refused.
- **SA-3** (Standalone) `-balance(ISSUANCE) <= issuance_cap` of the INIT row.
- **SA-4** (Standalone) the `ISSUANCE` singleton exists exactly once and the INIT row exists with a cap.
- **BK-1** (BACKED) no `ISSUANCE` account and no `ISSUANCE_FUNDING` posting exist.

A failing SA-* check raises all three freezes with cause `INVARIANT`.

**Freeze lift.** BACKED: unchanged (a passing `RESERVE` run after the freeze plus the `INVARIANT` condition).
STANDALONE: the `RESERVE` condition is replaced by the `INVARIANT` condition (a passing Standalone `invariant_check` after
the freeze); there are no `RESERVE_SHORTFALL` or `RECONCILE_STALLED` causes. A differential test matrix proves the BACKED
branch equals the old function.

## 4. Process behaviour per mode

| Process | STANDALONE | BACKED |
|---|---|---|
| api, worker, admin, migrate | row required and equal to `YAPBET_DEPLOYMENT_MODE`; chain environment (`YAPBET_FUNDING_ADDRESSES`, `*_FUNDING_MEMO`, `YAPBET_DEPOSIT_CODE_KEY_FILE`) must be unset; `YAPBET_DEPOSIT_CODE_KEY_FILE` is not required | unchanged: deposit-code key required in production |
| worker jobs | `invariant_check`, `signed_heads`, `advance_due`, `account_lifecycle`, jobs, outbox, retention; **no** `chain_ingest`, `withdrawals`, funding, sealer | unchanged |
| `yapbet-migrate bootstrap --mode` | the `yapbet_gateway` group role is always created (0003 grants to it); the gateway login only in BACKED | unchanged |
| `yapbet-gateway` | refuses unless the stored mode is `YAPCHAIN_BACKED` | unchanged |
| `yapbet-admin` | `register-network`, `register-reserve`, `seal-deposit-codes`, `restore-obligations`, reserve-loss recording are refused | unchanged; `issue-internal-currency` is refused |

## 5. Wire compatibility rule

**No shape changes for ordinary reads.** Ordinary rows and responses do not encode the mode; chain fields keep their
shape and are `null`, `"0"` or `false`. Clients branch on `GET /capabilities`, never on a mode string and never by
trying a chain operation.

## 6. `GET /capabilities` (`getCapabilities`)

Public (no session), under `/api/v1`, `Cache-Control: public, max-age=300`, `x-priority: P0`. No application rate limit (public,
cacheable data, like `getVerificationKeys`; the reverse proxy limits apply). Success body (envelope `{data, server_time}`):

```json
{"data": {
   "mode": "STANDALONE",
   "mode_since": "2026-12-04T10:00:00Z",
   "economy": {
     "id": "0190f3a4-1c2b-7d3e-8f4a-5b6c7d8e9f01",
     "backed": false,
     "external_value": false,
     "issuance_bounded": true,
     "currency": {"code": "yip", "decimals": 6, "display_name": "YAP", "symbol": "YAP"}},
   "capabilities": {
     "deposits": false, "withdrawals": false, "chain_status": false, "reserve_reports": false,
     "welcome_grants": true, "account_receipts": false, "community_log": true, "anchoring": false},
   "verification": {"log_signing": true, "anchored": false}},
 "server_time": "..."}
```

- `mode` is `STANDALONE` or `YAPCHAIN_BACKED`; it is informational. `economy.backed` is `true` exactly in BACKED;
  `external_value` is `true` exactly in BACKED; `issuance_bounded` is `true` exactly in STANDALONE.
- BACKED values: `deposits`, `withdrawals`, `chain_status`, `welcome_grants`, `account_receipts`, `community_log` are `true`;
  `reserve_reports` and `anchoring` are `false` until their endpoints are mounted (the capability is true only when the
  operations exist); `currency` is `{code: "yip", decimals: 6, display_name: "YAP", symbol: "YAP"}`.
- **The public document never contains an issuance number** (no `issued_total`, no cap). Those are staff-only (§8).
- Before a mode row exists the endpoint answers `503 UNAVAILABLE` (the deployment is not ready).
- Every operation that a capability gates is listed in §7; a client hides the feature when its flag is `false`.

## 7. `NOT_AVAILABLE_IN_MODE`

A chain-only operation in a deployment whose mode does not provide it answers **`404 NOT_FOUND`** (no new error code; the
catalogue is unchanged) with `params.reason = "NOT_AVAILABLE_IN_MODE"`, `params.mode` (the stored mode) and
`params.capability` (the capability name). The refusal happens before authentication, CSRF and any chain table, like the answer
for an unknown route (the operation does not exist in this deployment), so it is the same whatever the caller or the database
holds. Nothing is committed.

| Capability | Operations (Standalone: 404) |
|---|---|
| `deposits` | `getDepositInstructions`, `rotateDepositCode`, `staffListSuspenseDeposits`, `staffAttributeDeposit`, `staffReturnDeposit` |
| `withdrawals` | `listWithdrawalAddresses`, `addWithdrawalAddress`, `revokeWithdrawalAddress`, `quoteWithdrawal`, `createWithdrawal`, `listWithdrawals`, `getWithdrawal`, `cancelWithdrawal`, `staffListWithdrawalReviews`, `staffApproveWithdrawal`, `staffRejectWithdrawal` |
| `chain_status` | `getChainStatus` |
| `reserve_reconciliation` | `staffGetReconciliation` |
| `issuance` (the reverse: BACKED answers 404) | `staffIssueInternalCurrency`, `staffGetEconomy` |

Not mounted in either mode at this revision (specified only): `/reserve/*`, `/public/reserve/*`,
`/verification/addresses`, `getBalanceStatement`; clients do not call them while `reserve_reports` is `false`. The
operations marked above are annotated `x-capability` in the OpenAPI document; a test cross-checks the annotations
against the runtime gating.

Unchanged in Standalone: `getYapBalance`, `listYapHistory`, `claimWelcomeGrant`, `staffGetGrantBudget`, the freeze
operations (a `WITHDRAWALS` scope is accepted and has no user effect), all market, challenge, community, reputation and
verification operations.

## 8. Balance, history, receipts and grants in Standalone

- `getYapBalance`: shape unchanged. `pending_deposits = "0"`, `pending_withdrawals = "0"`, `chain_delayed = false`.
- `listYapHistory`: shape unchanged and mode-neutral. `yap_tx_id` is `null` on every row. Reasons that never occur:
  `DEPOSIT`, `WITHDRAWAL_*`. `WELCOME_GRANT` and all gameplay reasons appear as in BACKED. Issuance is on the grant budget
  and never appears in a member's history.
- `listMyAccountReceipts`: `200` with an empty list (`account_receipts` is `false`).
- `claimWelcomeGrant` and the grant at the first accepted invitation work without an account receipt; `BUDGET_EXHAUSTED`
  stays a claimable temporary refusal (D56). `MembershipCreated.welcome_grant` is unchanged.
- `staffGetGrantBudget`: shape unchanged; `funded_total` is, in Standalone, the sum of `ISSUANCE_FUNDING` postings
  (issued into the budget), in BACKED the funded deposits.

### Staff economy view: `staffGetEconomy` (`GET /staff/wallet/economy`)

`OPERATOR`, step-up, `x-capability: issuance`, Standalone only. `data`:
`mode_since`, `economy_id`, `issuance` `{cap, issued_total, remaining_cap, last_issued_at | null}` (yip strings),
`grant_budget` `{balance}`, `liabilities_total` (sum of all `MEMBER`, escrow and `UNCLAIMED` balances), `withdrawals_freeze`,
`settlement_freeze`, `exposure_freeze` (`WalletFreezeState`), `last_invariant_run` `{run_id, finished_at, status} | null`,
`as_of`.

### Staff issuance: `staffIssueInternalCurrency` (`POST /staff/wallet/grant-budget/issuance`)

`OPERATOR`, session, CSRF, step-up, `Idempotency-Key`, `x-capability: issuance`. Body `{amount: PositiveYipAmount,
confirm_amount: PositiveYipAmount (must equal amount, else 400), reason: string 20..2000}`. `200` `data`: `{issued: yip, issued_total, remaining_cap, grant_budget_balance,
audit_event_id}`. Errors: `400 VALIDATION_FAILED`; `401`; `403 STEP_UP_REQUIRED | FORBIDDEN | CSRF_FAILED |
ACCOUNT_SUSPENDED`; `404 NOT_FOUND` with `NOT_AVAILABLE_IN_MODE` (BACKED); `409 INVALID_STATE` with
`params.reason = "ISSUANCE_CAP_EXCEEDED"` (amount above `remaining_cap`; nothing issued) and `IDEMPOTENCY_IN_PROGRESS`;
`422 IDEMPOTENCY_KEY_REUSED`; `429 RATE_LIMITED`; `503 SETTLEMENT_FROZEN` (cause `INVARIANT`) or `UNAVAILABLE`.

## 9. Freeze refusals in Standalone

`exposure_frozen` keeps the code `RESERVE_FROZEN` (503) for wire compatibility. In Standalone the problem additionally
carries `params.reason`: `OPERATOR_PAUSE` (cause `MANUAL`) or `LEDGER_CHECK_FAILED` (cause `INVARIANT`, an SA-* or ACC
failure), and a mode-neutral `detail` ("new exposure is paused"). `params.flag`, `params.cause` and `params.operation` are
as in BACKED. BACKED responses are byte-identical to before (no `reason` is added). Clients show the paused message from
their dictionary keyed by `reason` when the capability `deposits` is `false`. A new alias code is deferred to the next API
version.

## 10. Migration seams (designed now, implemented later)

Not implemented in alpha; the schema and checks leave these open (migration design §14):

1. The seal reads the **transaction-visible latest** `deployment_mode_event` row (not a cached or `seq = 1` row); a later
   revision relaxes `seq = 1` and `kind = 'INIT'` and adds the one-way `MIGRATION` event STANDALONE to BACKED.
2. The `ISSUANCE` account may exist in BACKED at balance 0 after a `MIGRATION` event; BK-1 is written as "no `ISSUANCE`
   entry with a non-zero balance after a `MIGRATION` row" later; in 0012 it is the strict form.
3. The posting-kind domain, the kind CHECKs and `posting_check` use per-kind `WHEN` branches so that `ISSUANCE_CLOSE`
   (`CHAIN_RESERVE -N`, `ISSUANCE +N`, naming the funding transaction) is a later additive branch.
4. Chain-table inserts after a `MIGRATION` row are allowed only because the seal is evaluated per transaction against the
   latest row; the 0012 seal covers only `chain_network` and `reserve_address` in STANDALONE.
5. `grant-receipt/2` and provenance epochs in the capabilities document are additive later.

## 11. Deviations from the architecture research

Recorded as implemented (more may be added in the implementation commits):

| # | Deviation | Reason |
|---|---|---|
| 1 | No second-operator confirmation for issuance in v0.1 | owner decision 2026-12-04: explicit `confirm_amount`, step-up, audit, the cap, the rate limit and the freeze rules bound the risk |
| 2 | `economy-statement/1` signed record is not part of this stream | it changes the canonical formats (a stop condition of the stream); open question |
| 3 | `staffGetReconciliation` is gated as `reserve_reconciliation` (Standalone 404); freezes are shown by `staffGetEconomy` | the reconciliation view has no meaning without a reserve |
| 4 | Currency display name and symbol are `YAP` / `YAP` in both modes (owner decision 2026-12-04; supersedes `YAP credits` / `YC`) | the name is a user-facing label only; provenance is `mode`, `economy.id`, `economy.backed`, `external_value`; same name does not mean same asset |
| 5 | The mode is read from the database by every posting (one primary-key read), not cached in a transaction-local setting | such a setting (`set_config`) is writable by the application role, so a cached mode would be forgeable; the one-row read is cheap |
| 6 | `getCapabilities` has no application rate limit | public cacheable data, as `getVerificationKeys`; a per-IP database counter would be a write per request on a public route |
| 7 | STANDALONE `init-mode` refuses a database with zero-balance chain-kind accounts, and `chain_intent(_attempt)` rows count as chain rows | independent review (MEDIUM-1, LOW-2): such a database would be frozen by SA-1 for good; remedy in §1 |
| 8 | The `ISSUANCE_FUNDING` actor must hold an OPERATOR grant valid at the posting time, checked in the database | independent review (LOW-1): the application check alone could be bypassed by a direct posting by the application role |

### Limits and trust boundaries (independent review, accepted with documentation)

- **The owner role is trusted (LOW-3).** `yapbet_owner` writes the mode row and can insert a row with provenance
  `REVISION_0012_BACKFILL` that the zero-ledger guard does not check (the backfill is a migration step, run as the owner).
  So the owner can forge a mode record, like any ledger row. This is the trust boundary already stated in §1: the seal
  protects against application roles and bugs, not against the owner or a superuser; over-issuance by them is detectable
  (SA-3, audit), not preventable.
- **Admin CLI issuance is dev/test only.** `yapbet-admin issue-internal-currency` is refused in production (it has no
  step-up); production issuance goes through the step-up API. Where it runs (development, test) it requires
  `--confirm-amount` and is available to whoever holds the admin credentials on the host. It is
  audited (`LEDGER_ISSUANCE` in the same transaction), idempotent (an operation id; a retry changes nothing) and bounded
  by the immutable cap and by the grant-budget rules. The 10 per day limit and the step-up of §2 apply to the staff API
  only. Operations: keep the admin credentials on the host and out of CI, and review `LEDGER_ISSUANCE` events.
- **Upgrade notes (LOW-5).**
  1. Production now **requires** `YAPBET_DEPLOYMENT_MODE` (`STANDALONE` or `YAPCHAIN_BACKED`) in api, worker, admin and
     gateway; an existing deployment must add it before upgrading, and it must equal the stored mode.
  2. A BACKED database with data is stamped `YAPCHAIN_BACKED` by the revision 0012 backfill (provenance
     `REVISION_0012_BACKFILL`; trigger: a `chain_network` row or any `CHAIN_RESERVE` entry). Nothing else is needed.
  3. A database that has **not** been initialised and has no chain identity (an empty or pre-0012 Standalone-intended
     database) gets no row; `init-mode` stamps it only on a zero ledger. A pre-0012 database with data and no chain
     identity has no supported conversion to STANDALONE (none is expected: production starts fresh, D122); it can be
     initialised as BACKED only if the zero-ledger rule holds, otherwise a fresh database and a fresh economy are needed.

## 12. Open questions

1. Display name and symbol of the Standalone currency (O2) and the public wording (O7, legal).
2. Cap size for the alpha (the operator chooses it at `init-mode`; the architecture suggests the D35 scale).
3. `economy-statement/1` for external visibility of issuance (O9): a canonical-format change.
4. Second-operator confirmation threshold (deviation 1).
