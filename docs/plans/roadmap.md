# YapBet Roadmap (proposal)

Status: **PROPOSED (M0.1)**. Each milestone starts only after explicit owner approval of the previous one.
Dates are not given: YapBet depends on YapChain milestones (M2.8.5 SDK, M2.9 YapScan, M2.10 YapWallet) whose
timing is set in the YapChain roadmap.

## 1. Milestones

| Milestone | Content | Output | Depends on |
|---|---|---|---|
| **M0.1** Product research & vision | Competitive research, positioning, journeys, features, risks, UX concepts | This document set | — |
| **M0.2** Economic mechanism research | Compare mechanisms for 2–20 participant markets; starting balances; seasons vs balances; fees; reserve model; anti-farming | `research/economics/`, mechanism recommendation | D1 approved |
| **M0.3** Concierge alpha (no code) | Run markets for one community manually (chat + shared sheet, "points", not YAP) for 3–4 weeks | Evidence on demand, rule ambiguity, resolver behaviour | D1; can run in parallel with M0.2 |
| **M0.4** Architecture & stack selection | Service architecture, data model, auth, hosting on ≤ €10/month VPS, chain integration design (I0 → I2 path), privacy design, threat model | `docs/architecture/`, ADRs | M0.2, M0.3 findings |
| **M1.0** Closed alpha build | MVP feature set ([feature inventory §3](../product/feature-inventory.md#3-proposed-mvp-feature-set-summary)); I0 ledger if the SDK is not ready (D4) | Running alpha for 1–2 communities | M0.4 |
| **M1.1** Closed alpha run | 6–8 weeks, see §3 | Alpha report, go/no-go | M1.0 |
| **M2.0** Chain integration | Reserve, anchoring of rules/resolutions/ledger roots, verify view; balances become backed YAP | Verifiable receipts | YapChain M2.8.5 SDK, M2.9 YapScan; D3 |
| **M2.1** Beta | Telegram bot, multiple-outcome markets, calibration and seasons, second/third community | Beta report | M1.1 go |
| **M3+** Later | Wallet withdrawal (YapWallet), oracles, Discord, AI forecaster, Yapped deep link | — | M2.10 YapWallet, D13 |

## 2. Open product decisions

The canonical list with recommendations is in the
[M0.1 report §5](../research/m0.1-product-research-report.md#5-open-product-decisions). Decisions D1, D4 and
D6 block M0.2/M0.4; the rest can be decided during M0.4–M1.0.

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
| H6 | Stakes matter (vs probability-only) | Members choose stakes over "probability only" when both are offered; interviews | Members ignore YAP, care about calibration → consider D |
| H7 | Verifiability is valued (M2.0 only) | Members open the verify view or mention trust in interviews | Nobody notices → keep anchoring but stop investing in it |
| H8 | The name/brand is acceptable | No organiser reports the name as a barrier | Organisers hide or rename it for their group (D12) |

**Methods.** Product analytics limited to counts and timings (no message content); interviews with the
organiser in weeks 1, 4 and 8 and with two members per cohort (one active, one lapsed); an anonymous form
at the end; a log of every dispute and every report.

**Ethics and privacy.** Participants are told what is measured; data is deleted or anonymised after the
alpha report; no markets about non-consenting members; the alpha uses play money only.

**Output.** An alpha report with the hypothesis table filled in and a recommendation: proceed to beta,
pivot (B/D), or stop.

## 4. Dependencies on the future YapChain SDK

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
| Optional: issuer registration and attestation signing for `ClaimAchievement` | Non-betting achievements funded by the Rewards Pool | YapChain governance (registry), attestations spec |
| Optional: wallet deep link / payment request format | "Deposit from YapWallet" flow | YapWallet (M2.10) |

Additional facts to track: YapChain testnet balances are not planned to carry over to a mainnet (YapChain
`economics.md` §9 — OPEN); testnet parameters (fees, memo size) may change; YapBet must treat the network as
replaceable and keep its own ledger as the record of play.
