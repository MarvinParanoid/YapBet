# YapBet M0.4 — interactive UX prototype

A clickable React/TypeScript prototype of YapBet's points-only (S0) experience, built to evaluate the user
experience before production API and database design (M0.5). **It is not a production application.** All data is
fictional and lives in the browser's local storage; there is no server, no accounts, no wallet and no blockchain.

## Run it

Requirements: Node.js 20 or newer (developed with Node 26.13) and npm.

```sh
cd prototype
npm ci            # install the pinned dependencies
npm run dev       # http://localhost:5173 (hot reload)
```

Production-like build and preview:

```sh
npm run build     # type check + bundle into dist/
npm run preview   # http://localhost:4173
```

Checks:

| Command | What it does |
|---|---|
| `npm run lint` | ESLint (TypeScript and React hooks rules) |
| `npm run typecheck` | `tsc -b` for the app, tests and configs (no output files) |
| `npm test` | Vitest: settlement port against 800 cases generated from the M0.2 Python reference, plus the owner's flows A–I and the M0.4.1 rules on the state model (832 tests) |
| `npm run check` | lint + typecheck + test + build |
| `npm run e2e` | Playwright: flows A–I through the UI, axe WCAG 2.1 A/AA in light and dark, keyboard, reduced motion, fixed bars not covering actions at 360/390/430 px, no overflow in EN/RU/pseudo-locale (24 tests). Uses Chromium from the Playwright cache; run `npx playwright install chromium` once if it is missing |
| `npm run screenshots` | Re-captures `docs/design/screenshots/m0.4.1/` (53 images) |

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
