# YapBet Roadmap (proposal)

Status: **PROPOSED (updated for the beta-first decision D59, 2026-12-02)**. **Near-term objective: an experimental closed YapBet beta on native YAP on a real YapChain testnet (M1.13); full YapWallet, YapScan and YapLab follow the first closed beta.** Each milestone starts only after explicit owner approval of the
previous one. Decisions: [decision register](../product/decision-register.md).
Dates are not given: YapBet depends on YapChain milestones (M2.8.5 SDK, M2.9 YapScan, M2.10 YapWallet) whose
timing is set in the YapChain roadmap.

## 0. Acceptance record

| Milestone | Accepted at | Date | Notes |
|---|---|---|---|
| M0.1 Product research & vision | `2d74c4299fec48c496c532beb17a1b68feab47b4` | 2026-12-01 | Owner clarifications recorded afterwards in `4334eb2`, `32cd932` (equivocation wording, D10–D14, visibility modes) |
| M0.2 Market economics & simulation | `609031fe0f234f5abc044a39e51f4321f1492955` | 2026-12-01 | Integrated into main by merge `7040ad6` (history preserved); stale anchor fixed in `8fca96f`; 55/55 tests pass after integration |
| M0.3 Architecture, Web3 & privacy | `a903e49a6fd6bd62bfd323fb2500d7fd7651abc7` | 2026-12-01 | Accepted subject to targeted clarifications (stages, anchoring, privacy terminology, obligation-level recovery, YapChain dependencies), committed afterwards; D3 (with constraints), D16, D17, D19 approved |
| M0.4 Interactive UX prototype + M0.4.1 refinement | `b09b8c5e1ee877486516fb1fdb145470f5378cb3` | 2026-12-02 | Reviewed at `6f9746a`; M0.4.1 "Social Ledger" refinement accepted with the owner's screenshot review; D28–D34 accepted as working defaults (not empirically validated); no further visual milestone required. Initial push of `main` up to `3f2af367` done 2026-12-01; publication push of the accepted prototype with CI authorized 2026-12-02 |
| M0.5 MVP specification (points-first) | — | 2026-12-02 | Reviewed at `0c65b68`; direction rejected by the owner (YapChain-first decision) |
| M0.5.1 YapChain-first realignment | `21447c7a1482440e745e64b3df903c26fb492a2a` | 2026-12-02 | Model A and D3′, D20, D24, D35, D46–D55, D25′, D26′ accepted; other defaults provisional; corrections A–F (withdrawal cancellation, reserve accounting and reconciliation, account closing, public reserve reports, grant caps, verified pinned YapChain interface) completed before publication; M1.1 authorized |
| M1.1 Foundation, CI and chain test harness | `30e742638ccf63c208710c7338294c4918738d28` | 2026-12-02 | Accepted with minor findings; published; CI 9/9 (run 46852817672); YapChain binaries built on the GitHub runner matched the locked hashes |
| M1.2 Reserve ledger and chain gateway | `41e6dc7020fda2f1f1c206cba3a2f8f9609e40ad` | 2026-12-02 | Accepted with minor findings (handled in M1.3); D56 approved; legal readiness policy recorded; accepted teaser (`0a0fab5`) merged before publication |
| M1.3 First localnet product slice | `e64a7fc0bb2ca19d33427273a6eb12d0cb450e35` | 2026-12-02 | Accepted with minor findings; settlement commitments, 0007, OpenAPI additions, admin commands accepted; D58 Origin → `CSRF_FAILED`; D59 beta-first roadmap |

## 1. Milestones

| Milestone | Content | Output | Depends on |
|---|---|---|---|
| **M0.1** Product research & vision — **accepted** | Competitive research, positioning, journeys, features, risks, UX concepts | `docs/product/`, `docs/research/` | — |
| **M0.2** Economic mechanism research — **accepted** | Mechanisms for 2–10 participants; fees; escrow/reserve implications; settlement invariants; reputation | `research/economics/`, `docs/research/m0.2-*` | D1 |
| **M0.3** Architecture, Web3 & privacy — **accepted** | Integration of M0.2; architecture, domain model, chain integration recommendation (H1), wallet, accounting and recovery, privacy modes, verification, resolution, threat model, deployment | `docs/architecture/`, ADR-0001…0010, [M0.3 report](../research/m0.3-architecture-report.md) | M0.1, M0.2 |
| **M0.4** Interactive UX prototype — **accepted** | See §1.1: visual identity, React/TS prototype on mocked data, screens and flows A–I, UX experiments, RU/EN, accessibility, screenshots, validation script | [prototype/](../../prototype/README.md), [docs/design/](../design/visual-identity.md), [M0.4 report](../research/m0.4-prototype-report.md) | M0.3 acceptance |
| **M0.4.1** Visual & UX refinement — **accepted** | Social Ledger direction; people-first feed; clearer prediction and challenge figures; simpler creation; Brier ordering; concise receipts; RU review; mobile; D28–D34 as provisional defaults | [M0.4.1 report](../research/m0.4.1-refinement-report.md), [before/after](../design/before-after-m0.4.1.md) | M0.4 review |
| **M0.5** MVP specification — **reviewed; direction rejected** (points-first) | [docs/spec/](../spec/README.md) at `0c65b68`; [M0.5 report](../research/m0.5-specification-report.md) | — | M0.4 acceptance |
| **M0.5.1** YapChain-first realignment — **accepted** (2026-12-02, at `21447c7`, with targeted corrections A–F before implementation) | Owner decision 2026-12-02: YapChain mandatory, native testnet YAP only. Capability inventory, integration models (A recommended), YAP accounting, funding, wallet UX, chain gateway, anchoring, D46; revised spec; dependency matrix; YapChain-first M1 roadmap; full decision texts | [YapChain-first](../architecture/yapchain-first.md), [dependencies](ecosystem-dependencies.md), [M0.5.1 report](../research/m0.5.1-yapchain-first-report.md) | M0.5 review |
| **M1.1–M1.3** Harness, reserve ledger + gateway, end-to-end slice on a YapChain **localnet** (P0) — M1.1 **accepted** ([report](../research/m1.1-foundation-report.md)); M1.2 **accepted** ([report](../research/m1.2-reserve-ledger-report.md)); M1.3 **accepted** ([report](../research/m1.3-localnet-e2e-report.md)); M1.5 **accepted** ([report](../research/m1.5-accounts-communities-report.md)); M1.6 **accepted** ([report](../research/m1.6-markets-predictions-report.md)); M1.7 **accepted** ([report](../research/m1.7-challenges-report.md)); M1.8 **complete locally, awaiting acceptance** ([report](../research/m1.8-resolution-disputes-report.md)) (M1.4 blocked on testnet infrastructure) | [M1 roadmap](../spec/m1-roadmap.md) | the 8-step flow (YAP in → play → settle → withdraw → reconcile) on a real localnet | M0.5.1 acceptance; YapChain at a pinned accepted commit |
| **M1.4** First end-to-end slice on a real **YapChain testnet** (P0) | the M1.3 flow on a reachable testnet; history by CLI/RPC | testnet evidence; **acceptance criterion:** the integrated scenario passes on the testnet | **blocked until** a reachable testnet and its operational prerequisites exist (validators, published chain id/genesis, wallet RPC, reset policy, YapBet's own full node, monitoring, backups); the production-intended pin and read contract explicitly accepted before testnet use (pinned internal queries need renewed acceptance); no staff review presented as second-node verification |
| **M1.5–M1.10** Product slices (P1) | accounts, communities, grants and wallet API → markets and forecasts → challenges → resolution and settlement → reputation, exports, anchors, reserve reports → frontend with wallet screens | the closed-alpha feature set | M1.2 (M1.4 not required) |
| **M1.11–M1.12** Security, operations, testnet deployment, alpha readiness (P1) | | a deployable alpha on the testnet | testnet, wallet decision D49, the lightweight pre-alpha legal review ([legal readiness](../product/legal-readiness.md)) |
| **M1.13** Experimental closed beta run (formerly "closed alpha run") | the **near-term ecosystem objective (D59)**: personally known adults, native YAP on a real YapChain testnet; 6–8 weeks, see §3 | beta report, go/no-go | M1.12; [legal readiness policy](../product/legal-readiness.md) |
| **YapChain ecosystem** (other repositories, not changed here) | **Before the first closed beta (minimum, D59):** stable integration contracts (YapChain M2.8.4e/M2.8.5 read contract), the existing CLI wallet with withdrawal and ownership instructions, a minimal faucet, CLI/RPC transaction inspection, node deployment, monitoring, backup and recovery tooling, a reachable testnet (M5). **After the first closed beta:** full YapWallet GUI (M2.10), YapScan explorer (M2.9), comprehensive YapLab tooling (M2.11) | proposals in [ecosystem dependencies](ecosystem-dependencies.md#3-cross-project-proposals-owner-approval-required-nothing-is-changed-in-other-repositories) | owner approval per project |
| **M2.3** Wider beta | Telegram bot, multiple-outcome markets, seasons, more communities | beta report | M1.13 go; legal escalation triggers reviewed |
| **M3+** Later | Model B / wallet-native markets if escrow primitives and browser signing exist; critical market checkpoints; auto-sweep; oracles, Discord, AI forecaster, Yapped deep link, Blind markets, S4 research (more decentralized mechanisms, wallet-native mode) | — | D13 |

The earlier chain stages S0–S4 (points first, YAP later) are **superseded** by the YapChain-first decision: YAP,
deposits, withdrawals and daily anchors are all part of the first alpha ([YapChain-first](../architecture/yapchain-first.md)).

### 1.1 M0.4 scope (owner, 2026-12-01)

Interactive UX prototype to make YapBet tangible before production API and database designs. Not a production
application: React/TypeScript on mocked data and local state; no backend, database, authentication provider,
wallet, YapChain connection or cryptographic receipt formats.

1. Visual identity: a few directions explored, one selected; light and dark; RU and EN.
2. Prototype implementation with documented local commands; fictional communities and people only.
3. Screens 1–20 of the assignment, combined where that improves usability.
4. Mocked end-to-end flows A–I under the accepted M0.2 economic rules, with boundary, empty and failure states.
5. UX experiments behind prototype-only switches; no usability claims without real participants.
6. Localization and accessibility checks.
7. Lint, type check, build, focused tests, desktop and mobile screenshots, mock-behaviour notes, a validation
   script for later owner-led sessions (no recruitment).

### 1.2 M0.5 scope (owner, 2026-12-02)

Final implementation-ready specification of the points-based MVP, the last research and specification milestone
before implementation: MVP requirements; state machines with authoritative database time and concurrency rules;
database design, DDL and accounting invariants; OpenAPI contract; authentication, authorization, security and
moderation; privacy requirements for names-hidden markets on every channel; canonical receipt and log formats with
independent test vectors; reputation; frontend integration plan; test and acceptance strategy; deployment and
operations; M1 roadmap; decision table. Isolated feasibility experiments, schema validation and vector generators
only; no production application, no blockchain dependency, no deployment, no M1. Output: [docs/spec/](../spec/README.md)
and the [M0.5 report](../research/m0.5-specification-report.md). The owner-led concierge validation round with the
prototype is not part of M0.5 (no users are contacted).

### 1.3 M0.5.1 scope (owner, 2026-12-02)

Targeted architecture and specification correction after the owner rejected the points-first M0.5 direction:
YapChain capability inventory (read-only, YapChain `d56e2d7`), re-evaluation of integration models, YAP accounting,
funding and onboarding, wallet experience, chain gateway and transaction lifecycle, verifiable markets with
anchoring and D46, realignment of the affected specification documents with P0/P1/P2 priorities, ecosystem
dependency matrix, YapChain-first M1 roadmap, full decision texts. No production features, no changes to other
repositories, no push, no M1.

## 2. Open product decisions

The canonical register is [docs/product/decision-register.md](../product/decision-register.md). Owner decision
2026-12-02: YapChain-first (supersedes D2 for the MVP, D4, D27 and the points model). Approved: D1, D3 (direction;
model for the alpha now D3′), D6, D12, D14, D15 (mechanism), D16, D17, D19, D23 (direction), the M0.2 baseline and
dispositions; D28–D34 as working defaults (not empirically validated). Awaiting the owner, with full texts in
[MVP decisions](../spec/decisions.md): D3′, D5, D6 (list), D7, D8, D9, D15 (seasons), D20, D22, D23 (formats), D24,
D25′, D26′, D35–D55, RM-1–RM-3, API-D9, OPS-D1–D12 (where open). Deferred: D21. Clarified: D10, D11, D13.

## 3. Lightweight closed-alpha validation plan

Applies to an optional owner-led concierge round with the prototype (using the M0.4 validation script) and M1.13 (built alpha) with the same questions, so results are comparable.

**Cohorts.** (1) A colleague team, 10–15 people. (2) A non-colleague group (friends or hobby), 5–10
people, recruited before M1.13. Each with one organiser who agrees to weekly 15-minute check-ins.

**Duration.** Concierge round: 3–4 weeks. M1.13: 6–8 weeks (long enough to see week-4 decay and one resolution cycle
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

## 4. Dependencies on the YapChain ecosystem

Superseded by [ecosystem dependencies](ecosystem-dependencies.md) (M0.5.1), which lists every required capability,
its status, the minimum acceptable contract, the blocking milestone, whether a test adapter suffices and whether
real-chain acceptance is mandatory. The table below is the M0.3 list, kept for history.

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
| Language binding or a documented process boundary (CLI/daemon/RPC) | SDK is C++23; YapBet's backend is Python (D17), so a process boundary is expected (chain gateway) | Integration contract (M2.8.5) |
| Optional: issuer registration and attestation signing for `ClaimAchievement` | Non-betting achievements funded by the Rewards Pool | **Not available:** specified, but the current node rejects it (`ERR_UNSUPPORTED`) until a later YapChain milestone; also needs the governance registry |
| I4 only: client-side key generation, storage and `Transfer` signing in browser and mobile | Embedded wallet with user-held keys | Not planned in YapChain (the M2.8.5 SDK is C++23 for wallet consumers); would need a supported client library or port with shared test vectors |
| I4 only: keystore/backup format usable for encrypted recovery backups | Recovery options R2–R4 | YapChain keystore (Argon2id + XChaCha20-Poly1305) exists internally; a public, versioned format would be needed |
| Optional: wallet deep link / payment request format | "Deposit from YapWallet" flow | YapWallet (M2.10) |

Additional facts to track: YapChain testnet balances are not planned to carry over to a mainnet (YapChain
`economics.md` §9 — OPEN); testnet parameters (fees, memo size) may change; YapBet must treat the network as
replaceable and keep its own ledger as the record of play.
