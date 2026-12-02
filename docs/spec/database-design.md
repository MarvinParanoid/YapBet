# Database Design

Status: **DRAFT (M0.5)**. Implementation-ready design of the PostgreSQL database of the points MVP (S0).
The executable reference is [`schema/ddl.sql`](schema/ddl.sql); where this text and the DDL differ, the DDL is
authoritative for names and types and this document must be fixed. Validation:
[`tools/validate_ddl.sh`](tools/validate_ddl.sh) applies the DDL to PostgreSQL 18.1 (also passes on 17.7) and runs
[`schema/ddl-smoke-test.sql`](schema/ddl-smoke-test.sql). Ledger rules: [accounting invariants](accounting-invariants.md).
States, time and races: [domain state machines](domain-state-machines.md).

## 1. Scope and principles

| # | Principle | Consequence in the schema |
|---|---|---|
| 1 | One PostgreSQL database, one schema `yapbet`, one modular monolith (API + worker, same code) | modules are code boundaries; the database enforces integrity, not module isolation (§2) |
| 2 | Facts are inserted, never updated (state machines §1.3) | fact tables have no `UPDATE`/`DELETE` grant and a trigger that rejects both for every role (§5) |
| 3 | State columns are caches of facts, guarded | `status` changes pass transition triggers that encode the transition tables M1–M16, H1–H15 |
| 4 | Every money movement is a balanced, immutable posting | ledger triggers: balanced at commit, shape per kind, balance ≥ 0, entries only in the posting's transaction |
| 5 | Community isolation in the schema | every community-scoped row carries `community_id`; references to members are composite foreign keys `(community_id, user_id) → membership`, so a row can never point at a member of another community |
| 6 | Deadlines use the database clock only | `yb_now()` (= `clock_timestamp()` in production, replaceable in tests, [test strategy §2.1](test-strategy.md#21-test-clock)) |
| 7 | Points are whole integers | `BIGINT`; no `real`, `double precision`, `numeric` or `money` column (ACC-12) |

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
| `communities` | communities, versioned policy, membership, invitations, closure | `community`, `community_policy`, `membership`, `membership_cmid`, `invitation`, `invitation_use` | `ledger` (allowance), `evidence_log`, `audit` |
| `markets` | market lifecycle M1–M8, rules, predictions, forecast revisions, comments, names-hidden aggregates | `market`, `market_rules`, `market_position`, `prediction`, `forecast_revision`, `market_comment`, `market_published_aggregate` | `ledger`, `resolution`, `evidence_log`, `reputation`, `outbox` |
| `challenges` | challenge lifecycle H1–H7 | `challenge`, `challenge_cancel_consent` | `ledger`, `resolution`, `evidence_log`, `outbox` |
| `resolution` | proposals, evidence, disputes, reviewer claims, votes, verdicts (M9–M16, H8–H15) | `resolution`, `evidence_item`, `dispute`, `dispute_claim`, `dispute_reviewer_claim`, `challenge_decider_nomination`, `dispute_vote`, `dispute_verdict` | `ledger` (settle), `evidence_log`, `outbox` |
| `ledger` | accounts, postings, settlement computation and rows, corrections | `ledger_account`, `posting`, `entry`, `settlement`, `settlement_line`, `correction` | `evidence_log` |
| `reputation` | forecast scores ([reputation](reputation.md)) | `forecast_score` | — |
| `evidence_log` | community log, private leaves, signed heads, receipts, signing keys ([canonical formats](canonical-formats.md)) | `log_head`, `log_entry`, `private_leaf`, `signed_head`, `receipt`, `signing_key` | — |
| `moderation` | reports, held submissions, moderation actions, hidden content | `report`, `review_request`, `moderation_action`, `hidden_content` | `markets`/`challenges` (void), `evidence_log`, `audit` |
| `audit` | security audit chain ([auth §8.3](auth-and-security.md)) | `audit_event`, `audit_checkpoint`, `csp_report` | — |
| `notifications` | in-app inbox and outbox | `notification`, `outbox_message` | — |
| `platform` | idempotency, jobs, flags, invariant runs, heartbeat | `idempotency_record`, `job_item_failure`, `system_flag`, `invariant_check_run`, `worker_heartbeat` | all (it drives them) |
| `privacy` | export, deletion, closure records, deletion journal ([privacy requirements](privacy-requirements.md)) | `data_export`, `deletion_request`, `deletion_journal`, `community_closure_record` | `identity`, `communities` (tombstoning through their services) |

Settlement lives in `ledger` because its only purpose is the settlement posting; `resolution` decides *which*
outcome, `ledger.settle()` decides *what it pays*, and `reputation.score()` is called by `ledger.settle()` in the
same transaction when `scored` is true.

## 3. Conventions

### 3.1 Types and names

| Item | Rule |
|---|---|
| Primary keys | `uuid`, UUIDv7 generated by the application (time-ordered, good index locality). Composite natural keys where the pair *is* the identity (`membership`, `market_position`, `entry`, `log_entry`) |
| Points | `bigint`; domain `points` (`≥ 0`) where negative is impossible; plain `bigint` for `entry.amount` (signed) and `ledger_account.balance` (issuance is negative) |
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

Schema-local enumerations used only in storage (proposed for the README table): `asset` (`POINTS`), `account_kind`,
`posting_kind`, `ambiguity_rule`, `evidence_kind`, `decider_step`. Small status lists of supporting tables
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
| `community_policy` | F | `community_id`, `version`, `allowance 100–10000`, `min_stake 1–100`, `stake_cap 1–10000`, `dispute_window_s 86400–259200`, six booleans, `default_visibility`, `created_by_user_id`, `created_at` | PK `(community_id, version)`; `min_stake ≤ stake_cap`; trigger: `allowance` equals version 1 | — |
| `membership` | S | `community_id`, `user_id`, `role community_role`, `status membership_status`, `joined_at`, `left_at`, `ended_by_user_id` | PK `(community_id, user_id)`; `ACTIVE ⇔ left_at IS NULL`; owner is active; trigger: no staff accounts (SEC-ST2); immutable keys | `UNIQUE (community_id) WHERE role = 'OWNER'`; `(user_id)` |
| `membership_cmid` | F | `community_id`, `user_id`, `key_version`, `cmid`, `created_at` | PK `(community_id, user_id, key_version)`; `UNIQUE cmid`; FK → `membership` | — |
| `invitation` | S | `id`, `community_id`, `code_hash`, `created_by_user_id`, `created_at`, `expires_at ≤ created_at + 30 d`, `max_uses 1–50`, `uses`, `revoked_at` | PK `id`; `UNIQUE code_hash`; `0 ≤ uses ≤ max_uses`; creator FK → `membership` | — |
| `invitation_use` | F (retention-deletable) | `invitation_id`, `user_id`, `used_at` | PK both | — |

### 4.3 markets

| Table | Cl. | Columns | Keys and constraints | Indexes |
|---|---|---|---|---|
| `market` | S | `id`, `community_id`, `policy_version`, `created_by_user_id`, `resolver_user_id`, `reviewer_user_id`, `subject_user_id`, `visibility`, `ambiguity_rule`, `status market_status`, `close_at`, `resolve_by`, `consent_deadline`, `opened_at`, `ended_at`, `last_event_at`, `last_seq`, `next_due_at`, `created_at` | PK `id`; `UNIQUE (community_id, id)`; FKs → `community_policy`, members via `(community_id, *_user_id) → membership`; `close_at ≤ resolve_by ≤ close_at + 30 d`; reviewer ≠ resolver; subject ∉ {creator, resolver, reviewer}; subject ⇔ consent deadline; `opened_at` iff not `PENDING_CONSENT`/`REJECTED`; `ended_at` iff terminal; terminal ⇒ `next_due_at IS NULL`. Triggers: transition table, monotonic `last_seq`/`last_event_at`, immutable rule columns, deferred terminal check (escrow 0, settlement row) | `market_due_idx (next_due_at) WHERE status NOT IN ('SETTLED','REJECTED') AND next_due_at IS NOT NULL`; `(community_id, status, close_at)` |
| `market_rules` | F | `market_id`, `version`, `community_id`, `question ≤ 300`, `yes_means`, `source_text`, `clarification`, `author_user_id`, `created_at`, `commitment_hash` | PK `(market_id, version)`; v1 has question/yes/source and no clarification; v ≥ 2 only a clarification | — |
| `market_position` | F | `market_id`, `user_id`, `community_id`, `side`, `participant_no`, `first_seq`, `pmid`, `created_at` | PK `(market_id, user_id)`; `UNIQUE (market_id, user_id, side)`, `(market_id, participant_no)`, `(market_id, first_seq)`, `(market_id, pmid)` | — |
| `prediction` | F | `id`, `market_id`, `community_id`, `user_id`, `seq ≥ 1`, `t`, `side`, `stake ≥ 1` | PK `id`; `UNIQUE (market_id, seq)`; FK `(market_id, user_id, side) → market_position` (one side per member, REQ-P1) | `(market_id, user_id)`; `(user_id, community_id)` |
| `forecast_revision` | F | `id`, `market_id`, `community_id`, `user_id`, `seq`, `t`, `probability 1–99` or `NULL`, `prediction_id` | PK `id`; `UNIQUE (market_id, seq)`; `UNIQUE prediction_id`; FK `(market_id, user_id) → market_position` (revisions need a position) | `(market_id, user_id, seq DESC)` |
| `market_comment` | S, PD | `id`, `market_id`, `community_id`, `user_id`, `body ≤ 2000`, `created_at`, `edited_at`, `deleted_at` | body `NULL` only when deleted | `(market_id, created_at)` |
| `market_published_aggregate` | E | `market_id`, `computed_at`, `pool_yes`, `pool_no`, `participants_band` | PK `market_id` | — |

`seq` is shared by predictions and forecast revisions of a market: a prediction given with a probability and its
revision carry the same `seq`; ACC-11 checks that the union is gap-free `1…last_seq`.

### 4.4 challenges

| Table | Cl. | Columns | Keys and constraints | Indexes |
|---|---|---|---|---|
| `challenge` | S | `id`, `community_id`, `policy_version`, `proposer_user_id`, `opponent_user_id`, `arbiter_user_id`, `arbiter_accepted`, `claim`, `yes_means`, `source_text`, `proposer_side`, `a`, `c`, `f`, `a_matched`, `terms_version`, two optional probabilities, `status challenge_status`, `accept_deadline`, `close_at`, `accepted_at`, `ended_at`, `last_event_at`, `next_due_at`, `created_at` | PK `id`; `UNIQUE (community_id, id)`; parties distinct, arbiter ∉ parties; `accept_deadline ≤ close_at`; `f`, `a_matched`, `accepted_at` set together; `1 ≤ f ≤ c`, `a_matched = floor(a·f/c) ≥ 1` (numeric expression); status-dependent nullness of `f`; triggers: transition table, `f`/`a_matched` immutable once set, immutable terms, deferred terminal check | `challenge_due_idx (next_due_at) WHERE status NOT IN (terminal…) AND next_due_at IS NOT NULL`; `(community_id, status)`; `(proposer_user_id)`; `(opponent_user_id)` |
| `challenge_cancel_consent` | F | `challenge_id`, `user_id`, `community_id`, `t` | PK `(challenge_id, user_id)` | — |

### 4.5 resolution

| Table | Cl. | Columns | Keys and constraints |
|---|---|---|---|
| `resolution` | F | `id`, `community_id`, `market_id` xor `challenge_id`, `proposer_user_id`, `outcome ∈ {YES, NO, INVALID}`, `event_time`, `t`, `window_ends_at` | `UNIQUE market_id`, `UNIQUE challenge_id` (one proposal per item); event time only for markets and not with `INVALID`; `window_ends_at > t` |
| `dispute` | S | `id`, `community_id`, `resolution_id`, `market_id` xor `challenge_id`, `status dispute_status`, `opened_at`, `decider_step`, `decider_user_id`, `decider_deadline`, `admin_round 0–2`, `vote_ends_at`, `agreement_deadline`, `decided_at` | `UNIQUE resolution_id/market_id/challenge_id`; `DECIDED ⇔ decided_at`; `VOTING ⇔ vote_ends_at AND step VOTE`; transitions `OPEN→VOTING→DECIDED`, `OPEN→DECIDED`; immutable once decided |
| `dispute_claim` | F, PD | `id`, `dispute_id`, `community_id`, `user_id`, `criterion`, `reason`, `t`, `erased_at` | `UNIQUE (dispute_id, user_id)` (one claim per participant) |
| `dispute_reviewer_claim` | F | admin claim of a review: `dispute_id`, `user_id`, `t`, `lapses_at` | index `(dispute_id, t)` |
| `challenge_decider_nomination` | F | `dispute_id`, `by_user_id`, `nominee_user_id`, `t` | nominee ≠ nominator |
| `dispute_vote` | F | `dispute_id`, `community_id`, `user_id`, `vote ∈ {YES, NO, INVALID}`, `t` | PK `(dispute_id, user_id)` |
| `dispute_verdict` | F, PD | `dispute_id`, `decided_by_user_id` (`NULL` for a vote), `decision dispute_decision`, `outcome ∈ {YES, NO, INVALID}`, `event_time`, `reason`, `t`, `erased_at` | PK `dispute_id`; `decision = INVALID ⇔ outcome = INVALID` |
| `evidence_item` | F, PD | `id`, `community_id`, `resolution_id` xor `dispute_claim_id`, `added_by_user_id`, `kind evidence_kind`, `url` (`http(s)`, ≤ 2000), `note ≤ 2000`, `blob_key`, `mime_type ∈ {jpeg, png, webp}`, `byte_size ≤ 5 242 880`, `pixel_width/height ≤ 4096`, `content_hash`, `created_at`, `erased_at` | content present per kind unless erased; indexes on both parents |

Void transitions without a decision (M16, H15) write no verdict; the settlement records the `void_cause`.

### 4.6 ledger

| Table | Cl. | Columns | Keys and constraints | Indexes |
|---|---|---|---|---|
| `ledger_account` | S (balance only) | `id`, `community_id`, `kind account_kind`, `asset`, `user_id`, `market_id`, `challenge_id`, `balance bigint`, `created_at` | `UNIQUE (community_id, id)`; owner column per kind; `kind = ISSUANCE OR balance ≥ 0`; starts at 0; only `entry_apply` may change `balance`; never deleted (except purge) | partial unique: one `ISSUANCE` per community, one `MEMBER` per (community, user), one escrow per market / challenge |
| `posting` | F | `id`, `community_id`, `kind posting_kind`, `idempotency_key`, `asset`, `t`, `market_id`, `challenge_id`, `prediction_id`, `correction_id`, `user_id`, `created_txid xid8` | `UNIQUE idempotency_key`, `UNIQUE prediction_id`, `UNIQUE correction_id`; reference columns required/forbidden per kind; deferred `posting_balanced` trigger | `(market_id)`, `(challenge_id)` partial; `(community_id, t)` |
| `entry` | F | `posting_id`, `account_id`, `community_id`, `amount ≠ 0` | PK `(posting_id, account_id)`; composite FKs keep posting and account in one community; triggers `entry_same_tx`, `entry_apply`, deferred `entry_escrow_terminal` | `(account_id)` |
| `settlement` | F | see [accounting §5.4](accounting-invariants.md#54-settlement-row) | `UNIQUE market_id`, `UNIQUE challenge_id`, `UNIQUE posting_id`; kind ↔ reason ↔ outcome; `void_cause` iff `CANCELLED`; `scored` iff not event void and a market; totals add up; posting iff `total > 0` | — |
| `settlement_line` | F | `settlement_id`, `user_id`, `side`, `stake_total`, `eligible_stake`, `payout`, `residual_share 0/1`, `late_refund`, `amount` | PK `(settlement_id, user_id)`; `amount = payout + late_refund`; `stake_total = eligible_stake + late_refund` | — |
| `correction` | F | `id`, `community_id`, `user_id`, `amount ≥ 1`, `reason 20–4000`, `incident_ref`, `market_id`, `challenge_id`, `created_by_user_id`, `approved_by_user_id`, `t` | approver ≠ creator | — |

### 4.7 reputation, evidence log, moderation, audit, notifications, platform, privacy

| Table | Cl. | Columns | Keys and constraints | Indexes |
|---|---|---|---|---|
| `forecast_score` | F | [reputation §8.1](reputation.md#81-forecast_score-rows): `market_id`, `community_id`, `user_id`, `settlement_id`, `forecast_revision_id`, `probability`, `outcome_yes`, `brier_e4`, `names_hidden`, `settled_at`, `season` | PK `(market_id, user_id)`; `UNIQUE forecast_revision_id`; `brier_e4 = (p − 100·o)²`; `season = YYYY-Qn` of `settled_at` (UTC) | `(community_id, season, user_id)` |
| `signing_key` | S | the signing-key record of [canonical formats §3.4](canonical-formats.md#34-signing-keys-and-key-ids): `key_id` (64 hex), `purpose = LOG_SIGNING`, `algorithm = ED25519`, `public_key` (32 bytes), `activated_at`, `retired_at`, `compromised_since`, `introduced_by`; `created_at` | PK `key_id`; `UNIQUE public_key` (public keys only; private keys are files, SEC-K1); the published key set (§3.7) is built from these rows | — |
| `log_head` | S | `community_id`, `next_idx`, `head_hash`, `last_logged_at`, `updated_at` | PK `community_id`; `next_idx = 0 ⇔ head_hash IS NULL ⇔ last_logged_at IS NULL`; the next entry's `logged_at = greatest(clock_timestamp(), last_logged_at)` | — |
| `log_entry` | F | `community_id`, `idx`, `prev_idx` (generated), `entry_type` (one of the entry types of [canonical formats §6.3](canonical-formats.md#63-entry-types-and-payloads)), `source_id` (UUID of the fact the entry records; for `KEY_ROTATED` and `OPERATOR_NOTICE` a UUID generated for the event), `prev_hash`, `payload bytea` (the JCS bytes of the payload object; `payload_hash` = tagged hash of these bytes), `entry_hash`, `logged_at` (header `logged_at`, non-decreasing along the log) | PK `(community_id, idx)`; `UNIQUE (community_id, idx, entry_hash)`; `UNIQUE (community_id, entry_type, source_id)` (= state machines §9.2 `source_type`); **FK `(community_id, prev_idx, prev_hash) → (community_id, idx, entry_hash)`**: gap-free and hash-linked by the database | — |
| `private_leaf` | F | `market_id`, `seq`, `leaf_kind`, `source_id`, `community_id`, `leaf_hash`, `t` | PK `(market_id, seq, leaf_kind)`; `UNIQUE source_id` | — |
| `signed_head` | F | `community_id`, `idx`, `entry_hash`, `key_id`, `signature`, `signed_at` | PK `(community_id, idx, key_id)`: one head per index and key, so the same entry can be re-signed with a new key after a key compromise ([canonical formats §3.6](canonical-formats.md#36-compromise-and-loss)); FK to the exact log entry and hash, so a second `entry_hash` for an index is impossible | — |
| `receipt` | F | `id`, `community_id`, `user_id`, `receipt_type`, `source_id`, `body`, `key_id`, `signature`, `created_at` | `UNIQUE (user_id, receipt_type, source_id)` | `(user_id, community_id, created_at)` |
| `report` | S, PD | `id`, `community_id`, `reporter_user_id`, `target_type`, `target_id`, `category`, `details`, `status`, `created_at`, `handled_by_user_id`, `handled_at` | `OPEN ⇔ handled_at IS NULL` | `(community_id, created_at) WHERE status = 'OPEN'` |
| `moderation_action` | F | `id`, `community_id`, `actor_user_id`, `action`, `target_type`, `target_id`, `report_id`, `reason`, `t` | — | — |
| `hidden_content` | F | `target_type`, `target_id`, `community_id`, `moderation_action_id`, `hidden_at` | PK `(target_type, target_id)` | — |
| `review_request` | S, PD | SEC-MO6: `submitter_user_id`, `item_type`, `payload jsonb`, `matched_categories`, `status`, `expires_at`, `decided_at`, `decided_by_user_id` | `PENDING ⇔ decided_at IS NULL` | — |
| `audit_event` | F (prefix-pruned) | SEC-AL1: `seq`, `at`, `actor_kind`, `actor_id`, `action`, `target_type`, `target_id`, `community_id`, `request_id`, `ip_hash`, `user_agent_summary`, `reason`, `case_id`, `details`, `prev_hash`, `entry_hash` | PK `seq`; `UNIQUE entry_hash`; system actor ⇔ no actor id. Chain verified by `invariant_check` (no FK, because pruning removes a prefix) | `(at)`, `(actor_id, at)` |
| `audit_checkpoint` | F | `pruned_until_seq`, `entry_hash`, `pruned_at` | PK `pruned_until_seq` | — |
| `csp_report` | E | `id`, `received_at`, `directive`, `blocked_uri` | — | — |
| `outbox_message` | E, PD | `id`, `dedupe_key`, `channel ∈ {EMAIL, IN_APP}`, `user_id`, `template`, `payload`, `created_at`, `available_at`, `attempts`, `last_error`, `sent_at`, `dead_at` | `UNIQUE dedupe_key`; not both sent and dead | `(available_at) WHERE sent_at IS NULL AND dead_at IS NULL` |
| `notification` | E | `id`, `user_id`, `community_id`, `kind`, `payload`, `dedupe_key`, `created_at`, `read_at` | `UNIQUE dedupe_key` | `(user_id, created_at DESC)` |
| `idempotency_record` | E | §9 | PK `(user_id, key)` | `(expires_at)` |
| `job_item_failure` | E | `item_type`, `item_id`, `attempts`, `first_failed_at`, `last_failed_at`, `last_error`, `next_attempt_at`, `quarantined_at` | PK `(item_type, item_id)` | — |
| `system_flag` | S | `name ∈ {settlement_frozen}`, `active`, `reason`, `set_at`, `set_by` | PK `name` | — |
| `worker_heartbeat` | S | `worker_id`, `started_at`, `beat_at` | PK `worker_id` | — |
| `invariant_check_run` | F | `id`, `started_at`, `finished_at`, `ok`, `failures jsonb` | — | — |
| `data_export` | E, PD | `id`, `user_id`, `community_id`, `status`, `requested_at`, `ready_at`, `expires_at`, `blob_key`, `bundle_sha256` | `READY ⇔ blob_key and ready_at` | — |
| `deletion_request` | S | `user_id`, `requested_at`, `effective_at ≥ requested_at + 7 d`, `cancelled_at`, `executed_at` | PK `user_id`; not both cancelled and executed | — |
| `deletion_journal` | E | `id`, `kind`, `subject_id`, `executed_at` | — | `(executed_at)` |
| `community_closure_record` | S | `community_id` (no FK; outlives the community), `closed_at`, `deleted_at`, `final_head_idx`, `final_head_hash` | PK `community_id` | — |

## 5. Privileges and append-only enforcement

### 5.1 Roles

| Role | Login | Used by | Rights |
|---|---|---|---|
| `yapbet_owner` | no (migrations `SET ROLE` to it) | `migrate` one-shot during deployment (SEC-DB1) | owns schema and all objects; DDL |
| `yapbet_app` | via a login role that is a member | `api`, `worker` | `SELECT` everywhere; class grants below; `EXECUTE ledger_lock_accounts`, `yb_now`; no DDL, no `TRUNCATE` |
| `yapbet_maintenance` | via a login role | `retention` and account-deletion steps of the worker (separate connection pool), restore tooling | `SELECT`; `UPDATE` on personal-data columns only (column grants); `DELETE` on retention tables; no ledger writes |
| `yapbet_readonly` | via a login role | support queries, exports of the restore drill | `SELECT` |
| backup, exporter | created by operations ([deployment and operations](deployment-and-operations.md)) | pgBackRest, `pg_monitor` | outside this DDL |

`REVOKE ALL … FROM PUBLIC` on the schema, tables and functions.

### 5.2 Grant classes for `yapbet_app`

| Class | Tables | Grant |
|---|---|---|
| Fact / insert-only | `community_policy`, `invitation_use`, `membership_cmid`, `market_rules`, `market_position`, `prediction`, `forecast_revision`, `challenge_cancel_consent`, `resolution`, `dispute_claim`, `dispute_reviewer_claim`, `challenge_decider_nomination`, `dispute_vote`, `dispute_verdict`, `evidence_item`, `correction`, `entry`, `settlement`, `settlement_line`, `forecast_score`, `log_entry`, `private_leaf`, `signed_head`, `receipt`, `moderation_action`, `hidden_content`, `audit_event`, `audit_checkpoint`, `invariant_check_run`, `csp_report`, `deletion_journal` | `INSERT` |
| Fact, column-restricted | `posting` (all columns except `created_txid`), `ledger_account` (all except `balance`) | `INSERT (columns)`; **no `UPDATE`** on `ledger_account` at all |
| State | `app_user`, `staff_grant`, `community`, `membership`, `invitation`, `market`, `challenge`, `dispute`, `market_comment`, `log_head`, `report`, `review_request`, `outbox_message`, `notification`, `job_item_failure`, `system_flag`, `data_export`, `deletion_request`, `passkey_credential`, `user_session`, `login_request`, `webauthn_challenge`, `rate_counter`, `ip_hash_key`, `worker_heartbeat`, `community_closure_record`, `market_published_aggregate` | `INSERT, UPDATE` |
| Ephemeral | `idempotency_record`, `job_item_failure`, `market_published_aggregate`, `challenge_block`, `webauthn_challenge`, `passkey_credential` | `+ DELETE` |

Locking a row with `SELECT … FOR UPDATE/SHARE` requires `UPDATE` privilege. `yapbet_app` has none on
`ledger_account`, so account locks are taken through `ledger_lock_accounts(uuid[])` (`SECURITY DEFINER`), which
locks the given accounts `ORDER BY id` — the lock order of state machines §8.1 step 4 is therefore implemented in one
place.

### 5.3 Triggers

| Trigger | Tables | Guarantees |
|---|---|---|
| `forbid_fact_mutation` (row, `BEFORE UPDATE OR DELETE`; statement, `BEFORE TRUNCATE`) | every fact table | no role, including the owner and superusers acting through SQL, can update, delete or truncate facts. Exceptions: `yapbet_maintenance` may set personal-data columns to `NULL` and set `erased_at` (and nothing else, checked column by column); `DELETE` by `yapbet_maintenance` on tables created with the `retention` argument (`audit_event`, `invitation_use`); `DELETE` by the owner when `SET yapbet.purge_community = '<community id>'` matches the row (end-of-retention purge, PRV-CC3) |
| `forbid_column_change` | `community`, `membership`, `market`, `challenge`, `dispute` | identity and rule columns never change |
| `market_transition`, `challenge_transition`, `dispute_transition` | state tables | only transitions of the state machines; terminal states final; `last_seq`, `last_event_at` monotonic; challenge `F`, `A` set once |
| `market_terminal_check`, `challenge_terminal_check` (deferred) | `market`, `challenge` | at commit: terminal ⇒ escrow = 0; `SETTLED` ⇔ settlement row |
| `posting_balanced` (deferred) | `posting` | at commit: Σ = 0, ≥ 2 entries, shape per kind, accounts belong to the posting's item/member (ACC-1…3) |
| `entry_same_tx` | `entry` | entries only in the posting's own transaction |
| `entry_apply` (`SECURITY DEFINER`) | `entry` | applies the amount to `ledger_account.balance`; the balance `CHECK` rejects negatives immediately (ACC-4) |
| `entry_escrow_terminal` (deferred) | `entry` | at commit: no points remain in the escrow of a terminal item |
| `ledger_account_guard` | `ledger_account` | starts at 0; only `balance` changes and only from `entry_apply`; never deleted except purge |
| `policy_allowance_fixed`, `membership_not_staff` | `community_policy`, `membership` | allowance fixed after v1; staff cannot be members |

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
| Create community | — (new rows) | community, policy v1, membership (OWNER), cmid, log head, issuance + member accounts | `ALLOWANCE` | `COMMUNITY_CREATED` + join entry |
| Join by invitation (SEC-I5) | community `FOR UPDATE`; invitation `FOR UPDATE`; accounts | membership (create/reactivate), cmid, `invitation.uses + 1`, invitation_use, member account on first join | `ALLOWANCE` on first join only (key `allowance:{c}:{u}`) | `MEMBER_JOINED` |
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
| Operator correction | community `FOR SHARE`; issuance + member account; log head | correction | `CORRECTION` | correction entry |
| Community closure | community `FOR UPDATE` | `closed_at`; invitations revoked | — | `COMMUNITY_CLOSED` |
| Account deletion execution | community `FOR UPDATE` per community the user owns (ownership transfer), then per item as needed | tombstone `app_user`, memberships `LEFT`, deletion journal | — | membership entries |

A transaction never locks two markets or challenges (state machines §8.1). Consequences: community closure only
sets `closed_at`; each open item is voided (`COMMUNITY_CLOSED`) by `advance` in its own transaction (§8.2).
Account deletion withdraws/declines the user's `OPEN` challenges one per transaction before the tombstone
transaction (PRV-DL2).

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

One `worker` process in the alpha ([deployment and operations](deployment-and-operations.md)); every job is safe
with more. The loop: every 30 s (and at start) run `advance_due`; continuously run `outbox_dispatch`; run scheduled
jobs (`invariant_check` hourly and at start, `signed_heads` daily and after close/settle, `hidden_aggregates` every
30 min, `retention` daily, `season_finalise` per [reputation](reputation.md)) under their advisory lock; write
`worker_heartbeat` every 30 s. Each job item is its own transaction; a job never holds a transaction open across
items or across network calls.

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
| account deletion | mid-way between per-item transactions | some challenges withdrawn, tombstone not yet written | the deletion request stays due (`effective_at` passed, `executed_at IS NULL`); resumes |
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
| Baseline | revision `0001` = the schema part of [`ddl.sql`](schema/ddl.sql) (sections 1–16); cluster roles are created once by the deployment bootstrap, not by migrations |
| Immutability | an applied migration is never edited; CI fails if a revision file that exists on `main` changes (`git diff --exit-code` against the merge base for `migrations/versions/`); fixes are new revisions |
| Expand/contract | a release only adds: tables, nullable columns or columns with defaults, new constraints as `NOT VALID` then `VALIDATE CONSTRAINT`, domain values by adding a new constraint before dropping the old; removals and renames happen in a later release when no running version uses the old shape ([operations](deployment-and-operations.md)) |
| Transactions | migrations run in one transaction where PostgreSQL allows; `CREATE INDEX CONCURRENTLY` runs in its own non-transactional revision; `SET lock_timeout = '5s'` at the top of every revision so a migration never queues behind live traffic indefinitely |
| Append-only data | migrations never `UPDATE`/`DELETE` fact rows (the triggers forbid it); data backfills go into new columns or new tables |
| Role | migrations run as `yapbet_owner`; grants for new tables are part of the same revision (a test asserts every table is in exactly one grant class of §5.2) |
| Down | a downgrade exists for the latest revision (development aid); production never runs down-migrations |
| Tests | `T-MIG-01…05` in [test strategy §3.11](test-strategy.md#311-l14-migrations-t-mig): head from empty equals the reference DDL (`pg_dump --schema-only`, normalised); upgrade of a populated previous head keeps invariants; previous release runs against the new schema; downgrade of the last revision; app role still without DDL rights |

The reference `ddl.sql` is a `psql` script (`\set ON_ERROR_STOP`, role bootstrap); it is not run by Alembic.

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
| `prediction`, `forecast_revision`, `settlement_line`, `posting` | 12, 13 | kept, linked to the tombstone | community deletion (purge) |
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
| whole community | 9–21 | owner purge with `yapbet.purge_community` | end of read-only retention (PRV-CC3); `community_closure_record` remains |

Log payloads, receipts and commitments contain ids, `cmid`s, hashes and amounts only; commitments to personal text
are salted ([canonical formats](canonical-formats.md)), so erasing the text leaves nothing recoverable in the log.

## 12. Names-hidden markets

State machines §8.4 and [privacy requirements §2](privacy-requirements.md) are modelled as follows:

| Concern | Model |
|---|---|
| Prediction and revision facts | stored in `prediction` / `forecast_revision` like Open markets (settlement needs them) |
| Community log | **no** `log_entry` per prediction or revision; instead one `private_leaf (market_id, seq, leaf_kind, source_id, leaf_hash)` per fact, written in the same transaction; the log head is not locked for these actions (no per-prediction log timing) |
| Commitment | `MARKET_CLOSED` commits to the Merkle root over the market's leaves in ascending `leaf_hash` order (C3; names-hidden leaves carry no `seq`, so receipts reveal no market-wide position, [canonical formats §5.2](canonical-formats.md#52-prediction-leaves-c2)); members verify inclusion of their own leaves from receipts |
| Pseudonyms | `market_position.participant_no` ("Participant n", order of first prediction) and `pmid` are stored when first assigned and never recomputed (SEC-K3) |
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
