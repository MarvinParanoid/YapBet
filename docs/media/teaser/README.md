# YapBet teaser media

Promotional preview of YapBet made from the **YapChain-first demo build** ([`demo/`](../../../demo/README.md)), a
separate copy of the accepted M0.4.1 prototype. The prototype in [`prototype/`](../../../prototype/README.md) stays the
frozen implementation reference. Status: **implementation report accepted; final visual acceptance pending.**

Every product frame is a real rendering of the demo build in Chromium (Playwright), or an HTML layout that embeds
those renderings; nothing is an AI-generated mock-up. All people, the «Подливычи» (Podlivychi) community and every
transaction are fictional. YAP movements are **simulated**: mock test-network identifiers, nothing sent to
YapChain. The demo is not a live product. Covers, cards and end frames carry "Prototype · simulated test-network
YAP · no money value". Mentions of Claude are jokes and imply no affiliation with or endorsement by Anthropic.

## Committed here (compact set for GitHub)

| File | Content |
|---|---|
| `yapbet-teaser-ru.gif`, `yapbet-teaser-en.gif` | the promotional GIF, 960 px, 12 fps, ≈22 s, infinite loop, < 5 MB each |
| `screens/desktop-community-feed.png`, `screens/desktop-resolved-payout.png`, `screens/desktop-yap-wallet.png` | English UI, 1440 px wide |
| `screens/mobile-yap-prediction.png`, `screens/mobile-challenge.png` | English UI, 780 px wide |
| `cover.png` | the English cover, 1280×640 (repository social preview) |
| [`README-preview.md`](README-preview.md) | proposed README section (uses only the files above) |
| [`REPORT.md`](REPORT.md) | short implementation report |
| `src/` | templates and scripts that produce everything |

## Kept locally (`originals/`, git-ignored)

High-quality originals: MP4 (H.264) and WebM (VP9) at 1280×800, all 36 screenshots (RU/EN × desktop @2x / mobile
@3x, plus the wallet after the payout), three covers, six slogan cards, two end cards, GIF posters, the contact
sheet (HTML and PNG) and `teaser-review.html` (one self-contained page with everything embedded). The owner's
review archive `YapBet-teaser-review.zip` is built from them.

## The GIF

Open YapBet → «Подливычи» → scroll the market feed → «Оподливимся ли в спринте №42?» → «Да», 10 YAP → receipt →
*demo time*: the prototype clock passes the end of Sprint 42, Ivan Petrovich (the resolver) proposes YES with
evidence, the dispute window is skipped (prototype control) → «Вы получили 15 YAP» → wallet 425,69 YAP → end card
(RU «Зарабатывай на чужих проёбах.», EN "Put your YAP where your mouth is.").

The figures are replayed seed state under the accepted settlement rules, pinned by
`demo/src/state/teaser.test.ts`. Alex starts at **420.69 YAP**. YES holds 50 YAP and NO 30 YAP before Alex, so
10 YAP on YES pays 10 × 90 / 60 = **15 YAP** (net +5), giving **425.69 YAP**. Community: **69** settled markets,
**404** predictions, **1 337 YAP** in open markets, Sprint **42**, «Дней без инцидентов: **0**». Alex's earlier
history is in whole cents: the seed picks his stakes so that payouts are cent-exact, so the deposits read naturally
(250 and 139.88 YAP). Pool shares are always labelled as how YAP is split, never as a probability.

Recording aids (disclosed): a drawn cursor with a click ripple, one caption chip during the demo-time step,
playback speed per segment (browse ×1.8, stake and receipt in real time, resolution ×3.5, payout ×1.2), 0.45 s
cross-fades and a 3.5 s end card. No frame is edited.

## Regenerating

```sh
cd demo && npm ci && npx playwright install chromium             # once
REC_DIR=/path/to/scratch npm run teaser                           # screens, recordings, covers, cards → originals/
cd ../docs/media/teaser/src
python3 assemble.py /path/to/scratch     # GIF, MP4, WebM, posters (needs ffmpeg)
python3 contact_sheet.py                 # contact-sheet.html with current file sizes
(cd ../../../../demo && TEASER=1 npx playwright test e2e/teaser.spec.ts -g "end cards")   # re-render contact-sheet.png
python3 bundle.py                        # originals/teaser-review.html
python3 pick_compact.py                  # the committed compact set
python3 review_zip.py                    # ~/Projects/YapBet-teaser-review.zip
```

`src/renders.json` lists the cover, card and end-card renders as plain URLs with the slogan text as query
parameters.

## Owner decisions (preliminary acceptance)

- `prototype/` stays the frozen M0.4.1 reference; the refresh lives in the separate `demo/` build.
- The provocative Russian slogans and the profanity stay in promotional assets. They never appear in the product
  UI, where the copy rules CP-1…CP-8 still apply.
- The fictional corporate markets (dismissal and compensation jokes) stay. D6 and the production market policy do
  not change.
- The Claude jokes stay, without implying affiliation or endorsement.
- The 10 YAP quick-amount chip is accepted for the demo.
- The 420.69 → 425.69 YAP scenario is kept, and the preceding history reads naturally.
- Only the compact set is committed; video duplicates and the full screenshot set stay local.
