# Positioning Alternatives

Status: **DRAFT (M0.1)**. A recommendation is given in §4; it is **not approved**.

Evidence references point to [competitive landscape](../research/competitive-landscape.md) (CL).

## 1. Alternatives

### A. Social prediction markets for private communities

*"Settle your group's arguments with a market."*

- **Audience:** existing small groups — teams, friends, hobby and gaming communities — that already argue in a chat.
- **Core loop:** disagreement in chat → market in a minute → friends predict → resolver settles → digest and bragging rights.
- **Differentiation:** private-first (Polymarket and Kalshi have no private groups; Manifold deprecated
  private groups in 2023 after a bug exposed private-market data, and Metaculus deprecated private
  questions — CL §3–4); user-created local questions that no public venue
  would list; resolution by people the group trusts, with procedure (dispute window, evidence) borrowed
  from public markets.
- **Closest analogues:** Twitch Channel Points predictions (host-resolved play money in a trusted
  community), hobby Discord/Slack bettor bots, watercooler.market (CL §5).

### B. Play-money forecasting and reputation platform

*"Find out who's actually right."*

- **Audience:** people who enjoy forecasting and want a track record: rationalist/EA-adjacent forecasters,
  analysts, engineers; also teams wanting a "forecasting habit".
- **Core loop:** questions → probabilities → resolution → calibration and scores → seasons.
- **Differentiation:** would need to beat Metaculus (scoring, tournaments), Good Judgment Open and Fatebook
  (lightweight personal forecasting, Slack integration) on their home turf. A possible niche: forecasting
  for small groups with private calibration.
- **Closest analogues:** Metaculus, GJO, Fatebook, Manifold's calibration page (CL §3–5).

### C. Web3-native social prediction platform with verifiable history

*"Predictions nobody can edit."*

- **Audience:** crypto-native users and YapChain ecosystem participants.
- **Core loop:** connect wallet → stake YAP on chain → verifiable payouts → on-chain reputation.
- **Differentiation:** verifiable history and portable reputation. Polymarket already owns the crypto
  prediction market category with real money; Augur and Omen show that crypto-native onboarding
  (wallets, fees, sync) kills small markets (CL §2, §5).
- **Fit with YapChain:** YapChain v2 has no contracts or escrow, so "web3-native" market logic is
  impossible without protocol changes that M0.1 may not introduce. The platform would still be a
  trusted operator with a public ledger attached.

### D. (Additional) Team forecasting habit without stakes

*"Fatebook for your team, in Telegram."*

- **Audience:** work teams; managers who want calibrated estimates (ship dates, incident counts).
- **Loop:** question in a chat → probability → resolution → team calibration.
- **Differentiation:** chat-native (Telegram/Teams) where Fatebook is Slack-first; no money-like stakes at
  all, which removes most legal and HR concerns.
- **Why considered:** literature on corporate markets shows thin participation, management discomfort and
  insider problems with *markets* in companies, while forecasting competitions avoid many of them (CL §5,
  Asterisk on Google). D does not use YAP meaningfully, which weakens the ecosystem fit.

### E. (Additional) Chat-bot-only product

*"A prediction bot for your group chat."*

- Same audience as A, but no app: everything happens in Telegram/Discord. Lowest friction to start; weak
  identity, weak UI for rules and disputes, platform dependence, and hard to build reputation or
  receipts. Better treated as a **channel for A** than as a positioning.

## 2. Comparison

Scale: ●●● strong/favourable · ●● medium · ● weak/unfavourable (for "friction", "complexity", "network
effects dependence", "privacy requirements" and "operational burden", ●●● means *favourable*, i.e. low).

| Criterion | A Private social | B Forecasting/reputation | C Web3-native | D Team forecasting | E Bot-only |
|---|---|---|---|---|---|
| Target audience clarity | ●●● existing groups | ●● forecasting enthusiasts | ● crypto users (tiny inside YapChain) | ●● work teams | ●●● chat groups |
| Differentiation vs incumbents | ●●● private-first gap | ● Metaculus/GJO/Fatebook strong | ● Polymarket owns category | ●● Fatebook exists | ●● hobby bots exist |
| Adoption friction (low = good) | ●● invite + login | ●● | ● wallet, fees, keys | ●●● | ●●● |
| Retention potential | ●● social, but group-dependent | ●●● track record compounds | ● speculation-driven | ●● fades without sponsor (CL §5) | ● novelty |
| Technical complexity (low = good) | ●● | ●● scoring | ● custody, signing, recovery, contracts absent | ●●● | ●● |
| Dependence on network effects (low = good) | ●●● only needs one group | ● needs many forecasters and questions | ● needs liquidity | ●●● | ●●● |
| Value provided by YapChain | ●● currency + tamper-evident record | ● reputation could be off-chain | ●●● in theory, ● in practice (no contracts) | ● hardly any | ● |
| Privacy requirements (low = good) | ● high: private groups, people as subjects | ●● | ● public chain vs private bets | ● work data | ● chat content |
| Solo operational burden (low = good) | ●● moderation per community is delegated | ●● question curation is heavy | ● custody, support, compliance | ●●● | ●● platform API churn |

## 3. Observations

- A is the only alternative where the **gap is visible in the evidence**: the big venues are public and
  operator-listed; the play-money and forecasting platforms withdrew private groups and questions; the social bots
  that exist are hobby-grade.
- B's strongest element — calibration as a long-term reason to stay — is cheap to add to A and is what
  most clearly distinguishes YapBet from gambling-style "bet with friends" apps.
- C's "verifiable history" is valuable as a **property** (rules and outcomes cannot be silently edited) but
  not as a **positioning**: the audience is small, the onboarding cost is the main reason crypto
  prediction markets lost users, and on-chain market logic is unavailable.
- D is a strong fallback if the alpha shows that stakes add nothing for work teams, or if YAP stakes face
  HR/legal objections. It can be offered as a market type inside A ("probability-only market").
- E is a distribution channel, not a product.

## 4. Recommendation (not approved)

**A, with B as the retention layer and C as a quiet trust layer** — "private social prediction markets
where your track record is real and the rules can't be rewritten".

- Lead with A in all copy and onboarding.
- Record probabilities from day one so B-style calibration and seasons can be added without migration.
- Use YapChain where it adds a guarantee users can feel (rules/resolution records, verifiable receipts,
  a currency the operator cannot inflate) and keep it invisible elsewhere.
- Keep D available as a market type and as a pivot path; keep E as the chat channel for A.

What would change the recommendation:

- Alpha shows members ignore stakes but engage with probabilities → move towards D/B.
- Organisers cannot get members past login → invest in E first.
- YapChain gains contracts or escrow in a future protocol version (not proposed here) → revisit C.
