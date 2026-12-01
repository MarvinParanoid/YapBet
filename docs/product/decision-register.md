# Product Decision Register

Canonical list of M0.1 product decisions. Statuses: **APPROVED** (owner, with date) · **OPEN** (recommendation
given, awaiting decision) · **DEFERRED** (decided in a named later milestone) · **REJECTED** (option excluded).

Last updated: 2026-12-01 (M0.1 review at `aa950a7`).

## Summary

| ID | Decision | Status | Needed by |
|---|---|---|---|
| D1 | Product direction | **APPROVED** 2026-12-01 | — |
| D2 | Wallet requirement for core use | OPEN (follows D3) | M0.3 |
| D3 | Chain integration model | **DEFERRED** to M0.3 (I0 approved for validation; I3 rejected) | M0.3 |
| D4 | Prototype and alpha before the YapChain SDK | **APPROVED** 2026-12-01 | — |
| D5 | Login methods | OPEN | M0.4 |
| D6 | Markets about community members | **APPROVED** 2026-12-01 (category list: OPEN detail) | — |
| D7 | Default resolution and dispute process | OPEN | M1.0 |
| D8 | Visibility of others' predictions | OPEN | M1.0 |
| D9 | Data retention and deletion | OPEN | M0.4 |
| D10 | Languages | OPEN | M1.0 |
| D11 | First chat platform | OPEN | M2.1 |
| D12 | Product name "YapBet" | OPEN | M2.1 |
| D13 | Yapped integration scope | OPEN | M3 |
| D14 | Minimum age and eligibility | OPEN | M1.0 |
| D15 | Market mechanism, starting balances, seasons vs balances | **DEFERRED** to M0.2 | M1.0 |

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

### D2 — Wallet requirement for core use — OPEN

- Options: (a) external wallet required for every prediction (I1) · (b) embedded wallet created automatically
  with user-controlled keys (I4) · (c) no wallet; in-app balance only (I0/I2) · (d) no wallet to start, optional
  wallet later.
- Recommendation: for the closed alpha, (c) — no wallet, follows from D4. For the product after alpha, decide
  together with D3: in any case **no separate wallet installation and no crypto vocabulary** should be needed
  to join and make a first prediction.
- Dependencies: D3, A2, client-side SDK availability (for b).

### D3 — Chain integration model — DEFERRED to M0.3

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

### D5 — Login methods — OPEN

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

### D7 — Default resolution and dispute process — OPEN

- Options: resolver = creator / designated member / admin / community vote; dispute window 24 h / 48 h / 72 h /
  community-configurable; dispute decided by admins other than the resolver / vote of non-participants /
  original resolver.
- Recommendation: designated resolver (default: creator, warned if they predict); 48 h window, configurable;
  disputes decided by admins other than the resolver, falling back to a vote of members without a position;
  cancel-and-refund as a first-class outcome.
- Dependencies: D15 (refund and cancellation semantics depend on the mechanism).

### D8 — Visibility of others' predictions — OPEN

- Options: named within the community · hidden until close (operator-hidden) · aggregate only · community
  choice.
- Recommendation: named within the community by default; "hidden until close" as a community option in beta.
- Dependencies: D15 (a visible price conflicts with blind predictions), A5.

### D9 — Data retention and deletion — OPEN

- Options: keep forever · fixed retention period · deletion on request · combination.
- Recommendation: member export and deletion on request; community history retained for a fixed period after
  community deletion (proposal: 12 months); nothing personal on chain.
- Dependencies: data-protection review (risks §13 item 6), D3 (on-chain data cannot be deleted).

### D10 — Languages — OPEN

- Options: EN only · RU + EN · RU only.
- Recommendation: RU + EN from the start, like Yapped.
- Dependencies: alpha cohorts.

### D11 — First chat platform — OPEN

- Options: Telegram · Discord · Microsoft Teams · Slack · none.
- Recommendation: Telegram, confirmed by the alpha cohort survey.
- Dependencies: A8, D5.

### D12 — Product name — OPEN

- Options: keep "YapBet" · rename · keep as brand with a neutral product sub-name for workplaces.
- Recommendation: keep for the alpha; collect evidence (alpha hypothesis H8).
- Dependencies: alpha evidence; legal/app-store review (risks §13 item 8).

### D13 — Yapped integration scope — OPEN

- Options: none · deep link "make it a market" · shared identity · shared achievements.
- Recommendation: deep link only, after beta; no markets created automatically about quoted people.
- Dependencies: D6, Yapped roadmap.

### D14 — Minimum age and eligibility — OPEN

- Options: no minimum · 16+ · 18+.
- Recommendation: 18+.
- Dependencies: legal review (risks §13 item 7), app-store policies.

### D15 — Market mechanism, starting balances, seasons vs balances — DEFERRED to M0.2

- Candidate mechanisms (non-exhaustive): parimutuel pools · peer-to-peer fixed odds · CPMM · LMSR ·
  probability-only forecasts scored with a proper scoring rule.
- Status: **undecided; M0.1 makes no recommendation.**
- Dependencies: D1; inputs in [research/economics](../../research/economics/README.md).
