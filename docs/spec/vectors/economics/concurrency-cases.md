# Concurrency and crash acceptance cases (M1 PostgreSQL integration)

Status: **DRAFT (M0.5)**. Acceptance cases for layer L5 (`T-CONC`) and L12 (`T-CRASH`) of the
[test strategy](../../test-strategy.md#34-l5-concurrency-t-conc-and-l6-property-tests-t-prop). Ids `T-CONC-01…09` and
`T-CRASH-01…05` keep the meaning given there; this file states them precisely and adds `T-CONC-10…20` and
`T-CRASH-06…11`. Every race of [state machines §8.2](../../domain-state-machines.md#82-races-and-their-outcomes) is
covered (index in §4). Locks and transactions: [database design §6–8](../../database-design.md#6-transactions-per-operation);
ledger: [accounting invariants](../../accounting-invariants.md).

## 1. Harness

| Item | Rule |
|---|---|
| Database | real PostgreSQL (same major as production), template database migrated once per session; tests connect as `yapbet_app` |
| Clock | `yb_now()` test clock ([test strategy §2.1](../../test-strategy.md#21-test-clock)); "at `close_at − 1 µs`" means the test sets the offset so that `yb_now()` returns that value |
| Interleaving | named **pause points** (test builds only): `after_item_lock`, `after_account_lock`, `before_log_append`, `before_commit`, `after_commit`. A transaction reaching a pause point waits on a barrier released by the test. "B blocks on X" is asserted by reading `pg_locks`/`pg_stat_activity` (`wait_event_type = 'Lock'`) for B's backend before releasing A |
| Crash | `SIGKILL` of the API or worker process at a failpoint; `docker kill` for PostgreSQL |
| After every case | `invariant_check` (accounting §7, Q1–Q14 and ACC-10) returns no violation; no `40P01` was raised unless the case says so |
| Notation | A, B, C = concurrent transactions/requests; "→" = order of events; `INV(…)` = invariants asserted |

Fixture "standard community": 4 active members `u1…u4`, each with 1 000 available points (policy defaults:
`min_stake 1`, `stake_cap 250`, dispute window 48 h), market `M` (`OPEN`, resolver `u4`, `close_at = T`), unless a
case says otherwise.

## 2. Concurrency cases (`T-CONC`)

| Id | Setup | Interleaving | Expected | Invariants |
|---|---|---|---|---|
| T-CONC-01 prediction vs close | `M` with `close_at = T`; worker running | (a) clock at `T − 1 µs`: A = prediction by `u1`, paused `after_item_lock`; B = worker `advance(M)` blocks on the market lock; release A → A commits; B runs close. (b) clock at `T`: same order. (c) B first: worker holds the lock at `T`, A blocks, then sees `CLOSED` | (a) A accepted with `t < T`, then `MARKET_CLOSED` entry; prediction is in the C3 set. (b) A's `advance` closes the market first; A gets `MARKET_CLOSED`; B finds nothing to do. (c) A gets `MARKET_CLOSED`. Never: an accepted prediction with `t ≥ close_at`, or a prediction not in the closed set | ACC-11; log: `PREDICTION_ACCEPTED` index < `MARKET_CLOSED` index |
| T-CONC-02 last points, one market, two sessions | `u1` available 10 | A and B: two predictions by `u1` on `M`, 10 each, different idempotency keys; A paused `after_account_lock`; B blocks on the market lock (step 2), not on the account | A accepted; B `INSUFFICIENT_BALANCE`; `u1` available 0; escrow 10 | ACC-4, ACC-5, ACC-9 |
| T-CONC-03 same request concurrently, one key | `u1` | A and B: identical prediction requests with the same `Idempotency-Key`, started together | exactly one prediction, one `STAKE` posting, one `idempotency_record`; both responses identical (status and body); whichever lost either blocked on the market lock and found the record (step 1 re-read) or hit `23505` on the record insert and returned the stored response | ACC-3, ACC-7; one receipt |
| T-CONC-04 two settlement workers | `M` `PROPOSED` with window ended; predictions on both sides | worker A and worker B both select `M` as candidate; A takes the lock (`SKIP LOCKED` makes B skip) — variant: B uses `FOR UPDATE` without `SKIP LOCKED` (request-time `advance` by a member) and blocks, then sees `SETTLED` | one `settlement` row, one `settle:{M}` posting, one `MARKET_SETTLED` entry, one set of scores; B's request returns the settled state | ACC-6, ACC-7, ACC-8, ACC-10 |
| T-CONC-05a dispute vs window end | `M` `PROPOSED`, `window_ends_at = W`; `u2` is a participant | A = dispute by `u2` at `W − 1 µs` paused `after_item_lock`; B = worker blocks → (i) release A: A disputes (`DISPUTED`), B finds the window decision no longer due. (ii) clock at `W`: A's `advance` settles first; A gets `DISPUTE_WINDOW_CLOSED` | exactly one of {dispute, settlement}; never a dispute on a settled market | ACC-6; dispute row iff status `DISPUTED` |
| T-CONC-05b proposal vs admin fallback | `M` `CLOSED`, clock ≥ `resolve_by + 72 h`; resolver `u4` and eligible admin `u3` | A = proposal by `u4`, B = fallback proposal by `u3`, released together | first to take the lock creates the `resolution`; the other gets `INVALID_STATE`; `UNIQUE (resolution.market_id)` backs it | one resolution |
| T-CONC-05c decision vs moderation removal | `M` `DISPUTED` with named reviewer `u3` | A = verdict `CONFIRM` by `u3`, B = moderation removal | first wins: either `WINNER`/refund settlement by the verdict, or `EVENT_VOID` (`MODERATION_REMOVED`); the other gets `INVALID_STATE` | ACC-6, ACC-7; one settlement |
| T-CONC-06 challenge accept vs withdraw vs expiry | challenge `X` `OPEN`, `a = 100`, `c = 60`, `accept_deadline = D` | at `D − 1 µs`: A = accept `F = 30` by opponent, B = withdraw by proposer, C = worker expiry; all start together; variant at `D` | exactly one transition: `ACCEPTED` (postings ACCEPT 30, RELEASE 50) or `WITHDRAWN` (RELEASE 100) or, at `D`, `EXPIRED`; the others get `INVALID_STATE` or `CHALLENGE_EXPIRED`; the accept at `D` is never applied | ACC-5, ACC-6, ACC-14; `challenge:{X}:release` at most once |
| T-CONC-07 policy change vs market creation | community at policy v1 | A = policy change (community `FOR UPDATE`, If-Match v1) paused `before_commit`; B = market creation blocks on community `FOR SHARE`; release A | B's market records `policy_version = 2`; if B ran first, it records 1 and A still commits v2; never a market with a version that did not exist at its creation | FK to `community_policy`; `community.version` incremented once |
| T-CONC-08 parallel log appends | 4 Open markets in one community | 20 concurrent actions (predictions, revisions, comments are not logged, proposals) across the markets | log indexes `0…n` gap-free; every `prev_hash` matches; each source appears once | FK `(prev_idx, prev_hash)`; `UNIQUE (community_id, entry_type, source_id)` |
| T-CONC-09 lock-order soak (nightly) | 3 communities, 10 members, markets and challenges in all states | random mix of every operation, worker running, 60 s, 16 connections | zero `40P01` and zero lock timeouts; all invariants hold | all ACC |
| T-CONC-10 two tabs, cap boundary | `u1` position 200 on `M` (cap 250) | A = +50, B = +50 on the same side, different keys, concurrent | whichever takes the market lock first is accepted (position 250); the other is rejected by the cap rule (it sees the first one's effect). Variant A = +20, B = +30: both accepted, position 250 | ACC-5; position = Σ predictions |
| T-CONC-11 balance exhaustion across two markets | `u1` available 10; markets `M1`, `M2` | A = 10 on `M1`, B = 10 on `M2`; A paused `after_account_lock`; B holds the `M2` lock and blocks on `u1`'s account; release A | A accepted; B `INSUFFICIENT_BALANCE` after the account lock; never a negative balance — with the application check disabled (test-only flag), B fails on `CHECK (balance >= 0)` with `23514` and rolls back | ACC-4, ACC-9 |
| T-CONC-12 forecast revision vs close | `u1` has a position; clock near `T` | as T-CONC-01 with a revision | revision accepted iff `t < T`; the scored revision is the last with `t < T` | ACC-11; [reputation §2.3](../../reputation.md#23-which-revision-is-scored-p-5) |
| T-CONC-13 accept vs proposer's balance change | challenge `X` `OPEN` (`a = 100` locked), proposer available 0 after other stakes | A = accept by opponent; B = proposer prediction on `M` using their last points | both commit (different item and account locks); acceptance never checks the proposer's balance; `a` was already in escrow | ACC-5 for `X` and `M` |
| T-CONC-14 member leaves with a position, decision pending | `M` `DISPUTED`; `u2` participant; vote open with eligible voters `u1`, `u3` | A = `u3` leaves (community `FOR UPDATE`); B = vote by `u3` (community `FOR SHARE` first) | if A first: B rejected (not an active member); if B first: vote counted, then `u3` leaves. `u2`'s position stays; payouts go to `u2`'s retained account | ACC-8; eligibility evaluated under the lock |
| T-CONC-15 key reuse with a different payload | `u1` | (a) sequential: request R1 (stake 10, key K) commits; R2 (stake 20, same K). (b) concurrent: R1 and R2 start together | (a) R2 → `IDEMPOTENCY_KEY_REUSED`, nothing applied. (b) exactly one of R1/R2 applied; the other gets `IDEMPOTENCY_KEY_REUSED` (fingerprint differs from the stored one) — never both, never a merged effect | one `idempotency_record`; ACC-7 |
| T-CONC-16 request-time advance vs worker | `M` `OPEN`, clock at `T + 1 s`, worker lagging | A = comment request on `M` (runs `advance`), B = worker `advance(M)` | exactly one `MARKET_CLOSED`; the result does not depend on which ran first (state machines §1.2) | one log entry per transition |
| T-CONC-17 mutual cancel vs close | challenge `ACCEPTED`, proposer consented; `close_at = C` | at `C − 1 µs`: A = opponent's consent; B = worker close | A first: `CANCELLED_MUTUAL`, `REFUND` of `A` and `F`; B first (or A at `C`): `CLOSED`, consent lapses, nothing refunded | ACC-5, ACC-6 |
| T-CONC-18 names-hidden prediction vs log append | names-hidden market `H` and Open market `M` in one community | A = prediction on `H`; B = prediction on `M`; A paused `before_commit` | B is not blocked by A (A does not lock `log_head`); A writes a `private_leaf`, no `log_entry`; log index advances only for B | log has no entry referencing A's prediction |
| T-CONC-19 settlement vs freeze | `M` due to settle; invariant check about to fail | A = worker settles `M` paused `before_commit`; B = `invariant_check` sets `settlement_frozen` | documented best-effort ([accounting §7](../../accounting-invariants.md#7-invariant-checks)): A may commit (it read the flag before B committed); every settlement transaction that starts after B commits returns `SETTLEMENT_FROZEN` / skips | flag row and failed run row committed together |
| T-CONC-20 community closure vs prediction | standard community | A = closure (community `FOR UPDATE`) paused `before_commit`; B = prediction blocks on community `FOR SHARE`; release A | B sees `closed_at` and is rejected; open markets are voided (`COMMUNITY_CLOSED`) one per transaction by `advance_due`; no transaction locks two markets | ACC-6 for every voided market |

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
| T-CRASH-08 inside a multi-posting transition | challenge `X` `OPEN`, `a = 100`, `c = 60` | failpoint between the `CHALLENGE_ACCEPT` and `CHALLENGE_RELEASE` inserts of H2, `SIGKILL` | nothing of the acceptance exists (status `OPEN`, escrow 100, opponent balance unchanged); a retried acceptance applies both postings | ACC-5, ACC-14 |
| T-CRASH-09 account deletion in progress | `u2` with two `OPEN` challenges and a market position; deletion effective | worker killed after the first challenge was withdrawn | on restart the deletion resumes: second challenge withdrawn, tombstone written once, deletion journal once; the position stays and settles to the tombstone account later | ACC-6 for the challenges; [privacy §7](../../privacy-requirements.md#7-account-deletion) |
| T-CRASH-10 poison item | `M` whose settlement raises a deterministic error (test-only fault injection in `settle()`) | worker loops | backoff `30 s, 60 s, …`; after 8 attempts `quarantined_at` set and `PoisonItem` alert; other due items keep being processed; after the fault is removed, `jobs retry` settles `M` once | other items unaffected; ACC-7 |
| T-CRASH-11 crash during invariant check | ledger deliberately corrupted in a test database (as owner, triggers disabled) | kill the worker during the check, restart | the next run reports the violation, writes one failed `invariant_check_run` and sets the freeze flag in the same transaction; no partial state (flag without run row or vice versa) | `system_flag` and `invariant_check_run` consistent |

## 4. Coverage of state machines §8.2

| Race (state machines §8.2) | Case |
|---|---|
| Prediction vs close | T-CONC-01 |
| Two predictions by the same member in different tabs | T-CONC-02, T-CONC-10 |
| Same request retried | T-CONC-03, T-CONC-15, T-CRASH-03 |
| Prediction in market A vs B using the last points | T-CONC-11 |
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
