# Verifiable Markets and Receipts

Status: **ACCEPTED direction (M0.3, 2026-12-01)**; formats are M0.5 work. Conceptual model. No cryptographic primitive is invented: SHA-256, Ed25519,
salted hash commitments, hash chains and Merkle trees are standard; exact formats need review before
implementation. **A signed receipt does not prevent equivocation. An on-chain commitment does not prove
completeness, correctness, fairness or truth.**

## 1. What a member should be able to check

| Claim | Checkable by a member? | How | Limit |
|---|---|---|---|
| The rules I predicted under are the rules used at resolution | yes | rules commitment precedes my prediction in the log; my receipt references the rules hash | fairness/clarity of rules is not checkable |
| My prediction was accepted, before close, as I made it | yes | operator-signed receipt (entry hash, index, signed head) | the operator's time claim is its own |
| My prediction is in the set that was settled | yes | inclusion of my leaf in the prediction-set root committed at close | only *my* inclusion; others must check theirs |
| The set contains no prediction added after close | partly | close root signed and delivered to members at close; later changes break consistency | a prediction inserted *before* close with a false time is not detectable cryptographically |
| The settlement follows the rules from the committed inputs | yes | deterministic recomputation from the exported set, resolution and parameters (open verification tool) | needs data from the operator (availability) |
| The resolution is true | **no** | evidence is shown; dispute procedure | social, not cryptographic |
| Everyone saw the same log | partly | compare signed heads with other members; from S1, compare with the public anchor | detection only, and only for those who compare |
| Payout executed | yes (S2 withdrawals) | public tx on YapChain; ledger posting references tx_id | play balances themselves are off chain |

## 2. Building blocks compared

| Mechanism | Gives | Does not give | Cost |
|---|---|---|---|
| Operator-signed receipts | non-repudiable evidence of what the operator accepted | prevention of equivocation or omission; completeness | trivial |
| Hash-chained event log (per community) + signed heads | ordering and tamper evidence relative to any head a member holds | protection if members hold no heads; equivocation detection without comparison | small |
| Merkle commitments (per-market sets) | compact inclusion proofs; selective disclosure (prove mine without revealing others') | completeness for non-checkers | small |
| Public YapChain anchoring | a single public, timestamped reference point ("no later than block time") that makes forked logs detectable by anyone who checks against it | truth, completeness, correctness; lower bound on time | 1 001 yip (0.001001 YAP) per anchor on testnet-2 (§3.3); SDK + node (S1) |
| Independent verification tool | lets members and third parties check everything above without trusting YapBet's UI | data availability | one small open-source tool |

## 3. Commitment schedule

| # | Commitment | When | Content (hashed, salted where needed) | Why then |
|---|---|---|---|---|
| C1 | **Rules** | at publication, before the first prediction can be accepted | canonical rules v1: question, criteria, outcomes, resolver policy, ambiguity rule, close/resolve-by, visibility, policy version | predictions must be provably made under fixed rules |
| C1′ | Clarification | when added | rules version n, link to v1 | append-only clarifications |
| C2 | **Prediction acceptance** (per prediction) | at acceptance, in the receipt | leaf = H(tag ‖ salt ‖ market ‖ pseudonym ‖ seq ‖ server_time ‖ outcome ‖ stake ‖ probability) | member-held evidence |
| C3 | **Prediction-set root at close** | at close, **before** any resolution can be proposed | Merkle root of all accepted leaves in `seq` order + count + totals | freezes the input of settlement |

M0.5.1 note: the final C3 format (Open markets in `seq` order; names-hidden markets padded to a power of two and
hash-sorted, D46) is in [canonical formats](../spec/canonical-formats.md); the content column above is the M0.3 concept.
| C4 | **Resolution** | when final | outcome, event time claim, evidence hashes, dispute decision refs | records what was decided and on what basis |
| C5 | **Settlement** | at settlement | input root (C3), resolution (C4), parameters, output root (payout per pseudonym), residuals | lets anyone recompute and compare |
| C6 | **Signed head** | with every receipt, at close, at settlement, and at least daily | (community log index, head hash), operator signature | gives members something to compare |
| C7 | **Periodic public anchor** (S1+) | daily (not tied to market transitions; see §3.2) | Merkle root over (community anchor key → latest signed head) | public reference point |

### 3.1 Outcome known before close

If the event happens (and becomes knowable) before `close_at`, late predictors have an information advantage.
Rules:
1. Creation guidance: `close_at` before the earliest moment the outcome can become known.
2. The resolution (C4) records the **event time** with evidence. Settlement input includes that cutoff:
   predictions with `server_time ≥ event_time` are **refunded and not scored** (deterministic, recomputable from C3
   and C4). If the event time is disputed, it follows the dispute procedure.
3. If the cutoff removes all opposing stakes, the M0.2 economic-void rules apply.

### 3.2 Periodic anchors vs critical market checkpoints

Two different things can be put on YapChain. They answer different questions and must not be confused.

| | **Periodic log anchor** (C7, S1) | **Critical market checkpoint** (candidate, S3 or later) |
|---|---|---|
| What is anchored | one root over the latest signed head of every community, once per period (daily) | one commitment for one market at one transition (e.g. its rules C1, or its prediction set C3) |
| When | on a timer, independent of market events | synchronously: the next transition is **blocked until the checkpoint is final** |
| What it proves | the anchored log state existed **no later than** the anchor block's time; a member holding a different head for that period has evidence of a fork | that the transition's commitment was final on chain **before** the next transition was allowed — an ordering guarantee anyone can check |
| Cost | 1 tx per period for all communities | 1 tx per market per checkpointed transition |
| Chain liveness dependency | none for play (anchors queue up) | the market cannot advance while the chain is halted |
| On-chain metadata | one tx per day; no per-market timing | reveals the number and timing of checkpointed transitions (no content) |

**Limitations of periodic anchoring.** A daily anchor alone does **not** establish:

1. **That rules were committed before predictions were accepted.** Everything within one period is anchored at
   once. The operator could build the whole day's log afterwards — rules entry first, predictions after — and
   anchor that. The order *inside* the log is the operator's own claim. Only members' receipts constrain it: a
   receipt that references the rules hash and a signed head proves *to that member* that the rules they saw were
   in the log when their prediction was accepted.
2. **That the prediction set was committed before resolution.** If a market closes and resolves within the
   same period, the close root C3 and the resolution C4 reach the chain in the same anchor; their relative order
   is again the operator's claim. Members who received the signed close head at close (C6) have evidence; others
   do not.
3. **Any lower bound on time.** An anchor proves "no later than", never "not before".
4. **Completeness or truth.** The anchor covers whatever log the operator chose to anchor.
5. **Prevention of equivocation inside a period.** Different members can be shown different logs between
   anchors; this is detectable only after the next anchor, and only by members who check their heads against it.
6. **Uniqueness by itself.** The operator can publish two anchors for the same period from the anchor address.
   Both are public; verifiers must treat two anchors for one period as equivocation, and a skipped period as a
   visible gap. Neither is prevented.
7. **Data availability.** The chain stores only the 32-byte root; the log itself stays with the operator and
   with whatever members exported.

**Transitions that may require finalized checkpoints in later stages** (when stakes are YAP, S2+, or when
members ask for stronger guarantees):

| # | Transition | Checkpoint content | Why |
|---|---|---|---|
| K1 | market opens for predictions | rules commitment C1 | proves the rules were fixed before any prediction could be accepted; receipts reference the checkpoint tx |
| K2 | market closes → resolution may be proposed | prediction-set root C3 (count, totals) | proves the settled set was fixed before anyone proposed an outcome |
| K3 | resolution final → settlement credited | C4 + C5 | proves which resolution and inputs the payouts used before YAP becomes withdrawable |
| K4 | (optional) dispute decided | dispute decision reference | proves the reviewer's decision preceded settlement |

Trade-offs to decide in S2/S3 design (not now): per-market cost (§3.3), dependency on chain liveness for
market progress (a fallback such as "checkpoint pending, market paused" is needed), per-market timing metadata
on chain (mitigated by batching several markets' checkpoints into one memo root at short fixed intervals, which
weakens the ordering guarantee to that interval), and whether points communities need checkpoints at all
(proposal: no). **Nothing is implemented.**

### 3.3 Anchoring cost (testnet-2 parameters)

Verified against YapChain `d56e2d7` (protocol.md §6.2 S6, S9; §6.3 T6, T8; §6.5; testnet-2 genesis vector):

| Item | Rule | Value |
|---|---|---|
| Minimum `Burn` amount | S9: `amount ≥ 1` | **1 yip** |
| Minimum fee | S6: `fee ≥ min_fee`; flat per tx, independent of memo size | **1 000 yip** |
| Account-creation surcharge | applies only to a transfer that creates its recipient; a `Burn` never creates an account | 0 for the anchor itself |
| **Sender debit per anchor** | `amount + fee` (T6) | **1 001 yip = 0.001001 YAP** |
| Where it goes | explicit burn 1 yip; fee split by `fee_burn_bps = 5000`: 500 yip burned, 500 yip to treasury | — |
| Memo | 43 B ≤ `max_memo_bytes` 128 | fits; tx well under `max_tx_bytes` 4 096 |
| One-time anchor account setup | a transfer that creates the anchor address must carry `fee ≥ min_fee + account_creation_fee` = 1 001 000 yip, paid by the funder | **1.001 YAP** + the float transferred |

| Schedule | Tx/year | YAP/year (anchors only) |
|---|---|---|
| Daily periodic anchor | 365 | **0.365** (365 365 yip) |
| Hourly periodic anchor | 8 760 | 8.77 |
| Checkpoints K1 + K2 per market, 1 000 users (~13 000 markets/year, deployment §3) | ~26 000 | ~26.0 |
| Checkpoints K1 + K2 per market, 10 000 users (~130 000 markets/year) | ~260 000 | ~260 |

Values use testnet-2 parameters; mainnet fees are open in YapChain `economics.md` and may differ. Fees are paid
from `operator_fees` (D20 decides where that YAP comes from).

## 4. Formats (conceptual)

- **Hash:** SHA-256 with YapChain-style tagged hashing `H(tag, msg) = SHA-256(u8(len(tag)) ‖ tag ‖ msg)` and
  distinct tags per structure (`YAPBET/v1/rules`, `…/leaf`, `…/log-entry`, `…/head`, `…/anchor`). Domain separation
  prevents a hash valid in one role from being reused in another.
- **Canonical encoding:** JSON Canonicalization Scheme (RFC 8785) with every integer as a decimal string (no
  floats; JCS's number rules are not used for money), text NFC-normalised, explicit `schema` field
  (`"yapbet.rules/1"`). Unknown fields are rejected by verifiers.
- **Salt:** 32 bytes from the OS CSPRNG per commitment/leaf; revealed to members (never on chain), so short
  values like "YES" cannot be guessed from hashes.
- **Log entry:** `entry_hash = H("YAPBET/v1/log-entry", prev_hash ‖ index ‖ type ‖ payload_hash)`.
- **Signatures:** Ed25519 with a dedicated **log-signing key** (not a reserve key); key id in every signature;
  rotation by a log entry signed by the old key.
- **Anchor memo** (S1): `"YB" ‖ version(1 B) ‖ period(8 B) ‖ root(32 B)` = 43 bytes ≤ 128 (Y2), carried by a
  `Burn{1 yip}` from the anchor address.
- **Schema versioning:** a new schema version is a new tag/version; old entries keep verifying under their version.

## 5. Attacks and what detects them

| Attack | Detected by | Residual |
|---|---|---|
| **Equivocation** (different logs to different members) | members comparing signed heads (the client can show "your head" for manual comparison); from S1, every member's client checks that heads it received are consistent with the anchored head | undetected for members who never check; between anchors, detectable only by comparison |
| **Omitted predictions** | each predictor checks inclusion of their receipt's leaf in C3 | omission of a non-checking member's prediction |
| **Backdating** (prediction added after close but stamped earlier) | C3 delivered at close; any later change breaks the signed close head; hash-chain position contradicts the claimed time if another receipt shows a later time at an earlier index | an insertion *before* close with a false time is indistinguishable from a real one; a periodic anchor does not help within its period (§3.2) |
| **Reordering** | `seq` and chain position are committed | operator chooses the order at acceptance (pari-mutuel payouts are order-insensitive except the residual tie-break) |
| **Selective disclosure** | the hash chain covers all entries; per-market Merkle proofs let members verify their own data without seeing others' | a member cannot audit what they are not allowed to see (Hidden Identity mode) |
| **Completeness of commitments** | count and totals in C3 must match settlement; members' inclusion checks | completeness for non-checkers is trusted |
| **Anchor duplicates** (two heads for one community in one anchor) | anchor tree sorted by community anchor key; inclusion proof includes neighbours, so a duplicate key is visible | needs the proof format to be reviewed; two anchors for one period are both public and must be treated as equivocation |
| **Data withholding** | members can export their community log and keep it; verification tool works offline | if the operator stops serving data, settlement recomputation needs member-held copies |
| **Log-signing key compromise** | attacker can forge receipts and heads; anchors made before compromise remain valid | key rotation procedure; members' old receipts still verify under the old key |

## 6. Independent verification

A small open-source verification tool (proposal: Python CLI built from the M0.2 settlement reference, plus a
static offline web page) that takes a member's export, their receipts and (S1+) the anchor transactions, and
checks: chain integrity, signatures, inclusion of the member's leaves, rules/clarification ordering,
settlement recomputation, and consistency with anchored heads. It reads anchor transactions from any YapChain
node; it does not trust YapBet's UI.

## 7. Minimum useful mechanism and evolution

| Stage | Mechanism | Rationale |
|---|---|---|
| **MVP (S0)** | Signed receipts (C2) + per-community hash-chained log with signed heads (C6) + commitments C1, C3, C4, C5 + member export + verification tool | catches the cheap frauds (editing rules, dropping a member's prediction, changing settlement) for anyone who checks; no chain needed |
| S1 | Daily periodic public anchor (C7) of all community heads | turns equivocation into something detectable against a public reference; first real use of YapChain; does not order transitions inside a period |
| S3 or later (candidate) | Critical market checkpoints K1–K4 (§3.2) for YAP markets | ordering guarantees for rules-before-predictions and set-before-resolution; costs per market and depends on chain liveness |
| Later | Merkle-tree log with consistency proofs (RFC 9162-style) instead of a plain chain; optional witness cosigning by members' clients | efficient proofs for long logs; stronger equivocation resistance |

## 8. References

Standard constructions only (not re-fetched in M0.3): RFC 8032 (Ed25519); RFC 8785 (JSON Canonicalization
Scheme); RFC 6962 and RFC 9162 (Certificate Transparency Merkle logs, signed tree heads, consistency proofs);
S. Crosby and D. Wallach, "Efficient Data Structures for Tamper-Evident Logging" (USENIX Security 2009);
E. Syta et al., "Keeping Authorities 'Honest or Bust' with Decentralized Witness Cosigning" (IEEE S&P 2016);
YapChain protocol.md §4.2 (tagged hash), §6.1–6.2 (memo, transfer/burn rules).
