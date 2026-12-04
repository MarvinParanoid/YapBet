# Accounting Invariants (native YAP)

Status: **REVISED (M0.5.1, YapChain-first)**, awaiting owner acceptance. Normative ledger model for the MVP on native
testnet YAP with a reserve-backed ledger (Model A, [YapChain-first](../architecture/yapchain-first.md)). Supersedes the
points model of M0.5 and the YAP parts of [accounting and settlement](../architecture/accounting-and-settlement.md)
§1–§6 where they differ (A1–A12 and the obligation-level guarantees of §6.3 are kept and made precise here). The
settlement arithmetic is the accepted M0.2 reference (`research/economics/yapbet_sim/mechanisms/parimutuel.py`,
`challenge.py`), which is **normative**; nothing below changes it — only the unit (yip) and the account names
changed. Tables and triggers: [database design](database-design.md) and [DDL](schema/ddl.sql). Reference vectors:
[vectors/economics](vectors/economics/README.md). Concurrency, crash and chain cases:
[concurrency-cases.md](vectors/economics/concurrency-cases.md). State machines of deposits, withdrawals, intents and
grants: [domain state machines §11](domain-state-machines.md#11-yap-flows-deposits-withdrawals-chain-intents-grants).

## 1. Model in one paragraph

YAP is never created by YapBet. YAP enters the ledger only by a posting that debits the contra account
`chain_reserve` for an **executed** inbound transfer to a YapBet reserve address (a member deposit, a deposit in
suspense, or faucet funding of the operator's accounts), and leaves it only by a posting that credits
`chain_reserve` (YAP sent to someone) and/or `network_fees` (YAP paid to the network as fees, account-creation
surcharges and anchor burns) for an executed outbound transaction. Every other posting moves YAP between accounts
that YapBet owes to someone — members, escrows, pending withdrawals, suspense, operator funds — and nets to zero
among them. Postings and entries are immutable. A member has one global balance (D24 revised); stakes in any
community are locked in that item's escrow account. Settlement empties an escrow into member accounts in one
posting computed by a pure function that reproduces the M0.2 reference. At every reconciliation the on-chain balance
of the reserve addresses equals what the ledger says YapBet holds (§9).

## 2. Accounts

Asset: every account and posting has `asset = 'YAP'` (single asset, A12); amounts are `BIGINT` yip (§3.5).

| Account (vector name) | `account_kind` | One per | Balance sign | Class | Created |
|---|---|---|---|---|---|
| `member:{user}` | `MEMBER` | user (global, all communities) | ≥ 0 | liability to the member | at sign-up; kept after deletion (tombstone, §10) |
| `market:{id}` | `MARKET_ESCROW` | market | ≥ 0 | liability (locked stakes) | with the market (M1/M2); carries `community_id` |
| `challenge:{id}` | `CHALLENGE_ESCROW` | challenge | ≥ 0 | liability (locked stakes) | with the challenge (H1); carries `community_id` |
| `pending_withdrawal:{id}` | `PENDING_WITHDRAWAL` | withdrawal | ≥ 0 | liability (owed to the member until paid on chain) | at the withdrawal request (WD-1) |
| `suspense_deposit` | `SUSPENSE_DEPOSIT` | singleton | ≥ 0 | liability (owed to an unknown sender) | baseline migration |
| `operator_equity` | `OPERATOR_EQUITY` | singleton | ≥ 0 | operator funds | baseline migration |
| `operator_equity:grant_budget` | `GRANT_BUDGET` | singleton (sub-account of operator equity) | ≥ 0 | operator funds earmarked for welcome grants | baseline migration |
| `operator_equity:unclaimed` | `UNCLAIMED` | singleton (sub-account of operator equity) | ≥ 0 | balances of deleted accounts, held claimable (§10) | baseline migration |
| `operator_fees` | `OPERATOR_FEES` | singleton | ≥ 0 | operator funds earmarked for network fees (anchors, reserve transfers) | baseline migration |
| `network_fees` | `NETWORK_FEES` | singleton | ≥ 0, only grows | contra (asset mirror, credit balance): cumulative YAP the reserve paid to the network — fees, burned creation surcharges, anchor burns (derivation §9.2) | baseline migration |
| `chain_reserve` | `CHAIN_RESERVE` | singleton | **≤ 0** — the only account allowed negative | contra (asset mirror): −(YAP received by the reserve − YAP the reserve sent to counterparties) | baseline migration |

- **Asset mirror.** `chain_reserve` and `network_fees` together mirror the on-chain reserve:
  `on-chain balance of the reserve set R = −(chain_reserve + network_fees)` (§9.2). `chain_reserve` alone is the
  net exchange with counterparties (deposits in, payouts out); `network_fees` keeps the cumulative cost of using
  the chain visible as its own number instead of hiding it in the contra account. Both are touched only by
  postings that name an executed chain transaction (ACC-15).
- **Reserve set R.** The YapBet-controlled addresses: hot, cold and anchor ([YapChain-first §5.3](../architecture/yapchain-first.md#53-reserve-topology-alpha)).
  Moves between them are not ledger events (the YAP stays in R); only their fees are (`RESERVE_TRANSFER_FEE`).
- **Mode qualification (D120, D121).** The statements below about the absence of an issuance account describe
  YAPCHAIN_BACKED. A STANDALONE deployment has one singleton `ISSUANCE` contra account (the only account other than
  `chain_reserve` that may be negative) and no reserve; see the [standalone contract](standalone-contract.md).
- **Removed:** the per-community `ISSUANCE` account, per-community member accounts, the `ALLOWANCE` posting kind and
  the policy `allowance` field (D24, D35 revised, REQ-B9). Nothing in the ledger can mint YAP.
- **No rake, no house account.** Rake is 0 (REQ-B5) and residuals go to winners (§5.3); no settlement ever credits
  an operator account.

## 3. Balances and obligations

### 3.1 What a member sees (REQ-W1)

| Quantity | Definition | Ledger? |
|---|---|---|
| available | `ledger_account.balance` of `member:{user}` | yes; cached column maintained only by the entry trigger (ACC-9) |
| locked | Σ stakes of the member's predictions in markets not `SETTLED` + for each non-terminal challenge: `a` (proposer, `OPEN`); `A` (proposer) or `F` (opponent) once accepted — the member's share of escrow accounts | derived (query below) |
| withdrawals in progress | Σ balance of the member's `pending_withdrawal:{id}` accounts (gross amounts) | yes |
| deposits on their way | transfers to the reserve seen by the gateway **before** finality (mempool, or a block not yet processed) | **no** — a display state only; nothing is credited until the deposit is final with code 0 (DEP-1) |
| holdings | available + locked + withdrawals in progress | derived |

```sql
-- locked YAP of one member, across all communities
SELECT coalesce((SELECT sum(p.stake) FROM prediction p JOIN market m ON m.id = p.market_id
                  WHERE p.user_id = $user AND m.status <> 'SETTLED'), 0)
     + coalesce((SELECT sum(CASE WHEN c.status = 'OPEN' THEN (CASE WHEN c.proposer_user_id = $user THEN c.a ELSE 0 END)
                                 WHEN c.proposer_user_id = $user THEN c.a_matched ELSE c.f END)
                   FROM challenge c
                  WHERE $user IN (c.proposer_user_id, c.opponent_user_id)
                    AND c.status IN ('OPEN','ACCEPTED','CLOSED','PROPOSED','DISPUTED')), 0) AS locked;
```

Per escrow account, Σ over members of their locked share equals the escrow balance (ACC-5). The API never offers a
"withdraw stake" operation (REQ-P3).

### 3.2 Settlement and refund obligations

Settlement and refund obligations are **internal**: an escrow owes its members exactly its balance, and the
settlement transaction pays all of it in one posting (§5, §6) — there is no partially paid state, no payout queue
and no chain transaction. A residual of `R < winners` yip goes to winners by largest remainder (§5.3); an escrow of a
terminal item is always 0 (ACC-6), so no dust is ever left behind. The only obligations that leave YapBet are
**chain obligations** (withdrawals, deposit returns, anchors, reserve transfers), handled by the gateway with
obligation-level at-most-once semantics (§9.3, [state machines §11.3](domain-state-machines.md#113-chain-obligation-and-intent-gateway)).

### 3.3 Operator fee reserves

`operator_fees` is a float of operator YAP that pays every network fee YapBet itself incurs: anchors (`Burn{1 yip}`
+ 1 000 yip), reserve transfers (1 000 yip, + 1 000 000 yip once to create a new reserve address). It is funded by
faucet transfers (`OPERATOR_FUNDING`) or from `operator_equity` (`OPERATOR_TRANSFER`). Fees of member withdrawals
and deposit returns are deducted from the amount sent (WD-2), never paid from `operator_fees` — except the fee-free
final withdrawal of a closing account (WD-6), whose fee `operator_fees` reserves by a `FEE_WAIVER` posting in the
request transaction (so the later `FINAL` posting cannot fail for lack of float). If `operator_fees` is
too small, the posting fails on `balance ≥ 0`; the gateway checks the float before signing an operator-paid
obligation and alerts below a threshold (anchors then queue, nothing else stops).

### 3.4 Community attribution

Balances are per user; stakes are attributed to a community **through the item**: every escrow account and every
`STAKE`, `CHALLENGE_*`, `SETTLEMENT` and `REFUND` posting carries the `community_id` of its market or challenge
(composite foreign key, so the attribution cannot disagree with the item). Community statistics, exports and logs
use this attribution. Cross-community double spending is impossible because there is only one balance to spend: a
stake in community A and a stake in community B by the same member both debit `member:{user}` under the same account
lock, and the second fails `INSUFFICIENT_BALANCE` (and, failing that, `CHECK (balance ≥ 0)`) when the first used the
YAP (vector `LED-15`, case `T-CONC-11`).

### 3.5 Units and limits (fail closed)

All amounts are integer yip. The database stores `BIGINT` (signed 64-bit, max 2⁶³ − 1 ≈ 9.22 · 10¹⁸ yip);
YapChain amounts are `u64` and the API carries decimal strings ([README](README.md#units-and-number-types)). Rule:
**any amount that does not fit a non-negative `BIGINT` is rejected, never truncated or wrapped**: the API answers
`VALIDATION_FAILED` for such a request; the gateway's watcher stops at a block containing a reserve transaction whose
amount or fee exceeds 2⁶³ − 1 and alerts (the cursor does not advance, nothing is credited), because silently
skipping it would break the reserve identity. Settlement arithmetic uses unbounded integers (`T · S_i` exceeds
2⁶³ — vectors `POOL-E14`, `POOL-E21`); only its results, each ≤ the escrow total, are stored.

## 4. Postings

### 4.1 Rules for every posting

| Rule | Statement | Enforced by |
|---|---|---|
| Immutable | `posting` and `entry` rows are never updated or deleted — not even by a community purge | no `UPDATE`/`DELETE` grant; `forbid_fact_mutation('ledger')` for every role |
| Balanced | Σ `entry.amount` = 0; ≥ 2 entries; no zero-amount entry; at most one entry per account per posting | deferred `posting_balanced` trigger at commit; `CHECK (amount <> 0)`; `PRIMARY KEY (posting_id, account_id)` |
| Closed at commit | entries can only be added by the transaction that inserted the posting | `entry_same_tx` trigger |
| Own accounts only | escrow entries belong to the posting's market/challenge; pending entries to its withdrawal; member entries of single-member kinds to the posting's `user_id` | `posting_check()` |
| Shape per kind | the accounts and signs of §4.2 | `posting_check()` |
| Backed by facts | amounts equal the facts behind them: a deposit credit = the executed transaction's amount; a withdrawal final = net and fee of the executed transaction; a grant = the grant row; a correction = the correction row | `posting_check()` reads `chain_tx`, `deposit`, `withdrawal`, `chain_obligation`, `chain_intent`, `welcome_grant`, `correction` |
| Chain boundary | a posting touching `chain_reserve` or `network_fees` names exactly one executed chain transaction (`yap_tx_id`, unique across postings) | `CHECK`s and `UNIQUE (yap_tx_id)` |
| Keyed | `idempotency_key` is unique; one effect has one key (§4.3) | `UNIQUE (idempotency_key)` and per-reference partial unique indexes |
| Balance effect | every entry changes its account's cached balance in the same statement; a negative balance (or a positive `chain_reserve`) aborts the statement | `entry_apply` trigger + `CHECK`s on `ledger_account` |

Only the chain gateway (database role `yapbet_gateway`) can write `chain_tx`, intents and attempts; only the
application (`yapbet_app`) can write postings. A compromised application therefore cannot invent a deposit (it
cannot insert the executed transaction a credit must match), and a compromised gateway cannot move ledger balances
([database design §5](database-design.md#5-privileges-and-append-only-enforcement)).

### 4.2 Posting kinds

"Debit" = negative entry, "credit" = positive entry. "Chain tx" = the posting names an executed transaction
(`yap_tx_id`). "Boundary" = the posting changes the total YapBet holds (it crosses the reserve boundary); all
other kinds redistribute inside the ledger.

| `posting_kind` | Debit | Credit | Entries | Chain tx | Boundary | Written by |
|---|---|---|---|---|---|---|
| `DEPOSIT_CREDIT` | `chain_reserve` (arrival) **or** `suspense_deposit` (attribution) | `member:{user}` | 2 | arrival: yes; attribution: no | arrival: in | deposit ingestion (DEP-3); staff attribution of a suspense deposit |
| `DEPOSIT_SUSPENSE` | `chain_reserve` | `suspense_deposit` | 2 | yes | in | deposit ingestion without valid attribution |
| `DEPOSIT_RETURN` | `suspense_deposit` (deposit amount) | `chain_reserve` (amount returned) + `network_fees` (fee) | 3 | yes | out | return obligation FINAL |
| `GRANT` | `operator_equity:grant_budget` | `member:{user}` | 2 | no | — | welcome grant (§11.4 of the state machines) |
| `GRANT_BUDGET_FUNDING` | `chain_reserve` | `operator_equity:grant_budget` | 2 | yes | in | faucet transfer with the grant-funding memo (§4.4) |
| `OPERATOR_FUNDING` | `chain_reserve` | `operator_fees` or `operator_equity` | 2 | yes | in | faucet/operator transfer with the fee-float or equity memo |
| `OPERATOR_TRANSFER` | one of `operator_equity`, `…:grant_budget`, `operator_fees` | another of them | 2 | no | — | staff action with `actor_user_id` and `reason` (never touches members or `unclaimed`) |
| `STAKE` | `member:{user}` | `market:{id}` | 2 | no | — | P1 |
| `CHALLENGE_LOCK` | `member:{proposer}` | `challenge:{id}` | 2 | no | — | H1 (`a`) |
| `CHALLENGE_ACCEPT` | `member:{opponent}` | `challenge:{id}` | 2 | no | — | H2 (`F`) |
| `CHALLENGE_RELEASE` | `challenge:{id}` | `member:{proposer}` | 2 | no | — | H2 (`a − A`, only if > 0); H3/H4/H5 (`a`) |
| `SETTLEMENT` | one escrow | ≥ 1 `member:*` | 1 + members paid | no | — | settlement with `settlement_kind = WINNER` |
| `REFUND` | one escrow | ≥ 1 `member:*` | 1 + members paid | no | — | settlement `ONE_SIDED_REFUND`, `NO_STAKES` (late refunds), `EVENT_VOID`; H6 mutual cancel |
| `WITHDRAWAL_REQUEST` | `member:{user}` (gross) | `pending_withdrawal:{id}` | 2 | no | — | WD-1 |
| `WITHDRAWAL_FINAL` | `pending_withdrawal:{id}` (gross; + `fee_reserved` if fee waived) | `chain_reserve` (net) + `network_fees` (fee of the executed tx) [+ `member:{user}` (gross − net − fee, if > 0), or, fee waived, `operator_fees` (fee_reserved − fee, if > 0)] | 3 or 4 | yes | out | WD-3, WD-6, at intent `FINAL` |
| `WITHDRAWAL_REJECT` | `pending_withdrawal:{id}` | `member:{user}` (gross) [+ `operator_fees` (fee_reserved) if fee waived] | 2 or 3 | no | — | WD-4: no obligation, or an obligation `CANCELLED` with exec state `NEVER_SIGNED` / `PROVEN_NOT_EXECUTED` (ACC-23) |
| `FEE_WAIVER` | `operator_fees` (fee_reserved) | `pending_withdrawal:{id}` | 2 | no | — | WD-6: final withdrawal of a `CLOSING` account, in the request transaction |
| `ANCHOR_FEE` | `operator_fees` | `network_fees` (fee + burned amount) | 2 | yes | out | anchor obligation FINAL |
| `RESERVE_TRANSFER_FEE` | `operator_fees` | `network_fees` (fee, incl. a creation surcharge) | 2 | yes | out | hot↔cold, hot→anchor, key-migration transfer FINAL (the amount stays in R) |
| `RESERVE_LOSS` | one operator account | `chain_reserve` (amount sent) and/or `network_fees` (fee, burn) | 2–3 | yes (a **foreign** reserve tx) | out | owner decision after an incident (§9.5); `actor_user_id`, `reason` |
| `CORRECTION` | `operator_equity` | `member:{user}` | 2 | no | — | operator correction (§8) |
| `UNCLAIMED_SWEEP` | `member:{user}` | `operator_equity:unclaimed` | 2 | no | — | account deletion (§10): only an acknowledged `FORFEIT`, at the start of the grace period |
| `UNCLAIMED_CLAIM` | `operator_equity:unclaimed` | `member:{user}` | 2 | no | — | a claim granted under D26′ (§10); `actor_user_id`, `reason` |

The kinds that may **debit a member** are exactly: `STAKE`, `CHALLENGE_LOCK`, `CHALLENGE_ACCEPT` (the member's own
prediction or challenge action), `WITHDRAWAL_REQUEST` (the member's own step-up-authenticated request) and
`UNCLAIMED_SWEEP` (only for an account being deleted or deleted, §10). No operator action can debit a member
(ACC-22). A settlement posting is the only posting that debits a market escrow, and it debits the full balance;
a settlement with `total = 0` writes no posting.

### 4.3 Idempotency keys

| Effect | Key | Note |
|---|---|---|
| Deposit arrival (`DEPOSIT_CREDIT`, `DEPOSIT_SUSPENSE`, `GRANT_BUDGET_FUNDING`, `OPERATOR_FUNDING`) | `deposit:{yap_tx_id}` | plus `UNIQUE (deposit.yap_tx_id)` and `UNIQUE (posting.yap_tx_id)`: one arrival per executed transaction, whichever path |
| Suspense attribution | `deposit:{yap_tx_id}:attribute` | plus `UNIQUE (deposit_id) WHERE kind = 'DEPOSIT_CREDIT'`: a deposit is credited to a member at most once in total |
| Suspense return | `deposit:{yap_tx_id}:return` | once; excludes attribution (a return obligation blocks attribution) |
| Welcome grant | `grant:{user_id}` | plus `UNIQUE (welcome_grant.user_id)`, `UNIQUE (posting.grant_id)` |
| Stake | `stake:{prediction_id}` | |
| Challenge lock / accept / release / settle | `challenge:{id}:lock`, `:accept`, `:release`, `:settle` | at most one release (either `a − A` at H2 or `a` at H3/H4/H5) and one terminal movement |
| Market settlement | `settle:{market_id}` | plus `UNIQUE (settlement.market_id)` |
| Withdrawal | `withdrawal:{id}:request`, `withdrawal:{id}:fee-waiver`, `withdrawal:{id}:final`, `withdrawal:{id}:reject` | plus `UNIQUE (withdrawal_id)` per request, per waiver and per terminal posting |
| Anchor fee, reserve-transfer fee | the obligation key (`obligation:ANCHOR:{period}`, `obligation:RESERVE_TRANSFER:{ref}`) | plus `UNIQUE (posting.obligation_id)`: one fulfilment per obligation |
| Reserve loss | `loss:{yap_tx_id}` | |
| Operator transfer | `operator-transfer:{id}` | |
| Correction | `correction:{correction_id}` | |
| Unclaimed sweep | `unclaimed:{user_id}:forfeit` | once per deletion |
| Unclaimed claim | `unclaimed-claim:{claim_id}` | |

`{yap_tx_id}` is the lower-case hex of the 32-byte YapChain transaction id; UUIDs are lower-case canonical text. A key
collision raises `23505`; the service treats it as "already applied" only after re-reading the existing posting and
checking that it is the same effect (same kind, same entries); any difference is an internal error and is alerted.

### 4.4 Deposit attribution

Applied by the deposit-ingestion job to every executed (code 0) inbound transfer to a reserve address from outside
R, in block order, exactly once per `yap_tx_id` ([state machines §11.1](domain-state-machines.md#111-deposit)):

| # | Condition | Result |
|---|---|---|
| 1 | sender = a configured operator funding address (the testnet faucet) **and** memo = the configured grant-funding memo | `GRANT_BUDGET_FUNDING` → `operator_equity:grant_budget` |
| 2 | sender = a configured funding address and memo = the fee-float or equity memo | `OPERATOR_FUNDING` → `operator_fees` / `operator_equity` |
| 3 | anything else from a configured funding address | `DEPOSIT_SUSPENSE` (never an automatic member credit) |
| 4 | recipient is the hot reserve and memo = an active deposit code, or a code revoked less than 30 days ago (DEP-5) | `DEPOSIT_CREDIT` → that member (amount as received, even below `min_deposit`) |
| 5 | no valid code, but the sender is exactly one member's `VERIFIED` withdrawal address | `DEPOSIT_CREDIT` → that member |
| 6 | otherwise, and every deposit to the cold or anchor address | `DEPOSIT_SUSPENSE` |

Above `second_node_threshold` the deposit stays `SEEN` (no posting) until a second, independent node confirms the
transaction (DEP-4) — a member deposit and a funding arrival alike (rules 1–2; the funding row keeps its purpose
and is funded once confirmed; ddl.sql revision 0005). Q15 and the reconciliation count a `SEEN` deposit as
waiting for the second node, never as an unposted transaction. Funding memos and addresses are deployment configuration, recorded in the audit log when
changed; [canonical formats](canonical-formats.md) defines the memo bytes.

### 4.5 Withdrawal fee (WD-2, WD-3)

`fee_reserved = min_fee + (account_creation_fee if the address did not exist on chain at the preview)`, `net = gross −
fee_reserved ≥ 1 yip` (else rejected at request), the obligation pays `net` with `max_fee = fee_reserved`. The fee
actually signed is `min_fee` (+ surcharge if the address does not exist at signing); accounts are never deleted on
YapChain, so the signed fee can only be ≤ the reserved one (an address can appear between preview and signing, never
disappear). At `FINAL` the posting uses the **executed** transaction's fee: `network_fees` + fee, `chain_reserve` + net,
and the difference `gross − net − fee` (the unused surcharge, else 0) back to the member. The gateway refuses to
sign a fee above `max_fee` (the `chain_intent_attempt` trigger enforces it), so a withdrawal can never cost the member
more than the preview. The attempt trigger also enforces the gateway fee ceiling: the fee is exactly `min_fee`, or
`min_fee + account_creation_fee` for a transfer, and never above `chain_network.gateway_fee_ceiling` (pinned interface
R-3: neither offline signing nor `send` limits the fee). Protocol fact: `creates(tx)` is decided at execution and the
fee is charged exactly as signed, so a surcharge signed for an address that appears before execution is charged in full
(the member paid at most what the preview showed). **Fee waived (WD-6):** `net = gross`; `fee_reserved` comes from
`operator_fees` (`FEE_WAIVER`); at `FINAL` the unused reserve returns to `operator_fees`, not to the member.

### 4.6 Welcome grants: caps and abuse

| Item | Value / rule |
|---|---|
| Grant | 100 YAP (100 000 000 yip) once per user, first invitation join only (D35) |
| Initial budget | 10 000 YAP funded on chain into `operator_equity:grant_budget` (`GRANT_BUDGET_FUNDING`) |
| Daily cap | **20 grants per UTC day = 2 000 YAP/day** (grant policy v1; a refused `DAILY_CAP` grant is credited on a later claim) |
| Per-inviter cap | 20 grants per inviter, ever (refusal final) |
| Maximum total grant liability | = the funded budget: Σ `GRANT` ≤ Σ `GRANT_BUDGET_FUNDING` + net `OPERATOR_TRANSFER` into the budget, all of it YAP received on chain (ACC-2, ACC-25). Never an overdraft: `grant_budget ≥ 0` is a `CHECK`, the `GRANT` posting fails and the grant is `REFUSED` (`BUDGET_EXHAUSTED`) |
| Atomic, idempotent | grant row + posting in one transaction, key `grant:{user_id}`, `UNIQUE (welcome_grant.user_id)`; the `welcome_grant_caps` trigger takes the `GRANT_BUDGET` account lock and counts the UTC day's and the inviter's credited grants under it, with the current, unpaused policy |
| One class of YAP | granted YAP is ordinary, withdrawable YAP; no non-withdrawable class exists |

**Residual risk: invitation farming and immediate withdrawal.** An inviter (or a ring of colluding accounts) that
obtains 20 sign-ups through invitations — each needing its own verified email — can collect up to 20 × 100 = **2 000
YAP** per inviter and withdraw it to own wallets, minus 1 000 yip per withdrawal (+ 1 YAP per never-funded address);
the daily cap bounds the rate to 2 000 YAP/day across all inviters and the funded budget bounds the total to
10 000 YAP. Testnet YAP has no market value but is transferable, so whether giving it away matters legally is open
(legal L12). Mitigations: invitation-only accounts; one grant per verified email (and per-email exclusion of
re-registrations after deletion); per-inviter and daily caps enforced in the database; staff anomaly review (many
grants from one inviter withdrawn to few addresses, fresh addresses, same-time sign-ups); the first withdrawal of a
new account goes to staff review (SEC-W7); `grant_policy.paused` stops all grants at once; budget exhaustion pauses
grants (no overdraft).

## 5. Pool settlement

### 5.1 Inputs

`settle(predictions, outcome, event_time)` is a pure function. Inputs, all read under the market lock:

| Input | Source |
|---|---|
| predictions | all `prediction` rows of the market ordered by `seq` (stable: no insert without the market lock). Zero-stake forecasts have no prediction row and never enter settlement |
| outcome | `YES`, `NO`, `INVALID` or `CANCELLED` from the final resolution (proposal confirmed by silence, a verdict, a vote, or a void transition) |
| event_time | from the proposal or the verdict (state machines §3.3); `NULL` if none |

Parameters are fixed (approved M0.2 defaults): rake 0, residual policy largest remainder, one side empty → refund.
There is no per-community setting for any of them.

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
   `scored = true` for all three kinds (one-sided refunds keep scores, M0.2; [reputation](reputation.md)).
4. **Winner payouts** (`WINNER` only). For each member *i* with eligible stake `S_i > 0` on `outcome`
   (aggregated over all their eligible predictions):
   `q_i = floor(T · S_i / W)`, `r_i = (T · S_i) mod W`. Residual `R = T − Σ q_i`, with `0 ≤ R < n_winners`.
   Order the winners by **(r_i descending, first_seq_i ascending, member id ascending)** and give `+1` yip to the
   first `R` of them. `first_seq_i` = the smallest `seq` among member *i*'s eligible predictions on the winning side.
   Losers' payout is 0.
5. **Lines.** One `settlement_line` per member with any prediction: `stake_total`, `eligible_stake`,
   `payout` (winner: `q_i` + residual share; refund kinds: `eligible_stake`; loser: 0), `residual_share ∈ {0,1}`,
   `late_refund`, `amount = payout + late_refund`.
6. **Posting.** If Σ stakes > 0: one posting (`SETTLEMENT` if `WINNER`, else `REFUND`) debiting the market escrow
   by Σ stakes and crediting each member with `amount > 0`. Members with `amount = 0` (losers) get a line but no entry.

Arithmetic uses unbounded integers in the application (Python `int`): `T · S_i` exceeds 2⁶³ for large pools
(vectors `POOL-E14`, `POOL-E21`). The database stores only results, all within `BIGINT` (§3.5).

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

**No silent loss of residual payouts.** The residual is at most `winners − 1` yip and is always paid to winners;
the escrow ends at exactly 0 (ACC-6, ACC-8). Nothing is rounded to the operator.

Worked examples: `POOL-E07` (three winners with equal remainder; the earliest first prediction gets the yip),
`POOL-E09` (a larger remainder beats an earlier `seq`), `POOL-E10` (equal totals; the tie is decided by the first
prediction, not by later increments), `POOL-E19` (maximum residual = winners − 1), `LED-05` (in the ledger flow).

### 5.4 Settlement row

`settlement` stores `settlement_kind`, `settlement_reason`, `outcome`, `void_cause` (iff outcome `CANCELLED`),
`event_time`, `scored`, `total` (escrow balance before settlement), `eligible_total`, `late_refund_total`,
`winning_pool`, `losing_pool` (`NULL` for `EVENT_VOID`), `residual`, `posting_id`, and the input and output
commitments ([canonical formats](canonical-formats.md)). `CHECK` constraints bind kind, reason, outcome and totals
together (DDL §11).

### 5.5 Event cancellation and dispute-driven refunds

| Trigger | Outcome passed to `settle` | `void_cause` |
|---|---|---|
| creator cancel before first prediction (M6) | `CANCELLED` | `CREATOR_CANCELLED` (total 0, no posting) |
| admin cancel (M7) | `CANCELLED` | `ADMIN_CANCELLED` |
| moderation removal (M8) | `CANCELLED` | `MODERATION_REMOVED` |
| no proposal by resolve-by + 144 h (M10) | `CANCELLED` | `RESOLVER_UNAVAILABLE` |
| no eligible reviewer (M16) | `CANCELLED` | `NO_ELIGIBLE_REVIEWER` |
| community closed (REQ-C8) | `CANCELLED` | `COMMUNITY_CLOSED` |
| proposal or verdict `INVALID`; vote tie or no votes (M15) | `INVALID` | — |
| verdict `CHANGE` to `YES`/`NO` | the changed outcome | — |

A dispute never produces a partial refund: the decided outcome goes through the same `settle` function.

## 6. Challenges

| Step | Ledger effect | Guard |
|---|---|---|
| H1 create | `CHALLENGE_LOCK`: proposer −`a`, escrow +`a` | available ≥ `a`; `1 ≤ a, c ≤ stake_cap` |
| H2 accept `F` | `CHALLENGE_ACCEPT`: opponent −`F`, escrow +`F`; then `CHALLENGE_RELEASE`: escrow −(`a − A`), proposer +(`a − A`) if `a − A > 0` | `1 ≤ F ≤ c`; `A = floor(a·F/c) ≥ 1` else `TOO_SMALL`; opponent available ≥ `F`; echoed `A` and `terms_version` match |
| H3/H4/H5 decline / withdraw / expire | `CHALLENGE_RELEASE`: escrow −`a`, proposer +`a` | — |
| H6 both consent to cancel | `REFUND` (`challenge:{id}:settle`): escrow −(`A+F`), proposer +`A`, opponent +`F`; status `CANCELLED_MUTUAL`; no settlement row | `t < close_at` |
| settle with outcome `YES`/`NO` (H10, H11, H14) | `SETTLEMENT`: escrow −(`A+F`), winner +(`A+F`) | winner = proposer iff outcome = `proposer_side` |
| settle `INVALID`/`CANCELLED` (H9, H14, H15, moderation) | `REFUND`: proposer +`A`, opponent +`F`; settlement `EVENT_VOID` | |
| moderation while `OPEN` | `REFUND`: proposer +`a`; settlement `EVENT_VOID`/`CANCELLED`, `MODERATION_REMOVED` | |

`A = floor(a·F/c)` is computed with unbounded integers and stored; the DDL re-checks it with a `numeric`
expression (`a_matched = div(a::numeric * f, c)`). Challenges are never scored; the challenge settlement row sets
`winning_pool`/`losing_pool` to the matched stakes and `residual = 0` (the winner receives the whole escrow).

## 7. Invariant checks

The `invariant_check` job ([state machines §10](domain-state-machines.md#10-background-jobs)) runs hourly, at
worker start, and in the test-suite teardown, as `yapbet_app` in one `REPEATABLE READ` read-only transaction, so all
queries see one snapshot. Every query returns **violating rows**; the check passes iff all return none — except
Q20 and Q21, which return the ledger-side values compared with the node at a cut. All queries were run against the
database left by the [DDL smoke test](schema/ddl-smoke-test.sql) on PostgreSQL 18.1 (their only hit there is the
smoke fixture's accepted challenge, which deliberately has no escrow account). The reserve
identity against the chain (ACC-20, ACC-21) needs the node and runs in the gateway's `reserve_reconcile` job (§9.4);
its ledger side is the query Q20.

| ID | Invariant | M0.3 / M0.2 | Query |
|---|---|---|---|
| ACC-1 | Σ of all account balances = 0 | A1 / INV-1 | Q1 |
| ACC-2 | **No unbacked YAP:** only arrival kinds debit `chain_reserve`, each for an executed inbound transfer from outside R, by exactly its amount; nothing else ever increases what YapBet holds | A1 / INV-1 | Q2 |
| ACC-3 | Every posting balances, has ≥ 2 entries and the shape of its kind | A1 | Q3 |
| ACC-4 | No negative balance except `chain_reserve`, which is ≤ 0 | A2 / INV-2 | Q4 |
| ACC-5 | Every market and challenge has exactly one escrow account; escrow of every non-terminal item = Σ its open stakes | A3 / INV-3 | Q5 |
| ACC-6 | Escrow of every terminal item = 0; `SETTLED` ⇔ a settlement row exists | A3, A8 / INV-3, INV-7 | Q6 |
| ACC-7 | At most one settlement per item and one posting per key (unique constraints; the query re-verifies) | A8 / INV-7 | Q7 |
| ACC-8 | Settlement conservation: Σ line amounts = `total` = settlement posting credits; `0 ≤ residual < winners`; Σ residual shares = residual | A3 / INV-3, INV-8 | Q8 |
| ACC-9 | Cached balance = Σ entries of the account | A2 | Q9 |
| ACC-10 | Determinism: re-running `settle()` on stored predictions, outcome and event time reproduces the stored lines | A6 / INV-5 | application step |
| ACC-11 | Every prediction has `t < close_at`; `seq` per market is gap-free `1…last_seq` over predictions ∪ forecast revisions | A9 / INV-9 | Q11 |
| ACC-12 | No floating-point or `numeric` column exists in the schema | INV-5 | Q12 |
| ACC-13 | **No unrecorded adjustment:** every `CORRECTION` has its `correction` row and a community-log entry when it concerns an item; every `OPERATOR_TRANSFER`, `RESERVE_LOSS`, `UNCLAIMED_CLAIM` names a staff actor and a reason | INV-7 | Q13 |
| ACC-14 | Challenge arithmetic: accept posting = `F`, release = `a − A` (or `a`), `A = floor(a·F/c)` | — | Q14 |
| ACC-15 | **Chain mapping:** every executed reserve transaction (`chain_tx`) has exactly one posting, except internal transfers whose only posting is their fee, and every posting touching `chain_reserve`/`network_fees` names one | A4, A7 / INV-4 | Q15 |
| ACC-16 | **Deposits credited once:** a deposit's status agrees with its postings; at most one member credit per deposit; credit amount = transaction amount | A1 | Q16 |
| ACC-17 | **Withdrawals paid once:** an open withdrawal holds exactly its gross in pending; `FINAL` ⇔ one final posting whose net and fee equal the executed transaction; at most one obligation and one executed transaction per withdrawal | A7 / INV-6, INV-10 | Q17 |
| ACC-18 | **Intents:** `(sender, nonce)` unique; a `FINAL` intent's transaction is one of its own attempts at that `(sender, nonce)`; every executed transaction **from** R is the final transaction of exactly one intent or is recorded as a `RESERVE_LOSS` | A7 / INV-6 | Q18 |
| ACC-19 | **Grants:** at most one per user; a credited grant has exactly one posting of its amount | — | Q19 |
| ACC-20 | **Reserve identity** at a reconciliation cut `H` (§9.2): Σ on-chain balances of R at `H` = `mirror(H)` (`PASS`); otherwise classified by §9.4 | A4 / INV-4 | Q20 (ledger side) + node |
| ACC-21 | **Nonces:** for every address in R, `nonce(a)` at `H` = `nonce_baseline + #executed transactions from a with height ≤ H`; `next_nonce ≥` every allocated nonce + 1 | A7 | Q21 (ledger side) + node |
| ACC-22 | **Members are debited only by their own actions** (§4.2) | — | Q22 |
| ACC-23 | **No release from an ambiguous obligation:** a `CANCELLED` obligation is `NEVER_SIGNED` or `PROVEN_NOT_EXECUTED`; `WITHDRAWAL_REJECT` (once an obligation exists) and suspense attribution (once a return exists) only after `CANCELLED`; no attempt signed after a cancellation request; no intent without an attempt (nonce hole) | A7 | Q23 |
| ACC-24 | **Internal reserve transfers never move member liabilities:** a transaction between two reserve addresses is posted only as `RESERVE_TRANSFER_FEE` (`operator_fees → network_fees`, exactly its fee) | A4 | Q24 |
| ACC-25 | **Grants bounded:** credited grants per UTC day ≤ daily cap; per inviter ≤ per-inviter cap; `grant_budget` never negative, so Σ grants ≤ YAP funded on chain into the budget | — | Q25 |
| ACC-26 | **Fee waivers only for closing accounts**, the account-creation surcharge waived at most once per deletion request | — | Q26 |

```sql
-- Q1 ACC-1
SELECT sum(balance) FROM ledger_account HAVING sum(balance) <> 0;

-- Q2 ACC-2: debits of chain_reserve only by arrival kinds, for inbound transfers from outside R, of exactly that amount
SELECT p.id, p.kind FROM posting p JOIN entry e ON e.posting_id = p.id JOIN ledger_account a ON a.id = e.account_id
 WHERE a.kind = 'CHAIN_RESERVE' AND e.amount < 0
   AND (p.kind NOT IN ('DEPOSIT_CREDIT','DEPOSIT_SUSPENSE','GRANT_BUDGET_FUNDING','OPERATOR_FUNDING')
        OR NOT EXISTS (SELECT 1 FROM chain_tx t JOIN deposit d ON d.yap_tx_id = t.yap_tx_id
                        WHERE t.yap_tx_id = p.yap_tx_id AND d.id = p.deposit_id AND -e.amount = t.amount
                          AND t.recipient IN (SELECT address FROM reserve_address)
                          AND t.sender NOT IN (SELECT address FROM reserve_address)));

-- Q3 ACC-3 (sum and count; the shape is also enforced at commit by posting_check())
SELECT p.id FROM posting p LEFT JOIN entry e ON e.posting_id = p.id
 GROUP BY p.id HAVING count(e.account_id) < 2 OR coalesce(sum(e.amount), 0) <> 0;

-- Q4 ACC-4
SELECT id, kind, balance FROM ledger_account
 WHERE (kind <> 'CHAIN_RESERVE' AND balance < 0) OR (kind = 'CHAIN_RESERVE' AND balance > 0);

-- Q5 ACC-5
SELECT m.id FROM market m JOIN ledger_account a ON a.market_id = m.id AND a.kind = 'MARKET_ESCROW'
 WHERE m.status NOT IN ('SETTLED','REJECTED')
   AND a.balance <> (SELECT coalesce(sum(p.stake), 0) FROM prediction p WHERE p.market_id = m.id)
UNION ALL
SELECT c.id FROM challenge c JOIN ledger_account a ON a.challenge_id = c.id AND a.kind = 'CHALLENGE_ESCROW'
 WHERE c.status IN ('OPEN','ACCEPTED','CLOSED','PROPOSED','DISPUTED')
   AND a.balance <> CASE WHEN c.status = 'OPEN' THEN c.a ELSE c.a_matched + c.f END
UNION ALL
SELECT m.id FROM market m WHERE NOT EXISTS (SELECT 1 FROM ledger_account a WHERE a.market_id = m.id AND a.kind = 'MARKET_ESCROW')
UNION ALL
SELECT c.id FROM challenge c WHERE NOT EXISTS (SELECT 1 FROM ledger_account a WHERE a.challenge_id = c.id AND a.kind = 'CHALLENGE_ESCROW');

-- Q6 ACC-6
SELECT m.id FROM market m JOIN ledger_account a ON a.market_id = m.id AND a.kind = 'MARKET_ESCROW'
 WHERE (m.status IN ('SETTLED','REJECTED') AND a.balance <> 0)
    OR ((m.status = 'SETTLED') <> EXISTS (SELECT 1 FROM settlement s WHERE s.market_id = m.id))
UNION ALL
SELECT c.id FROM challenge c JOIN ledger_account a ON a.challenge_id = c.id AND a.kind = 'CHALLENGE_ESCROW'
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
    OR EXISTS (SELECT 1 FROM settlement_line l JOIN ledger_account a ON a.kind = 'MEMBER' AND a.user_id = l.user_id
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
SELECT p.id FROM posting p JOIN correction c ON c.id = p.correction_id
 WHERE c.community_id IS NOT NULL
   AND NOT EXISTS (SELECT 1 FROM log_entry l WHERE l.community_id = c.community_id AND l.source_id = c.id)
UNION ALL
SELECT p.id FROM posting p
 WHERE p.kind IN ('OPERATOR_TRANSFER','RESERVE_LOSS','UNCLAIMED_CLAIM')
   AND (p.actor_user_id IS NULL OR p.reason IS NULL
        OR NOT EXISTS (SELECT 1 FROM staff_grant g WHERE g.user_id = p.actor_user_id AND g.role = 'OPERATOR'));

-- Q14 ACC-14
SELECT c.id FROM challenge c
 WHERE c.f IS NOT NULL AND (
       c.a_matched <> div(c.a::numeric * c.f, c.c)
    OR c.f <> (SELECT -e.amount FROM posting p JOIN entry e ON e.posting_id = p.id JOIN ledger_account a ON a.id = e.account_id
                WHERE p.idempotency_key = 'challenge:' || c.id || ':accept' AND a.kind = 'MEMBER')
    OR (c.a > c.a_matched AND c.a - c.a_matched <>
        (SELECT e.amount FROM posting p JOIN entry e ON e.posting_id = p.id JOIN ledger_account a ON a.id = e.account_id
          WHERE p.idempotency_key = 'challenge:' || c.id || ':release' AND a.kind = 'MEMBER')));

-- Q15 ACC-15: every executed reserve transaction has its posting; every boundary entry names a transaction
SELECT encode(t.yap_tx_id, 'hex') FROM chain_tx t
 WHERE t.height <= (SELECT cursor_height FROM chain_network) - 2    -- ingestion grace: two blocks
   AND NOT EXISTS (SELECT 1 FROM posting p WHERE p.yap_tx_id = t.yap_tx_id)
   AND NOT EXISTS (SELECT 1 FROM deposit d WHERE d.yap_tx_id = t.yap_tx_id AND d.status = 'SEEN')   -- DEP-4 wait (any purpose)
UNION ALL
SELECT p.id::text FROM posting p JOIN entry e ON e.posting_id = p.id JOIN ledger_account a ON a.id = e.account_id
 WHERE a.kind IN ('CHAIN_RESERVE','NETWORK_FEES') AND p.yap_tx_id IS NULL;

-- Q16 ACC-16
SELECT d.id FROM deposit d
 WHERE (SELECT count(*) FROM posting p WHERE p.deposit_id = d.id AND p.kind = 'DEPOSIT_CREDIT') > 1
    OR (d.status = 'CREDITED' AND d.purpose = 'MEMBER'
        AND NOT EXISTS (SELECT 1 FROM posting p JOIN entry e ON e.posting_id = p.id JOIN ledger_account a ON a.id = e.account_id
                         JOIN chain_tx t ON t.yap_tx_id = d.yap_tx_id
                        WHERE p.deposit_id = d.id AND p.kind = 'DEPOSIT_CREDIT' AND a.kind = 'MEMBER'
                          AND a.user_id = d.user_id AND e.amount = t.amount))
    OR (d.status IN ('SUSPENSE','RETURNED')
        AND NOT EXISTS (SELECT 1 FROM posting p WHERE p.deposit_id = d.id AND p.kind = 'DEPOSIT_SUSPENSE'))
    OR (d.status = 'RETURNED' AND NOT EXISTS (SELECT 1 FROM posting p WHERE p.deposit_id = d.id AND p.kind = 'DEPOSIT_RETURN'))
    OR (d.status = 'SEEN' AND EXISTS (SELECT 1 FROM posting p WHERE p.deposit_id = d.id));

-- Q17 ACC-17
SELECT w.id FROM withdrawal w JOIN ledger_account a ON a.withdrawal_id = w.id AND a.kind = 'PENDING_WITHDRAWAL'
 WHERE (w.status NOT IN ('FINAL','REJECTED') AND a.balance <> w.gross + CASE WHEN w.fee_waived THEN w.fee_reserved ELSE 0 END)
    OR (w.status IN ('FINAL','REJECTED') AND a.balance <> 0)
    OR ((w.status = 'FINAL') <> EXISTS (SELECT 1 FROM posting p WHERE p.withdrawal_id = w.id AND p.kind = 'WITHDRAWAL_FINAL'))
    OR (w.status = 'FINAL' AND NOT EXISTS (
          SELECT 1 FROM posting p JOIN chain_tx t ON t.yap_tx_id = p.yap_tx_id
           WHERE p.withdrawal_id = w.id AND p.kind = 'WITHDRAWAL_FINAL' AND t.amount = w.net AND t.recipient = w.address
             AND t.fee <= w.fee_reserved))
    OR (SELECT count(*) FROM chain_obligation o WHERE o.withdrawal_id = w.id) > 1
UNION ALL
SELECT w.id FROM withdrawal w
 WHERE NOT EXISTS (SELECT 1 FROM ledger_account a WHERE a.withdrawal_id = w.id AND a.kind = 'PENDING_WITHDRAWAL');

-- Q18 ACC-18
SELECT i.id::text FROM chain_intent i JOIN chain_tx t ON t.yap_tx_id = i.final_yap_tx_id
 WHERE t.sender <> i.sender OR t.nonce <> i.nonce
    OR NOT EXISTS (SELECT 1 FROM chain_intent_attempt x WHERE x.intent_id = i.id AND x.yap_tx_id = i.final_yap_tx_id)
UNION ALL
SELECT encode(t.yap_tx_id, 'hex') FROM chain_tx t
 WHERE t.sender IN (SELECT address FROM reserve_address)
   AND (SELECT count(*) FROM chain_intent i WHERE i.final_yap_tx_id = t.yap_tx_id)
     + (SELECT count(*) FROM posting p WHERE p.yap_tx_id = t.yap_tx_id AND p.kind = 'RESERVE_LOSS') <> 1;

-- Q19 ACC-19
SELECT g.id FROM welcome_grant g
 WHERE (g.status = 'CREDITED') <> EXISTS (SELECT 1 FROM posting p WHERE p.grant_id = g.id)
    OR EXISTS (SELECT 1 FROM posting p JOIN entry e ON e.posting_id = p.id JOIN ledger_account a ON a.id = e.account_id
                WHERE p.grant_id = g.id AND a.kind = 'MEMBER' AND (a.user_id <> g.user_id OR e.amount <> g.amount));

-- Q20 ACC-20, ledger side: the mirror as of cut height :h, and the liabilities that must equal it
SELECT -coalesce(sum(e.amount), 0) AS mirror_at_h
  FROM entry e JOIN ledger_account a ON a.id = e.account_id
  JOIN posting p ON p.id = e.posting_id JOIN chain_tx t ON t.yap_tx_id = p.yap_tx_id
 WHERE a.kind IN ('CHAIN_RESERVE','NETWORK_FEES') AND t.height <= :h;

-- Q21 ACC-21, ledger side: expected nonce of each reserve address at cut height :h
SELECT r.address, r.nonce_baseline + (SELECT count(*) FROM chain_tx t WHERE t.sender = r.address AND t.height <= :h) AS expected_nonce
  FROM reserve_address r;

-- Q23 ACC-23: no release from an ambiguous obligation; no attempt after a cancellation; no nonce hole
SELECT o.id::text FROM chain_obligation o
 WHERE o.cancel_state = 'CANCELLED' AND obligation_exec_state_of(o.id) NOT IN ('NEVER_SIGNED','PROVEN_NOT_EXECUTED')
UNION ALL
SELECT p.id::text FROM posting p JOIN chain_obligation o ON o.withdrawal_id = p.withdrawal_id
 WHERE p.kind = 'WITHDRAWAL_REJECT' AND o.cancel_state <> 'CANCELLED'
UNION ALL
SELECT p.id::text FROM posting p JOIN chain_obligation o ON o.deposit_id = p.deposit_id
 WHERE p.kind = 'DEPOSIT_CREDIT' AND p.yap_tx_id IS NULL AND o.cancel_state <> 'CANCELLED'
UNION ALL
SELECT x.id::text FROM chain_intent_attempt x JOIN chain_intent i ON i.id = x.intent_id
  JOIN chain_obligation o ON o.id = i.obligation_id
 WHERE o.cancel_requested_at IS NOT NULL AND x.signed_at > o.cancel_requested_at
UNION ALL
SELECT i.id::text FROM chain_intent i WHERE NOT EXISTS (SELECT 1 FROM chain_intent_attempt x WHERE x.intent_id = i.id);

-- Q24 ACC-24: an internal reserve transfer is posted only as its fee, operator_fees -> network_fees
SELECT encode(t.yap_tx_id, 'hex') FROM chain_tx t JOIN posting p ON p.yap_tx_id = t.yap_tx_id
 WHERE t.sender IN (SELECT address FROM reserve_address) AND t.recipient IN (SELECT address FROM reserve_address)
   AND (p.kind <> 'RESERVE_TRANSFER_FEE'
        OR EXISTS (SELECT 1 FROM entry e JOIN ledger_account a ON a.id = e.account_id
                    WHERE e.posting_id = p.id AND a.kind NOT IN ('OPERATOR_FEES','NETWORK_FEES'))
        OR (SELECT sum(e.amount) FROM entry e JOIN ledger_account a ON a.id = e.account_id
             WHERE e.posting_id = p.id AND a.kind = 'NETWORK_FEES') <> t.fee);

-- Q25 ACC-25: grant caps and no overdraft
SELECT 'day ' || (g.credited_at AT TIME ZONE 'UTC')::date FROM welcome_grant g JOIN grant_policy pol ON pol.version = g.policy_version
 WHERE g.status = 'CREDITED' GROUP BY (g.credited_at AT TIME ZONE 'UTC')::date HAVING count(*) > max(pol.daily_cap)
UNION ALL
SELECT 'inviter ' || g.inviter_user_id FROM welcome_grant g JOIN grant_policy pol ON pol.version = g.policy_version
 WHERE g.status = 'CREDITED' GROUP BY g.inviter_user_id HAVING count(*) > max(pol.per_inviter_cap)
UNION ALL
SELECT 'budget' FROM ledger_account WHERE kind = 'GRANT_BUDGET' AND balance < 0;

-- Q26 ACC-26: fee waivers only for closing accounts, the surcharge at most once per deletion request
SELECT p.id::text FROM posting p JOIN withdrawal w ON w.id = p.withdrawal_id
 WHERE p.kind = 'FEE_WAIVER'
   AND (NOT w.fee_waived OR NOT EXISTS (SELECT 1 FROM deletion_request r WHERE r.user_id = w.user_id AND r.requested_at <= w.requested_at))
UNION ALL
SELECT w.user_id::text FROM withdrawal w JOIN deletion_request r ON r.user_id = w.user_id
 WHERE w.fee_waived AND w.status <> 'REJECTED' AND w.requested_at >= r.requested_at
   AND w.fee_reserved > (SELECT min_fee FROM chain_network)
 GROUP BY w.user_id HAVING count(*) > 1;

-- Q22 ACC-22
SELECT p.id, p.kind FROM posting p JOIN entry e ON e.posting_id = p.id JOIN ledger_account a ON a.id = e.account_id
 WHERE a.kind = 'MEMBER' AND e.amount < 0
   AND (p.kind NOT IN ('STAKE','CHALLENGE_LOCK','CHALLENGE_ACCEPT','WITHDRAWAL_REQUEST','UNCLAIMED_SWEEP')
        OR a.user_id <> p.user_id
        OR (p.kind = 'UNCLAIMED_SWEEP'
            AND NOT EXISTS (SELECT 1 FROM app_user u WHERE u.id = p.user_id AND u.status IN ('DELETION_PENDING','DELETED'))));
```

**ACC-10 (application step).** For every settlement committed since the previous successful run (and for all
settlements in the weekly restore drill), the job reloads the predictions, outcome and event time, runs the same
`settle()` and compares kind, reason, totals, residual and every line; it also recomputes the output commitment.
Q12 accepts no exception: the schema has no `numeric` column (the `numeric` cast in a `CHECK` is an expression).

**On failure** (any query returns a row, ACC-10 differs, or the job itself errors):

1. Insert `invariant_check_run(kind = 'INVARIANT', ok = false, failures = [{id, sample rows ≤ 20}])` and set
   `system_flag('settlement_frozen')` **and** `system_flag('withdrawals_frozen')` active, in one transaction.
2. While `settlement_frozen` is active no settlement transaction commits (`SETTLEMENT_FROZEN` / the worker skips the
   item); while `withdrawals_frozen` is active the gateway signs no withdrawal or return attempt (requests are still
   accepted and queue). Predictions, proposals, disputes and closes continue
   ([deployment and operations](deployment-and-operations.md)).
3. Audit event, alert `InvariantCheckFailed` (critical), UI banner.
4. The flags are lifted only manually (`yapbet-admin … unfreeze`) after a passing run; never automatically; the
   gateway's database role can raise but not lift them.

Not guaranteed: the flags are read without a lock in request paths, so a settlement that read the flag just before
it was set can still commit; the next run covers it. The checks prove the ledger is consistent with itself and with
the recorded chain observations, not that an outcome was decided correctly.

### 7.1 Invariant checks by deployment mode (Standalone alpha, D120, D121)

The table above is the YAPCHAIN_BACKED set and is run unchanged (plus **BK-1**: no `ISSUANCE` account and no `ISSUANCE_FUNDING`
posting exists). A STANDALONE deployment runs the same queries **except** ACC-2, 15, 16, 17, 18, 23, 24 and 26 (chain checks,
subsumed by SA-1), with ACC-4 admitting the `ISSUANCE` contra balance (`<= 0`), plus SA-1..SA-4 of the
[Standalone contract](standalone-contract.md#3-invariants). A failing SA check raises all three freezes (cause `INVARIANT`);
the freeze lift needs the `INVARIANT` conditions only, because no `RESERVE` run exists.

## 8. Corrections

A correction compensates a member for a proven bug or fraud **after** settlement (REQ-R8). Rules:

| Rule | Statement |
|---|---|
| Credit only, from operator equity | a `CORRECTION` posting debits `operator_equity` and credits exactly one member account (enforced by `posting_check()`); it can never exceed `operator_equity` (balance `CHECK`) and never creates YAP |
| Never debits members | no posting kind lets an operator debit a member (§4.2, ACC-22); a correction cannot reverse a payout. Accepted consequence: an over-payment caused by a bug stays with the member and is a loss of operator equity — the operator may ask for it back, but YapBet cannot take it |
| Never re-settles | the settlement row, lines and posting stay; no second settlement can be inserted (`UNIQUE`); scores are not changed |
| Logged reason | `correction.reason` (≥ 20 characters), `incident_ref`, `created_by_user_id` (staff `OPERATOR`), optional `approved_by_user_id` ≠ creator; a community-log entry when it concerns an item ([canonical formats](canonical-formats.md)); an audit event (SEC-ST5) |
| Bounded by intent | the amount is the difference between what the member received and what a correct settlement would have paid, computed by re-running `settle()` with the correct inputs |
| Freeze first | corrections are made while settlement is frozen and are checked by the next `invariant_check` (ACC-13, ACC-22) |

If `operator_equity` cannot cover a required correction, the owner first funds it on chain (`OPERATOR_FUNDING`).

## 9. Reserve identity, coverage and reconciliation

### 9.1 Assets and liabilities

| Side | Content |
|---|---|
| Asset | YAP on chain at the addresses of R (hot + cold + anchor) — the only asset |
| Liabilities to members | Σ `member` + Σ escrow (`market`, `challenge`) + Σ `pending_withdrawal` |
| Liability to unknown senders | `suspense_deposit` |
| Held for deleted accounts | `operator_equity:unclaimed` (claimable per D26′, §10) |
| Operator funds | `operator_equity` + `operator_equity:grant_budget` + `operator_fees` |

Operator funds are YapBet's own YAP inside the reserve. **Reserve coverage** = on-chain(R) ÷ (liabilities to
members + suspense + unclaimed). Because every account other than `chain_reserve` is ≥ 0, coverage ≥ 1 holds whenever
the identity holds; the operator-funds total is the coverage margin.

### 9.2 The identity and the signs of the mirror accounts (derivation)

Convention (§4.2): credit = positive entry, debit = negative entry; every posting sums to 0, so Σ of all account
balances is 0 at every instant (ACC-1). Notation for the reserve set R since YapBet took control of its addresses
(each registered with on-chain balance 0, or with its funding transaction above the watcher's starting cursor so that
it is ingested — an opening balance never ingested would be a permanent `SURPLUS`):

| Symbol | Meaning (all ≥ 0, executed transactions only) |
|---|---|
| `I` | Σ amounts of inbound transfers from outside R into R |
| `O` | Σ amounts of outbound transfers from R to outside R |
| `F` | Σ everything R paid to the network: fees signed by R senders (incl. account-creation surcharges, which the protocol burns) + explicit `Burn` amounts |

Chain side: transfers inside R move nothing out of R, so `onchain(R) = I − O − F` (a sender is debited exactly
`amount + fee`; the recipient credited `amount`, inside or outside R).

Ledger side: arrival postings debit `chain_reserve` by the amount (`−I` in total); outbound postings credit it by the
amount sent outside R (`+O`) and credit `network_fees` by the fee and burned amount (`+F`); internal transfers post
only their fee (`+F` part, `RESERVE_TRANSFER_FEE`); `RESERVE_LOSS` does the same for a foreign transaction. Hence

```
chain_reserve = −I + O          network_fees = F
−(chain_reserve + network_fees) = I − O − F = onchain(R)                            (ACC-20, reserve identity)
Σ liabilities + operator funds  = −(chain_reserve + network_fees)                    (ACC-1, double entry)
```

Sign conventions verified: `network_fees = F ≥ 0` and only grows (it is only ever credited); `chain_reserve = −(I − O)`
and `I − O = onchain(R) + F ≥ 0` because R can never pay out more than it received, so `chain_reserve ≤ 0` — exactly
the DDL `CHECK`s (ACC-4). `network_fees` is not an expense account: it is the credit-balance half of the asset mirror
(cumulative YAP that left R to the network); the expense itself is borne by the account the posting debits (the
member's `pending_withdrawal` for member-paid fees, `operator_fees` for operator-paid ones). No sign was wrong; the
only addition is the opening-balance precondition above. The vectors assert `chain_reserve ≤ 0`, `network_fees ≥ 0`,
ACC-1 and the identity after every step.

At a reconciliation cut `H` (a block height on YapBet's own full node, §9.4):

```
Σ_{a ∈ R} onchain_balance(a, H)
  = −(chain_reserve + network_fees) as of H                                      (the asset mirror)
  = Σ member + Σ market + Σ challenge + Σ pending_withdrawal + suspense_deposit
    + operator_fees + operator_equity + operator_equity:grant_budget + operator_equity:unclaimed   (as of H)
```

"As of H" means: every posting that names a chain transaction with `height ≤ H` is included, none with a greater
height. Internal postings (stakes, settlements, grants, fee waivers, corrections, withdrawal requests and releases,
sweeps) never change the totals of either side, so they need no cut.

**Internal reserve transfers never create or destroy member liabilities** (ACC-24): a transfer whose sender and
recipient are both in R has exactly one posting, `RESERVE_TRANSFER_FEE` `operator_fees → network_fees` for its
fee; no member, escrow, pending or suspense account can appear in it (shape check), and the identity changes only by
the fee on both sides.

### 9.3 In-flight obligations: when the ledger moves

| Flow | Ledger moves at | Between those points |
|---|---|---|
| Withdrawal | `REQUESTED`: `member → pending_withdrawal` (gross; + `FEE_WAIVER` reserve for a closing account). Intent `FINAL` (executed with code 0 at height `h`, ingested): `pending → chain_reserve + network_fees (+ member or operator_fees)` | the gross is in `pending_withdrawal` and still on chain for every cut `H < h`; intents in any other state never move the ledger |
| Withdrawal cancelled | `REJECTED` (obligation absent or `CANCELLED`): `pending → member` (+ reserve back to `operator_fees`) | `CANCEL_PENDING_PROOF`: nothing moves; the gross stays in `pending_withdrawal` until the proof or the execution |
| Deposit return | intent `FINAL`: `suspense → chain_reserve + network_fees` | the amount stays in `suspense_deposit`; an open (not `CANCELLED`) return blocks attribution |
| Anchor, reserve transfer | intent `FINAL`: `operator_fees → network_fees` | the float stays in `operator_fees`; a cancelled transfer posts nothing |
| `HALTED` (foreign transaction on our nonce) | never by the intent; the foreign transaction is a `RESERVE_LOSS` candidate (§9.5) | the obligation stays unfulfilled; the pending/suspense/float amount stays owed |
| Deposit | arrival posting when ingested (the block is final, code 0, DEP-4 done) | "on its way" is display only |

### 9.4 Reconciliation procedure (`reserve_reconcile`)

Runs in the gateway every 10 min (scheduled runs) and after each chain-facing step (event runs). YapChain answers
account state **only at the latest height** and reports that height with every answer ([pinned interface](yapchain-pinned-interface.md)
F14), so a cut is always "now" and consistency comes from equal heights, never from historical queries.

1. **Network identity.** `status` of the own node: `chain_id` and genesis hash equal `chain_network`; else stop and
   alert (no run row).
2. **Consistent cut.** Read `/chain` (height `H0`); read `account` (balance, nonce, exists) of **every** address of R
   (hot, cold, anchor, and retired ones), each answer carrying its height `h_a`; read `/chain` again (`H1`). Accept iff
   `H0 = H1 = h_a` for all `a`; this `H` is the cut. Otherwise retry immediately, up to **N = 5** attempts, then record
   `INCONCLUSIVE` (cause `NO_CONSISTENT_CUT`).
3. **Ingest up to H.** Wait (≤ 2 min) until the watcher cursor `C ≥ H` and `chain_ingest` has written the posting of
   every `chain_tx` with `height ≤ H`. Then take one `REPEATABLE READ` snapshot of the ledger.
4. **Explain the on-chain total.** With `B = Σ_a balance(a, H)`, `M = Q20(H)` (mirror as of H) and, per address,
   `N_a = nonce(a, H)` and `E_a = Q21(a, min(H, C))` (baseline + executed transactions recorded):
   - *observed, not yet posted* (`chain_tx` with `height ≤ min(H, C)` and no posting, incl. DEP-4 deposits waiting for
     the second node): each has an **exact** effect `e` (inbound `+amount`; outbound to outside R `−(amount + fee)`;
     internal `−fee`); `U = Σ e`. A recorded outbound transaction from R that is the final transaction of no intent is
     **foreign** (ACC-18): it is not included in `U`;
   - *unobserved* (only if `C < H`): `k_a = N_a − E_a` transactions of `a` executed in `(C, H]`. For each such nonce
     `n` with an own intent, one of its attempts executed: effect between `min_i(−(amount + fee_i))` and
     `max_i(…)` over its attempts (internal transfers: `−fee_i`). A nonce with **no** own intent is an unexplained
     outbound transaction. Inbound transfers in `(C, H]` are unknown but can only add;
   - *pending attempts* whose nonce is not consumed at `H` (`N_a ≤ n`) did not execute by `H`: effect 0. Without the
     nonce each would contribute `[−(amount + max fee), 0]`; the nonce read at the cut decides which end applies, so
     both outcomes are accounted for and neither can hide a shortfall;
   - `explained_low = M + U + Σ min effects`, `explained_high = M + U + Σ max effects` if `C ≥ H`, unbounded otherwise.
5. **Classify** (first match):

   | Result | Condition | Action |
   |---|---|---|
   | `INCONCLUSIVE` | no consistent cut (step 2) | none at once; counts toward escalation |
   | `SHORTFALL` | a foreign recorded outbound transaction, or an unexplained nonce advance, or `B < explained_low` | gateway `HALTED` for that sender if foreign; raise `withdrawals_frozen`, `settlement_frozen`, `exposure_frozen` (cause `RESERVE_SHORTFALL`) in the run's transaction; alert `ReserveShortfall` (critical) |
   | `SURPLUS` | `explained_high` bounded and `B > explained_high` (YAP in R the ledger cannot explain: an unrecorded inflow, a watcher defect, an opening balance) | alert `ReserveSurplus`; re-scan; the explained inflow is ingested (usually suspense). No freeze by itself; not a `PASS` |
   | `INCONCLUSIVE` | `explained_low ≤ B ≤ explained_high` but something is unposted or unobserved (`U ≠ 0` set non-empty, `C < H`) | none at once; counts toward escalation |
   | `PASS` | everything up to `H` posted, `C ≥ H`, no foreign transaction, `B = M`, and `N_a = E_a` for every address | resets escalation; may lift a `RECONCILE_STALLED` freeze |

6. **Record** `invariant_check_run(kind = 'RESERVE', result, cut_height, chain_balance = B, mirror_balance = M,
   explained_low, explained_high, failures)`; `ok` = true / NULL / false for `PASS` / `INCONCLUSIVE` / other.
   **Escalation:** after **K = 6** consecutive scheduled runs without a `PASS`, or **T = 60 min** since the last `PASS`
   (whichever first), the gateway raises the same three freezes as a shortfall with cause `RECONCILE_STALLED` and
   alerts `ReconcileStalled` (critical); `SURPLUS` runs count as runs without a `PASS`. That freeze is lifted by the
   gateway only in the transaction that records a later `PASS` (DDL `system_flag_guard`); a `RESERVE_SHORTFALL` or
   `INVARIANT` freeze is lifted only by an operator after a `PASS`. Event runs can `PASS` (and reset) but do not
   advance K.

Every executed reserve transaction maps to exactly one obligation (outbound) or one deposit (inbound) — by `yap_tx_id`
and `(sender, nonce)`, never by memo alone; memos carry an obligation reference so an external auditor can match
them from the chain (M0.3 §6.3 rule 5). Observed foreign **incoming** transfers (any sender outside R, unknown memo)
are ordinary inbound transfers: they become suspense deposits (§4.4) and never a mismatch. Observed foreign
**outgoing** transactions are `SHORTFALL` and halt the sender until the owner decides (§9.5). Vectors: `LED-06`…`LED-09`,
`LED-17` (unposted → `INCONCLUSIVE`), `LED-25` (bounds above the cursor, `SURPLUS`, an unexplained nonce → `SHORTFALL`),
`LED-16` (foreign → `SHORTFALL`, then `PASS` after `RESERVE_LOSS`).

### 9.5 Mismatch, freezes and insolvency

| Situation | Detection | Handling |
|---|---|---|
| On-chain below what the ledger explains (a deficit) | `SHORTFALL` | freeze (table below); alert; incident. **No automatic posting, no haircut.** Causes: an unmapped transaction from R (key misuse, out-of-band signing — the gateway also `HALT`s that sender), or a bug |
| On-chain above the explained range | `SURPLUS` | alert, re-scan, ingest the explained inflow; escalates like `INCONCLUSIVE` if no `PASS` follows within the limits |
| No conclusive comparison for too long | K = 6 scheduled runs or 60 min without `PASS` | the same freeze as a shortfall (cause `RECONCILE_STALLED`) until a `PASS` |
| A foreign transaction from R | ACC-18 fails; gateway `HALTED`; `SHORTFALL` | owner decision. If operator funds cover it, the owner records it as `RESERVE_LOSS` (debit an operator account, credit `chain_reserve`/`network_fees` by exactly the foreign transaction's amounts) after rotating keys — the identity holds again and **members are untouched** (vectors `LED-16`, `LED-25`) |
| Operator funds cannot cover a deficit (insolvency) | coverage < 1 after the loss | stays frozen; members are informed by an operator notice in every community log and on the reserve report. The owner decides (top up from outside via `OPERATOR_FUNDING`; or a documented pro-rata procedure — not specified for the MVP and never applied silently). The ledger has no posting kind that reduces member balances for this |

**What a genuine mismatch freezes** (`SHORTFALL` or escalated `INCONCLUSIVE`/`SURPLUS`; flags `withdrawals_frozen`,
`settlement_frozen`, `exposure_frozen`). Rule: nothing that increases exposure, moves YAP out of R, or reallocates
claims continues while solvency is unresolved; whatever adds backing or returns a member's own unmatched YAP inside
the ledger continues.

| Operation | While frozen | Why |
|---|---|---|
| Chain watcher, `chain_ingest` of deposits and funding (`DEPOSIT_CREDIT`, `DEPOSIT_SUSPENSE`, `GRANT_BUDGET_FUNDING`, `OPERATOR_FUNDING`) | **continues** | only adds backed YAP; also needed to reach a `PASS` |
| Finalisation postings of already-executed transactions (`WITHDRAWAL_FINAL`, `DEPOSIT_RETURN`, fees) | **continues** | they record what already happened on chain; refusing them would make the cut worse |
| Cancellation releases (`WITHDRAWAL_REJECT` with `NEVER_SIGNED`/`PROVEN_NOT_EXECUTED`) | **continues** | returns the member's own pending YAP inside the ledger; no chain effect |
| Withdrawal requests (`WITHDRAWAL_REQUEST`) | **refused** with `WITHDRAWALS_PAUSED` (API-D17); requests already made stay pending and are not signed | avoids locking many members' funds in pending during an open-ended freeze |
| Withdrawal approval, nonce allocation, signing, re-signing, broadcasting of withdrawals and deposit returns | **frozen** (`withdrawals_frozen`, also enforced by `obligation_signing_guard`) | moves YAP out of a reserve that may be short |
| Anchors, `TOP_UP_HOT`, `TOP_UP_ANCHOR` | frozen (anchors queue; a later anchor covers all heads) | spends operator funds, the coverage margin |
| `SWEEP_TO_COLD`, `KEY_MIGRATION` | **allowed** | protective: moves YAP away from a possibly compromised hot key |
| New stakes (P1), challenge locks (H1) and acceptances (H2) | **frozen** (`exposure_frozen`; commit-time backstop in `posting_check`) | new economic exposure on balances that may not be backed |
| Welcome grants (`GRANT`), `UNCLAIMED_CLAIM` | frozen | converts operator funds (the coverage margin) into member claims |
| Settlement and event-void refunds of markets and challenges (`SETTLEMENT`, `REFUND`) | **frozen** (`settlement_frozen`; time transitions still run, the settling step waits) | settlement does not change total liabilities, but it reallocates claims between members: any owner remedy (top-up or a documented pro-rata procedure) must apply to the set of claims as they stood at detection, and paying winners from possibly missing YAP would prefer some members over others. Settlement is delayed, never changed: the outcome and inputs are fixed facts and settle unchanged after the lift |
| Challenge releases of unmatched stakes (decline, withdraw, expiry: `CHALLENGE_RELEASE`) | continue | returns a member's own stake that never faced an opponent; no exposure |
| Zero-stake forecasts, proposals, disputes, votes, closes, comments | continue | no YAP |
| `RESERVE_LOSS`, `OPERATOR_FUNDING`, `OPERATOR_TRANSFER`, `CORRECTION` (owner) | owner decisions | the remedy itself |
| Account deletion: `FEE_WAIVER`, `UNCLAIMED_SWEEP` | frozen with withdrawals / grants respectively | operator-paid fee leaves R; `FORFEIT` waits |

### 9.6 Restore from backup

A restored database is behind the chain, and the gateway's journal may hold attempts newer than the database.
Before the gateway allocates or signs anything after a restore ([operations](deployment-and-operations.md), REQ-N10):

1. Keep the gateway's signing stopped and the freezes raised; the watcher re-scans from the restored cursor. Inbound
   transfers after the backup point are re-ingested (`UNIQUE (yap_tx_id)` makes this idempotent).
2. **Journal before allocation.** Every journal entry (written and fsynced before any broadcast, outside the
   database; it carries the obligation terms, the withdrawal/return/anchor reference with amounts, the intent's
   sender and nonce, the attempt number, both identifiers and the signed bytes) without a database row is
   re-imported by the restore tooling as obligation + intent + attempt with `SET yapbet.journal_reimport = 'on'`
   (owner only), the intent `UNKNOWN` — **potentially executable** — or `FINAL` if the watcher already recorded its
   execution; the withdrawal/return record and the member's request posting are re-created from the journal (a
   re-created request that the restored balance cannot cover stops the restore for an owner decision; the bytes are
   still imported). `next_nonce` is raised past every imported nonce. A re-imported obligation is never released
   without the non-execution proof, exactly like any other.
3. Outbound transactions after the backup point that match no journal entry stay foreign (§9.5).
4. `reserve_reconcile` must `PASS` before the freezes are lifted.

Members' actions after the backup point (stakes, requests) that were lost are not replayed; members see the
restored state and an operator notice.

### 9.7 Why a public reserve balance or a Merkle root is not a solvency proof

The reserve addresses and their history are public on YapChain, and the daily signed reserve report commits to every
member's holding with a Merkle root (members receive an inclusion proof for their own line). This shows **consistency
claims by the operator**, not solvency: (1) the operator can omit liabilities from the tree — each member can check
only their own line, nobody can check completeness; (2) the same on-chain YAP can be claimed as reserve by several
services or reports; (3) pending obligations (withdrawals not yet signed) and suspense can be understated;
(4) answers from YapBet's own node are trusted, not proven (no light client). YapBet states this next to every
report (REQ-W8).

### 9.8 Posting examples

Complete postings (debit = −, credit = +, yip), their on-chain effect and the change of the three sides of the identity
(on chain, mirror `−(chain_reserve + network_fees)`, liabilities + operator funds). Before and after every example the
identity holds (on chain = mirror = liabilities + operator funds) unless stated; each row is replayed with full
before/after snapshots in the vector named.

| # | Example | Posting(s) and entries | On-chain effect | Δ on chain = Δ mirror = Δ liab.+op | Δ member liabilities | Vector |
|---|---|---|---|---|---|---|
| P1 | Ordinary deposit 25 YAP with a valid code | `DEPOSIT_CREDIT`: `chain_reserve` −25 000 000, `member:alice` +25 000 000 | hot +25 000 000 (the sender pays its fee outside R) | +25 000 000 | +25 000 000 | `LED-01` |
| P2 | Grant-budget funding 10 000 YAP | `GRANT_BUDGET_FUNDING`: `chain_reserve` −10 000 000 000, `grant_budget` +10 000 000 000 | hot +10 000 000 000 (faucet transfer, grant memo) | +10 000 000 000 | 0 | `LED-26`, `LED-04` |
| P3 | Welcome grant | `GRANT`: `grant_budget` −100 000 000, `member:u01` +100 000 000 | none | 0 | +100 000 000 (operator funds −100 000 000) | `LED-26`, `LED-04` |
| P4 | Stake 10 000 | `STAKE`: `member:m1` −10 000, `market:mk` +10 000 | none | 0 | 0 (available → escrow) | `LED-05` |
| P5 | Challenge lock `a` = 1 000 000 | `CHALLENGE_LOCK`: `member:p` −1 000 000, `challenge:ch` +1 000 000 | none | 0 | 0 | `LED-18` |
| P6 | Accept `F` = 250 000 with partial release (`c` = 600 000, `A` = ⌊a·F/c⌋ = 416 666) | `CHALLENGE_ACCEPT`: `member:o` −250 000, `challenge:ch` +250 000; `CHALLENGE_RELEASE`: `challenge:ch` −583 334, `member:p` +583 334 | none | 0 | 0 | `LED-18` |
| P7 | Challenge settle, proposer wins | `SETTLEMENT`: `challenge:ch` −666 666, `member:p` +666 666 | none | 0 | 0 | `LED-18` |
| P8 | Pool settlement `WINNER`, 1-yip residual | `SETTLEMENT`: `market:mk` −30 001, `member:m1` +15 001, `member:m2` +15 000 | none | 0 | 0 | `LED-05` |
| P9 | Refund (event void `INVALID`) | `REFUND`: `market:mk` −50 000, `member:m1` +30 000, `member:m2` +20 000 | none | 0 | 0 | `LED-19` |
| P10 | Withdrawal request 10 YAP | `WITHDRAWAL_REQUEST`: `member:alice` −10 000 000, `pending_withdrawal:w1` +10 000 000 | none | 0 | 0 (available → pending) | `LED-06` |
| P11 | Successful withdrawal to an existing address (fee 1 000) | `WITHDRAWAL_FINAL`: `pending_withdrawal:w1` −10 000 000, `chain_reserve` +9 999 000, `network_fees` +1 000 | hot −10 000 000: recipient +9 999 000; the fee leaves R (burned part + treasury credit) | −10 000 000 | −10 000 000 | `LED-06` |
| P12 | Successful withdrawal to a never-funded address (gross 5 YAP, fee 1 001 000 signed) | `WITHDRAWAL_FINAL`: `pending_withdrawal:w2` −5 000 000, `chain_reserve` +3 999 000, `network_fees` +1 001 000 | hot −5 000 000: recipient account created with 3 999 000; the 1 000 000 surcharge is the protocol's `creation_part`, **burned** (`total_supply` −1 000 000); 1 000 ordinary fee | −5 000 000 | −5 000 000 | `LED-07` |
| P12a | Same, address created before signing (fee 1 000 signed) | `WITHDRAWAL_FINAL`: `pending_withdrawal:w3` −5 000 000, `chain_reserve` +3 999 000, `network_fees` +1 000, `member:alice` +1 000 000 | hot −4 000 000 | −4 000 000 | −4 000 000 | `LED-08` |
| P13 | Rejected withdrawal (no obligation, or obligation `CANCELLED` and `NEVER_SIGNED`/`PROVEN_NOT_EXECUTED`) | `WITHDRAWAL_REJECT`: `pending_withdrawal:w20` −10 000 000, `member:alice` +10 000 000 | none (nothing was or can be executed) | 0 | 0 | `LED-10`, `LED-20`, `LED-21` |
| P14 | Anchor `Burn{1 yip}` + fee | `ANCHOR_FEE`: `operator_fees` −1 001, `network_fees` +1 001 | anchor −1 001 (1 yip burned + 1 000 fee) | −1 001 | 0 | `LED-13` |
| P15 | Hot → cold 400 YAP (creates cold) | `RESERVE_TRANSFER_FEE`: `operator_fees` −1 001 000, `network_fees` +1 001 000 | hot −401 001 000, cold +400 000 000 | −1 001 000 | 0 | `LED-23` |
| P16 | Cold → hot 100 YAP (offline-signed) | `RESERVE_TRANSFER_FEE`: `operator_fees` −1 000, `network_fees` +1 000 | cold −100 001 000, hot +100 000 000 | −1 000 | 0 | `LED-23` |
| P17 | Hot → anchor 1 YAP (creates anchor) | `RESERVE_TRANSFER_FEE`: `operator_fees` −1 001 000, `network_fees` +1 001 000 | hot −2 001 000, anchor +1 000 000 | −1 001 000 | 0 | `LED-13` |
| P18 | Reserve loss (foreign 2 YAP + fee 1 000 from hot; owner decision) | `RESERVE_LOSS`: `operator_equity` −2 001 000, `chain_reserve` +2 000 000, `network_fees` +1 000 | already happened: hot −2 001 000 (identity broken → `SHORTFALL`) | mirror and liab.+op −2 001 000: identity restored → `PASS` | 0 (operator equity absorbs) | `LED-16`, `LED-25` |
| P19 | Operator-funded correction | `OPERATOR_FUNDING`: `chain_reserve` −10 000 000, `operator_equity` +10 000 000; `CORRECTION`: `operator_equity` −250 000, `member:bob` +250 000 | hot +10 000 000 | +10 000 000, then 0 | +250 000 | `LED-12` |
| P20 | Suspense deposit 5 YAP | `DEPOSIT_SUSPENSE`: `chain_reserve` −5 000 000, `suspense_deposit` +5 000 000 | hot +5 000 000 | +5 000 000 | 0 (suspense +5 000 000) | `LED-03`, `LED-24` |
| P21 | Its return to the sender | `DEPOSIT_RETURN`: `suspense_deposit` −5 000 000, `chain_reserve` +4 999 000, `network_fees` +1 000 | hot −5 000 000 | −5 000 000 | 0 (suspense −5 000 000) | `LED-03` |
| P22 | Fee-free final withdrawal of a closing account (4 YAP, never-funded address) | `WITHDRAWAL_REQUEST`: `member:dave` −4 000 000, `pending_withdrawal:w17` +4 000 000; `FEE_WAIVER`: `operator_fees` −1 001 000, `pending_withdrawal:w17` +1 001 000; at `FINAL` `WITHDRAWAL_FINAL`: `pending_withdrawal:w17` −5 001 000, `chain_reserve` +4 000 000, `network_fees` +1 001 000 | hot −5 001 000 (recipient +4 000 000; surcharge burned) | 0, 0, then −5 001 000 | −4 000 000 | `LED-17` |
| P23 | Opt-in `FORFEIT` of a remainder | `UNCLAIMED_SWEEP`: `member:dave` −300 000, `operator_equity:unclaimed` +300 000 | none | 0 | 0 in the reserve report (`members` includes unclaimed) | `LED-17` |

Internal reserve transfers (P15–P17) change only `operator_fees` and `network_fees`; the vectors assert that member
liabilities (members + escrows + pending) are identical before and after (ACC-24).

## 10. Account deletion and unclaimed balances

Account deletion is a closing workflow ([privacy PRV-DL1, PRV-DL2, PRV-DL10](privacy-requirements.md), SEC-W14);
the ledger side (vector `LED-17`):

| Rule | Statement |
|---|---|
| No precondition, no default sweep | `requestAccountDeletion` is never refused because YAP is held. Nothing moves to operator equity by default |
| Closing (`deletion_request.phase = CLOSING`) | new participation stops (no stakes, challenges, grants, deposit instructions); accepted positions and challenges settle normally into the member account; withdrawals in progress complete; deposits that still arrive with the member's code are credited (DEP-6) |
| Fee-free final withdrawal (WD-6) | a withdrawal of the whole available balance while closing has `fee_waived`, `net = gross`; `FEE_WAIVER` `operator_fees → pending_withdrawal:{id}` reserves `min_fee` (+ `account_creation_fee` at most once per closing) in the request transaction; `WITHDRAWAL_FINAL` posts the executed fee to `network_fees` and the unused reserve back to `operator_fees`; a rejection returns the reserve to `operator_fees`. The database refuses a waiver unless the request is `CLOSING` and the member balance is 0 at commit |
| Grace period (`PENDING`, 7 days) | starts when nothing is locked or pending and the balance is 0 or only the chosen remainder is left; a credit during grace with `WITHDRAW` returns the request to `CLOSING` |
| Remainder `WITHDRAW` (default) | nothing remains; nothing is swept |
| Remainder `KEEP_CLAIMABLE` | the amount stays **unchanged in the tombstone's member account** (still a member liability in reports); `unclaimed_claim_record` keeps the HMAC of a one-time claim code and of the former email address (PRV-DB2); a claim is paid by a withdrawal obligation or credited to a new account (`UNCLAIMED_CLAIM` is not needed: the balance never left the member account) |
| Remainder `FORFEIT` (explicit opt-in, acknowledged) | at grace start: `UNCLAIMED_SWEEP` `member → operator_equity:unclaimed`, key `unclaimed:{user_id}:forfeit`; the database refuses the sweep without an acknowledged `FORFEIT` in the grace period. Positions settle before the grace period, so there are no later sweeps |
| After execution | a deposit with the old code goes to suspense (returnable); the database refuses a credit to a deleted account |
| Held, not spent | `operator_equity:unclaimed` is never spent while legal question L17 is open: `OPERATOR_TRANSFER` cannot touch it. A claim granted under D26′/D9 (owner decision) is `UNCLAIMED_CLAIM` → a member account, with staff actor and reason |
| Reporting | the reserve report merges `operator_equity:unclaimed` into `members` (privacy PRV-Y13a); coverage counts it as a liability (§9.1) |

## 11. Operational cases

### 11.1 Duplicate requests and observations

| Case | Result |
|---|---|
| Same `Idempotency-Key`, same fingerprint, effect committed | stored response returned; no second posting |
| Same key, different fingerprint | `IDEMPOTENCY_KEY_REUSED`; nothing applied |
| Different keys, same intent (double click without key reuse) | two predictions or two withdrawal requests; both legitimate if limits and balance allow — the client must reuse its key |
| The same transaction observed twice (two watchers, restart) | one `chain_tx` row (primary key), one deposit (`UNIQUE (yap_tx_id)`), one posting (`deposit:{yap_tx_id}`, `UNIQUE (yap_tx_id)`) |
| Internal duplicate (worker re-runs a transition) | state guard after the lock makes it a no-op; keys and unique indexes make a second effect impossible even if a guard were wrong |

### 11.2 Concurrent settlement, withdrawal and retries

Settlement is one transaction holding the market (or challenge) row lock (state machines §7); a second worker sees
`SETTLED`; a second insert of `settle:{market_id}` fails with `23505`. A withdrawal request and a stake compete for
the member account lock (`ledger_lock_accounts`, ascending id): the second sees the reduced balance. Retries
recompute from committed facts.

### 11.3 Crash recovery

| Crash point | State after restart | Recovery |
|---|---|---|
| before a ledger transaction commits | nothing of it exists | the worker or client retries; applied once |
| gateway: inside G1–G3 (allocate, sign, verify, persist: one transaction) | nothing committed; the nonce is not consumed | start again; never an allocated nonce without its attempt (`chain_intent_has_attempt`) |
| gateway: after G3, before the journal append | attempt committed, not journaled, never broadcast | journal it (fsync) before any broadcast |
| gateway: after the journal append, before broadcast | intent `SIGNED`, bytes committed and journaled | broadcast the same bytes unless the obligation is `CANCEL_REQUESTED` |
| gateway: after broadcast, before recording | intent `SIGNED`/`BROADCAST` | re-broadcast identical bytes ("already known" is not an error) unless cancelled; confirm by `yap_tx_id`; the watcher may set `FINAL` directly from `SIGNED` |
| restore: journal newer than the database | attempts missing in the database | re-import as potentially executable before any allocation (§9.6) |
| ingestion: after `FINAL`, before the posting | intent `FINAL`, withdrawal `SENT` | the ingestion job posts `WITHDRAWAL_FINAL` (key `withdrawal:{id}:final`); reconciliation is inconclusive meanwhile |

Details and the full list: [concurrency-cases.md](vectors/economics/concurrency-cases.md) (`T-CRASH-*`, `T-CHAIN-*`).

## 12. What the ledger prevents

| Threat | Prevention |
|---|---|
| Unbacked balance creation | **YAPCHAIN_BACKED:** no issuance account; `chain_reserve` debited only by arrival kinds backed by an executed inbound `chain_tx` of the same amount (ACC-2), which only the gateway role can write; every other posting balances inside the ledger; corrections draw on operator equity | **STANDALONE (D121):** YapBet cannot mint native YapChain YAP; a Standalone deployment issues isolated internal game currency only through the `ISSUANCE` account into the grant budget, within an immutable cap recorded at initialisation (SA-1…SA-4; [standalone contract](standalone-contract.md)).
| Duplicate credits | `UNIQUE (deposit.yap_tx_id)`, `UNIQUE (posting.yap_tx_id)`, one `DEPOSIT_CREDIT` per deposit, deposit status ⇔ postings (ACC-16) |
| Duplicate payouts | one obligation per withdrawal/return/anchor; one intent per obligation; `UNIQUE (sender, nonce)`; re-signing only with the same nonce after a non-execution proof; one fulfilment posting per obligation; foreign execution halts the sender (ACC-17, ACC-18) |
| Cross-community double spending | one member balance, one account lock, `CHECK (balance ≥ 0)` (§3.4) |
| Negative balances | `CHECK` on every account; `chain_reserve ≤ 0` (ACC-4) |
| Unrecorded adjustments | no `UPDATE`/`DELETE` of postings for any role; every operator-initiated kind needs its row or actor + reason, an audit event, and (for items) a log entry (ACC-13) |
| Unsafe transaction replacement | no new nonce for an obligation; a new attempt only after every earlier attempt is proven unexecuted by a final block later than its expiry with `nonce(sender) ≤ n` (DB trigger on attempts) |
| Release from an ambiguous obligation | `WITHDRAWAL_REJECT` and attribution after a return need the obligation `CANCELLED`, which needs `NEVER_SIGNED` or `PROVEN_NOT_EXECUTED`; no attempt can be signed for a cancel-requested obligation (`obligation_signing_guard` under the obligation row lock) (ACC-23) |
| Nonce holes | an intent commits only with its attempt; a cancelled proven intent's nonce is re-bound; allocation never skips (`chain_intent_guard`) |
| Signing the wrong transaction | gateway fee ceiling and the decoded-bytes comparison with the obligation before the attempt is written; both identifiers checked against the bytes |
| Grant overdraft and farming at scale | `grant_budget ≥ 0`, daily and per-inviter caps counted under the budget lock by a trigger (ACC-25, §4.6) |
| Silent loss of residual payouts | largest remainder to winners, escrow ends at 0 (ACC-6, ACC-8); withdrawal `net ≥ 1 yip`; unused fee reserve returned to the member (§4.5) |
| Silent haircut | no posting kind debits members for losses; insolvency freezes and needs an owner decision (§9.5) |

## 13. What is not guaranteed

- The operator holds members' YAP (custodial, Model A); the ledger makes misuse detectable by reconciliation, not
  impossible. Key theft can drain the hot reserve up to its cap.
- The identity is checked at reconciliation points (every 10 min and after chain activity), not continuously; the
  commit-time triggers prevent the listed structural errors, not a wrong outcome or a wrong `settle()` port — the
  economic vectors and ACC-10 address the latter.
- Chain observations come from YapBet's own node without proofs; a lying node could fool the watcher. The second-node
  rule for large deposits (DEP-4) narrows this, it does not remove it.
- A correct ledger does not imply a correct resolution: resolution quality rests on evidence, disputes and review.
- Freezes are best-effort at the instant they are set (§7).
