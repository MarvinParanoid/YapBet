# Product Risks

Status: **DRAFT (M0.1, revised after review)**. Baseline assumption throughout: **play money only — no cash
redemption, no real-money trading, no purchasable YAP or points, no material prizes.** In the pre-SDK
prototype and alpha (D4, approved) the play money is **points**, which are not YAP and carry no promise of
conversion, redemption or future value. Mitigations are proposals unless marked with an approved decision.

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
| 9 | Privacy leakage | M | H | Nothing readable on chain; redacted receipts; no anonymity claims; I1/I4 expose every stake |
| 10 | Manipulation | M | M | Stake caps, multi-account checks, calibration-based rankings |
| 11 | Wallet onboarding and key-recovery friction | H (if required) | H | No wallet in the alpha; no wallet installation or crypto vocabulary for a first prediction; recovery design if I4 (D3) |
| 12 | Dependence on a single community | H | M | Second, unrelated community before beta; avoid colleague-only features |
| 13 | Legal and regulatory | L–M (baseline) | H | Keep the baseline; qualified review before any change |
| 14 | Maintenance burden | H | M | Small surface, no order book, no real money, few integrations |
| 15 | Operator trust and custody | M | M | Signed receipts and logs; published mechanism; export; model-dependent (D3) |
| 16 | Brand perception ("Bet") | M | M | Decision D12; non-gambling copy |

---

## 1. Empty markets and cold start

Evidence: a qualitative review reports that corporate prediction markets typically had 20–60 traders and
that many were short-lived, with champions leaving among the reasons given (Samotsvety 2021; Asterisk on
Google's Prophit/Gleangen — see [competitive landscape](../research/competitive-landscape.md)). These are
practitioner explanations, not measured causes. A third of Google's Prophit markets were "fun" questions;
that fun *drives* participation is our hypothesis, not a finding.

- A new community sees an empty feed and leaves.
- Mitigations: guided starter market on community creation (J10); 5–10 templates; organiser checklist
  ("create 3 markets this week"); the share link opens a *market*, not the app (J1); the digest highlights
  any activity, and skips a week when there is none rather than sending an empty email.
- Validation: alpha metric "markets created by someone other than the organiser in week 2".

## 2. Insufficient participation

- With 5–15 people, most markets will have 2–6 predictors. Price-discovery mechanisms built for crowds
  (order books) fail; even AMMs feel arbitrary when two people move the price by 30 %.
- A vendor analysis (Futuur 2025, observational) found the play-money accuracy gap largest in thin markets.
  Whether members care more about accuracy, winning points or fun is **unknown** until the alpha (A3).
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
- **Approved rule (D6, 2026-12-01):** permitted markets about a specific member require that member's
  consent; sensitive, humiliating and harmful personal topics are prohibited **regardless of consent**.
- Proposed prohibited categories (list awaiting owner confirmation; not configurable off): health,
  death, pregnancy, sexual life, relationships, crime accusations, protected characteristics, employment
  status or pay of a named person, appearance and body, and any market whose evident purpose is to
  ridicule or humiliate a person. Consent cannot unlock these.
- Further mitigations: markets naming a member are held pending until that member consents (J2); a non-member named person
  (e.g. a public figure) is allowed only for public-role questions; report button on every market and
  comment; admins can remove and the subject can request removal.
- Yapped-style humour ("things that should've stayed in the meeting") increases this risk if markets can be
  created *about* quotes and people. Yapped integration therefore comes later (feature inventory).

## 9. Privacy leakage

- On chain: anything in a memo or a transfer is public and permanent. Addresses are pseudonymous, **not
  anonymous**. Two different things must be kept apart:
  - *address linkage* — anyone can see which addresses transact with each other (e.g. all addresses that
    paid the YapBet escrow, or all addresses tagged with the same market reference);
  - *identity disclosure* — someone connects an address to a person, via YapBet's records, a shared receipt
    or address, or by matching timing and amounts with what they saw in the app. In a small community this
    is easy, so linkage should be treated as leading to identity *inside the group*.
- Exposure depends on the integration model (D3, deferred): I2 publishes deposits and withdrawals only; I1
  and I4 publish every stake (address, amount, time).
- Off chain: receipts reveal membership and beliefs; screenshots leave the group; digest emails go to work
  inboxes; an LLM assistant would send private text to a third party.
- Mitigations: put nothing readable about a community on chain (salted hashes at most); prefer per-user
  rather than per-market escrow references so stakes are not trivially grouped by market; receipts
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

- Augur's daily users fell by about 90 % within weeks of launch; press attributed this to node sync, buying
  ETH and gas fees (attributed causes, not established — see landscape §2.3). Polymarket today offers email
  sign-in and gasless smart wallets; that this drove its growth is **not established** (many other factors
  changed at the same time).
- Mitigation: no separate wallet installation or crypto knowledge needed for any core action (principle P3).
  Under I4 (embedded wallet) the friction moves to **key recovery**: a user who loses an unbacked device key
  loses their balance permanently, because YapChain accounts cannot be re-keyed. Under I0 (alpha) there is
  no wallet at all.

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

- In every model the operator runs the market logic off chain (YapChain has no escrow). In I2 it also
  holds all balances; in I1/I4 it holds open stakes in escrow. A bug or a dishonest operator could
  misallocate balances or settle incorrectly.
- The operator cannot create native YAP, but it **can create unbacked internal balances** in any off-chain
  ledger. A public reserve balance and a commitment to liabilities do not by themselves prove solvency or
  that all liabilities are included (see
  [chain integration concepts §4](../architecture/chain-integration-concepts.md#4-what-verification-can-and-cannot-establish)).
- Commitment checks show that records were not changed after the fact; they do not show that rules were
  fair, outcomes true or settlement correct.
- Mitigations: operator-signed receipts and an append-only signed event log (possible already in I0);
  published mechanism so members can recompute settlements; member data export; optional external anchoring
  of log heads. Residual risk accepted for a play-money product; revisit if YAP gains value.

## 16. Brand perception

- "YapBet" reads as a betting product. That fits the playful tone, but may block corporate adoption, app
  store review, or HR approval, and frames the product as gambling.
- Not a reason to rename now; it is open decision D12 with evidence to be gathered in the alpha (ask
  organisers whether the name was a barrier).
