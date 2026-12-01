# UX Concepts — Screen Inventory and Low-Fidelity Wireframes

Status: **DRAFT (M0.1, revised after review)**. Conceptual only; no production frontend. Wireframes are
ASCII so they live in the repository and diff cleanly. Amounts and payout wording are placeholders until
M0.2 selects a mechanism. Wireframes say "YAP"; in the prototype and alpha every such label reads
**points** (D4, approved), and no screen may suggest that points convert into YAP or have value. Wallet
screens (S8, S8b) depend on the integration decision D3 (M0.3).

## 1. Design rules

1. **Mobile first.** Most invites arrive in a chat on a phone. Every flow must complete one-handed.
2. **Words, not trading jargon.** "You get about 160 YAP if YES" instead of odds, shares or prices.
3. **Rules are never more than one tap away** from any prediction button.
4. **Crypto vocabulary is opt-in.** Address, transaction, block appear only in "Verify" and "Wallet".
5. **Calm by default.** No red badges, countdown timers or celebratory confetti on predictions. Results
   are shown factually, losses included.
6. **Names and privacy visible.** Each screen shows who can see what ("Visible to Platform Team").
7. **Bilingual-ready** (RU/EN): layouts tolerate ~30 % longer Russian strings.

## 2. Screen inventory

| # | Screen | Purpose | Key elements | Journeys |
|---|---|---|---|---|
| S1 | Market feed | What's happening in my communities | Community switcher, tabs (Open · Closing soon · Resolved · Mine), market cards | J4, J9 |
| S2 | Community page | Identity and rules of a group | Name, members, house rules, policies, leaderboard teaser, invite | J1, J10 |
| S3 | Market details | Understand and decide | Question, estimate with n, criteria, resolver, timeline, comments | J3, J4 |
| S4 | Prediction flow | Place a prediction | Side, amount chips, plain-language outcome, reason, probability | J3 |
| S5 | Market creation | Turn a disagreement into a market | Claim, checklist, type, criteria, resolver, dates, consent, preview | J2 |
| S6 | Resolution and dispute | Decide fairly and leave a record | Outcome, evidence, ambiguity option, dispute window, review | J5, J6 |
| S7 | User profile | Track record | Calibration chart, resolved markets, created/resolved history, disputes | J9 |
| S8 | Wallet onboarding | Optional: own your YAP (I2 withdrawal / I4 embedded wallet, D3) | Explainer, address entry/QR or recovery setup, fees, public-ness warning, status | J1, J7 |
| S9 | Leaderboard | Social standing | Season selector, separate Results and Calibration tabs, n, opt-out | J9 |
| S10 | Prediction receipt | Share and verify | Card, audience control, redaction, verify view | J8 |
| S11 | Weekly digest (email/bot) | Return without opening the app | Resolved, closing, contested, my week | J9 |
| S12 | Join / invite landing | Convert an invite into a prediction | Market preview, join button, sign-in options | J1 |

---

## 3. Wireframes

### S1. Market feed

Mobile:
```
┌──────────────────────────────────┐
│ ☰  Platform Team ▾        🔔  ◯  │
│ 1 240 YAP                        │
├──────────────────────────────────┤
│ [Open] Closing soon  Resolved  Me│
├──────────────────────────────────┤
│ Migration done before 15 Dec?    │
│ ███████░░░ 70% yes · n=6         │
│ closes Fri · resolver: Olya      │
│ you: 50 YAP on NO                │
├──────────────────────────────────┤
│ Who wins office chess?   4 opts  │
│ Sam 45% · Kim 30% · …   n=9      │
│ closes 20 Dec                    │
├──────────────────────────────────┤
│ Release 3.2 slips past Jan?      │
│ ███░░░░░░░ 30% yes · n=3   new   │
├──────────────────────────────────┤
│              [ + New market ]    │
└──────────────────────────────────┘
```

Desktop:
```
┌────────────────┬──────────────────────────────────────────────┬─────────────────────┐
│ YapBet         │ Platform Team ▾                 [+ New market]│ This week           │
│                │ Open | Closing soon | Resolved | Mine         │ 2 resolved          │
│ Communities    ├──────────────────────────────────────────────┤ 3 closing           │
│ ● Platform Team│ Migration done before 15 Dec?   70% yes  n=6 │ Most contested:     │
│ ○ Friends      │ closes Fri · resolver Olya · you: 50 on NO   │  Release 3.2 slip   │
│                ├──────────────────────────────────────────────┤                     │
│ Leaderboard    │ Who wins office chess?  Sam 45%  4 opts  n=9 │ Season Q4           │
│ Profile        ├──────────────────────────────────────────────┤ 1. Sam   0.81       │
│ Wallet (opt.)  │ Release 3.2 slips past Jan?     30% yes  n=3 │ 2. Kim   0.77       │
│                │                                              │ … you #4            │
│ 1 240 YAP      │                                              │                     │
└────────────────┴──────────────────────────────────────────────┴─────────────────────┘
```

### S2. Community page

Mobile:
```
┌──────────────────────────────────┐
│ ←  Platform Team          ⚙      │
│ Private · 14 members · since Nov │
├──────────────────────────────────┤
│ House rules                      │
│ 1. Work topics only if public    │
│ 2. No markets about pay/HR       │
│ + YapBet rules (always on) ›     │
├──────────────────────────────────┤
│ Policies                         │
│ Resolver may predict: no         │
│ Dispute window: 48 h             │
│ Max stake per market: 10%        │
│ Names on predictions: shown      │
├──────────────────────────────────┤
│ Season Q4 top 3 ›                │
│ Members ›        [ Invite link ] │
└──────────────────────────────────┘
```
Desktop: two columns — rules and policies left, members and season standings right.

### S3. Market details

Mobile:
```
┌──────────────────────────────────┐
│ ←                         ⋯ share│
│ Migration done before 15 Dec?    │
│ 70% yes · n=6 · closes Fri 18:00 │
│ ███████░░░                       │
├──────────────────────────────────┤
│ How it resolves              ▾   │
│ YES if OPS-123 is Done by        │
│ 15 Dec 23:59 Europe/Berlin.      │
│ Ambiguous → resolver decides,    │
│ disputable 48 h.                 │
│ Resolver: Olya (won't predict)   │
│ ⚑ Creator can influence: no      │
│ ✓ Rules recorded 2 Dec 14:02  ›  │
├──────────────────────────────────┤
│ Predictions (visible to team)    │
│ Sam  YES 100 "they're ahead"     │
│ Dima NO   50 "always slips"      │
├──────────────────────────────────┤
│ Timeline · Comments (5)          │
├──────────────────────────────────┤
│  [   YES   ]      [   NO   ]     │
└──────────────────────────────────┘
```

Desktop: question and criteria left (always expanded), timeline and comments centre, sticky prediction
panel right (S4 inline).

### S4. Prediction flow (bottom sheet on mobile)

```
┌──────────────────────────────────┐
│ Predict: NO                      │
│ Migration done before 15 Dec?    │
├──────────────────────────────────┤
│ Amount                           │
│ [10] [50] [100] [ ___ ] YAP      │
│ max 124 (10% of balance)         │
├──────────────────────────────────┤
│ If NO:  you get ≈ 160 YAP back   │
│ If YES: you lose 100 YAP         │
│ (estimate; final depends on      │
│  others' predictions) ⓘ          │
├──────────────────────────────────┤
│ Why? (optional, visible to team) │
│ [ always slips_____________ ]    │
│ My probability (optional) [30]%  │
├──────────────────────────────────┤
│ Rules ›         [ Confirm NO ]   │
└──────────────────────────────────┘
```
After confirm: a quiet inline result ("Prediction recorded · Receipt ›"), no animation.

### S5. Market creation

Mobile (single scrolling form with a sticky preview button):
```
┌──────────────────────────────────┐
│ ×  New market        Templates ▾ │
├──────────────────────────────────┤
│ What will happen?                │
│ [ Migration is done soon_____ ]  │
│ ⚠ "done" — done by whom/what?    │
│ ⚠ "soon" — add a date and zone   │
├──────────────────────────────────┤
│ Type  (•) Yes/No ( ) Options ( )#│
├──────────────────────────────────┤
│ How will we know?                │
│ Source  [ OPS-123 status______ ] │
│ YES if  [ status = Done_______ ] │
│ If unclear (•) resolver decides  │
│            ( ) cancel & refund   │
├──────────────────────────────────┤
│ Resolver [ Olya ▾ ]  ⚠ you plan │
│ to predict — pick someone else?  │
│ I can influence outcome [ no ▾ ] │
├──────────────────────────────────┤
│ Closes   [15 Dec 18:00]          │
│ Resolve by [16 Dec 23:59]        │
├──────────────────────────────────┤
│ Mentions a member? → consent req.│
│            [ Preview ]           │
└──────────────────────────────────┘
```
Desktop: form left, live preview of S3 right.

### S6. Resolution and dispute

Resolver view:
```
┌──────────────────────────────────┐
│ Resolve: Migration done 15 Dec?  │
│ Criteria: OPS-123 Done by 23:59  │
├──────────────────────────────────┤
│ Outcome  ( ) YES  ( ) NO         │
│          ( ) Ambiguous → cancel  │
│ Evidence (required)              │
│ [ link / screenshot / note ___ ] │
├──────────────────────────────────┤
│ Publishes as PROPOSED. Members   │
│ can dispute for 48 h. Payouts    │
│ after that.                      │
│            [ Propose YES ]       │
└──────────────────────────────────┘
```
Member view during the window:
```
┌──────────────────────────────────┐
│ PROPOSED: YES  · 31 h left       │
│ by Olya · evidence ›             │
│ [ Accept ]   [ Dispute… ]        │
├──────────────────────────────────┤
│ Dispute                          │
│ Criterion: [ "Done by 23:59" ▾ ] │
│ Reason [ table X migrated 16th ] │
│ Decided by: admins ≠ resolver    │
│ (you have 1 of 2 open disputes)  │
│            [ Open dispute ]      │
└──────────────────────────────────┘
```

### S7. User profile

```
┌──────────────────────────────────┐
│ Dmitri · Platform Team, Friends  │
│ 14 resolved · 3 created          │
├──────────────────────────────────┤
│ Calibration (n=14)               │
│ said 30% → happened 2/6          │
│ said 70% → happened 4/5          │
│ said 90% → happened 3/3          │
│ Score 0.78  (wide range: n small)│
├──────────────────────────────────┤
│ Created 3 · resolved 2 · 0 over- │
│ turned · disputes opened 1       │
├──────────────────────────────────┤
│ Recent  ✓ Release slip  +60      │
│         ✗ Chess: Kim    −50      │
└──────────────────────────────────┘
```
Desktop adds a calibration plot (predicted vs observed) and per-community tabs.

### S8. Wallet onboarding — external wallet withdrawal (I2 variant, later stage)

```
┌──────────────────────────────────┐
│ Move YAP to your own wallet      │
├──────────────────────────────────┤
│ You don't need this to play.     │
│ Your own wallet lets you keep    │
│ YAP outside YapBet.              │
│ ⚠ Wallet balances and transfers  │
│   are public on YapChain and can │
│   be linked to you.              │
│ ⚠ No one can recover a lost key. │
├──────────────────────────────────┤
│ Address [ tyap1…_______ ] [QR]   │
│ Amount  [ 200 ] YAP              │
│ Network fee 0.001 · new-account  │
│ fee 1 YAP (first time only)      │
├──────────────────────────────────┤
│ [ Send ]  → Pending → Final ✓    │
│ Usually seconds; can take longer │
│ if the network is degraded.      │
│ View on YapScan ›                │
└──────────────────────────────────┘
```

### S8b. Embedded wallet and recovery setup (I4 variant, conceptual)

Shown once, before the balance exceeds a threshold (proposal), not at sign-up:
```
┌──────────────────────────────────┐
│ Keep your YAP safe               │
├──────────────────────────────────┤
│ Your YAP is stored with a key on │
│ this phone. YapBet can't see or  │
│ restore it.                      │
│ If you lose this phone without a │
│ backup, your YAP is gone.        │
├──────────────────────────────────┤
│ Choose a backup                  │
│ (•) Encrypted backup, unlocked   │
│     with your passkey/password   │
│ ( ) Add a second device          │
│ ( ) Save a recovery file (adv.)  │
├──────────────────────────────────┤
│ ⚠ Your predictions are public    │
│   transfers on YapChain and can  │
│   be linked to this account.     │
│ [ Set up backup ]   Later        │
└──────────────────────────────────┘
```
Conceptual only: no provider, key storage method or backup construction is selected (see
[chain integration concepts §2.1](../architecture/chain-integration-concepts.md#21-i4--embedded-wallet-and-recovery-options-conceptual)).

### S9. Leaderboard

```
┌──────────────────────────────────┐
│ Platform Team · Season Q4 ▾      │
│ [Results]  Calibration           │
│ Net YAP this season, min n=5     │
├──────────────────────────────────┤
│ 1 Dima   +420  n=12              │
│ 2 Sam    +310  n=22              │
│ 3 Olya   +150  n=15              │
│ 4 you     +60  n=14              │
│ … 3 members below minimum n      │
├──────────────────────────────────┤
│ Also: best early call · most     │
│ useful reasons (by reactions)    │
│ Hide me from leaderboards [ ]    │
└──────────────────────────────────┘
```

### S10. Prediction receipt

Card (image export, redacted default):
```
┌──────────────────────────────────┐
│ YapBet receipt                   │
│ "Migration done before 15 Dec?"  │
│ Called NO at 30% · 2 Dec         │
│ Resolved NO · 16 Dec             │
│ Community: hidden · Amount: hidden│
│ ✓ Signed record · verify ›       │
└──────────────────────────────────┘
 Share to: [Team only] [Public image]
 Show: [ ] community [ ] amount
```
The Calibration tab has the same layout, ranked by a proper score with the same minimum n. Results and
calibration are deliberately separate views; which one members use is an alpha question (A3).

Verify view (link, members only): receipt signature check, position in the signed log, rules and
resolution entries; if D3 adds anchoring, the anchor transaction id. One sentence explains that this shows
the record existed and was not edited later — not that the rules were fair, the outcome true or the
settlement correct.

### S11. Weekly digest (email or bot message)

```
Platform Team — week 49
Resolved (2): Migration before 15 Dec → NO (called by Dima, Kim)
              Chess → Sam
Closing next week (3): Release 3.2 slip · …
Most contested: Release 3.2 slip (52% yes, n=7)
Your week: 3 predictions · +40 YAP · calibration 0.71 (n=14)
[Open YapBet]                      Unsubscribe · Settings
```

### S12. Join / invite landing

```
┌──────────────────────────────────┐
│ Olya invited you to Platform Team│
│ "Migration done before 15 Dec?"  │
│ 70% yes · 4 people predicted     │
├──────────────────────────────────┤
│ Play money only. No cash value.  │
│ [ Continue with Telegram ]       │
│ [ Continue with email ]          │
└──────────────────────────────────┘
```

## 4. Desktop vs mobile summary

| Area | Mobile | Desktop |
|---|---|---|
| Navigation | Top community switcher, tabs, hamburger for the rest | Persistent left rail |
| Prediction | Bottom sheet over S3 | Sticky right panel |
| Creation | Single scrolling form, preview as a separate step | Form + live preview side by side |
| Leaderboards / digest | Separate screens | Right sidebar widgets |
| Receipt | Native share sheet | Download image / copy link |

## 5. Open UX questions

- Should community estimates be visible before a member predicts (anchoring) or only after? Ties to
  blind predictions and the M0.2 mechanism.
- How much of the timeline belongs on the market page vs in notifications?
- Is a separate "probability" input confusing for non-forecasters, or should stake and probability be one
  control? Test both in the alpha.
- Dark mode and accessibility targets (WCAG AA proposed) for the frontend milestone.
