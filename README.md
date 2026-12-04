# YapBet

**Social prediction markets for communities.**

*Put your YAP where your mouth is.* · *Отвечай за свои слова — YAP.*

[![CI](https://github.com/MarvinParanoid/YapBet/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/MarvinParanoid/YapBet/actions/workflows/ci.yml)

> **Status: interactive prototype, not a production service.** What runs today is a clickable React/TypeScript
> prototype on fictional data stored in your browser. There is no server, no accounts, no real signatures and
> **no blockchain integration yet**. The product is being specified **YapChain-first**: native testnet YAP is its
> only currency (M0.5.1, accepted). Nothing is deployed and no real users are admitted.

## Preview

<p align="center">
  <img src="docs/media/teaser/yapbet-teaser-en.gif" width="960"
       alt="YapBet prototype: a team community's prediction feed, a 10 YAP prediction on 'Will we soil ourselves in Sprint #42?', its receipt, the market resolved YES with a 15 YAP payout, and the wallet balance going from 420.69 to 425.69 YAP">
</p>

<p align="center"><b>YapBet — Put your YAP where your mouth is.</b></p>

**[Try the interactive demo →](https://marvinparanoid.github.io/YapBet/)** It runs entirely in your browser: fictional
communities and markets, simulated YAP, no wallet and no registration. It is not the upcoming closed beta.

> **Prototype preview.** A fictional team («Подливычи» / Podlivychi) in the YapChain-first demo build
> (`demo/`) of the interactive prototype. YAP balances,
> deposits and withdrawals are **simulated** with mock YapChain test-network identifiers; nothing is sent to a
> network, YAP on the test network has no money value, and YapBet is not a live product. Mentions of Claude are jokes
> and imply no affiliation with or endorsement by Anthropic.
> [Русская версия (GIF)](docs/media/teaser/yapbet-teaser-ru.gif) ·
> [About the teaser](docs/media/teaser/README.md)

| Community feed | Resolved market and payout | YAP wallet |
|---|---|---|
| <img src="docs/media/teaser/screens/desktop-community-feed.png" alt="Podlivychi market feed with 69 settled markets, 404 predictions and 1,337 YAP in open markets"> | <img src="docs/media/teaser/screens/desktop-resolved-payout.png" alt="Sprint #42 resolved YES with a 15 YAP payout"> | <img src="docs/media/teaser/screens/desktop-yap-wallet.png" alt="YAP wallet with 420.69 YAP available and simulated test-network transactions"> |

<p align="center">
  <img src="docs/media/teaser/screens/mobile-yap-prediction.png" width="260" alt="Placing a 10 YAP prediction on a phone">
  &nbsp;&nbsp;
  <img src="docs/media/teaser/screens/mobile-challenge.png" width="260" alt="A person-to-person challenge on a phone">
</p>

## Vision

Someone in the team chat says "no way that ships before the 15th". In YapBet that becomes a market with written
rules, a named resolver and a close date. Members of the group predict with testnet YAP, the resolver
settles it with evidence, anyone who predicted can dispute it, and every prediction gets a receipt. Over time the
group sees both who ends up ahead and who forecasts well — two different things, shown separately.

YapBet is for private groups that already exist: colleagues, friends, clubs. It is adult-only. Its only currency is
native **YAP on the YapChain testnet**: there is no fiat conversion, no purchase or redemption for money, no prizes, no
YapBet token and no community currency. Whether transferable testnet YAP changes the legal assessment is an open
question; no real users are admitted until it is answered.

## Core features (as designed and prototyped)

- **Private communities** with invitations and house rules.
- **Native YAP**: deposit from your own wallet, start with a welcome grant of testnet YAP, withdraw to your own wallet
  at any time; one YAP balance across communities.
- **Binary markets** settled as user-funded pari-mutuel pools: zero rake, no house money, one-sided pools refunded.
- **Personal challenges** between two members, with partial matching and a confirmation step.
- **Optional probability forecasts**, scored with the Brier score only when given.
- **Resolution with evidence**, a dispute window and independent review.
- **Two leaderboards**: results (YAP) and forecasting accuracy (Brier), never combined; forecasts without a stake count
  for accuracy.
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

Planned production architecture (M0.3 style and stack; YapChain-first specification accepted in M0.5.1):

- **Modular monolith** (D16): Python/FastAPI API and a background worker, PostgreSQL, React/TypeScript frontend
  (D17).
- **Reserve-backed YAP ledger**: integer yip, immutable entries, every balance backed by YAP in YapBet's reserve on
  YapChain, settlement that can be retried without paying twice, reconciliation against the chain that fails closed.
- **Chain gateway**: a separate process with its own full node; deposits credited only when final; withdrawals
  signed once per obligation and never re-sent with a new nonce while an earlier attempt could still execute.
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
| [backend/](backend/README.md) | Backend (FastAPI, worker, PostgreSQL migrations, idempotency, outbox, jobs) with the reserve-backed YAP ledger, deposits, withdrawals and freezes (M1.2, internal; no public wallet API yet) |
| [libs/canonical/](libs/canonical/) | Canonical receipt and log formats (verified against all spec vectors) |
| [gateway/](gateway/) | Chain gateway: signing service on the YapChain CLI (test wallets only so far), watcher, reconciliation, fake chain and localnet adapter, read-only transaction decoder; pin in [ops/yapchain.lock](ops/yapchain.lock) |
| [tools/](tools/check_links.py) | Repository checks |

## Relationship to YapChain

YapBet is meant to be the first flagship consumer of [YapChain](https://github.com/MarvinParanoid/YapChain),
YapWallet and YapScan. **YapChain is a mandatory component** (owner decision, 2026-12-02): native YAP is the only
production currency, users deposit from and withdraw to wallets they control, and community logs are anchored on
YapChain. YapBet never holds users' keys and never issues YAP. None of this is built yet; it depends on parts of the
ecosystem that are still planned (a reachable testnet, wallet, explorer, faucet). See
[YapChain-first architecture](docs/architecture/yapchain-first.md) and
[ecosystem dependencies](docs/plans/ecosystem-dependencies.md).

## Development status

| Milestone | Status |
|---|---|
| M0.1 Product research | accepted |
| M0.2 Market economics and simulation | accepted |
| M0.3 Architecture, Web3 and privacy | accepted |
| M0.4 Interactive UX prototype + M0.4.1 refinement | accepted 2026-12-02 (`b09b8c5`) |
| M0.5 MVP specification (points-first) | reviewed; direction rejected by the owner |
| M0.5.1 YapChain-first realignment | accepted 2026-12-02, with corrections ([report](docs/research/m0.5.1-yapchain-first-report.md), [docs/spec](docs/spec/README.md)) |
| M1 YapChain-first MVP implementation | M1.1 accepted ([report](docs/research/m1.1-foundation-report.md)); M1.2 reserve ledger and chain gateway accepted ([report](docs/research/m1.2-reserve-ledger-report.md)); M1.3 first localnet product slice accepted ([report](docs/research/m1.3-localnet-e2e-report.md)); M1.5 accounts, communities, grants and wallet API accepted ([report](docs/research/m1.5-accounts-communities-report.md)); M1.6 markets, predictions and forecasts accepted ([report](docs/research/m1.6-markets-predictions-report.md)); M1.7 challenges accepted ([report](docs/research/m1.7-challenges-report.md)); M1.8 resolution and disputes accepted ([report](docs/research/m1.8-resolution-disputes-report.md)); **Standalone alpha** (SMTP, signed audit heads, STANDALONE mode, leaderboards, member-data tools, `deploy/`, `web/`) integrated locally, **awaiting acceptance** (not published) |

Details: [roadmap](docs/plans/roadmap.md), [decision register](docs/product/decision-register.md).

## Prototype limitations

- **Not a product.** No backend, database, authentication, email, notifications or moderation tools.
- **Mock data and mock cryptography.** Everything lives in one browser's `localStorage`; receipts use mock
  digests without signatures and are labelled as such.
- **No blockchain yet**, no wallet, no real YAP; the prototype still shows points, which the production product will not have.
- **Names-hidden markets are simulated in the browser**, which holds all the data; the real system must compute
  aggregates on the server.
- **No user research yet.** The UX defaults (D28–D34) are accepted working defaults, not validated findings.
  Tested in Chromium only; Russian copy has not been reviewed by a native editor.
- Settlement arithmetic is real: it follows the accepted M0.2 rules and is checked against 800 reference cases.

The full list is in the [prototype README](prototype/README.md#what-is-mocked-and-must-not-be-read-as-a-design-decision).

## Documents

| | |
|---|---|
| [MVP specification](docs/spec/README.md) | M0.5, realigned YapChain-first in M0.5.1: requirements, state machines, database, API, security, privacy, formats, tests, operations, M1 roadmap, [decisions](docs/spec/decisions.md) |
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
