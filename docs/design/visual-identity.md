# Visual Identity — "Social Ledger"

Status: **ACCEPTED AS WORKING DEFAULT (D28, owner, 2026-12-02)**, subject to real-user validation; not empirically validated. Implemented in
the [prototype](../../prototype/README.md). Screenshots: [m0.4.1/](screenshots/m0.4.1/); comparison with M0.4:
[before and after](before-after-m0.4.1.md).

Social Ledger is an evolution of M0.4's "Ledger & Ink", which the owner's review found too academic, administrative
and monochromatic for a social product. It keeps what made Ledger & Ink recognisable and moves the rest towards
people, communities and a modern interface.

## 1. What was kept and what changed

| Kept from Ledger & Ink | Changed in Social Ledger |
|---|---|
| Serif headlines for market questions (now bolder and larger) | Beige page and card surfaces → modern neutral surfaces (`#f4f4f2` page, white cards; near-black in dark) |
| Paper receipt slip with perforated edge | Paper texture only on receipts, stamps and a few editorial elements |
| Rubber-stamp outcomes | Ink-black primary buttons → a selective **indigo** accent for primary actions, links, focus and the current tab |
| Rules always beside (desktop) or above (phone) the prediction | Communities get colour **badges**; people get **avatars** everywhere they are allowed to appear |
| Information-dense market rows | Market rows → market **cards** with author byline, participant faces, comment count and status |
| Two-ink pool bar with a separate forecast caret | Pool card shows three labelled figures: pool share, payout now, group forecast |
| Teal (YES) and brick (NO) inks | Bolder type hierarchy (Plex Sans 700 headings), larger touch targets, sticky actions on phones |

Explored and rejected in M0.4 (unchanged): "Group Chat" (generic, childish, low density) and "Scoreboard" (betting
shop / casino aesthetics). The three original directions remain viewable at `#/design`.

## 2. Principles

1. **People first, then markets.** A community is a group of faces with a colour and a name; a market shows who asked
   it and who is in it — except in names-hidden markets, which show only coarse counts and never appear in activity.
2. **Calm and factual.** No countdowns, streaks, confetti or red badges. Relative, coarse times. Losses shown as
   plainly as wins.
3. **Money is not probability.** Pool share, current payout and group forecast are three separately labelled figures;
   payout estimates say "estimated at the current pool … not guaranteed".
4. **Records look like records.** Receipts are paper slips; outcomes are stamps.
5. **Humour in words, not decoration.** No mascots, no neon, no heavy gradients, modest corner radii (6–10 px).

## 3. Tokens

| Token | Light | Dark | Use |
|---|---|---|---|
| `--bg` / `--card` / `--sunk` | `#f4f4f2` / `#ffffff` / `#eeeeeb` | `#0f1012` / `#18191c` / `#212226` | page, surfaces, wells |
| `--ink` / `--ink-2` / `--muted` | `#141417` / `#3d3e46` / `#595b64` | `#f2f2f4` / `#cbccd3` / `#a2a4ad` | text hierarchy |
| `--brand` | `#4a40d4` (indigo) | `#9c96ff` | primary actions, links, focus, current tab, accent cards |
| `--yes` / `--no` | `#0a7360` / `#b93d22` | `#4fcbb0` / `#ff8f74` | sides; always with the words Yes/No |
| `--void` | `#535864` | `#b8bdc9` | refunds and voids |
| `--paper` / `--paper-ink` | `#fbf6e8` / `#2b2518` | `#26221a` / `#f1e7cf` | receipts, stamps |
| `--marker` | `#ffd84a` | `#d9b52a` | headline highlight; prototype button |
| community badge | `hsl(hue 62% 30%)` with white initials | same | per-community identity colour |

**Contrast:** axe-core reports no WCAG 2.1 AA violations on 15 key screens plus the receipt dialog in both themes
(automated check; not a manual audit). M0.4.1's first run caught a green community badge below AA and a side-button
name/label mismatch; both were fixed.

## 4. Typography

| Role | Face |
|---|---|
| Market questions, welcome headline | IBM Plex Serif 600/700 |
| UI, headings | IBM Plex Sans 400–700 (headings 600–700, tighter tracking) |
| Numbers, receipts, codes | IBM Plex Mono 400/500, tabular figures |

All with Cyrillic, bundled locally (OFL). Layouts are checked at 360, 390 and 430 px and with +40 % string length.

## 5. Components introduced in M0.4.1

- **Community badge** (initials on the community colour) in navigation, community header, home and invitations.
- **Avatar stacks** for members and market participants (never for names-hidden markets).
- **Market card**: byline ("Mira asked · 3 days ago"), serif question, status, closing time, participants, comment
  count, your prediction; compact pool on the right.
- **Activity panel**: recent joins, questions, predictions, comments, outcomes and challenges in open markets only.
- **Figures**: small labelled tiles for pool share / payout now / group forecast, and for at risk / gross payout / net
  gain (prediction) or max loss / gross payout / net gain (challenge).
- **Face-off**: two people, their sides and stakes, with matched and returned amounts after acceptance.
- **Sticky action bar** for the primary button of prediction and challenge forms on phones.

## 6. Open points

- Real-user validation of Social Ledger (D28 is an accepted working default, not a validated finding); the owner's screenshot review is complete.
- A native RU copy edit (M0.4.1 revised the terminology; see the M0.4.1 report).
- Iconography is still minimal (Unicode glyphs).
