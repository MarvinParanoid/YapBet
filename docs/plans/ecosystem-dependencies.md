# Ecosystem Dependencies (YapBet ↔ YapChain, SDK, YapWallet, YapScan, YapLab)

Status: **PROPOSED (M0.5.1); updated for the beta-first decision D59 (2026-12-02)**: the first closed YapBet beta needs only the minimum below; full YapWallet GUI, YapScan explorer and comprehensive YapLab tooling are deferred until after it. YapBet's dependencies on the other YapChain ecosystem projects for the
YapChain-first MVP ([architecture](../architecture/yapchain-first.md), Model A). Facts are from the local YapChain
repository at `d56e2d7` (read only). **No other repository or roadmap is changed by this document**; the
cross-project items in §3 are proposals for the owner.

Columns: **Status** — V implemented and accepted · I implemented, acceptance in progress · P planned (milestone) ·
✗ missing. **Blocks** — the first YapBet milestone that cannot be accepted without it (names from the
[M1 roadmap](../spec/m1-roadmap.md); "E2E" = M1.4, the first end-to-end slice on a real testnet (the same slice runs
earlier on a localnet in M1.3, which needs only E1–E7, E9, E16); "Alpha" = closed-alpha readiness, M1.12).
**Adapter** — whether YapBet development can proceed against an isolated test adapter (an in-process fake that
implements the gateway contract). **Real chain** — whether acceptance requires a real YapChain network.

## 1. Dependency matrix

| # | Provider | Required capability | Status | Minimum acceptable contract | Blocks | Adapter | Real chain |
|---|---|---|---|---|---|---|---|
| E1 | YapChain | Native `Transfer` with memo ≤ 128 B; integer yip; sequential nonces; consensus-time expiry; account-creation surcharge | V (protocol v2; M2.8.4e integration acceptance in progress) | protocol v2 rules as in `protocol.md` §6, frozen for the alpha network | E2E | yes | **yes** |
| E2 | YapChain | `Burn{amount ≥ 1}` with memo (anchors) | V | as E1 | Alpha (anchors are P1) | yes | yes |
| E3 | YapChain | Finality of committed blocks; result code per transaction | V | block result = final; code 0 = success | E2E | yes | yes |
| E4 | YapChain node | Account state query (balance, nonce, exists) at latest height | V (CometBFT RPC + ABCI) | stable query paths and response fields for the alpha network version | E2E | yes | yes |
| E5 | YapChain node | Execution lookup: `/tx/<tx_id>`, `/executed/<address>/<nonce>` | V as **internal** interface (ADR-0036) | documented, versioned query contract (planned M2.8.5) — YapBet may pin the internal one for the alpha with a version check | E2E (internal acceptable), Alpha (contract) | yes | yes |
| E6 | YapChain node | Block-by-height with full transactions and results (deposit watcher) | V (CometBFT RPC `block`, `block_results`, tx indexer) | stable fields; tx indexer enabled on YapBet's own node | E2E | yes | yes |
| E7 | YapChain node | Network identity: `chain_id`, genesis hash, protocol version | V (`/chain`, `status`) | as today; included in the M2.8.5 contract | E2E | yes | yes |
| E8 | YapChain | Running network reachable by alpha users' wallets and by YapBet's full node | ✗ (localnet only; "closed testnet" = YapChain M5, PROPOSED) | a testnet with ≥ 4 validators (owner-operated acceptable), published chain_id and genesis, an RPC endpoint for wallets, a reset/continuity policy | **Alpha** (E2E can use a localnet) | — | **yes** |
| E9 | YapChain CLI | Offline signing with explicit nonce/fee/expiry; `send` of stored bytes; `tx`/`wait`; `--json` output; fee limits; chain-id check | V (M2.6, M2.8.1a) | stable `--json` output and exit codes for the commands the gateway uses (a documented subset) | E2E (gateway phase 1) | yes | yes |
| E10 | YapChain SDK (C++23) | Address parsing; tx encoding/signing; keystore; submission and recovery R1–R6; fee limits | P (M2.8.5) | the same functions as E9 behind a library or local-service API; Python binding **not** required if a local gateway service exists | none for the alpha (CLI bridge suffices); later gateway phase 2 | yes | yes |
| E11 | YapLab / faucet | Testnet YAP for (a) YapBet's grant budget, (b) users who want YAP in their own wallets | genesis faucet account exists (team key); faucet service P (M2.11) | for (a): an owner-run transfer from the faucet account to YapBet's reserve (manual is acceptable); for (b): a rate-limited faucet endpoint or manual distribution | E2E needs (a) manually; Alpha needs (a); (b) is P1 | yes | yes |
| E12 | YapWallet | User-controlled wallet: create key/address, show address, send `Transfer` with memo, persist and recover signed transactions, show status | P (M2.10); YapChain CLI covers it for technical users today | minimal capability set above; a payment-request format (address + amount + memo) is desirable | E2E: CLI acceptable; Alpha: **YapWallet minimal or CLI** (owner decision D49) | yes (simulated wallet in tests) | yes |
| E13 | YapScan | Public view of a transaction by id and an address's history, linkable from YapBet | P (M2.9) | `tx/<id>` and `address/<addr>` pages or an equivalent documented API; never an authority for credits | E2E: "history visible through the available explorer interface" = YapChain CLI/RPC queries if YapScan is not ready; Alpha: P1 | yes | yes |
| E14 | YapChain | Message signing to prove address ownership off chain | ✗ | not required (ownership verified by a deposit from the address) | — (P2) | — | — |
| E15 | YapChain | Escrow primitives, contracts, fee sponsorship, account-key rotation, multisig user accounts | ✗ | not required for Model A | — (Model B / later) | — | — |
| E16 | YapChain | Pinned, reproducible node images or release artefacts for YapBet CI | local images only (`yapchain:local`, `yapchain-cometbft:local`); no publication | a pinned commit that YapBet CI can build, or published images (YapChain-side decision) | E2E (CI localnet) | — | yes (localnet) |
| E19 | YapChain | Timely consensus time on an idle chain (non-execution proofs need a block whose time is past the expiry) | V with a 5-minute heartbeat; observed in M1.2 that the first block after an idle period carries its predecessor's commit time, so a proof can take about two heartbeats | documented behaviour; YapBet waits and shows "waiting for the network" | — (UX latency only) | yes | yes |
| E17 | YapChain | Light client / verifiable RPC answers; historical state queries | ✗ (M2.8 checklist) | not required: YapBet trusts **its own full node** (and a second node for large deposits) | — | — | — |
| E18 | YapChain / YapScan | Per-address transaction history and account state at a past height | ✗ (only latest-height state; block scanning) | not required for YapBet's own operation (its watcher keeps its own index from its cursor); **desirable** so members and auditors can cheaply check a reserve report "at height h" and scan all anchors from the anchor address | — (P2; affects third-party verification cost) | — | — |
| — | YapBet | Chain gateway (CLI bridge), deposit watcher, reserve reconciliation, anchors, reserve reports | to be built (M1) | [YapChain-first §5](../architecture/yapchain-first.md#5-chain-gateway-and-transaction-lifecycle) | E2E | yes | yes |

## 1a. Minimum for the first closed beta (D59)

| Need | Satisfied by | Not required before the beta |
|---|---|---|
| Stable YapChain integration contracts | YapChain M2.8.4e acceptance + M2.8.5 read contract (or renewed owner acceptance of the pinned internal queries) | — |
| A wallet users control | the existing **YapChain CLI wallet**, with YapBet's written instructions for creating a key, backing it up, depositing with the deposit code and withdrawing to an own address | YapWallet GUI (E12) — not a prerequisite for the first closed beta (D49 amended at the M1.5 acceptance); deferred with YapScan until after it |
| Testnet YAP for grants and users | a **minimal faucet** (owner-operated transfers from the faucet allocation are acceptable) | comprehensive YapLab tooling (E11 service) |
| Transaction inspection | **CLI/RPC** (`yap network tx`, ABCI queries) with YapBet showing both identifiers | YapScan explorer (E13) |
| A reachable network | closed testnet (E8, YapChain M5) with published chain id/genesis, wallet RPC and a reset policy | — |
| Operations | node deployment, monitoring, backup and recovery tooling for YapBet's own full node and services | — |

## 2. Minimum wallet and explorer capabilities for YapBet

**Wallet (any of: YapChain CLI, YapWallet, a later browser wallet):**

1. create and back up a key (encrypted keystore);
2. show its `tyap1…` address;
3. send a `Transfer` of a chosen amount with a chosen memo (≥ 16 bytes) to a chosen address, with a fee preview that
   includes the account-creation surcharge when the recipient does not exist;
4. persist the exact signed bytes before broadcast, resubmit identical bytes, report "unknown" honestly
   (SDK R1–R6);
5. show balance and transaction status.

Not required: payment requests (desirable), message signing, mnemonic recovery, browser integration.

**Explorer (YapScan or any documented interface):** look up a transaction by id (height, time, sender, recipient,
amount, memo, result code) and an address's transactions. Used for display and support only.

## 3. Cross-project proposals (owner approval required; nothing is changed in other repositories)

| # | Proposal | Project / milestone | Why YapBet needs it |
|---|---|---|---|
| X1 | Freeze a documented, versioned read contract for account state, block/tx lookup and `/tx`, `/executed` queries | YapChain M2.8.5 | the gateway and watcher must not depend on an internal interface beyond the alpha |
| X2 | Document a stable `--json` schema and exit codes for `yap network` sign-offline / send / tx / query commands | YapChain M2.8.5 (or a small M2.8.x docs item) | gateway phase 1 uses the CLI as its signing and serialization bridge |
| X3 | A reachable closed testnet ("YapChain M5") with published chain_id, genesis, wallet RPC endpoint and a reset policy | YapChain M5 (before or alongside M2.9–M2.11) | the alpha must run on a real network reachable by users' wallets |
| X4 | Minimal YapWallet capability set (§2) and a payment-request URI (e.g. `yap:<address>?amount=<yip>&memo=<base32>`) | YapWallet M2.10 / SDK M2.8.5 | removes manual memo entry for deposits |
| X5 | Minimal YapScan pages/API: transaction by id, address history | YapScan M2.9 | members and staff can see deposits and withdrawals publicly |
| X6 | A rate-limited faucet endpoint, plus a documented manual procedure for funding application budgets | YapLab M2.11 | users without YAP; YapBet's grant budget |
| X7 | Pinned build/publish of node images for downstream CI | YapChain (CI/ops) | YapBet's localnet integration tests |
| X8 | (Later) Python binding or local gateway service on the SDK | YapChain SDK after M2.8.5 | replaces the CLI bridge without duplicating serialization |
| X9 | Historical account queries or a per-address history index | YapChain (M2.8 checklist item) or YapScan M2.9 | lets members verify reserve reports and anchors without trusting YapBet's data |
| X10 | SDK/contract candidates S-1…S-6 found by the pinned-interface verification (JSON output for offline signing, versioned read contract, `tx_id` lookup in the CLI, fee ceiling on signing/send, CheckTx-expiry documentation, a library decoder) | YapChain M2.8.5 | [YapChain interface at the pin §4](../spec/yapchain-pinned-interface.md#4-candidates-for-the-future-yapchain-public-sdk-and-integration-contract-m285) |

## 4. What can proceed now

- Everything in YapBet that does not touch the chain (communities, markets, challenges, resolution, settlement,
  reputation, receipts, logs) against the isolated test adapter.
- The gateway against a **YapChain localnet** built from the accepted YapChain commit (pin `093927a`), using the CLI
  bridge — on the developer machine, and in CI by building the images from source (needs read access to the YapChain
  repository, roadmap RM-3) until published images exist (X7).
- The E2E slice on a localnet: faucet transfer from the genesis faucet key (test key on the localnet), deposits with
  the CLI, grants, play, settlement, withdrawal, reconciliation, history through CLI/RPC.

Blocked: the first testnet slice M1.4 and alpha acceptance (X3 network, legal L1–L3/L5/L6, wallet choice D49), the public read contract (X1)
for anything beyond the pinned internal interface, YapScan-based history (X5).
