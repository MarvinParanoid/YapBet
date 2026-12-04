# Database Design

Status: **REVISED (M0.5.1, YapChain-first)**, awaiting owner acceptance. Implementation-ready design of the
PostgreSQL database of the MVP on native testnet YAP (Model A, [YapChain-first](../architecture/yapchain-first.md)).
The executable reference is [`schema/ddl.sql`](schema/ddl.sql) (79 tables); where this text and the DDL differ, the
DDL is authoritative for names and types and this document must be fixed. Validation:
[`tools/validate_ddl.sh`](tools/validate_ddl.sh) applies the DDL to PostgreSQL 18.1 (also passes on 17.7) and runs
[`schema/ddl-smoke-test.sql`](schema/ddl-smoke-test.sql). Ledger rules: [accounting invariants](accounting-invariants.md).
States, time and races: [domain state machines](domain-state-machines.md). Changes from M0.5: one global YAP balance
per user instead of per-community points, no issuance account and no allowance, new wallet and chain tables, a
separate database role for the chain gateway, zero-stake forecasts; table classes P0/P1/P2 and the scope review are
in §14.

## 1. Scope and principles

| # | Principle | Consequence in the schema |
|---|---|---|
| 1 | One PostgreSQL database, one schema `yapbet`, one modular monolith (API + worker, same code) | modules are code boundaries; the database enforces integrity, not module isolation (§2) |
| 2 | Facts are inserted, never updated (state machines §1.3) | fact tables have no `UPDATE`/`DELETE` grant and a trigger that rejects both for every role (§5) |
| 3 | State columns are caches of facts, guarded | `status` changes pass transition triggers that encode the transition tables M1–M16, H1–H15 |
| 4 | Every money movement is a balanced, immutable posting | ledger triggers: balanced at commit, shape per kind, balance ≥ 0, entries only in the posting's transaction |
| 5 | Community isolation in the schema | every community-scoped row carries `community_id`; references to members are composite foreign keys `(community_id, user_id) → membership`, so a row can never point at a member of another community. The **ledger is global** (one balance per user, D24 revised); escrow accounts and escrow postings carry the `community_id` of their item through composite foreign keys (community attribution, [accounting §3.4](accounting-invariants.md#34-community-attribution)) |
| 6 | Deadlines use the database clock only | `yb_now()` (= `clock_timestamp()` in production, replaceable in tests, [test strategy §2.1](test-strategy.md#21-test-clock)) |
| 7 | YAP amounts are whole yip | `BIGINT` (domain `yip`, ≥ 0); no `real`, `double precision`, `numeric` or `money` column (ACC-12); amounts that do not fit are rejected, never truncated ([accounting §3.5](accounting-invariants.md#35-units-and-limits-fail-closed)) |
| 8 | Chain facts are written only by the chain gateway | executed transactions, intents and attempts belong to role `yapbet_gateway`; ledger postings only to `yapbet_app`; a posting that crosses the reserve boundary must match a gateway-written fact (§5) |

Not guaranteed: the schema prevents the structural errors listed in §5 and [accounting §4.1](accounting-invariants.md);
it does not prove that application code applies the right transition at the right time. Those are covered by the
tests in [test strategy](test-strategy.md) and the invariant job.

## 2. Modules and table ownership

A module **owns** its tables: only that module's code issues `INSERT`/`UPDATE`/`DELETE` on them. Other modules
read them (read-only queries are allowed anywhere) and cause writes only by calling the owning module's service
function **inside the caller's transaction** (in-process call on the same connection). Enforcement is a static
import/SQL-ownership check in CI (e.g. `import-linter` contracts plus a test that greps SQL strings per module), not
database roles: one runtime role keeps transactions that span modules simple. Alternative rejected: one database
role per module (cross-module transactions would need `SET ROLE` switching inside one transaction; no integrity gain
over the triggers of §5).

| Module | Responsibility | Owns (writes) | Calls into |
|---|---|---|---|
| `identity` | users, login, sessions, passkeys, staff grants, rate limits | `app_user`, `staff_grant`, `login_request`, `user_session`, `passkey_credential`, `webauthn_challenge`, `rate_counter`, `ip_hash_key`, `challenge_block` | `audit`, `outbox` |
| `communities` | communities, versioned policy, membership, invitations, closure | `community`, `community_policy`, `membership`, `membership_cmid`, `invitation`, `invitation_use` | `wallet` (welcome grant at sign-up by invitation), `evidence_log`, `audit` |
| `markets` | market lifecycle M1–M8, rules, predictions, forecast revisions, comments, names-hidden aggregates | `market`, `market_rules`, `market_position`, `prediction`, `forecast_revision`, `market_comment`, `market_published_aggregate` | `ledger`, `resolution`, `evidence_log`, `reputation`, `outbox` |
| `challenges` | challenge lifecycle H1–H7 | `challenge`, `challenge_cancel_consent` | `ledger`, `resolution`, `evidence_log`, `outbox` |
| `resolution` | proposals, evidence, disputes, reviewer claims, votes, verdicts (M9–M16, H8–H15) | `resolution`, `evidence_item`, `dispute`, `dispute_claim`, `dispute_reviewer_claim`, `challenge_decider_nomination`, `dispute_vote`, `dispute_verdict` | `ledger` (settle), `evidence_log`, `outbox` |
| `ledger` | accounts, postings, settlement computation and rows, corrections | `ledger_account`, `posting`, `entry`, `settlement`, `settlement_line`, `correction` | `evidence_log` |
| `wallet` | deposit codes, withdrawal addresses, deposit ingestion and attribution, withdrawals, welcome grants, chain obligations, anchors, reserve reports | `deposit_code`, `withdrawal_address`, `deposit`, `withdrawal`, `grant_policy`, `welcome_grant`, `chain_obligation`, `log_anchor`, `reserve_report`, `reserve_report_line` | `ledger`, `evidence_log`, `audit`, `outbox` |
| `chain` (**separate process**, role `yapbet_gateway`) | chain gateway: watcher, nonce binding, signing via the CLI bridge, broadcast, non-execution proofs, reserve reconciliation ([YapChain-first §5](../architecture/yapchain-first.md#5-chain-gateway-and-transaction-lifecycle)) | `chain_tx`, `chain_intent`, `chain_intent_attempt`; columns `chain_network.cursor_*`, `reserve_address.next_nonce`; `invariant_check_run` rows of kind `RESERVE`; raising `system_flag` | — (reads `chain_obligation`, `withdrawal`, `deposit` and the ledger; never writes them) |
| `reputation` | forecast scores ([reputation](reputation.md)) | `forecast_score` | — |
| `evidence_log` | community log, private leaves, signed heads, receipts, signing keys ([canonical formats](canonical-formats.md)) | `log_head`, `log_entry`, `private_leaf`, `signed_head`, `receipt`, `signing_key` | — |
| `moderation` | reports, held submissions, moderation actions, hidden content | `report`, `review_request`, `moderation_action`, `hidden_content` | `markets`/`challenges` (void), `evidence_log`, `audit` |
| `audit` | security audit chain ([auth §8.3](auth-and-security.md)) | `audit_event`, `audit_checkpoint`, `csp_report` | — |
| `notifications` | in-app inbox and outbox | `notification`, `outbox_message` | — |
| `platform` | idempotency, jobs, flags, invariant runs, heartbeat, network identity | `idempotency_record`, `job_item_failure`, `system_flag`, `invariant_check_run`, `worker_heartbeat`, `chain_network`, `reserve_address` (rows created by the deployment bootstrap as owner) | all (it drives them) |
| `privacy` | export, deletion, closure records, deletion journal ([privacy requirements](privacy-requirements.md)) | `data_export`, `deletion_request`, `deletion_journal`, `community_closure_record` | `identity`, `communities` (tombstoning through their services) |

The module boundary between the application and the gateway **is** enforced by database roles (§5.1): the gateway is
a separate process with its own credentials, and a compromise of either must not give the other's write rights.

Settlement lives in `ledger` because its only purpose is the settlement posting; `resolution` decides *which*
outcome, `ledger.settle()` decides *what it pays*, and `reputation.score()` is called by `ledger.settle()` in the
same transaction when `scored` is true.

## 3. Conventions

### 3.1 Types and names

| Item | Rule |
|---|---|
| Primary keys | `uuid`, UUIDv7 generated by the application (time-ordered, good index locality). Composite natural keys where the pair *is* the identity (`membership`, `market_position`, `entry`, `log_entry`) |
| YAP amounts | `bigint` yip; domain `yip` (`≥ 0`) where negative is impossible; plain `bigint` for `entry.amount` (signed) and `ledger_account.balance` (`chain_reserve` is ≤ 0) |
| Chain values | `yap_tx_id`, genesis and block hashes: domain `sha256`; addresses: domain `tyap_address` (`tyap1q` + 58 Bech32 characters; checksum verified by the application and the gateway); heights, nonces and consensus times in ms: `bigint` |
| Hashes | domain `sha256` (`bytea`, 32 bytes); `hash128` for `ip_hash` (SEC-AL3) |
| Time | `timestamptz`; recorded action time column is `t` (state machines TIME-2); housekeeping times use `*_at` |
| Durations | `integer` seconds (`dispute_window_s`) |
| Text | length `CHECK`s on every user-supplied text column; no unbounded user text |
| Names | singular snake_case tables; `app_user` because `user` is reserved |

### 3.2 Enumerations: text domains, not `CREATE TYPE … AS ENUM`

Every enum of the [README](README.md#enumerations-single-source-of-truth) is a `DOMAIN` over `text` with a
`CHECK (VALUE IN (…))`, named exactly as the README enum (`side`, `outcome`, `market_status`, …). Reasons:

| Criterion | Text domain + CHECK | PostgreSQL enum type |
|---|---|---|
| Add a value | `ALTER DOMAIN … ADD CONSTRAINT … NOT VALID`, `VALIDATE`, drop the old constraint — transactional | `ALTER TYPE … ADD VALUE` — the new value cannot be used in the same transaction |
| Remove or rename a value | possible (expand/contract) | not supported without recreating the type |
| Storage / speed | a few bytes more per row; irrelevant at alpha sizes | 4 bytes |
| Driver mapping | plain strings in psycopg/SQLAlchemy | needs type registration |

Schema-local enumerations used only in storage: `asset` (`YAP`), `account_kind`, `posting_kind` (both listed in
[accounting §2 and §4.2](accounting-invariants.md#42-posting-kinds)), `ambiguity_rule`, `evidence_kind`,
`decider_step`. The README enums `deposit_status`, `withdrawal_status`, `intent_status`, `obligation_cancel_state`,
`obligation_exec_state` (return type of the derived `obligation_exec_state_of()`), `reconcile_result`,
`address_status`, `grant_status` are domains with exactly the README values; `deletion_phase` and
`remainder_handling` are inline `CHECK`s on `deletion_request`. Small status lists of supporting tables
(`report.status`, `data_export.status`, …) are inline `CHECK`s.

A table may not share a name with a domain (PostgreSQL creates a row type per table): the verdict table is therefore
`dispute_verdict`, its column `decision` has type `dispute_decision`.

## 4. Tables

Class: **F** = fact (insert-only, §5), **S** = mutable state (guarded), **E** = ephemeral (deleted by retention or
by the owning flow). **PD** = holds personal data (§11). Every table listed here exists in the DDL with exactly these
constraints; constraint names are PostgreSQL defaults.

### 4.1 identity

| Table | Cl. | Columns | Keys and constraints | Indexes |
|---|---|---|---|---|
| `app_user` | S, PD | `id uuid`, `email text`, `display_name text`, `locale text`, `status user_status`, `age_confirmed_at`, `age_threshold smallint`, `terms_version text`, `terms_accepted_at`, `accepts_challenges bool`, `webauthn_user_handle bytea(64)`, `created_at`, `deletion_requested_at`, `erased_at` | PK `id`; `UNIQUE webauthn_user_handle`; `DELETED ⇔ erased_at`; non-deleted ⇒ email, name, locale, age and terms set; deleted ⇒ email, name, handle `NULL`; name 1–40 chars | `UNIQUE lower(email) WHERE email IS NOT NULL` |
| `staff_grant` | S | `user_id`, `role staff_role`, `granted_at`, `granted_by`, `revoked_at` | PK `user_id` → `app_user` | — |
| `login_request` | E | `id`, `email_hash sha256`, `user_id`, `purpose`, `token_hash`, `code_hmac`, `handle_hash`, `wrong_attempts 0–5`, `created_at`, `expires_at`, `consumed_at` | PK `id`; `UNIQUE token_hash`; `expires_at > created_at` | `(email_hash) WHERE consumed_at IS NULL`; `(expires_at)` |
| `user_session` | E, PD | per SEC-SE3: `token_hash`, `csrf_token_hash`, `auth_method`, `is_staff`, `authenticated_at`, `idle_expires_at`, `absolute_expires_at`, `revoked_at`, `revoked_reason`, `user_agent_summary`, `ip_hash hash128` | PK `id`; `UNIQUE token_hash` | `(user_id) WHERE revoked_at IS NULL` |
| `passkey_credential` | E, PD | per SEC-PK4: `credential_id`, `public_key`, `sign_count ≥ 0`, `transports text[]`, `backup_eligible`, `backup_state`, `aaguid`, `user_label ≤ 40` | PK `id`; `UNIQUE credential_id` | — |
| `webauthn_challenge` | E | `challenge ≥ 32 bytes`, `purpose`, `expires_at`, `consumed_at` | PK `id` | — |
| `challenge_block` | E | `blocker_user_id`, `blocked_user_id`, `created_at` | PK both; distinct | — |
| `rate_counter` | E | `key text`, `window_start`, `count ≥ 0` | PK `(key, window_start)` | — |
| `ip_hash_key` | S | `month date` (1st of month), `key bytea(32)`, `destroyed_at` | PK `month`; `key IS NULL ⇔ destroyed_at` | — |

### 4.2 communities

| Table | Cl. | Columns | Keys and constraints | Indexes |
|---|---|---|---|---|
| `community` | S | `id`, `name 1–80`, `description ≤ 2000`, `house_rules ≤ 10000`, `language`, `created_by_user_id`, `created_at`, `current_policy_version`, `version` (If-Match), `closed_at` | PK `id`; immutable `id`, `created_by_user_id`, `created_at` (trigger) | — |
| `community_policy` | F | `community_id`, `version`, `min_stake 10 000–10 000 000 yip`, `stake_cap 10 000–10 000 000 000 yip`, `dispute_window_s 86400–259200`, six booleans, `default_visibility`, `created_by_user_id`, `created_at` | PK `(community_id, version)`; `min_stake ≤ stake_cap`; no allowance (REQ-C4) | — |
| `membership` | S | `community_id`, `user_id`, `role community_role`, `status membership_status`, `joined_at`, `left_at`, `ended_by_user_id` | PK `(community_id, user_id)`; `ACTIVE ⇔ left_at IS NULL`; owner is active; trigger: no staff accounts (SEC-ST2); immutable keys | `UNIQUE (community_id) WHERE role = 'OWNER'`; `(user_id)` |
| `membership_cmid` | F | `community_id`, `user_id`, `key_version`, `cmid`, `created_at` | PK `(community_id, user_id, key_version)`; `UNIQUE cmid`; FK → `membership` | — |
| `invitation` | S | `id`, `community_id`, `code_hash`, `created_by_user_id`, `created_at`, `expires_at ≤ created_at + 30 d`, `max_uses 1–50`, `uses`, `revoked_at` | PK `id`; `UNIQUE code_hash`; `0 ≤ uses ≤ max_uses`; creator FK → `membership` | — |
| `invitation_use` | F (retention-deletable) | `invitation_id`, `user_id`, `used_at` | PK both | — |

### 4.3 markets

| Table | Cl. | Columns | Keys and constraints | Indexes |
|---|---|---|---|---|
| `market` | S | `id`, `community_id`, `policy_version`, `created_by_user_id`, `resolver_user_id`, `reviewer_user_id`, `subject_user_id`, `visibility`, `ambiguity_rule`, `status market_status`, `close_at`, `resolve_by`, `consent_deadline`, `opened_at`, `ended_at`, `last_event_at`, `last_seq`, `next_due_at`, `created_at` | PK `id`; `UNIQUE (community_id, id)`; FKs → `community_policy`, members via `(community_id, *_user_id) → membership`; `close_at ≤ resolve_by ≤ close_at + 30 d`; reviewer ≠ resolver; subject ∉ {creator, resolver, reviewer}; subject ⇔ consent deadline; `opened_at` iff not `PENDING_CONSENT`/`REJECTED`; `ended_at` iff terminal; terminal ⇒ `next_due_at IS NULL`; `next_due_at IS NOT NULL` for every non-terminal market (0011 a, D114: no stranded escrow). Triggers: transition table, monotonic `last_seq`/`last_event_at`, immutable rule columns, deferred terminal check (escrow 0, settlement row) | `market_due_idx (next_due_at) WHERE status NOT IN ('SETTLED','REJECTED') AND next_due_at IS NOT NULL`; `(community_id, status, close_at)` |
| `market_rules` | F | `market_id`, `version`, `community_id`, `question ≤ 300`, `yes_means`, `source_text`, `clarification`, `author_user_id`, `created_at`, `commitment_hash` | PK `(market_id, version)`; v1 has question/yes/source and no clarification; v ≥ 2 only a clarification | — |
| `market_pseudonym` | F | `market_id`, `user_id`, `community_id`, `label 100000–999999`, `pmid`, `created_at` | PK `(market_id, user_id)`; `UNIQUE (market_id, label)`, `(market_id, pmid)`; random label (CSPRNG), never deleted while the market exists (0009 a, D70) | — |
| `market_position` | F | `market_id`, `user_id`, `community_id`, `side`, `first_seq`, `created_at` | PK `(market_id, user_id)`; `UNIQUE (market_id, user_id, side)`, `(market_id, first_seq)`; FK `(market_id, user_id) → market_pseudonym` | — |
| `prediction` | F | `id`, `market_id`, `community_id`, `user_id`, `seq ≥ 1`, `t`, `side`, `stake ≥ 1` | PK `id`; `UNIQUE (market_id, seq)`; FK `(market_id, user_id, side) → market_position` (one side per member, REQ-P1) | `(market_id, user_id)`; `(user_id, community_id)` |
| `forecast_revision` | F | `id`, `market_id`, `community_id`, `user_id`, `seq`, `t`, `probability 1–99` or `NULL`, `prediction_id`, `stake_free bool`, `position_user_id` (generated: `NULL` when stake-free) | PK `id`; `UNIQUE (market_id, seq)`; `UNIQUE prediction_id`; FK `(market_id, position_user_id) → market_position` (ordinary revisions need a position); FK `(community_id, user_id) → membership`; not stake-free with a prediction; trigger: stake-free only while the member has no position (P3, zero-stake forecast — no position row, no posting) | `(market_id, user_id, seq DESC)` |
| `market_comment` | S, PD | `id`, `market_id`, `community_id`, `user_id`, `body ≤ 2000`, `created_at`, `edited_at`, `deleted_at` | body `NULL` only when deleted | `(market_id, created_at)` |
| `market_published_aggregate` | E | `market_id`, `as_of`, `final`, `shown`, `predictors` (range), `yes_share_pct` (5 % steps), `pool_total_rounded` (5/10 YAP steps), `community_probability_pct` (5 % steps), `resolver_has_position`, `subject_has_position`, `computed_at` | PK `market_id`; only rounded, showable values; `shown` ⇔ the pool figures are set; a probability only when shown (0009 d) | — |

`seq` is shared by predictions and forecast revisions of a market: a prediction given with a probability and its
revision carry the same `seq`; ACC-11 checks that the union is gap-free `1…last_seq`.

### 4.4 challenges

| Table | Cl. | Columns | Keys and constraints | Indexes |
|---|---|---|---|---|
| `challenge` | S | `id`, `community_id`, `policy_version`, `proposer_user_id`, `opponent_user_id`, `arbiter_user_id`, `arbiter_accepted`, `claim`, `yes_means`, `source_text`, `proposer_side`, `a`, `c`, `f`, `a_matched`, `terms_version`, two optional probabilities, `status challenge_status`, `accept_deadline`, `close_at`, `accepted_at`, `ended_at`, `last_event_at`, `next_due_at`, `created_at`, `terms_salt`, `screening_version` (0010 a) | PK `id`; `UNIQUE (community_id, id)`; parties distinct, arbiter ∉ parties; `next_due_at IS NULL` exactly when `ended_at` is set (0010 c, D89: no stranded escrow); `accept_deadline ≤ close_at`; `f`, `a_matched`, `accepted_at` set together; `1 ≤ f ≤ c`, `a_matched = floor(a·f/c) ≥ 1` (numeric expression); status-dependent nullness of `f`; triggers: transition table, `f`/`a_matched` immutable once set, immutable terms, deferred terminal check | `challenge_due_idx (next_due_at) WHERE status NOT IN (terminal…) AND next_due_at IS NOT NULL`; `(community_id, status)`; `(proposer_user_id)`; `(opponent_user_id)` |
| `challenge_cancel_consent` | F | `challenge_id`, `user_id`, `community_id`, `t` | PK `(challenge_id, user_id)` | — |

### 4.5 resolution

| Table | Cl. | Columns | Keys and constraints |
|---|---|---|---|
| `resolution` | F | `id`, `community_id`, `market_id` xor `challenge_id`, `proposer_user_id`, `outcome ∈ {YES, NO, INVALID}`, `event_time`, `t`, `window_ends_at` | `UNIQUE market_id`, `UNIQUE challenge_id` (one proposal per item); event time only for markets and not with `INVALID`; `window_ends_at > t` |
| `dispute` | S | `id`, `community_id`, `resolution_id`, `market_id` xor `challenge_id`, `status dispute_status`, `opened_at`, `decider_step`, `decider_user_id`, `decider_deadline`, `admin_round 0–2`, `vote_ends_at`, `agreement_deadline`, `decided_at` | `UNIQUE resolution_id/market_id/challenge_id`; `DECIDED ⇔ decided_at`; `VOTING ⇔ vote_ends_at AND step VOTE`; transitions `OPEN→VOTING→DECIDED`, `OPEN→DECIDED`; immutable once decided |
| `dispute_claim` | F, PD | `id`, `dispute_id`, `community_id`, `user_id`, `criterion`, `reason`, `t`, `erased_at` | `UNIQUE (dispute_id, user_id)` (one claim per participant) |
| `dispute_reviewer_claim` | F | admin claim of a review: `dispute_id`, `user_id`, `t`, `lapses_at` | index `(dispute_id, t)` |
| `challenge_decider_nomination` | F | `dispute_id`, `by_user_id`, `nominee_user_id`, `t` | nominee ≠ nominator |
| `dispute_vote` | F | `dispute_id`, `community_id`, `user_id`, `vote ∈ {YES, NO, INVALID}`, `t`, `salt` (0011 b) | PK `(dispute_id, user_id)`; `octet_length(salt) = 32` |
| `dispute_verdict` | F, PD | `dispute_id`, `decided_by_user_id` (`NULL` for a vote), `decision dispute_decision`, `outcome ∈ {YES, NO, INVALID}`, `event_time`, `reason`, `t`, `erased_at` | PK `dispute_id`; `decision = INVALID ⇔ outcome = INVALID` |
| `evidence_item` | F, PD | `id`, `community_id`, `resolution_id` xor `dispute_claim_id`, `added_by_user_id`, `kind evidence_kind`, `url` (`http(s)`, ≤ 2000), `note ≤ 2000`, `blob_key`, `mime_type ∈ {jpeg, png, webp}`, `byte_size ≤ 5 242 880`, `pixel_width/height ≤ 4096`, `content_hash`, `created_at`, `erased_at` | content present per kind unless erased; indexes on both parents |

Void transitions without a decision (M16, H15) write no verdict; the settlement records the `void_cause`.

### 4.6 ledger

| Table | Cl. | Columns | Keys and constraints | Indexes |
|---|---|---|---|---|
| `ledger_account` | S (balance only) | `id`, `kind account_kind`, `asset`, `user_id`, `community_id` (escrows), `market_id`, `challenge_id`, `withdrawal_id`, `balance bigint`, `created_at` | owner column per kind; escrows carry `(community_id, market_id/challenge_id)` → item; `balance ≥ 0` except `CHAIN_RESERVE ≤ 0`; starts at 0; only `entry_apply` may change `balance`; never deleted | partial unique: one `MEMBER` per user, one escrow per market / challenge, one `PENDING_WITHDRAWAL` per withdrawal, one row per singleton kind (`SUSPENSE_DEPOSIT`, `OPERATOR_EQUITY`, `GRANT_BUDGET`, `UNCLAIMED`, `OPERATOR_FEES`, `NETWORK_FEES`, `CHAIN_RESERVE`) |
| `posting` | F | `id`, `kind posting_kind`, `idempotency_key`, `asset`, `t`, `community_id` (escrow kinds), `market_id`, `challenge_id`, `prediction_id`, `correction_id`, `user_id`, `deposit_id`, `withdrawal_id`, `grant_id`, `obligation_id`, `yap_tx_id`, `actor_user_id`, `reason`, `created_txid xid8` | `UNIQUE idempotency_key`, `UNIQUE prediction_id/correction_id/grant_id/obligation_id/yap_tx_id`; partial unique per deposit (one credit, one suspense arrival, one return, one funding) and per withdrawal (one request, one fee waiver, one terminal); reference columns required/forbidden per kind; boundary kinds require `yap_tx_id`; deferred `posting_balanced` trigger (shape and facts, [accounting §4.1](accounting-invariants.md#41-rules-for-every-posting)) | `(market_id)`, `(challenge_id)` partial; `(user_id, t)` |
| `entry` | F | `posting_id`, `account_id`, `amount ≠ 0` | PK `(posting_id, account_id)`; triggers `entry_same_tx`, `entry_apply`, deferred `entry_escrow_terminal` | `(account_id)` |
| `settlement` | F | see [accounting §5.4](accounting-invariants.md#54-settlement-row) | `UNIQUE market_id`, `UNIQUE challenge_id`, `UNIQUE posting_id`; kind ↔ reason ↔ outcome; `void_cause` iff `CANCELLED`; `scored` iff not event void and a market; totals add up; posting iff `total > 0` | — |
| `settlement_line` | F | `settlement_id`, `user_id`, `side`, `stake_total`, `eligible_stake`, `payout`, `residual_share 0/1`, `late_refund`, `amount` | PK `(settlement_id, user_id)`; `amount = payout + late_refund`; `stake_total = eligible_stake + late_refund` | — |
| `correction` | F | `id`, `user_id`, `amount ≥ 1`, `reason 20–4000`, `incident_ref`, `community_id`, `market_id`, `challenge_id` (the item concerned, optional), `created_by_user_id`, `approved_by_user_id`, `t` | approver ≠ creator; item ⇒ community | — |

### 4.6a wallet (yapbet_app)

| Table | Cl. | Columns | Keys and constraints | Indexes |
|---|---|---|---|---|
| `deposit_code` | S | `id`, `user_id`, `code` (16 base32 chars = 10 random bytes), `created_at`, `revoked_at` | `UNIQUE code`; one active code per user (partial unique); immutable except `revoked_at` | — |
| `withdrawal_address` | S, PD (label) | `id`, `user_id`, `address tyap_address`, `label ≤ 40`, `status address_status`, `created_at`, `verified_at`, `verified_by_yap_tx_id → chain_tx`, `revoked_at` | `UNIQUE (user_id, address)`; `VERIFIED` ⇔ verification fields; `REVOKED` ⇔ `revoked_at`; an address is `VERIFIED` for at most one user (partial unique) | — |
| `deposit` | S | `id`, `yap_tx_id → chain_tx` (`UNIQUE`), `purpose ∈ {MEMBER, GRANT_BUDGET, OPERATOR_FEES, OPERATOR_EQUITY}`, `status deposit_status`, `user_id`, `deposit_code_id`, `attributed_by_user_id`, `created_at`, `updated_at` | amount is read from `chain_tx` (never copied); insert only for an inbound transfer from outside R; transitions DEP (`SEEN → CREDITED/SUSPENSE`, `SUSPENSE → CREDITED/RETURNED`); final states immutable; deferred: status ⇔ postings | `(user_id)` partial |
| `withdrawal` | S | `id`, `user_id`, `address_id`, `address`, `gross`, `fee_reserved`, `net ≥ 1`, `fee_waived`, `status withdrawal_status`, `requested_at`, `cooling_off_until`, `approved_at`, `sent_at`, `final_at`, `rejected_at`, `reject_reason` (API `end_reason`), `cancel_requested_at`, `cancel_reason`, staff review (SEC-W7, revision 0004): `review_required`, `review_decision ∈ {APPROVED, REJECTED}`, `reviewed_by_user_id`, `reviewed_at` | `gross = net + fee_reserved`, or `gross = net` when `fee_waived` (WD-6, operator-reserved fee); FK `(address_id, user_id, address)` → the member's own address; transitions of state machines §11.2: a cancel after `APPROVED` needs the obligation `CANCELLED` (→ `REJECTED`) or `CANCEL_REQUESTED` (→ `CANCEL_PENDING_PROOF`); the cancellation request is recorded once; amounts immutable; staff review: a review is required or decided only before approval, never dropped, decided once by an active staff member other than the member, recorded with reviewer and time; with `review_required` the statuses `APPROVED` onwards need `review_decision = APPROVED`, and a `REJECTED` review ends the withdrawal `REJECTED` with `reject_reason = STAFF_REJECTED`; deferred: pending account = gross (+ waived reserve) while open, 0 when terminal, `FINAL`/`REJECTED` ⇔ terminal posting | `(user_id, requested_at)`; open withdrawals |
| `grant_policy` | F | `version`, `grant_amount` (default 100 YAP), `per_inviter_cap` (default 20), `daily_cap` (default 20 grants per UTC day = 2 000 YAP), `paused`, `created_by_user_id`, `created_at` | PK `version`; the latest version is the current policy | — |
| `welcome_grant` | S | `id`, `user_id` (`UNIQUE`), `invitation_id` (no FK: invitations are retention-deleted), `inviter_user_id`, `policy_version`, `amount`, `status grant_status`, `refusal_reason`, `t`, `credited_at` | one row per user; only `REFUSED → CREDITED` (budget refilled); deferred: `CREDITED` ⇔ `GRANT` posting; trigger `welcome_grant_caps` (`SECURITY DEFINER`): crediting takes the `GRANT_BUDGET` account lock and refuses a non-current or paused policy, the daily cap (UTC day of `credited_at`) and the per-inviter cap | `(inviter_user_id)`, `(credited_at)` partial (caps) |
| `chain_obligation` | S (immutable terms) | `id`, `key` (`obligation:{kind}:{ref}`, `UNIQUE`), `kind ∈ {WITHDRAWAL, DEPOSIT_RETURN, ANCHOR, RESERVE_TRANSFER}`, `sender → reserve_address`, `op ∈ {TRANSFER, BURN}`, `recipient`, `amount`, `max_fee`, `memo` 0–128 bytes (**empty** for every YapBet-signed transfer, [canonical formats §5.11](canonical-formats.md); obligations are matched by their stored attempt identifiers, never by memo; revision 0005), `withdrawal_id` (`UNIQUE`), `deposit_id`, `anchor_id`, `transfer_purpose ∈ {SWEEP_TO_COLD, TOP_UP_HOT, TOP_UP_ANCHOR, KEY_MIGRATION}`, `signed_offline` (cold sender), `created_by_user_id`, `created_at`; **`cancel_state obligation_cancel_state`**, `cancel_reason`, `cancel_requested_at`, `cancelled_at`, `cancel_actor_user_id` | one obligation per withdrawal; one open (not `CANCELLED`) return per deposit and anchor per period (partial unique); insert trigger: matches the approved withdrawal (net, address, `max_fee = fee_reserved`) or the suspense deposit (`amount + max_fee` = received); roles fit the purpose; a cold sender is always signed offline. Terms immutable (`forbid_column_change`); never deleted. `chain_obligation_cancel_guard`: `NONE → CANCEL_REQUESTED → CANCELLED` or `NONE → CANCELLED`; `CANCELLED` only when `obligation_exec_state_of()` is `NEVER_SIGNED`/`PROVEN_NOT_EXECUTED` (ACC-23); `CANCEL_REQUESTED` only when `SIGNED`/`HALTED`. The row is the **lock of record** shared with the gateway (`gateway_lock_obligation`, `obligation_signing_guard`) | — |
| `log_anchor` | F | `id`, `period` (`UNIQUE`), `root`, `heads jsonb`, `memo`, `created_at` | the obligation names it | — |
| `reserve_report` | F | `id`, `period` (`UNIQUE`), `reconciliation_id → invariant_check_run` (a `PASS`), `cut_height`, `body` (JCS), `liabilities_root`, `members_total` (Σ member accounts + escrows + pending withdrawals + `operator_equity:unclaimed`), `suspense_total`, `line_count` (real balance lines), `publication ∈ {MEMBERS, PUBLIC}`, `key_id`, `signature`, `created_at` | merged totals only (privacy PRV-Y13a); no report below 5 real lines; `PUBLIC` only at ≥ 10 (configurable cohort minimums, API PW-7/PW-8) | — |
| `reserve_report_line` | F | `report_id`, `user_id`, `available`, `locked`, `pending_withdrawal`, `leaf_hash` | PK `(report_id, user_id)` | — |

### 4.6b chain (yapbet_gateway; network identity by the owner)

| Table | Cl. | Columns | Keys and constraints | Indexes |
|---|---|---|---|---|
| `chain_network` | S (singleton) | `chain_id`, `genesis_hash`, `protocol_version`, `address_hrp = 'tyap'`, `min_fee`, `account_creation_fee`, `max_memo_bytes`, `max_tx_ttl_ms`, `second_node_threshold`, `gateway_fee_ceiling` (default 1 001 000 yip), `cursor_height`, `cursor_block_hash`, `cursor_updated_at` | `id = 1`; network identity immutable; cursor monotonic; the gateway may update only the cursor columns | — |
| `reserve_address` | S | `address`, `role ∈ {HOT, COLD, ANCHOR}`, `nonce_baseline`, `next_nonce`, `balance_cap`, `active_from`, `retired_at` | one active address per role; `next_nonce` monotonic (the gateway's nonce allocator, locked `FOR UPDATE`; a nonce below it is allocated only by re-binding a `CANCELLED` intent's nonce); registered with on-chain balance 0 or before its funding transaction (accounting §9.2) | — |
| `chain_tx` | F (+ set-once `second_node_confirmed_at`) | `yap_tx_id` (PK; YapChain `H_tag("YAP/txid/v1", tx_bytes)`), `cometbft_tx_hash` (`UNIQUE`; `SHA-256(tx_bytes)`), `height`, `tx_index`, `block_time_ms`, `op`, `sender`, `recipient`, `amount ≥ 1`, `fee`, `nonce`, `memo ≤ 128 bytes`, `observed_at`, `second_node_confirmed_at` | **executed (code 0) transactions in final blocks that touch R**; both identifiers 32 bytes (hex renderings lower-case; CometBFT's upper-case hex decoded before use); `UNIQUE (sender, nonce)`, `UNIQUE (height, tx_index)`; insert trigger: sender or recipient ∈ R | `(height)` |
| `chain_intent` | S | `id`, `obligation_id` (`UNIQUE`), `sender`, `nonce`, `status intent_status`, `final_yap_tx_id → chain_tx` (`UNIQUE`), `halted_reason`, `created_at`, `updated_at` | **one live intent per `(sender, nonce)`** (partial unique, `CANCELLED` excluded); insert takes the obligation lock and refuses a cancelled or frozen obligation (`obligation_signing_guard`); the nonce is `next_nonce` or a `CANCELLED` intent's nonce (no gap); **deferred `chain_intent_has_attempt`: an intent commits only with an attempt (no nonce hole)**; FK `(obligation_id, sender)`; obligation, sender, nonce bound once; transitions of state machines §11.3 (+ `SIGNED → FINAL`, any non-terminal → `HALTED`, `NOT_EXECUTED → CANCELLED` only after the obligation is `CANCELLED`); `NOT_EXECUTED` needs a proof on every attempt; `FINAL` needs an own attempt with that `yap_tx_id` at `(sender, nonce)` | open intents per sender |
| `chain_intent_attempt` | F (+ set-once proof) | `id`, `intent_id`, `attempt_no`, `yap_tx_id` (`UNIQUE`), `cometbft_tx_hash` (`UNIQUE`), `signed_bytes` (persisted before broadcast; **not readable by `yapbet_app`/`yapbet_readonly`**), `chain_id`, `fee`, `expires_at_ms`, `signed_at`, decoded `tx_sender`, `tx_nonce`, `tx_op`, `tx_recipient`, `tx_amount`, `tx_memo`, `verified_at`, `proof_height`, `proof_block_time_ms`, `proof_nonce`, `proven_at` | `UNIQUE (intent_id, attempt_no)`; `CHECK`: `cometbft_tx_hash = SHA-256(signed_bytes)`, `yap_tx_id = SHA-256(0x0b ‖ "YAP/txid/v1" ‖ signed_bytes)`; insert takes the obligation lock, refuses a cancelled/cancel-requested or frozen obligation, needs the intent `PLANNED`/`NOT_EXECUTED` and every earlier attempt proven; **gateway fee limits** (fee = `min_fee`, or `min_fee + account_creation_fee` for a transfer; ≤ `max_fee`; ≤ `gateway_fee_ceiling`); **decoded fields equal the obligation and the intent** (verification before the row exists, pinned interface R-3/R-5); `chain_id` = the network; proof: block time > `expires_at_ms`, `proof_nonce ≤ intent.nonce`, recorded once (a CheckTx `ERR_EXPIRED` is never a proof) | — |

Broadcast outcomes (accepted, "already known", timeouts) are operational telemetry (logs and metrics), not rows: the
only durable facts the protocol needs are the bound nonce, the exact signed bytes, the executed transaction and the
non-execution proof.

### 4.7 reputation, evidence log, moderation, audit, notifications, platform, privacy

| Table | Cl. | Columns | Keys and constraints | Indexes |
|---|---|---|---|---|
| `forecast_score` | F | [reputation §8.1](reputation.md#81-forecast_score-rows): `market_id`, `community_id`, `user_id`, `settlement_id`, `forecast_revision_id`, `probability`, `outcome_yes`, `brier_e4`, `names_hidden`, `settled_at`, `season`, `stake_free` | PK `(market_id, user_id)`; `UNIQUE forecast_revision_id`; `brier_e4 = (p − 100·o)²`; `season = YYYY-Qn` of `settled_at` (UTC); trigger REP-I7: `stake_free` ⇔ no prediction of the member with `t <` cutoff (event time, else close) | `(community_id, season, user_id)` |
| `signing_key` | S | the signing-key record of [canonical formats §3.4](canonical-formats.md#34-signing-keys-and-key-ids): `key_id` (64 hex), `purpose = LOG_SIGNING`, `algorithm = ED25519`, `public_key` (32 bytes), `activated_at`, `retired_at`, `compromised_since`, `introduced_by`; `created_at` | PK `key_id`; `UNIQUE public_key` (public keys only; private keys are files, SEC-K1); the published key set (§3.7) is built from these rows | — |
| `log_head` | S | `community_id`, `next_idx`, `head_hash`, `last_logged_at`, `updated_at` | PK `community_id`; `next_idx = 0 ⇔ head_hash IS NULL ⇔ last_logged_at IS NULL`; the next entry's `logged_at = greatest(clock_timestamp(), last_logged_at)` | — |
| `log_entry` | F | `community_id`, `idx`, `prev_idx` (generated), `entry_type` (one of the entry types of [canonical formats §6.3](canonical-formats.md#63-entry-types-and-payloads)), `source_id` (UUID of the fact the entry records; for `KEY_ROTATED` and `OPERATOR_NOTICE` a UUID generated for the event), `prev_hash`, `payload bytea` (the JCS bytes of the payload object; `payload_hash` = tagged hash of these bytes), `entry_hash`, `logged_at` (header `logged_at`, non-decreasing along the log) | PK `(community_id, idx)`; `UNIQUE (community_id, idx, entry_hash)`; `UNIQUE (community_id, entry_type, source_id)` (= state machines §9.2 `source_type`); **FK `(community_id, prev_idx, prev_hash) → (community_id, idx, entry_hash)`**: gap-free and hash-linked by the database | — |
| `private_leaf` | F | `market_id`, `seq`, `leaf_kind`, `source_id`, `community_id`, `leaf_hash`, `t` | PK `(market_id, seq, leaf_kind)`; `UNIQUE source_id` | — |
| `signed_head` | F | `community_id`, `idx`, `entry_hash`, `key_id`, `signature`, `signed_at` | PK `(community_id, idx, key_id)`: one head per index and key, so the same entry can be re-signed with a new key after a key compromise ([canonical formats §3.6](canonical-formats.md#36-compromise-and-loss)); FK to the exact log entry and hash, so a second `entry_hash` for an index is impossible | — |
| `receipt` | F | `id`, `community_id`, `user_id`, `receipt_type`, `source_id`, `body`, `key_id`, `signature`, `created_at` | `UNIQUE (user_id, receipt_type, source_id)` | `(user_id, community_id, created_at)` |
| `report` | S, PD | `id`, `community_id`, `reporter_user_id`, `target_type`, `target_id`, `category`, `details`, `status`, `created_at`, `handled_by_user_id`, `handled_at` | `OPEN ⇔ handled_at IS NULL` | `(community_id, created_at) WHERE status = 'OPEN'` |
| `moderation_action` | F | `id`, `community_id`, `actor_user_id`, `action`, `target_type`, `target_id`, `report_id`, `reason`, `t` | — | — |
| `hidden_content` | F | `target_type`, `target_id`, `community_id`, `moderation_action_id`, `hidden_at` | PK `(target_type, target_id)` | — |
| `review_request` | S, PD | SEC-MO6: `submitter_user_id`, `item_type`, `payload jsonb`, `matched_categories`, `status`, `expires_at`, `decided_at`, `decided_by_user_id`, and since 0009/0010 the screening version, the created `market_id` or `challenge_id`, author-facing reasons | `PENDING ⇔ decided_at IS NULL`; `APPROVED` iff a market or challenge was created (0010 b) | — |
| `audit_event` | F (prefix-pruned) | SEC-AL1: `seq`, `at`, `actor_kind`, `actor_id`, `action`, `target_type`, `target_id`, `community_id`, `request_id`, `ip_hash`, `user_agent_summary`, `reason`, `case_id`, `details`, `prev_hash`, `entry_hash` | PK `seq`; `UNIQUE entry_hash`; system actor ⇔ no actor id. Chain verified by `invariant_check` (no FK, because pruning removes a prefix) | `(at)`, `(actor_id, at)` |
| `audit_checkpoint` | F | `pruned_until_seq`, `entry_hash`, `pruned_at` | PK `pruned_until_seq` | — |
| `csp_report` | E | `id`, `received_at`, `directive`, `blocked_uri` | — | — |
| `outbox_message` | E, PD | `id`, `dedupe_key`, `channel ∈ {EMAIL, IN_APP}`, `user_id`, `template`, `payload`, `created_at`, `available_at`, `attempts`, `last_error`, `sent_at`, `dead_at` | `UNIQUE dedupe_key`; not both sent and dead | `(available_at) WHERE sent_at IS NULL AND dead_at IS NULL` |
| `notification` | E | `id`, `user_id`, `community_id`, `kind`, `payload`, `dedupe_key`, `created_at`, `read_at` | `UNIQUE dedupe_key` | `(user_id, created_at DESC)` |
| `idempotency_record` | E | §9 | PK `(user_id, key)` | `(expires_at)` |
| `job_item_failure` | E | `item_type`, `item_id`, `attempts`, `first_failed_at`, `last_failed_at`, `last_error`, `next_attempt_at`, `quarantined_at` | PK `(item_type, item_id)` | — |
| `system_flag` | S | `name ∈ {settlement_frozen, withdrawals_frozen, exposure_frozen}`, `active`, `reason`, `cause ∈ {INVARIANT, RESERVE_SHORTFALL, RECONCILE_STALLED, MANUAL}`, `set_at`, `set_by` | PK `name`; trigger: `yapbet_gateway` may raise; it may lift only a `RECONCILE_STALLED` freeze, and only when the latest `RESERVE` run is a `PASS` started after the freeze; it never changes the cause of another active freeze | — |
| `worker_heartbeat` | S | `worker_id`, `started_at`, `beat_at` | PK `worker_id` | — |
| `invariant_check_run` | F | `id`, `kind ∈ {INVARIANT, RESERVE}`, `started_at`, `finished_at`, `ok`, `failures jsonb`, `cut_height`, `chain_balance`, `mirror_balance`, `result reconcile_result`, `explained_low`, `explained_high`, `run_trigger ∈ {SCHEDULED, EVENT, MANUAL}` (revision 0005; only `SCHEDULED` reserve runs count towards the escalation K) | `RESERVE` runs always carry `result`; `ok` = true/NULL/false for `PASS`/`INCONCLUSIVE`/`SHORTFALL`,`SURPLUS`; `PASS` ⇒ chain = mirror = both bounds; `SHORTFALL` ⇒ chain < low or listed failures; `SURPLUS` ⇒ chain > bounded high; trigger: the gateway writes `RESERVE` runs, the app `INVARIANT` runs | — |
| `data_export` | E, PD | `id`, `user_id`, `community_id`, `status`, `requested_at`, `ready_at`, `expires_at`, `blob_key`, `bundle_sha256` | `READY ⇔ blob_key and ready_at` | — |
| `deletion_request` | S | `user_id`, `requested_at`, `phase ∈ {CLOSING, PENDING}`, `remainder_handling ∈ {WITHDRAW, KEEP_CLAIMABLE, FORFEIT}`, `forfeit_acknowledged_at`, `grace_started_at`, `effective_at = grace_started_at + 7 d`, `cancelled_at`, `executed_at` | PK `user_id`; `PENDING` ⇔ grace started; `FORFEIT` needs the acknowledgement; executed only from `PENDING`; not both cancelled and executed (privacy PRV-DL2) | — |
| `unclaimed_claim_record` | S | `user_id` (tombstone), `claim_code_hmac`, `email_hmac`, `claim_key_version`, `created_at`, `claimed_at` | PK `user_id`; `KEEP_CLAIMABLE` only (PRV-DB2, privacy §5 row 39); deleted by maintenance after the claim or the owner's decision | — |
| `deletion_journal` | E | `id`, `kind`, `subject_id`, `executed_at` | — | `(executed_at)` |
| `community_closure_record` | S | `community_id` (no FK; outlives the community), `closed_at`, `deleted_at`, `final_head_idx`, `final_head_hash` | PK `community_id` | — |

## 5. Privileges and append-only enforcement

### 5.1 Roles

| Role | Login | Used by | Rights |
|---|---|---|---|
| `yapbet_owner` | no (migrations `SET ROLE` to it) | `migrate` one-shot during deployment (SEC-DB1) | owns schema and all objects; DDL |
| `yapbet_app` | via a login role that is a member | `api`, `worker` | `SELECT` everywhere; class grants below; `EXECUTE ledger_lock_accounts`, `yb_now`; no DDL, no `TRUNCATE` |
| `yapbet_gateway` | via a login role used only by the chain gateway process (own OS user, own credentials) | `chain_watcher`, `gateway_outbox`, `reserve_reconcile` | `SELECT` on the chain, wallet and ledger tables it needs (no identity, community or content tables); `INSERT` on `chain_tx`, `chain_intent`, `chain_intent_attempt`, `invariant_check_run` (`RESERVE`); column `UPDATE` on intent status, attempt proofs, `chain_tx.second_node_confirmed_at`, the cursor, `reserve_address.next_nonce`; raise `system_flag` (lift only a `RECONCILE_STALLED` freeze after a `PASS`); `EXECUTE` `gateway_lock_obligation`, `obligation_signing_guard`. **No** ledger, wallet or obligation writes |
| `yapbet_maintenance` | via a login role | `retention` and account-deletion steps of the worker (separate connection pool), restore tooling | `SELECT`; `UPDATE` on personal-data columns only (column grants); `DELETE` on retention tables; no ledger writes |
| `yapbet_readonly` | via a login role | support queries, exports of the restore drill | `SELECT` |
| backup, exporter | created by operations ([deployment and operations](deployment-and-operations.md)) | pgBackRest, `pg_monitor` | outside this DDL |

`REVOKE ALL … FROM PUBLIC` on the schema, tables and functions.

### 5.2 Grant classes for `yapbet_app`

| Class | Tables | Grant |
|---|---|---|
| Fact / insert-only | `community_policy`, `invitation_use`, `membership_cmid`, `market_rules`, `market_position`, `prediction`, `forecast_revision`, `challenge_cancel_consent`, `resolution`, `dispute_claim`, `dispute_reviewer_claim`, `challenge_decider_nomination`, `dispute_vote`, `dispute_verdict`, `evidence_item`, `correction`, `entry`, `settlement`, `settlement_line`, `forecast_score`, `log_entry`, `private_leaf`, `signed_head`, `receipt`, `moderation_action`, `hidden_content`, `audit_event`, `audit_checkpoint`, `invariant_check_run` (`INVARIANT`), `csp_report`, `deletion_journal`, `chain_obligation` (plus column `UPDATE` of its cancellation columns only), `grant_policy`, `log_anchor`, `reserve_report`, `reserve_report_line` | `INSERT` |
| Fact, column-restricted | `posting` (all columns except `created_txid`), `ledger_account` (all except `balance`) | `INSERT (columns)`; **no `UPDATE`** on `ledger_account` at all |
| State | `app_user`, `staff_grant`, `community`, `membership`, `invitation`, `market`, `challenge`, `dispute`, `market_comment`, `log_head`, `report`, `review_request`, `outbox_message`, `notification`, `job_item_failure`, `system_flag`, `data_export`, `deletion_request`, `passkey_credential`, `user_session`, `login_request`, `webauthn_challenge`, `rate_counter`, `ip_hash_key`, `worker_heartbeat`, `community_closure_record`, `market_published_aggregate`, `deposit_code`, `withdrawal_address`, `deposit`, `withdrawal`, `welcome_grant`, `unclaimed_claim_record` | `INSERT, UPDATE` |
| Chain (gateway-owned) | `chain_tx`, `chain_intent`, `chain_intent_attempt`; `chain_network`, `reserve_address` (owner) | `SELECT` only, and on `chain_intent_attempt` every column **except `signed_bytes`** |
| Ephemeral | `idempotency_record`, `job_item_failure`, `market_published_aggregate`, `challenge_block`, `webauthn_challenge`, `passkey_credential` | `+ DELETE` |

Locking a row with `SELECT … FOR UPDATE/SHARE` requires `UPDATE` privilege. `yapbet_app` has none on
`ledger_account`, so account locks are taken through `ledger_lock_accounts(uuid[])` (`SECURITY DEFINER`), which
locks the given accounts `ORDER BY id` — the lock order of state machines §8.1 step 4 is therefore implemented in one
place.

**Decision: the application cannot read signed transaction bytes.** It never needs them (the gateway alone
broadcasts), and keeping them out of the internet-facing process's reach removes one way to replay a not-yet-final
attempt outside the gateway's queue discipline. Reading them would not let the application create a payment —
identical bytes are idempotent and an expired window never reopens — so this is defence in depth, not the
exactly-once guarantee itself. `yapbet_readonly` and `yapbet_maintenance` are excluded the same way.

### 5.3 Triggers

| Trigger | Tables | Guarantees |
|---|---|---|
| `forbid_fact_mutation` (row, `BEFORE UPDATE OR DELETE`; statement, `BEFORE TRUNCATE`) | every fact table | no role, including the owner and superusers acting through SQL, can update, delete or truncate facts. Exceptions: `yapbet_maintenance` may set personal-data columns to `NULL` and set `erased_at` (and nothing else, checked column by column); `DELETE` by `yapbet_maintenance` on tables created with the `retention` argument (`audit_event`, `invitation_use`); `DELETE` by the owner when `SET yapbet.purge_community = '<community id>'` matches the row (end-of-retention purge, PRV-CC3). Tables created with the `ledger` argument (`posting`, `entry`, `correction`, `grant_policy`, `log_anchor`, `reserve_report`, `reserve_report_line`, and `DELETE` on `deposit`, `withdrawal`, `welcome_grant`, `withdrawal_address`, `deposit_code`, `reserve_address`, `chain_network`, `chain_obligation`) are never updated or deleted — **not even by a community purge** (§11) |
| `forbid_column_change` | `community`, `membership`, `market`, `challenge`, `dispute` | identity and rule columns never change |
| `market_transition`, `challenge_transition`, `dispute_transition` | state tables | only transitions of the state machines; terminal states final; `last_seq`, `last_event_at` monotonic; challenge `F`, `A` set once |
| `market_terminal_check`, `challenge_terminal_check` (deferred) | `market`, `challenge` | at commit: terminal ⇒ escrow = 0; `SETTLED` ⇔ settlement row |
| `posting_balanced` (deferred) | `posting` | at commit: Σ = 0, ≥ 2 entries, shape per kind, accounts belong to the posting's item/member/withdrawal, and amounts equal the facts (executed transaction, deposit, withdrawal, obligation + `FINAL` intent, grant, correction) — [accounting §4.1](accounting-invariants.md#41-rules-for-every-posting) |
| `deposit_status_check`, `withdrawal_status_check`, `welcome_grant_status_check` (deferred) | wallet tables | at commit, on the row as it is then: status ⇔ ledger postings; open withdrawal (incl. `CANCEL_PENDING_PROOF`) ⇒ pending = gross (+ waived fee reserve) |
| `deposit_guard`, `withdrawal_transition`, `welcome_grant_guard`, `welcome_grant_caps`, `chain_obligation_guard`, `chain_obligation_immutable`, `chain_obligation_cancel` | wallet tables | inbound-only deposits, transitions of state machines §11 (cancellation tied to the obligation's cancel state; staff review of withdrawals decided once by staff before approval), grant caps under the budget lock, obligations that match their withdrawal/deposit and roles, immutable terms, no release from an ambiguous obligation (ACC-23) |
| `chain_tx_guard`, `chain_intent_guard`, `chain_intent_has_attempt` (deferred), `chain_attempt_guard`, `chain_network_cursor`, `reserve_address_nonce` | chain tables | observations touch R and are immutable; nonce bound once, never skipped, never committed without an attempt; signing only for live, unfrozen obligations under the obligation lock; fee limits and decoded-bytes verification; same-nonce re-signing only after proofs; final tx is an own attempt; cursor and nonce allocator monotonic |
| `system_flag_guard`, `invariant_check_run_writer` | platform | the gateway may raise a freeze and lift only a `RECONCILE_STALLED` one after a `PASS`; each role writes only its kind of run |
| `forecast_revision_stake_free`, `forecast_score_stake_free` | reputation | stake-free revisions only without a position; REP-I7 |
| `entry_same_tx` | `entry` | entries only in the posting's own transaction |
| `entry_apply` (`SECURITY DEFINER`) | `entry` | applies the amount to `ledger_account.balance`; the balance `CHECK` rejects negatives immediately (ACC-4) |
| `entry_escrow_terminal` (deferred) | `entry` | at commit: no YAP remains in the escrow of a terminal item or the pending account of a terminal withdrawal |
| `ledger_account_guard` | `ledger_account` | starts at 0; only `balance` changes and only from `entry_apply`; never deleted |
| `membership_not_staff` | `membership` | staff cannot be members |

What the triggers do **not** cover: a superuser can disable triggers (`ALTER TABLE … DISABLE TRIGGER`) or edit data
files; operator database access is outside the application (privacy notice). Tamper evidence for that case comes
from signed log heads held by members and the signed audit heads (SEC-AL4), not from the database.

## 6. Transactions per operation

Every API state change and every job item is **one** transaction, `READ COMMITTED`, locks in the §7 order, with
the idempotency record (API only) and outbox/notification rows written in the same transaction. Locks marked "—"
are not taken.

| Operation | Locks (in order) | Inserts / updates | Ledger | Log |
|---|---|---|---|---|
| Sign-up / login / session ops | rate counter; `login_request` row (`UPDATE … WHERE consumed_at IS NULL`) | user, session, audit | — | — |
| Sign-up completion | rate counter; `login_request` | user, session, member account (`MEMBER`), deposit code | — | — |
| Create community | — (new rows) | community, policy v1, membership (OWNER), cmid, log head | — (no YAP moves, REQ-C4) | `COMMUNITY_CREATED` + join entry |
| Join by invitation (SEC-I5) | community `FOR UPDATE`; invitation `FOR UPDATE` | membership (create/reactivate), cmid, `invitation.uses + 1`, invitation_use | — | `MEMBER_JOINED` |
| Welcome grant (first join by invitation, state machines §11.4) | `GRANT_BUDGET` + member account (ascending id) — the budget account lock serialises all grants, so per-inviter and daily caps are counted consistently | `welcome_grant` (`CREDITED` or `REFUSED`) | `GRANT` (key `grant:{user_id}`) when credited | — |
| Policy / role change, leave, remove | community `FOR UPDATE` (If-Match on `community.version`) | new policy row or membership update, `community.version + 1` | — | yes |
| Create market (M1/M2) | community `FOR SHARE` | market, rules v1, escrow account | — | `MARKET_OPENED` (M1 only) |
| Consent / decline (M3/M4) | community `FOR SHARE`; market | status | — | `MARKET_OPENED` on consent |
| Place prediction (P1) | community `FOR SHARE`; market `FOR UPDATE`; membership `FOR SHARE`; member + escrow accounts; log head | `advance`; `last_seq + 1`, `last_event_at`; position (first time); prediction; revision (if probability); receipt | `STAKE` | `PREDICTION_ACCEPTED`, or a `private_leaf` (names hidden) — log head not locked then |
| Revise forecast (P2) | community `FOR SHARE`; market; log head (Open only) | revision; receipt | — | `FORECAST_REVISED` or leaf |
| Close (M5, via `advance`) | community; market; log head | status, commitment C3 | — | `MARKET_CLOSED` |
| Propose (M9) / dispute (M11, M13) / claim / vote | community; market; memberships (eligibility); log head | resolution + evidence / dispute + claim / reviewer claim / vote | — | yes |
| Settle (M6–M8, M10, M12, M14–M16) | community; market; memberships; escrow + member accounts (ascending id); log head | `settle()`; settlement, lines, scores, status, receipts, outbox | `SETTLEMENT` or `REFUND` (one) | `MARKET_SETTLED` (+ `DISPUTE_DECIDED`) |
| Create challenge (H1) | community `FOR SHARE`; proposer account; log head | challenge, escrow account | `CHALLENGE_LOCK` | `CHALLENGE_CREATED` |
| Accept (H2) | community; challenge; memberships; accounts; log head | `f`, `a_matched`, status | `CHALLENGE_ACCEPT` (+ `CHALLENGE_RELEASE`) | `CHALLENGE_ACCEPTED` |
| Decline / withdraw / expire (H3–H5) | community; challenge; accounts; log head | status | `CHALLENGE_RELEASE` | yes |
| Mutual cancel (H6) | community; challenge; accounts; log head | consent; status when both | `REFUND` when both | `CHALLENGE_CANCELLED` |
| Challenge settle (H9–H11, H14, H15) | as market settle | settlement, lines, status | `SETTLEMENT`/`REFUND` | yes |
| Moderation removal | community; item; accounts; log head | moderation action, hidden content, void settlement | `REFUND` | `MODERATION_ACTION`, settled entry |
| Operator correction | community `FOR SHARE` (if it concerns an item); `OPERATOR_EQUITY` + member account; log head | correction | `CORRECTION` | correction entry (item corrections) |
| Deposit ingestion (worker, per executed inbound `chain_tx` in block order) | deposit row (insert; `UNIQUE (yap_tx_id)` decides between racing workers); accounts | deposit | arrival kind of [accounting §4.4](accounting-invariants.md#44-deposit-attribution); verifies a withdrawal address on the first deposit from it | — |
| Suspense attribution / return (staff) | deposit `FOR UPDATE`; accounts | deposit status; `chain_obligation` (return) | `DEPOSIT_CREDIT` (attribution) at once; `DEPOSIT_RETURN` at `FINAL` | — |
| Withdrawal request (step-up) | member account (+ `OPERATOR_FEES` for a waived fee, ascending id); then the new pending account | withdrawal, pending account | `WITHDRAWAL_REQUEST` (+ `FEE_WAIVER` for the final withdrawal of a `CLOSING` account, WD-6) | — |
| Withdrawal approval | withdrawal `FOR UPDATE`; read `withdrawals_frozen` under it | status `APPROVED`, `chain_obligation` | — | — |
| Withdrawal cancel / staff reject / address revocation / `FEE_INCREASED` | withdrawal `FOR UPDATE`; its obligation `FOR UPDATE` (the gateway's lock of record); accounts | no obligation or `NEVER_SIGNED`/`PROVEN_NOT_EXECUTED`: obligation `CANCELLED`, status `REJECTED`; a signed attempt may execute: obligation `CANCEL_REQUESTED`, status `CANCEL_PENDING_PROOF` (state machines §11.2) | `WITHDRAWAL_REJECT` only in the first case | — |
| Cancellation completion (worker `chain_ingest`, after the proof) | withdrawal; obligation; accounts | obligation `CANCELLED`, status `REJECTED` (or return cancelled; deposit stays `SUSPENSE`) | `WITHDRAWAL_REJECT` | — |
| Gateway G1–G3: allocate, sign, verify, persist (role `yapbet_gateway`) | obligation via `gateway_lock_obligation`; `reserve_address` `FOR UPDATE` | intent + attempt in **one** transaction (no nonce hole); then journal append + fsync and broadcast outside any transaction, each broadcast after a re-check of `cancel_state` under the obligation lock; observations: `chain_tx`, intent status, proofs, cursor (one transaction per block) | — | — |
| Withdrawal finalisation (worker, after intent `FINAL`) | withdrawal `FOR UPDATE`; accounts | status `SENT → FINAL` | `WITHDRAWAL_FINAL` | — |
| Anchor (daily) | — | `log_anchor`, `chain_obligation` | `ANCHOR_FEE` at `FINAL` | — |
| Account deletion: request, grace start, `FORFEIT` | deletion request; member account (+ `UNCLAIMED`) | `deletion_request` (`CLOSING`; `PENDING` with `grace_started_at`, `effective_at`; deposit code revoked, sessions revoked); claim record for `KEEP_CLAIMABLE` | `UNCLAIMED_SWEEP` only for an acknowledged `FORFEIT` at grace start ([accounting §10](accounting-invariants.md#10-account-deletion-and-unclaimed-balances)) | — |
| Community closure | community `FOR UPDATE` | `closed_at`; invitations revoked | — | `COMMUNITY_CLOSED` |
| Account deletion execution | community `FOR UPDATE` per community the user owns (ownership transfer), then per item as needed | tombstone `app_user`, memberships `LEFT`, deletion journal | — | membership entries |

A transaction never locks two markets or challenges (state machines §8.1). Consequences: community closure only
sets `closed_at`; each open item is voided (`COMMUNITY_CLOSED`) by `advance` in its own transaction (§8.2).
Account deletion is a closing workflow (privacy PRV-DL2): at the request the user's `OPEN` challenge offers are
withdrawn or declined, one per transaction; accepted items settle normally while the request is `CLOSING`; the grace
period starts (`PENDING`, deposit code and sessions revoked) when nothing is locked or pending; execution writes the
tombstone.

## 7. Isolation and locking

**Isolation:** `READ COMMITTED` for every business transaction (role default). Correctness comes from explicit row
locks plus re-reading state **after** the lock (`advance` then guards). Exceptions: `invariant_check`, exports and the
restore drill use `REPEATABLE READ READ ONLY` for one consistent snapshot. `SERIALIZABLE` is not used: the lock
discipline already serialises everything that matters and serialization failures would add retries without adding
guarantees.

**Lock order** (state machines §8.1, implemented exactly; this document adds steps 0 and 6):

| Step | Lock | Statement | Notes |
|---|---|---|---|
| 0 | rate counters | `INSERT … ON CONFLICT DO UPDATE … RETURNING count` | first, so a rate-limited request takes no other lock (gap: not in §8.1) |
| 1 | `community` | `SELECT … FOR SHARE` (`FOR UPDATE` for policy, role, membership, closure) | |
| 2 | item | `SELECT … FROM market/challenge WHERE id = $1 FOR UPDATE` | then `t := greatest(yb_now(), last_event_at)`, `advance`, guards; `dispute` rows are changed only under this lock and are not locked separately |
| 3 | `membership` | `SELECT … FOR SHARE … ORDER BY user_id` | only rows needed for eligibility |
| 4 | ledger accounts | `SELECT * FROM ledger_lock_accounts($ids)` | ascending `id`, one call with all accounts of the transaction |
| 5 | `log_head` | `SELECT … FOR UPDATE` | last; `next_idx`, `head_hash`, `last_logged_at` updated with the entry insert |
| 6 | `idempotency_record` | `INSERT` | unique-index wait only; last so it cannot participate in a cycle |

Rules: no lock is taken out of order, including by triggers (`entry_apply` updates accounts already locked in step 4);
`lock_timeout = 5s` and `statement_timeout = 15s` for API transactions (`60s` for the worker); a `40P01` deadlock or
`55P03` lock timeout is retried once by the API with the same idempotency key, then returned as `503 SERVICE_UNAVAILABLE`
(retryable, nothing committed; [API §3.3](api.md#33-error-codes)); deadlocks are treated as bugs and alerted (T-CONC-09 asserts none occur).

**Advisory locks** (session level, `pg_try_advisory_lock(hashtext('yapbet:job:<name>'))`) make `invariant_check`,
`signed_heads`, `retention`, `hidden_aggregates` and `season_finalise` singletons across worker instances. They are
never taken inside business transactions.

## 8. Background jobs, failure and recovery

### 8.1 Worker loop

Technical and scheduled work that is not tied to a domain row's `next_due_at` uses the generic `job` table (added in
M1.1): one row per due item with a unique `dedupe_key`, leased with `FOR UPDATE SKIP LOCKED` (`lease_owner`,
`leased_until`), retried with backoff and quarantined through `job_item_failure` (`item_type = 'JOB'`). Domain items
(markets, challenges) keep using `next_due_at` (§8.2).

One `worker` process in the alpha ([deployment and operations](deployment-and-operations.md)); every job is safe
with more. The loop: every 30 s (and at start) run `advance_due`; continuously run `outbox_dispatch`; run scheduled
jobs (`invariant_check` hourly and at start, `signed_heads` daily and after close/settle, `hidden_aggregates` every
30 min, `retention` daily, `season_finalise` per [reputation](reputation.md)) under their advisory lock; write
`worker_heartbeat` every 30 s. Each job item is its own transaction; a job never holds a transaction open across
items or across network calls.

Chain-facing jobs ([state machines §10](domain-state-machines.md#10-background-jobs)):

| Job | Process / role | Transaction unit | Notes |
|---|---|---|---|
| `chain_watcher` | gateway / `yapbet_gateway` | one block: insert every executed transaction touching R (`chain_tx`), set intents `FINAL` whose `yap_tx_id` it contains, advance the cursor | reads only the own full node; a block whose amounts exceed `BIGINT` stops the watcher ([accounting §3.5](accounting-invariants.md#35-units-and-limits-fail-closed)) |
| `chain_ingest` | worker / `yapbet_app` | one `chain_tx` (block order): deposit row + arrival posting; or a withdrawal/return/anchor/transfer finalisation posting for an intent that became `FINAL` | idempotent by `UNIQUE (yap_tx_id)` and posting keys |
| `gateway_outbox` | gateway / `yapbet_gateway` | recovery (journal ↔ database) before any allocation; G1–G3 allocate + sign + verify + persist (one commit) → G4 journal fsync (no transaction) → G5 lock-check-broadcast → record status (commit) | holds the obligation lock across local signing (offline CLI, bounded), never across a call to a remote node; reads `cancel_state` and the freezes under that lock (the insert triggers re-check them) |
| `reserve_reconcile` | gateway / `yapbet_gateway` | one `REPEATABLE READ` snapshot + one insert ([accounting §9.4](accounting-invariants.md#94-reconciliation-procedure-reserve_reconcile)) | raises freezes on mismatch |
| `anchor`, `reserve_report` | worker / `yapbet_app` | one period | create the obligation / the signed report and its lines at a `PASS` cut; the report carries merged totals `members` and `suspense`, `line_count` and `publication` (`MEMBERS` at ≥ 5 real lines, `PUBLIC` at ≥ 10; below 5 nothing is issued; privacy PRV-Y13a) |

Wiring in M1.2: `yapbet-worker` runs `chain_ingest` and the withdrawal steps (approve due, `SENT`, `WITHDRAWAL_FINAL`,
cancellation completion, reserve-transfer fees) at start and every `YAPBET_CHAIN_POLL_SECONDS` (default 5 s), and
`invariant_check` at start and every `YAPBET_INVARIANT_INTERVAL_SECONDS` (default 1 h) under the session advisory lock
`yapbet:job:invariant_check` (`run_trigger = SCHEDULED`); each is a guarded step followed by a heartbeat when one is
due. `yapbet-gateway serve` runs, per poll: the watcher, the second-node confirmation (DEP-4, when configured), the
service tick, and the reconciliation — `SCHEDULED` at start and every 10 min, `EVENT` after reserve activity or a
foreign transaction once the application has ingested up to the cursor ([contracts §15](m1.2-integration-contracts.md#15-integration-m12-integration-agent)).

Wiring in M1.5 ([M1.5 contracts §12](m1.5-integration-contracts.md#12-integration-step-i-responsibilities)): the
ingestion resolves deposit codes through the sealed lookup (`YAPBET_DEPOSIT_CODE_KEY_FILE`) and, like the withdrawal
steps (now also the SEC-W7 anomaly flags and the SEC-W5 completion of cancellations to revoked addresses), issues the
signed account receipts with the application log-signing key; every `YAPBET_WORKER_POLL_SECONDS` the account
lifecycle step applies due operator email reassignments (SEC-R3) and ends suspensions; `signed_heads` runs at start
and every `YAPBET_SIGNED_HEADS_INTERVAL_SECONDS` (default 24 h) under `yapbet:job:signed_heads` and re-signs a missing
head through `evidence.log.sign_missing_head`; the maintenance-role `retention` step (every
`YAPBET_RETENTION_INTERVAL_SECONDS`, `yapbet:job:retention`) purges idempotency records, the authentication tables,
ended invitations with the D57 exception, rate counters past the longest window + 48 h and outbox messages finished
more than 30 days ago, each part in its own transaction.

The state machines list `chain_watcher` as "credit deposits"; with the role split the gateway records the
observation and the application's `chain_ingest` writes the posting a few seconds later (reconciliation treats the
gap as an incomplete cut, never as a mismatch).

### 8.2 `advance_due`

```sql
-- 1. candidates (no locks; cheap thanks to the partial index market_due_idx)
SELECT m.id, m.community_id FROM market m
 WHERE m.status NOT IN ('SETTLED','REJECTED')
   AND (m.next_due_at <= yb_now()
        OR m.community_id IN (SELECT id FROM community WHERE closed_at IS NOT NULL))
   AND NOT EXISTS (SELECT 1 FROM job_item_failure f
                    WHERE f.item_type = 'MARKET' AND f.item_id = m.id
                      AND (f.quarantined_at IS NOT NULL OR f.next_attempt_at > yb_now()))
 ORDER BY m.next_due_at NULLS FIRST LIMIT 50;          -- the same for challenge
-- 2. per candidate, one transaction, lock order kept:
SELECT 1 FROM community WHERE id = $community FOR SHARE;
SELECT * FROM market WHERE id = $id FOR UPDATE SKIP LOCKED;  -- no row: another worker or a request has it; skip
-- then advance(market, t) exactly as the request path does, then commit
```

State machines §10 describes "`FOR UPDATE SKIP LOCKED`, batch 50". Taking `SKIP LOCKED` locks on a batch of items
before their community lock would invert the §8.1 order (a closure holding the community `FOR UPDATE` could deadlock
with it), so the batch is selected without locks and `SKIP LOCKED` is applied per item after the community lock.
Same semantics: no two workers process one item at a time; a busy item is skipped and found again next round.

`advance(item, t)` applies all due transitions in order (close → window end → expiry, …) and sets `next_due_at`
to the earliest remaining deadline (`NULL` when terminal). Every settling transition first reads
`system_flag('settlement_frozen')`; if active it stops before settling and leaves `next_due_at` unchanged.

### 8.3 Retries, backoff, poison items

| Error class | SQLSTATE / cause | Handling |
|---|---|---|
| Transient | `40001`, `40P01`, `55P03`, `57014` (timeout), connection loss | roll back; retry the item in the next round; counted in metrics, not as a failure |
| Deterministic | `23xxx` constraint, `P0001` raise, assertion in `settle()`, unexpected exception | roll back; in a **new** transaction upsert `job_item_failure` (`attempts + 1`, `next_attempt_at = now + min(30 s · 2^(attempts−1), 1 h)` with ±20 % jitter, `last_error` without personal data) |
| Poison | `attempts ≥ 8` (≈ 2 h of retries) | set `quarantined_at`; alert `PoisonItem`; the item is skipped by the worker until `yapbet-admin jobs retry <type> <id>` deletes the failure row |

A successful run of an item deletes its `job_item_failure` row. Quarantine does not block the request path: a
member action on the item runs `advance` again and gets the same deterministic error (500 with request id), which
is the desired fail-closed behaviour for a money path.

### 8.4 Crash at each step

| Job | Crash point | State after restart | Recovery |
|---|---|---|---|
| `advance_due` | after selecting candidates | nothing changed | next round reselects |
| | inside an item transaction (before commit) | rolled back by PostgreSQL | item still due; processed next round, once |
| | after commit, before the loop continues | item advanced; outbox rows exist | next round does not select it (or selects it for the next deadline) |
| | between items | earlier items committed, later untouched | continue |
| Settlement inside `advance` | before commit | no settlement, posting, lines, log entry | settles on retry exactly once (`T-CRASH-01`) |
| | after commit | complete settlement | retry sees `SETTLED` after the lock; posting key and `UNIQUE` stop any second attempt (`T-CRASH-02`) |
| `outbox_dispatch` | after claiming (lease committed), before sending | `available_at` = lease end | re-sent after the lease (5 min) |
| | after the provider accepted, before `sent_at` committed | message sent, row unsent | **sent again** (at-least-once); the provider idempotency key = `dedupe_key` suppresses the duplicate where the provider supports it |
| `signed_heads` | before commit | no head row | next run signs the current head |
| | after commit | head stored | next run finds `(community_id, idx)` present |
| `invariant_check` | any | partial run not recorded | next run (hourly/at start) re-runs fully; the freeze flag is set only together with a failed run row |
| `retention` | mid-batch | some rows deleted | idempotent: deletes by predicate again; deletion journal written per erased subject in the same transaction as the erasure |
| account deletion | mid-way between per-item transactions (closing: offers withdrawn/declined; execution) | some challenges withdrawn, tombstone not yet written | the deletion request stays due (`CLOSING` re-evaluated for the grace start; `PENDING` with `effective_at` passed and `executed_at IS NULL` resumes execution) |
| API during prediction | before commit | nothing | client retries with the same key → applied once (`T-CRASH-03`) |
| | after commit, before response | prediction + `idempotency_record` | client retry returns the stored response |

### 8.5 Outbox: at-least-once delivery

| Step | Transaction | Statement |
|---|---|---|
| Write | the business transaction | `INSERT INTO outbox_message (…, dedupe_key)`; `dedupe_key` = `{template}:{source_id}:{user_id}` (`ON CONFLICT DO NOTHING`) |
| Claim | short | `UPDATE outbox_message SET available_at = yb_now() + interval '5 min', attempts = attempts + 1 WHERE id IN (SELECT id FROM outbox_message WHERE sent_at IS NULL AND dead_at IS NULL AND available_at <= yb_now() ORDER BY available_at LIMIT 20 FOR UPDATE SKIP LOCKED) RETURNING …` |
| Send | none (network call outside any transaction) | provider API with idempotency key = `dedupe_key` |
| Mark | short | success: `sent_at`; permanent failure (4xx) or `attempts ≥ 10`: `dead_at` + alert; transient: `available_at = now + backoff` |

In-app notifications are written directly to `notification` in the business transaction (unique `dedupe_key`), so
they are exactly-once; only email goes through the outbox. Duplicate emails are possible and accepted; lost emails
are not (a message is only marked sent after the provider accepted it). Login emails are dispatched before all
others (ordered by template priority).

## 9. Idempotency storage

`idempotency_record (user_id, key) → (method, route, fingerprint, response_status, response_body, created_at,
expires_at = created_at + 24 h)`. Semantics: state machines §9.1, API details: [API §5](api.md).

1. Before taking locks: `SELECT … FROM idempotency_record WHERE user_id = $u AND key = $k`. Found and same
   fingerprint → return the stored response, no transaction work. Found and different → `IDEMPOTENCY_KEY_REUSED`.
2. Execute the operation (locks §7).
3. Last statement before commit: `INSERT INTO idempotency_record …` with the response that will be returned.
4. If that insert raises `23505` (a concurrent request with the same key committed first): roll back the whole
   transaction, re-read the record, and answer as in step 1. The effect is therefore applied at most once even
   when two requests with one key race (`T-CONC-03`).

`fingerprint` = SHA-256 of the canonical request (method, route template, path parameters, canonical JSON body),
defined in [API §5](api.md). Which non-2xx responses are stored is decided there; a transaction that rolls back
stores nothing. Records are deleted by `retention` after `expires_at` (privacy §5 row 24). Internal effects use the
keys of state machines §9.2 and [accounting §4.3](accounting-invariants.md#43-idempotency-keys), enforced by unique
constraints, independent of client keys.

## 10. Migrations

| Topic | Rule |
|---|---|
| Tool | **Alembic** (pinned), with **hand-written SQL** migrations: each revision executes a `.sql` file (or inline SQL) via `op.execute`; no autogenerated DDL. SQLAlchemy models are not the source of the schema. Autogenerate may be run in CI only as a drift check |
| Baseline | revisions (each verified by T-MIG-01: the catalog at head equals [`ddl.sql`](schema/ddl.sql)): `0001` = the foundation subset of ddl.sql (M1.1: clock, guard function, audit, outbox, idempotency, job failures, heartbeat), `0002` = the generic `job` queue (M1.1), `0003` = the rest of ddl.sql (M1.2, generated verbatim by `backend/migrations/tools/gen_0003_from_ddl.py`), `0004` = the withdrawal staff-review columns, CHECKs and guard (M1.2, `gen_0004_from_ddl.py`), `0005` = the M1.2 integration changes of §10.1 (`gen_0005_from_ddl.py`), `0006` = the M1.3 foundation changes of §10.2 (`gen_0006_from_ddl.py`), `0007` = the M1.3 integration changes of §10.3 (`gen_0007_from_ddl.py`); `0008` = the M1.5 foundation changes of §10.4 (`gen_0008_from_ddl.py`); `0009` = the M1.6 foundation changes of §10.5 (`gen_0009_from_ddl.py`); `0010` = the M1.7 foundation changes of §10.6 (`gen_0010_from_ddl.py`); `0011` = the M1.8 foundation changes of §10.7 (`gen_0011_from_ddl.py`); `0012` = the deployment mode record, the `ISSUANCE` account and the mode seal of §10.8 (`gen_0012_from_ddl.py`); singleton ledger accounts and the `chain_network`/`reserve_address` rows are created by the deployment bootstrap as owner; cluster roles are created once by the deployment bootstrap, not by migrations |
| Immutability | an applied migration is never edited; CI fails if a revision file that exists on `main` changes (`git diff --exit-code` against the merge base for `migrations/versions/`); fixes are new revisions |
| Expand/contract | a release only adds: tables, nullable columns or columns with defaults, new constraints as `NOT VALID` then `VALIDATE CONSTRAINT`, domain values by adding a new constraint before dropping the old; removals and renames happen in a later release when no running version uses the old shape ([operations](deployment-and-operations.md)) |
| Transactions | migrations run in one transaction where PostgreSQL allows; `CREATE INDEX CONCURRENTLY` runs in its own non-transactional revision; `SET lock_timeout = '5s'` at the top of every revision so a migration never queues behind live traffic indefinitely |
| Append-only data | migrations never `UPDATE`/`DELETE` fact rows (the triggers forbid it); data backfills go into new columns or new tables |
| Role | migrations run as `yapbet_owner`; grants for new tables are part of the same revision (a test asserts every table is in exactly one grant class of §5.2) |
| Down | a downgrade exists for the latest revision (development aid); production never runs down-migrations |
| Tests | `T-MIG-01…05` in [test strategy §3.11](test-strategy.md#311-l14-migrations-t-mig): head from empty equals the reference DDL (`pg_dump --schema-only`, normalised); upgrade of a populated previous head keeps invariants; previous release runs against the new schema; downgrade of the last revision; app role still without DDL rights |

The reference `ddl.sql` is a `psql` script (`\set ON_ERROR_STOP`, role bootstrap); it is not run by Alembic.

### 10.1 Revision 0005 (M1.2 integration)

Found while integrating streams A, B and C ([M1.2 integration contracts §15](m1.2-integration-contracts.md#15-integration-m12-integration-agent)); ddl.sql first, then the
immutable generated revision (`backend/migrations/tools/gen_0005_from_ddl.py`); T-MIG-01 proves head = ddl.sql and
`ddl-smoke-test.sql` exercises each item:

| # | Change | Why |
|---|---|---|
| a | `withdrawal_transition_guard` also runs `BEFORE INSERT`: a row is never inserted with `review_decision`, `reviewed_by_user_id` or `reviewed_at` | a decision is recorded only by the staff review `UPDATE` and its rules (staff, not the member, before approval); a restore replays the review through the same guard |
| b | partial unique indexes `posting_market_settle_uq (market_id)` and `posting_challenge_settle_uq (challenge_id)` `WHERE kind IN ('SETTLEMENT','REFUND')` | at most one terminal posting per item in the database, not only by the posting key (ACC-7; requested by stream A) |
| c | `deposit_check`: a funding deposit (`GRANT_BUDGET`, `OPERATOR_FEES`, `OPERATOR_EQUITY`) may be `SEEN` (still never with a member) | a large funding transfer waits for the second node (DEP-4) like a member deposit, as a recorded row; Q15 and the reconciliation's ingestion wait count a `SEEN` deposit as waiting, not as unposted ([accounting §7 Q15](accounting-invariants.md#7-invariant-checks)) |
| d | `chain_obligation.memo` 0–128 bytes (was 1–128) | YapBet-signed transfers carry an empty memo ([canonical formats §5.11](canonical-formats.md)): memos are public and permanent |
| e | `chain_intent_guard`: `SIGNED → NOT_EXECUTED` | an attempt that was never sent (or not known to be) is proven not executed by F3 like a broadcast one; the service no longer passes through `BROADCAST` to record the proof |
| f | `invariant_check_run.run_trigger text NOT NULL CHECK (IN ('SCHEDULED','EVENT','MANUAL'))` | the trigger of a run was kept in `failures`; the escalation (K scheduled reserve runs without a `PASS`) now counts the column; existing rows (none deployed) are back-filled `MANUAL` |

### 10.2 Revision 0006 (M1.3 foundation)

Found while fixing the [M1.3 integration contracts](m1.3-integration-contracts.md#4-migrations) (§13 G-1, G-2 there);
ddl.sql first, then the immutable generated revision (`backend/migrations/tools/gen_0006_from_ddl.py`); T-MIG-01 proves
head = ddl.sql and `ddl-smoke-test.sql` §13a exercises each item:

| # | Change | Why |
|---|---|---|
| a | `login_request.signup_email` (PD, only for `purpose = 'SIGNUP'`), `signup_ticket_hash` (unique), `signup_ticket_expires_at`, `signup_completed_at`; CHECKs `login_request_signup_purpose_check`, `login_request_signup_ticket_check` (a ticket only after the request was consumed; completion only with a ticket) | `completeSignup` needs the address of an unknown sign-up (only its hash was kept) and a ticket that works once (SEC-S1, `TOKEN_INVALID`) |
| b | `outbox_message.user_id` nullable; `outbox_message_recipient_check`: a user, or an `EMAIL` whose payload names the address in `to` | the sign-up email goes to an address that has no account yet (SEC-L2) |

### 10.3 Revision 0007 (M1.3 integration)

Collected by stream G while integrating E and F ([M1.3 contracts §4, §14](m1.3-integration-contracts.md#14-integration-g));
ddl.sql first, then the immutable generated revision (`backend/migrations/tools/gen_0007_from_ddl.py`, CI runs
`--check`); T-MIG-01 proves head = ddl.sql, the downgrade test covers 0007 → 0006 and `ddl-smoke-test.sql` §13b
exercises each item:

| # | Change | Why |
|---|---|---|
| a | `correction_operator_check()` + triggers `correction_operator_only` (`BEFORE INSERT ON correction`) and `posting_correction_operator_only` (`BEFORE INSERT ON posting WHEN kind = 'CORRECTION'`): the creator and an approver must hold an active `OPERATOR` `staff_grant`; otherwise `check_violation` | owner minor finding of the M1.2 acceptance: the rule lived only in `ledger/corrections.py`; now the application role cannot record a correction for a member, a moderator or a revoked operator by any path. No hashed column changes (audit and ledger hashes unchanged) |
| b | `market_rules.salt`, `challenge.terms_salt` (immutable through `challenge_immutable`), `evidence_item.descriptor_salt`, `dispute_claim.claim_salt` — `bytea`, 32 bytes, NULL only for rows written before 0007 | stream F: the salted records C1 (`yapbet.rules/1`), challenge terms and evidence/claim descriptors could not be re-presented for verification later ([canonical formats §8.1](canonical-formats.md); contracts §13 G-10). Private: known to the community's members, never written to a log payload or a public export |
| c | `deposit_code.created_at DEFAULT yb_now()` (was `clock_timestamp()`; `revoked_at` set from `yb_now()` by the application) and `chain_tx.observed_at DEFAULT yb_now()` | TIME-1: deposit-code times follow the database clock like every other deadline; attribution compares the two (`codes.resolve(at = observed_at)`), so both move together. Identical in production |

### 10.4 Revision 0008 (M1.5 foundation)

Fixed by the M1.5 foundation ([M1.5 integration contracts §4](m1.5-integration-contracts.md#4-migration-0008-and-the-schema-rule);
[gap analysis §4.2](../research/m1.5-gap-analysis.md#42-migration-0008-single-owner-minimal-content)); ddl.sql first,
then the immutable generated revision (`backend/migrations/tools/gen_0008_from_ddl.py`, CI runs `--check`); T-MIG-01
proves head = ddl.sql, the downgrade test covers 0008 → 0007 and `ddl-smoke-test.sql` §13c exercises each item. No
row is written by the migration.

| # | Change | Why |
|---|---|---|
| a | `account_receipt` (`id` = `receipt_id`, `user_id`, `receipt_type` `DEPOSIT`/`GRANT`/`WITHDRAWAL`, `source_id`, `stage` `CREDITED`/`REQUESTED`/`FINAL`/`REJECTED`, JCS `body`, `key_id`, 64-byte `signature`, `created_at`); `UNIQUE (user_id, receipt_type, source_id, stage)`; stage `CREDITED` iff not a withdrawal; ledger fact (no `UPDATE`/`DELETE` for anyone, not even a community purge); `INSERT` for the app role; index `(user_id, created_at DESC, id DESC)` | gap G-5: `receipt.community_id` is `NOT NULL` and `receipt` rows die with a community purge, while account receipts ([canonical formats §5.11](canonical-formats.md#511-account-receipts-deposits-grants-withdrawals)) are per-user financial records. Written only by `evidence/account_receipts.py` |
| b | `community.house_rules_version integer NOT NULL DEFAULT 1` (≥ 1) | `updateCommunity` versions the house rules; `acceptInvitation` echoes the version (`TERMS_CHANGED`) |
| c | `app_user.security_hold_until`, `suspended_until` (only while `SUSPENDED`), `anomaly_flagged_at` | SEC-W8 24 h hold after an email change or reassignment; `staffSuspendUser.until` and automatic reinstatement; the SEC-W7 anomaly review trigger (D51/DEC-9) |
| d | `login_request.email_change_to` (PD; non-null iff `purpose = 'EMAIL_CHANGE'`, which also needs `user_id`), `reassignment_ref`, `reassignment_confirmed_at`, `reassignment_effective_at` (SEC-R3: only for `EMAIL_CHANGE`; confirmation implies an effective time) | email change (SEC-E1–E5) and the operator-assisted reassignment with in-app confirmation and a 72 h delay (SEC-R3); deleted with the row 24 h after expiry |
| e | `user_session.link_other_device boolean NOT NULL DEFAULT false` | SEC-L10 label "signed in by email link on another device" |
| f | `webauthn_challenge.session_id` (FK `user_session`, `ON DELETE CASCADE`; required unless `purpose = 'AUTHENTICATE'`) and `UNIQUE (challenge)` | registration and step-up challenges are bound to the session that began them (SEC-PK3/PK5); a challenge value exists once |
| g | `grant_email_exclusion (email_hash PK, user_id, created_at)`; fact, `INSERT` for the app role, never deleted | SEC-GR1 "one grant per normalised email ever used for a granted account" becomes reachable with email change (and deletion in M1.9). Key: `HMAC-SHA-256(k_member, "yapbet/v1/grant-email" ‖ lower(normalised address))` (`evidence.ids.grant_email_hash`) — `k_member` is rotated only on compromise (SEC-K3), so the list survives `k_session` rotations |
| h | `deposit_code.code` nullable; `code_hmac sha256 UNIQUE`, `code_ciphertext` (28–64 bytes), `key_version`; all three set together (`deposit_code_sealed_check`), a row holds a plaintext or a sealed code (`deposit_code_stored_check`); `deposit_code_seal_guard`: sealing is set-once and the plaintext may only be cleared after sealing; `deposit_code_immutable` no longer lists `code` | SEC-DC2 (DEC-3): lookup by HMAC and an AES-256-GCM copy for the owner (`transfers/deposits/sealing.py`); existing plaintext rows are sealed by `seal_plaintext_codes` (migration path), not by the migration |
| i | `login_request.purpose` adds `STAFF_PASSKEY_ENROL` (needs `user_id`) | one-time staff passkey enrolment code issued by `yapbet-admin` (DEC-4) |

### 10.5 Revision 0009 (M1.6 foundation)

Fixed by the M1.6 foundation ([M1.6 integration contracts §4](m1.6-integration-contracts.md#4-revision-0009-and-the-schema-rule);
[gap analysis §4.2](../research/m1.6-gap-analysis.md#42-schema-revision-0009--needed-single-owner-minimal-content) as
amended by D63–D75); ddl.sql first, then the immutable generated revision (`backend/migrations/tools/gen_0009_from_ddl.py`,
CI runs `--check`); T-MIG-01 proves head = ddl.sql, the downgrade test covers 0009 → 0008 (also with data:
`test_mig_0009_moves_existing_pseudonyms_and_back`) and `ddl-smoke-test.sql` §13d exercises each item. The only rows
written are the carried-over pseudonyms of existing positions.

| # | Change | Why |
|---|---|---|
| a | `market_pseudonym (market_id, user_id, community_id, label, pmid, created_at)`: `label` random in 100 000–999 999 (six digits, CSPRNG), `UNIQUE (market_id, label)`, `UNIQUE (market_id, pmid)`, PK `(market_id, user_id)`; fact (never deleted while the market exists, so a label is never reused); `market_position` loses `participant_no` and `pmid` and gains FK `(market_id, user_id) → market_pseudonym` (the table is rebuilt so its columns equal ddl.sql) | D70, PRV-C2/ZF6: pseudonyms for members without a position (zero-stake forecasters, commenters), a large namespace instead of 1–99, assignment outside the market lock (`markets/pseudonyms.py`) |
| b | `market_commitment_secret (market_id, community_id, tree PREDICTION_SET/PAYOUT_LINES, pad_salt, totals_salt, created_at)`; fact; `SELECT, INSERT` for the app role only (not readonly, not maintenance) | D46, PRV-H2/H3/H6: padded C3/C5 and their totals commitments; proofs are computed server-side (`evidence/private_leaves.py`) |
| c | `settlement_line.salt` (32 bytes, nullable) | D63: a member's own names-hidden payout line and its proof can be re-presented after settlement |
| d | `market_published_aggregate` reshaped (see §4 table) | PRV-A2…A7, PRV-ZF2/ZF3, PRV-API3: the table holds only what may be shown |
| e | `market.screening_version` (format `^[a-z0-9][a-z0-9.-]{0,31}$`), immutable, `NULL` only before 0009 (the boolean `market.creator_can_influence` of the first draft was replaced by item i, D76) | SEC-MO2, D68: the screening configuration version a market was checked against |
| f | `grant_email_provisional (email_hash, user_id, created_at)`, PK `(user_id, email_hash)`, index on `email_hash`; append-only, deleted by retention (maintenance) | D75: provisional identifiers never exclude anyone; GRANTED identifiers stay in `grant_email_exclusion` (its PK is the uniqueness of a granted identifier); deterministic lock order through `evidence/grant_email.py` (`LockLevel.GRANT_EMAIL`) |
| g | `market_draft` (one row per draft version with `draft_hash`) and `market_consent` (decision bound to `(market_id, draft_version, draft_hash)`), both append-only with retention deletes; guards: drafts only while `PENDING_CONSENT`, contiguous, never after a decision; a decision only by the subject, on the latest draft, before the deadline; `PENDING_CONSENT → OPEN` only with a `CONSENTED` decision on the latest draft before the deadline; `market_consent_deadline_check`: deadline = `min(created_at + 72 h, close_at − 15 min)` and after creation | D69: rules v1 is written once at opening from the consented draft; a material change invalidates a consent; no opening after expiry; impossible deadlines refused |
| h | `review_request.screening_version`, `market_id`; `review_request_decision_check` (decider iff `APPROVED`/`REJECTED`/`APPROVAL_FAILED`, market iff `APPROVED`); author-facing reasons only (owner decision 5 of the M1.6 acceptance): `rejection_category` (`X1`–`X16`) and `author_message` (1–1000), only with `REJECTED` and at least one of them; `approval_failure` (a fixed class) iff `APPROVAL_FAILED` (an approval whose creation re-validation failed, M1.6 integration CR-A6); the staff note is not stored here (audit log only); decided once (`review_request_transition_guard`), immutable submission; indexes for the pending count and the staff queue | D67: list, approve and reject held markets with reasons, audit and transactional lifecycle checks |
| i | `market_influence_declaration (market_id, user_id, seq, community_id, role CREATOR/PARTICIPANT, value YES/NO/UNSURE, declared_at)`, PK `(market_id, user_id, seq)`; append-only fact; guard: contiguous `seq` per member, `role = CREATOR` iff the market's creator, no row once the market is `SETTLED`/`REJECTED`; `SELECT` for every role, `INSERT` for the app role. No row is written for markets or positions created before 0009 (nothing fabricated; readers treat a missing row as "not declared") | D76, SEC-MA2/MA3: creator and participant outcome-influence declarations with a restricted correction history; never in a canonical record |

### 10.6 Revision 0010 (M1.7 foundation)

Fixed by the M1.7 foundation ([M1.7 integration contracts §6](m1.7-integration-contracts.md#6-revision-0010-and-the-schema-rule);
[plan §9.2](../research/m1.7-challenges-plan.md#92-migration-revision-0010-conditional) as amended by D89 and D96); ddl.sql
first, then the immutable generated revision (`backend/migrations/tools/gen_0010_from_ddl.py`, CI runs `--check`);
T-MIG-01 proves head = ddl.sql, the downgrade test covers 0010 → 0009 (also with data:
`test_mig_0010_gives_stranded_closed_challenges_their_h9_deadline`) and `ddl-smoke-test.sql` §13e exercises each item. The
only rows written are the H9 deadline of `CLOSED` challenges that the published M1.3 code left without a due time.

| # | Change | Why |
|---|---|---|
| a | `challenge.screening_version` (format `^[a-z0-9][a-z0-9.-]{0,31}$`), immutable, `NULL` only before 0010 | SEC-MO2, D96: the screening configuration a challenge was screened and confirmed against (as `market.screening_version`, 0009 e) |
| b | `review_request.challenge_id` (FK `challenge`); `review_request_decision_check` now: `APPROVED` iff `market_id` or `challenge_id` is set, `market_id` only for `item_type = 'MARKET'`, `challenge_id` only for `'CHALLENGE'` | D96: without it no held `CHALLENGE` request could be approved (the 0009 check demanded a market for every approval) |
| c | `challenge_next_due_check`: `ended_at IS NOT NULL OR next_due_at IS NOT NULL` (with the older `ended_at IS NULL OR next_due_at IS NULL`: `next_due_at` is `NULL` exactly when the challenge ended); `CLOSED` rows without a due time are first given `close_at + 14 days` (the H9 deadline) | D89: no stranded escrow — a non-terminal challenge without a time exit is impossible at the database level; the published M1.3 code cleared `next_due_at` at close |

Not added (plan §9.2 b, c): no `approval_failure` class (an insufficient balance at approval maps to `NO_LONGER_VALID`),
and no pair index (`challenge_proposer_idx` and `challenge_opponent_idx` serve the cap and cooldown reads at beta size).

### 10.7 Revision 0011 (M1.8 foundation)

Fixed by the M1.8 foundation ([M1.8 integration contracts §6](m1.8-integration-contracts.md#6-revision-0011-and-the-schema-rule);
[plan §9.2](../research/m1.8-resolution-disputes-plan.md) as amended by D114); ddl.sql first, then the immutable
generated revision (`backend/migrations/tools/gen_0011_from_ddl.py`, CI runs `--check`); T-MIG-01 proves head = ddl.sql,
the downgrade test covers 0011 → 0010 with data (`test_mig_0011_repairs_due_times_only_and_enforces_the_market_time_exit`,
which also proves that the repair created no posting, entry, settlement, log entry, receipt or account and changed no
status) and `ddl-smoke-test.sql` §13f exercises each item. The only rows written are the `next_due_at` values of
non-terminal markets that the published code left without one.

| # | Change | Why |
|---|---|---|
| a | `market_next_due_check`: `status IN ('SETTLED','REJECTED') OR next_due_at IS NOT NULL` (with the older `status NOT IN (…) OR next_due_at IS NULL`: `next_due_at` is `NULL` exactly when the market ended); rows without a due time are first repaired, **due times only**: `CLOSED` gets `resolve_by + 144 hours` (M10), `DISPUTED` the dispute's `vote_ends_at`, else `decider_deadline`, else `opened_at`, `PROPOSED` its `window_ends_at`, `OPEN` `close_at`, `PENDING_CONSENT` `consent_deadline` | D114: no stranded escrow — a non-terminal market without a time exit is impossible at the database level; the published code cleared `next_due_at` at closure and at the opening of a dispute. A repaired market whose deadline has passed is settled later by the ordinary time engine (void, vote), never by the migration |
| b | `dispute_vote.salt bytea NOT NULL CHECK (octet_length(salt) = 32)` | canonical formats §5.9, §8.1: the salt of the `yapbet.vote/1` record (receipt leaf, `votes_root`); the table has never been written, so the column is `NOT NULL` (a row would fail the migration loudly) |

Not added: a notification-preferences table (D111), a report `IN_REVIEW` state (D113), a decided-by column (the log
payload and `dispute_verdict` carry it), use of `dispute.admin_round` (the administrator-claim stage is removed, D107).

### 10.8 Revision 0012 (deployment mode; Standalone alpha)

Fixed by the [Standalone contract](standalone-contract.md) (decisions D120, D121); ddl.sql first, then the generated
revision (`backend/migrations/tools/gen_0012_from_ddl.py`, CI runs `--check`). T-MIG-01 proves head = ddl.sql; the
upgrade test with a populated BACKED database (`test_mig_0012_a_populated_backed_database_is_backfilled_and_keeps_every_row`)
proves that every row, balance and posting is untouched and the BACKED seal accepts the same postings, the down test that
`0012 → 0011` refuses with a mode row.

| # | Change | Why |
|---|---|---|
| a | `account_kind` += `ISSUANCE`, `posting_kind` += `ISSUANCE_FUNDING` | the Standalone contra account and its one posting kind (`ISSUANCE → GRANT_BUDGET`) |
| b | `ledger_account`: `balance >= 0` except `CHAIN_RESERVE` and `ISSUANCE`, `<= 0` for those two; the singleton index covers `ISSUANCE` | double entry needs a source for internal currency (accounting §2) |
| c | `posting_check14` lists `ISSUANCE_FUNDING` (actor and reason) | an operator decision |
| d | `deployment_mode_event` (append-only for every role, written by the owner only, read by every role incl. the gateway), `deployment_mode()`, the zero-ledger guard `deployment_mode_event_guard`, the chain-identity seal (`chain_network`, `reserve_address` inserts only in `YAPCHAIN_BACKED`) | a persistent database-sealed mode; configuration only asserts it |
| e | `posting_check()` replaced as a whole: the old body plus the mode preamble (fail closed without a mode; no chain postings in `STANDALONE`; no `ISSUANCE_FUNDING` in `YAPCHAIN_BACKED`), the `ISSUANCE_FUNDING` shape and the immutable cap | proven additive by `tests/ledger/test_posting_check_differential.py` (golden hash of the old body, the exact edits, a differential run over all 23 old kinds) |
| f | backfill: a database with a `chain_network` row or a `CHAIN_RESERVE` entry gets one `YAPCHAIN_BACKED` row (`REVISION_0012_BACKFILL`); an empty database gets none (`yapbet-admin init-mode`) | existing deployments keep working |

## 11. Personal data and erasure (D9 tombstoning)

Erasure never deletes rows that the ledger, the log or another member's history references; it nulls the personal
fields (tombstone) or deletes rows that nothing references. Executed by `yapbet_maintenance`; every erasure writes
a `deletion_journal` row in the same transaction so erasures can be re-applied after a restore (PRV-D6).

| Table.column | Privacy §5 row | Action | When |
|---|---|---|---|
| `app_user.email`, `display_name`, `locale`, `webauthn_user_handle` | 1, 2 | `NULL` (UI: "Deleted member"); `status = DELETED`, `erased_at` | account deletion (PRV-DL4) |
| `app_user.age_confirmed_at`, `terms_accepted_at` | 3 | `NULL` | deletion + 12 months |
| `login_request` (row) | 4 | delete | 24 h after expiry |
| `user_session` (row; `user_agent_summary`, `ip_hash`) | 5, 8 | delete | expiry/revocation + 30 days; at deletion |
| `passkey_credential`, `webauthn_challenge` (rows) | 6 | delete | removal; deletion; challenges after TTL |
| `ip_hash_key.key` | 8 | `NULL`, `destroyed_at` | 2 months after the month |
| `membership` (row) | 9 | kept, `status = LEFT` (tombstone link) | deletion |
| `invitation`, `invitation_use` | 10 | delete | 90 days after expiry/revocation |
| `market_rules`, `challenge.claim` etc. | 11 | kept; author shown as "Deleted member" | community deletion |
| `prediction`, `forecast_revision`, `settlement_line` | 12, 13 | kept, linked to the tombstone | community deletion (purge) — except rows referenced by the ledger (below) |
| `posting`, `entry`, `ledger_account`, `correction`, `deposit`, `withdrawal`, `welcome_grant`, `chain_*`, `withdrawal_address.address` | 13 | **kept**: the financial record of global balances and of the reserve reconciliation; they hold ids, amounts and public chain data only. A community purge therefore tombstones (erases text of) the markets, challenges and predictions that postings reference instead of deleting those rows. How long financial records are retained is an open legal question (privacy row 13) | never deleted by the database; a future retention rule needs an owner/legal decision and a migration |
| `withdrawal_address.label` | — | `NULL` | account deletion |
| `market_comment.body` | 14 | `NULL`, `deleted_at` | author deletes; optionally at account deletion (PRV-DL6) |
| `dispute_claim.reason`, `dispute_verdict.reason`, `evidence_item.url`/`note` | 15 | kept for the life of the community record; `NULL` + `erased_at` only by moderation or a legal request | community deletion |
| `evidence_item.blob_key` (and the file) | 16 | `NULL`, `erased_at`; file unlinked | 180 days after settlement; 30 days after moderation |
| `report` (row; `details`) | 17 | delete | 12 months after the case closes |
| `review_request` (row) | 18 | delete | 30 days after decision/expiry |
| `audit_event` (prefix) | 19 | delete prefix + `audit_checkpoint` | 12 / 24 months (SEC-AL5) |
| `notification`, `outbox_message` (rows) | 22 | delete | 90 days / 30 days after sending |
| `data_export.blob_key` (and the bundle) | 23 | `NULL`, `status = EXPIRED` | 7 days |
| `idempotency_record`, `rate_counter` | 24 | delete | 24 h / 48 h |
| `challenge_block` | 25 | delete | lifted, or deletion of either user |
| `csp_report` | 26 | delete | 14 days |
| `deletion_journal` | 28 | delete | 60 days |
| whole community | 9–21 | owner purge with `yapbet.purge_community` (ledger-referenced rows tombstoned, see above) | end of read-only retention (PRV-CC3); `community_closure_record` remains |

Log payloads, receipts and commitments contain ids, `cmid`s, hashes and amounts only; commitments to personal text
are salted ([canonical formats](canonical-formats.md)), so erasing the text leaves nothing recoverable in the log.

## 12. Names-hidden markets

State machines §8.4 and [privacy requirements §2](privacy-requirements.md) are modelled as follows:

| Concern | Model |
|---|---|
| Prediction and revision facts | stored in `prediction` / `forecast_revision` like Open markets (settlement needs them) |
| Community log | **no** `log_entry` per prediction or revision; instead one `private_leaf (market_id, seq, leaf_kind, source_id, leaf_hash)` per fact, written in the same transaction; the log head is not locked for these actions (no per-prediction log timing) |
| Commitment | `MARKET_CLOSED` commits to the Merkle root over the market's leaves in ascending `leaf_hash` order (C3; names-hidden leaves carry no `seq`, so receipts reveal no market-wide position, [canonical formats §5.2](canonical-formats.md#52-prediction-leaves-c2)); members verify inclusion of their own leaves from receipts |
| Pseudonyms | `market_pseudonym.label` ("Participant n", a random six-digit label, never the order of arrival) and `pmid`, assigned at the first prediction, zero-stake forecast or comment, stored and never recomputed or reused (SEC-K3, PRV-C2, D70; revision 0009 a) |
| Aggregates | readers of names-hidden markets get `market_published_aggregate` (recomputed by `hidden_aggregates`), never live sums |
| Settlement | `settlement_line` keeps `user_id` (payouts need it); API projections expose lines only to the member concerned; `MARKET_SETTLED` payload rules are in [canonical formats](canonical-formats.md) |
| Scores | `forecast_score.names_hidden` lets boards apply [reputation §5](reputation.md#5-names-hidden-markets-on-the-boards) |
| Queries | repository functions for names-hidden markets never join `prediction`/`market_position` to `app_user` except for the member's own rows and operator reveal (SEC-ST7, audited); enforced by tests `T-PRV` |

Not guaranteed: database administrators can join these tables; the operator always can (privacy notice).

## 13. Decisions in this document

| Decision | Chosen | Alternatives | Why |
|---|---|---|---|
| Enum representation | text domains + `CHECK` | PG enum types; lookup tables | evolvable with expand/contract (§3.2) |
| Cached balances | `ledger_account.balance` maintained by trigger; verified by ACC-9 | balance as a view over entries | constant-time balance check under lock; `CHECK ≥ 0` gives immediate rejection |
| Position table | insert-only `market_position` | derive side from first prediction | one side per member enforced by a foreign key; stable participant numbers |
| Log chain integrity | self-referencing composite FK on `(prev_idx, prev_hash)` | application check only | gap-free, linked chain enforced by the database |
| Settlement module | in `ledger` | in `resolution` | the settlement posting and row are one unit |
| Worker batch locking | unlocked candidate query + per-item `SKIP LOCKED` after the community lock | batch `FOR UPDATE SKIP LOCKED` | keeps §8.1 lock order |
| Correction approver | optional second operator | mandatory two-person rule | alpha may have one operator; owner decision ([decisions](decisions.md)) |
| Ledger scope | one global ledger, asset `YAP`, one member account per user | per-community ledgers (M0.5) | one balance backs all communities (no cross-community double spending, REQ-C4); attribution through the escrow's item |
| Chain writer | separate role `yapbet_gateway`; postings must match its facts | one role for app and gateway | a compromised API cannot fabricate deposits or mark payouts final; a compromised gateway cannot move balances |
| Amount stored on `deposit` | none — read from `chain_tx` | copy the amount | one source of truth; the posting trigger compares against it |
| Reconciliation cut | ledger side computed per chain height (`chain_tx.height ≤ H`) | pause the watcher while reconciling | no lock dance; an incomplete cut is detected and reported inconclusive |
| Withdrawal fee | reserve the worst case at request, post the executed fee, return the difference | re-price at signing | the member never pays more than the preview; no second confirmation needed |

## 14. Table classes and scope review

### 14.1 P0 / P1 / P2

**P0** = needed for the first end-to-end testnet slice (invite → sign-up → grant or deposit → prediction →
uncontested resolution → settlement → withdrawal through the gateway, with reconciliation, receipts and the signed
log). **P1** = needed for the closed alpha (disputes, challenges, names-hidden, moderation, privacy rights, audit,
anchors, reserve reports, staff UI). **P2** = later (operations after months of running, nice-to-have). All 79
tables exist in the baseline DDL; the class orders implementation and acceptance, not the schema.

| Module | P0 (45) | P1 (30) | P2 (3) |
|---|---|---|---|
| identity | `app_user`, `login_request`, `user_session`, `rate_counter` | `staff_grant`, `passkey_credential`, `webauthn_challenge`, `challenge_block`, `ip_hash_key` | — |
| communities | `community`, `community_policy`, `membership`, `membership_cmid`, `invitation`, `invitation_use` | — | — |
| markets | `market`, `market_rules`, `market_position`, `prediction`, `forecast_revision` | `market_comment`, `market_published_aggregate` | — |
| challenges | — | `challenge`, `challenge_cancel_consent` | — |
| resolution | `resolution`, `evidence_item` | `dispute`, `dispute_claim`, `dispute_reviewer_claim`, `challenge_decider_nomination`, `dispute_vote`, `dispute_verdict` | — |
| ledger | `ledger_account`, `posting`, `entry`, `settlement`, `settlement_line` | `correction` | — |
| wallet | `deposit_code`, `withdrawal_address`, `deposit`, `withdrawal`, `grant_policy`, `welcome_grant`, `chain_obligation` | `log_anchor`, `reserve_report`, `reserve_report_line` | — |
| chain | `chain_network`, `reserve_address`, `chain_tx`, `chain_intent`, `chain_intent_attempt` | — | — |
| reputation | — | `forecast_score` | — |
| evidence log | `signing_key`, `log_head`, `log_entry`, `signed_head`, `receipt` | `private_leaf` | — |
| moderation, audit | — | `report`, `moderation_action`, `hidden_content`, `review_request`, `audit_event` | `audit_checkpoint`, `csp_report` |
| notifications | `outbox_message` (login email) | `notification` | — |
| platform | `idempotency_record`, `job_item_failure`, `system_flag`, `worker_heartbeat`, `invariant_check_run` | — | — |
| privacy | — | `data_export`, `deletion_request`, `deletion_journal`, `unclaimed_claim_record` | `community_closure_record` |

Notes: corrections, suspense attribution and staff review in the P0 slice are done with `yapbet-admin` on the
server (no staff UI, no staff passkeys yet); P1 adds the staff surface and therefore `staff_grant` with passkeys.
`audit_checkpoint` is needed only when the audit prefix is first pruned (12 months), `community_closure_record` only
at the end of a closed community's retention, `csp_report` could move to structured logs (§14.2).

### 14.2 Can the scope shrink?

M0.5 had 63 tables; M0.5.1 adds 15 (`chain_network`, `reserve_address`, `chain_tx`, `deposit_code`,
`withdrawal_address`, `deposit`, `withdrawal`, `grant_policy`, `welcome_grant`, `log_anchor`, `chain_obligation`,
`chain_intent`, `chain_intent_attempt`, `reserve_report`, `reserve_report_line`) and removes none: 78; the closing
deletion workflow (privacy PRV-DB2) adds `unclaimed_claim_record`: 79. Three tables
the M0.5.1 plan listed separately were merged because the merge loses no constraint:

| Merge (done) | Why it is safe |
|---|---|
| chain cursor → columns of `chain_network` | a singleton next to a singleton; column grants give the gateway the cursor only; the identity columns stay immutable by trigger |
| reconciliation runs → `invariant_check_run` with `kind = RESERVE` | same shape (start, end, ok, failures) plus three nullable columns bound by `CHECK`s; a trigger keeps each role to its own kind |
| intent observations → set-once proof columns on `chain_intent_attempt` | the protocol needs exactly one durable observation per attempt (the non-execution proof); broadcast outcomes are telemetry. The proof can be written once, only by the gateway, and must satisfy `block time > expiry` and `nonce ≤ n` |

| Merge considered and rejected | Why not |
|---|---|
| `deposit` + `withdrawal` into one "chain movement" table | different state machines, owners, guards and keys; a union table would need nullable columns and weaker `CHECK`s |
| `welcome_grant` into `posting` | refused grants have no posting but must be recorded (one row per user, caps, the `REFUSED → CREDITED` retry) |
| `chain_obligation` into `chain_intent` | the obligation is the application's immutable request; the intent is the gateway's mutable state; one table would need shared write rights, which the role split exists to prevent |
| `reserve_report_line` into a JSON column of `reserve_report` | per-member inclusion proofs and erasure need addressable rows |
| `deposit_code` into `app_user` | codes rotate and revoked codes stay valid for 30 days (DEP-5): history is needed |

Merges that look safe but touch documents owned elsewhere (proposed, not done): `dispute_reviewer_claim` +
`challenge_decider_nomination` into one `dispute_decider_event` with a per-kind `CHECK` (−1 table); `csp_report` to
structured logs with the same 14-day retention (−1 table; privacy row 26 must change). Neither changes correctness
or security; both are cosmetic for the alpha, so the recommendation is to keep 79.

