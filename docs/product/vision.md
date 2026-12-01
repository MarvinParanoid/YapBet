# YapBet — Product Vision

Status: **DRAFT (M0.1, revised after review)**. Approved so far: D1 (direction), D4 (points before the SDK),
D6 (member consent and prohibited topics) — see the [decision register](decision-register.md). Everything
else is a proposal. Statements marked *assumption* need validation in the closed alpha (see
[roadmap](../plans/roadmap.md)).

## 1. One sentence

YapBet turns disagreements inside a group of people who know each other into small, fair, play-money
prediction markets with clear rules, an accountable resolution and a record in which silent edits are
detectable.

> *Put your YAP where your mouth is.*

## 2. The problem

Groups argue about the future constantly: "the release will slip", "he'll quit before summer", "the
referendum passes", "this ticket will be closed by Friday". These arguments have three recurring failures:

1. **Nobody writes the claim down precisely**, so when the date arrives both sides remember a different claim.
2. **Nobody keeps score**, so the person who is right 80 % of the time and the person who is right 40 % of
   the time end up with the same reputation — whoever talks loudest.
3. **Existing prediction products are built for strangers at scale.** Public real-money exchanges
   (Polymarket, Kalshi) need KYC, money and topics of public interest. Public play-money platforms
   (Manifold) and forecasting sites (Metaculus) are open communities where a private in-joke about a
   colleague does not belong. See [competitive landscape](../research/competitive-landscape.md).

## 3. What YapBet is

- **A place for small groups** (*assumption*: 5–50 active members) to create markets from their own
  disagreements, in minutes, with rules a third party could resolve.
- **A play-money game with no cash value.** Stakes are play money that cannot be bought for or redeemed into
  money, and there are no material prizes (see
  [product risks §13](product-risks.md#13-legal-questions-requiring-qualified-review)). In the prototype and
  closed alpha (D4) they are **points**, not YAP, with no promise of conversion, redemption or future value.
  YAP stakes come only after the chain integration decision (D3, M0.3).
- **A scorekeeper.** Over weeks and seasons the group sees two distinct things: who ends up ahead in play
  money (economic performance) and who forecasts well (calibration). Which of these, if either, brings people
  back is **not known** and is tested in the alpha (A3, A6).
- **An accountable referee.** Every market has a named resolver, written criteria, a resolution deadline and
  a dispute window. Resolutions and the rules they were judged against are kept in a signed, append-only
  record, so later edits are detectable. This makes the *record* checkable; it does not make the outcome
  true or the rules fair.
- **A YapChain application, eventually.** YapChain can provide the currency and a public timestamping point
  for that record. How deeply YapBet integrates is open (D3). The chain is infrastructure, not the product.

## 4. What YapBet is not

- Not a gambling product, sportsbook or real-money exchange. No deposits of money, no cash-out, no prizes.
- Not a public, global prediction exchange competing with Polymarket, Kalshi or Manifold for liquidity.
  Public or listed *communities* are not excluded for later (D1), but the product is built for existing groups.
- Not an anonymous platform. Wallet addresses are pseudonymous and linkable; community members know each
  other. YapBet must never promise anonymity it cannot provide.
- Not engagement-maximising. No streak pressure, loot boxes, near-miss effects, "bet again" prompts or
  daily-login rewards (see [feature inventory §anti-patterns](feature-inventory.md#4-mechanics-deliberately-excluded)).
- Not a corporate-only tool. Teams of colleagues are the likely first audience, but the same product must
  work for a group of friends, a Discord server or a hobby community.

## 5. Principles

| # | Principle | Consequence |
|---|---|---|
| P1 | **The disagreement is the unit, not the market.** | Creation starts from "who says what by when"; markets are short, specific and local. |
| P2 | **Rules before money.** | A market cannot open without resolution criteria, a resolver, a close time and a resolve-by date. |
| P3 | **Crypto is invisible until it is useful.** | No wallet installation, seed phrase, fee or crypto vocabulary is required to join, read or make a first prediction (D2 open; in the alpha there is no wallet at all). |
| P4 | **Verifiable where it matters, private where it must be.** | Signed receipts and an append-only record from the start; optional public anchoring later (D3). The content of private communities is never published on chain. |
| P5 | **Skill, not volume.** | Recognition reflects results and forecasting quality, shown separately; nothing rewards betting more often or larger. |
| P6 | **People are not markets by default.** | Permitted markets about a member need that member's consent; sensitive, humiliating and harmful personal topics are prohibited regardless of consent (D6, approved). |
| P7 | **Solo-maintainable.** | Every feature must be operable by one developer on a ~€10/month VPS. No order-matching engine, no 24/7 moderation team, no custody of real money. |

## 6. Who it is for

Primary (*assumption*): an existing small group that already argues in a chat — a team of colleagues, a
group of friends, a gaming or hobby community. Someone in the group (the **organiser**) is enthusiastic;
the rest are curious but will not install a wallet or learn trading terms.

Personas used in [user journeys](user-journeys.md):

- **Organiser (Olya)** — creates the community, invites people, writes the first markets, acts as default resolver.
- **Sceptic (Dmitri)** — joins because a colleague tagged him in a bet; never touched crypto; will leave if
  onboarding takes more than a minute. Motivated by winning the argument and ending up ahead of Olya
  (economic performance).
- **Forecaster (Sam)** — enjoys probabilities and calibration, will predict on everything, wants stats
  (forecasting skill).

Economic performance and forecasting skill are treated as **distinct, both plausible motivations**; neither is
assumed to be the primary retention driver until the alpha shows it.
- **Lurker (Kim)** — reads the market feed and the weekly digest, predicts rarely.

## 7. Why YapChain (and why only partly)

What YapChain could add, depending on the integration model (D3, deferred to M0.3):

- **A currency whose supply the operator does not control.** Native YAP is created only by genesis and
  time-based issuance; the YapBet operator cannot mint it. The operator *can* still create unbacked balances
  in any off-chain ledger it runs, so this guarantee covers on-chain YAP only.
- **A public timestamping point.** A salted hash written into a transaction memo (128 bytes on the testnet)
  shows that a record existed at a time and lets anyone detect later edits, without publishing the text. An
  off-chain signed log gives evidence and tamper detection to people holding earlier receipts, under
  assumptions (key security, users keeping and comparing receipts). A public anchor can make some forms of
  equivocation easier to detect; neither prevents it, and the limits are an M0.3 topic.
- **Self-custody and portability** (I1/I4 only): idle balances in the user's own account, visible in
  YapScan and usable without YapBet.

What YapChain does **not** give YapBet, and YapBet must not pretend it does:

- No escrow, market or settlement logic on chain. The implemented operations are `Transfer` and `Burn`;
  `ClaimAchievement` is specified but rejected by the current node until a later YapChain milestone. YapBet
  introduces no new operations. Market logic runs in the YapBet service, which is a trusted party for
  matching, settlement and payouts in every model.
- No privacy. Transfers are public and addresses linkable; in a small group, linkage readily becomes
  identity.
- No proof that rules are fair, that an outcome is *true*, or that settlement was computed correctly — only
  that a record existed unaltered since a given time.
- No guaranteed confirmation time. On a healthy network transactions execute within seconds; if validators
  are unavailable the network can stall.

The details and options are in [chain integration concepts](../architecture/chain-integration-concepts.md).

## 8. Success, in the first six months (proposed)

Not growth targets, but evidence the core loop works:

- At least one community runs for **8 consecutive weeks** with markets created by more than one person.
- **≥ 60 %** of invited members place at least one prediction; **≥ 30 %** are active in week 4.
- **≥ 90 %** of markets resolve without dispute; every dispute is closed within its window.
- Zero incidents of a market that hurt someone (harassment, private-life exposure) — or, if one occurs,
  a recorded fix to the rules that caused it.
- A second, unrelated community (not colleagues) runs at least 4 weeks.

## 9. Related documents

[Positioning](positioning.md) · [User journeys](user-journeys.md) · [Feature inventory](feature-inventory.md) ·
[Product risks](product-risks.md) · [UX concepts](ux-concepts.md) · [Roadmap](../plans/roadmap.md) ·
[M0.1 report](../research/m0.1-product-research-report.md)
