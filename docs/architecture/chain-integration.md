# YapChain Integration Architecture

> **Superseded in part by the [YapChain-first architecture](yapchain-first.md) (M0.5.1, 2026-12-02):** the staged path S0–S4 (points first, YAP from S2) and the H1 recommendation are superseded for the MVP: YAP, deposits, withdrawals and daily anchors are part of the first testnet alpha (Model A).

Status: **ACCEPTED (M0.3, 2026-12-01)** — D3 approved with the constraints in §5; stages revised at acceptance. Supersedes the M0.1 exploration
[chain-integration-concepts.md](chain-integration-concepts.md) (kept for history). I3 (operator-held user keys)
is excluded.

## 1. Inspected YapChain state

Repository YapChain (local checkout), commit **`d56e2d7`** (2026-12-01, during M2.8.4e acceptance). `docs/`
and `src/` are identical to `df26e31`, the commit M0.2 used. YapChain was read only; no tests were run against it.

| # | Fact | Source |
|---|---|---|
| Y1 | Executable operations: `Transfer{to, amount}` and `Burn{amount}`. `ClaimAchievement` decodes but returns `ERR_UNSUPPORTED` at T7 ("until M3"). No escrow, contracts, multisig user accounts, batch transfers or fee sponsorship. | `src/state/validation.cpp`; protocol.md §6.1, §15 |
| Y2 | Stateless checks S1–S11: memo ≤ `max_memo_bytes` (testnet-2: **128 B**) (S5); `Transfer` needs `amount ≥ 1` and `to ≠ sender`; `Burn` needs `amount ≥ 1` (S8, S9). **A memo can only ride on a real transfer or burn**: the cheapest anchor is `Burn{1 yip}` with fee 1 000 yip. | protocol.md §6.2; `src/tx/stateless.cpp` |
| Y3 | Fees: `min_fee` 1 000 yip; account-creation surcharge 1 YAP inside the signed fee when a transfer creates the recipient; the sender pays; no priority by fee. | protocol.md §6.5; testnet-2 genesis vector |
| Y4 | Nonces sequential per sender; a (sender, nonce) is consumed by at most one successful tx. Validity window `[expires_at_ms − 1 h, expires_at_ms]` in consensus time. | protocol.md §6.4 |
| Y5 | Non-execution is provable only by a final block with `T > expires_at_ms` and `nonce(sender) ≤ n` from trusted, consistent state; an empty RPC/index answer is not proof. | protocol.md §6.4; `docs/cli-network.md` "История транзакций" |
| Y6 | Query interface (internal until the M2.8.5 contract): ABCI `/chain`, `/params`, `/account/<addr>` (balance, nonce, exists), `/tx/<tx_id>` (inclusions, codes, executed), `/executed/<addr>/<nonce>`. **No proofs** (`ProofUnsupported`), **no per-address history**, **no transaction contents** — memos and transfers must be read from CometBFT RPC (`block`, `tx` with the `kv` indexer, default on). | `src/abci/application.cpp`; operations.md |
| Y7 | Block production: on demand plus 5-minute heartbeat; a first tx after idle was included in 0.25–0.26 s in M2.8.4c measurements. Finality is BFT (no reorgs). Liveness needs > 2/3 of voting power; with 4 equal validators, 2 down halts the chain. No confirmation time is guaranteed. | M2.8.4c report; threat-model.md §3 |
| Y8 | Mempool is memory-only; a restarted node loses accepted-but-unexecuted txs. Clients must persist signed bytes and resubmit identically; never auto-replace with a new nonce. | M2.8.5 SDK requirements R1–R6 |
| Y9 | Accounts cannot rotate keys; addresses are `H_tag("YAP/addr/v1", 0x00‖pubkey)` in Bech32m `tyap1…`; accounts are never deleted. | protocol.md §5.3, §7.4 |
| Y10 | SDK: planned for M2.8.5 (C++23, wallet consumers, no Qt/LMDB/CometBFT dependency). Not available. No JavaScript/WASM SDK is planned. | YapChain roadmap; m2.8.5 plan |
| Y11 | Storage per tx on a node: ≈ 1.3 KB CometBFT + ≈ 0.32 KB yapd; idle ≈ 1.25 MB/day at the 5-minute heartbeat; CometBFT RSS 57–108 MiB, yapd 8–10 MiB. | M2.8.2 §10, M2.8.4c §7 |
| Y12 | Web Crypto Ed25519 reproduces YapChain v2 signatures, account ids and tx ids (4/4 vectors). | [feasibility F1](../../research/feasibility/webcrypto-ed25519/README.md) |

## 2. Candidates

| ID | Description |
|---|---|
| **I0** | Off-chain points. No chain. |
| **I1** | External user-controlled wallet (YapWallet) sends each stake to a shared escrow; operator pays out on chain. |
| **I2** | Reserve-backed internal ledger in YAP. Operator holds the reserve; play is off chain. |
| **I4** | Embedded user-controlled wallet in the YapBet web app; each stake is a user-signed transfer to escrow; payouts on chain. |
| **H1** | **I2 + self-custody exit:** play on the reserve-backed ledger; members may deposit from and withdraw to *their own* addresses (YapWallet first, an embedded wallet optional later). |
| **H2** | I2 for play, plus per-market on-chain *stake proofs* by I4 users — rejected below (adds I4's costs without removing I2's custody). |

## 3. Evaluation

Ratings: ✔ good · ◐ acceptable with work · ✘ poor. Figures use testnet-2 constants (mainnet economics are open).

| Criterion | I0 | I1 | I2 | I4 | H1 |
|---|---|---|---|---|---|
| **First-use onboarding** | ✔ login only | ✘ install desktop YapWallet, obtain YAP, copy payment details per stake (no wallet-connect protocol exists) | ✔ login only | ◐ login + key created silently; recovery setup before meaningful balance | ✔ login only; wallet only to exit |
| **Custody / trust boundary** | operator controls points (worthless) | operator holds open stakes in escrow | operator holds all YAP balances | operator holds open stakes; user holds idle funds; **frontend code is trusted with the key** | operator holds play balances; user can move YAP out at will |
| **User control of idle balances** | n/a | ✔ | ✘ | ✔ (if key storage is sound) | ◐ by withdrawing |
| **Escrow exposure** | none | Σ open stakes (+ owed) | everything deposited/allocated | Σ open stakes (+ owed) | everything held in YapBet, reduced by withdrawals; hot-wallet cap limits theft |
| **Operator solvency** | n/a | escrow balance public; per-market split trusted | reserve public; liabilities via inclusion only | as I1 | as I2, plus exit right makes insolvency visible fast |
| **Fee accounting** | none | staker 0.001 YAP per stake; operator float pays payouts/refunds (P-1) | none per stake; anchors and withdrawals only | as I1 | as I2 |
| **Account-creation surcharge** | none | per member when first funded (1.001 YAP) | none until a withdrawal to a new address | **mandatory per member** (1.001 YAP; no sponsorship) | only for withdrawals to new addresses (deducted) |
| **Deposits / withdrawals** | none | every stake is a deposit; every payout a withdrawal | from operator equity only (no exit) | as I1 | attributed deposits (memo code) and outbox withdrawals |
| **Tx volume (10-member community, 3 markets/week, ~5 stakes each)** | 0 | ≈ 15 stakes + ≈ 10 payouts/refunds per week ≈ 1 300/year | ≈ 1 anchor/day total ≈ 365/year for all communities | as I1 | anchors + a few deposits/withdrawals per member per year |
| **Recovery after failures** | DB restore | outbox for every payout; head-of-line blocking; late-included stakes need refunds | DB restore + reserve reconciliation | as I1 + lost user keys | DB restore + outbox for withdrawals only |
| **Privacy leakage** | none on chain | **every stake public**: address, amount, time → defeats Hidden Identity mode toward observers and members who correlate | aggregates only | as I1 | aggregates; deposits/withdrawals public |
| **Operational complexity** | low | high | moderate | highest | moderate |
| **Security requirements** | app security | escrow hot key, outbox | reserve hot/cold keys, reconciliation | escrow key + client key storage, XSS/supply-chain hardening, recovery | reserve keys + withdrawal step-up |
| **Dependency on unfinished SDK** | none | M2.8.5 SDK + M2.10 YapWallet | M2.8.5 SDK (server side) + M2.9 interfaces | M2.8.5 + a **browser** YCS encoder (not planned) | server SDK; YapWallet for exit |
| **Actual Web3 benefit** | none | per-stake public audit; self-custody | small: public reserve balance, anchors | self-custody; per-stake audit | self-custody **exit right**, public reserve, anchors; play stays private |

Notes:
- Per-stake fees matter at small stakes: 0.001 YAP is 19 % of a 0.01-YAP stake and 1.9 % of 0.1 YAP (M0.2 *E17*).
- I1 and I4 put every stake on a public ledger. The [privacy model](privacy-model.md) shows this makes
  Hidden Identity markets meaningless toward chain observers, and in a 5-person community toward members too.
- I4's honest security baseline is "a web page holds a signing key": see [wallet design](wallet-design.md).

## 4. Why not the other candidates as the production direction

- **I1** requires every member to run a desktop wallet and paste payment details for each prediction. It fails
  the M0.1 onboarding principle (P3) and the alpha hypothesis H2 before it starts.
- **I4** is technically feasible (F1) but makes every stake public, costs 1.001 YAP per member up front, puts
  every payout through an on-chain queue, and makes YapBet responsible for key storage and recovery in a web
  page. Its unique benefit — self-custody *during* play — matters little for play money that cannot be
  redeemed, and H1 offers self-custody of idle funds at a fraction of the cost.
- **I2 alone** gives the best experience but no exit: users must trust the operator with balances forever.
- **H2** combines I4's costs with I2's custody.

## 5. Recommendation and staged path

**Production direction (D3, approved by the owner 2026-12-01 with the constraints below): H1 — reserve-backed
internal ledger for play, with a self-custody exit (deposit from / withdraw to user-controlled addresses), public
reserve and periodic public anchoring of the evidence log.** It is honestly custodial during play, and says so.

Owner constraints recorded at M0.3 acceptance:

1. **No user-facing YAP liability before a working withdrawal mechanism exists.** A member never sees a YAP balance
   as theirs unless they can move it to their own address. YAP play balances, deposits and withdrawals are
   therefore introduced **together** in S2; there is no "YAP without exit" stage.
2. **Points are never migrated or converted** to YAP, in any stage.
3. **Wallet-native integration remains a possible future alternative** (§5.3), not a rejected long-term
   direction. M0.3 only found it unsuitable as the *first* production step.

| Stage | Trigger | Chain use | User-visible change | Not migrated |
|---|---|---|---|---|
| **S0** | now (D4) | none | points communities; signed receipts; verification page | — |
| **S1** | M2.8.5 SDK available + own full node; anchor float (D20) | periodic anchor: `Burn{1 yip}` with memo = root of all community log heads (daily) | "Recorded publicly on YapChain" on the verification page | — |
| **S2** | S1 running; a working withdrawal path (YapWallet M2.10 or any wallet that can show an address and send a transfer with a memo); a deposit-attribution source (§6.1); D18, D20, D27 | reserve; attributed deposits; outbox withdrawals | YAP communities **with** "Add YAP from my wallet" and "Move YAP to my wallet" from the first day a YAP balance is shown | **points balances are not converted**; points communities stay as they are |
| **S3** | S2 in use and evidence of friction | no new per-play use; automation of deposit/withdrawal handling; candidate critical market checkpoints ([verifiable markets §3.2](verifiable-markets.md#32-periodic-anchors-vs-critical-market-checkpoints)) | improved wallet UX: payment requests or deep links (if YapWallet offers them), saved addresses, clearer pending/final states, notifications | — |
| **S4** (research, optional) | evidence that users want it | research into more decentralized mechanisms: wallet-native or embedded custody (§5.3), per-stake proofs, member witness cosigning | — | — |

Each stage is independently useful and can stop. S1 needs no custody at all and is the cheapest way to learn
whether public verifiability matters to users (alpha hypothesis H7).

If S2's YAP allowances are funded from `operator_equity` (D20 open), allowance YAP becomes withdrawable from the
first day, i.e. YapBet effectively distributes YAP. That is an economic decision for the owner (D20), not an
architectural one.

### 5.1 Reserve design (S2)

- **Two keys:** a *hot* reserve address used by the gateway for withdrawals, holding at most a configured float
  (proposal: ≤ 5 % of liabilities or a fixed cap); a *cold* reserve address whose key is kept offline and used
  manually to top up the hot address. Solvency checks use the sum of both.
- **One shared deposit address** (the hot address). Attribution by a per-user **deposit code in the memo**;
  deposits without a valid code go to `suspense_deposit` and can be returned to their sender on request.
  Per-user deposit addresses are rejected (1 YAP each, key management, sweeps).
- **Anchoring key** separate from reserve keys, holding only enough YAP for anchors: 1 001 yip per anchor,
  ≈ 0.365 YAP/year at one per day, plus a one-time 1.001 YAP network fee to create the account (testnet-2;
  [verifiable markets §3.3](verifiable-markets.md#33-anchoring-cost-testnet-2-parameters)).
- Details: [accounting and settlement](accounting-and-settlement.md).

### 5.2 What the chain guarantees under H1 — and what it does not

| Guaranteed by YapChain | Not guaranteed (operator trust remains) |
|---|---|
| Reserve balance and every deposit/withdrawal are public and final | That internal balances add up to the reserve (liabilities are inclusion-checkable only) |
| Anchored roots existed no later than their block time | That anchored data is complete, ordered as claimed within the anchor period, or matches what each member saw, unless members check |
| A given signed transaction executes at most once, and at most one transaction executes per (sender, nonce) | That an economic obligation (a withdrawal) is fulfilled at most once across *different* nonces or senders — that is the operator's obligation protocol ([accounting §6.3](accounting-and-settlement.md#63-transaction-level-vs-obligation-level-guarantees)) |
| — | That the operator processes withdrawals promptly |
| Supply of YAP cannot be inflated by YapBet | That points or YAP play balances were not credited without backing (detectable only by reconciliation of published totals) |

### 5.3 Wallet-native integration as a future alternative

Wallet-native designs (I1 external wallet per stake, I4 embedded user-held key, or a successor) stay on the table
for a later decision. M0.3 identified what would have to be true for them to be preferable to H1:

| Condition | Why it matters | Where it would come from |
|---|---|---|
| A supported client library (browser/mobile) for YapChain encoding and signing, validated against the vectors | YapBet must not re-implement encoding (§6) | YapChain/YapWallet roadmap (not planned today) |
| A wallet-connect or payment-request protocol | removes copy-paste per stake (I1) | YapWallet (M2.10+) |
| Recovery that users actually complete; or key rotation on chain | accounts cannot rotate keys (Y9) | YapWallet design; YapChain protocol (owner) |
| Acceptable on-chain privacy for stakes, or users who accept public stakes | every stake is public under I1/I4 | product evidence (H7) or new protocol features |
| Fees and account creation that are small relative to stakes, or fee sponsorship | 1.001 YAP per member and 0.001 YAP per stake (Y3) | mainnet economics (YapChain, open) |
| An escrow primitive or a trusted-but-auditable escrow the community accepts | v2 has no escrow (Y1) | YapChain protocol (owner); not requested here |

None of these is requested from YapChain by this document. If several become true, a wallet-native mode can be
added beside H1 for communities that want it; points communities are unaffected.

## 6. SDK and interface dependencies

| Need (stage) | SDK / interface item | Status |
|---|---|---|
| Build and sign `Burn` and `Transfer` with memo (S1, S2) | tx encoding and signing | M2.8.5 (planned) |
| Persist signed bytes, resubmit identically, look up by original tx_id, accepted vs executed, expired vs superseded (S1, S2) | submission and recovery R1–R6 | M2.8.5 requirements |
| `/executed/<addr>/<nonce>` and non-execution proof inputs (S1, S2) | history query, chain time | internal today; public contract M2.8.5 |
| Account balance and nonce (S1, S2) | `/account/<addr>` | internal today |
| Incoming transfers to the reserve with memo (S2) | per-address history with tx contents | **missing**: §6.1 |
| Chain identity (chain_id, genesis hash) to refuse wrong networks (all) | `/chain` | internal today |
| Server-side keystore | SDK keystore | M2.8.5 |
| Browser YCS encoder (S4 only) | — | **not planned**; would need a JS port or WASM build validated against vectors |

### 6.1 Incoming-transfer history for deposit attribution

Deposit attribution (S2) needs "every final transfer to the reserve address, with memo and result code". YapChain's
ABCI has no per-address history (Y6). Options:

| Option | How | Trust | Status | Assessment |
|---|---|---|---|---|
| **A. Own-node block scan** | read every block from the operator's own full node (CometBFT `block`, `block_results`; or `tx_search` with the `kv` indexer), decode transfers, filter by recipient; persisted height cursor; idempotent by tx_id | own node (trusted for reads) | possible today with CometBFT RPC; decoding must use the YapChain SDK | **baseline**; small chain volume makes a full scan cheap |
| **B. YapScan as history provider** | query YapScan (M2.9) for transfers to the reserve address | an indexer operated by YapChain or a third party; adds a component that can lag, miss or misreport | **not started**; stack, API and integration contract undecided | useful for **discovery and display** (faster lookup, links for members); evaluate when its contract exists |
| **C. YapChain interface** | a per-address history query in the node interface | node | **D21 deferred** until the SDK and explorer integration contracts are reviewed; nothing is requested | — |

**Rule for critical decisions:** an indexer alone never decides a credit, a withdrawal's finality or a
non-execution claim. Whatever source *discovers* a deposit, YapBet credits it only after confirming on its own
node that the transaction is in a final block with result code 0 (`/tx/<tx_id>`), to the reserve address, with
the amount and memo decoded from the block. Withdrawal finality and non-execution use only the protocol rules
(Y5) against the own node (and a second node for large amounts). A missing indexer entry is never evidence that
a transfer did not happen; the own-node cursor scan remains the completeness check. YapScan can therefore be
added as an accelerator without becoming a trust dependency.

## 7. Open questions for the owner

- **D20 (open):** source of the YAP used for S2 allowances, the anchor float and the operator's fee float
  (faucet, treasury grant, owner).
- **D21 (deferred):** whether to ask YapChain for an incoming-transfer interface — revisited after the M2.8.5 SDK
  and YapScan integration contracts are reviewed.
- D27: whether S2 YAP communities start as fresh communities or as new seasons of existing points communities.
- D18: hot-wallet cap and withdrawal limits.
