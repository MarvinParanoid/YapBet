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
| `demo/` teaser recording | the recorded sidebar balance is checked to be exactly 420.69 → 410.69 → 425.69 (RU and EN) |
| `tools/check_links.py` | 0 broken links |

## Corrections after the visual review

- **Balance in the GIF.** The GIFs briefly showed 295.379775 YAP during the resolution step. Cause: the
  recording used the prototype's "Acting as" switch so the resolver could propose the outcome, and the sidebar
  shows the acting person's balance; it was Ivan Petrovich's own, unchanged balance. There was no accounting
  inconsistency: state replay gives Alex 420.69 → 410.69 → 425.69 and the resolver an unchanged 295.379775. Fix:
  the camera stays on Alex's account; the proposal is entered with recording stopped; a guard in the recording test
  fails if the sidebar shows any other value. The GIFs are 21.5 s and about 4.1 MB.
- The root README now has the Preview section (English GIF, Russian linked).
- A `demo` CI job was added.

## Limits and open points

- CI covers the demo with a lightweight `demo` job (lint, types, unit tests, build); its browser suite runs locally.
- The GitHub social preview (`cover.png`) has to be uploaded by hand in the repository settings.
- Copy has had no native RU or legal review, as for the prototype.
- The promotional slogans conflict with the product copy rules by design (owner decision). They are confined to
  marketing frames.
- Screens are rendered in the light theme only.
