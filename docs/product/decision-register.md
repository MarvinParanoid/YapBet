# Product Decision Register

Canonical list of YapBet product decisions (M0.1 D-series; M0.2 working decisions D-M1…D-M10 and proposals
P-1…P-5 are cross-referenced in §M0.2). Statuses: **APPROVED** (owner, with date) · **OPEN** (recommendation
given, awaiting decision) · **DEFERRED** (decided in a named later milestone) · **REJECTED** (option excluded).

Last updated: 2026-12-01 (M0.3 start: M0.1 accepted at `2d74c42`, M0.2 accepted at `609031f`; approved
product baseline and M0.2 dispositions recorded below).

## Approved product baseline (owner, at M0.3 authorization, 2026-12-01)

- Private social prediction markets for existing communities; adult-only play money; no real-money trading,
  cash redemption or material prizes.
- Binary markets; **user-funded pari-mutuel pools** and **two-person challenges**; **zero YapBet rake**; **no
  operator-funded liquidity**. No AMM, LMSR, order book, position trading or fixed-odds house in the MVP.
  Confidence pools remain a future research candidate.
- **Separate** economic-performance and forecasting-skill leaderboards; **Brier score** as the initial skill
  metric. Relative Brier is **not assumed reliable in two-person markets**. Time-weighted scores: later research,
  not MVP.
- Valid one-sided markets refund stakes but **keep** forecasting scores; cancelled events refund stakes and
  produce **no** forecasting scores.
- Configurable community-level stake caps; minimum community size **two**.
- RU and EN initial language candidates; Telegram first chat candidate, not an alpha dependency; Yapped deferred.
- Points-based prototype permitted before the YapChain SDK; initial allowance **1 000 non-convertible points**;
  no conversion promise from points to YAP.

## M0.2 decisions and proposal dispositions

Source: [M0.2 recommendation §14](../research/m0.2-recommendation.md#14-decision-register). The M0.2 text
mentions a "concierge alpha (M0.3)"; that plan predates the M0.3 assignment and is superseded by the roadmap.

| ID | Item | Status |
|---|---|---|
| D-M1 | Pari-mutuel markets + two-person challenges | **APPROVED** (baseline) |
| D-M2 | Visible aggregate pool totals by default | **APPROVED** for Open markets; interaction with Anonymous/Blind modes: see D8 |
| D-M3 | Community-configurable stake caps | **APPROVED** (defaults open) |
| D-M4 | 1 000 non-convertible points for the prototype | **APPROVED** |
| D-M5 | Binary markets in the initial UI | **APPROVED** |
| D-M6 | Separate leaderboards; Brier initial skill metric | **APPROVED** |
| D-M7 | Account-creation surcharge payer | **DEFERRED** to M0.3 → see D25 |
| D-M8 | Minimum community size two | **APPROVED** |
| D-M9 | Integration architecture decided in M0.3 | → D3 |
| D-M10 | No operator-funded liquidity | **APPROVED** |
| P-1 | `operator_pays` payout-fee float with minimum on-chain payout | **PROVISIONAL candidate**; final fee policy depends on architecture (D3); also investigate eventual withdrawal of accumulated small obligations |
| P-2 | Challenge lifecycle incl. partial matching and mutual cancellation | **APPROVED** |
| P-3 | One shared escrow/reserve address | **CANDIDATE**, not an approved architecture |
| P-4 | Skill board thresholds (≥ 10, provisional < 20, tiers, n shown) | **APPROVED provisionally** for product validation |
| P-5 | Score the last valid forecast before close; keep revision history | **APPROVED** |

## M0.1 acceptance clarifications (owner, 2026-12-01)

Recorded for subsequent milestones; they do not start any work.

- Keep **YapBet** as the product name (D12).
- **RU and EN** are the initial language candidates (D10).
- The initial product remains an **adult-only play-money** experience (D14).
- **Yapped integration is deferred** (D13).
- **Telegram** is the first chat integration *candidate*, **not a mandatory alpha dependency** (D11).
- Keep **economic performance and forecasting skill separate** (A3, leaderboard views).
- Keep **wallet and chain integration architecture undecided until M0.3** (D2, D3).
- **Market visibility modes** to explore in M0.3 and M0.4 (D8): **Open** — identities and predictions visible
  within the community; **Anonymous** — aggregate information visible, identities hidden *in the interface*;
  **Blind** — predictions hidden until the market closes. Interface-level privacy (the operator still knows
  who predicted what) must be distinguished from cryptographic anonymity, which none of these modes provides.
- Operator-signed receipts or signed logs alone do **not** prevent equivocation; they provide evidence and
  tamper detection under specific assumptions. **M0.3 investigates** public anchoring, commitment timing,
  completeness, equivocation detection and verification limitations.

## Summary

| ID | Decision | Status | Needed by |
|---|---|---|---|
| D1 | Product direction | **APPROVED** 2026-12-01 | — |
| D2 | Wallet requirement for core use | **PROPOSED (M0.3)**: no wallet for play; external wallet only for the S3 exit | M0.4 |
| D3 | Chain integration model | **PROPOSED (M0.3)**: H1 — reserve-backed play ledger + self-custody exit, staged S0–S4 (I3 excluded) | M0.4 |
| D4 | Prototype and alpha before the YapChain SDK | **APPROVED** 2026-12-01 | — |
| D5 | Login methods | **PROPOSED (M0.3)**: email magic link + optional passkey login; Telegram later | M0.4 |
| D6 | Markets about community members | **APPROVED** 2026-12-01 (category list: OPEN detail) | — |
| D7 | Default resolution and dispute process | **PROPOSED (M0.3)**: see resolution-and-disputes §7 | M1.0 |
| D8 | Market visibility modes | **PROPOSED (M0.3)**: Open + interface-level Anonymous in MVP; Blind later | M0.4 |
| D9 | Data retention and deletion | OPEN | M0.4 |
| D10 | Languages | **CLARIFIED**: RU and EN are the initial candidates | M1.0 |
| D11 | First chat platform | **CLARIFIED**: Telegram is the first candidate, not an alpha dependency | M2.1 |
| D12 | Product name "YapBet" | **APPROVED** 2026-12-01: keep YapBet | — |
| D13 | Yapped integration scope | **DEFERRED** (owner, 2026-12-01) | later |
| D14 | Minimum age and eligibility | **APPROVED** 2026-12-01: adult-only (exact age threshold subject to legal review) | — |
| D15 | Market mechanism, starting balances, seasons vs balances | **APPROVED** (mechanism and 1 000-point prototype allowance per baseline; seasons vs balances open) | — |
| D16 | Architecture style | **PROPOSED (M0.3)**: modular monolith + one chain-gateway process | M0.4 |
| D17 | Technology stack | **PROPOSED (M0.3)**: PostgreSQL, Python/FastAPI, React/TS PWA; alternative TS full stack | M0.4 |
| D18 | Reserve key and withdrawal-limit policy | **PROPOSED (M0.3)** | S2 |
| D19 | Wallet approach and YapWallet relationship | **PROPOSED (M0.3)**: YapWallet independent; YapBet integrates by address | S3 |
| D20 | Source of YAP for allowances and the operator fee float | OPEN (owner/economics) | S1/S2 |
| D21 | Request an incoming-transfer history interface from YapChain | OPEN (owner; no roadmap change made) | S3 |
| D22 | Two-person challenge disagreement procedure | **PROPOSED (M0.3)** | M1.0 |
| D23 | Minimum verification mechanism and anchoring | **PROPOSED (M0.3)** | M1.0 / S1 |
| D24 | Balance scope | **PROPOSED (M0.3)**: points per community, YAP per user | M1.0 |
| D25 | Account-creation surcharge payer (D-M7) | **PROPOSED (M0.3)**: the withdrawing user, only for never-funded addresses | S3 |
| D26 | Residual obligations and shutdown policy | **PROPOSED (M0.3)** with open owner choices | S2 |
| D27 | YAP communities: fresh communities vs new seasons of points communities | OPEN | S2 |

## Details

### D1 — Product direction — APPROVED (2026-12-01)

- Options: **A** private social prediction markets for existing communities · **B** play-money forecasting and
  reputation platform · **C** Web3-native social prediction platform with verifiable history · **D** team
  forecasting without stakes · **E** chat-bot-only product ([positioning](positioning.md)).
- **Decision:** A — private social prediction markets for existing communities — is the primary direction.
  Future public communities are **not excluded**.
- Elements of B (forecasting skill) and D (probability-only markets) remain candidate features; their role in
  retention is a hypothesis to validate (A3, A6). C's verifiability depends on D3.
- Dependencies: none. Unblocks M0.2.

### D2 — Wallet requirement for core use — PROPOSED (M0.3)

- M0.3 proposal: no wallet in S0–S2 (play needs none); passkeys only for login; S3 supports external
  user-controlled wallets for deposits and withdrawals ([wallet design §6](../architecture/wallet-design.md#6-recommended-wallet-approach)).

M0.1 text:

- Options: (a) external wallet required for every prediction (I1) · (b) embedded wallet created automatically
  with user-controlled keys (I4) · (c) no wallet; in-app balance only (I0/I2) · (d) no wallet to start, optional
  wallet later.
- Recommendation: for the closed alpha, (c) — no wallet, follows from D4. For the product after alpha, decide
  together with D3: in any case **no separate wallet installation and no crypto vocabulary** should be needed
  to join and make a first prediction.
- Dependencies: D3, A2, client-side SDK availability (for b).

### D3 — Chain integration model — PROPOSED (M0.3)

- M0.3 recommendation: **H1** — reserve-backed internal ledger for play, self-custody exit, public reserve,
  daily anchoring; stages S0 points → S1 anchoring → S2 YAP communities → S3 exit → S4 optional research;
  points never migrated ([chain integration §5](../architecture/chain-integration.md#5-recommendation-and-staged-path),
  ADR-0004). Rejected as production direction: I1 (onboarding), I4 (privacy, per-member surcharge, key
  custody in a web page), I2 alone (no exit), H2. I3 excluded by the owner.

M0.1 text:

- Options: **I0** off-chain points · **I1** external wallet per prediction · **I2** backed custodial ledger ·
  **I3** operator-held user keys · **I4** wallet-native with embedded client-side wallet · hybrids
  ([chain integration concepts](../architecture/chain-integration-concepts.md)).
- Status: **I0 acceptable for product validation; I3 rejected for the initial product; I2 not approved as final;
  final choice among I1, I2, I4 or a hybrid deferred to M0.3.**
- Recommendation: none final. M0.3 should compare I2, I4 and an I2/I4 hybrid using the M0.2 mechanism, alpha
  evidence (A3, A7), the availability of a client-side SDK (A10) and a reviewed recovery design.
- Dependencies: M0.2, YapChain M2.8.5 SDK (and a client-side variant for I4), M2.10 YapWallet (I1).

### D4 — Prototype and closed alpha before the SDK — APPROVED (2026-12-01)

- Options: wait for the SDK · build on I0 before the SDK.
- **Decision:** an off-chain, points-based prototype and closed alpha are permitted before SDK availability.
  Points **must not be represented as YAP**. YapBet **must not promise conversion, redemption or future
  monetary value** of points.
- Dependencies: none. Consequence: alpha copy says "points"; no "migrates to YAP later" statements.

### D5 — Login methods — PROPOSED (M0.3)

- M0.3 proposal: email magic link + optional passkeys (WebAuthn) as **login only**; Telegram Login later; step-up
  re-authentication for withdrawals ([system design §5](../architecture/system-design.md#5-authentication-and-authorization)).

M0.1 text:

- Options: email magic link · Telegram Login · Discord OAuth · Google / Microsoft OAuth · passkeys.
- Recommendation: email magic link + Telegram Login for the alpha; evaluate passkeys together with I4 (D3).
- Dependencies: D11, D3, M0.4 (stack), data-protection review for OAuth providers.

### D6 — Markets about community members — APPROVED (2026-12-01)

- Options: banned entirely · allowed with the member's consent · allowed without consent.
- **Decision:** member-specific markets that are otherwise permitted require that member's **consent**.
  **Sensitive, humiliating and harmful personal topics remain prohibited regardless of consent.**
- Open detail: the exact prohibited category list. Proposal in
  [product risks §8](product-risks.md#8-harassment-and-sensitive-personal-markets) for owner confirmation.
- Dependencies: none; legal review item 10 (operator liability).

### D7 — Default resolution and dispute process — PROPOSED (M0.3)

- M0.3 proposal: [resolution and disputes §7](../architecture/resolution-and-disputes.md#7-defaults-proposed-for-the-mvp-d7):
  position-based reviewer eligibility; named reviewer → eligible admin → eligible-member vote → event void;
  48 h window; no appeals; operator correction only for bugs or proven fraud.

M0.1 text:

- Options: resolver = creator / designated member / admin / community vote; dispute window 24 h / 48 h / 72 h /
  community-configurable; dispute decided by admins other than the resolver / vote of non-participants /
  original resolver.
- Recommendation: designated resolver (default: creator, warned if they predict); 48 h window, configurable;
  disputes decided by admins other than the resolver, falling back to a vote of members without a position;
  cancel-and-refund as a first-class outcome.
- Dependencies: D15 (refund and cancellation semantics depend on the mechanism).

### D8 — Market visibility modes — PROPOSED (M0.3)

- M0.3 proposal: Open (default) and interface-level Anonymous (communities ≥ 4 members, aggregates after ≥ 3
  predictors, coarsened, batched) in the MVP; Blind and cryptographic techniques later
  ([privacy model](../architecture/privacy-model.md), ADR-0009). Two-person challenges are always named between
  the parties.

Earlier text:

- Modes to explore (owner, 2026-12-01): **Open** (identities and predictions visible within the community) ·
  **Anonymous** (aggregate information visible, participant identities hidden in the interface) · **Blind**
  (predictions hidden until the market closes). Per-community or per-market choice is part of the exploration.
- Constraint: these are **interface-level privacy** modes; the operator still holds identities and
  predictions, and on-chain models (I1/I4) may expose stakes publicly. None of them is cryptographic
  anonymity, and product copy must not suggest otherwise.
- M0.1 recommendation superseded: Open by default with Blind as an option remains a candidate, not a decision.
- Dependencies: D15 (a visible price conflicts with Blind), D3 (on-chain exposure), A5.

### D9 — Data retention and deletion — OPEN

- Options: keep forever · fixed retention period · deletion on request · combination.
- Recommendation: member export and deletion on request; community history retained for a fixed period after
  community deletion (proposal: 12 months); nothing personal on chain.
- Dependencies: data-protection review (risks §13 item 6), D3 (on-chain data cannot be deleted).

### D10 — Languages — CLARIFIED (2026-12-01)

- Options: EN only · RU + EN · RU only.
- Owner: **RU and EN are the initial language candidates.**
- Dependencies: alpha cohorts.

### D11 — First chat platform — CLARIFIED (2026-12-01)

- Options: Telegram · Discord · Microsoft Teams · Slack · none.
- Owner: **Telegram is the first chat integration candidate, not a mandatory alpha dependency.** The alpha
  must work without any chat integration.
- Dependencies: A8, D5.

### D12 — Product name — APPROVED (2026-12-01)

- Options: keep "YapBet" · rename · keep as brand with a neutral product sub-name for workplaces.
- **Decision: keep YapBet.** Alpha hypothesis H8 remains useful as feedback, not as a naming gate.
- Dependencies: alpha evidence; legal/app-store review (risks §13 item 8).

### D13 — Yapped integration scope — DEFERRED (2026-12-01)

- Options: none · deep link "make it a market" · shared identity · shared achievements.
- Owner: **Yapped integration is deferred.** M0.1 note kept for later: deep link only; no markets created
  automatically about quoted people.
- Dependencies: D6, Yapped roadmap.

### D14 — Minimum age and eligibility — APPROVED (2026-12-01)

- Options: no minimum · 16+ · 18+.
- **Decision: the initial product is an adult-only play-money experience.** The exact age threshold per
  jurisdiction is subject to legal review.
- Dependencies: legal review (risks §13 item 7), app-store policies.

### D15 — Market mechanism, starting balances, seasons vs balances — APPROVED (mechanism), partly open

- **Decision (owner, 2026-12-01):** user-funded pari-mutuel pools and two-person challenges, zero rake, no
  operator liquidity; 1 000 non-convertible points for the prototype. Open: how seasons interact with balances;
  source of real YAP for allowances (if YAP replaces points).

M0.1 text, kept for history:

- Candidate mechanisms (non-exhaustive): parimutuel pools · peer-to-peer fixed odds · CPMM · LMSR ·
  probability-only forecasts scored with a proper scoring rule.
- Status: **undecided; M0.1 makes no recommendation.**
- Dependencies: D1; inputs in [research/economics](../../research/economics/README.md).

## M0.3 architecture decisions (proposed 2026-12-01)

Details in `docs/architecture/` and the [ADRs](../architecture/adr/README.md).

### D16 — Architecture style — PROPOSED
- Options: modular monolith · small service-oriented architecture.
- Recommendation: modular monolith with one chain-gateway process (ADR-0002). Depends on: —.

### D17 — Technology stack — PROPOSED (owner choice)
- Options: Python/FastAPI · Python/Django · TypeScript full stack (Next.js + Prisma) · Go; PostgreSQL in all.
- Recommendation: PostgreSQL + Python/FastAPI/SQLAlchemy/Alembic + React/TypeScript/Vite PWA + Caddy (ADR-0003);
  main alternative TypeScript full stack. Depends on: D16.

### D18 — Reserve key and withdrawal-limit policy — PROPOSED
- Proposal: hot/cold/anchor addresses; hot balance cap (≤ 5 % of liabilities or fixed); per-user and daily
  withdrawal limits enforced by the gateway; cooling-off for new withdrawal addresses; gateway key unlock method
  (unattended vs manual) is an owner trade-off. Depends on: D3.

### D19 — Wallet approach and YapWallet relationship — PROPOSED
- Options: YapWallet independent first · YapBet as first embedded consumer.
- Recommendation: YapWallet independent; YapBet integrates by address and memo deposit codes; embedded wallet only
  as S4 research, preferably owned by YapWallet; no roadmap change (ADR-0005). Depends on: D3.

### D20 — Source of YAP for allowances and fee float — OPEN
- Options: faucet allocation · treasury grant (YapChain governance) · owner's YAP · no allowances (deposits only).
- No recommendation from M0.3 (economic/ecosystem decision). Needed by S1 (anchor fees, small) and S2.

### D21 — YapChain interface request — OPEN
- Need: per-address incoming-transfer history with memo (deposit attribution, S3). Today only block scanning via
  CometBFT RPC. Options: request it for the M2.8.5/M2.9 interface · rely on block scanning · use YapScan.
- Recommendation: raise it with the YapChain owner; no YapChain roadmap change made here.

### D22 — Two-person challenge disagreement — PROPOSED
- Proposal: mutual confirmation; optional arbiter agreed at acceptance; otherwise a jointly accepted eligible
  member; otherwise event void (ADR-0010).

### D23 — Minimum verification mechanism — PROPOSED
- Proposal: MVP signed receipts + per-community hash-chained log with signed heads + commitments C1–C5 + export +
  open verification tool; S1 daily anchor (`Burn{1 yip}` with memo) (ADR-0008).

### D24 — Balance scope — PROPOSED
- Options: per community · per user global · both.
- Proposal: points per user per community; YAP per user globally (ADR-0006).

### D25 — Account-creation surcharge payer (from D-M7) — PROPOSED
- Under H1 the surcharge never arises in play; on a withdrawal to a never-funded address it is deducted from the
  withdrawal and shown before confirmation. (Under I4 it would be unavoidable per member.)

### D26 — Residual obligations and shutdown — PROPOSED, owner choices open
- Proposal: balances ≥ fee + 1 yip always withdrawable; at shutdown ≥ 90 days' notice and the operator pays the
  network fee of each member's final withdrawal. Open: treatment of unclaimed balances after the window (keep
  claimable / return to last deposit sender / burn) and of insolvency (top-up vs pro rata).

### D27 — YAP communities vs points communities — OPEN
- Options: new YAP communities · new YAP seasons inside existing communities (asset fixed per season).
- Constraint: no balance migration either way (D4).
- If seasons are chosen, ADR-0006's "asset fixed per community" becomes "asset fixed per season".

