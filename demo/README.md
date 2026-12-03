# YapBet demo build (YapChain-first teaser)

A **separate demo build** of the accepted M0.4.1 interactive prototype, refreshed for the YapChain-first teaser.
The accepted prototype in [`prototype/`](../prototype/README.md) stays the frozen implementation reference (FE-1);
nothing here changes it, and this build is not the production frontend (that is `web/`, M1.10+).

**It is not a production application and not a live product.** All data is fictional and lives in the browser's
local storage; there is no server, no accounts and no blockchain connection.

What differs from the prototype:

- Points are replaced by native **YAP**: amounts in yip (1 YAP = 10⁶ yip, exact decimal parsing and formatting),
  one balance per member across communities, a one-time 100 YAP welcome grant (joining never moves YAP), stakes
  0.01–25 YAP, quick amounts 0.5 / 1 / 5 / 10 YAP, and a YAP coin icon built from the logo.
- A wallet (`#/wallet`): available / locked / held, Add YAP (reserve address, deposit code, CLI example), Send to your
  wallet (fee preview), history. Deposits and withdrawals are **simulated**: mock `yap_tx_id` / CometBFT hashes, mock
  block heights and Bech32m `tyap1…` addresses nobody holds keys for. Nothing is sent to YapChain.
- A fictional 12-member community «Подливычи» (Podlivychi) with absurd corporate markets for the teaser. They are
  seeded directly and do not change the accepted market policy (D6). Mentions of Claude are jokes and imply no
  affiliation with or endorsement by Anthropic.
- The seed is tuned so the teaser figures are real state: Alex starts at 420.69 YAP; 69 settled markets, 404
  predictions and 1 337 YAP in open markets; a 10 YAP prediction in Sprint 42 pays 15 YAP (425.69 YAP).
  `src/state/teaser.test.ts` pins these figures.

## Public demo (GitHub Pages)

The static build is published at **https://marvinparanoid.github.io/YapBet/** by
[`.github/workflows/demo-pages.yml`](../.github/workflows/demo-pages.yml). It runs on a push to `main` that changes
`demo/**` (or the workflow) and on manual dispatch; backend-only changes do not trigger it, and `ci.yml` is unaffected.
Only `demo/dist` is uploaded (the workflow fails if it contains anything other than HTML, JS, CSS and fonts).

The public build shows a slim **"Interactive demo · Simulated YAP"** strip on every screen. Its **About this demo**
dialog explains that no blockchain transactions occur, no wallet or registration is needed, balances are simulated
and the demo is not the upcoming closed beta, and offers **Reset demo** (back to the first visit, keeping language and
theme). State stays in the browser's `localStorage` under the key `yapbet-demo`.

Static hosting works without a server because assets use relative URLs (`base: './'`), navigation uses hash routes
(`#/c/…`, so reloads and direct links never hit a missing path), and fonts are bundled.

Preview exactly as Pages serves it, under the `/YapBet/` subpath:

```sh
npm run build
npm run preview:pages   # http://localhost:4175/YapBet/
npm run e2e:pages       # builds, serves under /YapBet/ and runs e2e/pages.spec.ts on desktop and a 375 px phone
PAGES_URL=https://marvinparanoid.github.io/YapBet/ npm run e2e:pages   # same checks against the live site
```

`e2e/pages.spec.ts` checks the demo notice and its dialog, a prediction with stake and forecast, simulated deposit and
withdrawal, a receipt, reload persistence and a direct link in a new tab, EN/RU switching, keyboard access, reset, and
fails on any console error or warning, any HTTP error, any request to another origin and any horizontal overflow.
`SHOTS_DIR=…` saves desktop and mobile screenshots.

Teaser media and how to regenerate them: [docs/media/teaser](../docs/media/teaser/README.md).

## Run it

Requirements: Node.js 20 or newer (developed with Node 26.13) and npm.

```sh
cd demo
npm ci            # install the pinned dependencies
npm run dev       # http://localhost:5173 (hot reload; stop the prototype's dev server first)
```

Production-like build and preview:

```sh
npm run build     # type check + bundle into dist/
npm run preview   # http://localhost:4174 (the prototype uses 4173)
```

Checks:

| Command | What it does |
|---|---|
| `npm run lint` | ESLint (TypeScript and React hooks rules) |
| `npm run typecheck` | `tsc -b` for the app, tests and configs (no output files) |
| `npm test` | Vitest: settlement port against 800 cases generated from the M0.2 Python reference, the owner's flows A–I and the M0.4.1 rules on the state model (in yip), plus the teaser invariants — exact YAP parsing/formatting, address and tx-id formats, seed figures, the 10 YAP → 15 YAP payout (840 tests) |
| `npm run check` | lint + typecheck + test + build |
| `npm run e2e:pages` | Playwright: the public demo under the `/YapBet/` subpath, desktop and phone (10 tests; see above) |
| `npm run e2e` | Playwright: flows A–I and the wallet flow W through the UI, axe WCAG 2.1 A/AA in light and dark, keyboard, reduced motion, fixed bars not covering actions at 360/390/430 px, no overflow in EN/RU/pseudo-locale (25 tests). Uses Chromium from the Playwright cache; run `npx playwright install chromium` once if it is missing |
| `REC_DIR=… npm run teaser` | Teaser screenshots, recordings, covers and contact sheet (see [docs/media/teaser](../docs/media/teaser/README.md)) |

Regenerating the M0.2 reference fixtures (only needed if the Python reference changes):

```sh
python3 scripts/gen_m02_fixtures.py   # writes src/domain/fixtures/m02-reference.json
```

## Walking through it

On first start you see the welcome screen (name, language, adult confirmation). You are **Alex Rivera**, a member of
three fictional communities with an invitation to a fourth. The yellow **⚙ Prototype** button (top bar on phones)
opens the prototype controls:

- **Acting as** — switch person to play the other side of a flow (e.g. accept your own challenge as Sam).
- **Prototype clock** — skip ahead to close markets, end dispute windows and let offers expire.
- **UX experiments** — alternate flows (see [UX experiments](../docs/design/ux-experiments.md)). Defaults are the
  owner's provisional M0.4.1 defaults: optional forecast, both pool figures, "Names hidden", confirmation step,
  concise receipt.
- **Display** — language (EN/RU), theme (system/light/dark), +40 % long-string pseudo-locale.
- **States** — slow network, fail the next action, loading skeletons.
- **Reset** — back to the seeded state as an existing member, or as a brand-new user with only invitations.

Suggested starting points (all are listed in "Waiting for you" on the home screen):

| Flow | Where |
|---|---|
| A. Join and receive 1 000 points | Home → Invitations → *Allotment No. 9* |
| B. Market end to end | Lighthouse → New market; predict; act as another member for the other side; clock +3 days twice; act as the resolver; propose; "Skip to end of window" |
| C. Partial challenge acceptance | Lighthouse → Challenges → *coffee machine* (Sam's offer to you) |
| D. One-sided refund | Lighthouse → *office ficus* (you are the resolver) |
| E. Cancel an invalid market | Lighthouse → *Riga meetup* → Cancel market |
| F. Dispute | Lighthouse → *release 4.2* → Dispute; act as Mira to review |
| G. Leaderboards | Lighthouse → Leaderboards → Results / Forecasting |
| H. Receipt | any market you predicted in → Your receipts |
| I. Hidden Identity | Lighthouse → *demo* (totals shown); Book Club → *Master and Margarita* (too few to show); Padel (unavailable: 3 members) |

## Structure

```
src/domain/      settlement port (pool, challenge, Brier) — mirrors the M0.2 Python reference
src/state/       types, validated actions (logic.ts), seed data, selectors, React store
src/i18n/        en.ts and ru.ts (ru is type-checked against en for completeness)
src/screens/     screens; src/ui/ shared components, router, prototype panel
e2e/             Playwright flows, accessibility and screenshot specs
scripts/         M0.2 fixture generator (Python, reads research/economics)
```

## What is mocked (and must not be read as a design decision)

| Area | Prototype behaviour | Real system (M0.5+) |
|---|---|---|
| Storage | Whole state in `localStorage`, one browser, one "device" | PostgreSQL ledger and evidence log (D16/D17) |
| Identity | No authentication; "Acting as" switches person freely | Magic link + optional passkey (D5, proposed) |
| Time | A prototype clock skipped by hand; deadlines run when it moves | Server time; worker jobs |
| Ids | Seeded items have readable ids; new items get sequential ids | Opaque ids |
| Receipts and log | **Mock digests (FNV-based), no signatures**, clearly labelled | SHA-256 tagged hashes, Ed25519, JCS (M0.5, D23) |
| YAP wallet | Balances in yip in the browser; deposits arrive only through a prototype button; withdrawals get mock `yap_tx_id` / CometBFT hashes and a mock block height and turn "Confirmed" when the prototype clock moves; reserve address and deposit code are demo values nobody holds keys for | Reserve-backed ledger, chain gateway and watcher on YapBet's own node (YapChain-first, Model A) |
| Hidden Identity | Aggregates computed in the browser from full data | Server computes and returns only aggregates |
| Evidence | Only a label and an optional link; files are not uploaded | File storage with limits |
| Prohibited topics | A short keyword list (EN/RU), intentionally incomplete | Policy + checks + reports (D6) |
| Member consent | Assumed when a member is selected as the subject | Consent request flow |
| Dispute votes | Close when everyone eligible voted or after 48 h on the clock | Same rule, server-enforced |
| Challenges | A disagreement without a referee voids at once; the "jointly accepted member" step is skipped | Full procedure (resolution-and-disputes §4) |
| Resolver unavailable | Admin fallback after resolve-by + 72 h; automatic void after a second grace period is not implemented | Full procedure |
| Notifications, digests, comments moderation, leaving or creating communities, invite links, export | Not implemented or a toast only | Later milestones |
| Copy | Prototype copy, not reviewed by a native editor or legal | Review before alpha |

Settlement arithmetic is **not** mocked: pools, one-sided refunds, event voids, the event-time cutoff, partial
challenge matching and Brier scores use the accepted M0.2 rules and are tested against the Python reference.
