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
prototype and closed alpha use **points**, which are not YAP and will not be converted into anything. YAP
and YapChain come in later, in stages, and YAP balances only ever appear together with a way to withdraw
them to your own wallet (D3).

## Status

- **M0.1** product research — accepted (`2d74c42`).
- **M0.2** market economics and simulation — accepted (`609031f`), integrated into main.
- **M0.3** architecture, Web3 and privacy — accepted (`a903e49`, with clarifications in `7eb28c5`).
- **M0.4** interactive UX prototype — reviewed; **M0.4.1** visual and UX refinement ("Social Ledger") complete,
  awaiting owner acceptance ([prototype](prototype/README.md), [M0.4 report](docs/research/m0.4-prototype-report.md),
  [M0.4.1 report](docs/research/m0.4.1-refinement-report.md), [before/after](docs/design/before-after-m0.4.1.md)).

Approved baseline: private communities, adult-only play money, binary pari-mutuel pools and two-person
challenges, zero rake, no operator liquidity, separate results and skill (Brier) leaderboards, 1 000
non-convertible points for the prototype. The only code is the M0.2 simulator and the M0.4 UX prototype (mocked data, no backend). Chain integration beyond the points
prototype depends on the YapChain SDK (YapChain M2.8.5), which does not exist yet.

## Documents

| | |
|---|---|
| [Prototype](prototype/README.md) | Runnable M0.4 UX prototype: `cd prototype && npm ci && npm run dev` |
| [M0.4 report](docs/research/m0.4-prototype-report.md) | Prototype results, verification, UX decisions; [design notes](docs/design/visual-identity.md), [screens](docs/design/screen-inventory.md), [experiments](docs/design/ux-experiments.md), [validation script](docs/research/m0.4-validation-script.md) |
| [Decision register](docs/product/decision-register.md) | All decisions with options, dependencies and status |
| [Roadmap](docs/plans/roadmap.md) | Acceptance record, milestones, M0.4 scope, proposed M0.5, alpha plan, SDK dependencies |
| [M0.3 architecture report](docs/research/m0.3-architecture-report.md) | Accepted architecture, trade-offs, open decisions, acceptance clarifications (§12) |
| [Architecture](docs/architecture/) | System design, domain model, chain integration, wallet, accounting, privacy, verification, resolution, threat model, deployment, [ADRs](docs/architecture/adr/README.md) |
| [M0.2 recommendation](docs/research/m0.2-recommendation.md) | Market mechanism, fees, reputation; simulator in [research/economics](research/economics/README.md) |
| [M0.1 report](docs/research/m0.1-product-research-report.md) | Product findings, MVP scope, non-goals, assumptions |
| [Competitive landscape](docs/research/competitive-landscape.md) | Graded competitive research |
| [Product documents](docs/product/) | Vision, positioning, journeys, features, risks, UX concepts |
| [Feasibility checks](research/feasibility/) | F1: Web Crypto Ed25519 vs YapChain vectors |

## Related projects

[YapChain](https://github.com/MarvinParanoid/YapChain) (blockchain, YAP currency) · YapWallet, YapScan,
YapLab (planned) · Yapped (social quote archive).
