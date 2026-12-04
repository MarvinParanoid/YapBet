# YapBet web (Standalone alpha, foundation)

Vite + React + TypeScript client for the closed Standalone alpha. Dark only (YapChain-Ecosystem graphite and
acid-lime identity, IBM Plex). Normal gameplay UI is infrastructure-agnostic: YAP is shown like any in-app
currency; the currency disclosure lives in the onboarding card, the rules page and (later) technical views only.

- `npm run api:generate` / `npm run api:check`: `src/api/schema.ts` is generated from the frozen
  `docs/spec/openapi/yapbet-api.yaml` with openapi-typescript; `openapi-fetch` is the runtime. CI fails if it drifts.
- `npm run check`: api check, lint, typecheck, unit tests, build. `npm run e2e`: Playwright against a local backend
  stack (`e2e/stack/stack.py`, PostgreSQL container `yapbet-alphac-pg` on 127.0.0.1:55442, dev file mail sink, test
  clock). Never the real VPS.
- `src/features.ts`: flags for surfaces that wait on contracts that are not frozen (capabilities, leaderboard,
  exclusions PF-01/02, D86 consent drafts, welcome amount, receipts). They render placeholders and make no API call.
- Screens (12): Auth, Invitation, Home, Community, Create, Market, Challenge, Balance, Account, Rules, System
  states, Staff console (placeholder).
