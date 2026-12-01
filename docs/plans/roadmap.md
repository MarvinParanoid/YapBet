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
| M0.3 Architecture, Web3 & privacy | — | — | Authorized 2026-12-01; complete, awaiting acceptance |

## 1. Milestones

| Milestone | Content | Output | Depends on |
|---|---|---|---|
| **M0.1** Product research & vision — **accepted** | Competitive research, positioning, journeys, features, risks, UX concepts | `docs/product/`, `docs/research/` | — |
| **M0.2** Economic mechanism research — **accepted** | Mechanisms for 2–10 participants; fees; escrow/reserve implications; settlement invariants; reputation | `research/economics/`, `docs/research/m0.2-*` | D1 |
| **M0.3** Architecture, Web3 & privacy — **complete, awaiting acceptance** | Integration of M0.2; architecture, domain model, chain integration recommendation (H1), wallet, accounting and recovery, privacy modes, verification, resolution, threat model, deployment | `docs/architecture/`, ADR-0001…0010, [M0.3 report](../research/m0.3-architecture-report.md) | M0.1, M0.2 |
| **M0.4** Specification and UX validation — *proposed* | See §1.1 | specs, prototype, validation report | M0.3 acceptance; D3, D16, D17 |
| **M1.0** Closed alpha build (S0) | MVP feature set on points (D4): communities, pools, challenges, Open/Anonymous modes, resolution, ledger, evidence log, receipts, verification tool, digest | running alpha for 1–2 communities | M0.4 |
| **M1.1** Closed alpha run | 6–8 weeks, see §3 | alpha report, go/no-go | M1.0 |
| **M2.0** S1 public anchoring | chain gateway, own full node, daily anchors | anchored evidence log | YapChain M2.8.5 SDK; D20 (fee float) |
| **M2.1** S2 YAP communities | reserve-backed YAP play; reserve policy; reconciliation | YAP play without deposits | D18, D20, D27; M2.0 |
| **M2.2** S3 self-custody exit | attributed deposits, outbox withdrawals | exit right | YapWallet (M2.10) or any memo-capable wallet; D21 |
| **M2.3** Beta | Telegram bot, multiple-outcome markets, seasons, more communities | beta report | M1.1 go |
| **M3+** Later | oracles, Discord, AI forecaster, Yapped deep link, Blind markets, S4 research | — | D13 |

Chain stages S0–S4 are defined in [chain integration §5](../architecture/chain-integration.md#5-recommendation-and-staged-path).
They are independent of product milestones M2.0–M2.3 only in order of value; each needs its own approval.

### 1.1 Proposed M0.4 scope (not started)

1. **Clickable UX prototype** (RU/EN, mobile first) of S0 flows: invite → first prediction, pool and challenge
   creation, Open vs Anonymous copy, resolution and challenge confirmation, receipts and the verification page.
2. **Concierge validation** with one real community on points (chat + sheet or the prototype), testing H1–H9 plus
   M0.2's H-P1 (mandatory probability), challenge acceptance rate and comprehension of pool totals.
3. **Implementation specifications** for M1.0: API contract, database schema with constraints from the domain
   model, canonical formats for log entries/receipts/commitments **with test vectors**, settlement port plan from
   the M0.2 reference, verification-tool interface.
4. **Security review** of the formats and the threat model mitigations that block the MVP (T1, T2, T4, T7, T9,
   T16, T17, T20).
5. **Measurement plan** for resource use (deployment §4) and, when the SDK exists, testnet latency.
6. Owner decisions needed first: D3, D16, D17 (and D7, D8, D22–D24 before M1.0).

## 2. Open product decisions

The canonical register is [docs/product/decision-register.md](../product/decision-register.md). Approved: D1, D4,
D6, D12, D14, D15 (mechanism), the M0.2 baseline and dispositions. Proposed by M0.3 and awaiting the owner: D2, D3,
D5, D7, D8, D16–D19, D22–D26. Open: D9, D20, D21, D27 and the clarified items D10, D11, D13.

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

The prototype and alpha need nothing from YapChain (D4). Under the proposed H1 path (D3) the operator side needs the
rows below from S1; the browser rows apply only to the optional S4. The current per-stage list is in
[chain integration §6](../architecture/chain-integration.md#6-sdk-dependencies).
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
