# Product Risks

Status: **DRAFT (M0.1)**. Baseline assumption throughout: **play-money YAP only — no cash redemption, no
real-money trading, no purchasable YAP, no material prizes.** Mitigations are proposals.

This document is not legal advice and does not claim legal compliance. §13 lists the questions that need
qualified review before that baseline changes.

Rating: **L**ikelihood and **I**mpact as H/M/L for the closed alpha (5–50 people, 1–3 communities).

## Summary

| # | Risk | L | I | Main mitigation |
|---|---|---|---|---|
| 1 | Empty markets / cold start | H | H | Starter templates, seeded markets from the organiser, digest-first |
| 2 | Insufficient participation over time | H | H | Mechanism that works with 3 participants; low-frequency rhythm; seasons |
| 3 | Ambiguous market rules | H | M | Mandatory criteria, ambiguity checklist, append-only clarifications, cancel-and-refund |
| 4 | Malicious market creators | M | M | Rules locked at first prediction; creator reputation; admin removal |
| 5 | Resolver abuse | M | H | Evidence, dispute window, independent review, resolver history |
| 6 | Conflicts of interest | H | M | Declaration, labels, configurable trading ban for resolver/subjects |
| 7 | Insider information | H | L–M | Accept and disclose in play money; exclude categories that create pressure |
| 8 | Harassment and sensitive personal markets | M | H | Consent for markets about members; banned categories; reporting |
| 9 | Privacy leakage | M | H | Nothing readable on chain; redacted receipts; no anonymity claims |
| 10 | Manipulation | M | M | Stake caps, multi-account checks, calibration-based rankings |
| 11 | Wallet onboarding friction | H (if required) | H | No wallet for core use; wallet only for optional withdrawal |
| 12 | Dependence on a single community | H | M | Second, unrelated community before beta; avoid colleague-only features |
| 13 | Legal and regulatory | L–M (baseline) | H | Keep the baseline; qualified review before any change |
| 14 | Maintenance burden | H | M | Small surface, no order book, no real money, few integrations |
| 15 | Operator trust and custody | M | M | Anchored ledger roots, open rules, export; no custody of money |
| 16 | Brand perception ("Bet") | M | M | Decision D12; non-gambling copy |

---

## 1. Empty markets and cold start

Evidence: corporate prediction markets typically had only 20–60 traders and faded when champions left
(Samotsvety 2021 review; Asterisk on Google's Prophit/Gleangen — see
[competitive landscape](../research/competitive-landscape.md)). A third of Google's Prophit markets were
"fun" questions, which suggests fun drives participation.

- A new community sees an empty feed and leaves.
- Mitigations: guided starter market on community creation (J10); 5–10 templates; organiser checklist
  ("create 3 markets this week"); the share link opens a *market*, not the app (J1); the digest highlights
  any activity, and skips a week when there is none rather than sending an empty email.
- Validation: alpha metric "markets created by someone other than the organiser in week 2".

## 2. Insufficient participation

- With 5–15 people, most markets will have 2–6 predictors. Price-discovery mechanisms built for crowds
  (order books) fail; even AMMs feel arbitrary when two people move the price by 30 %.
- Play-money accuracy degrades most in thin markets (Futuur 2025 vendor analysis, see landscape) — but
  for friend groups accuracy is secondary to fun and bragging rights (*hypothesis*).
- Mitigations: M0.2 must evaluate mechanisms specifically at 2–10 participants; probability-only
  forecasts as a fallback; slower rhythm (weekly) instead of daily; community estimate shown with "n = 4".

## 3. Ambiguous market rules

The largest source of conflict in every product reviewed: Polymarket's UMA disputes (Zelenskyy "suit"
market, 2025), Kalshi's Khamenei death carve-out wording mismatch (2026), and GJO clarifications.

- Mitigations: mandatory criteria, source of truth and ambiguity rule (J2); a checklist that flags vague
  terms; rules **locked** at first prediction; clarifications append-only and timestamped; material changes
  only via cancel-and-refund; the ambiguity rule is shown on the prediction screen, not buried.

## 4. Malicious market creators

- Bait markets with hidden conditions, misleading titles, markets designed so the creator profits from
  knowledge they control, spam.
- Mitigations: title and criteria shown together; rules locked; creator's resolution and dispute history on
  the market; admins can cancel-and-refund; per-member creation rate limit; community setting "admins
  approve new markets".

## 5. Resolver abuse

- Resolver picks the outcome that benefits themselves or friends, or simply never resolves.
- Mitigations: evidence field mandatory; proposed → final with a dispute window; disputes decided by
  someone other than the resolver (J6); resolver's past disputes and overturns visible; auto-cancel and
  refund when the resolver disappears (Twitch auto-refunds after 24 h — see landscape).
- Residual: in a 5-person group, social pressure decides more than procedure. Accept, keep the record.

## 6. Conflicts of interest

- The creator, resolver, or the subject of a market can influence the outcome ("Will I finish the
  report by Friday?").
- Mitigations: declaration at creation (J2) and a visible label; community policy: resolver may not
  predict (default on), subjects may predict only if labelled; personal challenges excluded from calibration
  scores (feature inventory).

## 7. Insider information

- In a team, someone always knows more (the release manager knows the release date). Real-money venues ban
  insider trading (Kalshi fined and banned two traders, Feb 2026). In play money between colleagues it is
  mostly a fairness and morale issue.
- Mitigations: treat it as disclosure, not enforcement — "I have inside knowledge" toggle and label;
  discourage markets about confidential company matters (Google's Gleangen hit exactly this: acquisitions
  and resourcing questions create insider and management problems); community rule templates for work
  teams exclude confidential topics.
- Do not build surveillance or enforcement tooling in MVP.

## 8. Harassment and sensitive personal markets

- "Will Alex get fired?", "Will they break up?", markets on health, pregnancy, death, crime accusations.
  Public platforms remove such markets reactively after backlash (Polymarket removed several in 2026;
  Kalshi has a no-death-markets policy). In a small group the target is a real colleague or friend.
- Mitigations (proposed defaults, not configurable off): banned categories — health, death, pregnancy,
  sexual life, crime accusations, protected characteristics, employment status of a named person;
  markets naming a member require that member's consent before opening (J2); a non-member named person
  (e.g. a public figure) is allowed only for public-role questions; report button on every market and
  comment; admins can remove and the subject can request removal.
- Yapped-style humour ("things that should've stayed in the meeting") increases this risk if markets can be
  created *about* quotes and people. Yapped integration therefore comes later (feature inventory).

## 9. Privacy leakage

- On chain: anything in a memo or a transfer is public and permanent. Addresses are pseudonymous and
  linkable, **not anonymous**. A YapBet withdrawal ties an address to a person for anyone who knows either.
- Off chain: receipts reveal membership and beliefs; screenshots leave the group; digest emails go to work
  inboxes; an LLM assistant would send private text to a third party.
- Mitigations: on chain only salted hashes and aggregate reserve movements (chain integration I2); receipts
  redacted by default for public sharing; explicit copy before any public export; no third-party
  analytics with message content; LLM features behind explicit opt-in; data export and deletion for
  members; retention policy (decision D9). Never state "anonymous" anywhere in the product.

## 10. Manipulation

- Multiple accounts to farm starting balances; collusion (two friends move a market to bait others);
  self-resolution of self-influenced outcomes; leaderboard gaming by predicting only on near-certain
  markets (GJO's relative scoring has a known selective-participation issue — see landscape).
- Mitigations: invites tied to identity provider accounts; starting balance policy decided in M0.2 with
  farming in mind; per-market stake caps; leaderboards weighted by calibration and with minimum sample
  sizes; show "n" next to every score.

## 11. Wallet onboarding friction

- Augur lost about 90 % of its launch users within weeks; node sync, buying ETH and gas were cited
  (see landscape). Polymarket's growth followed hiding wallets behind email sign-in and gasless relayers.
- Mitigation: no wallet required for any core action (principle P3). Wallet is an advanced, optional path
  for withdrawals and independent verification, after YapWallet exists.

## 12. Dependence on a single community

- The first audience is colleagues of the developer. Risk: product overfits to one team's humour, one
  language, one chat tool; feedback is polite rather than honest; colleagues' workplace relations
  constrain what can be tested.
- Mitigations: recruit a second, non-colleague community (friends or a hobby group) before beta; keep
  Teams-specific features in "Explore"; anonymous feedback form in alpha; bilingual RU/EN like Yapped
  (decision D10).

## 13. Legal questions requiring qualified review

The baseline (no purchase, no redemption, no prizes, no transferable value) is chosen to keep YapBet
outside gambling and financial regulation, but **this research does not establish that it does**. A
qualified lawyer in each relevant jurisdiction must review before any of the following changes, and
ideally before a public launch:

1. **Value of YAP.** If YAP gains a market price anywhere (exchange listing, peer trades for money, a
   YapChain mainnet with transferable tokens), does staking YAP on outcomes become gambling or a
   regulated event contract (e.g. CFTC event contracts in the US, gambling licences in the EU/UK/RU)?
2. **Withdrawals to self-custody.** Does allowing YAP won in YapBet to leave the service into a
   transferable on-chain account create "something of value" for gambling-law purposes?
3. **Prizes.** Any prize, even small or non-cash (gift cards, merchandise, extra holidays at work), may
   create a lottery/sweepstakes/gambling question; Google's Prophit used prizes.
4. **Purchase.** Any way to buy YAP or boosts with money.
5. **Employment context.** Betting-like activity among employees: works council/HR policy, harassment and
   anti-discrimination rules, use of confidential information, data processing of employees.
6. **Data protection.** GDPR (or local equivalents) for personal data in markets about people, receipts,
   chat-bot integrations, retention and deletion, cross-border processing; interaction with immutable
   on-chain data (even hashes may be personal data in some interpretations).
7. **Age.** Minimum age for a betting-like play-money product; app store rules.
8. **App stores and platforms.** Apple, Google, Telegram, Discord and Microsoft policies on simulated
   gambling, real-money and "prediction" apps.
9. **Securities/commodities.** Whether markets on financial instruments or company metrics raise issues
   even with play money (e.g. a work team betting on its employer's share price with insider knowledge).
10. **Operator liability** for user-generated markets (defamation via market titles, harassment).

## 14. Maintenance burden

- Every integration (chat bots, oracles), every market type, and every moderation tool is permanent work
  for one developer. Real-money and custody products need 24/7 operations; YapBet must not.
- Mitigations: binary markets only in MVP; one chat platform; no order book; no real money; oracles only
  after human resolution works; batch anchoring (one transaction per period, not per action); boring,
  well-supported stack (selected later).

## 15. Operator trust and custody

- In the I2 model YapBet holds the YAP reserve and runs all market logic. A bug or a dishonest operator
  could misallocate balances.
- Mitigations: anchored ledger roots and receipts make silent changes detectable; published market
  mechanism; member data export; reserve address public; no real money at stake. Residual risk accepted for
  a play-money product; revisit if YAP gains value.

## 16. Brand perception

- "YapBet" reads as a betting product. That fits the playful tone, but may block corporate adoption, app
  store review, or HR approval, and frames the product as gambling.
- Not a reason to rename now; it is open decision D12 with evidence to be gathered in the alpha (ask
  organisers whether the name was a barrier).
