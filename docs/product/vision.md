# YapBet — Product Vision

Status: **DRAFT for owner review (M0.1)**. Nothing in this document is approved. Statements marked
*assumption* need validation in the closed alpha (see [roadmap](../plans/roadmap.md)).

## 1. One sentence

YapBet turns disagreements inside a group of people who know each other into small, fair, play-money
prediction markets with clear rules, an accountable resolution and a record that nobody can quietly rewrite.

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
- **A play-money game with no cash value.** Stakes are YAP, the native currency of YapChain. YAP in YapBet
  cannot be bought for or redeemed into money, and there are no material prizes (see
  [product risks §legal](product-risks.md#13-legal-questions-requiring-qualified-review)).
- **A scorekeeper.** Over weeks and seasons the group learns who is calibrated, not just who is lucky or loud.
- **An accountable referee.** Every market has a named resolver, written criteria, a resolution deadline and
  a dispute window. Resolutions and the rules they were judged against are recorded and cannot be silently
  edited afterwards.
- **A YapChain application.** YapChain provides the currency and a tamper-evident public timeline for the
  facts that need it (what the rules were, when the market closed, how it was resolved, what the
  payouts were). The chain is infrastructure, not the product.

## 4. What YapBet is not

- Not a gambling product, sportsbook or real-money exchange. No deposits of money, no cash-out, no prizes.
- Not a public, global prediction exchange competing with Polymarket, Kalshi or Manifold for liquidity.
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
| P3 | **Crypto is invisible until it is useful.** | No seed phrase, wallet or fee is required to join, read or predict in the first version (*assumption to validate*, see open decision D2). |
| P4 | **Verifiable where it matters, private where it must be.** | Commitments to rules and outcomes can be anchored on chain; the content of private communities is not published on chain. |
| P5 | **Calibration over volume.** | Reputation rewards being right with good probabilities, not betting more often. |
| P6 | **People are not markets by default.** | Markets about a specific person's private life, health or employment need explicit safeguards (consent, restricted categories). |
| P7 | **Solo-maintainable.** | Every feature must be operable by one developer on a ~€10/month VPS. No order-matching engine, no 24/7 moderation team, no custody of real money. |

## 6. Who it is for

Primary (*assumption*): an existing small group that already argues in a chat — a team of colleagues, a
group of friends, a gaming or hobby community. Someone in the group (the **organiser**) is enthusiastic;
the rest are curious but will not install a wallet or learn trading terms.

Personas used in [user journeys](user-journeys.md):

- **Organiser (Olya)** — creates the community, invites people, writes the first markets, acts as default resolver.
- **Sceptic (Dmitri)** — joins because a colleague tagged him in a bet; never touched crypto; will leave if
  onboarding takes more than a minute.
- **Forecaster (Sam)** — enjoys probabilities and calibration, will predict on everything, wants stats.
- **Lurker (Kim)** — reads the market feed and the weekly digest, predicts rarely.

## 7. Why YapChain (and why only partly)

YapChain gives YapBet things that are hard to get otherwise for a solo developer:

- **A currency with rules the operator cannot change on a whim.** Total supply, issuance and transfers
  follow a public protocol; the YapBet operator cannot mint YAP.
- **A tamper-evident timeline.** A hash of a market's rules or of its resolution written into a
  transaction memo (protocol v2 allows up to 128 bytes on the testnet) proves *that* the text existed at that
  time and was not altered later, without publishing the text.
- **Portability.** Balances and receipts can outlive YapBet: a user can hold YAP in YapWallet and see
  history in YapScan.

YapChain does **not** give YapBet, and YapBet must not pretend it does:

- No escrow, market or settlement logic on chain. Protocol v2 has `Transfer`, `Burn` and
  `ClaimAchievement` only; YapBet introduces no new operations. Market logic runs in the YapBet service,
  which is therefore a trusted party (custody, matching, payouts).
- No privacy. Everything on chain is public and linkable.
- No proof that an outcome is *true* — only that a named resolver *declared* it at a given time.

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
