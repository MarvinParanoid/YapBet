# YapChain-First Architecture (M0.5.1)

Status: **PROPOSED for owner acceptance (M0.5.1, 2026-12-02)**. Supersedes the points-first parts of M0.3 and M0.5
(D2 for the MVP, D4, D24, D35, the allowance model and the S0 stage). Owner decision of 2026-12-02: YapChain is a
mandatory component, native YAP is the only production currency, the first closed alpha uses real YapChain testnet
YAP, and users can withdraw to wallets they control. Mock points remain only for demos, isolated development and
automated tests. No YapBet token, no community currencies, no fiat, purchases, redemption or real-value prizes.

What does **not** change: the M0.2 mechanisms (pari-mutuel pools, two-person challenges with partial matching,
largest-remainder residuals, refund rules), resolution and disputes, the two reputations, optional forecasts,
names-hidden rules, signed receipts and community logs, RU/EN, the modular monolith and the stack.

## 1. YapChain capabilities (inspected, read-only)

Repository `~/Projects/YapChain`, local HEAD **`d56e2d7ef61462f0a5aa7df4c1219938b87a18b6`** (two M2.8.4e benchmark
commits on top of the pushed and accepted `093927a`; uncommitted M2.8.4e work in progress was left untouched).
Network `yapchain-testnet-2`, protocol v2. Sources: `docs/protocol.md` (v2), `docs/economics.md` §8,
`docs/cli-network.md`, `docs/roadmap.md`, `docs/plans/m2.8.4a-protocol-design.md`,
`docs/plans/m2.8.4b-economic-design.md`, `docs/plans/m2.8.5-sdk-requirements.md`, `docs/fault-tolerance.md`.

The gateway-relevant behaviour was later **verified on a real localnet at the accepted pin `093927a`**
([YapChain interface at the pin](../spec/yapchain-pinned-interface.md)), including two corrections to assumptions:
the CLI's `tx`/`wait` take the CometBFT hash, not the YapChain `tx_id`, and neither offline signing nor `send`
enforces a fee limit.

Legend: **V** implemented and accepted (pushed with owner acceptance) · **I** implemented, acceptance in progress
(M2.8.4e) · **P-SDK / P-Wallet / P-Scan / P-Lab** planned in M2.8.5 / M2.10 / M2.9 / M2.11 (not started) ·
**✗** missing, not planned.

| Capability | Status | Facts relevant to YapBet |
|---|---|---|
| Native YAP `Transfer {to, amount}` | V (I for the 24 h v2 acceptance) | `amount ≥ 1` yip, `to ≠ sender`; debit `amount + fee`; integer yip, 1 YAP = 10⁶ yip |
| `Burn {amount}` with memo | V | `amount ≥ 1`; usable for log anchors |
| Ordinary fee | V | flat `min_fee` = **1 000 yip (0.001 YAP)** per transaction; 50 % burned, 50 % to Treasury; no fee priority |
| Account creation | V | a Transfer to a non-existent account must carry `fee ≥ min_fee + account_creation_fee` = **1 001 000 yip**; the 1 YAP surcharge is burned; paid by the **sender**; accounts are never deleted |
| Nonce | V | sequential per account; failed transactions do not consume it; at most one transaction per (sender, nonce) executes |
| Expiry | V | admission window by **consensus time**: `[expires_at_ms − max_tx_ttl_ms, expires_at_ms]`, `max_tx_ttl_ms` = 1 h; the window never reopens |
| Non-execution proof | V (rule) | final block with `T > expires_at_ms` **and** trusted state `nonce(sender) ≤ n` ⇒ never executes. An empty RPC/index answer proves nothing |
| Ambiguous broadcast recovery | V (CLI) | CLI signs offline (`--nonce --fee --expires`), persists exact bytes, sends once, `wait`/`tx HASH`; reports `unknown` (exit 8) instead of guessing; resubmits only identical bytes |
| Memo | V | arbitrary bytes, **≤ 128 bytes** (`max_memo_bytes`), public, not interpreted |
| Finality | V | CometBFT single-slot finality: a committed block is final. Latency: ≈ seconds when busy; from idle ≈ 0.27 s measured; heartbeat block every 5 min when idle |
| Account query | V | `query account` (balance, nonce, exists) at the **latest height only**; no historical state queries |
| Block and tx query | V | block (hashes), tx by hash (height, index, code, fields) via CometBFT RPC + tx indexer |
| Execution history | I/V (internal) | ABCI queries `/tx/<tx_id>` and `/executed/<address>/<nonce>` (storage schema 2, ADR-0036) — **internal interface**, public contract only in M2.8.5 |
| Per-address incoming history | ✗ (D21 deferred) | only by scanning blocks; YapScan may index later |
| RPC answer verification | ✗ | no light client or state proofs: answers are trusted from the node you choose ⇒ YapBet must run **its own full node** |
| Quorum loss | V (tested) | the chain halts (no blocks) and resumes when quorum returns; mempool is in memory and lost on node restart ⇒ clients must keep signed bytes |
| Testnet funding | genesis only | a "faucet" genesis account (50 M YAP, team key); **no faucet service** (P-Lab, M2.11) |
| Public testnet | ✗ (YapChain M5 "closed testnet" PROPOSED) | `yapchain-testnet-2` runs locally (localnet, containers); no network reachable by alpha users exists yet |
| Wallet signing | CLI only (V) | encrypted keystore (Argon2id + XChaCha20-Poly1305), one key = one address, **no mnemonic/HD** (OPEN); desktop YapWallet = P-Wallet; browser signing ✗ (F1 showed Web Crypto can reproduce Ed25519 signatures, but there is no JS/WASM YCS encoder) |
| SDK | P-SDK | C++23 `wallet_sdk`: addresses, keys, tx encoding/signing, keystore, fee limits, submission/finality, recovery R1–R6; **no Python binding planned** |
| Explorer | P-Scan | YapScan consumes a documented network interface; not started |
| Payment requests / deep links | ✗ (wallet-design idea only) | none |
| Message signing (prove address ownership off-chain) | ✗ | signature prefixes exist only for transactions |
| Smart contracts, escrow, multisig accounts, fee sponsorship, account-key rotation | ✗ | governance multisig is for chain administration only (YapChain M4) |
| `ClaimAchievement` | decoded, returns `ERR_UNSUPPORTED` until YapChain M3 | not usable |
| Public visibility | V | every transaction (sender, recipient, amount, memo, time) is public and linkable |

## 2. Integration models

### 2.1 The three models

| | **A. Reserve-backed YAP ledger** | **B. Wallet-native markets** | **C. Hybrids considered** |
|---|---|---|---|
| Idle funds | in YapBet (custodial) after a deposit; or in the user's wallet if not deposited | in the user's wallet (self-custody) | C1 "fund per stake": user signs a deposit for each stake → B's signing cost with A's internals · C2 "auto-sweep": A, plus winnings sent to the user's wallet after each settlement · C3 B for challenges, A for pools |
| Open stakes | internal escrow accounts backed by the reserve (custodial) | on-chain escrow address controlled by the operator (custodial — there are no contracts) | — |
| Stake | database transaction | user-signed `Transfer` to escrow, memo = market reference | — |
| Settlement and refunds | one ledger posting | one operator `Transfer` per winner/refund | — |
| Withdrawal | operator `Transfer` from the reserve on request | not needed (payouts land in wallets) | — |

Custody: **neither model gives self-custody of open stakes** — without contracts, whoever holds the escrow key holds
the stakes. B adds self-custody of *idle* funds; A gives the same if users deposit only what they intend to play
with and withdraw the rest (the exit right is available at all times).

### 2.2 Comparison

| Criterion | A. Reserve-backed | B. Wallet-native | C2 (A + auto-sweep) |
|---|---|---|---|
| Onboarding | invitation, email login, welcome grant (§3) → play at once; a wallet is needed only to deposit or withdraw | a wallet with YAP before the first prediction; every new address costs 1 YAP creation fee to whoever funds it | as A |
| Wallet required for | deposit, withdrawal | **every** stake | deposit, withdrawal |
| Signing interface needed | any wallet that can send a Transfer with memo (CLI today; YapWallet later) | a signer reachable from the browser for every stake — **does not exist** (no browser SDK; desktop wallet planned; no payment-request format) | as A |
| Custody and trust | operator holds deposits and open stakes; reserve public; liabilities private (§5) | operator holds open stakes only; idle funds self-custodied | operator holds less, for shorter periods |
| Transaction costs | deposit 0.001 YAP (user); withdrawal 0.001 YAP (+1 YAP to a new address), deducted; stakes and settlement free | 0.001 YAP per stake (user) + 0.001 YAP per payout/refund (operator or deducted) + residual dust | A + 0.001 YAP per swept payout |
| Account-creation costs | reserve once (1 YAP); each user address once, paid by whoever first funds it (faucet or user) | same, plus escrow address(es) | as A |
| Privacy (names hidden) | preserved: stakes never touch the chain; chain shows only deposits/withdrawals between a user address and the reserve | **broken toward chain observers**: every stake is public, linkable by address and memo (market reference), amount and time; names-hidden markets become meaningless outside the community | as A, plus payout timing public |
| Settlement latency | immediate (one DB transaction) | seconds per payout when busy; a stuck escrow nonce blocks all later payouts (M0.2 E10/E18) | immediate in-app; sweep asynchronous |
| Late stakes | impossible (DB sequencer) | a transfer signed before close can be included after close → refund path required (M0.2 §4.1) | as A |
| Operator solvency | reserve identity must hold for all balances; insolvency affects all users (§5.4) | escrow holds only open stakes; insolvency limited to them | between A and B |
| Crash recovery | DB atomicity; on-chain only for deposits/withdrawals (outbox) | every stake and payout needs chain reconciliation | A + outbox for sweeps |
| Reconciliation | reserve balance vs ledger liabilities; deposits and withdrawals by tx id | per stake: memo parsing, sender attribution, late or malformed transfers to escrow, unknown senders | as A |
| Withdrawal availability | depends on operator and chain liveness (hot reserve) | funds already in wallets | as A, less exposure |
| Operational complexity | one reserve, one outbox, deposit watcher | browser signing, per-stake reconciliation, escrow nonce queue, refund path for late stakes | A + sweep policy |
| Meaningful use of YapChain | real asset, deposits and withdrawals to user wallets, faucet onboarding, public reserve, anchored logs (§6) | every economic action on chain | as A, more payouts on chain |
| Compatibility with current protocol | full (Transfer, memo, Burn, CLI recovery) | needs a browser/mobile signer and a stake-intent format that do not exist | full |
| Future decentralization | can move toward B per market type once contracts or escrow primitives exist; anchors already public | closer to on-chain markets, but still operator escrow without contracts | path to B |

### 2.3 Recommendation for the first testnet alpha

**Model A, reserve-backed YAP ledger with a self-custody exit ("A-plus")**, with these YapChain-native elements:

1. **Native YAP only.** Every balance is testnet YAP in yip, backed 1:1 by YAP in the YapBet reserve address on
   YapChain. No points economy, no token, no conversion.
2. **User wallets for entry and exit.** Deposits are user-signed `Transfer`s from any wallet (CLI now, YapWallet
   later) to the reserve with the user's deposit code in the memo; withdrawals go to a user-registered address at
   any time (exit right from day one).
3. **Onboarding from YapChain's own supply.** Welcome grants come from testnet faucet YAP transferred on chain into
   YapBet's grant budget — real reserve-backed YAP, never issued by YapBet (§3).
4. **Public reserve and anchored logs.** The reserve address and its on-chain history are public; YapBet publishes
   signed reserve reports (§5.5); community logs are anchored on YapChain daily with `Burn{1 yip}` + memo (§6).
5. **Auto-sweep (C2) as a P2 option** after the alpha core works: "send my winnings to my wallet after each
   settlement".

Why not B for the alpha: it needs a transaction signer reachable from the browser for every prediction, which does
not exist and is not planned before YapWallet (M2.10); it publishes every stake, which defeats names-hidden markets
for anyone watching the chain; it still leaves open stakes in operator custody; and it multiplies reconciliation
work (late stakes, memo attribution, escrow nonce queue). B becomes worth re-evaluating when (a) an audited browser
or mobile signer with a payment-request format exists and (b) YapChain offers an escrow primitive or contracts.

Why not keep "H1 because it was chosen": the M0.3 H1 path put YAP at stage S2, after a points stage; here YAP is the
only currency from the first alpha, deposits and withdrawals exist from day one, grants are reserve-backed testnet
YAP, and anchoring moves into the alpha.

## 3. Funding and onboarding

| Option | Evaluation | Alpha |
|---|---|---|
| **YapLab faucet → user wallet** | the natural YapChain path; requires the user to have a wallet first; each new address costs the faucet 1 YAP (account creation); the faucet service does not exist yet (P-Lab) | supported: a user with faucet YAP deposits it |
| **Operator-funded welcome grant (internal)** | the operator moves faucet YAP on chain into the reserve (`grant budget`, part of operator equity) and credits each new user a fixed grant by an internal posting; no new address is created, no YAP is issued; the user can play before owning a wallet | **recommended default** |
| Community-funded allowances | an admin funds members' balances → member-to-member value transfer inside YapBet (custodial transfers, legal L12) and social pressure | **not in the alpha** |
| User wallet deposits | always available | yes |
| Fee funding | users pay their own deposit fees; withdrawal fees are deducted from the withdrawal; the operator pays anchor fees and grant-funding transfers from `operator_fees` | yes |
| Testnet account creation | a user's address is created by whoever funds it first (faucet or another wallet); YapBet's withdrawal to a never-funded address deducts the 1 YAP surcharge (shown before confirmation) | yes |
| **Zero-stake forecasts** | a member may record a probability without staking; scored on the forecasting board, no economic effect; lets members without YAP take part | **recommended** (reputation change, owner approval) |

**Grant defaults (proposal, D35):** 100 YAP once per user (not per community — community membership never creates or
moves YAP), only for users who joined through an invitation; a total alpha grant budget (e.g. 10 000 YAP) funded by
on-chain faucet transfers; grants are ordinary YAP (withdrawable — a non-withdrawable class would be a second
currency). Abuse prevention: invite-only accounts, one grant per verified email, per-community and per-inviter grant
caps (e.g. ≤ 20 grants per inviter), daily grant cap, budget exhaustion = "grants paused" (no overdraft), staff review
of anomalies; withdrawals of granted YAP follow the ordinary withdrawal limits (§4.4). Testnet YAP has no market
value, but it is transferable; whether that matters legally is open (§9).

**D20 resolved for the alpha:** YAP for grants and the operator fee float comes from the testnet faucet allocation
(genesis faucet account, later the YapLab faucet service), moved on chain into YapBet's reserve. Mainnet sourcing
stays open (outside the alpha).

## 4. Wallet experience (first alpha)

### 4.1 Principles

- **Application authentication ≠ transaction authorization.** Email login and passkeys authenticate to YapBet;
  they never sign YapChain transactions. YapBet never holds user signing keys. Users' YAP transactions are signed
  in their own wallet; YapBet's reserve transactions are signed by the gateway (§5).
- **No blockchain vocabulary before it is needed.** A new member sees "Your YAP: 100 (welcome grant)". Words like
  address, transaction and fee appear only on the deposit and withdrawal screens, with plain explanations.
- **Custody is stated plainly:** "YAP you keep in YapBet is held by YapBet on your behalf. You can send it to your
  own wallet at any time."

### 4.2 Signing interfaces available

| Interface | Status | Alpha role |
|---|---|---|
| YapChain CLI `yap network transfer` (with memo) | V | deposits by technical users; reference for wallet behaviour |
| YapWallet (desktop, C++23/Qt6 proposed) | P-Wallet (M2.10) | preferred deposit/withdrawal wallet once accepted |
| Browser signing in YapBet | ✗ — would need key storage in the browser and a JS/WASM YCS encoder | **excluded** (no app-held user keys without owner approval; no duplicate serialization) |
| External wallet connection protocol | ✗ | none |

Minimum wallet capability for YapBet: create a key and address; show the address; send a `Transfer` with a memo
(≥ 16 bytes) to a given address; persist and recover the signed transaction (SDK R1–R6); show balance and
transaction status. A payment-request format (address + amount + memo in one string or QR) would remove manual memo
entry; proposed as a YapWallet/SDK item (§7 of the dependency plan).

### 4.3 Deposits

1. The member opens "Add YAP" and sees the reserve address and **their deposit code** (random, 10 bytes, base32,
   rotatable; never derived from identity) with copy buttons and the exact CLI/YapWallet instructions.
2. The member sends any amount ≥ 0.01 YAP with the code as memo.
3. YapBet's chain watcher sees the transaction in a **final** block with result code 0 on its own full node,
   credits the member (posting keyed by `tx_id`) and shows it as "arrived". Before that, at most "on its way"
   without a balance change.
4. Deposits with an unknown, revoked or missing code go to suspense: attributed to a member only if they come from
   that member's verified withdrawal address; otherwise returned to the sender on request (fee deducted) or kept in
   suspense (shown in the reserve report).

### 4.4 Withdrawals and addresses

- A member registers a withdrawal address (Bech32m `tyap1…`, network HRP checked). **Ownership**: verified when a
  deposit from that address arrives (no message signing exists). This does not defend against a full account
  takeover (the attacker can deposit from their own address); step-up, a security hold after email changes, limits
  and staff review address that residual. An unverified address may be used after step-up
  re-authentication and a 24 h cooling-off; a verified one after step-up only.
- Withdrawal: amount, fee preview (0.001 YAP, + 1 YAP burned if the address has never been used on YapChain),
  net amount, confirmation; funds move to `pending_withdrawal` at request time; the gateway pays it (§5);
  the member sees `requested → sent → final` with the transaction id and a link to the explorer interface.
- Limits (proposal): per user 1 000 YAP/day, hot reserve cap, manual review above a threshold; limits are enforced by
  the gateway independently of the application (A11).

### 4.5 Recovery, lost keys, multiple devices

- YapBet account recovery is email-based (D5) and cannot recover wallet keys. YapChain has no mnemonic or key
  rotation: **a lost wallet key loses the YAP in that wallet**. YAP held *in YapBet* stays recoverable: the member
  registers a new withdrawal address (step-up + 24 h cooling-off).
- Wallet backup is the wallet's job (encrypted keystore file; YapWallet backup flow); YapBet shows a reminder before
  the first withdrawal.
- Multiple devices: YapBet sessions are per device; wallets are independent; nothing in YapBet depends on which
  device signed a deposit.

## 5. Chain gateway and transaction lifecycle

### 5.1 Boundary

A separate **chain gateway** process (own OS user, own config, the only holder of the reserve and anchor keys),
talking to the YapBet database through a narrow set of tables (intents in, results out) and to **YapBet's own
YapChain full node** (no third-party RPC for credits or payouts). The application never signs.

| Implementation option | Pros | Cons | Use |
|---|---|---|---|
| Re-implement YCS encoding and signing in Python | no external process | duplicates protocol serialization and validation; drifts from the audited code | **rejected** |
| Python binding to the C++ SDK | in-process, typed | SDK not built yet; no binding planned; native build in the Python image | candidate after M2.8.5 (cross-project proposal) |
| **CLI bridge** (`yap network …` as subprocess: offline signing with explicit nonce, fee, expiry; `send`; `tx`; queries) | exists and is accepted; already implements fee limits, chain-id checks, ambiguous-outcome reporting | process per call; text/JSON parsing; internal ABCI queries not yet a public contract | **alpha phase 1** |
| Small C++ gateway service on the SDK (local socket) | reuses SDK, long-lived, strongest typing | needs the SDK | **target after M2.8.5** |

The gateway's contract to the application is the same in all options (intent table, §5.2), so the bridge can be
replaced without touching YapBet.

### 5.2 Lifecycle (obligation-level exactly-once)

Builds on M0.2 §2 and M0.3 accounting §6, and on YapChain SDK requirements R1–R6.

| Step | Rule |
|---|---|
| Network identity | at start and before every signing: expected `chain_id` and genesis hash from config compared with the node (`status`, `/chain`); mismatch → refuse and alert |
| Obligation | each withdrawal, grant-funding move, sweep or anchor is an **obligation** row with a unique key; amounts fixed |
| Intent | one intent per obligation; `(sender, nonce)` is allocated **once**, sequentially per gateway-owned sender, in the same database transaction as the first signed attempt (no committed nonce without signed bytes, so a cancellation can never leave a nonce hole); the nonce of an obligation cancelled after a non-execution proof is re-bound to the sender's next obligation |
| Signing | under the obligation's row lock (the lock a cancellation takes); via the bridge with explicit `--nonce --fee --expires` (expiry from the node's latest block time + TTL ≤ 1 h); fee = `min_fee` (+ creation surcharge if the recipient does not exist at signing), never above the gateway ceiling or `max_fee`; the signed binary file is decoded by a read-only verification decoder and every field compared with the obligation — a mismatch destroys the bytes before anything is stored or sent |
| Persist | exact signed bytes, `yap_tx_id` and `cometbft_tx_hash` (both derived from the bytes), sender, nonce, expiry, chain id committed, then appended to the gateway's journal (fsync) **before** the first broadcast |
| Broadcast | identical bytes, repeatedly while pending, each time only after re-checking under the obligation lock that no cancellation was requested; "already known"/"already executed" are not errors |
| Cancellation | member cancel, staff rejection, address revocation or an unsignable fee set the obligation's cancel state under its row lock: `CANCELLED` (funds released) only if nothing was signed or every attempt is proven not executed; otherwise `CANCEL_REQUESTED` (stop broadcasting) until the proof (→ released) or the execution (→ completes; the member is told). Timeouts, expiry by the clock, missing answers, CLI "unknown" or CheckTx `ERR_EXPIRED` never release funds ([state machines §11.2–§11.3](../spec/domain-state-machines.md#112-withdrawal)) |
| Final execution | `executed(sender, nonce) = tx_id` with code 0 on the own node → obligation fulfilled, ledger posting (once); code ≠ 0 in a block is not final while the window is open (same bytes may still execute) |
| Ambiguous outcome | timeout, lost response, empty index → **unknown**, never "failed"; keep checking with the same `tx_id` |
| Non-execution | only by proof: a final block with `T > expires_at_ms` and trusted `nonce(sender) ≤ n` (a mempool/CheckTx `ERR_EXPIRED` is not a proof) |
| Replacement | allowed only after a non-execution proof, **with the same nonce** (re-sign the same obligation with a fresh window); a new nonce for the same obligation is never used while any earlier attempt could execute |
| Superseded | `nonce(sender) > n` and our `tx_id` not executed ⇒ a foreign transaction used the nonce ⇒ **halt the gateway** (key compromise or out-of-band signing) |
| Reconciliation | continuous: on-chain reserve balance and nonce vs the ledger (§5.4); every reserve transaction on chain must map to exactly one obligation, and every fulfilled obligation to exactly one executed transaction |
| Chain stall | play continues (stakes are internal); deposits stay "on its way", withdrawals "sent, waiting for the network"; anchors queue; alerts after 15 min without blocks |
| Gateway or app crash | restart first reconciles the journal with the database (journals committed attempts not yet journaled; re-imports journal entries missing from a restored database as potentially executable), then resumes at the recorded step; nothing is re-signed without a non-execution proof |

**Deposit detection.** The watcher follows final blocks on the own full node from a persisted cursor, decodes each
transaction to the reserve address, and records `(tx_id, height, sender, amount, memo, code)`. Only code 0 in a
committed block credits; duplicate observations are one credit (`UNIQUE(tx_id)`). A second, independent node is
consulted for deposits above a threshold. YapScan may help users and staff *find* transactions; its answers never
authorize a credit or payout.

### 5.3 Reserve topology (alpha)

One **hot reserve** address (deposits in, withdrawals out, cap configured), one **cold reserve** address (manual
top-ups of the hot reserve; key offline), one **anchor** address (Burn anchors; small float), one **grant-funding**
source (the faucet, outside YapBet). Creating each YapBet address costs 1 YAP once (account creation).

### 5.4 Reserve identity and solvency

See [accounting invariants](../spec/accounting-invariants.md). In short, at every reconciliation point:
`hot + cold + anchor (on chain) = Σ member + Σ escrow (markets, challenges) + Σ pending withdrawals + suspense +
operator fees + operator equity (incl. grant budget and unclaimed)`; in the ledger the on-chain total is mirrored as
−(`chain_reserve` + `network_fees`) (`chain_reserve ≤ 0`, `network_fees ≥ 0`, derivation in accounting §9.2). The
cut reads all reserve addresses at one reported height (no historical queries exist) and classifies the run
`PASS`, `INCONCLUSIVE` (no consistent cut, or executed transactions not yet posted/observed — bounded using the
nonces), `SHORTFALL` (less on chain than anything pending can explain, or a foreign outbound transaction) or
`SURPLUS`; a shortfall, or 6 runs / 60 min without a `PASS`, freezes withdrawals, settlement and new exposure. Inflows
from the faucet with an unknown memo go to suspense.
Restoring the database from a backup requires the gateway's append-only intent journal (kept outside the database)
so that no signed transaction is forgotten.
A public reserve balance or a Merkle root of liabilities alone is **not** proof of solvency: the operator can omit
liabilities, double-count the reserve across services, or hide pending obligations. Members can check that their
own balance is included (signed balance statements, §5.5); nobody outside can check completeness.

### 5.5 Reserve reports

Daily signed report: reserve addresses and balances at a stated height, total liabilities by category, a commitment
to per-user balances (members receive an inclusion proof for their own line), and differences explained. It shows
consistency claims by the operator, not solvency proof.

## 6. Verifiable markets with YapChain

| Mechanism | Provides | Does not provide | Alpha |
|---|---|---|---|
| Operator-signed receipts | non-repudiable evidence of what the operator accepted, per member | prevention of equivocation or omission; truth | **P0** (unchanged) |
| Per-community hash-chained log + signed heads | ordering and tamper evidence against heads a member holds | detection for members who never compare | **P0** (unchanged) |
| **Periodic community-log anchors** (daily `Burn{1 yip}` + 43-byte memo with a root over all community heads) | a public "existed no later than block time" reference; forks detectable against it | ordering inside a day; completeness; truth; lower time bounds | **P1 — in the alpha** (≈ 0.365 YAP/year + 1 YAP account creation) |
| Critical market checkpoints (K1–K4) | ordering guarantees per market transition | — costs per market, blocks markets during chain stalls, reveals per-market timing | **P2 / deferred**: stakes are internal, so checkpoints would protect ordering claims, not funds |
| Actual on-chain economic transactions (deposits, grants funding, withdrawals) | public, final evidence that YAP entered or left YapBet, with amounts and times | anything about stakes, outcomes or settlements inside YapBet | **P0** |

Blockchain commitments never prove event truth, completeness or operator honesty.

### 6.1 D46 resolved: names-hidden metadata

| Leak | Resolution |
|---|---|
| Exact prediction count (`tree_size`) | the names-hidden prediction set — and, for the same reason, the names-hidden payout tree and the reserve-report balance tree — is **padded to the next power of two (minimum 8)** with dummy leaves `H(tag_dummy, salt_i)` from a per-market salt; `tree_size` reveals only the bucket |
| Revision count | revisions are leaves in the same padded set ⇒ hidden within the bucket |
| Proof depth | equals log₂(padded size) ⇒ reveals only the bucket |
| Leaf indices | leaves (real and dummy) sorted by leaf hash ⇒ the index is pseudo-random |
| Sequence numbers | `seq` null in names-hidden leaves and receipts (already in M0.5) |
| Payout ordering | payout lines in the output tree sorted by line hash; the member's own line omits `first_seq` (the residual tie-break is applied by the operator and recorded only in the commitment) |
| Repeated exports | exports are deterministic for a given state; an export before close contains only the member's own receipts (no counts); after close the padded root and bucket only |
| Small-community collusion | not preventable (k − 1 colluders learn the k-th); documented, unchanged |
| Timing metadata | receipts are private; aggregates batched every 30 min; no per-prediction log entries |
| Public transaction linkage | stakes never touch the chain (Model A); deposits and withdrawals are not tied to markets; guidance: deposits are not market-specific; the chain still shows when an address deposits or withdraws |

Names hidden is not cryptographic anonymity.

## 7. Consequences for the specification

| Area | Classification |
|---|---|
| Markets, predictions, challenges, resolution, disputes, settlement arithmetic, reputation boards, receipts, community logs, names-hidden rules, auth, moderation | **retained**, units change to yip |
| Points allowance, issuance account, points per community (D24), "no YAP" requirements (REQ-B1/B2), S0 stage | **removed** |
| Balances | **modified**: one YAP balance per user (global), community reputation separate |
| Deposits, withdrawals, addresses, grants, chain gateway, intents, watcher, reserve reconciliation and reports, anchors, D46 padding, zero-stake forecasts | **new** |
| Critical checkpoints, auto-sweep, Model B, browser signing | **deferred** |

Details: [M0.5.1 report](../research/m0.5.1-yapchain-first-report.md); dependencies:
[ecosystem dependencies](../plans/ecosystem-dependencies.md).
