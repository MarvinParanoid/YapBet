# Verifiable Markets and Receipts

Status: **PROPOSED (M0.3)**. Conceptual model. No cryptographic primitive is invented: SHA-256, Ed25519,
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
| Payout executed | yes (S3 withdrawals) | public tx on YapChain; ledger posting references tx_id | play balances themselves are off chain |

## 2. Building blocks compared

| Mechanism | Gives | Does not give | Cost |
|---|---|---|---|
| Operator-signed receipts | non-repudiable evidence of what the operator accepted | prevention of equivocation or omission; completeness | trivial |
| Hash-chained event log (per community) + signed heads | ordering and tamper evidence relative to any head a member holds | protection if members hold no heads; equivocation detection without comparison | small |
| Merkle commitments (per-market sets) | compact inclusion proofs; selective disclosure (prove mine without revealing others') | completeness for non-checkers | small |
| Public YapChain anchoring | a single public, timestamped reference point ("no later than block time") that makes forked logs detectable by anyone who checks against it | truth, completeness, correctness; lower bound on time | ≈ 0.001 YAP per anchor; SDK + node (S1) |
| Independent verification tool | lets members and third parties check everything above without trusting YapBet's UI | data availability | one small open-source tool |

## 3. Commitment schedule

| # | Commitment | When | Content (hashed, salted where needed) | Why then |
|---|---|---|---|---|
| C1 | **Rules** | at publication, before the first prediction can be accepted | canonical rules v1: question, criteria, outcomes, resolver policy, ambiguity rule, close/resolve-by, visibility, policy version | predictions must be provably made under fixed rules |
| C1′ | Clarification | when added | rules version n, link to v1 | append-only clarifications |
| C2 | **Prediction acceptance** (per prediction) | at acceptance, in the receipt | leaf = H(tag ‖ salt ‖ market ‖ pseudonym ‖ seq ‖ server_time ‖ outcome ‖ stake ‖ probability) | member-held evidence |
| C3 | **Prediction-set root at close** | at close, **before** any resolution can be proposed | Merkle root of all accepted leaves in `seq` order + count + totals | freezes the input of settlement |
| C4 | **Resolution** | when final | outcome, event time claim, evidence hashes, dispute decision refs | records what was decided and on what basis |
| C5 | **Settlement** | at settlement | input root (C3), resolution (C4), parameters, output root (payout per pseudonym), residuals | lets anyone recompute and compare |
| C6 | **Signed head** | with every receipt, at close, at settlement, and at least daily | (community log index, head hash), operator signature | gives members something to compare |
| C7 | **Public anchor** (S1+) | daily | Merkle root over (community anchor key → latest signed head) | public reference point |

### 3.1 Outcome known before close

If the event happens (and becomes knowable) before `close_at`, late predictors have an information advantage.
Rules:
1. Creation guidance: `close_at` before the earliest moment the outcome can become known.
2. The resolution (C4) records the **event time** with evidence. Settlement input includes that cutoff:
   predictions with `server_time ≥ event_time` are **refunded and not scored** (deterministic, recomputable from C3
   and C4). If the event time is disputed, it follows the dispute procedure.
3. If the cutoff removes all opposing stakes, the M0.2 economic-void rules apply.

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
| **Backdating** (prediction added after close but stamped earlier) | C3 delivered at close; any later change breaks the signed close head; hash-chain position contradicts the claimed time if another receipt shows a later time at an earlier index | an insertion *before* close with a false time is indistinguishable from a real one |
| **Reordering** | `seq` and chain position are committed | operator chooses the order at acceptance (pari-mutuel payouts are order-insensitive except the residual tie-break) |
| **Selective disclosure** | the hash chain covers all entries; per-market Merkle proofs let members verify their own data without seeing others' | a member cannot audit what they are not allowed to see (Anonymous mode) |
| **Completeness of commitments** | count and totals in C3 must match settlement; members' inclusion checks | completeness for non-checkers is trusted |
| **Anchor duplicates** (two heads for one community in one anchor) | anchor tree sorted by community anchor key; inclusion proof includes neighbours, so a duplicate key is visible | needs the proof format to be reviewed |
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
| S1 | Daily public anchor (C7) of all community heads | turns equivocation into something detectable against a public reference; first real use of YapChain |
| Later | Merkle-tree log with consistency proofs (RFC 9162-style) instead of a plain chain; optional witness cosigning by members' clients | efficient proofs for long logs; stronger equivocation resistance |

## 8. References

Standard constructions only (not re-fetched in M0.3): RFC 8032 (Ed25519); RFC 8785 (JSON Canonicalization
Scheme); RFC 6962 and RFC 9162 (Certificate Transparency Merkle logs, signed tree heads, consistency proofs);
S. Crosby and D. Wallach, "Efficient Data Structures for Tamper-Evident Logging" (USENIX Security 2009);
E. Syta et al., "Keeping Authorities 'Honest or Bust' with Decentralized Witness Cosigning" (IEEE S&P 2016);
YapChain protocol.md §4.2 (tagged hash), §6.1–6.2 (memo, transfer/burn rules).
