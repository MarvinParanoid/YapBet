# Competitive Landscape — Prediction Markets and Forecasting Products

Status: **M0.1 research, revised after review**, accessed **2026-12-01** (all URLs). Section numbers are
referenced from other documents as "CL §n". The strongest claims used in conclusions are graded in §1.1.

## 1. Method and labels

- Sources: official documentation, help centres, terms, official blogs, open-source repositories,
  regulator/court documents, credible press, and user feedback (LessWrong, EA Forum, product comment
  threads, app-store and review aggregators, surveys). Marketing pages are used only for self-description.
- Labels: **[FACT]** read in the cited source · **[USER]** user feedback or complaints · **[HYP]** our
  hypothesis/inference. **(s)** marks facts seen only in a search-result summary, not on the full page —
  treat them as weaker.
- Not fetched: Kalshi fee schedule PDF (HTTP 429), two Kalshi help pages (404 / redirected);
  metaculus.com (HTTP 403 — FAQ, scoring, medals and checklist pages were read from the identical page
  source in the official open-source repository); one EA Forum post (429, read via the greaterwrong
  mirror); Manifold's investor update (rendered empty). Few usable Reddit threads surfaced; Reddit
  complaints appear only as reported by press.
- Research was performed with web search and fetching on 2026-12-01; claims about events in 2025–2026
  should be re-checked before they are cited externally.
- **Causation.** Where a source or we explain *why* something happened (a product failed, users left, a
  feature drove growth), the explanation is marked as **attributed** (the source's explanation) or **[HYP]**
  (ours). Correlational studies are reported as correlations.

### 1.1 Review of the strongest claims

| # | Claim used in conclusions | Evidence | Grade | Causal claim? |
|---|---|---|---|---|
| 1 | Polymarket and Kalshi have no private groups and do not let users create markets | Official help pages read in full (P3, K1, K4) | Primary; absence = not found in reviewed docs | No |
| 2 | Manifold has no private markets today | Current open-source code: visibility `public`/`unlisted`, groups `public`/`curated` (M3) | Primary | No |
| 3 | Manifold deprecated private groups in 2023 *after a bug exposed private-market data* | A user-created Manifold market and its comments (U4); no official changelog found | Community report | Cause is **attributed**, not confirmed |
| 4 | Metaculus deprecated private questions; sells private domains/tournaments | Official FAQ text read from the official repository (C1) | Primary | No |
| 5 | Resolution disputes damaged trust (UMA minerals 2025, Zelenskyy "suit" 2025, Kalshi Khamenei 2026) | Minerals: press article quoting Polymarket (P15); "suit": **snippet only** (P16); Khamenei: press article (K8), class action **snippet only** (K9) | Secondary press | That disputes *caused* loss of trust or users is **[HYP]** |
| 6 | Augur's daily users fell ~90 % within weeks of launch | Single press article (O4) | Secondary | Causes (sync, ETH, gas) are **attributed** by the article, not measured |
| 7 | Polymarket offers email sign-in and gasless smart wallets | Official docs (P7) | Primary | That this drove growth is **not established** |
| 8 | Corporate prediction markets had 20–60 traders and were short-lived | Practitioner review (E4) and long-form journalism with interviews (E1) | Secondary, qualitative | Reasons (champions leaving, management resistance) are **attributed**; no longitudinal study found |
| 9 | Play money is less accurate than real money, most in thin markets | Mixed academic results (L1, L2); vendor observational analysis (L3) | Mixed; vendor data | Correlational |
| 10 | Gamified design is linked to problem gambling | Loot boxes: correlational studies (L4); FCA: association (L5); press on dark patterns (L6) | Academic/regulator, correlational | **Not** established as causal |
| 11 | Manifold streaks and leagues are criticised as compulsive | User comments and markets (U3, U8 — partly **snippet only**) | User feedback | Opinion, not evidence of harm |
| 12 | Twitch predictions are parimutuel, host-resolved, auto-refund after 24 h | Official developer docs (T2) | Primary | That it is "the most proven" pattern is **[HYP]** |
| 13 | ~25 % of Polymarket volume was likely wash trading | Working paper reported by press, **snippet only** (P17) | Secondary, not peer reviewed | Motive (airdrop farming) is the authors' inference |


## 2. Real-money and crypto venues

### 2.1 Polymarket

| Area | Findings |
|---|---|
| Positioning | [FACT] Two venues: the international crypto venue (blocks the US) and a US exchange built on QCEX, a CFTC-licensed exchange acquired in July 2025 (~$112M (s)); US iOS app opened from its waitlist around 12 May 2026, sports first, no Android at that time. [P1][P2] |
| Market creation | [FACT] Users cannot create markets; the markets team lists them. Suggestions go via tagging @polymarket on X with title, resolution source and evidence of demand; no formal listing criteria. [P3] |
| Discovery | [FACT] Categories, public leaderboard by P&L or volume, "Top Holders" per market (third-party guide). [P4] |
| Mechanics | [FACT] Central limit order book; winning share pays $1. Taker fee `C × feeRate × p × (1−p)`, rate by category (0.05 sports/finance/politics…, 0.01 culture/economics…, 0 geopolitics); makers not charged; taker fees fund maker rebates — a 2025–26 change from zero fees. [P5][P6] |
| Wallets / onboarding | [FACT] Since 4 May 2026 new accounts get a "Deposit Wallet" smart wallet; earlier: proxy wallets via Magic Link email/Google, Safe wallets via MetaMask/Rabby, allowlisted EOAs. Gasless via Polymarket's relayer. Collateral pUSD on Polygon (older docs: USDC.e). [P7] Geo-blocks include US (international site), UK, France, Germany, Italy, Netherlands, Australia, Japan, Brazil, Russia and others; VPN use breaks the ToS (page modified 20 Nov 2026). [P8] |
| Social / community | [FACT] Public profiles, comments, leaderboard; **no private groups or private markets found**. [HYP] Social sharing happens mainly on X. |
| Resolution / disputes | [FACT] UMA Optimistic Oracle: proposer posts a bond (help page cites $750), 2-hour challenge window, disputes go to UMA token-holder vote (DVM). Clarifications appear as "Additional context"; the order book is cleared when one takes effect. [P6][P9][P10 (s)] |
| Privacy | [FACT] Positions are public on chain; third-party tools track wallets and P&L. [P11 (s)] |
| Moderation | [FACT] Reactive removals after backlash: nuclear-detonation market (Mar 2026 (s)), missing US pilot (Apr 2026 (s)), Cornell sexual-assault case (Oct 2026 (s)). [P12][P13][P14] |
| Controversies | [FACT] Mar 2025 Ukraine minerals market (~$7M): alleged UMA whale forced "Yes"; Polymarket called it unprecedented, no refunds. [P15] Jun–Jul 2025 Zelenskyy "suit" market (~$237M) resolved "No" despite wide press description of a suit (s). [P16] Nov 2025 Columbia working paper (not peer reviewed) estimated ~25 % of historical volume was likely wash trading (s). [P17] Jan 2026 large well-timed bet on Maduro's removal raised (unproven) insider-trading allegations (s). [P18] May 2026 Bloomberg (via Oxford Business Law Blog) reported ~2 000 disputed contracts in a year and ~9 wallets with outsized influence on outcomes. [P9] |
| Users | [USER] Whale-vote allegations on X/Reddit (as reported). [P15] |

### 2.2 Kalshi

| Area | Findings |
|---|---|
| Positioning | [FACT] CFTC-regulated exchange; rulebook and contract terms filed with the CFTC. |
| Market creation | [FACT] Markets team lists everything; users can "Request market" (title, rationale, settlement source, close date) from Social on desktop web; listing depends on regulatory standards. [K1] |
| Mechanics | [FACT] Order book, $1 binary contracts; taker fee ≈ `0.07 × C × P × (1−P)` rounded up (s; fee PDF not fetched); combos (parlays) exist. [K2][K3] |
| Social | [FACT] "Kalshi Social": feed, Following, leaderboard, comments, likes, bookmarks, per-market live chat, profiles; only identity-verified members can post; community guidelines enforced. [K4][K5 (s)] **No private groups found.** |
| Resolution | [FACT] Markets team settles against the "source agency" in the contract terms, usually within ~3 h; close and determination times differ; **no formal dispute or appeal process** (support chat after ~12 h); no "void": edge cases settle at fair or last-traded price. [K3] |
| Onboarding | [FACT] 18+, identity verification; personalised monthly funding caps. [K6 (s)] State availability contested (cease-and-desist letters over sports contracts; split court rulings). |
| Mobile | [FACT] iOS and Android apps (third-party trackers: ~4.5–4.8). [USER] Version 9.9.113 (Aug 2026) removed parlay sharing; ratings for that version averaged ~3.0; reports of freezes and wrong position values (s). [K7] |
| Moderation | [FACT] No death markets by policy. Feb–Mar 2026 "Khamenei out as Supreme Leader?" (> $50M): after his death Kalshi invoked a death carve-out, settled pre-death positions at last price, refunded later entries and fees; the filed terms and the market page used different wording; a class action followed (s). [K8][K9] |
| Insider trading | [FACT] 25 Feb 2026: two traders fined and banned (a candidate betting on himself; a YouTube editor), ~200 investigations opened; CFTC advisory the same day. [K10] |
| Users | [USER] Trustpilot ~2–2.6/5: failed withdrawals, locked balances, slow support (s). [K11] Traders reported losses despite the Khamenei reimbursement pledge (s). [K12] |

### 2.3 Other real-money and crypto context

- **PredictIt** [FACT]: CFTC withdrew its 2014 no-action letter in Aug 2022; Fifth Circuit blocked the
  shutdown (Jul 2023) [O1]; July 2025 settlement raised the per-contract cap and removed the 5 000-trader
  limit [O2]; DCM/DCO approval Sept 2025 [O3]. Sources disagree whether the old $850 cap persists.
  Lesson [HYP]: regulatory dependency can be existential for years.
- **Augur** [FACT]: launched Jul 2018 with ~260 users, down to ~24/day by Sept 2018 [O4]. The article
  *attributes* the decline to node sync, needing ETH, gas fees and gambling association; these causes were
  not measured. v2 (Jul 2020) onboarding "too costly" at
  record gas prices [O5]. Current status unverified (effectively dormant).
- **Omen / Presagio (Gnosis)** [FACT]: Omen handed to DXdao; Presagio is a grant-funded "Omen 2.0" front end
  [O6]. [HYP] Very low usage, partly AI-agent-driven.
- **Futuur** [FACT]: parallel play-money and real-money markets; real money since Dec 2021 in crypto under a
  Curaçao licence, not for US users. [O7]
- **Mainstreaming 2025–26** [FACT]: Robinhood prediction hub via Kalshi (17 Mar 2025) [O8]; DraftKings
  Predictions (19 Dec 2025, 38 states) and FanDuel Predicts with CME [O9]. [HYP] "Prediction market" now
  reads as sportsbook-adjacent; a play-money social product should differentiate clearly from betting.

## 3. Play-money and forecasting platforms

### 3.1 Manifold Markets

| Area | Findings |
|---|---|
| Positioning | [FACT] "Social prediction market platform" with play money (mana). After dropping sweepstakes (Feb 2025) it refocused on user-created markets and play money, AI tools, numeric/date markets, boosts, sponsored tournaments. [M1][M2] |
| Creation | [FACT] Anyone can create; creator pays an ante that subsidises liquidity. Types: binary, multiple choice (sum-to-100 or independent), numeric, polls (no betting), bounties; ante scales with answers and liquidity tier. Weekly quests pay for creating markets. [M1][M3] |
| Mechanics | [FACT] Limit orders first, then an automated market maker (Uniswap-style "maniswap" CPMM); winning share pays M1. [M1][M4] [USER] Limit orders are hidden; new markets start at 50 % and correct slowly when few trade; trading is "mildly addictive" (2024 review). [U1] |
| Economy | [FACT] M1 000 signup, M1 000 per referral, daily streak bonuses, quests; purchases 100 mana per $1; crypto checkout off since 23 Oct 2026 (code comment). [M1][M3] Apr 2024: announced 10× devaluation (to 1 000/$1) ahead of sweepstakes; users urged to donate before 1 May. [U2] Sweepcash dropped 13 Feb 2025: "haven't met our usage goals", "drawing focus away". [M2] Jan 2026: mana shop (cosmetics, **streak freezes**) and Plus/Pro/Premium memberships with higher quest rewards and loan limits. [M6] |
| Loans / leverage | [FACT] Free daily loans, margin loans at 0.03 %/day for members, leverage up to 4× (Premium), negative balances possible; loan interest removed Jan 2026 because users created fake markets to capture interest. [M1][M7] |
| Discovery | [FACT] Topics; paid boosts. [M1][M3] [USER] 2023 survey: weak search, hard-to-find new markets, low-quality joke markets. [U3] |
| Private groups | [FACT] Current code: markets `public` or `unlisted`, groups `public` or `curated` — **no private markets**. [M3] [USER, community-reported] Private groups were deprecated in 2023; a user-created market thread attributes this to a bug that exposed private-market comments including aggregate position data, and says owners could unlist or N/A-and-delete. No official changelog was found, so the cause is attributed, not confirmed. [U4] A "Manifold for Teams" was reportedly trialled with two teams in 2022 (weak evidence). [U5] Jan 2026: planned removal of DMs (spam, boosts), reversed. [M8] |
| Resolution | [FACT] Creator resolves; PARTIAL for binary, split resolutions for multiple choice; N/A (refund) only by moderators/staff; re-resolution for abuse/misresolution. Moderation ladder: ping creator, wait 24 h; a moderator **with no position** takes over a disputed market; creator has 48 h to reclaim; only "blatantly wrong" resolutions are fixed. [M1][M9] |
| Users on resolution | [USER] 2023 unofficial, self-selected user survey (~150 respondents): 12 admitted misresolving a market, 17 had a resolution cause major controversy; satisfaction 7.5/10. [U3] Critics call creator-bet "personal markets" endorsed insider trading; defenders cite creator autonomy. [U7 (s)] |
| Reputation / retention | [FACT] Monthly leagues in seven divisions ranked by mana earned; per-user calibration endpoint; daily quests and streaks. [M1][M10] [USER] Streaks make Manifold "embarrassing to recommend"; leagues may put newcomers in dead cohorts and reward short-term trading; survey respondents named addictiveness, "especially Leagues". [U8 (s)][U3] |
| Mobile / privacy | [FACT] iOS app 4.5 (147 ratings), age rating 18+ "Simulated Gambling". [M5] [USER] Apps described as web wrappers. [U9] [FACT] Open API, public data dumps, MIT-licensed code. [M1][M3] |

### 3.2 Metaculus

| Area | Findings |
|---|---|
| Positioning | [FACT] "Forecasting platform and aggregation engine", explicitly not a prediction market and without currency; growing weight on AI forecasting benchmarks (FutureEval, 2026 (s)). [C1][C7] |
| Creation | [FACT] User questions are "suggestions", edited and approved by moderators; priority topics (science, technology, AI, health, geopolitics…). [C1] Checklist: ~100 words of context, absolute dates, fallback sources, no questions on an individual's death, two-moderator review for controversial topics. [C2] |
| Communities | [FACT] "Communities" (Aug 2024): volunteer curators publish and resolve quickly, outside standard moderation, not counted in track records; ~40 by Feb 2025, mostly unlisted; set up by messaging Metaculus. [C3][C4] |
| Mechanics | [FACT] Probability slider (binary) and distributions (numeric/date); forecasts auto-withdraw after 10 % of the question's life unless reaffirmed; Community Prediction = recency-weighted median/average, **hidden when a question opens to avoid anchoring**. [C1] |
| Economy | [FACT] No currency; tournaments with cash prize pools. [C1] |
| Private use | [FACT] Private questions deprecated; paid private "domains" and invite-only private tournaments for organisations; Pro Forecasters for hire. [C1][C6] |
| Resolution | [FACT] Admins resolve per literal criteria ("like a contract"); **Ambiguous** (facts unclear) and **Annulled** (assumption broken / badly specified) are unscored; re-resolution possible; Resolution Council for high-impact questions. [C1] |
| Reputation | [FACT] Baseline (vs chance) and Peer (vs others) log scores, time-averaged; medals for top 1/2/5 % per period in accuracy, tournaments, comments and question writing; replaced Metaculus Points in Nov 2023. [C6][C8] [USER] Copying the community prediction earns steady baseline points (acknowledged by staff). [C8] |
| Onboarding / mobile | [FACT] 12-hour wait before commenting; tutorial being recreated. [C1] [USER/HYP] No official native app found. [U11 (s)] Code open-sourced Oct 2024 (BSD-2). [C9][C10] |

### 3.3 Good Judgment Open

[FACT] Probabilities, not trades; forecasts carry forward until updated; Brier and relative Brier vs crowd
median; per-challenge leaderboards; rationales, comments, badges; superforecaster selection includes
"quality comments and collegiality"; clarifications appended to question text; no private/team features
mentioned. [G1] [FACT] Researchers argue the relative scoring is improper because skipping questions can
improve a score. [G2] [HYP] Rationales + relative scoring build reputation without currency, but
selective participation is a leaderboard design risk.

## 4. Private and community features — cross-cutting view

| Product | Private groups | Who creates | Who resolves | Dispute path |
|---|---|---|---|---|
| Polymarket | None | Operator | UMA oracle (bonded, token vote) | 2 h challenge → token vote |
| Kalshi | None | Operator | Operator vs source agency | Support chat only |
| Manifold | None since 2023 (public/unlisted only) | Anyone | Creator | Moderator ladder, N/A by staff |
| Metaculus | Deprecated; paid domains, private tournaments, curated communities | Users suggest, moderators approve | Admins | @admins, Resolution Council |
| GJO | None | Operator | Operator | Clarification requests |
| Twitch predictions | Per channel (community = audience) | Streamer/mods | Streamer | None; cancel = refund; auto-refund after 24 h |
| Fatebook (Slack) | Per workspace | Anyone in channel | Author | None reported |

[HYP] None of the major platforms offers free private groups today: two never did, Manifold removed them and
Metaculus moved private use to paid offerings for organisations. The tools that serve private communities
are single-purpose and, in what we reviewed, lack reputation, receipts or a dispute process. This pattern is
consistent with an unmet need but equally with low demand or high cost of serving private groups; it does
not show which.

## 5. Community bots, corporate markets, discontinued products and literature

### 5.1 Community play-money patterns

- **Twitch Channel Points Predictions** [FACT]: launched for all Partners and Affiliates 12 Dec 2020;
  streamer or mods start a prediction; parimutuel ("proportionate share of the total pool"); 2–10
  outcomes; one active prediction per channel; ACTIVE → LOCKED → RESOLVED/CANCELED; cancel refunds;
  unresolved after 24 h → all points returned; points have no cash value. [T1][T2][T3 (s)] [HYP] The most
  proven mass-scale community play-money pattern: short-lived, host-resolved in a trusted community,
  parimutuel (no liquidity needed), earned currency, auto-refund. Lacks long horizons, calibration and
  reputation.
- **Discord/Slack bots** [FACT]: Manifold's Discord bot (trade/create from Discord) [B1]; open-source
  self-hosted bots (`elh/bettor`, `jgoping/prediction-bot`) [B2][B3]; various hosted betting bots
  (maintenance unverified). **Fatebook for Slack** (May 2023): anyone poses a question, others forecast,
  author resolves Yes/No/Ambiguous, Brier scores, workspace-only visibility. [B4] [USER] Positive early
  comments; current activity unverified. **watercooler.market** (2025): "Polymarket for your Slack
  channel", virtual "pizza slices", neutral referee, weekly "Chief Prediction Officer"; 53 upvotes, no
  usage evidence. [B5]
- **Telegram / Teams** [HYP]: no established play-money prediction bot found (search not exhaustive).
- **Friend-betting apps** [FACT, vendor-authored roundup]: BettorEdge and BetOpenly (real-money P2P, ID
  checks), BroThrow (tracks bets, friends settle off-app, member reputation), WagerLab (virtual coins). [B6]
  [HYP] Real-money friend betting forces KYC and state licensing; "tracker + social enforcement" is lighter.

### 5.2 Corporate and internal prediction markets

- **Google Prophit (2005–2011)** [FACT]: play money with ~$10k quarterly prizes; ~20 % of Googlers bet over
  three years; a third of markets were "fun" questions; ended amid failed public-launch ambitions and lost
  resources — co-founder: "We should have treated the internal instance as a product in its own right." [E1]
- **Google Gleangen (2020–)** [FACT]: 20 %-time project managers often did not approve; ~8 % of employees
  had bet by late 2022; managers valued "transparency, adjustability, accountability" over accuracy;
  forecasts threatened managers' control of information; forecasting *competitions* avoided these
  problems. [E1] Most popular use: return-to-office questions; no sign executives used it for decisions;
  the most valuable questions (acquisitions) raise insider issues. [E2]
- **Cross-firm** [FACT]: corporate markets "perform reasonably well" despite thinness (Cowgill &
  Zitzewitz 2015) [E3]. A practitioner review reports that HP, Google, Microsoft, Siemens, Ford, Nokia and
  Goldman used them only briefly, with 20–60 traders, and *attributes* this to champions leaving, weak
  prizes, ambiguous questions, threat to managers, morale effects and forecasts not changing decisions
  (Samotsvety 2021) [E4]. These are qualitative explanations; no longitudinal attrition study was found.
- **Vendors** [FACT]: Cultivate Labs now emphasises "continuous sensemaking" and AI forecasting [E5];
  Inkling still describes corporate/university use [E6]. **RAND Forecasting Initiative** (lineage
  Foretell → INFER → RAND, on Cultivate) "has concluded", archived read-only (date and reason not given). [E7]
  [HYP] Sponsor-funded platforms die with the sponsor; buyers want decision support, not trading.

### 5.3 Literature

- **Play vs real money accuracy** [FACT]: comparable accuracy in NFL markets (Servan-Schreiber, Wolfers et
  al. 2004) [L1]; other studies favour real money [L2]; Futuur's vendor analysis (19 094 markets, 2020–24):
  real money ~6 % better Brier, gap largest in thin markets (< 40 transactions); play money needed ~5–8× more
  participants for equal accuracy. [L3] This is the vendor's observational data, not a controlled
  comparison. [HYP] Small private groups are thin by definition, so accuracy will be limited; whether members
  care more about accuracy, winning or fun is unknown.
- **Gambling-harm design** [FACT]: loot-box spending correlates with problem-gambling severity (Zendle &
  Cairns 2018, replicated 2019; correlational) [L4]; UK FCA: trading apps with more "gaming" features
  (celebrations, frequent pushes, badges) associated with problem-gambling behaviour and over-trading [L5];
  sports-betting dark patterns: urgency pushes, lapsed-user offers, no loss display [L6]. No study isolating
  streaks was found.

## 6. Dimension summary

| Dimension | Strongest reference | Weakness observed | Implication for YapBet [HYP] |
|---|---|---|---|
| Positioning | Manifold (social, play money) | Drifted to monetisation and leverage | Stay play-money, non-convertible |
| Market creation | Manifold (anyone) + Metaculus checklist | Manifold: low-quality markets; Metaculus: slow approval | Anyone creates, with a checklist instead of approval |
| Discovery | — | Manifold search complaints | Small groups need a feed and a digest, not search |
| Mechanics | Twitch parimutuel for small groups | Order books/AMMs thin with few traders | M0.2 must test 2–10 participants |
| Play-money economy | Twitch (earned, no value) | Manifold devaluation and sweepcash churn | Never convert; never change rules abruptly |
| Community / private | Fatebook, Twitch | Incumbents retreated from private groups | Private-first architecture, not a bolt-on |
| Resolution | Manifold ladder, Metaculus ambiguous/annulled | UMA whale votes, Kalshi carve-out wording | Evidence, window, neutral reviewer, first-class cancel |
| Disputes | Manifold neutral moderator | Kalshi: none | Disputes decided by someone with no position |
| Reputation | Metaculus peer/baseline + periodic medals; P&L boards | Manifold leagues by mana; GJO skip gaming | Separate results and calibration views, minimum n, per season |
| Onboarding | Polymarket email/gasless wallets | Augur; KYC venues | No wallet for core use |
| Retention | No retention data found for any product | Manifold streaks criticised (opinion) | Weekly digest, seasons, no streaks; test which motivation matters |
| Sharing | Kalshi trade sharing | Public P&L enables tracking | Redacted receipts |
| Wallet | Polymarket abstraction | Four wallet types, collateral migrations | Wallet optional and late |
| Privacy | Kalshi off-chain positions | Polymarket public positions; Manifold private-data leak | Nothing readable on chain; careful access control |
| Moderation | Metaculus checklist (no death questions) | Reactive removals after backlash | Banned categories from day one |
| Mobile | Kalshi native apps | Manifold wrappers; Metaculus web-only | Mobile-first web, native later |

## 7. Patterns, avoidable complexity, underserved use cases

**Successful patterns worth adopting**

1. Rules box with named source, separate close and determination times, explicit edge-case handling
   (Polymarket, Kalshi, Metaculus checklist).
2. Creator/host resolves inside a trusted group, with refund on cancel and auto-refund on timeout (Twitch,
   Manifold). [HYP: "successful" here means widely used, not shown to cause retention.]
3. Neutral reviewer with no position for disputes (Manifold moderation ladder).
4. First-class "ambiguous/annulled → refund" outcome (Metaculus).
5. Hide the group consensus until a member commits, to avoid anchoring (Metaculus CP).
6. Reputation from calibration with periodic fresh starts (Metaculus medals, GJO) — and, separately,
   results-based standings (Manifold leagues, Kalshi/Polymarket P&L boards). Which motivates a small group
   is untested.
7. Visible, timestamped clarifications (Polymarket "Additional context", GJO).
8. Earned, non-purchasable, non-convertible currency (Twitch).

**Avoidable complexity**

1. Token-holder or bonded oracles (UMA).
2. Order books, maker rebates and fee formulas for thin markets.
3. Wallet zoo, collateral migrations, bridging.
4. Convertible currency, sweepstakes, devaluations.
5. Loans, leverage, margin, perps.
6. Streaks, leagues by currency earned, quest grinding.
7. Editorial approval queues for every question.
8. Private groups bolted onto a public platform (Manifold's 2023 leak).

**Underserved use cases**

1. Truly private groups with accountable resolution — the major platforms do not offer this for free today
   (whether because of low demand or cost is unknown).
2. Small-group social questions: project dates, office events, friend-group bets, personal challenges.
3. Results and track record *within a group* rather than against the internet.
4. Chat-native (Telegram/Teams) prediction with more than hobby-grade quality.
5. A clearly non-gambling, harm-aware alternative as "prediction" becomes a sportsbook word.

## 8. Sources (all accessed 2026-12-01)

Polymarket: [P1] https://www.covers.com/industry/polymarket-removes-waitlist-launches-for-american-ios-users-may-12-2026 ·
[P2] https://casinobeats.com/2025/07/22/polymarket-us-comeback-qcex-acquisition/ (s) ·
[P3] https://help.polymarket.com/en/articles/13364541-how-are-markets-created ·
[P4] https://www.oddsshopper.com/articles/prediction-markets/polymarket-traders-copy-trading ·
[P5] https://docs.polymarket.com/polymarket-learn/trading/fees ·
[P6] https://help.polymarket.com/en/articles/13364518-how-are-prediction-markets-resolved ·
[P7] https://docs.polymarket.com/trading/wallets-auth ·
[P8] https://help.polymarket.com/en/articles/13364163-geographic-restrictions ·
[P9] https://blogs.law.ox.ac.uk/oblb/blog-post/2026/11/illusion-justice-dispute-resolution-polymarket ·
[P10] https://help.polymarket.com/en/articles/13364548-how-are-markets-clarified (s) ·
[P11] https://cryptobriefing.com/orbscan-tracks-polymarket-trader-positions/ (s) ·
[P12] https://www.theblock.co/news/ecosystems/2026-03-04-polymarket-removes-nuclear-detonation-market-392161 (s) ·
[P13] https://cointelegraph.com/news/polymarket-removes-missing-us-pilot-market-backlash (s) ·
[P14] https://www.adn.com/business-economy/2026/10/20/polymarket-removes-contract-allowing-users-to-wager-on-fate-of-cornell-students-accused-of-rape/ (s) ·
[P15] https://www.theblock.co/post/348171/polymarket-says-governance-attack-by-uma-whale-to-hijack-a-bets-resolution-is-unprecedented ·
[P16] https://decrypt.co/329210/polymarket-rules-no-237m-controversial-bet-over-zelenskyys-suit (s) ·
[P17] https://fortune.com/2025/11/07/polymarket-wash-trading-inflated-prediction-markets-columbia-research/ (s) ·
[P18] https://npr.org/2026/01/05/nx-s1-5667232/polymarket-maduro-bet-insider-trading (s)

Kalshi: [K1] https://help.kalshi.com/markets/markets-101/suggesting-a-new-market ·
[K2] https://cftc.gov/filings/orgrules/rule091222kexdcm003.pdf (s) ·
[K3] https://help.kalshi.com/markets/market-faqs ·
[K4] https://help.kalshi.com/en/articles/13823843-what-is-kalshi-social ·
[K5] https://help.kalshi.com/en/articles/15891131-kalshi-social-community-guidelines (s) ·
[K6] https://help.kalshi.com/en/articles/13823778-signing-up-as-an-individual (s) ·
[K7] https://mwm.ai/articles/app-updates/kalshi-v9-9-113-removes-parlay-sharing-and-btc-chart-data-in-august-2026-update-causing-rating-drop (s) ·
[K8] https://www.theblock.co/post/391678/kalshi-ceo-defends-khamenei-market-design-after-backlash-says-platform-will-reimburse-all-fees ·
[K9] https://foxbusiness.com/technology/prediction-market-kalshi-sued-54m-iran-leader-bets-death-carveout-invoked (s) ·
[K10] https://frontofficesports.com/kalshi-bans-fines-2-traders-who-bet-on-inside-information/ ·
[K11] https://ca.trustpilot.com/review/kalshi.com (s) ·
[K12] https://forklog.com/en/kalshi-users-report-losses-after-ethics-led-cancellation-of-khamenei-market/ (s)

Other venues: [O1] https://law.justia.com/cases/federal/appellate-courts/ca5/22-51124/22-51124-2023-07-21.html ·
[O2] https://www.bloomberg.com/news/articles/2025-07-15/predictit-says-it-can-expand-political-trades-under-cftc-deal ·
[O3] https://news.bloomberglaw.com/securities-law/predictit-gains-cftc-approval-to-launch-regulated-exchange ·
[O4] https://cryptoslate.com/augur-users-down-90-percent-since-july-launch/ ·
[O5] https://www.theblock.co/research/defi-protocols/augurv2-launch-onboarding-73654 ·
[O6] https://forum.gnosis.io/t/gip-113-should-gnosis-dao-provide-grants-for-omen-2-0-initiative/9119 ·
[O7] https://futuur.substack.com/about ·
[O8] https://www.bloomberg.com/news/articles/2025-03-17/robinhood-unveils-prediction-markets-hub-for-us-retail-traders ·
[O9] https://www.axios.com/2025/12/19/prediction-markets-draftkings-predictions

Manifold: [M1] https://docs.manifold.markets/faq · [M2] https://news.manifold.markets/p/focusing-on-mana-bringing-sweepstakes ·
[M3] https://github.com/manifoldmarkets/manifold (`common/src/economy.ts`, `contract.ts`, `leagues.ts`; `backend/api/src/update-group-privacy.ts`, `donate.ts`, `buy-charity-giveaway-tickets.ts`) ·
[M4] https://en.wikipedia.org/wiki/Manifold_(prediction_market) · [M5] https://apps.apple.com/us/app/-/id6444136749 ·
[M6] https://manifold.markets/post/mana-shop-membership-subscription · [M7] https://manifold.markets/post/new-financial-system ·
[M8] https://manifold.markets/post/private-messages-deprecation-notice · [M9] https://manifold.markets/community-guidelines/moderation ·
[M10] https://github.com/manifoldmarkets/manifold/blob/main/common/src/leagues.ts

User feedback: [U1] https://www.lesswrong.com/posts/ptEtB4wbLixRuy8MG/manifold-markets-1 ·
[U2] https://ea.greaterwrong.com/posts/SM3YzTsXmQ6BaFcsL/you-probably-want-to-donate-any-manifold-currency-this-week ·
[U3] https://plasmabloggin.substack.com/p/survey-results-pt-2-manifold-on-manifold ·
[U4] https://manifold.markets/Mira/will-manifold-leak-everyones-privat ·
[U5] https://manifold.markets/Undo/will-manifold-markets-make-a-for-te-8ca525f94d5d (s) ·
[U7] https://forum.effectivealtruism.org/posts/EaR9xFxspmYRkm3eo/manifold-markets-isn-t-very-good (s) ·
[U8] https://manifold.markets/Austin/will-manifold-judge-betting-streaks , https://manifold.markets/SirSalty/will-leagues-be-the-most-impactful (s) ·
[U9] https://manifold.markets/OnlySlides/will-manifold-create-an-actual-mani ·
[U11] https://manifold.markets/DudleyDOODOO/will-metaculus-launch-an-app-before (s)

Metaculus: [C1] https://www.metaculus.com/faq/ (read via https://github.com/Metaculus/metaculus, `front_end/src/app/(main)/faq/page.tsx`) ·
[C2] https://www.metaculus.com/help/question-checklist/ (via repo) ·
[C3] https://www.lesswrong.com/posts/ZfJwD5TATCKgefwyH/metaculus-s-minitaculus-experiments-collaborate-with-us ·
[C4] https://www.lesswrong.com/posts/q5ihyrBWiGcRJfd7a/the-state-of-metaculus ·
[C6] https://www.metaculus.com/help/medals-faq/ , https://www.metaculus.com/help/scores-faq/ (via repo) ·
[C7] https://www.lesswrong.com/posts/E7wxQnBvYxgB3rTTk/announcing-metaculus-summer-2026-futureeval-bot-tournament (s) ·
[C8] https://www.lesswrong.com/posts/BhYopADF7krKPfQcB/metaculus-introduces-new-forecast-scores-new-leaderboard-and ·
[C9] https://www.lesswrong.com/posts/YzocHbJPitACkb5a4/metaculus-is-open-source · [C10] https://github.com/Metaculus/metaculus

GJO: [G1] https://gjopen.com/faq · [G2] https://ar5iv.arxiv.org/html/2106.11248

Twitch: [T1] https://blog.twitch.tv/en/2020/12/12/channel-points-predictions-let-your-viewers-guess-your-destiny ·
[T2] https://dev.twitch.tv/docs/api/predictions · [T3] https://legal.twitch.com/legal/predictions-terms-and-conditions (s)

Bots and social apps: [B1] https://manifold.markets/discord-bot · [B2] https://github.com/elh/bettor ·
[B3] https://github.com/jgoping/prediction-bot ·
[B4] https://www.lesswrong.com/posts/3ZiemGGKASziKcxi5/fatebook-for-slack-track-your-forecasts-right-where-your ·
[B5] https://www.producthunt.com/products/watercooler-market · [B6] https://www.bettoredge.com/post/best-betting-apps-for-friends (vendor-authored)

Corporate: [E1] https://asteriskmag.com/issues/08/the-death-and-life-of-prediction-markets-at-google ·
[E2] https://www.astralcodexten.com/p/mantic-monday-let-me-google-that ·
[E3] https://business.columbia.edu/sites/default/files-efs/pubfiles/25925/CowgillCorporatePredictionMarkets.pdf ·
[E4] https://samotsvety.org/blog/2021/12/31/prediction-markets-in-the-corporate-setting/ ·
[E5] https://www.cultivatelabs.com/ · [E6] https://inklingmarkets.com/about-us · [E7] https://randforecastinginitiative.org/

Literature: [L1] https://eprints.lse.ac.uk/36095 · [L2] https://researchonline.lse.ac.uk/id/eprint/36095 ·
[L3] https://futuur.substack.com/p/real-money-vs-play-money-prediction-market-accuracy (vendor) ·
[L4] https://eprints.whiterose.ac.uk/139116/ , https://eprints.whiterose.ac.uk/143229 ·
[L5] https://www.fca.org.uk/publications/research-articles/gaming-trading-how-trading-apps-could-be-engaging-consumers-worse ·
[L6] https://www.scientificamerican.com/article/how-sports-betting-apps-use-psychology-to-keep-users-gambling/
