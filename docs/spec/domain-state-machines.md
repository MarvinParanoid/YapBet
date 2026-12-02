# Domain State Machines, Time and Concurrency

Status: **DRAFT (M0.5)**. Normative for the MVP. Builds on the M0.2 lifecycle (P-2), the M0.3
[domain model](../architecture/domain-model.md) and [resolution procedure](../architecture/resolution-and-disputes.md).
Changes from M0.3 are listed in §11. Names of enums: [spec conventions](README.md#enumerations-single-source-of-truth).

## 1. Principles

1. **One writer per item at a time.** Every state change of a market or challenge happens in one PostgreSQL
   transaction that holds that item's row lock (`SELECT … FOR UPDATE`). Ledger effects of the change are posted in
   the same transaction. There is no state change without its ledger and log effects, and no ledger or log effect
   without its state change.
2. **Time transitions are applied lazily and eagerly.** Each transaction that locks an item first calls
   `advance(item, now)`, which applies every transition that became due at `now` (close, window end, expiry), in
   order, *before* the requested action is validated. A background worker calls the same `advance` for due items.
   The result therefore never depends on worker lag: a late worker only delays notifications, not outcomes.
3. **Facts are appended.** Predictions, forecast revisions, resolutions, dispute claims, votes, decisions,
   postings and log entries are inserted and never updated. `status` columns on markets and challenges are cached
   state derived from those facts and protected by transition guards.
4. **Safe fallback.** When no trustworthy resolution is possible, the result is an **event void**: every stake is
   refunded and nothing is scored.
5. **Server sequence is the order.** Within a market, `seq` (assigned under the market lock) totally orders
   predictions and forecast revisions. Settlement tie-breaks use `seq` (M0.2 INV-5).

## 2. Authoritative time

| Rule | Statement |
|---|---|
| TIME-1 | The only clock that decides deadlines is the PostgreSQL server clock, read through the SQL function `yb_now()` **after** the item lock is acquired. In production `yb_now()` is exactly `clock_timestamp()`; test databases replace it with a controllable test clock, and the readiness check verifies the production definition ([operations](deployment-and-operations.md)). Application-server and client clocks are never compared with deadlines. |
| TIME-2 | Each market keeps `last_event_at`. The time recorded for an accepted action is `t = greatest(yb_now(), last_event_at)` and `last_event_at := t`. Recorded times are therefore monotonic per item even if the clock steps back; `seq` and time order agree. |
| TIME-3 | Deadlines are **exclusive** upper bounds for the actions they end: a prediction is accepted iff `t < close_at` (M0.2 INV-9); an acceptance iff `t < accept_deadline`; a dispute iff `t < window_ends_at`; a vote iff `t < vote_ends_at`. The transition that a deadline triggers applies when `t ≥ deadline`. |
| TIME-4 | `close_at`, `resolve_by`, deadlines and windows are stored as absolute `timestamptz` computed at the moment the triggering fact is recorded (e.g. `window_ends_at = proposal.t + dispute_window`). They are never recomputed from policy later. |
| TIME-5 | The database host runs NTP with slewing; a clock step of more than 1 s raises an operations alert. Correctness does not depend on NTP (TIME-2), fairness near deadlines does. |
| TIME-6 | API responses include `server_time`; clients display countdowns relative to it, never to the device clock. A client cannot extend a deadline by retrying: the retried request is evaluated at its own `t`. |

## 3. Market

### 3.1 States and transitions

```mermaid
stateDiagram-v2
  [*] --> PENDING_CONSENT: create (subject named)
  [*] --> OPEN: create (no subject) — rules v1 committed
  PENDING_CONSENT --> OPEN: subject consents
  PENDING_CONSENT --> REJECTED: subject declines / 72 h silence / creator withdraws
  OPEN --> CLOSED: t ≥ close_at
  OPEN --> SETTLED: cancel (creator before 1st prediction, admin, moderation) — event void
  CLOSED --> PROPOSED: resolver (or eligible admin after grace) proposes
  CLOSED --> SETTLED: t ≥ resolve_by + 144 h without proposal — event void
  CLOSED --> SETTLED: admin cancel / moderation — event void
  PROPOSED --> DISPUTED: participant disputes, t < window_ends_at
  PROPOSED --> SETTLED: t ≥ window_ends_at, no dispute — settle proposal
  DISPUTED --> SETTLED: decision (reviewer / vote / no reviewer → void)
  PROPOSED --> SETTLED: moderation — event void
  DISPUTED --> SETTLED: moderation — event void
  SETTLED --> [*]
  REJECTED --> [*]
```

There is no persisted `FINAL` state: finalising a resolution and settling it happen in one transaction (§7).

### 3.2 Transition table

`t` = recorded time (TIME-2). "Log" = the community-log entry type appended in the same transaction
([canonical formats §6](canonical-formats.md)). Guards are checked after `advance`.

| # | From | Event | Actor | Guards | Effects | To |
|---|---|---|---|---|---|---|
| M1 | — | create | active member | REQ-M2 validation; no subject | insert market, rules v1 (immutable); log `MARKET_OPENED` (rules commitment C1) | `OPEN` |
| M2 | — | create with subject | active member | REQ-M2; subject is active member ≠ creator; policy `member_markets_allowed` | insert market and rules v1 (not yet logged); notify subject; `consent_deadline = t + 72 h` | `PENDING_CONSENT` |
| M3 | `PENDING_CONSENT` | consent | subject | `t < consent_deadline` | log `MARKET_OPENED` (rules commitment includes consent) | `OPEN` |
| M4 | `PENDING_CONSENT` | decline / withdraw / `t ≥ consent_deadline` | subject / creator / time | — | nothing logged (no member saw the market except the subject; the rules row is kept for audit) | `REJECTED` |
| M5 | `OPEN` | `t ≥ close_at` | time | — | compute prediction-set commitment (C3); log `MARKET_CLOSED`; schedule "resolve" task | `CLOSED` |
| M6 | `OPEN` | creator cancel | creator | Open markets: no prediction accepted yet. Names-hidden markets: `t` before the first aggregate batch after opening (PRV-A3), whatever the predictions — the guard must not reveal whether anyone predicted | settle event void (`CREATOR_CANCELLED`); refunds any early predictions | `SETTLED` |
| M7 | `OPEN`, `CLOSED` | admin cancel | admin/owner | admin has no position, is not the subject; reason given | settle event void (`ADMIN_CANCELLED`) | `SETTLED` |
| M8 | any non-terminal | moderation removal | moderator | — | settle event void (`MODERATION_REMOVED`); hide content; log `MODERATION_ACTION` | `SETTLED` |
| M9 | `CLOSED` | propose | resolver; or eligible admin if `t ≥ resolve_by + 72 h` | proposer has no position unless `resolver_may_predict` and they are the resolver; ≥ 1 evidence; `event_time` (optional) `< close_at` | insert resolution (proposed outcome, event time, evidence hashes); `window_ends_at = t + dispute_window`; log `RESOLUTION_PROPOSED` | `PROPOSED` |
| M10 | `CLOSED` | `t ≥ resolve_by + 144 h` | time | no proposal | settle event void (`RESOLVER_UNAVAILABLE`) | `SETTLED` |
| M11 | `PROPOSED` | dispute | participant | `t < window_ends_at`; cites a criterion; not the proposer | insert dispute (`OPEN`) and claim; select decider (§6.2); log `DISPUTE_OPENED` | `DISPUTED` |
| M12 | `PROPOSED` | `t ≥ window_ends_at` | time | no dispute | settle with the proposed outcome (§7) | `SETTLED` |
| M13 | `DISPUTED` | join dispute | participant | `t < window_ends_at`, not already a claimant | insert claim; log `DISPUTE_JOINED` | `DISPUTED` |
| M14 | `DISPUTED` | decide | reviewer | eligible (§6.1) at decision time | insert decision (`CONFIRM` / `CHANGE` + outcome / `INVALID`); log `DISPUTE_DECIDED`; settle with the decided outcome | `SETTLED` |
| M15 | `DISPUTED` | vote closes (`t ≥ vote_ends_at` or all eligible voted) | time / last voter | — | majority outcome; tie or no votes → `INVALID`; log `DISPUTE_DECIDED` with the votes; settle | `SETTLED` |
| M16 | `DISPUTED` | no decider available (§6.2) | system | — | settle event void (`NO_ELIGIBLE_REVIEWER`) | `SETTLED` |

Submissions held by prohibited-topic screening (REQ-S1) are `review_request` records outside this state machine; the
market row is created by M1/M2 only when a moderator approves.

Clarifications (REQ-M4) are allowed in `OPEN`, `CLOSED`, `PROPOSED`, `DISPUTED` (log `RULES_CLARIFIED`); they never
change state. The complete list of log entry types, including membership, invitation, policy and operator entries,
is in [canonical formats §6](canonical-formats.md#6-community-log).
Comments never change state.

### 3.3 Guards that are easy to get wrong

- **Position test** = at least one accepted prediction in the market. Forecast revisions require a position.
- **Admin cancel after close** is allowed so that an admin can stop a market whose question turned out to be
  unresolvable; a resolution proposal already exists only in `PROPOSED`/`DISPUTED`, where cancellation is
  reserved to moderation (an admin with doubts disputes instead, if eligible, or the reviewer decides `INVALID`).
- **Event time.** If a proposal or decision carries `event_time`, predictions and revisions with `t ≥ event_time`
  are refunded and not scored (verifiable markets §3.1). `event_time` must be `< close_at`; a later event time
  is meaningless (the market was closed).

## 4. Prediction and forecast revision

A **prediction** is one accepted stake increment; a member's **position** in a market is the sum of their
predictions (one side only, REQ-P1).

| # | Event | Guards (all under the market lock, after `advance`) | Effects |
|---|---|---|---|
| P1 | place | status `OPEN` and `t < close_at`; active member; not subject unless allowed; not resolver unless allowed; not the named reviewer of a names-hidden market; same side as the existing position; `stake ≥ min_stake`; position + stake ≤ `stake_cap`; available balance ≥ stake; idempotency key unused (§9) | `seq := seq + 1`; insert prediction (`seq`, `t`, side, stake, optional probability); posting `member → market` (stake lock); if probability given, insert forecast revision with the same `seq`; log `PREDICTION_ACCEPTED` (Open markets) or record a private leaf (names-hidden, §8.4); receipt |
| P2 | revise forecast | status `OPEN` and `t < close_at`; member has a position; probability in 1…99 or `null` (withdraws the forecast) | `seq := seq + 1`; insert forecast revision; log `FORECAST_REVISED` (Open) or private leaf; receipt |

Prediction outcome after settlement (derived from the settlement lines, never stored as mutable state):

```mermaid
stateDiagram-v2
  [*] --> ACCEPTED
  ACCEPTED --> WON: WINNER, side = outcome, t < event_time
  ACCEPTED --> LOST: WINNER, side ≠ outcome, t < event_time
  ACCEPTED --> REFUNDED: ONE_SIDED_REFUND / NO_STAKES / EVENT_VOID
  ACCEPTED --> LATE_REFUNDED: t ≥ event_time (cutoff)
```

A forecast revision with `probability = null` means "no forecast" from then on; the scored forecast is the last
revision with `t < close_at` (and `t < event_time` if set); if that revision is `null`, nothing is scored.

## 5. Challenge

### 5.1 States and transitions

```mermaid
stateDiagram-v2
  [*] --> OPEN: create (a locked)
  OPEN --> ACCEPTED: opponent accepts F (A = floor(a·F/c) ≥ 1; a − A released)
  OPEN --> DECLINED: opponent declines (a released)
  OPEN --> WITHDRAWN: proposer withdraws (a released)
  OPEN --> EXPIRED: t ≥ accept_deadline (a released)
  ACCEPTED --> CANCELLED_MUTUAL: second party consents to cancel, t < close_at (refunds)
  ACCEPTED --> CLOSED: t ≥ close_at
  CLOSED --> PROPOSED: either party proposes outcome + evidence
  CLOSED --> SETTLED: t ≥ close_at + 14 days, no proposal — event void
  PROPOSED --> SETTLED: other party confirms, or t ≥ window_ends_at — settle
  PROPOSED --> DISPUTED: other party disagrees, t < window_ends_at
  DISPUTED --> SETTLED: arbiter / jointly accepted member decides, or no agreement within 48 h — event void
  ACCEPTED --> SETTLED: moderation — event void
  OPEN --> SETTLED: moderation — a released
```

`DECLINED`, `WITHDRAWN`, `EXPIRED`, `CANCELLED_MUTUAL` and `SETTLED` are terminal; the first four release or refund
all locked points in the same transaction, so a challenge never remains holding points in a terminal state.

### 5.2 Transition table

| # | From | Event | Actor | Guards | Effects | To |
|---|---|---|---|---|---|---|
| H1 | — | create | proposer | REQ-H1; `challenges_enabled`; opponent active member ≠ proposer; arbiter (optional) active member ∉ {proposer, opponent}; balance ≥ `a` | lock `a` (posting `proposer → challenge`); log `CHALLENGE_CREATED`; receipt | `OPEN` |
| H2 | `OPEN` | accept `F` | opponent | `t < accept_deadline`; `1 ≤ F ≤ c`; `A = floor(a·F/c) ≥ 1`; balance ≥ `F`; the client echoes the terms version it confirmed (§9.3) | posting `opponent → challenge` (`F`); posting `challenge → proposer` (`a − A`, if > 0); store `F`, `A`; log `CHALLENGE_ACCEPTED`; receipts | `ACCEPTED` |
| H3 | `OPEN` | decline | opponent | — | release `a`; log `CHALLENGE_DECLINED` | `DECLINED` |
| H4 | `OPEN` | withdraw | proposer | — | release `a`; log `CHALLENGE_WITHDRAWN` | `WITHDRAWN` |
| H5 | `OPEN` | `t ≥ accept_deadline` | time | — | release `a`; log `CHALLENGE_EXPIRED` | `EXPIRED` |
| H6 | `ACCEPTED` | consent to cancel | party | `t < close_at` | record consent; if both consented: refund `A` and `F`; log `CHALLENGE_CANCELLED` | `ACCEPTED` / `CANCELLED_MUTUAL` |
| H7 | `ACCEPTED` | `t ≥ close_at` | time | — | log `CHALLENGE_CLOSED`; pending cancel consents lapse | `CLOSED` |
| H8 | `CLOSED` | propose | either party | ≥ 1 evidence | insert resolution; `window_ends_at = t + dispute_window`; log `CHALLENGE_OUTCOME_PROPOSED` | `PROPOSED` |
| H9 | `CLOSED` | `t ≥ close_at + 14 d` | time | no proposal | event void (`RESOLVER_UNAVAILABLE`); log `CHALLENGE_SETTLED` | `SETTLED` |
| H10 | `PROPOSED` | confirm | the other party | `t < window_ends_at` | settle; log `CHALLENGE_SETTLED` | `SETTLED` |
| H11 | `PROPOSED` | `t ≥ window_ends_at` | time | no disagreement | settle (silence confirms); log `CHALLENGE_SETTLED` | `SETTLED` |
| H12 | `PROPOSED` | disagree | the other party | `t < window_ends_at`; reason | insert dispute; if an arbiter was accepted: decider = arbiter; else `agreement_deadline = t + 48 h`; log `CHALLENGE_DISPUTED` | `DISPUTED` |
| H13 | `DISPUTED` | nominate / accept a member as decider | parties | no arbiter; nominee eligible (no involvement); both parties named the same member; `t < agreement_deadline` | decider = nominee; log `CHALLENGE_DECIDER_ASSIGNED` | `DISPUTED` |
| H14 | `DISPUTED` | decide | decider | — | decision `CONFIRM` / `CHANGE` / `INVALID`; settle; log `CHALLENGE_SETTLED` | `SETTLED` |
| H15 | `DISPUTED` | `t ≥ agreement_deadline` with no decider, or `t ≥ decider_deadline` (decider assigned + 72 h) | time | — | event void (`CHALLENGE_NO_AGREEMENT`); log `CHALLENGE_SETTLED` | `SETTLED` |

Challenge settlement: winner receives `A + F`; event void refunds `A` to the proposer and `F` to the opponent
(M0.2 `TwoPersonChallenge`).

## 6. Resolution roles and disputes (pool markets)

### 6.1 Eligibility (evaluated at the time of the action, under the market lock)

| Role | Eligible iff |
|---|---|
| Resolver proposing | named resolver, active member, not the subject; holds no position unless `resolver_may_predict` |
| Fallback proposer (after resolve-by + 72 h) | active admin/owner with no position, not the subject |
| Reviewer | active member; no position; not the resolver or the proposer; not the subject; not a dispute claimant. In names-hidden markets the named reviewer is barred from predicting at all (P1, PRV-R2), so skipping them never reveals a position |
| Voter | same as reviewer, and active member when the vote opened |

### 6.2 Selecting the decider (M11)

1. The **named reviewer**, if eligible. They have 72 h; if they do not decide, step 2 applies.
2. **Eligible admins**: each is notified; the first to *claim* the dispute becomes the reviewer (claim is an
   explicit action, logged as `DISPUTE_DECIDER_ASSIGNED`, which also records the named reviewer and vote steps); 72 h after claiming without a decision, the claim lapses and the step repeats once
   with the other admins.
3. **Vote** of eligible members if there are ≥ 2: opens with `vote_ends_at = t + 48 h`; each eligible member votes
   `YES` / `NO` / `INVALID`; majority wins; ties and zero votes → `INVALID`. Votes are hidden until the vote closes.
   `DISPUTE_DECIDED` then lists individual votes in Open markets and **tallies only** in names-hidden markets
   (voters are by definition non-participants, so named votes would narrow down who predicted, PRV-R4). Dispute
   claimants in names-hidden markets appear in the log only by pseudonym.
4. Otherwise → event void `NO_ELIGIBLE_REVIEWER`.

Steps are tried in order; the transition from one step to the next is a time transition applied by `advance`.

## 7. Settlement and refunds

Settlement is a **single transaction** performed by the transition that finalises an outcome (M6–M8, M10, M12,
M14–M16 for markets; H9–H11, H14, H15 and moderation removal for challenges). Challenge terminal states `DECLINED`,
`WITHDRAWN`, `EXPIRED` and `CANCELLED_MUTUAL` (H3–H6) release or refund the locked points in their own transaction
with the same atomicity, but create **no** `settlement` row; only `SETTLED` items have one:

1. Lock the market (or challenge) row, then the affected ledger accounts in ascending id order.
2. Check `settlement` has no row for this item (`UNIQUE(item)`); if one exists, return it (idempotent no-op).
3. Load all predictions ordered by `seq` (stable: no prediction can be inserted without the market lock).
4. Compute the settlement with the pure function `settle(predictions, outcome, event_time)` — a port of the M0.2
   reference, checked against the [economic vectors](vectors/economics/).
5. Assert conservation: Σ payout lines = market account balance; each line ≥ 0; residual within bounds.
6. Insert `settlement` (kind, reason, outcome, void cause, totals, residual, input and output commitments), one
   posting `market → members` with one entry per member, forecast scores (if `scored`), status `SETTLED`.
7. Append the `MARKET_SETTLED` log entry (C4 + C5) and create receipts for the members.
8. Commit. Notifications are written to the outbox table and sent after commit.

Refunds are not a separate process: an event void, a one-sided refund and a late refund are settlement lines.
There is therefore no "partially refunded" state. A crash before commit leaves nothing; the worker retries `advance`
and the transaction runs again. A crash after commit leaves a complete settlement; retries see the unique row and
stop at step 2.

## 8. Ordering and concurrency

### 8.1 Lock order (deadlock avoidance)

Every transaction takes locks in this order and only in this order:

0. rate-limit counter rows (upsert), before any domain lock;
1. `community` row (`FOR SHARE`, or `FOR UPDATE` for policy, role and membership changes);
2. the item row (`market` or `challenge`) `FOR UPDATE`;
3. `membership` rows needed for eligibility, `FOR SHARE`;
4. ledger `account` rows `FOR UPDATE`, in ascending `id`;
5. the community-log head row `FOR UPDATE` (last of the domain locks, because it is the most contended);
6. the `idempotency_record` insert for the request, which commits with the effect.

Community closure (REQ-C8) never locks two items: it sets `closed_at` under the community lock, and the items it
cancels are then voided one per transaction by `advance` (each as an `ADMIN_CANCELLED`-style event void with cause
`COMMUNITY_CLOSED`).

Isolation level: `READ COMMITTED` with these explicit locks. A transaction that touches two items (none in the MVP)
is not allowed.

### 8.2 Races and their outcomes

| Race | Serialised by | Outcome |
|---|---|---|
| Prediction vs close (`t` near `close_at`) | market lock; `t` read after lock | accepted iff `t < close_at`; otherwise `MARKET_CLOSED`. The close worker and the prediction cannot both see `OPEN` with `t ≥ close_at` because `advance` runs first in both |
| Two predictions by the same member in different tabs | market lock + idempotency key | both accepted if keys differ and cap/balance allow; the second sees the first's effect on cap and balance |
| Same request retried | idempotency key (§9) | the stored response is returned; nothing is applied twice |
| Prediction in market A vs prediction in market B by one member, both using the last points | account lock | the second fails `INSUFFICIENT_BALANCE`; no negative balance |
| Forecast revision vs close | market lock | accepted iff `t < close_at` |
| Proposal vs fallback proposal by admin | market lock | first wins; second gets `INVALID_STATE` |
| Dispute vs window end | market lock | dispute accepted iff `t < window_ends_at`; otherwise the request triggers `advance`, which settles, and the dispute gets `DISPUTE_WINDOW_CLOSED` |
| Reviewer decision vs moderation removal | market lock | first wins; the later action gets `INVALID_STATE` |
| Two settlement workers | market lock + `UNIQUE(settlement.market_id)` | one settles; the other sees `SETTLED` after the lock and does nothing |
| Challenge accept vs withdraw vs expiry | challenge lock | first valid one wins (M0.2 rule); others get `INVALID_STATE` or `CHALLENGE_EXPIRED` |
| Challenge accept vs proposer's balance change | challenge holds `a` already locked | acceptance cannot fail for the proposer's balance; only the opponent's balance is checked |
| Member leaves while holding a position | community lock for membership change; market lock for later actions | positions stay; the departed member is no longer eligible as reviewer/voter; payouts go to their (retained) account |
| Policy change vs market creation | community lock (`FOR UPDATE` for policy change, `FOR SHARE` for creation) | the market records the policy version it saw |
| Log append from two items in one community | log head row lock (taken last) | appends serialise per community; index is gap-free |

### 8.3 Throughput consequence

Per-community log appends serialise all accepted actions inside a community. At closed-alpha sizes (2–30 members)
this is irrelevant; it is a known limit to measure in M1.8, not a guarantee.

### 8.4 Names-hidden markets and the log

In `NAMES_HIDDEN` markets individual predictions and forecast revisions are **not** appended to the community
log, because entry existence and timing would reveal activity (privacy rule PRV-T). Instead each one is a leaf
in the market's private prediction set: the member receives a signed receipt for it, and the `MARKET_CLOSED`
entry commits to the Merkle root of all leaves (C3). Members verify inclusion of their own leaves at close. The
reduced ordering evidence for these markets is a documented limitation ([canonical formats §11](canonical-formats.md)).

## 9. Idempotency and optimistic concurrency

### 9.1 Idempotency keys

Every state-changing request carries `Idempotency-Key` (UUID, client-generated per user intent, reused on retry).
The server stores `(user_id, key) → (request fingerprint, response)` for 24 h, inserted in the same transaction as
the effect. Same key + same fingerprint → stored response. Same key + different fingerprint → `IDEMPOTENCY_KEY_REUSED`.
Details: [API §5](api.md).

### 9.2 Internal keys

| Effect | Unique key |
|---|---|
| Allowance posting | `allowance:{community}:{user}` |
| Stake posting | `stake:{prediction_id}` |
| Challenge lock / accept / release / settle | `challenge:{id}:lock`, `challenge:{id}:accept`, `challenge:{id}:release` (either `a − A` at acceptance, or `a` at decline, withdrawal or expiry — at most one of the two), `challenge:{id}:settle` (winner payout, event void or mutual-cancel refund) |
| Market settlement | `settle:{market_id}` and `UNIQUE(settlement.market_id)` |
| Correction | `correction:{correction_id}` |
| Log entry | `(community_id, index)` and `(community_id, source_type, source_id)` |

### 9.3 Optimistic checks on user-visible terms

Where a member confirms numbers they have seen, the request carries what they confirmed and the server rejects a
mismatch instead of silently applying different terms:

- Challenge acceptance echoes `terms_version` (changes never happen in the MVP, but the check is cheap) and the
  computed `A`; mismatch → `TERMS_CHANGED`.
- Community policy and role changes carry `If-Match` with the community `version`; mismatch → `VERSION_CONFLICT`.
- Predictions do **not** echo the pool: pari-mutuel payouts are defined at close, and the confirmation screen says
  so (D31). Rejecting on pool movement would only add failures.

## 10. Background jobs

| Job | Trigger | Action | Idempotency |
|---|---|---|---|
| `advance_due` | every 30 s and on startup | select up to 50 candidate items with `next_due_at ≤ yb_now()` **without** locks; for each, in its own transaction, take the community lock, then the item lock with `SKIP LOCKED` (skip if taken), then call `advance` — preserving the §8.1 lock order ([database design §8](database-design.md)) | transitions are guarded by state; settlement unique |
| `hidden_aggregates` | every 30 min (and at close) | recompute published aggregates for names-hidden markets (PRV-A3) | replace-by-key per batch |
| `signed_heads` | a head is signed with every append (canonical formats CF); this job runs daily and fills any gap | sign the community log head | one head per (community, index, key) |
| `outbox_dispatch` | continuous | send emails and in-app notifications from the outbox | per-message key; at-least-once delivery, duplicates suppressed by key |
| `invariant_check` | hourly and on startup | ledger and log invariants ([accounting §7](accounting-invariants.md)) | read-only; failure → settlement freeze + alert |
| `retention` | daily | deletions per [privacy §5](privacy-requirements.md) | idempotent by design |

Every item row has `next_due_at` (the earliest pending deadline) maintained by each transition, indexed partially
for non-terminal items. Job semantics, retries and crash recovery: [database design §8](database-design.md).

## 11. Changes from M0.3

| M0.3 | M0.5 | Why |
|---|---|---|
| Market states `DRAFT`, `FINAL`, `CANCELLED` | removed: drafts stay on the client; finalisation and settlement are one transaction; cancellation is an event void that settles at once | fewer intermediate states, no "final but unsettled" window |
| Resolver with a position triggers "confirmation by all participants" | removed; resolver positions are off by default and, when allowed, disclosed; the normal dispute procedure applies | simpler; same protection through disputes |
| `ANONYMOUS` visibility | `NAMES_HIDDEN` (D30) | terminology |
| Prediction states | derived from settlement lines | append-only facts |
| Challenge `AWAITING_CONFIRMATION` | `PROPOSED` | one vocabulary for markets and challenges |
| Challenge with no proposal after close | event void after 14 days | M0.3 left it open |
| Admin fallback grace periods 72 h + 72 h | kept (resolve-by + 72 h, + 144 h) | — |
| Names-hidden predictions in the log | private leaves committed at close | privacy rule PRV-T |
| Votes listed by name | tallies only in names-hidden markets; named reviewer of a names-hidden market cannot predict | PRV-R2, PRV-R4 |
