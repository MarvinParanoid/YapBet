# YapChain Integration Architecture

Status: **PROPOSED (M0.3)** — recommends D3 for owner approval. Supersedes the M0.1 exploration
[chain-integration-concepts.md](chain-integration-concepts.md) (kept for history). I3 (operator-held user keys)
is excluded.

## 1. Inspected YapChain state

Repository `/home/rofl/Projects/YapChain`, commit **`d56e2d7`** (2026-12-01, during M2.8.4e acceptance). `docs/`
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
| **Deposits / withdrawals** | none | every stake is a deposit; every payout a withdrawal | from operator equity only (S2) | as I1 | attributed deposits (memo code) and outbox withdrawals |
| **Tx volume (10-member community, 3 markets/week, ~5 stakes each)** | 0 | ≈ 15 stakes + ≈ 10 payouts/refunds per week ≈ 1 300/year | ≈ 1 anchor/day total ≈ 365/year for all communities | as I1 | anchors + a few deposits/withdrawals per member per year |
| **Recovery after failures** | DB restore | outbox for every payout; head-of-line blocking; late-included stakes need refunds | DB restore + reserve reconciliation | as I1 + lost user keys | DB restore + outbox for withdrawals only |
| **Privacy leakage** | none on chain | **every stake public**: address, amount, time → defeats Anonymous mode toward observers and members who correlate | aggregates only | as I1 | aggregates; deposits/withdrawals public |
| **Operational complexity** | low | high | moderate | highest | moderate |
| **Security requirements** | app security | escrow hot key, outbox | reserve hot/cold keys, reconciliation | escrow key + client key storage, XSS/supply-chain hardening, recovery | reserve keys + withdrawal step-up |
| **Dependency on unfinished SDK** | none | M2.8.5 SDK + M2.10 YapWallet | M2.8.5 SDK (server side) + M2.9 interfaces | M2.8.5 + a **browser** YCS encoder (not planned) | server SDK; YapWallet for exit |
| **Actual Web3 benefit** | none | per-stake public audit; self-custody | small: public reserve balance, anchors | self-custody; per-stake audit | self-custody **exit right**, public reserve, anchors; play stays private |

Notes:
- Per-stake fees matter at small stakes: 0.001 YAP is 19 % of a 0.01-YAP stake and 1.9 % of 0.1 YAP (M0.2 *E17*).
- I1 and I4 put every stake on a public ledger. The [privacy model](privacy-model.md) shows this makes
  Anonymous markets meaningless toward chain observers, and in a 5-person community toward members too.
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

**Recommended production direction (D3): H1 — reserve-backed internal ledger for play, with a self-custody exit
(deposit from / withdraw to user-controlled addresses), public reserve and periodic public anchoring of the
evidence log.** It is honestly custodial during play, and says so.

| Stage | Trigger | Chain use | User-visible change | Not migrated |
|---|---|---|---|---|
| **S0** | now (D4) | none | points communities; signed receipts; verification page | — |
| **S1** | M2.8.5 SDK available + own full node | `Burn{1 yip}` with memo = daily root of community log heads | "Recorded publicly on YapChain" on the verification page | — |
| **S2** | owner decides the source of YAP for allowances | none per play | new YAP communities (or seasons), allowances from `operator_equity` backed by the reserve | **points balances are not converted**; points communities stay as they are |
| **S3** | M2.10 YapWallet (or any wallet able to send a transfer with a memo) | attributed deposits, outbox withdrawals | "Move YAP to my wallet" / "Add YAP from my wallet" | — |
| **S4** (research, optional) | evidence that users want it | embedded wallet as an alternative exit address holder; per-stake proofs not planned | — | — |

Each stage is independently useful and can stop. S1 needs no custody at all and is the cheapest way to learn
whether public verifiability matters to users (alpha hypothesis H7).

### 5.1 Reserve design (S2–S3)

- **Two keys:** a *hot* reserve address used by the gateway for withdrawals, holding at most a configured float
  (proposal: ≤ 5 % of liabilities or a fixed cap); a *cold* reserve address whose key is kept offline and used
  manually to top up the hot address. Solvency checks use the sum of both.
- **One shared deposit address** (the hot address). Attribution by a per-user **deposit code in the memo**;
  deposits without a valid code go to `suspense_deposit` and can be returned to their sender on request.
  Per-user deposit addresses are rejected (1 YAP each, key management, sweeps).
- **Anchoring key** separate from reserve keys, holding only enough YAP for anchors (≈ 0.37 YAP/year at one per day).
- Details: [accounting and settlement](accounting-and-settlement.md).

### 5.2 What the chain guarantees under H1 — and what it does not

| Guaranteed by YapChain | Not guaranteed (operator trust remains) |
|---|---|
| Reserve balance and every deposit/withdrawal are public and final | That internal balances add up to the reserve (liabilities are inclusion-checkable only) |
| Anchored roots existed no later than their block time | That anchored data is complete, or matches what each member saw, unless members check |
| A withdrawal intent executes at most once per nonce | That the operator processes withdrawals promptly |
| Supply of YAP cannot be inflated by YapBet | That points or YAP play balances were not credited without backing (detectable only by reconciliation of published totals) |

## 6. SDK dependencies

| Need (stage) | SDK / interface item | Status |
|---|---|---|
| Build and sign `Burn` and `Transfer` with memo (S1, S3) | tx encoding and signing | M2.8.5 (planned) |
| Persist signed bytes, resubmit identically, look up by original tx_id, accepted vs executed, expired vs superseded (S1, S3) | submission and recovery R1–R6 | M2.8.5 requirements |
| `/executed/<addr>/<nonce>` and non-execution proof inputs (S1, S3) | history query, chain time | internal today; public contract M2.8.5 |
| Account balance and nonce (S1–S3) | `/account/<addr>` | internal today |
| Incoming transfers to the reserve with memo (S3) | per-address history with tx contents | **missing**: needs CometBFT RPC block scanning or YapScan (M2.9) |
| Chain identity (chain_id, genesis hash) to refuse wrong networks (all) | `/chain` | internal today |
| Server-side keystore | SDK keystore | M2.8.5 |
| Browser YCS encoder (S4 only) | — | **not planned**; would need a JS port or WASM build validated against vectors |

The per-address incoming-transfer history is the one real gap for H1; it should be raised with the YapChain
owner as an M2.8.5/M2.9 interface requirement (no roadmap change is made here).

## 7. Open questions for the owner

- Source of the YAP used for S2 allowances and the operator's fee float (faucet, treasury grant, owner).
- Whether S2 YAP communities start as fresh communities or as new seasons of existing points communities.
- Hot-wallet cap and withdrawal limits.
- Whether to ask YapChain for an incoming-transfers query in the M2.8.5/M2.9 interface.
