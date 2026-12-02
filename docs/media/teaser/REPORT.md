# YapBet teaser — implementation report

Branch `promo/teaser-yapchain-first` (worktree `~/Projects/YapBet-teaser`, from `30e7426`). Local commits only:
nothing pushed, merged or deployed, and the active M1.2 worktree was not touched. No backend, gateway, ledger or
database code changed, and the accepted economic model is unchanged.

## What was built

**Demo build (`demo/`).** A separate copy of the M0.4.1 prototype; `prototype/` is restored byte-for-byte and stays
the frozen reference.

- YAP replaces points. Amounts are integer yip with exact decimal parsing and formatting.
- One balance per member across communities, a one-time 100 YAP welcome grant (joining never moves YAP), stakes
  0.01–25 YAP, quick amounts 0.5 / 1 / 5 / 10 YAP.
- A YAP coin icon derived from the logo.
- A wallet: available / locked / held, Add YAP (reserve address, deposit code, CLI example), Send to your wallet
  (fee preview), history.
- Simulated deposits and withdrawals with mock `yap_tx_id` / CometBFT hashes, block heights and valid Bech32m
  `tyap1…` addresses; every one is labelled "Simulated". Stakes and payouts never carry chain ids (Model A).
- RU/EN localisation kept; YAP copy follows CP-1…CP-8.
- The «Подливычи» community: 12 fictional members, the 12 requested markets, a challenge, and season history tuned
  so the meme figures are real state.
- Runs on port 4174 with its own storage key, so it does not collide with the prototype.

**Media.**
- RU and EN GIFs (≈22 s, < 5 MB) plus MP4 and WebM originals.
- 36 screenshots covering the 8 required screens (+ wallet after payout), RU/EN × desktop/mobile.
- 3 covers, 6 slogan cards, 2 end cards.
- Contact sheet, a self-contained review page, and the proposed README section.
- All produced by `demo/e2e/teaser.spec.ts` and the scripts in `docs/media/teaser/src/`.

## Checks

| Suite | Result |
|---|---|
| `prototype/` (frozen) `npm run check` / Playwright | unchanged code; 832 unit tests, 24 browser tests (flows A–I, axe a11y, keyboard, 360–430 px, EN/RU/pseudo-locale) pass |
| `demo/` `npm run check` | lint, typecheck, build; 840 unit tests pass (the M0.4.1 suite in yip + 8 teaser invariants: exact YAP parsing, address/tx-id formats, 420.69 start, 69/404/1 337 figures, solvency and stake limits, 10 → 15 YAP payout, cent-exact history, withdrawal lifecycle) |
| `demo/` Playwright | 25 browser tests pass (flows A–I updated for YAP, new wallet flow W, the full a11y suite) |
| `tools/check_links.py` | 0 broken links |

## Limits and open points

- The demo is not in CI: the CI jobs cover `prototype/` only. A `demo` job can be added if the build should stay
  green on `main`.
- Copy has had no native RU or legal review, as for the prototype.
- The promotional slogans conflict with the product copy rules by design (owner decision). They are confined to
  marketing frames.
- Screens are rendered in the light theme only.
