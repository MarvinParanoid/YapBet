# Domain Model

> **Superseded in part by the [YapChain-first architecture](yapchain-first.md) (M0.5.1, 2026-12-02):** points communities and the issuance account are removed; see [database design](../spec/database-design.md).

Status: **PROPOSED (M0.3)**. Conceptual model; table and column names are indicative, not a schema. Money
rules follow M0.2 ([economic model](../research/m0.2-economic-model.md),
[settlement invariants](../research/m0.2-settlement-invariants.md)); this document assigns them to entities,
transactions and enforcement layers.

## 1. Principles

1. **One ledger, two assets, no bridge.** Every balance has an `asset`: `POINTS` or `YAP`. A community chooses
   its asset at creation and can never change it. No posting may contain entries in two assets (DB check), so
   points can never become YAP (D4).
2. **Append-only facts, derived state.** Predictions, revisions, postings, resolutions, disputes and log
   entries are inserted, never updated or deleted (except personal-data erasure, §7). Current state (balances,
   market status) is derived or cached with constraints that keep it consistent.
3. **Server sequence is time.** Ordering inside a market uses a per-market sequence number assigned under a row
   lock; `server_time` is recorded but the close rule compares the sequencer's timestamp with `close_at`
   (INV-9). Client clocks are never trusted.
4. **Integer money.** `BIGINT` minor units (yip for YAP; points use the same 10⁶ sub-units so one engine serves
   both, D-M4 proposal). Intermediate products use arbitrary precision in the application.

## 2. Entities

### 2.1 Identity and communities

| Entity | Key fields | Notes |
|---|---|---|
| `user` | id, display_name, locale, created_at, adult_confirmed_at, status | No wallet fields. |
| `login_identity` | user_id, kind (`email`/`passkey`/`telegram`), subject, verified_at | Authentication only. |
| `community` | id, name, asset (`POINTS`/`YAP`), visibility_default, created_by, status (`ACTIVE`/`ARCHIVED`/`DELETED`) | `asset` immutable. |
| `community_policy` | community_id, version, stake_cap rules, dispute_window, who_may_create, member_markets_allowed, … | Versioned; markets reference the version in force at creation. |
| `membership` | community_id, user_id, role (`OWNER`/`ADMIN`/`MEMBER`), joined_at, left_at, pseudonym_key | Minimum community size 2 (D-M8) is a policy for opening markets, not a constraint on rows. |
| `invitation` | community_id, token_hash, created_by, expires_at, max_uses, uses, revoked_at | Token stored hashed. |
| `user_address` (stage 3) | user_id, asset=`YAP`, address, verified_by_deposit_tx, added_at, cooling_off_until | Self-custody exit address. |

### 2.2 Markets, challenges, predictions

| Entity | Key fields | Notes |
|---|---|---|
| `market` | id, community_id, kind (`POOL`), visibility (`OPEN`/`ANONYMOUS`/`BLIND`), state, seq_counter, close_at, resolve_by, rules_version_id, created_by | State machine §3.1. |
| `market_rules` | id, market_id, version, canonical_text, criteria, outcomes (K=2 in UI), resolver_policy, ambiguity_rule, subject_member_id, subject_consent_at, created_at, commitment_hash | **Immutable** rows. Version 1 is fixed before the first prediction; later versions are append-only *clarifications* that do not change outcomes (material change = cancel and recreate). |
| `challenge` | id, community_id, proposer_id, opponent_id, backed_outcome, a, c, F, A, acceptance_deadline, close_at, state, rules_version_id, arbiter_id (optional) | State machine §3.2 (M0.2 §4.2). |
| `prediction` | id, market_id \| challenge_id, member_id, seq, server_time, outcome, stake, client_idempotency_key, receipt_id | Stake adds are new rows ("stake increments"); stakes cannot be withdrawn before close (M0.2 §7). |
| `forecast_revision` | id, market_id \| challenge_id, member_id, seq, probability (basis points), server_time | All revisions kept; the last valid one before close is scored (P-5). |

### 2.3 Resolution

| Entity | Key fields | Notes |
|---|---|---|
| `resolution` | id, market_id \| challenge_id, proposed_by, outcome (`k` / `CANCELLED` / `INVALID`), event_time_claimed, proposed_at, window_ends_at, state, final_at | State machine §3.3. |
| `evidence` | id, resolution_id \| dispute_id, kind (url/file/text), content_hash, added_by | Files stored privately; hash in the log. |
| `dispute` | id, resolution_id, opened_by, criterion_ref, reason, reviewer_id, decision, decided_at | One open dispute per participant per resolution. |

### 2.4 Money

| Entity | Key fields | Notes |
|---|---|---|
| `ledger_account` | id, asset, kind (`user`, `market`, `challenge`, `pending_withdrawal`, `operator_fees`, `operator_equity`, `chain_reserve`, `suspense_deposit`), owner ref, balance (cached) | `CHECK (balance >= 0)` for all kinds except `chain_reserve` (contra) — §6. |
| `posting` | id, idempotency_key (unique), kind, asset, created_at, reason ref | Sum of entries = 0 (deferred constraint trigger or application + periodic check). |
| `entry` | posting_id, account_id, amount (signed) | — |
| `settlement` | id, market_id \| challenge_id, resolution_id, kind (`SETTLED`/`ECONOMIC_VOID`/`EVENT_VOID`), outcome_valid, total, residual, input_root, output_root, posting_id | One per market (`UNIQUE(market_id)`); deterministic from inputs (INV-5). |
| `escrow_obligation` (view) | per market/challenge: Σ open stakes; per user: owed payouts (escrow models only) | Derived from ledger accounts. |

### 2.5 Reputation

| Entity | Key fields | Notes |
|---|---|---|
| `forecast_score` | member_id, market_id \| challenge_id, season_id, probability_bp, outcome, brier (exact rational or 10⁻⁶ fixed point), scored_at, withdrawn_at | Created at finalization if `outcome_valid`; withdrawn if later cancelled. |
| `season` | community_id, starts_at, ends_at | Leaderboards: economic (net results) and skill (Brier, P-4 thresholds), computed views. |

### 2.6 Evidence log, receipts, anchoring, audit

| Entity | Key fields | Notes |
|---|---|---|
| `log_entry` | community_id, index, prev_hash, type, payload_canonical, payload_hash, entry_hash, server_time | Hash chain per community ([verifiable markets](verifiable-markets.md)). Insert-only. |
| `signed_head` | community_id, index, entry_hash, signed_at, signature, key_id | Periodic and on demand. |
| `receipt` | id, member_id, log_index, entry_hash, signed_head_ref, delivered_at | User-held copy is the evidence; server copy for convenience. |
| `commitment` | market_id, kind (`RULES`/`PREDICTION_SET`/`RESOLUTION`/`SETTLEMENT`), root, salt_ref, log_index | — |
| `anchor` (stage 1+) | id, period, root_of_heads, tx_intent_id, tx_id, height, block_time | Public anchoring. |
| `audit_event` | actor, action, target, at, ip_hash | Admin/moderation/security actions; separate from the member-visible log. |

### 2.7 Chain (stage 1+; see accounting)

`deposit` (tx_id unique, sender, amount, memo_code, state), `withdrawal` (user, address, amount, fee, state),
`tx_intent` (key unique, kind, to, amount, memo, nonce, state), `tx_attempt` (intent_id, signed_bytes, tx_id,
expires_at_ms, state).

## 3. State machines

### 3.1 Market (pool)

```mermaid
stateDiagram-v2
  [*] --> DRAFT
  DRAFT --> PENDING_CONSENT: names a member (D6)
  PENDING_CONSENT --> DRAFT: member declines → edit
  PENDING_CONSENT --> OPEN: member consents
  DRAFT --> OPEN: publish (rules v1 committed)
  OPEN --> CLOSED: close_at reached (sequencer)
  OPEN --> CANCELLED: admin/creator cancel before close
  CLOSED --> RESOLUTION_PROPOSED: resolver proposes
  CLOSED --> CANCELLED: resolve_by + grace passed, no resolver
  RESOLUTION_PROPOSED --> DISPUTED: dispute opened in window
  RESOLUTION_PROPOSED --> FINAL: window ends, no dispute
  DISPUTED --> FINAL: reviewer decides (confirm/change/INVALID)
  DISPUTED --> CANCELLED: no eligible reviewer (safe fallback)
  FINAL --> SETTLED: settlement posting committed
  CANCELLED --> SETTLED: refunds posted (event void)
  SETTLED --> [*]
```

- Predictions are accepted only in `OPEN` with `seq_time < close_at`.
- `FINAL` with outcome `CANCELLED`/`INVALID` settles as event void; with a valid outcome as
  settled or economic void (M0.2 §4.1 evaluation order).
- A finalized resolution can be reopened only by an explicit operator **correction** procedure (bug or proven
  fraud), which posts a reversing settlement and is logged; never silently.

### 3.2 Two-person challenge

As M0.2 §4.2 (P-2 approved), with resolution added:

```mermaid
stateDiagram-v2
  [*] --> OPEN: create (a escrowed)
  OPEN --> ACCEPTED: opponent accepts F (A = floor(a·F/c); a−A released)
  OPEN --> DECLINED: opponent declines
  OPEN --> WITHDRAWN: proposer withdraws
  OPEN --> EXPIRED: deadline
  ACCEPTED --> VOID_MUTUAL: both consent before close
  ACCEPTED --> CLOSED: close_at
  CLOSED --> AWAITING_CONFIRMATION: outcome proposed by either party
  AWAITING_CONFIRMATION --> FINAL: other party confirms / window ends silently
  AWAITING_CONFIRMATION --> DISPUTED: other party disagrees
  DISPUTED --> FINAL: agreed arbiter decides
  DISPUTED --> VOID_EVENT: no arbiter / no agreement (safe fallback)
  FINAL --> SETTLED
  DECLINED --> SETTLED
  WITHDRAWN --> SETTLED
  EXPIRED --> SETTLED
  VOID_MUTUAL --> SETTLED
  VOID_EVENT --> SETTLED
```

Concurrent operations are serialized by the challenge row lock; the first valid one wins, others get
`NOT_OPEN` (M0.2 rule).

### 3.3 Resolution and dispute

`PROPOSED → (window) → FINAL` or `PROPOSED → DISPUTED → DECIDED → FINAL`; a resolution is never edited — a
changed outcome is a new resolution row linked to the dispute decision.

### 3.4 Prediction

`ACCEPTED` (on insert) → `SETTLED` / `REFUNDED` (via settlement). There is no "pending" prediction in I0/I2.
(Under on-chain stake models a prediction would need `SUBMITTED → ACCEPTED | LATE_REFUND`; not recommended.)

### 3.5 Withdrawal and transaction intent (stage 3)

Withdrawal: `REQUESTED → APPROVED (step-up, cooling-off) → INTENT_CREATED → FINAL | REJECTED`.
Intent and attempts: [accounting §6](accounting-and-settlement.md#6-on-chain-operations-intents-outbox-and-reconciliation).

## 4. Invariants and where they are enforced

| Invariant | DB constraint | Application logic | Chain / external verification |
|---|---|---|---|
| Balance ≥ 0 (INV-2) | `CHECK` on cached balance, updated in the same transaction as entries | posting service computes and locks accounts in id order | — |
| Postings balance to zero (INV-1) | deferred constraint trigger per posting | posting service | — |
| Single asset per posting | `CHECK` via trigger (all entries' accounts same asset) | — | — |
| Idempotency of stakes, settlements, intents | `UNIQUE(idempotency_key)`, `UNIQUE(settlement.market_id)`, `UNIQUE(tx_intent.key)` | same-key-different-content = error | — |
| Close boundary (INV-9) | — | row lock + sequencer; compare sequencer time with `close_at` | prediction-set commitment at close (detectability) |
| Rules immutable | no `UPDATE` grants on `market_rules`, `log_entry`, `posting`, `entry`; insert-only role | clarifications as new versions | rules commitment in the log / anchor |
| Deterministic settlement (INV-5) | — | pure function; stored `input_root`/`output_root` | members can recompute from exported data |
| Payout ≤ collateral (INV-3) | `CHECK` market account ≥ 0 | settlement asserts Σ out = Σ in | — |
| Reserve conservation (INV-4, YAP) | — | reconciliation job | on-chain reserve balance (public) |
| Exactly one success per intent (INV-6) | `UNIQUE(intent.nonce)` per sender | outbox | (sender, nonce) executes at most once (YapChain C7) |
| No user may stake in a market they resolve (policy) | — | permission check | — |
| Log append-only and chained | `UNIQUE(community_id, index)`; `prev_hash` FK-like check | log service under lock | signed heads; public anchors |
| Points never become YAP | community.asset immutable (trigger); single-asset postings | no conversion endpoint exists | — |

## 5. Transaction boundaries

Each line is one PostgreSQL transaction (`READ COMMITTED` plus explicit row locks; locks taken in a fixed order
— market/challenge, then ledger accounts by id — to avoid deadlocks).

| Operation | Inside the transaction | Outside (after commit) |
|---|---|---|
| Place stake + forecast | lock market; check state/time/caps/membership/D6/permission; next `seq`; insert prediction and revision; posting `user → market`; append log entry; create receipt | deliver receipt, notify |
| Revise forecast only | lock market; check open; insert revision; log entry; receipt | — |
| Create challenge | insert challenge; posting `user → challenge`; log; receipt | notify opponent |
| Accept challenge | lock challenge; check `OPEN`, deadline; posting opponent `F`; posting release `a − A`; state; log | notify |
| Close market (worker) | lock market; state `CLOSED`; compute prediction-set root; log entry (commitment) | notify resolver |
| Propose resolution | insert resolution + evidence hashes; state; log | notify participants |
| Finalize | lock market; compute settlement (pure); insert settlement + posting(s); insert/withdraw forecast scores; state `SETTLED`; log (resolution + settlement commitments) | notify, receipts |
| Cancel | as finalize with event-void refunds | — |
| Request withdrawal (S2) | lock user account; posting `user → pending`; insert withdrawal + intent | gateway processes intent |
| Deposit final (S2) | insert deposit (unique tx_id); posting `chain_reserve → user` or `→ suspense` | notify |

External effects (email, chain) happen only after commit, driven by durable rows (outbox pattern), never
inside the transaction.

## 6. Ledger accounts per asset

For each asset separately: `user` (proposed, D24: points balances per user **per community**, YAP balances per
user **globally** — [accounting §1](accounting-and-settlement.md#1-balances-and-accounts)), `market:<m>`,
`challenge:<c>`, and for YAP only `pending_withdrawal:<w>`, `operator_fees`, `operator_equity`,
`chain_reserve` (contra), `suspense_deposit`. Points: the allowance is a posting from a per-community
`issuance:points` account (allowed negative, the only one), which makes "the operator can print points"
explicit (INV-1 does not apply to points).

> Mode note (D121): this paragraph describes the removed points design. A STANDALONE deployment reintroduces a single
> `ISSUANCE` account for isolated internal game currency, bounded by an immutable cap and feeding only the grant budget
> ([standalone contract](../spec/standalone-contract.md)); YAPCHAIN_BACKED is unchanged and nothing can mint YAP.

## 7. Personal data and erasure

Insert-only tables conflict with erasure requests. Approach: personal data (names, emails, free-text reasons,
evidence files) lives in mutable tables referenced by id; log entries and commitments contain only ids, hashes
and amounts. Erasure replaces personal fields with tombstones; hashes remain (and are salted so they cannot be
brute-forced back to text). Whether a salted hash is still personal data is a legal question (M0.1 risks §13).

## 8. Points prototype compatibility

The prototype uses exactly this model with `asset = POINTS`, no chain tables, and the same settlement,
ledger, log and receipt code. A later YAP community is a *new* community (or season) with `asset = YAP`;
nothing migrates balances. History of points communities stays readable and is labelled "points".
