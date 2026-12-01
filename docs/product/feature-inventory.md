# Feature Inventory and Prioritisation

Status: **DRAFT (M0.1)**. Priorities are proposals for owner review.

## 1. Stages and scales

| Stage | Meaning |
|---|---|
| **MVP** | Needed for the closed alpha to test the core loop (create → predict → resolve → digest). |
| **Beta** | After the alpha shows the loop works; second and third communities. |
| **Later** | Valuable but not needed to learn whether YapBet works. |
| **Explore** | Unclear value or high risk; needs a separate investigation before scheduling. |
| **No** | Deliberately excluded. |

Complexity (solo developer, excluding chain integration unless stated): **S** ≤ 1 week, **M** 1–3 weeks,
**L** > 3 weeks or ongoing operational load.

## 2. Inventory

### 2.1 Market types

| Feature | User value | Cx | Dependencies | Risks | Stage |
|---|---|---|---|---|---|
| **Binary (yes/no) markets** | The natural shape of a disagreement; easiest to understand. | S–M | M0.2 mechanism | Ambiguous criteria (risks §3) | **MVP** |
| **Multiple-outcome markets** | "Who will win the office chess tournament?", "Which month will X ship?" | M | M0.2 mechanism must handle N outcomes in thin markets | Thin liquidity per outcome; harder to explain payouts | **Beta** |
| **Numeric and date predictions** | "How many users at launch?" "When will the PR merge?" Great for calibration. | M–L | Scoring rule or bucketed outcomes (M0.2) | Hard UI on mobile; resolution precision disputes | **Later** (date first, as buckets) |
| **Personal challenges** ("I'll run 5 km every week in January") | Strong social motivation; commitment device. | S (as binary with subject = self) | Consent rules; self-resolution trust | The subject can manipulate the outcome by design — label it, separate from leaderboards; health/wellbeing pressure | **Beta**, self-subject only, excluded from calibration scores |

### 2.2 Communities and social

| Feature | User value | Cx | Dependencies | Risks | Stage |
|---|---|---|---|---|---|
| **Private communities** | The core proposition: in-jokes and local questions with people you know. | M | Auth, invites, roles | Privacy leakage (risks §9); single-community dependence | **MVP** |
| **Market comments** | Arguments are half the fun; reasons improve forecasts. | S | Notifications | Harassment; needs report/delete tools | **MVP** (flat, with "reason" on prediction) |
| **Prediction receipts** | Bragging rights, accountability, sharing loop. | S (card) / M (verifiable) | Anchoring for verify view | Leaks membership and beliefs (risks §9) | **MVP** (in-community card); verifiable view **Beta** |
| **Market templates** | Reduces ambiguous rules and creation time. | S | — | Template sprawl | **MVP** (5–10 curated) |
| **Weekly digests** | Primary retention without compulsive mechanics. | S–M | Email or bot channel | Becomes spam if empty; skip weeks with nothing | **MVP** (email or one chat platform) |
| **Leaderboards** | Social status; makes good forecasters visible. | S | Scoring definition | Rewards volume or risk-taking if based on raw YAP; demotivates the bottom half | **MVP** (per community, calibration-weighted, opt-out) |
| **Reputation and calibration** | The long-term reason to stay: "am I actually good at this?" | M | Recorded probabilities; proper scoring rule (M0.2) | Gaming via easy markets; small-sample noise — show confidence/sample size | **Beta** (MVP records the data) |
| **Seasons** | Fresh start for newcomers, natural review points. | S | Leaderboards | Season-end rush encourages volume — use calibration, not totals | **Beta** |
| **Achievements** | Light recognition for learning the product (first well-resolved market, first calibrated quarter). | S | Optional `ClaimAchievement` integration needs issuer registration (governance) | Turning into engagement farming; never reward volume, streaks or wins in a row | **Later**, non-monetary first |
| **Anonymous community membership** | Lets people predict on sensitive work topics without social risk. | L | Identity separation inside the service; moderation without names | False sense of anonymity; within a 10-person group, style and timing deanonymise; addresses never anonymous on chain | **Explore** — at most "names hidden until close", not anonymity |
| **Blind predictions** (hidden until close) | Removes anchoring on the loudest person; fairer for late joiners. | M | Mechanism compatibility (a visible price contradicts blindness — fits parimutuel or probability-only) | Commit–reveal cryptography is out of M0.1 scope; operator-side hiding is a trust-based alternative | **Beta** as operator-hidden; cryptographic version **Explore** |

### 2.3 Integrations

| Feature | User value | Cx | Dependencies | Risks | Stage |
|---|---|---|---|---|---|
| **Telegram bot** (create from chat, share card, digest) | Meets groups where the argument happens; Yapped's audience is chat-native. | M | Bot API; account linking | Bot spam; group privacy (bot sees messages only when addressed — prefer command-only mode) | **Beta** (first chat platform, *assumption*) |
| **Discord bot** | Communities and gaming groups. | M | Slash commands, OAuth | Server moderation expectations | **Later** |
| **Microsoft Teams app** | Corporate teams. | L | Tenant admin approval, app registration | Corporate policy: "betting" at work; admin consent friction | **Explore** |
| **Yapped integration** | Cross-promotion inside the same team; a quote can become a market ("Will he actually do it?"). | S–M | Yapped API or link scheme; shared identity (optional) | Couples two projects' roadmaps; mocking people → harassment risk (risks §8) | **Later** (deep link "make it a market" only) |
| **API-based oracles** (auto-resolve from GitHub, Jira, weather, sports, exchange rates) | Removes resolver burden and bias for objective questions. | M per source | Reliable public APIs; failure handling → fall back to human | Source outages, API changes, wrong mapping of "done"; maintenance per integration | **Later** (GitHub/Jira for team questions first) |
| **Verifiable market history** (anchors + verify view) | Trust: no silent edits of rules, outcomes or ledger. | M | YapChain SDK (M2.8.5), operator account, anchoring service | Users may read "on blockchain" as "true" or "anonymous" — copy must be precise | **Beta** (MVP can run without; **Decision D4**) |
| **Wallet deposit/withdraw** | Ownership and portability of YAP. | M–L | SDK, YapWallet (M2.10), reserve operations | Custody risk; support burden; privacy of withdrawn funds | **Later** |

### 2.4 AI

| Feature | User value | Cx | Dependencies | Risks | Stage |
|---|---|---|---|---|---|
| **Rule-clarity assistant** (flags vague terms, suggests criteria) | Fewer disputes; faster creation. | S–M | LLM API or simple heuristics first | Sends private community text to a third party — needs consent and a provider choice | **Beta** (heuristic checklist in **MVP**) |
| **Human vs AI forecasting competitions** | Novel, fun, and a calibration benchmark. | M | AI forecaster participant; clear labelling | AI as a whale moves thin markets; cost; the AI sees private questions | **Explore** (AI as a labelled forecaster without stake first) |

## 3. Proposed MVP feature set (summary)

Private communities with invites and roles · binary markets · written criteria, resolver, close and
resolve-by dates · conflict-of-interest declaration · predictions with optional reason and probability ·
flat comments · proposed resolution with evidence, dispute window and admin review · cancel-and-refund ·
per-community leaderboard (calibration-aware, opt-out) · in-community receipts · 5–10 templates · weekly
digest on one channel · basic moderation (report, hide, delete, member removal) · data export for members.

Chain anchoring and wallet features are **not required for the first alpha cohort** if the SDK is not yet
available; this is open decision D4 (see [roadmap](../plans/roadmap.md)).

## 4. Mechanics deliberately excluded

These are common in betting and engagement-driven products and are excluded because they encourage
compulsive play rather than better forecasting:

- Daily login rewards, streaks with loss on break, "come back" notifications.
- Loot boxes, random bonuses, spin-to-win, near-miss animations.
- Price-movement push alerts and live tickers designed for constant checking.
- Leaderboards ranked purely by YAP won or volume traded.
- Bonuses for betting more, larger or more often; "bet again" prompts after a loss.
- Purchasable YAP or any path from money to YAP or from YAP to money/prizes.
- Leveraged positions, parlays/accumulators, very short-horizon (minutes) markets.
- Social pressure mechanics such as public shaming of losses.

If a later feature starts to resemble one of these, it requires an explicit owner decision.
