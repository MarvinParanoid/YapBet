# YapBet

**Social prediction markets for communities.**

*Put your points where your mouth is.* · *Отвечай за свои слова — очками.*

[![CI](https://github.com/MarvinParanoid/YapBet/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/MarvinParanoid/YapBet/actions/workflows/ci.yml)

> **Status: interactive prototype, not a production service.** What runs today is a clickable React/TypeScript
> prototype on fictional data stored in your browser. There is no server, no accounts, no real signatures and
> **no blockchain integration**. Production work starts after the M0.5 specification is accepted.

## Vision

Someone in the team chat says "no way that ships before the 15th". In YapBet that becomes a market with written
rules, a named resolver and a close date. Members of the group predict with play-money points, the resolver
settles it with evidence, anyone who predicted can dispute it, and every prediction gets a receipt. Over time the
group sees both who ends up ahead and who forecasts well — two different things, shown separately.

YapBet is for private groups that already exist: colleagues, friends, clubs. It is adult-only and it is **not
gambling**: points have no cash value, cannot be bought, sold or redeemed, and there are no prizes.

## Core features (as designed and prototyped)

- **Private communities** with invitations, house rules and a starting allowance of 1 000 points per community.
- **Binary markets** settled as user-funded pari-mutuel pools: zero rake, no house money, one-sided pools refunded.
- **Personal challenges** between two members, with partial matching and a confirmation step.
- **Optional probability forecasts**, scored with the Brier score only when given.
- **Resolution with evidence**, a dispute window and independent review.
- **Two leaderboards**: results (points) and forecasting accuracy (Brier), never combined.
- **"Names hidden" markets**: other members see totals, not who predicted what (an interface-level mode, not
  cryptographic anonymity).
- **Receipts** for every prediction and a community log (operator-signed in the MVP; mock in the prototype).
- **Russian and English**, light and dark themes, phone and desktop layouts.

## Screenshots

The "Social Ledger" visual direction (accepted working default D28). All people and communities are fictional.

| Community feed | Market and prediction |
|---|---|
| ![Community feed with market cards, live challenges and recent activity](docs/design/screenshots/m0.4.1/d04-community-feed.jpg) | ![Market page with the prediction card, pool share, current payout and group forecast](docs/design/screenshots/m0.4.1/d05-market-predict.jpg) |
| **Challenge with partial matching** | **Forecasting leaderboard** |
| ![Two-person challenge being accepted for part of the stake](docs/design/screenshots/m0.4.1/d09-challenge-accept-partial.jpg) | ![Forecasting board ordered by Brier score with provisional labels](docs/design/screenshots/m0.4.1/d19-board-forecasting.jpg) |

On a phone (390 px, 360 px, and Russian dark theme):

| Feed | Prediction | Challenge review | Рынок (RU, dark) |
|---|---|---|---|
| ![Community feed on a phone](docs/design/screenshots/m0.4.1/m04-community-feed.jpg) | ![Prediction form on a 360 px phone](docs/design/screenshots/m0.4.1/m16-360-market-predict.jpg) | ![Challenge review step on a 360 px phone](docs/design/screenshots/m0.4.1/m17-360-challenge-review.jpg) | ![Market in Russian, dark theme](docs/design/screenshots/m0.4.1/m21-ru-dark-market.jpg) |

More: [all M0.4.1 screenshots](docs/design/screenshots/m0.4.1/), [before and after M0.4.1](docs/design/before-after-m0.4.1.md),
[screen inventory](docs/design/screen-inventory.md).

## Run the prototype locally

Requirements: Node.js 20 or newer (CI uses 26.13.1) and npm.

```sh
cd prototype
npm ci           # pinned dependencies from package-lock.json
npm run dev      # http://localhost:5173
```

You start as a fictional member of three communities. The yellow **⚙ Prototype** button lets you switch person,
move the clock forward, try the UX experiments, change language and theme, and reset. A walkthrough of flows A–I
is in the [prototype README](prototype/README.md).

Checks (the same ones CI runs):

```sh
cd prototype
npm run check                                     # lint, type check, unit tests, build
npx playwright install chromium                   # once
npm run e2e                                       # flows A–I, accessibility, mobile layout (Chromium)

cd ../research/economics
python3 -m unittest discover -s tests -t .        # M0.2 economics tests (standard library only)

cd ../..
python3 prototype/scripts/gen_m02_fixtures.py     # regenerates the reference fixtures; git diff must be empty
python3 tools/check_links.py                      # documentation links
```

## Architecture

Planned production architecture (accepted in M0.3; specified in M0.5):

- **Modular monolith** (D16): Python/FastAPI API and a background worker, PostgreSQL, React/TypeScript frontend
  (D17).
- **Ledger-first accounting**: integer points, immutable entries, per-community balances, settlement that can be
  retried without paying twice.
- **Verifiable records**: operator-signed prediction receipts and an append-only community log that members can
  check (D23). They show what the operator accepted and in what order — not that an outcome is true.
- **Privacy by construction**: in names-hidden markets the server returns only coarse aggregates; hiding is never
  left to the frontend.

Today's code:

| Path | What it is |
|---|---|
| [prototype/](prototype/README.md) | M0.4 interactive UX prototype (React 19, TypeScript, Vite); mocked data in `localStorage`; settlement port tested against the M0.2 reference |
| [research/economics/](research/economics/README.md) | M0.2 market-economics simulator and reference settlement rules (Python, standard library) |
| [research/feasibility/](research/feasibility/) | Small feasibility checks (Web Crypto Ed25519) |
| [tools/](tools/check_links.py) | Repository checks |

## Relationship to YapChain

YapBet is part of the [YapChain](https://github.com/MarvinParanoid/YapChain) ecosystem, but **the points-based
product does not use or depend on YapChain**. Points are not YAP and will never be converted into YAP.

Blockchain integration is a later, separately approved stage (D3): first public anchoring of the community log
(S1), then optional YAP play with deposits and withdrawals introduced together (S2). None of it is built, and it
waits for the YapChain SDK. See [chain integration](docs/architecture/chain-integration.md).

## Development status

| Milestone | Status |
|---|---|
| M0.1 Product research | accepted |
| M0.2 Market economics and simulation | accepted |
| M0.3 Architecture, Web3 and privacy | accepted |
| M0.4 Interactive UX prototype + M0.4.1 refinement | accepted 2026-12-02 (`b09b8c5`) |
| M0.5 MVP specification | complete, awaiting owner acceptance ([report](docs/research/m0.5-specification-report.md), [docs/spec](docs/spec/README.md)) |
| M1 Points-based MVP implementation | not started |

Details: [roadmap](docs/plans/roadmap.md), [decision register](docs/product/decision-register.md).

## Prototype limitations

- **Not a product.** No backend, database, authentication, email, notifications or moderation tools.
- **Mock data and mock cryptography.** Everything lives in one browser's `localStorage`; receipts use mock
  digests without signatures and are labelled as such.
- **No blockchain**, no wallet, no YAP.
- **Names-hidden markets are simulated in the browser**, which holds all the data; the real system must compute
  aggregates on the server.
- **No user research yet.** The UX defaults (D28–D34) are accepted working defaults, not validated findings.
  Tested in Chromium only; Russian copy has not been reviewed by a native editor.
- Settlement arithmetic is real: it follows the accepted M0.2 rules and is checked against 800 reference cases.

The full list is in the [prototype README](prototype/README.md#what-is-mocked-and-must-not-be-read-as-a-design-decision).

## Documents

| | |
|---|---|
| [MVP specification](docs/spec/README.md) | M0.5: requirements, state machines, database, API, security, privacy, formats, tests, operations, M1 roadmap, [decisions](docs/spec/decisions.md) |
| [Decision register](docs/product/decision-register.md) | All decisions with status |
| [Roadmap](docs/plans/roadmap.md) | Acceptance record and milestones |
| [Architecture](docs/architecture/) | System design, domain model, accounting, privacy, verification, resolution, threat model, [ADRs](docs/architecture/adr/README.md) |
| [M0.4 report](docs/research/m0.4-prototype-report.md) · [M0.4.1 report](docs/research/m0.4.1-refinement-report.md) | Prototype results and UX decisions; [visual identity](docs/design/visual-identity.md), [UX experiments](docs/design/ux-experiments.md), [validation script](docs/research/m0.4-validation-script.md) |
| [M0.3 report](docs/research/m0.3-architecture-report.md) | Architecture decisions and trade-offs |
| [M0.2 recommendation](docs/research/m0.2-recommendation.md) | Market mechanism, fees and reputation |
| [M0.1 report](docs/research/m0.1-product-research-report.md) · [competitive landscape](docs/research/competitive-landscape.md) | Product research |
| [Product documents](docs/product/) | Vision, positioning, journeys, features, risks |

## Related projects

[YapChain](https://github.com/MarvinParanoid/YapChain) (blockchain and the YAP currency) · YapWallet, YapScan,
YapLab (planned) · Yapped (social quote archive).
