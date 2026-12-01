# YapBet Roadmap (proposal)

Status: **PROPOSED (updated at M0.3 start)**. Each milestone starts only after explicit owner approval of the
previous one. Decisions: [decision register](../product/decision-register.md).
Dates are not given: YapBet depends on YapChain milestones (M2.8.5 SDK, M2.9 YapScan, M2.10 YapWallet) whose
timing is set in the YapChain roadmap.

## 0. Acceptance record

| Milestone | Accepted at | Date | Notes |
|---|---|---|---|
| M0.1 Product research & vision | `2d74c4299fec48c496c532beb17a1b68feab47b4` | 2026-12-01 | Owner clarifications recorded afterwards in `4334eb2`, `32cd932` (equivocation wording, D10–D14, visibility modes) |
| M0.2 Market economics & simulation | `609031fe0f234f5abc044a39e51f4321f1492955` | 2026-12-01 | Integrated into main by merge `7040ad6` (history preserved); stale anchor fixed in `8fca96f`; 55/55 tests pass after integration |
| M0.3 Architecture, Web3 & privacy | — | — | Authorized 2026-12-01; in progress |

## 1. Milestones

| Milestone | Content | Output | Depends on |
|---|---|---|---|
| **M0.1** Product research & vision — **accepted** | Competitive research, positioning, journeys, features, risks, UX concepts | `docs/product/`, `docs/research/` | — |
| **M0.2** Economic mechanism research — **accepted** | Mechanisms for 2–10 participants; fees; escrow/reserve implications; settlement invariants; reputation | `research/economics/`, `docs/research/m0.2-*` | D1 |
| **M0.3** Architecture, Web3 & privacy — **in progress** | Integration of M0.2; architecture, domain model, chain integration recommendation (D3), wallet, accounting and recovery, privacy modes, verification, resolution, threat model, deployment | `docs/architecture/`, ADRs, M0.3 report | M0.1, M0.2 |
| **M0.4** Architecture & stack selection | Service architecture, data model, auth, hosting on ≤ €10/month VPS, signed receipts and event log, path from I0 to the D3 model, privacy design, threat model | `docs/architecture/`, ADRs | M0.2, M0.3 |
| **M1.0** Closed alpha build | MVP feature set ([feature inventory §3](../product/feature-inventory.md#3-proposed-mvp-feature-set-summary)) on I0 points (D4, approved) | Running alpha for 1–2 communities | M0.4 |
| **M1.1** Closed alpha run | 6–8 weeks, see §3 | Alpha report, go/no-go | M1.0 |
| **M2.0** Chain integration | Implement the D3 model (e.g. I2 reserve, I4 embedded wallet, or hybrid); optional anchoring of log heads; YAP replaces points only for new play — points are never converted | YAP-based play | D3, YapChain M2.8.5 SDK, M2.9 YapScan; client-side SDK for I4 |
| **M2.1** Beta | Telegram bot, multiple-outcome markets, calibration and seasons, second/third community | Beta report | M1.1 go |
| **M3+** Later | Wallet withdrawal (YapWallet), oracles, Discord, AI forecaster, Yapped deep link | — | M2.10 YapWallet, D13 |

## 2. Open product decisions

The canonical register is [docs/product/decision-register.md](../product/decision-register.md). Approved: D1,
D4, D6. Deferred: D3 to M0.3, D15 to M0.2. The remaining decisions are open and needed between M0.3 and M2.1.

## 3. Lightweight closed-alpha validation plan

Applies to M0.3 (concierge) and M1.1 (built alpha) with the same questions, so results are comparable.

**Cohorts.** (1) A colleague team, 10–15 people. (2) A non-colleague group (friends or hobby), 5–10
people, recruited before M1.1. Each with one organiser who agrees to weekly 15-minute check-ins.

**Duration.** M0.3: 3–4 weeks. M1.1: 6–8 weeks (long enough to see week-4 decay and one resolution cycle
of month-long markets).

**Hypotheses and signals.**

| # | Hypothesis | Signal (target) | Kill / pivot signal |
|---|---|---|---|
| H1 | Groups turn real disagreements into markets | ≥ 2 markets/week per community; ≥ 40 % created by non-organisers by week 3 | Only the organiser creates markets after week 2 |
| H2 | Non-crypto members can join and predict quickly | Median invite → first prediction < 2 min; ≥ 60 % of invitees predict | > 30 % drop at login or house-rules step |
| H3 | Written criteria + dispute window keep resolution fair | ≥ 90 % undisputed; disputes closed in window; no one leaves over a resolution | Repeated disputes about the same kind of ambiguity |
| H4 | The game stays friendly | Zero harmful markets reach other members; reports handled < 24 h | Any market that hurts a member, or HR complaint |
| H5 | People come back without compulsive mechanics | ≥ 30 % weekly active in week 4; digest open rate ≥ 40 % | Activity only right after the organiser nags |
| H6 | Stakes matter (vs probability-only) | Members choose stakes over "probability only" when both are offered; interviews | Members ignore points, care only about probabilities → consider D |
| H7 | Verifiability and self-custody are valued | Members open the verify view for signed receipts; in interviews or a clickable mock, members are willing to set up key recovery | Nobody notices, or nobody would set up recovery → favour lighter models in D3 |
| H8 | The name/brand is acceptable | No organiser reports the name as a barrier | Organisers hide or rename it for their group (D12) |
| H9 | Which motivation brings people back: economic performance, forecasting skill, both or neither | Relative use of results vs calibration views; who returns after a losing week vs a poorly calibrated month; interviews | Neither view is used and activity tracks only the organiser's nudges → revisit the core loop |

**Methods.** Product analytics limited to counts and timings (no message content); interviews with the
organiser in weeks 1, 4 and 8 and with two members per cohort (one active, one lapsed); an anonymous form
at the end; a log of every dispute and every report.

**Ethics and privacy.** Participants are told what is measured; data is deleted or anonymised after the
alpha report; D6 applies (consent for member markets, prohibited personal topics); the alpha uses points
only, with no promise of conversion or value.

**Output.** An alpha report with the hypothesis table filled in and a recommendation: proceed to beta,
pivot (B/D), or stop.

## 4. Dependencies on the future YapChain SDK

The prototype and alpha need nothing from YapChain (D4). Which of the following are needed depends on D3.
YapBet must not re-implement YapChain transaction encoding or signing on its own. It needs from the
YapChain SDK and network interface (M2.8.5 and M2.9):

| Need | Why | YapChain source |
|---|---|---|
| Address parsing and validation (`tyap1…`, Bech32m, network HRP) | Withdrawal addresses; reserve address display | SDK (addresses) |
| Transaction building and signing for `Transfer` with `memo` | Reserve payouts/withdrawals; anchoring commitments (≤ `max_memo_bytes`) | SDK (tx encoding and signing) |
| Fee calculation incl. account-creation surcharge | Show exact withdrawal costs (J7, S8) | SDK (fee limits), chain params |
| Durable submission and recovery: store signed bytes, look up by TxID, resubmit identical bytes, expired/superseded handling | Payouts and anchors must never double-send or be silently lost (mempool is in-memory) | SDK requirements R1–R6 (M2.8.5) |
| Finality status (accepted vs executed with code) | "Pending" vs "Final" in the UI | SDK (submission/finality) |
| Account state query (balance, nonce) | Reserve reconciliation: in-app balances ≤ reserve | RPC client / network interface |
| Transaction lookup and history by account | Verify view, reserve audit, links to YapScan | YapScan network interface (M2.9) |
| Chain identity (`chain_id`, genesis hash, protocol version) | Refuse to operate against the wrong network; handle testnet resets | Network interface (M2.8.5/M2.9) |
| Server-side keystore for the operator key | Reserve and anchoring account; key rotation | SDK keystore |
| Language binding or a documented process boundary (CLI/daemon/RPC) | SDK is C++23; YapBet's backend language is not selected (M0.4) | Integration contract (M2.8.5) |
| Optional: issuer registration and attestation signing for `ClaimAchievement` | Non-betting achievements funded by the Rewards Pool | **Not available:** specified, but the current node rejects it (`ERR_UNSUPPORTED`) until a later YapChain milestone; also needs the governance registry |
| I4 only: client-side key generation, storage and `Transfer` signing in browser and mobile | Embedded wallet with user-held keys | Not planned in YapChain (the M2.8.5 SDK is C++23 for wallet consumers); would need a supported client library or port with shared test vectors |
| I4 only: keystore/backup format usable for encrypted recovery backups | Recovery options R2–R4 | YapChain keystore (Argon2id + XChaCha20-Poly1305) exists internally; a public, versioned format would be needed |
| Optional: wallet deep link / payment request format | "Deposit from YapWallet" flow | YapWallet (M2.10) |

Additional facts to track: YapChain testnet balances are not planned to carry over to a mainnet (YapChain
`economics.md` §9 — OPEN); testnet parameters (fees, memo size) may change; YapBet must treat the network as
replaceable and keep its own ledger as the record of play.
