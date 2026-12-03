# Domain State Machines, Time and Concurrency

Status: **REVISED (M0.5.1, YapChain-first)**. Normative for the MVP. Builds on the M0.2 lifecycle (P-2), the M0.3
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
| M14 | `DISPUTED` | decide | named reviewer | eligible (§6.1) at decision time; `t < decider_deadline` | insert decision (`CONFIRM` / `CHANGE` + outcome / `INVALID`; `CONFIRM` of an `INVALID` proposal is refused); log `DISPUTE_DECIDED`; settle with the decided outcome | `SETTLED` |
| M14a | `DISPUTED` (reviewer step) | `t ≥ decider_deadline` (72 h after the dispute opened) | time | no decision | open the vote (§6.2), log `DISPUTE_DECIDER_ASSIGNED` (step `VOTE`); with fewer than two eligible voters: M16 | `DISPUTED` / `SETTLED` |
| M15 | `DISPUTED` (`VOTING`) | `t ≥ vote_ends_at` (the recorded time the vote opened + 48 h) | time | — (the vote never closes early) | strict plurality; tie or no votes → `INVALID`; log `DISPUTE_DECIDED` with the tally, `votes_root` and (Open markets) the votes; settle | `SETTLED` |
| M16 | `DISPUTED` | no decider available (§6.2): fewer than two eligible voters when the vote would open | system | — | settle event void (`NO_ELIGIBLE_REVIEWER`) | `SETTLED` |
| CC | any non-terminal | community closed (`community.closed_at`) | time | — (wins over every other due transition) | settle event void (`COMMUNITY_CLOSED`); `PENDING_CONSENT` → `REJECTED` | `SETTLED` / `REJECTED` |

Every non-terminal market has a time exit (D114): `next_due_at` is `consent_deadline` (`PENDING_CONSENT`), `close_at`
(`OPEN`), `resolve_by + 144 h` (`CLOSED`), `window_ends_at` (`PROPOSED`) or the dispute's current deadline (`DISPUTED`:
`decider_deadline`, `vote_ends_at`, or the opening time when no decider exists), and `NULL` exactly when the market
ended (database check `market_next_due_check`, revision 0011). A settling transition (M7, M8, M10, M12, M15, M16, CC)
waits while `settlement_frozen` is active and runs unchanged after the lift; opening a vote and casting votes move no
YAP and continue.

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
| P1 | place | status `OPEN` and `t < close_at`; active member; not subject unless allowed; not resolver unless allowed; not the named reviewer of a names-hidden market; same side as the existing position; `stake ≥ min_stake`; position + stake ≤ `stake_cap`; available YAP balance (the member's single balance, REQ-C4) ≥ stake; idempotency key unused (§9) | `seq := seq + 1`; insert prediction (`seq`, `t`, side, stake, optional probability); posting `member → market` (stake lock); if probability given, insert forecast revision with the same `seq`; log `PREDICTION_ACCEPTED` (Open markets) or record a private leaf (names-hidden, §8.4); receipt |
| P2 | revise forecast | status `OPEN` and `t < close_at`; member has a position **or** a zero-stake forecast; probability in 1…99 or `null` (withdraws the forecast) | `seq := seq + 1`; insert forecast revision; log `FORECAST_REVISED` (Open) or private leaf; receipt |

| P3 | zero-stake forecast (REQ-W9, D47) | status `OPEN` and `t < close_at`; active member; same eligibility as P1 except stake, cap and balance; no position and no earlier zero-stake forecast in this market | `seq := seq + 1`; insert forecast revision with `stake_free = true`; no posting; log `FORECAST_REVISED` (Open) or private leaf; receipt. A later P1 by the same member turns it into an ordinary position; the forecast continues |

A zero-stake forecaster is **not** a participant (cannot dispute; no results item), but they **are** excluded from
reviewing or voting in that market like anyone with a position (their Brier score depends on the outcome); they
are a forecaster for scoring; in names-hidden markets they count toward the ≥ 3 threshold only if PRV rules say so
([privacy requirements](privacy-requirements.md)).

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
  DISPUTED --> DISPUTED: arbiter declines (agreement_deadline = t + 48 h, audit log only)
  DISPUTED --> SETTLED: arbiter / jointly accepted member decides, or no agreement within 48 h — event void
  ACCEPTED --> SETTLED: moderation — event void
  OPEN --> SETTLED: moderation — a released
```

`DECLINED`, `WITHDRAWN`, `EXPIRED`, `CANCELLED_MUTUAL` and `SETTLED` are terminal; the first four release or refund
all locked YAP in the same transaction, so a challenge never remains holding YAP in a terminal state.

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
| H13 | `DISPUTED` | nominate / accept a member as decider | parties | no decider (none at H12, or the arbiter declined at H12a); nominee eligible (no involvement, and not the arbiter who declined); both parties named the same member; `t < agreement_deadline` | decider = nominee; log `CHALLENGE_DECIDER_ASSIGNED` | `DISPUTED` |
| H14 | `DISPUTED` | decide | decider | — | decision `CONFIRM` / `CHANGE` / `INVALID`; settle; log `CHALLENGE_SETTLED` | `SETTLED` |
| H12a | `DISPUTED` | arbiter declines (M1.8, D118) | the accepted arbiter named at creation | `t < decider_deadline`; not decided; not a nominee | `decider` cleared, `agreement_deadline = t + 48 h`; **no log entry** (restricted audit log `CHALLENGE_ARBITER_DECLINED`); no YAP moves, allowed under every freeze | `DISPUTED` |
| H15 | `DISPUTED` | `t ≥ agreement_deadline` with no decider, or `t ≥ decider_deadline` (decider assigned + 72 h) | time | — | event void (`CHALLENGE_NO_AGREEMENT`); log `CHALLENGE_SETTLED` | `SETTLED` |

Challenge settlement: winner receives `A + F`; event void refunds `A` to the proposer and `F` to the opponent
(M0.2 `TwoPersonChallenge`).

**Exact deadline semantics (M1.7, [integration contracts §3.3–§3.4](m1.7-integration-contracts.md#33-deadlines-origin-comparison-clock-boundary)).**
Each deadline is an absolute time fixed when its origin fact is recorded: `accept_deadline` and `close_at` by the creator
(`accept_deadline ≥ now + 15 min` at creation, D98), `close_at + 14 d` for H9 (from the scheduled `close_at`, not from the
moment H7 was applied), `window_ends_at = t(proposal) + dispute_window`, `agreement_deadline = t(disagreement) + 48 h` and
`decider_deadline = t(disagreement) + 72 h`. The action a deadline ends is accepted iff `t < deadline`; its time transition applies
iff `now ≥ deadline` — at the instant itself the transition wins. A settling transition (H9, H11, H15) that cannot run
because `settlement_frozen` is active stays due and runs, unchanged, after the lift; the action it would have ended is still
refused for `t ≥ deadline`. `next_due_at` is set for every non-terminal challenge (`OPEN` `accept_deadline`, `ACCEPTED` `close_at`,
`CLOSED` `close_at + 14 d`, `PROPOSED` `window_ends_at`, `DISPUTED` the dispute's one deadline); `advance` applies all due
transitions in order, so a worker outage replays `ACCEPTED → CLOSED → H9` in one pass. Mutual cancellation (H6) is refused while
`settlement_frozen` (D92). The challenge row is locked `FOR NO KEY UPDATE` (§8.1 step 2 for challenges, as for markets).

**Receipts of M1.7 ([contracts §7.2, §14](m1.7-integration-contracts.md#72-receipts-per-path-d97)).** Every party whose YAP
moved receives a private receipt in the transaction of the move, time-driven moves included: H3 (the opponent's action,
the proposer's release), H4, H5 (the proposer's release), H6 (the completing consent and both refunds — the **first**
consent moves no YAP and has no log entry, so it has **no receipt**), H8 and H12 (the acting party), H10 and H14 (the
acting party) and every settlement H9, H10, H11, H14, H15 (both parties' payout or refund). H7 issues
none. Receipts carry no text, reason or other party's datum; `party_probability` appears only on a party's own
creation or acceptance receipt.

## 6. Resolution roles and disputes (pool markets)

### 6.1 Eligibility (evaluated at the time of the action, under the market lock)

| Role | Eligible iff |
|---|---|
| Resolver proposing | named resolver, active member, not the subject; holds no position unless `resolver_may_predict` |
| Fallback proposer (after resolve-by + 72 h) | active admin/owner with no position, not the subject |
| Reviewer | active member; no position and no forecast revision (including zero-stake) in the market; not the resolver or the proposer; not the subject; not a dispute claimant. In names-hidden markets the named reviewer is barred from predicting at all (P1, PRV-R2), so skipping them never reveals a position |
| Voter | same as reviewer (the named reviewer who did not decide is not excluded); active member at cast time. The count of eligible voters at the opening is one statement-level snapshot (no membership lock); eligibility is re-checked when a vote is cast |

### 6.2 Selecting the decider (M11; D107)

The chain has three steps and **no administrator-claim stage** (removed by D107; `dispute_reviewer_claim` and
`dispute.admin_round` are not used):

1. The **named reviewer**, if eligible when the dispute opens. They have 72 h from the opening
   (`decider_deadline`); if they do not decide, step 2 applies (M14a). A market **without** a named reviewer (or whose
   reviewer is not eligible) still supports disputes: the dispute goes straight to step 2.
2. **Vote** of the eligible members if there are ≥ 2: opens with `vote_ends_at = t + 48 h`, where `t` is the recorded
   time of the opening (a late worker never shortens the 48 h); each eligible member votes `YES` / `NO` / `INVALID`
   once, finally; the vote never closes early. At `vote_ends_at` (M15) the strict plurality wins; a tie for first
   place or no votes → `INVALID`. Votes are hidden until the vote closes. `DISPUTE_DECIDED` then lists individual votes in
   Open markets and **tallies only** in names-hidden markets (voters are by definition non-participants, so named votes
   would narrow down who predicted, PRV-R4); `votes_root` commits to every vote in both. Dispute claimants in
   names-hidden markets appear in the log only by pseudonym. The proposal's `event_time` is kept only if the final
   outcome equals the proposed outcome. The `DISPUTE_DECIDER_ASSIGNED` entry of step `VOTE` carries
   `deadline = vote_ends_at` (its source id is `uuid5(dispute_id, "decider:VOTE")` because the reviewer's assignment uses
   the dispute id).
3. Otherwise → event void `NO_ELIGIBLE_REVIEWER` (M16), with exact refunds.

Steps are tried in order; the transition from one step to the next is a time transition applied by `advance`.

## 7. Settlement and refunds

Settlement is a **single transaction** performed by the transition that finalises an outcome (M6–M8, M10, M12,
M14–M16 for markets; H9–H11, H14, H15 and moderation removal for challenges). Challenge terminal states `DECLINED`,
`WITHDRAWN`, `EXPIRED` and `CANCELLED_MUTUAL` (H3–H6) release or refund the locked YAP in their own transaction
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

0. the idempotency claim (a transaction-scoped advisory lock on (principal, key), api.md §5), then rate-limit
   counter rows (upsert), before any domain lock;
1. `community` row (`FOR SHARE`, or `FOR UPDATE` for policy, role and membership changes);
2. the item row (`market` or `challenge`) `FOR UPDATE`;
3. `membership` rows needed for eligibility, `FOR SHARE`;
4. ledger `account` rows `FOR UPDATE`, in ascending `id`;
5. the community-log head row `FOR UPDATE` (last of the domain locks, because it is the most contended);
5a. the operator audit-chain head (`audit_event`), when the transaction writes an audit event;
6. the `idempotency_record` insert for the request, which commits with the effect.

Community closure (REQ-C8) never locks two items: it sets `closed_at` under the community lock, and the items it
cancels are then voided one per transaction by `advance` (each as an event void with cause `COMMUNITY_CLOSED`). A staff
closure (D117) appends one `MODERATION_ACTION` entry (`target_type COMMUNITY`) in its own short transaction and is the
deciding entry of every challenge void; the closure is reported financially complete only when no market or challenge is
pending and no escrow holds YAP (`getCommunityClosure`).

Isolation level: `READ COMMITTED` with these explicit locks. A transaction that touches two items (none in the MVP)
is not allowed.

### 8.2 Races and their outcomes

| Race | Serialised by | Outcome |
|---|---|---|
| Prediction vs close (`t` near `close_at`) | market lock; `t` read after lock | accepted iff `t < close_at`; otherwise `MARKET_CLOSED`. The close worker and the prediction cannot both see `OPEN` with `t ≥ close_at` because `advance` runs first in both |
| Two predictions by the same member in different tabs | market lock + idempotency key | both accepted if keys differ and cap/balance allow; the second sees the first's effect on cap and balance |
| Same request retried | idempotency key (§9) | the stored response is returned; nothing is applied twice |
| Prediction in market A vs prediction in market B by one member, both using the last YAP | account lock | the second fails `INSUFFICIENT_BALANCE`; no negative balance |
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
this is irrelevant; it is a known limit to measure in M1.11, not a guarantee.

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
| Welcome grant | `grant:{user_id}` (one per user) |
| Deposit credit | `deposit:{yap_tx_id}` and `UNIQUE(deposit.yap_tx_id)` |
| Withdrawal (request, fee waiver, fulfilment, release) | `withdrawal:{id}:request`, `withdrawal:{id}:fee-waiver`, `withdrawal:{id}:final`, `withdrawal:{id}:reject` |
| Chain obligation / intent | `obligation:{kind}:{ref}` (a return or anchor re-created after a cancellation gets a new `ref`); one live intent per `(sender, nonce)` (`CANCELLED` intents excluded); attempt `yap_tx_id` and `cometbft_tx_hash` unique |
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
| `advance_due` | every 30 s and on startup | select candidate items (`next_due_at ≤ yb_now()`, or an item of a closed community) **without** locks in keyset pages of 50 ordered `(next_due_at, id)` (at most 20 pages per run, D114: due settling steps that wait for a freeze never hide other work); for each, in its own transaction, take the community lock, then the item lock with `SKIP LOCKED` (skip if taken), then call `advance` — preserving the §8.1 lock order ([database design §8](database-design.md)) | transitions are guarded by state; settlement unique |
| `hidden_aggregates` | every 30 min (and at close) | recompute published aggregates for names-hidden markets (PRV-A3) | replace-by-key per batch |
| `signed_heads` | a head is signed with every append (canonical formats CF); this job runs daily and fills any gap | sign the community log head | one head per (community, index, key) |
| `outbox_dispatch` | continuous | send emails and in-app notifications from the outbox | per-message key; at-least-once delivery, duplicates suppressed by key |
| `invariant_check` | hourly and on startup | ledger and log invariants ([accounting §7](accounting-invariants.md)) | read-only; failure → settlement freeze + alert |
| `retention` | daily | deletions per [privacy §5](privacy-requirements.md) | idempotent by design |
| `chain_watcher` (gateway role) | every new final block on the own full node | **record observations only**: transactions to/from YapBet addresses from a persisted cursor (both `yap_tx_id` and `cometbft_tx_hash`), intent execution results, non-execution proofs | `UNIQUE(yap_tx_id)`, `UNIQUE(cometbft_tx_hash)`; cursor advanced in the same transaction |
| `chain_ingest` (application role) | after new observations | credit deposits (§11.1), post grant-budget funding, post finalisation from `FINAL` intents, and complete cancellations whose obligation became `PROVEN_NOT_EXECUTED` (`CANCELLED` + `REJECTED` + `WITHDRAWAL_REJECT`, or return cancelled) — postings that cross the reserve boundary must match gateway facts | posting keys (§9.2) |
| `gateway_outbox` (gateway) | continuous | recovery first (journal ↔ database, §11.3), then obligations → G1–G3 (allocate, sign, verify, persist in one transaction) → G4 journal → G5 broadcast → confirm (§11.3) | one nonce per intent; identical-byte resubmission only; every step re-checks `cancel_state` under the obligation lock |
| `reserve_reconcile` | every 10 min and after each deposit/withdrawal | consistent cut and classification `PASS` / `INCONCLUSIVE` / `SHORTFALL` / `SURPLUS` ([accounting §9.4](accounting-invariants.md#94-reconciliation-procedure-reserve_reconcile)); `SHORTFALL` raises all three freezes; 6 consecutive scheduled runs without a `PASS` or 60 min without a `PASS` escalate to the same freezes (cause `RECONCILE_STALLED`) | read-only except run rows and flags; the gateway lifts only a `RECONCILE_STALLED` freeze, and only with a later `PASS`; an operator lifts every other freeze after a `PASS` |
| `anchor` | per UTC day | for each community take the latest signed head with `signed_at < as_of`; build and sign the `yapbet.anchor/1` record; then create the `Burn{1 yip}` + memo obligation ([canonical formats §5](canonical-formats.md)) | one signed anchor and one obligation per period |
| `reserve_report` | daily, only at a `PASS` reconciliation (the ledger snapshot matches the chain height used) | signed reserve report with merged totals `members` (Σ member accounts + escrows + pending withdrawals + `operator_equity:unclaimed`) and `suspense`, padded per-user balance commitment; `publication` `MEMBERS` if ≥ 5 real balance lines, `PUBLIC` if ≥ 10 (configurable, privacy PRV-Y13a); below 5 no report is issued | one per period |

Every item row has `next_due_at` (the earliest pending deadline) maintained by each transition, indexed partially
for non-terminal items. Job semantics, retries and crash recovery: [database design §8](database-design.md).

## 11. YAP flows: deposits, withdrawals, chain intents, grants

All chain-facing transitions are executed by the **chain gateway** ([YapChain-first §5](../architecture/yapchain-first.md#5-chain-gateway-and-transaction-lifecycle));
the application only writes requests and reads results. Consensus time (block time) is recorded but never compared
with market deadlines (TIME-1); a deposit funds a balance, not a stake.

### 11.1 Deposit

```mermaid
stateDiagram-v2
  [*] --> SEEN: tx to reserve in a final block, code 0 (own node); stays SEEN until the second node confirms (DEP-4)
  SEEN --> CREDITED: memo = valid deposit code (or sender = member's verified address, unique)
  SEEN --> SUSPENSE: no valid attribution
  SUSPENSE --> CREDITED: staff attribution after proof of control of the sender address
  SUSPENSE --> RETURNED: return obligation to the sender address final (a cancelled return leaves SUSPENSE)
```

| Rule | Statement |
|---|---|
| DEP-1 | Only a transaction in a committed block with result code 0, observed on YapBet's own full node, creates a `deposit` row. Mempool sightings, explorer answers and user claims create nothing. |
| DEP-2 | `UNIQUE(yap_tx_id)`: a transaction observed twice is one deposit. Two transactions are two deposits. |
| DEP-3 | Credit posting `chain_reserve → member` (amount as received) and a signed `yapbet.deposit-receipt/1` for the member in the same transaction as `CREDITED`. Amounts below `min_deposit` (0.01 YAP) are credited too (the chain already moved them) but shown with a warning. |
| DEP-4 | Above a configured amount, a second independent node must confirm the transaction before `CREDITED`. |
| DEP-5 | A deposit code may be rotated; deposits with a revoked code within 30 days are still attributed to the same member. |
| DEP-6 | Account deletion (privacy PRV-DL2): while the account is closing, deposits with its code are credited (withdrawable); the code is revoked when the grace period starts; **after execution** a deposit with the old code goes to suspense (returnable to the sender) — a credit to a deleted account is rejected by the database. |

### 11.2 Withdrawal

```mermaid
stateDiagram-v2
  [*] --> REQUESTED: member, step-up, amount ≤ available, limits ok, fee quote echoed
  REQUESTED --> COOLING_OFF: address unverified, or account security hold (email change, SEC-W8)
  REQUESTED --> APPROVED: no hold, no review needed / review approved
  COOLING_OFF --> APPROVED: t ≥ cooling_off_until AND (no review needed OR review approved)
  REQUESTED --> REJECTED: cancel (no obligation exists)
  COOLING_OFF --> REJECTED: cancel (no obligation exists)
  APPROVED --> REJECTED: cancel; obligation NEVER_SIGNED or PROVEN_NOT_EXECUTED → CANCELLED
  SENT --> REJECTED: cancel; obligation PROVEN_NOT_EXECUTED → CANCELLED
  APPROVED --> CANCEL_PENDING_PROOF: cancel; a signed attempt may execute → CANCEL_REQUESTED
  SENT --> CANCEL_PENDING_PROOF: cancel; a signed attempt may execute → CANCEL_REQUESTED
  APPROVED --> SENT: the obligation has a signed attempt
  SENT --> FINAL: intent FINAL
  CANCEL_PENDING_PROOF --> REJECTED: every attempt proven not executed → obligation CANCELLED
  CANCEL_PENDING_PROOF --> FINAL: an attempt executed (completes despite the cancel request)
```

"Cancel" is any of: member cancellation, staff rejection, address revocation, or a fee the gateway may not sign
(`FEE_INCREASED`: `min_fee` rose above `max_fee` after approval, so the obligation can never be signed). Staff review
(SEC-W7) is a flag `review_required` with `review_decision`, not a separate state: approval requires every applicable
condition — elapsed cooling-off, security hold over, review approved. `REJECTED` carries an `end_reason`
(`MEMBER_CANCELLED`, `ADDRESS_REVOKED`, `STAFF_REJECTED`, `FEE_INCREASED`); `CANCEL_PENDING_PROOF` and a `FINAL`
reached from it keep the requested reason in `cancel_reason` / `cancel_requested_at`, so the member is told "your
cancellation came too late: the transaction executed". Address verification by a deposit does **not** protect
against a full account takeover (the attacker sees the deposit code and can deposit from their own address); the
security hold after email changes, step-up, limits and staff review are the controls for that residual.

| Rule | Statement |
|---|---|
| WD-1 | At `REQUESTED` the gross amount moves `member → pending_withdrawal:{id}` (posting `withdrawal:{id}:request`); the member's available balance drops at once. Signed `yapbet.withdrawal-receipt/1` records are issued at `REQUESTED`, `FINAL` and `REJECTED`. |
| WD-2 | Fee = `min_fee` + (`account_creation_fee` if the address does not exist at signing). Net = gross − fee ≥ 1 yip, else rejected at request (the preview checks existence; if the address is created meanwhile, the member pays only `min_fee` and the difference stays in their balance — the fee actually signed is what is posted). Protocol fact: `creates(tx)` is evaluated at execution and the fee is charged exactly as signed, so a surcharge signed for an address that appears before execution is still charged in full (no refund on chain). |
| WD-3 | At `FINAL`: posting `pending_withdrawal:{id} → chain_reserve` (net) and `→ network_fees` (fee signed); keyed `withdrawal:{id}:final`. |
| WD-4 | **No release from an ambiguous withdrawal** (ACC-23). A cancellation is accepted in every non-terminal state, but releases `pending → member` (`WITHDRAWAL_REJECT`) only when no signed transaction capable of execution exists for the obligation: (i) none was ever signed (`REQUESTED`, `COOLING_OFF`, or obligation `NEVER_SIGNED`), or (ii) every attempt is proven not executed (obligation `PROVEN_NOT_EXECUTED`). Otherwise the withdrawal becomes `CANCEL_PENDING_PROOF` and the funds stay in `pending_withdrawal` until the proof (→ `REJECTED`) or the execution (→ `FINAL`). A timeout, an expiry by the wall clock, a missing RPC answer, an empty index, a CLI exit code 6/7/8, a CheckTx `ERR_EXPIRED` or a staff decision never release funds. |
| WD-5 | New withdrawal requests are refused (`WITHDRAWALS_PAUSED`) and approved ones are not signed while reconciliation is failed or escalated (accounting §9.5); requests are accepted and queued while the chain is stalled for > 15 min (queued, not rejected), or when the hot reserve cap is reached (queued until a cold → hot top-up). |
| WD-6 | **Fee-free final withdrawal of a closing account** (privacy PRV-DL2, SEC-W14): while the member's deletion request is `CLOSING`, a withdrawal of the whole available balance has `fee_waived`, `net = gross`; `fee_reserved` (`min_fee`, + `account_creation_fee` at most once per closing) is reserved from `operator_fees` by a `FEE_WAIVER` posting in the request transaction; at `FINAL` the executed fee goes to `network_fees` and the unused reserve back to `operator_fees`; on `REJECTED` the reserve goes back to `operator_fees`. |

**Withdrawal status × obligation state** (the obligation exists from `APPROVED` on; its states: §11.3):

| Withdrawal | Obligation `cancel_state` | Obligation exec state | Funds (`pending_withdrawal`) | Allowed actions |
|---|---|---|---|---|
| `REQUESTED`, `COOLING_OFF` | — (none) | — | locked; **releasable** by cancel | approve; cancel → `REJECTED` |
| `APPROVED` | `NONE` | `NEVER_SIGNED` | locked; **releasable** | gateway may sign; cancel → obligation `CANCELLED`, withdrawal `REJECTED` |
| `APPROVED` / `SENT` | `NONE` | `SIGNED` | locked, **not releasable** | broadcast, confirm; cancel → `CANCEL_REQUESTED` / `CANCEL_PENDING_PROOF` |
| `SENT` | `NONE` | `PROVEN_NOT_EXECUTED` | locked; **releasable** | re-sign with the same nonce; cancel → `CANCELLED` / `REJECTED` |
| `CANCEL_PENDING_PROOF` | `CANCEL_REQUESTED` | `SIGNED` | locked, **not releasable** | no signing, no broadcast; wait for the proof or the execution |
| `CANCEL_PENDING_PROOF` | `CANCEL_REQUESTED` | `PROVEN_NOT_EXECUTED` | **releasable** | worker sets `CANCELLED` + `REJECTED` + `WITHDRAWAL_REJECT` (one transaction) |
| `CANCEL_PENDING_PROOF` → `FINAL` | `CANCEL_REQUESTED` | `EXECUTED` | paid out | `WITHDRAWAL_FINAL`; the member is told the cancel was too late |
| `SENT` / `CANCEL_PENDING_PROOF` | any | `HALTED` | locked, **not releasable** | incident: a foreign transaction used the nonce; owner procedure (accounting §9.5) |
| `FINAL` | `NONE` / `CANCEL_REQUESTED` | `EXECUTED` | paid out | none |
| `REJECTED` | — / `CANCELLED` | `NEVER_SIGNED` / `PROVEN_NOT_EXECUTED` | released | none |

The database enforces the table: `WITHDRAWAL_REJECT` needs the obligation absent or `CANCELLED`, and `CANCELLED`
needs exec state `NEVER_SIGNED` or `PROVEN_NOT_EXECUTED` (`chain_obligation_cancel_guard`, `posting_check`).

### 11.3 Chain obligation and intent (gateway)

Every externally settled obligation follows this section: withdrawals, deposit returns, anchors, hot → cold sweeps,
cold → hot and hot → anchor top-ups, key-rotation migrations. An obligation has immutable terms and two states:

| `obligation_cancel_state` (stored) | Meaning |
|---|---|
| `NONE` | live |
| `CANCEL_REQUESTED` | a cancellation arrived while a signed attempt may still execute: no new nonce, no new signature, no further broadcast; resolves to `CANCELLED` after the proof, or stays (and the obligation completes) if an attempt executes |
| `CANCELLED` | terminal; no signed transaction capable of execution exists; the funds (or the suspense deposit, or the transfer) are released |

| `obligation_exec_state` (derived from intent and attempts) | Meaning | Release possible? |
|---|---|---|
| `NEVER_SIGNED` | no attempt exists (no intent, by the no-hole rule G1) | yes |
| `SIGNED` | at least one attempt without a non-execution proof (intent `SIGNED`, `BROADCAST`, `UNKNOWN`) | **no** |
| `PROVEN_NOT_EXECUTED` | every attempt has a proof (intent `NOT_EXECUTED`, or `CANCELLED` after release) | yes |
| `EXECUTED` | intent `FINAL` | no (paid) |
| `HALTED` | intent `HALTED` (foreign transaction on the nonce) | no (incident) |

```mermaid
stateDiagram-v2
  [*] --> SIGNED: nonce allocated + attempt signed, verified and persisted in ONE transaction (PLANNED only inside it)
  SIGNED --> BROADCAST: identical bytes sent (repeatable), only if cancel_state = NONE
  BROADCAST --> FINAL: executed(sender, nonce) = our yap_tx_id, code 0
  BROADCAST --> UNKNOWN: timeout / lost response / not in index / CLI exit 6, 7, 8
  UNKNOWN --> BROADCAST: identical-byte resubmission
  UNKNOWN --> FINAL: found executed
  UNKNOWN --> NOT_EXECUTED: final block with T > expires_at_ms and trusted nonce(sender) ≤ n
  BROADCAST --> NOT_EXECUTED: same proof
  SIGNED --> NOT_EXECUTED: same proof (an attempt never sent, or not known to be; ddl.sql revision 0005)
  NOT_EXECUTED --> SIGNED: re-sign the SAME obligation with the SAME nonce and a fresh window (cancel_state = NONE only)
  NOT_EXECUTED --> CANCELLED: obligation CANCELLED; the nonce n is re-bound to the next obligation of the sender
  UNKNOWN --> HALTED: nonce(sender) > n and our yap_tx_id not executed (foreign transaction)
```

Also allowed (crash and race paths): `SIGNED → FINAL` (a crash after broadcast before the state was recorded), and
any non-terminal state → `HALTED`. Terminal: `FINAL`, `HALTED`, `CANCELLED`. `HALTED` stops all signing by that
sender and pages the operator (key compromise or out-of-band use). A block result with a non-zero code is not
final while the admission window is open (a failed inclusion does not consume the nonce; the same bytes may still
succeed). Nothing is ever re-signed with a new nonce for the same obligation. Cold → hot top-ups are signed offline
with the cold key and **imported** as an attempt with pre-signed bytes (the gateway never holds the cold key); they
are verified (G2) and follow the same rules.

**Non-execution proof** (the only one): a final block on the own node with block time `T > expires_at_ms` of the
attempt **and** trusted `nonce(sender) ≤ n` read at a height ≥ that block. For an attempt whose nonce was consumed by
another attempt of the **same** obligation, that attempt is final instead (the obligation is `EXECUTED`). A mempool
or CheckTx `ERR_EXPIRED`, a CLI "expired", the wall clock or an empty index are never proofs ([pinned
interface](yapchain-pinned-interface.md) R-4).

**Identifiers.** Every attempt and every observed transaction carries both `yap_tx_id` (YapChain
`H_tag("YAP/txid/v1", tx_bytes)`, used with ABCI `/tx` and `/executed`) and `cometbft_tx_hash` (`SHA-256(tx_bytes)`,
used with CometBFT and `yap network tx|wait`), both derived by YapBet from the stored bytes; they are never
interchanged (pinned interface R-1, R-2).

**Gateway order and the cancellation lock.** The obligation row is the lock of record. Cancellation (member cancel,
staff rejection, address revocation, `FEE_INCREASED`, staff cancel of a return or transfer) sets `cancel_state` under
that row lock, in the same transaction as the withdrawal/deposit change and any release posting. The gateway takes
the same lock (`gateway_lock_obligation`; the intent and attempt insert triggers take it again through
`obligation_signing_guard`) and checks `cancel_state = NONE` (and the freezes):

| Step | What | Under the obligation lock? | Durable when |
|---|---|---|---|
| G1 | allocate the nonce (`next_nonce`, or the nonce of a `CANCELLED` intent of the sender) and insert the intent | yes, checks `cancel_state` | at the commit of G1–G3 |
| G2 | sign offline with explicit nonce, fee (gateway ceiling: `min_fee`, or `min_fee + account_creation_fee` for a transfer whose recipient is absent; never above `max_fee`), expiry; read the signed binary file; derive `yap_tx_id`, `cometbft_tx_hash`; decode with the read-only verification decoder and compare every field (chain id, sender, nonce, fee, expiry, op, recipient, amount, memo) with the obligation | yes, checks `cancel_state` | — (a mismatch rolls back G1–G3, deletes the file, alerts and halts that sender: the bytes never reach the database, the journal or a node) |
| G3 | insert the attempt (bytes, both identifiers, decoded fields, `verified_at`) and commit | yes | commit (G1–G3 are one transaction; an intent never commits without its attempt — no nonce hole) |
| G4 | append the attempt to the gateway's **append-only journal** and `fsync` | no (journaling is not gated: once bytes exist in the database they are journaled unconditionally, otherwise a restore could forget potentially executable bytes) | fsync |
| G5 | before **each** broadcast: lock, check `cancel_state = NONE` and `withdrawals_frozen` (except protective transfers), then send the identical bytes | yes (check), the call itself after the check | — |

A cancellation that commits after a G5 check may race one broadcast already in flight; this is harmless because an
attempt that exists is already counted as potentially executable. The gateway never broadcasts bytes that are not
both committed (G3) and journaled (G4).

**Crash and restore recovery** (the gateway runs recovery before any new allocation):

| Crash point | State after restart | Recovery |
|---|---|---|
| inside G1–G3 (before commit) | nothing in the database; nonce not consumed; bytes (if any) only in a temporary file | delete the file; start again at G1 (re-check `cancel_state`) |
| after G3, before G4 | attempt in the database, not in the journal; never broadcast | append it to the journal (fsync), then continue at G5 |
| after G4, before broadcast | attempt committed and journaled | G5: broadcast unless `cancel_state ≠ NONE` (then wait for the proof or the execution) |
| after broadcast, before recording `BROADCAST` | intent `SIGNED` | re-broadcast identical bytes unless cancelled; confirm by `yap_tx_id`; the watcher may set `FINAL` directly |
| executed, before the watcher records it | intent `SIGNED`/`BROADCAST`/`UNKNOWN` | the watcher records the block, sets `FINAL`; `chain_ingest` posts |
| restore: journal entries newer than the database | the journal has attempts (and obligation terms) the restored database lacks | re-import each as obligation + intent + attempt, **potentially executable** (`UNKNOWN`), with the owner-only bypass `yapbet.journal_reimport`; recreate the withdrawal/return records and request postings from the journal; only then resume allocation (accounting §9.6) |

Cancellation of other obligations follows the same states: a deposit **return** that is `CANCEL_REQUESTED` keeps
blocking attribution of the suspense deposit until `CANCELLED`; a cancelled return may be followed by a new return
obligation (one open return per deposit). A cancelled **sweep, top-up, anchor or key migration** moves no ledger
balance (only its fee would, at `FINAL`); while `CANCEL_REQUESTED`, no replacement transfer for the same purpose
is created, so two transfers can never both execute by accident.

### 11.4 Welcome grant

`grant:{user}` posting `operator_equity:grant_budget → member` at the user's **first invitation join**, if the
budget, the per-inviter cap and the daily cap allow, with a signed `yapbet.grant-receipt/1`; otherwise `REFUSED` with a reason shown to the member. Never
more than one per user (`UNIQUE(user_id)`). **G-3 (owner, 2026-12-02): membership and grant eligibility are separate.** If joining a community is permitted but
grant-specific eligibility (SEC-GR3: inviter minimum account age, community minimum age, temporary inviter
suspension) is not currently satisfied, no terminal grant decision is made; the grant stays claimable later once the
condition clears. Membership and invitation authorization rules are unchanged (no joining through an otherwise
invalid invitation). A later claim re-evaluates all eligibility conditions atomically, keeps the original
invitation attribution, applies the D56 retry rules, keeps the per-inviter-cap refusal final, and cannot produce a
duplicate grant or bypass the inviter cap by switching communities or using another invitation. Nothing is posted,
reserved or promised before a successful claim. The member sees a stable machine-readable reason that discloses no
private moderation details.

**D56 (owner, 2026-12-02): retryable refusals.** A grant refused because grants are paused (`PAUSED`), the daily cap
is reached (`DAILY_CAP`) or the budget is temporarily exhausted (`BUDGET_EXHAUSTED`) stays `REFUSED` and becomes
`CREDITED` on a later claim once the reason has cleared; a claim that fails for a transient technical reason writes
nothing and can simply be retried. An `INVITER_CAP` refusal is final. Every retry re-evaluates eligibility, caps,
budget and the freeze state atomically, under the same locks as a first claim. A deferred claim is **not** a
liability: it creates no posting, reserves no balance and is not a promise of funding. A credited grant is never
issued twice (`UNIQUE(user_id)`, posting key `grant:{user_id}`). A member whose account is closing cannot claim (privacy PRV-DL2);
grants are frozen with `exposure_frozen`.

| Rule | Statement |
|---|---|
| GR-1 | Defaults (grant policy v1, owner D35): 100 YAP per grant, initial budget 10 000 YAP (funded on chain), **daily cap 20 grants = 2 000 YAP per UTC day**, per-inviter cap 20. |
| GR-2 | **Maximum total grant liability = the funded budget**: Σ granted ≤ Σ `GRANT_BUDGET_FUNDING` + net operator transfers into the budget — every yip of it received on chain first (ACC-2); `grant_budget ≥ 0` is a `CHECK`, so a grant the budget cannot cover fails (`REFUSED`, `BUDGET_EXHAUSTED`), never overdraws. |
| GR-3 | Atomic and idempotent: grant row and posting in one transaction under the `GRANT_BUDGET` account lock, key `grant:{user_id}`; the `welcome_grant_caps` trigger takes that lock itself and counts the day's and the inviter's credited grants under it (policy current and not paused) — the database, not only the service, enforces the caps. |
| GR-4 | Granted YAP is ordinary YAP (no second, non-withdrawable class); withdrawals of it follow the ordinary rules, including the first-withdrawal review of new accounts (SEC-W7). The residual risk is stated in [accounting §4.6](accounting-invariants.md#46-welcome-grants-caps-and-abuse). |

**Grant-budget funding.** A transfer to the reserve from the configured faucet address with the configured memo is
posted `GRANT_BUDGET_FUNDING` into `operator_equity:grant_budget`; anything else from that address goes to suspense.

### 11.5 Races added by YAP flows

| Race | Serialised by | Outcome |
|---|---|---|
| Withdrawal vs prediction using the same last YAP | member account lock | the second fails `INSUFFICIENT_BALANCE`; no negative balance |
| Two withdrawal requests | member account lock + idempotency key | both succeed only if the balance and the daily limit allow |
| Deposit credited twice by two watcher instances | `UNIQUE(deposit.yap_tx_id)` and the cursor row lock | one credit |
| Grant on two parallel sign-up completions | `UNIQUE(grant.user_id)` | one grant |
| Reconciliation fails while a withdrawal is being approved | freeze flag read under the member lock; `obligation_signing_guard` reads it again at signing | approval waits; nothing is signed |
| Gateway crash after broadcast, before recording | intent row (bytes persisted and journaled before broadcast) | on restart: confirm by `yap_tx_id`; never re-sign |
| Cancel vs nonce allocation | obligation row lock (G1 takes it; the cancel `UPDATE` takes it) | cancel first: G1 sees `CANCELLED`, allocates nothing; G1 first: the cancel waits for G1–G3 to commit and then finds `SIGNED` → `CANCEL_PENDING_PROOF`. Never a committed nonce without an attempt |
| Cancel vs signing | same lock (held through G2–G3) | as above; a mismatch in verification rolls back and the cancel then finds `NEVER_SIGNED` |
| Cancel vs broadcast | G5 check under the lock | no broadcast starts after the cancel committed; one in-flight broadcast is harmless (already potentially executable) |
| Cancel vs final execution | withdrawal row lock in `chain_ingest` and in the cancel | executed first: cancel refused (`WITHDRAWAL_ALREADY_FINAL`); cancel first: `CANCEL_PENDING_PROOF`, then `FINAL` despite the request |
| Cancel vs replacement after a proof | obligation row lock | cancel first: `PROVEN_NOT_EXECUTED` → `CANCELLED`, released, no re-sign; re-sign first: `SIGNED` → `CANCEL_PENDING_PROOF` |
| Staff rejection of an `UNKNOWN` withdrawal | obligation row lock; `chain_obligation_cancel_guard` | `CANCEL_PENDING_PROOF`; released only after the proof; timeouts, expiry by the clock or CLI "unknown" never release |
| Grant vs grant on the daily cap | `GRANT_BUDGET` account lock (taken by the caps trigger) | the 21st grant of the UTC day is `REFUSED` (`DAILY_CAP`) |
| Final withdrawal of a closing account vs a late deposit | member account lock | the fee waiver needs the member balance 0 at commit; a deposit credited first makes the request not "whole balance" (normal fee), or the member withdraws again later |

## 12. Changes from M0.3 and M0.5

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
| Points allowance per community (M0.5) | YAP balance per user; welcome grant from the faucet-funded budget; deposits and withdrawals (M0.5.1) | YapChain-first owner decision |
| Forecasts only with a position | zero-stake forecasts allowed (P3) | non-economic participation (D47) |
| Votes listed by name | tallies only in names-hidden markets; named reviewer of a names-hidden market cannot predict | PRV-R2, PRV-R4 |
