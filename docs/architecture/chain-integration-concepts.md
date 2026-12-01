# Chain Integration Concepts (M0.1, conceptual)

> **Superseded in M0.3** by [chain-integration.md](chain-integration.md). Kept as the M0.1 record; facts
> below were verified at YapChain `df26e31`.

Status: **EXPLORATION — no integration model is selected.** The final integration decision (D3) is deferred
to M0.3. I0 is acceptable for product validation (D4, approved). I3 is rejected for the initial product.
No stack, no wallet provider, no cryptographic construction, no protocol change and no economic mechanism is
selected here.

## 1. YapChain facts relevant to YapBet

Verified on 2026-12-01 against YapChain `main` at `df26e31`: normative documents (`docs/protocol.md` v2,
`docs/economics.md`, `docs/attestations.md`, `docs/threat-model.md`, `docs/plans/m2.8.5-sdk-requirements.md`)
and the implementation (`src/`, `test-vectors/`, `scripts/ops/yapnode.py`). "Spec" means the normative
document; "Impl" means what the current node does.

| Topic | Spec | Impl | Consequence for YapBet |
|---|---|---|---|
| Operations | `Transfer`, `Burn`, `ClaimAchievement`; `0x10..0x1F` reserved for governance multisig (format not yet specified) | `Transfer` and `Burn` execute. `ClaimAchievement` decodes but is rejected with `ERR_UNSUPPORTED` at check T7 "until M3" (`src/state/validation.cpp`, protocol §15). Governance operations do not exist. | No escrow, conditional transfer, multisig or contract exists in spec or implementation. All market logic is off chain. Achievement rewards via `ClaimAchievement` are **not available** today and depend on a future YapChain milestone (M3) plus issuer registration. |
| Memo | arbitrary bytes, not interpreted; decoder cap 1 024; param `max_memo_bytes` | testnet-2 genesis vector: `max_memo_bytes = 128` | Room for a domain tag and a 32-byte hash. Memos are public and permanent. |
| Fees | `min_fee`; `account_creation_fee` included in the signed fee when a transfer creates the recipient account, burned | testnet-2: `min_fee` 1 000 yip (0.001 YAP), `account_creation_fee` 1 000 000 yip (1 YAP) | Every first transfer to a new address costs the *sender* ≥ 1.001 YAP. |
| Validity window | `expires_at_ms`, window ≤ `max_tx_ttl_ms` | testnet-2: 1 h | A signed transaction that is not executed within its window expires; it must be re-signed with a new nonce, never blindly. |
| Nonces | sequential per sender | same | One sender (e.g. an operator payout account) processes its transactions strictly in order; a stuck nonce blocks all later ones. |
| Mempool | — | CometBFT mempool is in memory only; a restarted node loses accepted-but-unexecuted transactions (M2.8.5 requirements) | Submitters must persist signed bytes and resubmit identically. |
| Block production | hybrid: blocks on demand, heartbeat `create_empty_blocks_interval = 5m` (ADR-0033) | localnet tooling sets `timeout_commit = 1s` and the 5 m heartbeat | **Expected** on a healthy network: a transaction executes in the next block, typically seconds. **Not guaranteed:** the network halts if validators holding > 1/3 of power are unavailable (with 4 equal validators, 2 down stops it; threat model §3); a transaction can be lost from a mempool or expire. There is no upper bound on confirmation time. |
| Finality | BFT; a block result is final | same | Once executed, no reorganisation. "Accepted by a node" is not final. |
| Addresses | `tyap1…`, hash of the Ed25519 public key; no key rotation for user accounts | same; keystore format Argon2id + XChaCha20-Poly1305 (`src/wallet`) | An account *is* its key. Losing the key loses the account (threat model 8a). "Recovery" can only mean restoring the same key or moving funds while the key is still available. |
| Queries | — | ABCI query paths `/chain`, `/params`, `/account/<addr>`, `/tx/…`, `/executed/<addr>/<nonce>`; no proofs (`ProofUnsupported`); public SDK/RPC contract is M2.8.5 | Integration waits for M2.8.5; history/explorer interface for M2.9. |
| Issuance | only genesis and time-based issuance; no arbitrary mint | same | The YapBet operator cannot create **native YAP**. It *can* create unbacked internal balances in any off-chain ledger (§4.2). |
| SDK | C++23 wallet SDK planned in M2.8.5 | not present; `src/wallet` is an internal library | YapBet cannot integrate yet. Browser/mobile signing would need a client-side SDK or port that does not exist (I4 dependency). |

## 2. Integration models

| ID | Model | Status |
|---|---|---|
| I0 | Off-chain only. Balances are **points**, not YAP; no conversion, redemption or monetary value is promised. | **Approved for validation** (D4) |
| I1 | Every prediction on chain from an **external** wallet (YapWallet): user signs a `Transfer` to an operator escrow address per prediction; operator pays out by `Transfer`. | Candidate |
| I2 | Backed custodial ledger: in-app balances backed by YAP in an operator reserve; deposits/withdrawals on chain; optional anchoring of commitments. | Candidate (not approved as final) |
| I3 | Operator generates and keeps a key per user and signs on their behalf. | **Rejected** for the initial product |
| I4 | **Wallet-native with simplified onboarding:** an **embedded client-side wallet** holds a user-controlled key in the YapBet app; idle balances stay in the user's own on-chain account; each stake is a `Transfer` signed on the user's device to an operator escrow address; payouts and refunds are operator `Transfer`s. | Candidate (new) |

Common to I1, I2 and I4: **market logic is off chain and the operator is trusted** for pricing, matching,
settlement and payouts, because YapChain has no on-chain escrow. The models differ in *where idle funds sit*
and *who holds keys*.

### 2.1 I4 — embedded wallet and recovery options (conceptual)

Onboarding sketch: sign in as in J1 → the app creates a key on the device → the user sees a balance, not an
address → a recovery step is offered (and required before the balance exceeds a threshold — proposal) →
predictions are confirmed with one tap, signing happens silently on the device.

Key storage on the device (conceptual options, no provider selected):

- **K1 Platform-protected storage** (browser storage protected by OS/passkey unlock, mobile secure enclave or
  keychain wrapping an encryption key). Risks: browser storage eviction, device loss, XSS in a web app can
  use the key while the page is open.
- **K2 Encrypted keystore file** in the existing YapChain format (Argon2id + XChaCha20-Poly1305) protected by
  a password.

Recovery options (conceptual; each needs a separate security design and review before use):

| Option | How it works | Who can steal or lock out | UX | Fit |
|---|---|---|---|---|
| R1 Recovery phrase / exported key file | User writes down or stores the secret | User alone (loss = permanent) | Worst for non-crypto users | Advanced users only |
| R2 Encrypted cloud backup held by the operator | Key encrypted on device with a user secret (password or passkey-derived secret); operator stores only ciphertext | Operator cannot decrypt if the secret is strong; a weak password allows offline guessing by whoever holds the ciphertext | Good | Main candidate; depends on secret strength and passkey support |
| R3 Backup to the user's own cloud (platform keychain sync, file in personal drive) | Same ciphertext stored with a third party the user chose | User + that provider | Good on mobile | Candidate |
| R4 Multiple enrolled devices | Same key copied to a second device during setup | User | Medium | Complement to R2/R3 |
| R5 Social / guardian recovery | Secret split among friends off chain (YapChain has no user multisig) | Collusion of guardians | Complex | **Out of scope**: requires a cryptographic protocol |
| R6 Operator-held recovery key | Operator can restore access | Operator | Easiest | **Rejected**: equivalent to custody (I3) |

Because addresses cannot be re-keyed, a compromised key means moving funds to a new account (a new
address, new history, and the 1 YAP creation surcharge), not "rotating" the key.

## 3. Comparison of I1, I2 and I4

| Dimension | I1 External wallet per prediction | I2 Backed custodial ledger | I4 Embedded wallet, user keys |
|---|---|---|---|
| **User experience** | Worst: install YapWallet, fund it, approve every prediction in a separate app; waits for blocks | Best: instant, no keys, no fees visible | Good if signing is silent and recovery is set up once; predictions wait for execution (seconds when healthy) |
| **Custody and trust** | User holds keys; operator holds open stakes in escrow and runs settlement | Operator holds all funds and runs settlement; users trust the operator's ledger | User holds keys; operator holds open stakes and runs settlement; app code (client) is trusted not to misuse the key |
| **Key recovery** | User's responsibility (YapWallet) | Not applicable to users (account recovery = login recovery); operator key management only | Hard part of I4: options R1–R4; loss without backup = permanent loss |
| **Privacy** | Every prediction is a public transfer: address, amount, time, escrow counterparty; memo tags can link all participants of a market | Only deposits/withdrawals and operator transactions are public; individual predictions are not | Same exposure as I1 (every stake public) |
| **Escrow exposure** | Only open stakes sit in operator escrow | All user balances sit in the operator reserve | Only open stakes sit in operator escrow |
| **Operator solvency** | Escrow balance is visible, but whether it covers the payouts owed depends on the M0.2 mechanism and on correct off-chain accounting | Requires reserve ≥ liabilities; neither a public reserve nor a liabilities commitment proves it alone (§4.1) | As I1 |
| **Fees and transaction volume** | 1 user tx per prediction (≥ 0.001 YAP) + 1 operator tx per payout/refund recipient (no batch transfer op) + 1.001 YAP for each new recipient account | Deposits/withdrawals only, plus optional periodic anchors; lowest volume | As I1, plus operator funding of new users' accounts (1.001 YAP each) |
| **Solo operational burden** | High: payout queue with sequential nonces, persistence and resubmission, failed/expired stakes, support for external wallet problems | Moderate: ledger correctness, reserve reconciliation, withdrawal queue, key security for one hot account | Highest: everything in I1 plus key storage, recovery flows, client-side signing on web and mobile, lost-key support cases |
| **Actual Web3 benefits** | Users can independently see stakes and payouts and leave with their idle YAP; market logic and resolution remain trusted | Small: public reserve and optional anchors make some misbehaviour detectable; users cannot exit without the operator processing withdrawals | Same as I1 with lower friction; real self-custody of idle balances and an on-chain history the operator cannot rewrite |
| **Depends on** | SDK (M2.8.5), YapWallet (M2.10) | SDK (operator side only) | Client-side SDK/port for browser and mobile (not planned in YapChain yet), recovery design and review |

Observations (not a decision):

- I2 has the best UX and lowest volume but provides the least genuine Web3 benefit; its main chain value is
  external timestamping (§4.3).
- I4 is the only model where users truly control their funds, at the cost of the hardest UX and support
  problem (recovery) and full on-chain visibility of every stake.
- I1 is I4 without the onboarding work; it is a reasonable "power user" path in either model.
- Hybrids are possible (I2 for play, I4-style self-custody for withdrawn funds). M0.3 should evaluate them
  with the validated product loop and the M0.2 mechanism in hand.

## 4. What verification can and cannot establish

### 4.1 Solvency and completeness of liabilities (I2)

- A **public reserve balance** shows what the operator holds at one address. It does not show that the
  reserve is not also claimed elsewhere, that other operator addresses are not relevant, or what is owed.
- A **Merkle commitment to liabilities** (a root over user balances) lets each user check that *their own*
  balance is included as they expect. It does **not** prove that all liabilities are included: the operator
  can omit accounts it expects nobody to check, and only users who actually verify are protected.
- Even combined, the two do not establish solvency unless (a) the committed sum is provably the sum of
  non-negative entries, (b) enough users verify inclusion regularly, and (c) the commitment and the reserve
  refer to the same moment. Constructions that address (a) are cryptographic designs outside M0.1.

### 4.2 Unbacked internal balances

The operator cannot inflate native YAP (§1), but in any off-chain ledger (I0, I2, and the off-chain market
accounting of I1/I4) it can create internal balances that are not backed by anything. In I0 this is harmless
by design (points). In I2 it is the central risk §4.1 tries to make detectable. In I1/I4 it can cause the
operator to promise payouts the escrow cannot cover.

### 4.3 Commitments and logs

- Verifying a commitment (e.g. a salted hash of a market's rules in a memo) shows that someone knew that
  text by the block time and that the published text is the same. It does **not** show that the rules were
  fair or unambiguous, that the declared outcome is true, or that settlement was computed correctly.
  Settlement correctness requires recomputation from published inputs and the published mechanism.
- Salting is mandatory for short texts; the exact construction is a later cryptographic design task.
- **Off-chain alternatives exist and suit I0:** operator-signed receipts given to users, and an
  append-only, hash-chained log of events whose signed head is periodically published. Users holding old
  receipts or heads can detect rewrites, assuming the signing key is secure and receipts are kept and
  compared. Signed receipts and logs provide **evidence and tamper detection under these assumptions; they
  do not by themselves prevent equivocation** (showing different logs to different people). Publishing log
  heads somewhere public and timestamped (a YapChain memo or another public channel) can make some
  equivocation detectable, but only if verifiers actually check the published head and only for what was
  committed, and when; it does not prevent equivocation, establish completeness, or prove correctness.
  Public anchoring, commitment timing, completeness, equivocation detection and verification limits are
  to be investigated in M0.3.

### 4.4 Addresses, linkage and identity

- **Address linkage:** all transfers between addresses are public, so anyone can link addresses that
  transact with each other (e.g. every address that paid the YapBet escrow, or every participant tagged with
  the same market reference).
- **Identity disclosure** happens only when someone connects an address to a person: YapBet's own records,
  a user sharing a receipt or address, or correlation of timing and amounts with what a community member
  saw in the app. In a 10-person group the last one is easy, so linkage should be assumed to lead to identity
  inside the group, even if outsiders cannot name the person.
- Therefore no model provides anonymity; I1/I4 expose more than I2.

<a id="4-questions-handed-to-m02-economics-and-later-milestones"></a>

## 5. Questions handed to M0.2 (economics) and M0.3 (integration decision)

M0.2: market mechanism (not selected in M0.1); starting balances/points and their source; whether payouts
can ever exceed escrowed stakes (operator subsidy); fees and their destination; seasons vs balances.

M0.3: choose among I1/I2/I4 or a hybrid, given the M0.2 mechanism, alpha evidence on whether users value
self-custody or verification, the availability of a client-side SDK, and a recovery design; decide whether
off-chain signed logs suffice before any on-chain anchoring.
