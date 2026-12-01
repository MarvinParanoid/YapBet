# Visual Identity — "Ledger & Ink"

Status: **PROPOSED (M0.4)**, implemented in the [prototype](../../prototype/README.md). Screenshots:
[screenshots/](screenshots/). The three explored directions are also viewable in the prototype at `#/design`.

## 1. Directions explored

| | A · Ledger & Ink (**selected**) | B · Group Chat | C · Scoreboard |
|---|---|---|---|
| Idea | Every disagreement is a headline in a small newspaper; the record is a ledger | The product as a chat thread with bubbles and reactions | A live sports terminal with tickers and big numbers |
| Look | Warm paper, ink black, teal (YES) and brick (NO), serif questions, monospace numbers | Pastels, rounded bubbles, emoji | Near-black, neon green/red, monospaced everything |
| Strengths | Calm, adult, distinctive; the record-keeping story (receipts, logs) fits naturally; dense on desktop | Friendly, instantly familiar | Very information-dense |
| Weaknesses | Needs care to avoid looking old-fashioned | Generic, childish for adults, low density, hard to show rules and money clearly | Drifts towards betting-shop and casino aesthetics; urgency by design |
| Fit with M0.1 design rules (calm, no casino, rules visible, no crypto jargon) | good | partial | poor |

Selected: **A**. B's warmth survives in the microcopy; C's density survives in the desktop market rows and tables.

## 2. Principles

1. **Calm and factual.** No countdown timers, confetti, streaks or red badges. Times are relative and coarse
   ("closes in 4 days"). Losses are shown as plainly as wins.
2. **Money is not probability.** The pool is a two-ink bar; the group's forecast is a separate dashed caret on it.
   Copy says "of the pool", never "chance".
3. **Rules are part of the object.** The rules card sits beside every prediction form on desktop, and a collapsible
   rules block sits above it on phones.
4. **Records look like records.** Receipts are perforated slips; outcomes are rubber stamps; numbers are tabular.
5. **Humour in words, not in decoration.** "Suspiciously quiet. Nobody disagrees about anything?" — no mascots.
6. **No crypto vocabulary in core flows.** Hashes appear only in the technical receipt view, labelled as mock.

## 3. Tokens

| Token | Light | Dark | Use |
|---|---|---|---|
| `--paper` | `#f3efe4` | `#13120f` | page background |
| `--card` | `#fffdf6` | `#1c1b17` | surfaces |
| `--ink` / `--ink-2` / `--muted` | `#1b1a16` / `#45413a` / `#625d52` | `#efe9da` / `#cdc6b5` / `#a8a190` | text hierarchy |
| `--yes` | `#0a6658` (teal ink) | `#5cc4ae` | YES side, positive results |
| `--no` | `#a23b26` (brick) | `#f0907a` | NO side, losses, errors |
| `--void` | `#4f5563` | `#b3b9c6` | refunds and voids |
| `--marker` | `#f2d34a` | `#c7a81c` | highlighter (headline word, "you" rows, prototype button) |
| `--focus` | `#1d4ed8` | `#93b4ff` | 3 px focus ring |

YES/NO are never conveyed by colour alone: every side carries its word ("Yes"/"No", "Да"/"Нет"). Teal/brick
remain distinguishable for the common colour-vision deficiencies because they also differ strongly in lightness.

**Contrast:** axe-core reports no WCAG 2.1 AA colour-contrast violations on 15 key screens plus the receipt dialog
in both themes (prototype `e2e/a11y.spec.ts`). This is an automated check, not a manual audit.

## 4. Typography

| Role | Face | Notes |
|---|---|---|
| Market questions, page titles | IBM Plex Serif 600 | the "headline" voice |
| UI text | IBM Plex Sans 400/500/600 | 15 px base, 1.5 line height |
| Numbers, receipts, codes | IBM Plex Mono 400/500 | tabular figures |

All three have Cyrillic and are bundled locally (`@fontsource`, OFL), so the prototype works offline and nothing is
loaded from third parties. Layouts tolerate +40 % string length (pseudo-locale test at 360 px).

## 5. Signature elements

- **Logo:** a speech bubble split diagonally into a teal and a brick half — every market starts as an argument.
- **Split bar:** pool share in two inks; the dashed caret marks the group forecast. Hidden Identity markets show the
  bar only from three predictors, with "≈" values.
- **Stamp:** `SETTLED · YES`, `REFUNDED`, `VOID · REFUNDED` in a double-ruled, slightly rotated frame (not rotated
  under `prefers-reduced-motion`).
- **Receipt slip:** perforated bottom edge, monospace details.
- **Highlighter:** one marked word in the welcome headline; the "you" row in tables.

## 6. Layout

- **Desktop (≥ 1100 px):** left navigation (communities with balances), main column (≤ 760 px), right rail
  (rules, "Waiting for you", receipts). Market lists are compact rows: question, status, close time, resolver and
  your position on the left; pool bar and figures on the right.
- **Tablet (760–1100 px):** the rail moves below the main column; rules become a collapsible block above the form.
- **Phone (< 760 px):** top bar (logo, prototype button, avatar) and a bottom tab bar (Communities, Leaderboards,
  My activity, Profile). Forms are single-column with 40–48 px touch targets.

## 7. Open points

- A native RU copy edit and a brand review of the name and logo (D12 is approved; the mark is new).
- Whether the serif feels "too formal" for friend groups — a question for the validation sessions.
- Iconography is minimal (Unicode glyphs); a small custom icon set would be needed for production.
