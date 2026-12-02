# Concurrency, crash and chain acceptance cases (M1 PostgreSQL and YapChain integration)

Status: **REVISED (M0.5.1, YapChain-first)**. Acceptance cases for layer L5 (`T-CONC`) and L12 (`T-CRASH`) of the
[test strategy](../../test-strategy.md#34-l5-concurrency-t-conc-and-l6-property-tests-t-prop), and the chain-gateway
cases `T-CHAIN`. Ids `T-CONC-01…09` and `T-CRASH-01…05` keep the meaning given there; this file states them
precisely and adds `T-CONC-10…27`, `T-CRASH-06…11` and `T-CHAIN-01…14`. Every race of
[state machines §8.2 and §11.5](../../domain-state-machines.md#82-races-and-their-outcomes) is covered (index in §5).
Amounts are yip (1 YAP = 1 000 000 yip); the M0.2 mechanisms are unchanged. Locks and transactions: [database design §6–8](../../database-design.md#6-transactions-per-operation);
ledger: [accounting invariants](../../accounting-invariants.md).

## 1. Harness

| Item | Rule |
|---|---|
| Database | real PostgreSQL (same major as production), template database migrated once per session; tests connect as `yapbet_app` |
| Clock | `yb_now()` test clock ([test strategy §2.1](../../test-strategy.md#21-test-clock)); "at `close_at − 1 µs`" means the test sets the offset so that `yb_now()` returns that value |
| Interleaving | named **pause points** (test builds only): `after_item_lock`, `after_account_lock`, `before_log_append`, `before_commit`, `after_commit`. A transaction reaching a pause point waits on a barrier released by the test. "B blocks on X" is asserted by reading `pg_locks`/`pg_stat_activity` (`wait_event_type = 'Lock'`) for B's backend before releasing A |
| Crash | `SIGKILL` of the API or worker process at a failpoint; `docker kill` for PostgreSQL |
| After every case | `invariant_check` (accounting §7, Q1–Q22 and ACC-10) returns no violation; for `T-CHAIN` cases also a conclusive `reserve_reconcile` run with `ok = true` (unless the case expects a failure); no `40P01` was raised unless the case says so |
| Chain | a local `yapchain-testnet-2` network (containers, own full node + a second node) and a fault-injecting proxy between the gateway and the node (drop, delay, duplicate responses); validators can be stopped to stall the chain; the gateway uses the CLI bridge ([YapChain-first §5.1](../../../architecture/yapchain-first.md#51-boundary)). Failpoints in the gateway: `after_bind`, `after_persist`, `after_broadcast`, `before_record` |
| Notation | A, B, C = concurrent transactions/requests; "→" = order of events; `INV(…)` = invariants asserted |

Fixture "standard community": 4 active members `u1…u4`, each with 100 YAP (100 000 000 yip) available from a
deposit (policy defaults: `min_stake` 10 000, `stake_cap` 25 000 000, dispute window 48 h), market `M` (`OPEN`,
resolver `u4`, `close_at = T`), unless a case says otherwise. Fixture "funded reserve": hot reserve with the members'
deposits, grant budget 1 000 YAP, fee float 5 YAP, a cold and an anchor address.

## 2. Concurrency cases (`T-CONC`)

| Id | Setup | Interleaving | Expected | Invariants |
|---|---|---|---|---|
| T-CONC-01 prediction vs close | `M` with `close_at = T`; worker running | (a) clock at `T − 1 µs`: A = prediction by `u1`, paused `after_item_lock`; B = worker `advance(M)` blocks on the market lock; release A → A commits; B runs close. (b) clock at `T`: same order. (c) B first: worker holds the lock at `T`, A blocks, then sees `CLOSED` | (a) A accepted with `t < T`, then `MARKET_CLOSED` entry; prediction is in the C3 set. (b) A's `advance` closes the market first; A gets `MARKET_CLOSED`; B finds nothing to do. (c) A gets `MARKET_CLOSED`. Never: an accepted prediction with `t ≥ close_at`, or a prediction not in the closed set | ACC-11; log: `PREDICTION_ACCEPTED` index < `MARKET_CLOSED` index |
| T-CONC-02 last YAP, one market, two sessions | `u1` available 100 000 | A and B: two predictions by `u1` on `M`, 100 000 each, different idempotency keys; A paused `after_account_lock`; B blocks on the market lock (step 2), not on the account | A accepted; B `INSUFFICIENT_BALANCE`; `u1` available 0; escrow 100 000 | ACC-4, ACC-5, ACC-9 |
| T-CONC-03 same request concurrently, one key | `u1` | A and B: identical prediction requests with the same `Idempotency-Key`, started together | exactly one prediction, one `STAKE` posting, one `idempotency_record`; both responses identical (status and body); whichever lost either blocked on the market lock and found the record (step 1 re-read) or hit `23505` on the record insert and returned the stored response | ACC-3, ACC-7; one receipt |
| T-CONC-04 two settlement workers | `M` `PROPOSED` with window ended; predictions on both sides | worker A and worker B both select `M` as candidate; A takes the lock (`SKIP LOCKED` makes B skip) — variant: B uses `FOR UPDATE` without `SKIP LOCKED` (request-time `advance` by a member) and blocks, then sees `SETTLED` | one `settlement` row, one `settle:{M}` posting, one `MARKET_SETTLED` entry, one set of scores; B's request returns the settled state | ACC-6, ACC-7, ACC-8, ACC-10 |
| T-CONC-05a dispute vs window end | `M` `PROPOSED`, `window_ends_at = W`; `u2` is a participant | A = dispute by `u2` at `W − 1 µs` paused `after_item_lock`; B = worker blocks → (i) release A: A disputes (`DISPUTED`), B finds the window decision no longer due. (ii) clock at `W`: A's `advance` settles first; A gets `DISPUTE_WINDOW_CLOSED` | exactly one of {dispute, settlement}; never a dispute on a settled market | ACC-6; dispute row iff status `DISPUTED` |
| T-CONC-05b proposal vs admin fallback | `M` `CLOSED`, clock ≥ `resolve_by + 72 h`; resolver `u4` and eligible admin `u3` | A = proposal by `u4`, B = fallback proposal by `u3`, released together | first to take the lock creates the `resolution`; the other gets `INVALID_STATE`; `UNIQUE (resolution.market_id)` backs it | one resolution |
| T-CONC-05c decision vs moderation removal | `M` `DISPUTED` with named reviewer `u3` | A = verdict `CONFIRM` by `u3`, B = moderation removal | first wins: either `WINNER`/refund settlement by the verdict, or `EVENT_VOID` (`MODERATION_REMOVED`); the other gets `INVALID_STATE` | ACC-6, ACC-7; one settlement |
| T-CONC-06 challenge accept vs withdraw vs expiry | challenge `X` `OPEN`, `a = 1 000 000`, `c = 600 000`, `accept_deadline = D` | at `D − 1 µs`: A = accept `F = 300 000` by opponent, B = withdraw by proposer, C = worker expiry; all start together; variant at `D` | exactly one transition: `ACCEPTED` (postings ACCEPT 300 000, RELEASE 500 000) or `WITHDRAWN` (RELEASE 1 000 000) or, at `D`, `EXPIRED`; the others get `INVALID_STATE` or `CHALLENGE_EXPIRED`; the accept at `D` is never applied | ACC-5, ACC-6, ACC-14; `challenge:{X}:release` at most once |
| T-CONC-07 policy change vs market creation | community at policy v1 | A = policy change (community `FOR UPDATE`, If-Match v1) paused `before_commit`; B = market creation blocks on community `FOR SHARE`; release A | B's market records `policy_version = 2`; if B ran first, it records 1 and A still commits v2; never a market with a version that did not exist at its creation | FK to `community_policy`; `community.version` incremented once |
| T-CONC-08 parallel log appends | 4 Open markets in one community | 20 concurrent actions (predictions, revisions, comments are not logged, proposals) across the markets | log indexes `0…n` gap-free; every `prev_hash` matches; each source appears once | FK `(prev_idx, prev_hash)`; `UNIQUE (community_id, entry_type, source_id)` |
| T-CONC-09 lock-order soak (nightly) | 3 communities, 10 members, markets and challenges in all states | random mix of every operation, worker running, 60 s, 16 connections | zero `40P01` and zero lock timeouts; all invariants hold | all ACC |
| T-CONC-10 two tabs, cap boundary | `u1` position 20 000 000 on `M` (cap 25 000 000) | A = +5 000 000, B = +5 000 000 on the same side, different keys, concurrent | whichever takes the market lock first is accepted (position 25 000 000); the other is rejected by the cap rule (it sees the first one's effect). Variant A = +2 000 000, B = +3 000 000: both accepted, position 25 000 000 | ACC-5; position = Σ predictions |
| T-CONC-11 balance exhaustion across two markets in two communities (cross-community double spending) | `u1` available 100 000; markets `M1` in community A, `M2` in community B | A = 100 000 on `M1`, B = 100 000 on `M2`; A paused `after_account_lock`; B holds the `M2` lock and blocks on `u1`'s account; release A | A accepted; B `INSUFFICIENT_BALANCE` after the account lock; never a negative balance — with the application check disabled (test-only flag), B fails on `CHECK (balance >= 0)` with `23514` and rolls back | ACC-4, ACC-9 |
| T-CONC-12 forecast revision vs close | `u1` has a position; clock near `T` | as T-CONC-01 with a revision | revision accepted iff `t < T`; the scored revision is the last with `t < T` | ACC-11; [reputation §2.3](../../reputation.md#23-which-revision-is-scored-p-5) |
| T-CONC-13 accept vs proposer's balance change | challenge `X` `OPEN` (`a = 1 000 000` locked), proposer available 0 after other stakes | A = accept by opponent; B = proposer prediction on `M` using their last YAP | both commit (different item and account locks); acceptance never checks the proposer's balance; `a` was already in escrow | ACC-5 for `X` and `M` |
| T-CONC-14 member leaves with a position, decision pending | `M` `DISPUTED`; `u2` participant; vote open with eligible voters `u1`, `u3` | A = `u3` leaves (community `FOR UPDATE`); B = vote by `u3` (community `FOR SHARE` first) | if A first: B rejected (not an active member); if B first: vote counted, then `u3` leaves. `u2`'s position stays; payouts go to `u2`'s retained account | ACC-8; eligibility evaluated under the lock |
| T-CONC-15 key reuse with a different payload | `u1` | (a) sequential: request R1 (stake 100 000, key K) commits; R2 (stake 200 000, same K). (b) concurrent: R1 and R2 start together | (a) R2 → `IDEMPOTENCY_KEY_REUSED`, nothing applied. (b) exactly one of R1/R2 applied; the other gets `IDEMPOTENCY_KEY_REUSED` (fingerprint differs from the stored one) — never both, never a merged effect | one `idempotency_record`; ACC-7 |
| T-CONC-16 request-time advance vs worker | `M` `OPEN`, clock at `T + 1 s`, worker lagging | A = comment request on `M` (runs `advance`), B = worker `advance(M)` | exactly one `MARKET_CLOSED`; the result does not depend on which ran first (state machines §1.2) | one log entry per transition |
| T-CONC-17 mutual cancel vs close | challenge `ACCEPTED`, proposer consented; `close_at = C` | at `C − 1 µs`: A = opponent's consent; B = worker close | A first: `CANCELLED_MUTUAL`, `REFUND` of `A` and `F`; B first (or A at `C`): `CLOSED`, consent lapses, nothing refunded | ACC-5, ACC-6 |
| T-CONC-18 names-hidden prediction vs log append | names-hidden market `H` and Open market `M` in one community | A = prediction on `H`; B = prediction on `M`; A paused `before_commit` | B is not blocked by A (A does not lock `log_head`); A writes a `private_leaf`, no `log_entry`; log index advances only for B | log has no entry referencing A's prediction |
| T-CONC-19 settlement vs freeze | `M` due to settle; invariant check about to fail | A = worker settles `M` paused `before_commit`; B = `invariant_check` sets `settlement_frozen` | documented best-effort ([accounting §7](../../accounting-invariants.md#7-invariant-checks)): A may commit (it read the flag before B committed); every settlement transaction that starts after B commits returns `SETTLEMENT_FROZEN` / skips | flag row and failed run row committed together |
| T-CONC-20 community closure vs prediction | standard community | A = closure (community `FOR UPDATE`) paused `before_commit`; B = prediction blocks on community `FOR SHARE`; release A | B sees `closed_at` and is rejected; open markets are voided (`COMMUNITY_CLOSED`) one per transaction by `advance_due`; no transaction locks two markets | ACC-6 for every voided market |
| T-CONC-21 withdrawal vs prediction, last YAP | `u1` available 1 000 000 | A = withdrawal request gross 1 000 000 (step-up done), B = prediction 1 000 000 on `M`; A paused `after_account_lock` | B blocks on `u1`'s account (after taking the market lock); A commits; B `INSUFFICIENT_BALANCE`. Reverse order: the withdrawal fails `INSUFFICIENT_BALANCE`. Never both, never negative | ACC-4, ACC-17, ACC-22 |
| T-CONC-22 two withdrawal requests | `u1` available 10 YAP, daily limit 15 YAP | A = 8 YAP, B = 8 YAP, different keys, concurrent | the second sees the first's effect under the account lock: balance 2 YAP → `INSUFFICIENT_BALANCE`. Variant 5 + 5 YAP: both accepted; a third 6 YAP fails the daily limit (counted under the same lock) | ACC-17 |
| T-CONC-23 deposit ingested by two workers | one executed deposit `chain_tx` | two `chain_ingest` workers process it concurrently | one `deposit` row (`UNIQUE (tx_id)`), one `DEPOSIT_CREDIT`; the loser gets `23505`, re-reads and finds the same effect | ACC-15, ACC-16 |
| T-CONC-24 grant on two parallel sign-up completions | invited user `u5`, budget ≥ 2 grants | two completions (two tabs) | one `welcome_grant`, one `GRANT` posting (`UNIQUE (user_id)`, key `grant:{u5}`) | ACC-19 |
| T-CONC-25 grant caps under concurrency | per-inviter cap 1 for `u1`; two invitees of `u1` complete sign-up together | both take the `GRANT_BUDGET` account lock in turn | first `CREDITED`, second `REFUSED` (`INVITER_CAP`); never two credited | ACC-19; budget ≥ 0 |
| T-CONC-26 reconciliation fails while a withdrawal is being approved | withdrawal `W` `REQUESTED`; a deliberate ledger/chain mismatch | A = approval of `W` paused `after_item_lock`; B = `reserve_reconcile` raises `withdrawals_frozen` | if B commits first, A reads the flag under the withdrawal lock and leaves `W` queued; if A commits first, the gateway reads the flag before signing and signs nothing; no attempt is signed while frozen | `system_flag` and the failed run committed together |
| T-CONC-27 suspense attribution vs return | deposit `D` in `SUSPENSE` | A = staff attribution, B = staff return, concurrent | the deposit row lock serialises them: one wins (`CREDITED` + credit, or a return obligation), the other gets `INVALID_STATE`; the DB rejects an attribution once a return obligation exists | ACC-16 |

## 3. Crash cases (`T-CRASH`)

| Id | Setup | Crash | Expected after restart | Invariants |
|---|---|---|---|---|
| T-CRASH-01 before settlement commit | `M` due to settle | worker `SIGKILL` at `before_commit` of the settlement transaction | nothing of the settlement exists (no row, posting, lines, log entry, outbox); `M` still due; the restarted worker settles exactly once | ACC-6, ACC-7, ACC-10 |
| T-CRASH-02 after commit, before notification | as 01 | `SIGKILL` at `after_commit`, before `outbox_dispatch` runs | settlement exists once; outbox rows exist; after restart each email is sent at least once and at most once per provider idempotency key; in-app notifications exist exactly once | ACC-7; `UNIQUE dedupe_key` |
| T-CRASH-03 API during prediction | `u1` | API `SIGKILL` (i) at `before_commit`, (ii) at `after_commit` before the response | client retries with the same key: (i) applied once by the retry; (ii) the stored response is returned, no second prediction | one prediction, one posting, ACC-7 |
| T-CRASH-04 PostgreSQL killed under load | T-CONC-09 workload | `docker kill` of PostgreSQL; restart | crash recovery replays WAL; no partial transaction visible; all invariants hold; clients' retries with their keys converge | all ACC; log chains valid |
| T-CRASH-05 one of two workers killed mid-batch | 30 due items; two workers | kill worker A while it holds the lock of item 7 | worker B skips item 7 while A's backend is alive, processes it after PostgreSQL ends A's session (lock released); no item processed twice; items A committed stay committed | one transition per due deadline |
| T-CRASH-06 worker double run | two worker processes started with the same configuration | both run all schedules | singleton jobs (`invariant_check`, `signed_heads`, `retention`, `hidden_aggregates`, `season_finalise`) run in one process at a time (advisory lock); `advance_due` and `outbox_dispatch` share work without duplicates; one signed head per `(community, idx)` | `PRIMARY KEY (community_id, idx)` on `signed_head` |
| T-CRASH-07 outbox after provider acceptance | email message pending | `SIGKILL` after the provider accepted, before `sent_at` committed | after the 5-min lease the message is sent again with the same provider idempotency key; with a provider that ignores keys a duplicate email is accepted and counted (metric) — never a lost email | `attempts` incremented |
| T-CRASH-08 inside a multi-posting transition | challenge `X` `OPEN`, `a = 1 000 000`, `c = 600 000` | failpoint between the `CHALLENGE_ACCEPT` and `CHALLENGE_RELEASE` inserts of H2, `SIGKILL` | nothing of the acceptance exists (status `OPEN`, escrow 1 000 000, opponent balance unchanged); a retried acceptance applies both postings | ACC-5, ACC-14 |
| T-CRASH-09 account deletion in progress | `u2` with two `OPEN` challenges and a market position; deletion effective | worker killed after the first challenge was withdrawn | on restart the deletion resumes: second challenge withdrawn, tombstone written once, deletion journal once; the position stays and settles to the tombstone account later | ACC-6 for the challenges; [privacy §7](../../privacy-requirements.md#7-account-deletion) |
| T-CRASH-10 poison item | `M` whose settlement raises a deterministic error (test-only fault injection in `settle()`) | worker loops | backoff `30 s, 60 s, …`; after 8 attempts `quarantined_at` set and `PoisonItem` alert; other due items keep being processed; after the fault is removed, `jobs retry` settles `M` once | other items unaffected; ACC-7 |
| T-CRASH-11 crash during invariant check | ledger deliberately corrupted in a test database (as owner, triggers disabled) | kill the worker during the check, restart | the next run reports the violation, writes one failed `invariant_check_run` and sets the freeze flag in the same transaction; no partial state (flag without run row or vice versa) | `system_flag` and `invariant_check_run` consistent |

## 4. Chain gateway cases (`T-CHAIN`)

Setup for all: "funded reserve"; withdrawal `W` of 10 YAP by `u1` to a verified, existing address (fee 1 000 yip),
`APPROVED`, obligation `O` created; gateway sender `hot` with `next_nonce = n`. "Proof" = a final block on the own node
with block time `> expires_at_ms` and `nonce(hot) ≤ n` ([state machines §11.3](../../domain-state-machines.md#113-chain-obligation-and-intent-gateway)).

| Id | Setup / fault | Expected | Invariants |
|---|---|---|---|
| T-CHAIN-01 crash before persist | gateway `SIGKILL` at `after_bind` (intent `PLANNED` with nonce `n`, nothing signed) | on restart the same intent is signed with the same nonce `n`; no second intent for `O` (`UNIQUE (obligation_id)`); `next_nonce = n + 1` | ACC-18, ACC-21 |
| T-CHAIN-02 crash after persist, before broadcast | `SIGKILL` at `after_persist` (attempt 1 stored, intent `SIGNED`) | restart broadcasts the **identical stored bytes**; no new signature; one execution | one attempt; ACC-17 |
| T-CHAIN-03 crash after broadcast, before record | `SIGKILL` at `after_broadcast`; the node accepts the transaction | restart re-broadcasts identical bytes ("already known" is not an error); the watcher sees the execution and sets `FINAL` (`SIGNED → FINAL` allowed); `chain_ingest` posts `WITHDRAWAL_FINAL` once | ACC-15, ACC-17 |
| T-CHAIN-04 ambiguous broadcast | proxy drops the broadcast response; then the index answers "not found" | intent `UNKNOWN`, never "failed"; the gateway keeps querying by `tx_id` and `executed(hot, n)`; it executes → `FINAL`; the member sees "sent, waiting for the network" | no second attempt while unproven (DB trigger) |
| T-CHAIN-05 expired window, nonce ≤ n | attempt 1 never reaches the chain (proxy drops it); time passes the expiry | after a final block with `T > expires_at_ms` and `nonce(hot) = n`: proof recorded on attempt 1, intent `NOT_EXECUTED`, attempt 2 signed with the **same nonce `n`** and a fresh window, then `FINAL`; the ledger moves only at `FINAL`. Variant: the proof is attempted with `nonce(hot) = n + 1` → the DB rejects it (`proof_nonce > n`) and the gateway escalates to T-CHAIN-06 | ACC-17, ACC-18; vector `LED-11` |
| T-CHAIN-06 foreign transaction on our nonce | a transaction signed outside the gateway with the hot key executes at nonce `n` before ours | the watcher records it (`chain_tx`); it is not an attempt of `O`; intent → `HALTED` (`nonce(hot) > n`, our `tx_id` not executed); all signing by `hot` stops; `ReserveMismatch` and key-compromise alerts; reconciliation `FAILED` until the owner records `RESERVE_LOSS` (or the transaction is otherwise explained); `W` stays owed in `pending_withdrawal` | ACC-18 fails until resolved; vector `LED-16` |
| T-CHAIN-07 chain stall | stop validators (no blocks) for 20 min, with `W` broadcast, a deposit sent by `u2`, and predictions running | predictions and settlements continue (internal); the deposit stays "on its way" (no credit); `W` stays `SENT`; anchors queue; alert after 15 min without blocks; withdrawals requested meanwhile queue (WD-5); on resume everything completes once; reconciliation inconclusive during the stall, never failed | all ACC |
| T-CHAIN-08 watcher double observation | two watcher instances (misconfiguration) or a restart that re-reads blocks | one `chain_tx` row per `tx_id` (primary key); the cursor never moves back; one deposit, one posting | ACC-15, ACC-16 |
| T-CHAIN-09 restore from backup with deposits and a withdrawal after the backup point | backup at height `B`; afterwards: two deposits final, `W` executed; restore the database to `B` | gateway stays stopped; the watcher re-scans from the restored cursor: both deposits ingested once; `W`'s execution matches no intent in the restored DB → it is re-imported from the gateway's intent journal (obligation, intent, attempt, `FINAL`, request and final postings) — never treated as foreign if the journal has it; then a conclusive reconciliation; only then is `withdrawals_frozen` lifted ([accounting §9.6](../../accounting-invariants.md#96-restore-from-backup)) | all ACC; ACC-20 |
| T-CHAIN-10 network identity mismatch | point the gateway at a node of another network (different `chain_id` or genesis hash) | refuses to sign or record anything; alert; no `chain_tx` rows | — |
| T-CHAIN-11 large deposit needs a second node | deposit ≥ `second_node_threshold`; second node unavailable | deposit stays `SEEN` (no posting); credited only after the second node confirms; reconciliation moves its cut below that block meanwhile | ACC-16 |
| T-CHAIN-12 fee changes between preview and signing | `W2` to a never-funded address (fee reserved 1 001 000); the address receives YAP from elsewhere before signing | signed fee 1 000; `WITHDRAWAL_FINAL` returns 1 000 000 yip to `u1`; the gateway never signs more than `max_fee` (DB rejects such an attempt) | ACC-17; vector `LED-08` |
| T-CHAIN-13 incomplete cut | reconciliation runs between `W`'s execution (height `h`) and its ingestion | the run is `INCONCLUSIVE` (`ok IS NULL`), no freeze; the next run after ingestion is `OK` | vector `LED-06` |
| T-CHAIN-14 amount beyond `BIGINT` | a test node emits a reserve transaction with amount 2⁶³ | the watcher stops at that block, cursor unchanged, alert; nothing credited ([accounting §3.5](../../accounting-invariants.md#35-units-and-limits-fail-closed)) | — |

## 5. Coverage of state machines §8.2 and §11.5

| Race (state machines §8.2) | Case |
|---|---|
| Prediction vs close | T-CONC-01 |
| Two predictions by the same member in different tabs | T-CONC-02, T-CONC-10 |
| Same request retried | T-CONC-03, T-CONC-15, T-CRASH-03 |
| Prediction in market A vs B using the last YAP | T-CONC-11 |
| Forecast revision vs close | T-CONC-12 |
| Proposal vs fallback proposal | T-CONC-05b |
| Dispute vs window end | T-CONC-05a |
| Reviewer decision vs moderation removal | T-CONC-05c |
| Two settlement workers | T-CONC-04, T-CRASH-05, T-CRASH-06 |
| Challenge accept vs withdraw vs expiry | T-CONC-06 |
| Challenge accept vs proposer's balance change | T-CONC-13 |
| Member leaves while holding a position | T-CONC-14 |
| Policy change vs market creation | T-CONC-07 |
| Log append from two items in one community | T-CONC-08, T-CONC-18 |

Additional races found while writing the design (not in §8.2): request-time vs worker `advance` (T-CONC-16),
mutual cancel vs close (T-CONC-17), settlement vs freeze (T-CONC-19), community closure vs actions (T-CONC-20).

| Race (state machines §11.5) | Case |
|---|---|
| Withdrawal vs prediction using the same last YAP | T-CONC-21 |
| Two withdrawal requests | T-CONC-22 |
| Deposit credited twice by two watcher instances | T-CHAIN-08, T-CONC-23 |
| Grant on two parallel sign-up completions | T-CONC-24 (caps: T-CONC-25) |
| Reconciliation fails while a withdrawal is being approved | T-CONC-26 |
| Gateway crash after broadcast, before recording | T-CHAIN-03 (and T-CHAIN-01, -02) |

Additional YAP races found while writing the design: suspense attribution vs return (T-CONC-27), incomplete
reconciliation cut (T-CHAIN-13), fee change between preview and signing (T-CHAIN-12).
