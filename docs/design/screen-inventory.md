# Screen Inventory (M0.4 prototype)

The assignment listed 20 screens. The prototype combines them into 13 routes where that keeps the user in context
(e.g. resolution, evidence, disputes, settlement and receipts all live on the market page, in the state where they
apply). Routes are hash routes of the prototype (`#/…`). Screenshot prefixes: `d` desktop 1366×900, `m` phone
390×844. Current screenshots: [m0.4.1/](screenshots/m0.4.1/) (M0.4.1 adds `d07b`, `d22b`, `m16`–`m22`); the M0.4
set is in [m0.4/](screenshots/m0.4/) and compared in [before and after](before-after-m0.4.1.md).

| # | Required screen | Where it lives | Route | Screenshots |
|---|---|---|---|---|
| 1 | Welcome and onboarding | Welcome (name, language, adult confirmation, play-money statement) | `#/welcome` | d01, m01, m15 (RU) |
| 2 | Community discovery and invitation | Home (invitations, invite-code entry) + invitation landing (members, house rules, open markets, allowance) | `#/`, `#/join/:code` | d02, d03, m02, m03, m13 |
| 3 | Community dashboard | Community header (balance, actions), tabs, "Waiting for you", house rules | `#/c/:id` | d04, m04, d30 (RU dark) |
| 4 | Market feed | Markets tab with filters Open · Closing soon · Being resolved · Resolved · Mine | `#/c/:id` | d04, m04 |
| 5 | Market details | Market page: question, pool bar + group forecast, rules, predictions, comments, history | `#/c/:id/m/:mid` | d05, m05, d31 |
| 6 | Prediction placement | Inline panel on the market page (side, points, forecast, reason, payout preview); adding points and revising the forecast for an existing position | same | d05, m06 |
| 7 | Market creation | Form with live preview, resolver/reviewer, ambiguity rule, visibility, subject, checklist | `#/c/:id/new-market` | d07 |
| 8 | Challenge creation | Form: opponent, claim, side, stake and ask, implied odds, deadlines, optional referee | `#/c/:id/new-challenge` | d08 |
| 9 | Challenge acceptance with partial matching | Challenge page: amount slider, live "they then risk / returned to them", optional review step | `#/c/:id/ch/:cid` | d09, d09b, m08 |
| 10 | My predictions and challenges | My activity across communities (predictions, challenges, markets I resolve or created) | `#/activity` | d10 |
| 11 | Market resolution | Resolve panel on the market page (resolver; admin fallback after the grace period) | market page, state *closed* | d11 |
| 12 | Evidence submission | Evidence editor inside resolution, challenge outcome and "Add evidence" during the dispute window | market / challenge page | d11 |
| 13 | Dispute flow | Dispute dialog; disputed panel showing who decides (named reviewer, neutral admin, member vote or none → refund); reviewer/vote actions | market page, states *proposed*/*disputed* | d12, d13 |
| 14 | Settlement and refunds | Settlement panel: plain explanation per outcome type, your payout and net, payouts table (Open), scored / not scored | market page, state *settled*/*cancelled* | d14, d15, d16 |
| 15 | User profile | Per community: results and forecasting side by side; resolver record; recent markets | `#/u/:id` | d17 |
| 16 | Economic leaderboard | Leaderboards tab → Results | `#/c/:id/boards` | d18, m09 |
| 17 | Forecasting leaderboard | Leaderboards tab → Forecasting (Brier, n, tier, provisional/unranked, vs group) | same | d19, d32 |
| 18 | Points history | Points tab (every ledger movement with links) | `#/c/:id/points` | d20 |
| 19 | Community settings | Settings tab (cap, dispute window, resolver positions, default visibility, challenges; invite; export) | `#/c/:id/settings` | d21 |
| 20 | Prediction receipts and verification details | Receipt dialog (plain checks, what it cannot prove, technical details as an experiment) + receipts list on the market | `#/c/:id/m/:mid/receipt/:rid` | d22 |
| — | States | Empty states (new user, empty filters), failure toast and inline error, loading skeletons, long strings | — | m14, d25, m12 |
| — | Prototype-only | Prototype panel; visual directions | dialog, `#/design` | d24, m11, d23 |

## Market states and what the page shows

| State | Shown to a member | Shown to the resolver / reviewer |
|---|---|---|
| Open | prediction panel (or "you resolve this market") | same; may add clarifications |
| Awaiting resolution | "Waiting for X to resolve", own position | resolve panel with evidence |
| Outcome proposed | proposed outcome, evidence, window end, "Dispute" for participants, "Add evidence" | same |
| Disputed | who decides and why; votes cast | decide buttons (keep / change / invalid) or vote |
| Settled / cancelled | stamp, explanation, own payout, payouts (Open only), scored or not | same |
