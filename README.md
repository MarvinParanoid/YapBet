# YapBet

Social prediction markets for private communities — teams, friends, hobby groups — using the
play-money YAP currency of the YapChain ecosystem.

> Turn any disagreement into a verifiable prediction market. *Put your YAP where your mouth is.*

Someone in the chat says "no way that ships before the 15th". In YapBet that becomes a market with
written rules, a named resolver and a close date. Members predict with play money, the resolver settles it
with evidence, anyone who predicted can dispute it, and every receipt and resolution goes into a signed,
append-only record. Over time the group sees both who ends up ahead and who forecasts well. Nobody needs to
install a wallet or learn crypto vocabulary to play.

**Not** gambling: play money has no cash value, cannot be bought or redeemed, and there are no prizes. The
prototype and closed alpha use **points**, which are not YAP and will not be converted into anything. How
and when YAP and YapChain come in is undecided (D3, M0.3).

## Status

**M0.1 — product research and vision, accepted and closed at `2d74c42`.** Approved: D1 (private social
prediction markets for existing communities), D4 (points-based prototype and alpha before the SDK) and D6
(member consent; prohibited personal topics), D12 (keep the name) and D14 (adult-only) — see the
[decision register](docs/product/decision-register.md). There is no production code and no technology stack.
Chain integration beyond the alpha depends on the YapChain SDK (YapChain M2.8.5), which does not exist yet.

## Documents

| | |
|---|---|
| [M0.1 report](docs/research/m0.1-product-research-report.md) | Findings, direction, MVP scope, non-goals, decisions, assumptions |
| [Decision register](docs/product/decision-register.md) | D1–D15 with options, dependencies and status |
| [Competitive landscape](docs/research/competitive-landscape.md) | Polymarket, Kalshi, Manifold, Metaculus, GJO, Twitch, bots, corporate and discontinued markets |
| [Vision](docs/product/vision.md) | Problem, principles, personas, why YapChain (and its limits) |
| [Positioning](docs/product/positioning.md) | Five alternatives compared; recommendation |
| [User journeys](docs/product/user-journeys.md) | Ten journeys from invite to weekly digest |
| [Feature inventory](docs/product/feature-inventory.md) | Prioritised features and excluded mechanics |
| [Product risks](docs/product/product-risks.md) | Risk register and legal questions for qualified review |
| [UX concepts](docs/product/ux-concepts.md) | Screen inventory and low-fidelity wireframes |
| [Roadmap](docs/plans/roadmap.md) | Milestones, alpha validation plan, YapChain SDK dependencies |
| [Chain integration concepts](docs/architecture/chain-integration-concepts.md) | YapChain facts, models I0–I4, what verification can and cannot show |

## Related projects

[YapChain](https://github.com/MarvinParanoid/YapChain) (blockchain, YAP currency) · YapWallet, YapScan,
YapLab (planned) · Yapped (social quote archive).
