# Accounting, Settlement and Transaction Recovery

> **Superseded in part by the [YapChain-first architecture](yapchain-first.md) (M0.5.1, 2026-12-02):** there is no points stage; the S0 parts are replaced by the reserve-backed YAP ledger in [accounting invariants](../spec/accounting-invariants.md); the outbox and recovery rules of §6 are carried into the chain gateway.

Status: **PROPOSED (M0.3)**. Architecture-level rules for the recommended path (S0 points → H1 reserve-backed
ledger with self-custody exit, see [chain integration](chain-integration.md)), with notes for I1/I4 where they
differ. Builds on M0.2: ledger and invariants INV-1…INV-10
([settlement invariants](../research/m0.2-settlement-invariants.md)), fee policies
([economic model §7.1](../research/m0.2-economic-model.md#71-fee-accounting-by-integration-option)), challenge
lifecycle (§4.2). Nothing here changes the approved mechanism.

## 1. Balances and accounts

| Asset | Balance scope (proposal, D24) | Source of balances | Notes |
|---|---|---|---|
| `POINTS` | per user **per community** | allowance posting from `issuance:points@community` (1 000 points, D-M4) | worthless by design; the operator can print points and says so |
| `YAP` | per user, **global** | (S2) allowance from `operator_equity` (D20) and attributed deposits | real asset on chain; withdrawable from the first day of S2 |

Accounts per asset: `user`, `market`, `challenge`, and for YAP `pending_withdrawal`, `suspense_deposit`,
`operator_fees`, `operator_equity`, `chain_reserve` (contra, mirrors hot + cold reserve). Postings are
single-asset and sum to zero.

## 2. Architecture-level invariants

| ID | Invariant | Stage | Enforcement |
|---|---|---|---|
| A1 = INV-1 | No ledger credit without an equal debit; YAP enters only from a **final** deposit (keyed by tx_id) or operator equity | all (points: issuance account is the explicit exception) | ledger service, DB constraints |
| A2 = INV-2 | No negative user/market/challenge/pending/suspense balance | all | `CHECK` |
| A3 = INV-3 | Settlement pays out exactly what the market/challenge holds | all | pure settlement + `CHECK market ≥ 0` |
| A4 = INV-4 | **Reserve identity:** `onchain(hot) + onchain(cold) = Σ user + Σ market + Σ challenge + Σ pending + Σ suspense + operator_fees + operator_equity` at quiescent points (YAP) | S2+ | reconciliation job; freeze on mismatch |
| A5 | **Solvency:** `operator_fees ≥ 0` and `operator_equity ≥ 0`; i.e. reserve ≥ liabilities to users | S2+ | reconciliation; alarms |
| A6 = INV-5 | Deterministic settlement from (accepted stakes by `seq`, final resolution, published parameters) | all | pure function; stored input/output roots |
| A7 = INV-6 | Each tx intent consumes at most one (sender, nonce); a nonce is bound to exactly one intent | S1+ | outbox + gateway nonce binding |
| A8 = INV-7 | Settlement, refund and posting keys are idempotent | all | unique keys |
| A9 = INV-9 | Stake acceptance by server sequence time < `close_at` | all | sequencer under market lock |
| A10 = INV-10 | Pending, final and not-executed are distinct; only finality changes the ledger | S1+ | intent state machine |
| A11 | Hot reserve ≤ configured cap; withdrawals per user/day ≤ limit | S2 | gateway-enforced (independent of the app) |
| A12 | Points and YAP never appear in one posting; communities never change asset | all | DB constraints |

## 3. Escrow and reserve topology

- **H1 (recommended):** one on-chain *hot* reserve address (deposits in, withdrawals out), one *cold* reserve
  address (manual top-ups), one *anchor* address. Market and challenge escrow exist **only as ledger accounts**;
  nothing per market touches the chain.
- **Shared vs per-market escrow (I1/I4 only):** shared escrow is preferred (P-3 candidate): a new address per market
  costs 1 YAP and adds keys; M0.2 *E18b* showed the latency difference depends mainly on the validity window, not
  topology. Under H1 the question disappears.
- **Liabilities vs available funds:** `liabilities = Σ user + Σ market + Σ challenge + Σ pending + Σ suspense`;
  `available operator funds = reserve − liabilities = operator_fees + operator_equity`. Withdrawals are paid from the
  hot address; if the hot balance is short, withdrawals queue (never paid from a nonce-skipping path) until a manual
  cold → hot top-up.

## 4. Fees

| Fee | H1 (S1–S2) | I1 / I4 (for comparison) |
|---|---|---|
| Stake | none | staker pays 0.001 YAP per stake transfer |
| Payout / refund | none (ledger) | escrow pays; P-1 `operator_pays` float (provisional) |
| Anchor | operator pays from `operator_fees`: `Burn{1 yip}` + 1 000 yip fee = 1 001 yip per anchor ≈ 0.365 YAP/year at one per day, plus 1.001 YAP once to create the anchor account ([verifiable markets §3.3](verifiable-markets.md#33-anchoring-cost-testnet-2-parameters)) | same |
| Deposit | the depositor pays their own transfer fee (outside YapBet) | — |
| Withdrawal | **deducted** from the withdrawal: `net = amount − 1 000 yip − (1 YAP if the address has never existed)`; shown before confirmation; rejected if `net < 1 yip` | — |
| Account-creation surcharge (D-M7 → D25) | paid by the withdrawing user, only when withdrawing to a never-funded address; never needed for play | per member under I4 (unavoidable), per first funding under I1 |
| YapBet rake | 0 | 0 |

The fee float `operator_fees` is funded from `operator_equity` by an explicit posting and on chain is simply part
of the reserve balance.

## 5. Specific cases

| Case | Handling (H1) |
|---|---|
| **Pending deposit** (seen in mempool or by a lagging node) | Not credited. Credit only when the block containing it is final *and* its result code is 0. UI may show "incoming, not yet confirmed" without a balance change. |
| **Duplicate deposit** | The same tx observed twice is one credit (`UNIQUE(tx_id)`). Two distinct transfers are two credits. |
| **Incorrect amount** | Credited as received; there are no invoices, so there is no "expected amount". |
| **Late deposit** | Deposit codes do not expire (one per user, rotatable); a deposit with a revoked/unknown code goes to `suspense_deposit`. |
| **Deposit without code / from unregistered address** | `suspense_deposit`, visible to the operator; returned to the *sender address* on request through the outbox (fee deducted), or attributed after the user proves control of the sender address (a second small deposit with their code). |
| **Unmatched challenge stake** | Released at acceptance (`a − A`) by ledger posting (M0.2); declines/withdrawals/expiry release fully. |
| **Partial settlement** | Not possible under H1 (one ledger posting per settlement). Under I1/I4, owed payouts are tracked per winner (M0.2 §2.4). |
| **Small payout accumulation** | Under H1 winnings are just balance; nothing is "owed". A balance below the withdrawal minimum stays playable and becomes withdrawable when it grows. Under I1/I4 (P-1): amounts below `min_onchain_payout` stay owed and are added to the next payout or sent on request when above the threshold. |
| **Eventual withdrawal of residual obligations** | H1: any balance ≥ `1 000 yip + 1 yip` (+1 YAP for a new address) can be withdrawn at any time. Below that, the residual is uneconomic to send. Proposal (D26): at shutdown, the operator pays the network fee for each member's final withdrawal (surcharge still deducted), so every balance ≥ 1 yip to an existing address is returnable. I1/I4: a periodic "sweep owed" job sends all owed amounts above `min_onchain_payout`; at shutdown the float pays fees for all remaining owed amounts ≥ 1 yip. |
| **Operator insolvency** (A5 fails) | Reconciliation freezes new allowances, stakes in YAP communities and withdrawals; alerts; publishes an incident note to members. Resolution requires an owner decision (top-up from equity, pro-rata, etc.). Pari-mutuel and challenges never create insolvency by themselves (no operator capital); causes are bugs, key theft or out-of-band spending. |
| **Shutdown (YAP)** | Announce ≥ 90 days ahead → stop new markets/challenges → settle or cancel all open ones → withdrawal window → unclaimed balances after the window: owner decision (D26; options: keep claimable indefinitely at a reduced service, return to the original sender of the user's last deposit, or burn). |
| **Shutdown (points)** | Announce; export; archive read-only; points simply cease (no value, no promise). |
| **Community deletion** | Open markets/challenges cancelled as event voids (refunds); YAP refunds land in members' global YAP balances; points balances are archived with the community; the evidence log is kept read-only for members for the retention period (D9). |

## 6. On-chain operations: intents, outbox and reconciliation

Applies to every operator-signed transaction (anchors S1+, withdrawals and suspense returns S2+; payouts and
refunds under I1/I4). It follows YapChain SDK requirements R1–R6 and protocol §6.4.

### 6.1 Records

- **`tx_intent`** — `key` (unique business key, e.g. `wd:<withdrawal_id>`, `anchor:<period>`), `sender` (which
  operator address), `kind`, `to`, `amount`, `memo`, `nonce` (bound once, unique per sender), `state`.
- **`tx_attempt`** — `intent_id`, exact `signed_bytes`, original `tx_id` (from the bytes), `expires_at_ms`,
  `created_at`, `state` (`SIGNED`, `BROADCAST`, `EXECUTED`, `NOT_EXECUTED_PROVEN`, `SUPERSEDED_FOREIGN`).

### 6.2 Protocol

```mermaid
sequenceDiagram
  participant W as Worker (app)
  participant DB as PostgreSQL
  participant G as Chain gateway
  participant N as Own full node
  W->>DB: intent(key, to, amount) in the business transaction
  W->>DB: bind next nonce for sender (once, persisted)
  W->>G: sign(intent, nonce, expires_at_ms)
  G->>G: check caps; refuse a different body for an already-signed nonce unless non-execution is proven
  G-->>W: signed_bytes, tx_id
  W->>DB: persist attempt (signed_bytes, tx_id) BEFORE any broadcast
  loop until final or proven not executed
    W->>G: broadcast(signed_bytes)  (identical bytes, idempotent)
    W->>N: executed(sender, nonce)?
  end
  alt executed with our tx_id and code 0
    W->>DB: attempt EXECUTED; posting pending→final (idempotent key)
  else final block T > expires_at_ms and nonce(sender) ≤ n
    W->>DB: attempt NOT_EXECUTED_PROVEN; new attempt, SAME nonce, new window
  else executed with another tx_id
    W->>DB: SUPERSEDED_FOREIGN → halt sender queue, alert (key misuse or bug)
  end
```

Rules:
1. **Bind before sign; persist before broadcast.** A crash at any point leaves durable rows from which the worker
   resumes. Re-signing is only allowed after *proven* non-execution, always with the same nonce (at most one tx per
   nonce can execute, so this cannot double-pay; SDK R6 allows a same-nonce replacement for exactly this reason).
   Web Crypto/CryptoKit randomized signatures make this rule mandatory: a re-signed body has a new tx_id.
2. **Timeouts, RPC errors, a missing `/tx` index entry or an expired window alone are never failure.** The only
   failure proof is the protocol's: a final block with time `> expires_at_ms` and `nonce(sender) ≤ n` from trusted,
   consistent state (Y5). Until then the attempt is *unknown/pending*.
3. **Nonce coordination.** One gateway process signs for each sender address; intents per sender are processed in
   nonce order. Separate sender addresses for anchors and withdrawals keep their queues independent
   (head-of-line blocking stays within one queue). A stuck nonce blocks later intents of that sender only.
4. **Expiration.** `expires_at_ms` is computed from the chain's last block time (`/chain`), not the local clock,
   with the maximum window (1 h) to reduce re-signing under delays (M0.2 *E18b*).
5. **Finality verification.** `executed(sender, nonce)` must return the attempt's `tx_id`; the block result code
   must be 0. For withdrawals above a threshold, the result is confirmed by a second, independently operated node
   before the ledger marks it final (ABCI answers carry no proofs).
6. **Idempotent processing.** Ledger postings use the intent key (`wdf:<id>`); replays are no-ops. Business
   actions never create a second intent for the same key.
7. **Reconciliation job** (every few minutes and at start-up): reserve balances and nonces from the node vs ledger
   (A4); every sender nonce `< account.nonce` must map to exactly one EXECUTED attempt of ours (otherwise
   `SUPERSEDED_FOREIGN` → halt); deposit scanning from a persisted block-height cursor (CometBFT `block`/`tx` RPC,
   until a per-address history interface exists), idempotent by tx_id.

**What "exactly once" means here.** The design guarantees **at most one** execution per signed transaction and
per bound nonce (chain rule), and **at most one fulfilment per obligation** only through the obligation rules in
§6.3, as long as reserve keys sign only through the gateway. It achieves **at least one** execution
only while the chain is live, the sender is funded and the operator keeps running the worker and reconciliation.
The ledger and the chain are not updated atomically; they converge through the persisted intent/attempt records
and reconciliation. Nothing promises exactly-once across independent systems beyond that protocol.

### 6.3 Transaction-level vs obligation-level guarantees

Two different "at most once" properties are involved. The chain provides the first; only YapBet's own records
can provide the second.

| Property | Statement | Provided by |
|---|---|---|
| **Transaction-level at-most-once** | a particular signed transaction (one `tx_id`) executes at most once, and at most one transaction executes per `(sender, nonce)` | YapChain protocol (nonce rule, Y4) |
| **Obligation-level at-most-once** | an economic obligation — "pay withdrawal W of 5 YAP to address X" — is fulfilled by at most one executed transaction, **whatever nonces, senders or signatures were used** | YapBet: obligation records, nonce binding, the rules below, and reconciliation |

The nonce rule alone does not give the second property. Examples where it would fail without extra rules: the
gateway signs W at nonce 41 and, after a crash, the app creates a *new* intent for W that gets nonce 42 — both
can execute; or the hot address is replaced (reserve migration) and W is re-issued from the new sender while old
signed bytes from the old sender are still within their validity window.

Records: every on-chain payment belongs to exactly one **obligation** (`withdrawal`, `suspense_return`, `anchor`),
identified by its business key. An obligation has at most one *active binding* `(sender, nonce)`; attempts under
that binding may be re-signed (same nonce) as §6.2 allows.

Rules (in addition to §6.2):

1. **One obligation → one intent → one binding.** Business actions never create a second intent for an
   obligation that has one (unique key on `tx_intent.key`). Retrying means retrying the same intent.
2. **Re-binding to a different nonce or sender** (replacement transaction) is allowed only when **every**
   previous attempt of the obligation is proven unable to execute: for each attempt, a final block with time
   `> expires_at_ms` and the sender's nonce state showing that attempt did not execute (Y5), or its nonce was
   consumed by a different, identified tx. Timeouts, RPC errors, missing index entries or expiry seen on a local
   clock are not proof (§6.2 rule 2). The re-binding is recorded with the proofs used.
3. **Fulfilment is recorded once.** The ledger posting that marks an obligation fulfilled uses the obligation key;
   a second executed tx for the same obligation cannot post and raises `DUPLICATE_FULFILMENT`.
4. **Reconciliation checks both directions:** every executed transaction from an operator address maps to exactly
   one obligation, and every obligation has at most one executed transaction. A violation freezes the sender queue
   and opens an incident (recovering an over-payment is a social process, not a protocol one).
5. **Memo reference.** Withdrawal and return transactions carry a short random obligation reference in the memo
   (no personal data), so duplicates are detectable from the chain alone, also by an external auditor.
6. **Reserve migration** (new hot address) waits until every open attempt from the old address is executed or
   proven not executable; only then are open obligations re-bound to the new sender.

The persistent signed-byte requirement (§6.2 rule 1) and continuous reconciliation (§6.2 rule 7) remain
mandatory; they are what makes rule 2's proofs possible after a crash.

## 7. Application deadlines vs consensus time

| Deadline | Clock that decides | Chain involvement |
|---|---|---|
| Market/challenge close, acceptance deadline, dispute window, resolve-by | YapBet server sequencer (monotonic, recorded in the log) | none; under H1 no stake is a transaction |
| Deposit credit | finality of the deposit's block | consensus time of that block is recorded, not compared with market deadlines (deposits fund balances, not stakes) |
| Withdrawal request before a deadline (e.g. shutdown) | request time in the app | execution may finalize later; honoured by request time |
| Transaction validity | consensus block time vs `expires_at_ms` | protocol rule; local clock never used |
| Anchor | proves the anchored root existed **no later than** the anchor block's time | anchoring happens *after* the close it commits to; the gap is analysed in [verifiable markets](verifiable-markets.md) |
| Under I1/I4 only | stake accepted by sequencer time, never by inclusion time; a stake included after close is refunded through the outbox (M0.2 §4.1) | — |
