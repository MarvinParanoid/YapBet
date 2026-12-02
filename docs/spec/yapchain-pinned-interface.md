# YapChain Interface at the Pin (verified)

Status: **VERIFIED on a real localnet and ACCEPTED by the owner (item F, 2026-12-02)**. What the chain gateway may rely on, as
observed — not assumed — on YapChain at the accepted pin. Nothing in YapChain was modified; the pin was cloned
read-only and built with its own `docker/Dockerfile`.

| Item | Value |
|---|---|
| Pin | **`093927a40d64a2b3f3a22d7591e495cd203cdcec`** (YapChain `main`, M2.8.4d accepted; protocol v2) |
| Source | public repository `github.com/MarvinParanoid/YapChain` (no credentials needed to build it) |
| Images | built from the pin: `docker build -f docker/Dockerfile --target yapchain` / `--target cometbft` (base images pinned by digest, Ubuntu snapshot archive, dependency archives pinned by SHA-256) |
| Network | 4 validators + 1 non-validator full node, `scripts/ops/yapnode.py localnet --validators 4 --full-nodes 1`, `deploy/compose/localnet.yml` + `fullnode.yml` |
| Observed | chain id `yapbet-localnet-1`; RPC `node_info.version` reported as `0.39.0` (CometBFT's protocol-level version string; YapChain documents CometBFT v0.40.0) |

## 1. Verified semantics

| # | Topic | Observed behaviour | Consequence for YapBet |
|---|---|---|---|
| F1 | **Nonce** | `query account` returns `nonce` = the **next expected** nonce = number of successful transactions of the sender (0 for a fresh account). A transaction with nonce `n` can execute only when `nonce(sender) = n`; after it succeeds the nonce is `n + 1`. A gap (`n > nonce`) is rejected at CheckTx with `ERR_NONCE`; a reused `n < nonce` too. | the gateway allocates `n = next_nonce` per sender, persisted before signing; off-by-one: "nonce ≤ n" in the non-execution proof means the account has **not yet** used `n` |
| F2 | **Expiry** | the admission window is checked against **consensus time** of the including block. CheckTx at a node may reject with `ERR_EXPIRED` **before** any final block has `T > expires_at_ms` (observed: rejection while the latest block time was still 345 ms before the expiry). | a CheckTx `ERR_EXPIRED` (or any CLI "expired") is **not** a proof; only a final block with `T > expires_at_ms` counts |
| F3 | **Non-execution proof** | demonstrated: after a final block at height 8 with `last_block_time_ms` > `expires_at_ms`, `/executed/<sender>/<n>` returned `exists: false` and `nonce(sender) = n` (≤ n) ⇒ the transaction can never execute. On an idle chain a later block may take up to the heartbeat (≈ 5 min). **Observed (M1.2):** after an idle period the first new block carries its predecessor's commit time (BFT time), so its `last_block_time_ms` can still be ≤ `expires_at_ms`; a proof can therefore take up to about **two heartbeats** on an idle chain (the second new block is the first one later than the expiry). | proof = (`/chain.last_block_time_ms` > `expires_at_ms` at height H) ∧ (`nonce(sender)` at height ≥ H ≤ n) ∧ the attempt's `tx_id` not executed; all read from YapBet's own node |
| F4 | **Successful execution lookup** | ABCI `abci_query` path `/executed/<address>/<nonce>` → JSON `{sender, nonce, exists, tx_id, height, index}`: the **single** successful transaction for that pair. | authoritative "was it this transaction?" check; a different `tx_id` ⇒ superseded ⇒ `HALTED` |
| F5 | **Repeated failed inclusion** | ABCI `/tx/<tx_id>` → `{tx_id, inclusions: [{height, index, code, code_name}], executed}`: every inclusion with its result code; `executed` true only for code 0. A failed inclusion does not consume the nonce. | a non-zero code in a block is not final while the window is open; use `executed` / `/executed`, not the first inclusion  Not reproducible on an honest localnet (honest proposers drop failing transactions at PrepareProposal); a decided block **can** still contain a failing transaction (byzantine or misconfigured proposer, state change between proposal and execution — protocol §10), so the gateway never assumes it impossible; evidence: fake-chain byzantine-proposer model (M1.1). |
| F6 | **Superseded** | demonstrated: an unsent transaction signed with nonce 1 after another nonce-1 transaction executed: `/tx/<ours>` `inclusions: []`, `executed: false`; `/executed/<sender>/1` names the other `tx_id`. | foreign transaction on our nonce ⇒ halt signing for that sender |
| F7 | **Two identifiers** | YapChain `tx_id = H_tag("YAP/txid/v1", tx_bytes)` (64 lower-case hex) vs CometBFT `hash` = SHA-256(tx_bytes) (upper-case hex). `yap network tx` / `wait` take the **CometBFT hash**; given a `tx_id`, `network tx` exits **7** (not found) and `network wait` exits **8** (unknown) — never a result (re-verified by the M1.1 conformance suite). | store both per attempt; use `hash` with the CLI, `tx_id` with ABCI queries |
| F8 | **Identical-byte resubmission** | resending the same file after execution returned `status: finalized` with height and code (exit 0); resending while pending is harmless. | resubmission is safe and idempotent |
| F9 | **Genesis and network identity** | `network --json status`: `chain_id`, `chain_id_verified`; `network --json query chain` and ABCI `/chain`: `chain_id`, `genesis_hash`, `height`, `last_block_time_ms`. A wrong expected chain id fails with exit **10** before anything is signed or sent. | check `chain_id` + `genesis_hash` against configuration at start-up and before each signing |
| F10 | **Explicit fee selection** | offline `yap tx transfer --fee F --nonce N --expires E --chain-id C --memo M --out FILE` signs exactly what is given; **neither offline signing nor `network send` enforces a fee limit** (a 0.2 YAP fee was signed and accepted; `--max-fee` applies only to `network transfer/burn`, which build from node defaults). | the gateway enforces its own fee ceiling (`min_fee`, or `min_fee + account_creation_fee` for a creating transfer) before signing |
| F11 | **Account-creation fee** | parameters `min_fee` 1 000 yip, `account_creation_fee` 1 000 000 yip (`query params`). Per protocol §6.5 the surcharge is required iff the recipient does not exist **at execution**; if the recipient is created meanwhile, the whole signed fee is charged as an ordinary fee (no refund). Recipient existence: `query account` → `exists`. | sign `min_fee + creation` when the recipient is absent at signing; post the fee actually signed (WD-2/WD-3); a stale "absent" overpays at most 1 YAP; to be exercised in the M1.1 conformance suite |
| F12 | **Machine-readable output** | `yap network … --json`: one JSON object, u64 values as decimal strings, `trust: "unverified RPC answer"`; errors as text on stderr with exit codes (0 ok, 2 rejected, 6 network error — **definitely not sent** when the connection failed, 7 not found, 8 unknown, 9 executed with failure, 10 chain mismatch). `yap tx transfer` / `tx inspect` print `key: value` lines (no `--json`). ABCI answers are JSON in base64 `value`, with the answering `height`. | the bridge may read `network --json` answers, but the **signed binary file is the authoritative signing artifact**: the gateway never relies on human-readable stdout of `yap tx …` (§3, R-5) |
| F13 | **Recovery after restart** | with the full node stopped, `send` returned exit 6 (not sent); the identical bytes sent to a validator were accepted; after the full node restarted, resending returned `finalized`. | persisted bytes + identical resubmission recover from node restarts and lost mempools |
| F14 | **State queries** | account state only at the latest height; every answer carries its `height` (CLI `height`, ABCI `height`). No historical state. | a reconciliation cut reads all reserve addresses and accepts the cut only if every answer reports the same height ([accounting invariants](accounting-invariants.md)) |

## 2. Gaps (documented, not invented)

| Gap | Impact | Handling | Upstream request |
|---|---|---|---|
| `/tx`, `/executed`, `/chain` are an **internal** ABCI interface (no versioned public contract yet) | a YapChain change could break the gateway | pin + start-up version check (`yap --version`/image digest, a probe query) + the conformance suite on every pin change (RM-2) | X1 (M2.8.5 read contract) |
| Offline signing and inspection have no `--json` | text parsing | parse fixed keys; verify `tx_id` independently | X2 (`--json` for `yap tx …`) |
| No fee limit on offline signing or `send` | a gateway bug could sign an excessive fee | gateway-side ceiling (F10), tested | optional `--max-fee` on `yap tx transfer` |
| `network tx`/`wait` key on the CometBFT hash | two identifiers to store | store both (F7) | document in the contract |
| No historical state queries | consistent multi-address cuts by retry | same-height rule (F14) | X9 |
| Idle chain produces a block only every ≈ 5 min | expiry proofs and deposit confirmation can wait up to the heartbeat; a proof up to about two heartbeats (F3: the first block after idling carries its predecessor's commit time). For the same reason the **next** block's time can be about one heartbeat later than `last_block_time_ms` (CheckTx judges at the latest block's time, inclusion at the new block's, YapChain `Engine::check_tx` / `prepare_proposal`): an expiry `last_block_time_ms + w` with `w` ≤ one heartbeat can be admitted and still never execute | UI says "waiting for the network"; no correctness impact; the gateway refuses `ttl_ms` < 360 s outside fault tests, and short test windows are derived from a fresh block (M1.5 publication corrections) | — |
| No reachable public testnet | real-network acceptance impossible today | localnet for M1.1–M1.3; M1.4 blocked | X3 |

No capability required by M1.1 is missing at the pin.

## 3. Requirements carried into M1.1 and M1.2 (owner, 2026-12-02)

| # | Requirement | Where verified |
|---|---|---|
| R-1 | Every attempt stores **both** identifiers with unambiguous names: `yap_tx_id` (YapChain `H_tag("YAP/txid/v1", tx_bytes)`, 64 lower-case hex) and `cometbft_tx_hash` (SHA-256 of `tx_bytes`, 64 upper-case hex as CometBFT prints it; stored lower-case and compared case-insensitively). | M1.1 conformance (C1 and C2) |
| R-2 | Both derivations are computed by YapBet from the stored bytes and checked against the pinned protocol (tagged-hash construction, YapChain test vectors) and against the node (`/tx/<yap_tx_id>` for ABCI lookups; `network tx <cometbft_tx_hash>` for CometBFT lookups). | M1.1 |
| R-3 | **Gateway-owned fee limits** are enforced before signing (fee ∈ {`min_fee`, `min_fee + account_creation_fee`} as chosen for the obligation, never above the configured ceiling), and the **actual signed transaction is verified before broadcasting**: decoded fields (version, chain id, sender, nonce, fee, expiry, payload type, recipient, amount, memo) must equal the obligation's intended values; any mismatch destroys the attempt before broadcast and alerts. | M1.1 (verifier), M1.2 (gateway) |
| R-4 | A mempool/CheckTx `ERR_EXPIRED` rejection (or any CLI "expired") is **never** treated as proof of non-execution (F2). Only F3 is. | M1.1 conformance regression |
| R-5 | The signed binary transaction file is the authoritative signing artifact. The gateway reads its bytes, derives the identifiers and decodes the fields itself with a **read-only verification decoder** for protocol v2 `TxBody`/`SignedTx` (Transfer and Burn), checked against YapChain's `test-vectors/tx.json` at the pin. The decoder never signs, never re-encodes for submission and is not used for anything but verification; signing and encoding stay with the YapChain CLI (later the SDK). | M1.1 |
| R-6 | Conformance regression cases for the four interface differences found here: (a) `network tx`/`wait` given a `yap_tx_id` report not found (exit 7) / unknown (exit 8), never a result, given the `cometbft_tx_hash` reports the result (F7); (b) offline signing and `send` accept a fee above `--max-fee` — the gateway ceiling must reject it before signing (F10); (c) CheckTx `ERR_EXPIRED` before a final block passes the expiry — not a proof (F2); (d) offline signing prints human-readable text only — the gateway result must be identical whether or not stdout is parsed (F12). | M1.1 (C2 localnet) |

## 4. Candidates for the future YapChain public SDK and integration contract (M2.8.5)

Recorded for the owner; nothing is requested from YapChain in this milestone and nothing in YapChain is changed.

| # | Candidate | Origin |
|---|---|---|
| S-1 | Machine-readable (`--json`) output for `yap tx transfer/burn/inspect`, including both identifiers | F12, R-5 |
| S-2 | A documented, versioned read contract for `/executed`, `/tx`, `/chain` and account state, with the answering height | F4, F5, F9, F14 |
| S-3 | Lookup by YapChain `tx_id` in the CLI (`network tx --tx-id`), or both identifiers in every CLI answer | F7 |
| S-4 | An optional fee ceiling on offline signing and on `send` | F10 |
| S-5 | Documentation that a CheckTx expiry is a node-local admission decision, distinct from the consensus-time window | F2 |
| S-6 | A library-level transaction decoder in the SDK, so consumers need no verification decoder of their own | R-5 |

These extend the cross-project proposals X1–X2 in [ecosystem dependencies](../plans/ecosystem-dependencies.md).
