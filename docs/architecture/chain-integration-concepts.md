# Chain Integration Concepts (M0.1, conceptual)

Status: **EXPLORATION**. No stack, no protocol change, no economic mechanism is selected here. This note
exists so that product decisions in M0.1 are made with an honest picture of what YapChain can and cannot do.

Source of truth for YapChain facts: the YapChain repository (`docs/protocol.md` v2, `docs/economics.md`,
`docs/attestations.md`, `docs/plans/m2.8.5-sdk-requirements.md`), read 2026-12-01. YapBet does not modify
YapChain.

## 1. Relevant YapChain facts (protocol v2, `yapchain-testnet-2`)

| Fact | Consequence for YapBet |
|---|---|
| Operations: `Transfer`, `Burn`, `ClaimAchievement`; tags `0x10..0x1F` reserved for governance multisig. No contracts, no escrow, no conditional transfers. | All market logic (pools, prices, payouts, cancellation refunds) lives off chain in the YapBet service. YapBet is a trusted operator. |
| `TxBody.memo`: arbitrary bytes, not interpreted; testnet `max_memo_bytes = 128`. | Enough for a domain tag plus a 32-byte hash commitment. Not enough (and not appropriate) for market text. |
| `min_fee` 0.001 YAP; account creation surcharge 1 YAP (burned) on the first transfer to a new address. | Anchoring is cheap. Giving every user an on-chain account costs 1 YAP each — a design input for M0.2. |
| Hybrid block production: blocks on demand, 5-minute heartbeat; BFT finality. | Deposits/withdrawals settle in seconds when the network is healthy; the UI must still show "pending" vs "final" (SDK requirement R3). |
| Tx validity window ≤ 1 h of consensus time; mempool is in memory only. | A client must store signed bytes and resubmit identically (M2.8.5 SDK requirements). YapBet's payout service needs the same discipline. |
| Addresses: Bech32m `tyap1…`, derived from the public key; all balances and transfers public. | **Pseudonymous, not anonymous.** Any address that ever interacts with a known one can be linked. |
| `ClaimAchievement`: registered issuers sign attestations; rewards come from the Rewards Pool within per-issuer epoch budgets; issuer registry changes need governance. | A possible, optional way for YapBet to grant YAP for non-betting achievements. Needs registry entry and must not reward betting volume. |
| SDK: planned for M2.8.5 as a C++23 library (wallet SDK, RPC client, submission/recovery). Not available yet. | YapBet cannot integrate before M2.8.5. A web backend in another language needs either bindings or a documented network interface. |

## 2. Integration options

| | I0 Off-chain only | I1 Every prediction on chain | I2 Backed ledger + anchoring | I3 App-held user keys |
|---|---|---|---|---|
| Summary | YapBet ledger, no chain | Users sign a `Transfer` to a YapBet escrow address per prediction; payouts are transfers back | Users hold an in-app balance backed 1:1 by YAP in a YapBet reserve address; deposits/withdrawals on chain; rules, closes, resolutions and ledger roots anchored by hash | YapBet generates and keeps a key per user and signs on-chain transactions for them |
| Wallet needed to play | No | Yes, every action | No (only to deposit/withdraw) | No |
| Per-prediction latency/cost | None | Block + fee | None | Block + fee |
| Privacy of private communities | Good | **Poor**: amounts, timing and counterparties of every prediction are public | Good: only hashes and aggregate reserve movements public | Poor |
| What chain proves | Nothing | Stakes and payouts happened | Rules/resolutions existed unaltered at time T; reserve covers balances (if roots published) | Little more than I1 |
| Custody | YapBet ledger | YapBet holds escrow | YapBet holds reserve | YapBet holds every key — highest risk |
| Solo operability | Easiest | Hard (UX, recovery, fees) | Moderate | Hard and risky |
| Honest name for balances | Not YAP ("points") | YAP | YAP (backed) | YAP |

**Working hypothesis (not a decision):** I2 is the best fit for the vision. I0 is acceptable for an
early social-loop test only if balances are not called YAP. I1 is a good *optional* power-user path later
(e.g. a user withdraws winnings to YapWallet). I3 is not recommended.

## 3. What anchoring can and cannot prove

- A commitment `H(tag ‖ salt ‖ canonical_text)` in a memo proves that whoever wrote the transaction knew
  that text by the block time. Publishing the salt and text later lets anyone verify it.
- Without a random salt, short texts (e.g. `"YES"`) are guessable from the hash. Salting is mandatory;
  the exact construction is a cryptographic design task for a later milestone and needs review.
- A batch of commitments can be anchored as one Merkle root; each user receipt then carries an inclusion
  path. This is a known pattern, listed here as an option, not a design.
- Anchoring cannot prove that the resolution is *true*, that the operator did not withhold a market, or that
  a later market was not created with hindsight. It only makes silent edits detectable.

## 4. Questions handed to M0.2 (economics) and later milestones

- Where does a new member's first YAP come from (operator allowance, community organiser, faucet,
  attestation reward)? Who pays the 1 YAP account-creation surcharge if a user withdraws?
- Which market mechanism (parimutuel, fixed-odds between peers, AMM such as CPMM or LMSR, other)?
  **Not selected in M0.1.**
- Is the reserve per community or global? Can YAP move between communities?
- Does YapBet charge any fee, and if so where does it go (burn, community pot, operator)?
- What happens to balances if a community is deleted, or if YapBet shuts down?
