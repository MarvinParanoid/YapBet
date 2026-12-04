# YapBet web (Standalone alpha, foundation)

Vite + React + TypeScript client for the closed Standalone alpha. Dark only (YapChain-Ecosystem graphite and
acid-lime identity, IBM Plex). Normal gameplay UI is infrastructure-agnostic: YAP is shown like any in-app
currency; the currency disclosure lives in the onboarding card, the rules page and (later) technical views only.

- `npm run api:generate` / `npm run api:check`: `src/api/schema.ts` is generated with openapi-typescript from
  `contract/yapbet-api.yaml`, a verbatim copy of `docs/spec/openapi/yapbet-api.yaml` of the alpha contract (branch
  `alpha/a` at f30b682: Stream B CF1 Standalone, Stream A CF2 D86, boards, PF-01/02); `openapi-fetch` is the runtime.
  CI fails if it drifts. When the contract changes, copy the YAML again and regenerate.
- `npm run check`: api check, lint, typecheck, unit tests, build. `npm run e2e`: Playwright against a local backend
  stack (`e2e/stack/stack.py`, PostgreSQL 18.1 container on 127.0.0.1:55442 by default, dev file mail sink, test
  clock). The stack is a STANDALONE deployment: `init-mode` with an issuance cap, an issuance of internal currency into
  the grant budget and a generous grant policy, so welcome amounts work (they wait for the inviter's account to be 7
  days old; specs move the test clock and claim them). Never the real VPS. Overrides: `E2E_BACKEND` (backend tree,
  default `../backend`), `E2E_PG_URL`, `E2E_WEB_PORT`, `E2E_API_PORT`.
- `GET /capabilities` drives the UI (`useCapabilities`): the currency name and symbol appear in the onboarding card,
  the rules page and the technical view only; ordinary gameplay writes YAP (D122). `src/features.ts` keeps one flag
  (`receipts`, a placeholder for deployments that issue account receipts); the hygiene test guards it.
- Screens (12): Auth, Invitation, Home, Community (with the Board tab), Create (with exclusions), Market (with
  consent-draft revisions), Challenge, Balance (welcome amount, technical view), Account, Rules, System states, Staff
  console (reports, held submissions, removals, closure, Standalone economy and issuance).
