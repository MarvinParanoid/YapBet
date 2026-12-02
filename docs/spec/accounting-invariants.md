# Accounting Invariants (S0, points)

Status: **DRAFT (M0.5)**. Normative ledger model for the points MVP. Supersedes the S0 parts of
[accounting and settlement](../architecture/accounting-and-settlement.md) §1–5; the S1+ parts (YAP, reserve, chain
intents) are unchanged and out of scope here. The settlement arithmetic is the accepted M0.2 reference
(`research/economics/yapbet_sim/mechanisms/parimutuel.py`, `challenge.py`), which is **normative**; nothing below
changes it. Tables and triggers: [database design](database-design.md) and [DDL](schema/ddl.sql). Reference
vectors: [vectors/economics](vectors/economics/README.md). Concurrency and crash cases:
[concurrency-cases.md](vectors/economics/concurrency-cases.md).

## 1. Model in one paragraph

Every point that exists in a community was issued by one ALLOWANCE or CORRECTION posting from that community's
issuance account. All other postings move points between a member account and an escrow account (a market or a
challenge) and net to zero across those accounts. Postings and entries are immutable. A member's spendable points
are the balance of their member account ("available"); points in open markets and challenges are not a second
balance but the escrow accounts' contents attributable to the member ("locked"). Settlement empties an escrow
account into member accounts in one posting, computed by a pure function that reproduces the M0.2 reference.

## 2. Accounts

| `account_kind` | One per | Balance sign | Owner columns | Created |
|---|---|---|---|---|
| `ISSUANCE` | community | **≤ 0** (the only account allowed negative); `−balance` = points ever issued in the community | `community_id` | with the community |
| `MEMBER` | (community, user) | ≥ 0 | `user_id` | at first join (REQ-C4); kept on leave, re-used on re-join, kept after account deletion (tombstone, PRV-DL5) |
| `MARKET_ESCROW` | market | ≥ 0 | `market_id` | with the market (M1/M2) |
| `CHALLENGE_ESCROW` | challenge | ≥ 0 | `challenge_id` | with the challenge (H1) |

- Asset: every account and posting has `asset = 'POINTS'` (a domain with one value), which keeps the M0.3 single-asset
  rule enforceable when YAP is added later. Points are `BIGINT` whole points; there is no floating-point or
  `numeric` money column anywhere (ACC-12).
- **No separate correction account.** Corrections are issuance (§8): a `CORRECTION_SOURCE` account would split
  "points ever issued" over two accounts without adding a control. Alternative considered: a per-community
  `CORRECTION` contra account — rejected; the posting kind already distinguishes allowance from correction.
- No operator, fee, rake or residual account exists in S0: rake is 0 (REQ-B5) and residuals go to winners
  (INV-8), so no point ever leaves the member/escrow set except back to members.

## 3. Available and locked points

| Quantity | Definition | Stored? |
|---|---|---|
| available(member) | `ledger_account.balance` of the member account | cached column, maintained only by the entry trigger (ACC-9) |
| locked(member) | Σ stakes of the member's predictions in markets not `SETTLED` + for each challenge not terminal: `a` if the member is proposer and status `OPEN`; `A` (proposer) or `F` (opponent) once accepted | **derived** (query below); never a column |
| holdings(member) | available + locked | derived |

```sql
-- locked points of one member in one community
SELECT coalesce((SELECT sum(p.stake) FROM prediction p JOIN market m ON m.id = p.market_id
                  WHERE p.user_id = $user AND p.community_id = $community AND m.status <> 'SETTLED'), 0)
     + coalesce((SELECT sum(CASE WHEN c.status = 'OPEN' THEN (CASE WHEN c.proposer_user_id = $user THEN c.a ELSE 0 END)
                                 WHEN c.proposer_user_id = $user THEN c.a_matched ELSE c.f END)
                   FROM challenge c
                  WHERE c.community_id = $community AND $user IN (c.proposer_user_id, c.opponent_user_id)
                    AND c.status IN ('OPEN','ACCEPTED','CLOSED','PROPOSED','DISPUTED')), 0) AS locked;
```

Per escrow account, Σ over members of their locked share equals the escrow balance (ACC-5). The UI shows
available and locked (D33 wording is a UI matter); the API never offers a "withdraw stake" operation (REQ-P3).

## 4. Postings

### 4.1 Rules for every posting

| Rule | Statement | Enforced by |
|---|---|---|
| Immutable | `posting` and `entry` rows are never updated or deleted | no `UPDATE`/`DELETE` grant; `forbid_fact_mutation` trigger for every role |
| Balanced | Σ `entry.amount` = 0; ≥ 2 entries; no zero-amount entry; at most one entry per account per posting | deferred constraint trigger `posting_balanced` at commit; `CHECK (amount <> 0)`; `PRIMARY KEY (posting_id, account_id)` |
| Closed at commit | entries can only be added by the transaction that inserted the posting | `entry_same_tx` trigger (`posting.created_txid = pg_current_xact_id()`) |
| One community | all entries' accounts belong to the posting's community | composite foreign keys `(community_id, account_id)`, `(community_id, posting_id)` |
| Shape per kind | the accounts and signs below; escrow entries belong to the posting's own market/challenge; member entries of single-member kinds belong to the posting's `user_id` | `posting_check()` at commit |
| Keyed | `idempotency_key` is unique; one effect has one key (§4.3) | `UNIQUE (idempotency_key)` |
| Balance effect | every entry changes its account's cached balance in the same statement; a negative non-issuance balance aborts the statement | `entry_apply` trigger + `CHECK (kind = 'ISSUANCE' OR balance >= 0)` |

### 4.2 Posting kinds

"Debit" = negative entry, "credit" = positive entry. Issuance/redistribution: whether the posting changes the total
held by members and escrows.

| `posting_kind` | Debit | Credit | Entries | Class | Written by (state machines) |
|---|---|---|---|---|---|
| `ALLOWANCE` | `ISSUANCE` | `MEMBER` (joining member) | exactly 2 | **intentional issuance** | first join (REQ-C4) |
| `CORRECTION` | `ISSUANCE` | `MEMBER` | exactly 2 | **intentional issuance** | operator correction (§8) |
| `STAKE` | `MEMBER` | `MARKET_ESCROW` | exactly 2 | redistribution | P1 |
| `CHALLENGE_LOCK` | `MEMBER` (proposer) | `CHALLENGE_ESCROW` | exactly 2 | redistribution | H1 (`a`) |
| `CHALLENGE_ACCEPT` | `MEMBER` (opponent) | `CHALLENGE_ESCROW` | exactly 2 | redistribution | H2 (`F`) |
| `CHALLENGE_RELEASE` | `CHALLENGE_ESCROW` | `MEMBER` (proposer) | exactly 2 | redistribution | H2 (`a − A`, only if > 0); H3/H4/H5 (`a`) |
| `SETTLEMENT` | one escrow (market or challenge) | ≥ 1 `MEMBER` | 1 + members paid | redistribution | settlement with `settlement_kind = WINNER` |
| `REFUND` | one escrow (market or challenge) | ≥ 1 `MEMBER` | 1 + members paid | redistribution | settlement with kind `ONE_SIDED_REFUND`, `NO_STAKES` (late refunds only) or `EVENT_VOID`; H6 mutual cancel |

Every kind except `ALLOWANCE` and `CORRECTION` must net to zero over member + escrow accounts, i.e. never touch the
issuance account (ACC-2). This is checked per posting at commit and globally by the invariant job.

A settlement posting is the **only** posting that debits a market escrow, and it debits the full balance
(the escrow is left at 0, ACC-6). A settlement where every line is 0 (impossible: total > 0 implies some member is
paid) and a settlement with `total = 0` write **no** posting (`settlement.posting_id IS NULL`).

### 4.3 Idempotency keys

| Effect | Key | Note |
|---|---|---|
| Allowance | `allowance:{community_id}:{user_id}` | once per member per community, ever; re-join grants nothing (REQ-C4) |
| Stake | `stake:{prediction_id}` | |
| Challenge lock | `challenge:{challenge_id}:lock` | |
| Challenge accept | `challenge:{challenge_id}:accept` | **not listed in state machines §9.2** (gap reported in the M0.5 report) |
| Challenge release | `challenge:{challenge_id}:release` | at most one release per challenge: either `a − A` at H2 or `a` at H3/H4/H5 (mutually exclusive transitions) |
| Challenge settlement / mutual-cancel refund | `challenge:{challenge_id}:settle` | at most one terminal money movement per challenge |
| Market settlement | `settle:{market_id}` | plus `UNIQUE (settlement.market_id)` |
| Correction | `correction:{correction_id}` | |

Keys are written exactly as above with lower-case canonical UUID text. A key collision raises `23505`; the service
treats it as "already applied" only after re-reading the existing posting and checking that it is the same effect
(same kind, same entries); any difference is an internal error and is alerted (it means two code paths produce
the same key).

## 5. Pool settlement

### 5.1 Inputs

`settle(predictions, outcome, event_time)` is a pure function. Inputs, all read under the market lock:

| Input | Source |
|---|---|
| predictions | all `prediction` rows of the market ordered by `seq` (stable: no insert without the market lock) |
| outcome | `YES`, `NO`, `INVALID` or `CANCELLED` from the final resolution (proposal confirmed by silence, a verdict, a vote, or a void transition) |
| event_time | from the proposal or the verdict (state machines §3.3); `NULL` if none |

Parameters are fixed for S0 (approved M0.2 defaults): rake 0, residual policy largest remainder, one side empty →
refund. There is no per-community setting for any of them.

### 5.2 Algorithm (normative; equal to `ParimutuelMarket.settle` composed with the cutoff of `settleWithCutoff`)

1. **Void outcome.** If outcome ∈ {`INVALID`, `CANCELLED`}: every prediction is refunded (`event_time` is ignored).
   `settlement_kind = EVENT_VOID`, `settlement_reason = outcome`, `scored = false`. Stop.
2. **Cutoff.** If `event_time` is set: *late* = predictions with `t ≥ event_time`; *eligible* = the rest. Otherwise
   all predictions are eligible. Late predictions are refunded in full (`late_refund`) and never scored.
   Because `seq` and `t` agree (TIME-2), late predictions are a suffix of the `seq` order.
3. On the eligible set, with `T` = Σ eligible stakes, `W` = Σ eligible stakes on `outcome`, `L = T − W`:
   - `T = 0` → `NO_STAKES` / `NO_STAKES` (nothing eligible to pay; late refunds may still exist);
   - `W = 0` → `ONE_SIDED_REFUND` / `NO_WINNING_STAKE`: eligible stakes refunded;
   - `L = 0` → `ONE_SIDED_REFUND` / `NO_LOSING_STAKE`: eligible stakes refunded;
   - otherwise `WINNER` / `WINNER`.
   This is the M0.2 evaluation order (`settle()` checks `total == 0`, then `win_pool == 0`, then `lose_pool == 0`).
   `scored = true` for all three kinds (one-sided refunds keep scores, M0.2; [reputation §2.2](reputation.md)).
4. **Winner payouts** (`WINNER` only). For each member *i* with eligible stake `S_i > 0` on `outcome`
   (aggregated over all their eligible predictions):
   `q_i = floor(T · S_i / W)`, `r_i = (T · S_i) mod W`. Residual `R = T − Σ q_i`, with `0 ≤ R < n_winners`.
   Order the winners by **(r_i descending, first_seq_i ascending, member id ascending)** and give `+1` point to the
   first `R` of them. `first_seq_i` = the smallest `seq` among member *i*'s eligible predictions on the winning side.
   Losers' payout is 0.
5. **Lines.** One `settlement_line` per member with any prediction: `stake_total`, `eligible_stake`,
   `payout` (winner: `q_i` + residual share; refund kinds: `eligible_stake`; loser: 0), `residual_share ∈ {0,1}`,
   `late_refund`, `amount = payout + late_refund`.
6. **Posting.** If Σ stakes > 0: one posting (`SETTLEMENT` if `WINNER`, else `REFUND`) debiting the market escrow
   by Σ stakes and crediting each member with `amount > 0`. Members with `amount = 0` (losers) get a line but no entry.

Arithmetic uses unbounded integers in the application (Python `int`): `T · S_i` exceeds 2⁶³ for large pools (vector
`POOL-E14`). The database stores only results, all within `BIGINT`.

### 5.3 The residual tie-break, verified against the reference

`parimutuel.py` builds `rems.append((-r, first_seq[pid], pid))` and sorts ascending, i.e. remainder descending,
then `first_seq` ascending, then participant id ascending (Python string order); `first_seq` is set with
`setdefault` while iterating stakes in acceptance order and only for stakes on the winning outcome. The prototype
port (`prototype/src/domain/pool.ts`) uses the same three keys.

**Member id in production.** Reference participant ids are strings (`"m1"`); production members are UUIDv7. The third
key is never reached: `seq` is unique per market (`UNIQUE (market_id, seq)`), so two winners always differ in
`first_seq`. The implementation MUST nevertheless sort by the full triple, using `user_id` compared as 16-byte
unsigned big-endian values (identical to comparing the lower-case canonical text), and MUST assert that no two
winners share `(r_i, first_seq_i)`; a failed assertion aborts the settlement (fail closed). The generator checks
the same property on every vector.

Worked examples: `POOL-E07` (three winners with equal remainder; the earliest first prediction gets the point),
`POOL-E09` (a larger remainder beats an earlier `seq`), `POOL-E10` (equal totals; the tie is decided by the first
prediction, not by later increments), `POOL-E19` (maximum residual = winners − 1).

### 5.4 Settlement row

`settlement` stores `settlement_kind`, `settlement_reason`, `outcome`, `void_cause` (iff outcome `CANCELLED`),
`event_time`, `scored`, `total` (escrow balance before settlement), `eligible_total`, `late_refund_total`,
`winning_pool`, `losing_pool` (`NULL` for `EVENT_VOID`), `residual`, `posting_id`, and the input and output
commitments ([canonical formats](canonical-formats.md)). `CHECK` constraints bind kind, reason, outcome and totals
together (DDL §8).

### 5.5 Event cancellation and dispute-driven refunds

| Trigger | Outcome passed to `settle` | `void_cause` |
|---|---|---|
| creator cancel before first prediction (M6) | `CANCELLED` | `CREATOR_CANCELLED` (total 0, no posting) |
| admin cancel (M7) | `CANCELLED` | `ADMIN_CANCELLED` |
| moderation removal (M8) | `CANCELLED` | `MODERATION_REMOVED` |
| no proposal by resolve-by + 144 h (M10) | `CANCELLED` | `RESOLVER_UNAVAILABLE` |
| no eligible reviewer (M16) | `CANCELLED` | `NO_ELIGIBLE_REVIEWER` |
| community closed (REQ-C8) | `CANCELLED` | `COMMUNITY_CLOSED` |
| proposal or verdict `INVALID`; vote tie or no votes (M15) | `INVALID` | — (a tie is not a cancellation; it is visible from the `tally` of `DISPUTE_DECIDED`) |
| verdict `CHANGE` to `YES`/`NO` | the changed outcome | — |

A dispute never produces a partial refund: the decided outcome goes through the same `settle` function.

## 6. Challenges

| Step | Ledger effect | Guard |
|---|---|---|
| H1 create | `CHALLENGE_LOCK`: proposer −`a`, escrow +`a` | available ≥ `a`; `1 ≤ a, c ≤ stake_cap` |
| H2 accept `F` | `CHALLENGE_ACCEPT`: opponent −`F`, escrow +`F`; then `CHALLENGE_RELEASE`: escrow −(`a − A`), proposer +(`a − A`) if `a − A > 0` | `1 ≤ F ≤ c`; `A = floor(a·F/c) ≥ 1` else `TOO_SMALL`; opponent available ≥ `F`; echoed `A` and `terms_version` match (§9.3) |
| H3/H4/H5 decline / withdraw / expire | `CHALLENGE_RELEASE`: escrow −`a`, proposer +`a` | — |
| H6 both consent to cancel | `REFUND` (`challenge:{id}:settle`): escrow −(`A+F`), proposer +`A`, opponent +`F`; status `CANCELLED_MUTUAL`; **no settlement row** | `t < close_at` |
| settle with outcome `YES`/`NO` (H10, H11, H14) | `SETTLEMENT`: escrow −(`A+F`), winner +(`A+F`); settlement `WINNER`/`WINNER` | winner = proposer iff outcome = `proposer_side` |
| settle `INVALID`/`CANCELLED` (H9, H14, H15, moderation) | `REFUND`: proposer +`A`, opponent +`F`; settlement `EVENT_VOID` | |
| moderation while `OPEN` | `REFUND`: proposer +`a`; settlement `EVENT_VOID`/`CANCELLED`, `MODERATION_REMOVED` | |

`A = floor(a·F/c)` is computed with unbounded integers and stored; the DDL re-checks it with `numeric`
(`a_matched = div(a::numeric * f, c)`). Challenges are never scored (`scored = false`); the challenge settlement
row sets `winning_pool`/`losing_pool` to the winner's and loser's matched stakes and `residual = 0` (there is
nothing to round: the winner receives the whole escrow).

## 7. Invariant checks

The `invariant_check` job ([state machines §10](domain-state-machines.md#10-background-jobs)) runs hourly, at
worker start, and in the test-suite teardown. It runs as `yapbet_app` in one `REPEATABLE READ` read-only
transaction, so all queries see one snapshot (a mid-check commit cannot produce a false alarm). Every query below
returns **violating rows**; the check passes iff all return none.

| ID | Invariant | M0.2 | Query |
|---|---|---|---|
| ACC-1 | Σ of all account balances per community = 0; the issuance balance is the negative of everything issued | INV-1 | Q1 |
| ACC-2 | Only `ALLOWANCE` and `CORRECTION` touch the issuance account, always as the single debit; issuance balance = −Σ(`ALLOWANCE` + `CORRECTION`) | INV-1 | Q2 |
| ACC-3 | Every posting balances, has ≥ 2 entries and the shape of its kind | INV-1 | Q3 |
| ACC-4 | No negative balance except issuance; issuance ≤ 0 | INV-2 | Q4 |
| ACC-5 | Every market and challenge has exactly one escrow account; escrow of every non-terminal item = Σ its open stakes | INV-3 | Q5 |
| ACC-6 | Escrow of every terminal item = 0; `SETTLED` ⇔ a settlement row exists | INV-3, INV-7 | Q6 |
| ACC-7 | At most one settlement per item and one posting per key (unique constraints; the query re-verifies) | INV-7 | Q7 |
| ACC-8 | Settlement conservation: Σ line amounts = `total` = settlement posting credits; `0 ≤ residual < winners`; Σ residual shares = residual | INV-3, INV-8 | Q8 |
| ACC-9 | Cached balance = Σ entries of the account | INV-2 | Q9 |
| ACC-10 | Determinism: re-running `settle()` on stored predictions, outcome and event time reproduces the stored lines | INV-5 | application step (below) |
| ACC-11 | Every prediction has `t < close_at`; `seq` per market is gap-free `1…last_seq` over predictions ∪ forecast revisions | INV-9 | Q11 |
| ACC-12 | No floating-point or `numeric` column exists in the schema | INV-5 | Q12 |
| ACC-13 | No unrecorded adjustment: every `CORRECTION` posting has its `correction` row (reason, incident) and a community-log entry | INV-7 | Q13 |
| ACC-14 | Challenge arithmetic: accept posting = `F`, release = `a − A` (or `a`), `A = floor(a·F/c)` | — | Q14 |

M0.2 INV-4 (reserve conservation), INV-6 (exactly-once on-chain payout) and INV-10 (pending/final separation) have
no S0 counterpart: there is no chain, reserve or transfer in the MVP.

```sql
-- Q1 ACC-1
SELECT community_id, sum(balance) FROM ledger_account GROUP BY community_id HAVING sum(balance) <> 0;

-- Q2 ACC-2
SELECT p.id, p.kind FROM posting p JOIN entry e ON e.posting_id = p.id JOIN ledger_account a ON a.id = e.account_id
 WHERE a.kind = 'ISSUANCE' AND (p.kind NOT IN ('ALLOWANCE','CORRECTION') OR e.amount > 0)
UNION ALL
SELECT a.id, 'ISSUANCE_TOTAL' FROM ledger_account a
 WHERE a.kind = 'ISSUANCE'
   AND a.balance <> -(SELECT coalesce(sum(e.amount), 0) FROM entry e JOIN posting p ON p.id = e.posting_id
                       JOIN ledger_account m ON m.id = e.account_id
                      WHERE p.community_id = a.community_id AND p.kind IN ('ALLOWANCE','CORRECTION') AND m.kind = 'MEMBER');

-- Q3 ACC-3 (sum and count; the shape is also enforced at commit by posting_check())
SELECT p.id FROM posting p LEFT JOIN entry e ON e.posting_id = p.id
 GROUP BY p.id HAVING count(e.account_id) < 2 OR coalesce(sum(e.amount), 0) <> 0;

-- Q4 ACC-4
SELECT id, kind, balance FROM ledger_account
 WHERE (kind <> 'ISSUANCE' AND balance < 0) OR (kind = 'ISSUANCE' AND balance > 0);

-- Q5 ACC-5
SELECT m.id FROM market m JOIN ledger_account a ON a.market_id = m.id
 WHERE m.status NOT IN ('SETTLED','REJECTED')
   AND a.balance <> (SELECT coalesce(sum(p.stake), 0) FROM prediction p WHERE p.market_id = m.id)
UNION ALL
SELECT c.id FROM challenge c JOIN ledger_account a ON a.challenge_id = c.id
 WHERE c.status IN ('OPEN','ACCEPTED','CLOSED','PROPOSED','DISPUTED')
   AND a.balance <> CASE WHEN c.status = 'OPEN' THEN c.a ELSE c.a_matched + c.f END
UNION ALL   -- every item has exactly one escrow account (otherwise the rows above would be skipped silently)
SELECT m.id FROM market m WHERE NOT EXISTS (SELECT 1 FROM ledger_account a WHERE a.market_id = m.id)
UNION ALL
SELECT c.id FROM challenge c WHERE NOT EXISTS (SELECT 1 FROM ledger_account a WHERE a.challenge_id = c.id);

-- Q6 ACC-6
SELECT m.id FROM market m JOIN ledger_account a ON a.market_id = m.id
 WHERE (m.status IN ('SETTLED','REJECTED') AND a.balance <> 0)
    OR ((m.status = 'SETTLED') <> EXISTS (SELECT 1 FROM settlement s WHERE s.market_id = m.id))
UNION ALL
SELECT c.id FROM challenge c JOIN ledger_account a ON a.challenge_id = c.id
 WHERE (c.status IN ('SETTLED','DECLINED','WITHDRAWN','EXPIRED','CANCELLED_MUTUAL') AND a.balance <> 0)
    OR ((c.status = 'SETTLED') <> EXISTS (SELECT 1 FROM settlement s WHERE s.challenge_id = c.id));

-- Q7 ACC-7
SELECT market_id FROM settlement WHERE market_id IS NOT NULL GROUP BY market_id HAVING count(*) > 1
UNION ALL
SELECT challenge_id FROM settlement WHERE challenge_id IS NOT NULL GROUP BY challenge_id HAVING count(*) > 1
UNION ALL
SELECT p.market_id FROM posting p WHERE p.kind IN ('SETTLEMENT','REFUND') AND p.market_id IS NOT NULL
 GROUP BY p.market_id HAVING count(*) > 1
UNION ALL
SELECT p.challenge_id FROM posting p WHERE p.kind IN ('SETTLEMENT','REFUND') AND p.challenge_id IS NOT NULL
 GROUP BY p.challenge_id HAVING count(*) > 1;

-- Q8 ACC-8
SELECT s.id FROM settlement s
 WHERE s.total <> (SELECT coalesce(sum(l.amount), 0) FROM settlement_line l WHERE l.settlement_id = s.id)
    OR s.residual <> (SELECT coalesce(sum(l.residual_share), 0) FROM settlement_line l WHERE l.settlement_id = s.id)
    OR (s.settlement_kind = 'WINNER' AND s.residual >=
        (SELECT count(*) FROM settlement_line l WHERE l.settlement_id = s.id AND l.payout > 0))
    OR (s.posting_id IS NOT NULL AND s.total <>
        (SELECT sum(e.amount) FROM entry e JOIN ledger_account a ON a.id = e.account_id
          WHERE e.posting_id = s.posting_id AND a.kind = 'MEMBER'))
    OR EXISTS (SELECT 1 FROM settlement_line l JOIN ledger_account a
                 ON a.kind = 'MEMBER' AND a.community_id = s.community_id AND a.user_id = l.user_id
                LEFT JOIN entry e ON e.posting_id = s.posting_id AND e.account_id = a.id
               WHERE l.settlement_id = s.id AND coalesce(e.amount, 0) <> l.amount);

-- Q9 ACC-9
SELECT a.id FROM ledger_account a
 WHERE a.balance <> (SELECT coalesce(sum(e.amount), 0) FROM entry e WHERE e.account_id = a.id);

-- Q11 ACC-11
SELECT p.id FROM prediction p JOIN market m ON m.id = p.market_id WHERE p.t >= m.close_at
UNION ALL
SELECT m.id FROM market m
 WHERE m.last_seq <> (SELECT count(DISTINCT seq) FROM (SELECT seq FROM prediction WHERE market_id = m.id
                                                       UNION SELECT seq FROM forecast_revision WHERE market_id = m.id) s)
    OR m.last_seq <> coalesce((SELECT max(seq) FROM (SELECT seq FROM prediction WHERE market_id = m.id
                                                     UNION SELECT seq FROM forecast_revision WHERE market_id = m.id) s), 0);

-- Q12 ACC-12
SELECT table_name, column_name, data_type FROM information_schema.columns
 WHERE table_schema = 'yapbet' AND data_type IN ('real','double precision','numeric','money');

-- Q13 ACC-13
SELECT p.id FROM posting p
 WHERE p.kind = 'CORRECTION'
   AND NOT EXISTS (SELECT 1 FROM log_entry l WHERE l.community_id = p.community_id AND l.source_id = p.correction_id);

-- Q14 ACC-14
SELECT c.id FROM challenge c
 WHERE c.f IS NOT NULL AND (
       c.a_matched <> div(c.a::numeric * c.f, c.c)
    OR c.f <> (SELECT -e.amount FROM posting p JOIN entry e ON e.posting_id = p.id JOIN ledger_account a ON a.id = e.account_id
                WHERE p.idempotency_key = 'challenge:' || c.id || ':accept' AND a.kind = 'MEMBER')
    OR (c.a > c.a_matched AND c.a - c.a_matched <>
        (SELECT e.amount FROM posting p JOIN entry e ON e.posting_id = p.id JOIN ledger_account a ON a.id = e.account_id
          WHERE p.idempotency_key = 'challenge:' || c.id || ':release' AND a.kind = 'MEMBER')));
```

**ACC-10 (application step).** For every settlement committed since the previous successful run (and for all
settlements in the weekly restore drill), the job reloads the predictions, outcome and event time, runs the same
`settle()` and compares kind, reason, totals, residual and every line; it also recomputes the output commitment.
Q12 accepts no exception: the schema has no `numeric` column (the `numeric` cast in a `CHECK` is an expression,
not a column).

**On failure** (any query returns a row, ACC-10 differs, or the job itself errors):

1. Insert `invariant_check_run(ok = false, failures = [{id, sample rows ≤ 20}])` and set
   `system_flag('settlement_frozen', active = true, reason = 'invariant_check: ACC-…')`, in one transaction.
2. While the flag is active **no settlement transaction commits**: the settling branch of `advance` reads the flag
   after taking the item lock and returns `SETTLEMENT_FROZEN` (request path) or skips the item (worker; it stays due).
   Predictions, proposals, disputes and closes continue
   ([deployment and operations §11](deployment-and-operations.md)).
3. Audit event, alert `InvariantCheckFailed` (critical), UI banner.
4. The flag is lifted only manually (`yapbet-admin settlement unfreeze`) after a passing run; never automatically.

Not guaranteed: the freeze flag is read without a lock, so a settlement that read the flag just before it was set
can still commit; the next check run covers it. The check proves the ledger is consistent with itself, not that an
outcome was decided correctly.

## 8. Corrections

A correction compensates members for a proven bug or fraud **after** settlement (REQ-R8). Rules:

| Rule | Statement |
|---|---|
| Only issuance | a `CORRECTION` posting debits the community's issuance account and credits exactly one member account (enforced by `posting_check()`); one correction row per member credited |
| Never debits members | no posting kind may debit a member except `STAKE`, `CHALLENGE_LOCK`, `CHALLENGE_ACCEPT`, which require a prediction or challenge acceptance by that member; a correction cannot reverse a payout (accepted consequence: an over-payment caused by a bug stays with the member; points have no value) |
| Never re-settles | the settlement row, lines and posting stay as they are; no second settlement can be inserted (`UNIQUE`); scores are not changed ([reputation](reputation.md)) |
| Logged reason | `correction.reason` (≥ 20 characters), `incident_ref`, `created_by_user_id` (staff `OPERATOR`), optional `approved_by_user_id` ≠ creator; a community-log entry with the correction's id and amount ([canonical formats](canonical-formats.md)); an audit event (SEC-ST5) |
| Bounded by intent | the amount is the difference between what the member received and what a correct settlement would have paid, computed by re-running `settle()` with the correct inputs and attached to the incident; members who were over-paid are not debited |
| Freeze first | corrections are made while settlement is frozen (operations runbook) and are themselves checked by the next `invariant_check` (ACC-2, ACC-13) |

Alternative considered: a reversing settlement posting (M0.3 domain model §3.1). Rejected for S0 because it debits
members, may make balances negative after they were spent, and rewrites a result members already received receipts
for.

## 9. Operational cases

### 9.1 Duplicate requests

| Case | Result |
|---|---|
| Same `Idempotency-Key`, same fingerprint, effect committed | stored response returned; no second posting (`idempotency_record` row) |
| Same key, different fingerprint | `IDEMPOTENCY_KEY_REUSED`; nothing applied |
| Same key while the first request is still running | the second blocks on the item lock (or on the `idempotency_record` primary key at insert); after the first commits it returns the stored response; if the first rolled back, the second executes normally |
| Different keys, same intent (double click without key reuse) | two predictions; both are legitimate stake increments if cap and balance allow (state machines §8.2) — the client must reuse its key per intent |
| Internal duplicate (worker re-runs a transition) | state guard after the lock makes it a no-op; the posting key and `UNIQUE (settlement.market_id)` make a second settlement impossible even if a guard were wrong |

### 9.2 Concurrent settlement and worker retries

Settlement is one transaction holding the market (or challenge) row lock (state machines §7). A second worker or a
request-time `advance` blocks on the lock, then sees `SETTLED` and does nothing. If both somehow passed the status
guard, the second insert of `settle:{market_id}` or `UNIQUE (settlement.market_id)` fails with `23505` and the
whole transaction rolls back. Retries: the worker retries a failed item with exponential backoff
([database design §8](database-design.md#8-background-jobs-failure-and-recovery)); every retry recomputes from the
committed facts, so a retry after a partial failure cannot double-apply anything because nothing partial was
committed.

### 9.3 Crash recovery

| Crash point | State after restart | Recovery |
|---|---|---|
| before the settlement transaction commits | nothing of it exists (PostgreSQL atomicity); market still `PROPOSED`/`DISPUTED`/`CLOSED` with `next_due_at` in the past | `advance_due` picks it up; settles once |
| after commit, before the response or notification | settlement, posting, lines, scores, log entry, receipts and outbox rows all committed together | outbox dispatch sends notifications at least once; a client retry gets the stored response |
| between two postings of one transition (e.g. H2 accept and release) | impossible: both postings are in the transition's single transaction | — |

### 9.4 Balance exhaustion across markets

A member with 10 available points sending two 10-point predictions to two different markets: each transaction locks
its own market, then the member account (`ledger_lock_accounts`, ascending id). The second blocks on the account
lock until the first commits, then sees balance 0 and returns `INSUFFICIENT_BALANCE`. Even if the application check
were skipped, the `CHECK (balance >= 0)` on the account aborts the second entry insert. Case `T-CONC-02` /
`T-CONC-11` in [concurrency-cases.md](vectors/economics/concurrency-cases.md).

## 10. What is not guaranteed

- Points have no value; the operator can issue points (corrections) and says so (M0.3). ACC-1 makes every issuance
  visible, not impossible.
- The invariant job detects inconsistencies after the fact (hourly); commit-time triggers prevent the listed
  structural errors but not a wrong outcome or a wrong `settle()` port — the economic vectors and ACC-10 address
  the latter.
- A correct ledger does not imply a correct resolution: resolution quality rests on evidence, disputes and review.
- Settlement freeze is best-effort at the instant it is set (§7).
