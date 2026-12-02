# UX Experiments (M0.4)

Status: **DESIGNED, NOT RUN.** Defaults are the owner's working UX defaults D29–D34 (accepted 2026-12-02, not empirically validated) (see the
decision register); the alternatives remain as switches. Each item below is built into the prototype, several as alternate flows behind the
prototype-only switches in **⚙ Prototype → UX experiments**. **No usability claim is made: nothing here has been
tested with real participants.** The observations to collect are in the
[validation script](../research/m0.4-validation-script.md). Defaults below are the designer's starting choice, not
findings.

| # | Question | What the prototype does | Switch | Default | Watch for |
|---|---|---|---|---|---|
| X1 | Do people understand **pool shares vs event probabilities**? | The bar is money (two inks, "% of the pool"); the dashed caret is the group forecast (average of members' forecasts). A note under the pool says "how the points are split, not a chance". Multipliers ("×1.93") are display-only | Pool display: % of pool only · payout multiplier only · both | both (D31) | Whether people read 52 % "of the pool" as a probability; whether the caret is noticed; whether multipliers help or tempt larger stakes |
| X2 | **Mandatory probability** vs an optional forecasting step (M0.2 H-P1) | (a) required: the slider starts unset (faded, "not set yet") and blocks submission; (b) optional: collapsed behind "+ Add your forecast"; without one the prediction is not scored; (c) separate: placed first, then "One more thing: how likely is YES?" with "Not now" | Forecast entry: required · optional · separate step | **optional (D29)** | Drop-off at the forecast step; whether forecasts are thoughtful or always 50/90; whether people understand forecasts are scored separately; share of skipped forecasts in (b)/(c) |
| X3 | **Challenge acceptance friction** | The acceptor sees the offer, sets an amount, sees live consequences. Variant: a review step that restates "you put in / they risk / returned now / winner receives" | Challenge acceptance: one step · review step | review (D32) | Time to accept; mistakes; whether the review step feels patronising or reassuring |
| X4 | Understanding of **partial stake matching** | Live sentence: "They then risk 100 points; 50 points goes back to them right away"; chips for ¼, ½, full; "too small" state when the proposer would risk nothing; after acceptance "Matched: 100 vs 40 · 50 unmatched, returned" | — (X3 variant shows it twice) | — | Can the acceptor predict what they win and what the proposer gets back before reading the preview? |
| X5 | Understanding of **one-sided refunds** | While a pool has only one side: "If nobody takes the other side by close, everyone gets their points back — forecasts still count". Settlement explains the refund and that forecasts were scored | — | — | Whether people see a one-sided refund as fair, as a bug, or as "the market failed"; whether "forecasts still count" is understood |
| X6 | Visibility of **rules and resolution criteria** | Rules card beside the form (desktop) and collapsible above it (phone); "what counts as YES", source, resolver, reviewer, ambiguity rule, who sees what; "rules fixed before the first prediction"; clarifications appended; resolver positions disclosed | — | — | Whether participants open the rules before predicting; whether disputes cite criteria; whether resolver disclosure is noticed |
| X7 | **Economic vs forecasting motivation** (H9) | Two separate leaderboards (Results: net points; Forecasting: Brier with n, tiers, provisional/unranked) and a profile that shows both side by side with a note that they differ on purpose | Leaderboard toggle (in the product, not a prototype switch) | Results first | Which board people open first and return to; how they describe "being good" at YapBet; reactions to "unranked 6/10" |
| X8 | **Hidden-identity terminology** | Three names for the same interface-level mode, always with the honest hint ("other members see totals, not names; in small groups people may still guess; YapBet can see who predicted") | Name for the hidden mode: Hidden Identity · Names hidden · Totals only | **Names hidden (D30)** | Which name sets the right expectation; whether anyone reads it as "anonymous"; whether the hint is read |
| X9 | Does **verification detail** provide understandable value? | Receipt in plain language ("what you can check / what it cannot prove"); variant adds technical details (log position, entry/head/rules codes, signature placeholder), all labelled mock | Receipt detail: concise (technical collapsed) · technical expanded | concise (D33) | Whether people open receipts unprompted (H7); whether "what it cannot prove" lowers trust or raises it; whether codes mean anything to non-technical members |

## Design notes per experiment

- **X1.** The visible pool split is known to be a poor probability estimate in small groups (M0.2 *E2*). Showing the
  group forecast beside it gives people the "right" number without hiding the money. Risk: two numbers may confuse.
  The "multiplier only" variant tests whether the money view alone is clearer for staking.
- **X2.** "Required" is the M0.2 recommendation for scoring coverage; the slider deliberately has no default
  value, because a pre-set 50 % would produce meaningless forecasts. If (a) shows heavy drop-off, (c) keeps the
  forecast separate from the money decision.
- **X3/X4.** Partial matching is the least familiar mechanic. The odds are stated as "risk X to win up to Y" and as an
  implied belief, addressed to the right person ("…that Sam is right" for the acceptor).
- **X5.** The refund rule is correct and fair but can feel like nothing happened. The copy frames it before close
  (a warning) and after (an explanation), not only at settlement.
- **X6.** Rules are always on screen with the decision. The "Who sees what" line is part of the rules, so the
  visibility of a market is a rule, not a setting.
- **X7.** No combined score is shown anywhere, so the two motivations can be observed separately.
- **X8.** None of the three names says "anonymous"; the hint states the limits (privacy model §3.1). The receipt
  for a hidden market shows a per-market pseudonym ("P3"), which is itself a cue to test.
- **X9.** Verification value is hypothesis H7. The plain variant tests whether the idea is valuable before any
  cryptography exists.

## Not built as switches (decisions or later work)

- Stake caps and dispute window values (community settings exist; defaults 250 / 48 h are provisional, P-4/D-M3).
- Notification and digest behaviour; Telegram (D11).
- Blind markets (deferred, D8).
