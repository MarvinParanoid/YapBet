# Privacy Requirements

Status: **REVISED (M0.5.1, YapChain-first), awaiting owner acceptance**. Normative for the MVP on native testnet YAP
([YapChain-first](../architecture/yapchain-first.md), Model A). Turns the [privacy model](../architecture/privacy-model.md) into
enforceable rules for every output channel, and defines the data inventory, retention, export, deletion and community
closure. M0.5.1 adds the public-chain rules (§4a), zero-stake forecasts in names-hidden markets (§2.10) and the D46
commitment-metadata rules (§2.11). Security controls (sessions, audit log, secrets, evidence files) are in
[auth and security](auth-and-security.md) (`SEC-…`); the verifiable export bundle is defined in
[canonical formats](canonical-formats.md); tables in [database design](database-design.md); endpoints and error codes
in the [API contract](api.md).

Rules are numbered `PRV-…`. Items marked **(D9)** or **(owner)** are recommended defaults that need owner approval;
items marked **(legal)** depend on the legal review ([auth and security §13](auth-and-security.md)).

## 1. Principles and honest limits

| ID | Rule |
|---|---|
| PRV-G1 | **Names hidden is an interface-level rule, not anonymity.** In `NAMES_HIDDEN` markets the server withholds who predicted, on which side, how much and when, from every other member, admin, creator, resolver and reviewer. The **operator always knows** (it settles the ledger), and other members can often infer identities in small groups, by collusion or by differencing ([privacy model §3.1](../architecture/privacy-model.md#31-inference-risks-in-hidden-identity-mode)). User-facing copy never says "anonymous" (REQ-B7) and says "YapBet can see who predicted" (D30 wording). |
| PRV-G2 | **Enforced by the server.** Every rule below is applied in the API layer and in every job that produces output (aggregates, feed, notifications, emails, exports, logs). The SPA never receives data it must hide. |
| PRV-G3 | **Minimisation.** YapBet collects: email address, display name, language, age confirmation, terms acceptance, the content members create, the YapChain data of the member's own deposits and withdrawals (sender and withdrawal addresses, transaction ids, amounts, times, deposit codes; §4a), and the technical data listed in §5. No real name, phone number, date of birth, location, contacts, device identifiers, analytics or advertising identifiers. |
| PRV-G4 | **Scoped identifiers.** Community logs and exports use the community-scoped `cmid`, names-hidden displays use per-market pseudonyms; the HMAC key `k_member` is never exported ([README identifiers](README.md#identifiers), SEC-K4). These hide linkage from members, not from the operator. |
| PRV-G5 | Open markets and challenges are not private within the community: identities, sides, stakes and times are visible to members; for Open markets also the forecast probabilities (if given) (privacy model §2). Challenges are always named (REQ-H6). **Challenge probabilities are private** (D94, CH-R1): a party's optional probability is returned only to that party (`my_probability`) and on that party's own receipt; it is never shown to the other party, the arbiter or any member, never logged, never scored, and never part of a feed item, export or aggregate. |
| PRV-G6 | **YapChain is public.** Every YapChain transaction (sender, recipient, amount, memo, block time) is visible to anyone, linkable and permanent. Stakes, forecasts, settlements and balances inside YapBet never touch the chain (Model A); deposits, withdrawals, grant-budget funding and log anchors do (§4a). User-facing copy on wallet screens says so plainly; it never says or implies that wallet activity is private. |

## 2. Names-hidden markets: rules per output channel

A **hidden fact** is any of: that a specific member has, or has not, a position in a `NAMES_HIDDEN` market; the side,
stake, probability or time of any of their predictions or forecast revisions; their per-market result. Only the
member themself and the operator may learn a member's hidden facts.

### 2.1 Timing (PRV-T)

| ID | Rule |
|---|---|
| **PRV-T** | **No per-prediction timing or existence signal on any channel.** No output visible to anyone other than the predicting member may change, appear or be timed as a consequence of an individual prediction or forecast revision in a `NAMES_HIDDEN` market, except through the batched aggregates of PRV-A3. This covers: the community log (no entry per prediction or revision; private leaves committed at close, [state machines §8.4](domain-state-machines.md#84-names-hidden-markets-and-the-log)), signed log heads, log indexes, the activity feed, notifications, emails, market "last activity" times and sort orders, `ETag`/`Last-Modified` of shared resources, member balances and leaderboards, counters, and response content seen by other members. |
| PRV-T1 | Market cards and lists sort and label names-hidden markets by `opened_at`, `close_at` and the time of the last published aggregate batch only. |
| PRV-T2 | Shared resources about a names-hidden market (market detail, aggregate, comment list) carry `ETag`/`Last-Modified` derived from the published batch and from non-hidden events (comments, clarifications, status changes), never from prediction writes. |
| PRV-T3 | Receipts for names-hidden predictions are delivered **only** to the member, in the API response and the member's own receipt list; no email per prediction or revision (for any market, to keep one rule). |
| PRV-T4 | There are no presence, "online", "last seen" or "typing" indicators in the MVP. |
| PRV-T5 | A member has **one YAP balance** across all communities (REQ-C4). No endpoint shows another member's balance, YAP history, deposits, withdrawals, withdrawal addresses, deposit code or grant status (`getYapBalance`, `listYapHistory` and the other `wallet` operations return the caller's own data only); leaderboards exclude names-hidden contributions until the season is finalised (PRV-L1), so neither a stake lock nor a settlement in a names-hidden market is visible to others. |

### 2.2 Aggregates

| ID | Rule |
|---|---|
| PRV-A1 | `NAMES_HIDDEN` can be chosen only in communities with **≥ 4 active members** at creation (REQ-M2). A later drop below 4 does not change the market; PRV-A2 still applies. |
| PRV-A2 | Aggregates (pool shares, payout multipliers, community probability, total pool, predictor count) are shown only when the published batch contains **≥ 3 distinct staking predictors** (members with a position; zero-stake forecasters do not count, PRV-ZF2); before that the market shows "too few predictions to show" and nothing else about activity. The probability aggregate additionally needs ≥ 3 distinct members with a current forecast, where zero-stake forecasters count (PRV-ZF3). |
| **PRV-A3** | **Batching**: aggregates are recomputed by the `hidden_aggregates` job at fixed wall-clock boundaries every **30 minutes** (`:00` and `:30` UTC) and **at close**, from predictions and revisions with `t <` the boundary; between batches the published values do not change. The batch time, not the prediction time, is what members see ([state machines §10](domain-state-machines.md#10-background-jobs)). |
| PRV-A4 | **Rounding**: YES pool share rounded to the nearest 5 % (NO = 100 % − YES, so shares sum to 100 %); payout multipliers (D31) computed **from the rounded shares**, never from exact pools; community probability rounded to 5 %; total pool rounded to the nearest **5 YAP** (5 000 000 yip) below 100 YAP and to the nearest **10 YAP** from 100 YAP (rescaled from the M0.5 50/100-point steps with the 25 YAP default `stake_cap`; ties round half up, computed on integer yip) **(owner)**. |
| PRV-A5 | **Coarse counts**: predictor counts shown only as ranges **3–4, 5–9, 10+**; the count is of staking predictors only (PRV-ZF2). |
| PRV-A6 | **Freeze at close**: the close batch is final; it is the only aggregate shown after close, through settlement and afterwards. Membership changes after close do not change it. |
| PRV-A7 | Membership changes (join, leave, removal) never trigger an aggregate recomputation outside the schedule. |
| PRV-A8 | Exact pool totals for names-hidden markets are not shown to members at any time. Residual (documented, not fixable): a participant can derive the exact winning-pool ratio from their own payout line and stake (§9). |

### 2.3 API responses

| ID | Rule |
|---|---|
| PRV-API1 | No endpoint returns another member's predictions, forecasts, positions, results or receipts in a names-hidden market, in any form (lists, counts, filters, profile pages, "markets I have in common", search). The only per-person data in such a market's responses is the caller's own. |
| PRV-API2 | Members' profile pages list only Open-market and challenge activity; a names-hidden market appears on another member's profile only as its own role-based facts that are public anyway (creator, resolver, named reviewer, subject). |
| PRV-API3 | Market responses state whether the **resolver** or **subject** may predict (policy) but never whether they did, except where the policy requires disclosure (REQ-P5: if `resolver_may_predict` is on, the market shows that the resolver has a position — this disclosure is the one sanctioned exception and is shown at the next batch, not immediately). |
| PRV-API4 | Responses to the caller about their own actions (e.g. "your prediction was accepted") are not observable by others. |

### 2.4 Activity feed

| ID | Rule |
|---|---|
| PRV-F1 | For names-hidden markets the community activity feed contains only **market opened**, **market closed** (a time-determined event) and **market settled** (with outcome). No prediction, forecast, comment, dispute, vote or result events, and no "N people predicted" items. |
| PRV-F2 | A member's own feed may show their own hidden-market actions (visible to them only). |

### 2.5 Notifications and emails

| ID | Rule |
|---|---|
| PRV-N1 | No notification or email ever says or implies that a specific member predicted, revised, disputed or commented in a names-hidden market ("X predicted", "X joined the pool", "Participant 3 replied" sent to a list that reveals who was notified). |
| PRV-N2 | Notifications for names-hidden markets go to recipient sets that do not depend on hidden facts: market opened, closing soon and settled go to all members who follow the community or market; at settlement each member receives one message, with their own result appended only for participants, sent in the same batch so delivery time does not differ. |
| PRV-N3 | Dispute and vote notifications go to roles determined by eligibility (reviewer, eligible admins, eligible voters). Receiving one tells a member only that they themselves are eligible, which they already know; the recipient list is never shown. |
| PRV-N4 | Digest emails show names-hidden markets as aggregates only (privacy model §6). |

### 2.6 Comments

| ID | Rule |
|---|---|
| PRV-C1 | In names-hidden markets every commenter except the named **resolver** (whose role is public) is shown with a **per-market pseudonym** "Participant n". The pseudonym does not reveal whether the commenter has a position: commenters without a position receive pseudonyms from the same space. |
| PRV-C2 | `n` is drawn uniformly at random (CSPRNG) from the unused six-digit labels 100 000…999 999 at the member's first prediction, first zero-stake forecast **or** first comment in that market (PRV-ZF6), stored, never changed (it survives a `k_member` rotation, SEC-K3) and never reused (D70; it replaces the earlier 1…99 space, which capped a market at 99 participants). It is **not** the order of first prediction, which would reveal counts and timing, and it is independent across markets. |
| PRV-C3 | Dispute claims, evidence added by claimants, and reports in names-hidden markets carry the same pseudonym. |
| PRV-C4 | Admins handling a report see the content and the pseudonym only (privacy model §2.1 rule 7). |

### 2.7 Settlement, results and leaderboards

| ID | Rule |
|---|---|
| PRV-S1 | Each member sees only **their own settlement line** (stake, payout, refund kind, score) plus the frozen aggregates and the outcome. A zero-stake forecaster has no settlement line; they see only whether their forecast was scored and its Brier score (own data). |
| PRV-S2 | The community log entry `MARKET_SETTLED` for a names-hidden market contains the outcome, settlement kind, reason, void cause and the commitments (input root, **output root**), never per-member lines or cmids ([canonical formats](canonical-formats.md)). Members verify their own line by an inclusion proof delivered with their receipt. |
| PRV-L1 | Leaderboards follow [reputation §5](reputation.md#5-names-hidden-markets-on-the-boards) (REP-H1…H5): **live boards** of a running season and every member-visible figure about other members exclude names-hidden contributions; **finalised season boards** include them only inside season totals, never itemised. A board that changed at the settlement of a names-hidden market would reveal its participants (PRV-T). |
| PRV-L2 | Each member sees their own names-hidden results and scores only in their private view, labelled "only you can see this" (REP-H4). The forecasting-board thresholds of [reputation](reputation.md) apply unchanged. |

### 2.8 Errors

| ID | Rule |
|---|---|
| PRV-E1 | An error response MUST NOT depend on another member's hidden facts. For every request, the status, error code and message are the same whether or not any other member has a position in a names-hidden market. |
| PRV-E2 | Errors MAY depend on the **caller's own** hidden facts: e.g. "you cannot review this dispute because you have a position" or `OTHER_SIDE` are allowed, because the caller knows their own position. |
| PRV-E3 | Where a check would otherwise depend on another member's position (see §3), the rule is designed so that the check does not need it, rather than returning a vague error. |

### 2.9 Exports

| ID | Rule |
|---|---|
| PRV-X1 | A member's export contains **their own** names-hidden data: predictions, forecasts (including zero-stake forecasts), receipts, settlement lines, pseudonym numbers and the inclusion proofs for their own private leaves. |
| PRV-X2 | The **community-log export** contains, for names-hidden markets, only the log entries (which hold commitments, padded roots and size buckets, not per-prediction data) plus the member's own proofs; never other members' leaves or dummy-leaf salts (PRV-H6). |

### 2.10 Zero-stake forecasts (REQ-W9, D47)

A zero-stake forecast (state machines P3) records a probability without a stake. In a names-hidden market its
existence, value and time are **hidden facts** of the forecaster, exactly like a prediction.

| ID | Rule |
|---|---|
| PRV-ZF1 | Zero-stake forecasts follow every names-hidden rule of a forecast revision: no per-forecast log entry (private leaf, §2.11), receipt only to the member (PRV-T3), no feed item, notification or email (PRV-F1, PRV-N1), not on other members' profiles or live boards (PRV-API2, PRV-L1). The caller's own zero-stake forecast is returned only in the caller's own market view. |
| PRV-ZF2 | **Pool-derived figures need ≥ 3 distinct *staking* predictors.** Pool shares, pool total, payout multipliers, the predictor range (PRV-A5) and the `AggregatesShown` / `AggregatesWithheld` switch count only members with a position. Zero-stake forecasters never count toward them. |
| PRV-ZF3 | **Community probability** is shown only when the batch is shown under PRV-ZF2 **and** ≥ 3 distinct members have a current forecast, counting both stakers with a probability and zero-stake forecasters. |
| PRV-ZF4 | No figure counts zero-stake forecasters separately or exposes the number of forecasters (`forecast_count` exists only in Open-market pool views). |
| PRV-ZF5 | Conflict guards for predictions apply unchanged to zero-stake forecasts (state machines P3: "same eligibility as P1"): the resolver and subject only if the policy allows, never the named reviewer of a names-hidden market (PRV-R2), so no later step depends on whether such a person forecast. |
| PRV-ZF6 | A member's pseudonym (PRV-C2) is assigned at their first prediction, first zero-stake forecast or first comment in the market, whichever comes first; the pseudonym space is shared, so it does not reveal which kind of participation the member has. |
| PRV-ZF7 | Eligibility as reviewer or voter excludes every member with a position **or any forecast revision in the market, including a zero-stake forecast** ([reputation](reputation.md), [state machines §6.1](domain-state-machines.md#61-eligibility-evaluated-at-the-time-of-the-action-under-the-market-lock)): they have a scored interest in the outcome. The guard depends only on the caller's own facts (PRV-E2). PRV-R4 and PRV-R5 are worded accordingly. |

**Decision (PRV-ZF2/ZF3, owner).** The brief asked whether zero-stake forecasters count toward "≥ 3 distinct
predictors". Recommendation: **they count only for the community probability, never for pool-derived figures.**

| Option | What members could learn | Assessment |
|---|---|---|
| A. Count stakers and zero-stake forecasters for every aggregate | a market with 1–2 stakers and enough forecasters would show pool shares and the pool total, i.e. the side and (rounded) stake of one or two identifiable stakers; the range "3–4" would mix people who risked YAP with people who did not | **rejected**: reveals more than M0.5 |
| **B. Pool figures: stakers only; community probability: stakers + zero-stake forecasters, and only when B's pool threshold also holds** | nothing beyond M0.5: pool figures keep their threshold; the probability is a 5 %-rounded mean over ≥ 3 forecasters, published only when the market already shows aggregates | **recommended**; the probability simply includes more forecasters |
| C. Independent thresholds (probability shown with ≥ 3 forecasters even when fewer than 3 stakers) | that at least 3 members forecast while fewer than 3 staked — a coarse participation signal the M0.5 rules never emitted | alternative if the owner wants forecasts visible in low-stake markets |
| D. Do not count zero-stake forecasters anywhere | nothing new | simplest; their forecasts never influence the shown probability, which defeats part of D47's purpose |

### 2.11 Names-hidden commitment metadata (D46)

The commitments of names-hidden markets (private leaves committed at close, output roots at settlement) must not leak
counts, order or timing. These rules resolve D46 ([YapChain-first §6.1](../architecture/yapchain-first.md#61-d46-resolved-names-hidden-metadata));
exact encodings, tags and the padding algorithm are in [canonical formats](canonical-formats.md).

| ID | Leak | Rule |
|---|---|---|
| PRV-H1 | exact prediction count (`tree_size`) | the names-hidden prediction set is **padded to the next power of two, minimum 8**, with dummy leaves derived from a per-market secret salt; the committed size reveals only the bucket (8, 16, 32, …) |
| PRV-H2 | revision count | predictions, forecast revisions and zero-stake forecasts are leaves of the same padded set, so revisions are hidden within the bucket |
| PRV-H3 | proof depth | every inclusion proof has depth log₂(padded size), revealing only the bucket |
| PRV-H4 | leaf index | real and dummy leaves are **sorted by leaf hash**; a member's leaf index is pseudo-random and says nothing about arrival order |
| PRV-H5 | sequence numbers | `seq` is null in names-hidden leaves and receipts |
| PRV-H6 | dummy leaves | the per-market salt and dummy-leaf preimages are never given to members or exported; a member's proof shows only sibling hashes |
| PRV-H7 | payout ordering | settlement output lines are sorted by line hash in the output tree; a member's own line omits `first_seq` (the residual tie-break is applied by the operator and recorded only inside the commitment) |
| PRV-H8 | repeated exports | exports are deterministic for a given state; before close a member's export contains only their own receipts (no counts, no roots); after close it contains the padded root and the bucket only |
| PRV-H9 | timing | receipts are private (PRV-T3); aggregates are batched (PRV-A3); there are no per-prediction log entries (PRV-T) |
| PRV-H10 | public transactions | stakes, forecasts and settlements never touch YapChain (Model A); deposits and withdrawals are not tied to markets (PRV-Y7) |

Residuals, stated in the in-product explanation: the bucket of a closed market is visible to all members in the
`MARKET_CLOSED` entry even when aggregates were withheld, so a bucket of 16 or more tells members that the market had
more than 8 leaves (predictions, revisions and zero-stake forecasts together); in a small community `k − 1` colluding
participants learn the `k`-th's position (not preventable). Names hidden is not cryptographic anonymity (PRV-G1).

## 3. Eligibility and conflict checks without disclosure

Eligibility depends on positions ([state machines §6.1](domain-state-machines.md#61-eligibility-evaluated-at-the-time-of-the-action-under-the-market-lock)).
In names-hidden markets the system performs the checks without showing anyone who predicted.

| ID | Rule |
|---|---|
| PRV-R1 | The resolver cannot predict unless the policy allows it (default off); creation-time rules make this visible, so the resolver's eligibility never needs a hidden fact. |
| PRV-R2 | **A named reviewer of a names-hidden market MUST NOT predict in it** (prediction refused with `NOT_ELIGIBLE` for the reviewer, which only concerns their own role). Otherwise the step "named reviewer is not eligible → next step" at dispute time would publicly reveal that the reviewer has a position. In Open markets the existing rule applies. |
| PRV-R3 | **Admin claim** (decider step 2): each eligible admin is notified privately; an ineligible admin who tries to claim is told it is because of their own position (PRV-E2). The fact that an admin claimed is public; which admins were eligible is not. |
| PRV-R4 | **Member vote** (step 3): votes in names-hidden markets are published as **tallies only** (YES / NO / INVALID counts); the voters are not listed in the `DISPUTE_DECIDED` entry or anywhere else visible to members, because voters are by definition members without a position or forecast (PRV-ZF7). Each voter receives a receipt for their vote; the log commits to the votes by a root. The number of eligible voters is not shown. |
| PRV-R5 | Residual (documented): whether a vote takes place (≥ 2 eligible members) or the market is voided `NO_ELIGIBLE_REVIEWER` reveals coarsely whether almost every member has a position or a forecast; the reviewer who decides is known to have neither (PRV-ZF7). |
| PRV-R6 | Admin cancel, fallback proposal and dispute rights depend only on the caller's own position (PRV-E2). |

## 4. Moderation and identity reveal

| ID | Rule |
|---|---|
| PRV-M1 | Admins and moderators see reported content with pseudonyms; they cannot reveal identities. |
| PRV-M2 | Only the **operator** can reveal who is behind a pseudonym or a hidden prediction, only under the written abuse policy **(owner)**, only with a case id, audit-logged as `IDENTITY_REVEALED`, and the revealed member is told (unless a legal obligation forbids it **(legal)**), as specified in SEC-ST7. |
| PRV-M3 | A reveal informs the operator's moderation decision; it is not published. Resulting actions (hide comment, remove member, suspend) are normal moderation actions. Residual: a member removal close in time to a pseudonymous comment's removal can let members infer the link; the operator SHOULD delay unrelated-looking actions where safety allows. |
| PRV-M4 | The written abuse policy is a prerequisite for the alpha; until it exists, no reveal is permitted. |

## 4a. YapChain: public chain linkage and YAP records

YapChain shows every transaction — sender, recipient, amount, memo and block time — to anyone, permanently, with no
way to hide or erase it ([YapChain-first §1](../architecture/yapchain-first.md#1-yapchain-capabilities-inspected-read-only)).
YapBet's reserve addresses are published (reserve reports, deposit instructions). These rules limit what YapBet adds
to that public record and what it reveals off-chain.

### 4a.1 What the chain reveals

| ID | Rule |
|---|---|
| PRV-Y1 | **Deposits and withdrawals are public.** A deposit shows that a sender address paid the YapBet reserve, how much and when; a withdrawal shows that the reserve paid an address, how much and when. Anyone who can link an address to a person (for example, someone who received YAP from it, or the member who shared it) learns that this person uses YapBet and their deposit and withdrawal amounts and times. YapBet cannot prevent this; wallet screens state it before the first deposit and the first withdrawal address is added. |
| PRV-Y2 | **Deposit codes are random.** A deposit code is 10 random bytes from a CSPRNG, base32-encoded; it is never derived from the user id, email, display name, `cmid`, a community or a counter, and is unique across users. It is shown only to its owner (`getDepositInstructions`) and to staff handling a suspense case. |
| PRV-Y3 | **A code links deposits.** The code is in the public memo, so every deposit with the same code is linkable on chain to one YapBet account, even from different sender addresses. The member may rotate the code at any time (`rotateDepositCode`); the Add YAP screen explains that rotating before depositing from a different wallet keeps those deposits from being linked by the code (they may still be linked by amounts, timing or addresses). Revoked codes keep attributing for 30 days (DEP-5) and are never reissued to anyone. |
| PRV-Y4 | **YapBet's own transactions carry no personal memo.** Withdrawals and suspense returns carry an empty memo (or a fixed constant that is the same for every transaction); never a user id, code, display name, community or market reference. Log anchors carry only the anchor tag and a root over all community heads, never community ids, names or counts in clear ([canonical formats](canonical-formats.md)). |
| PRV-Y5 | **Grants are not on chain per user.** The grant budget is funded by operator transfers into the reserve; each welcome grant is an internal posting. No on-chain transaction corresponds to one member's grant. |
| PRV-Y6 | **Address queries stay on YapBet's own node.** Checks of a member's withdrawal address (existence for the fee preview, deposits from it) are made only against YapBet's own full node (REQ-N11), never a third-party node or explorer, so no third party learns which addresses YapBet's members use. The frontend never contacts an explorer by itself; an explorer link (`explorer_url`, when one exists) opens only on the member's click, through the leaving-YapBet interstitial (SEC-X3). |

### 4a.2 Names-hidden markets and the chain

| ID | Rule |
|---|---|
| PRV-Y7 | **Stakes are internal.** Under Model A no prediction, forecast, stake lock, settlement or payout of any market is a YapChain transaction, so names-hidden rules are unaffected by the chain itself. Deposits fund the member's single balance, never a market: no API, screen, URL sent to the server, notification or email ties a deposit or withdrawal to a market or community, and the UI never suggests depositing "for" a market (an `INSUFFICIENT_BALANCE` error links to the generic Add YAP screen). |
| PRV-Y8 | **Timing correlation is a residual.** A member who deposits just before a names-hidden market closes and withdraws right after it settles lets anyone who knows their address correlate the public transaction times with the market's public close and settlement times and the size of the change. Wallet screens carry guidance: "YapChain transactions are public. If you want your part in names-hidden markets to stay private, keep a balance in YapBet rather than depositing and withdrawing around a particular market." |
| PRV-Y9 | **Deposit and withdrawal notifications** are sent individually, at the time of the wallet event, and never mention a market or community. |
| PRV-Y10 | **Auto-sweep (deferred, P2)** would publish payout timing per settlement; before it is built it must exclude names-hidden markets or batch sweeps on a fixed schedule independent of settlements. |

### 4a.3 Off-chain wallet data

| ID | Rule |
|---|---|
| PRV-Y11 | **Addresses are personal data.** Withdrawal addresses, deposit sender addresses and the link between them and an account are personal data held by YapBet (§5 rows 31–34). They are shown only to the member (`listWithdrawalAddresses`, own YAP history) and to staff for withdrawal review and suspense handling (audited); never to other members, community admins, in community logs, receipts or exports of other members. |
| PRV-Y12 | **Suspense deposits from non-users.** A deposit with no valid code may come from a person who is not a YapBet user; its sender address and amount are personal data of that person, kept only for attribution or return (§5 row 33). |
| PRV-Y13 | **Reserve reports reveal totals, not members.** A reserve report (`getLatestReserveReport`, `listReserveReports`, and when public `getLatestPublicReserveReport`, `listPublicReserveReports`) contains reserve balances, two merged liability totals and operator-owned amounts (PRV-Y13a). Per-member balances appear only in the member's own balance statement with its salt and inclusion proof (`getMyBalanceStatement`), delivered only to that member and never public. The commitment to per-member balances MUST be hiding: each leaf is salted with a per-report, per-member secret so that neither the report nor a member's own proof lets anyone confirm a guessed (member, balance) pair of another member; the leaf count is padded like PRV-H1 so the report does not reveal the exact number of funded accounts ([canonical formats §5.13](canonical-formats.md#513-reserve-reports-and-balance-statements)). |
| PRV-Y13a | **Aggregate disclosure, small cohorts and differencing (decision).** *Risk*: with few funded accounts, totals approximate individual balances (with one funded account the member total **is** that balance), and comparing successive daily reports with the public chain isolates internal movements — a category split into available, market escrow, challenge escrow and pending withdrawals would expose, for example, the exact pool of the only open names-hidden market (defeating PRV-A4 rounding) or the stake of one challenge. *Decision*: (1) **merged totals** — the signed record carries only `members` (everything owed to members and former members) and `suspense`; stakes, settlements, refunds and releases never move YAP between them, so day-to-day differences show only flows already public on YapChain (deposits, withdrawals, suspense returns) plus grants and operator corrections; no rounding is needed and the reserve identity stays exactly checkable. (2) **Cohort minimums** — a report is served to members only if it has at least **5** real balance lines and publicly only if it has at least **10** (configuration, owner; API PW-8); below the member minimum no balance statement is issued, because a member's own line and the total would reveal the sum of the few others. (3) **Public set** — without login: signed address publication (chain id, genesis hash), reserve status (reconciliation outcome and observation time, last pass, report and anchor references as hashes) and the signed reports that met the public minimum; never balance lines, salts, proofs, member counts, `getChainStatus` or anchor records (whose `leaf_count` is the community count). *Residuals* (§9): the number of welcome grants per period is visible as `grant_budget` decreasing; crossing the cohort minimums is visible as reports appearing or pausing; anyone who links a deposit or withdrawal address to a person learns that person's flows from the chain itself (PRV-Y1). |
| PRV-Y14 | **Not a solvency proof.** Reports, the public reserve status and balance statements are **operator-signed consistency statements, not independent proofs of solvency**; copy (members' and public pages, API `notice`) never calls them proof of solvency or of reserves ([YapChain-first §5.4](../architecture/yapchain-first.md#54-reserve-identity-and-solvency)). |
| PRV-Y15 | **Chain data cannot be erased.** YapBet can delete its own records (the link between an account and its addresses, codes and transaction ids, subject to financial-record retention, §5); it cannot delete or alter anything on YapChain. Transactions of a deleted account remain public forever; anchors hold only roots. The privacy notice and the wallet screens say so before the first deposit or withdrawal address. |
| PRV-Y16 | YapBet's own reserve and anchor addresses are published in a signed `yapbet.addresses/1` record (`getPublishedAddresses`, `/.well-known/yapbet/addresses.json`) so that members and verifiers can pin them; the record names only YapBet's addresses and the network, never a member address or deposit code. Members' addresses are never published by YapBet (they are public on chain only through the member's own transactions). |

## 5. Data inventory and retention

Retention periods are the recommended **D9 defaults (owner)**; every period also needs **legal review** (L8). "Legal
basis" is a placeholder to be filled by counsel (L4). Deletion is performed by the daily `retention` job unless
stated otherwise; backups keep deleted data until they expire (PRV-D6).

| # | Category | Content | Purpose | Legal basis | Retention | Deletion method |
|---|---|---|---|---|---|---|
| 1 | Account email | normalised address | login, security and service emails | [legal: contract?] | while the account exists | erased at account deletion (§7); not kept as hash |
| 2 | Display name, language | as entered | identification within communities, UI | [legal] | while the account exists | replaced by "Deleted member" at deletion |
| 3 | Age confirmation, terms acceptance | timestamp, threshold, document versions | adult-only rule, terms | [legal: legal obligation?] | while the account exists + 12 months | deleted with the tombstone fields after 12 months **(legal)** |
| 4 | Login requests | token hash, code HMAC, email hash, expiry | one-time login | [legal] | 24 h after expiry | row delete |
| 5 | Sessions | token hash, CSRF hash, UA summary, `ip_hash`, times | staying logged in, session list | [legal] | until expiry or revocation + 30 days | row delete |
| 6 | Passkeys | credential id, public key, counters, label | optional login | [legal: consent?] | until removed by the user or account deletion | row delete |
| 7 | IP addresses in proxy and application logs | raw IP, path, status, time, request id | security, abuse, debugging | [legal: legitimate interest?] | **≤ 14 days** raw | log rotation deletes; never copied into the database |
| 8 | `ip_hash` in sessions, counters, audit | HMAC under the monthly `k_ip` | abuse correlation | [legal] | key destroyed after 2 months (SEC-AL3); rows per their own category | hashes become unlinkable when the key is destroyed |
| 9 | Memberships and roles | community, role, status, join/leave times | access control, history | [legal] | life of the community record | deleted with the community (§8); member's own row anonymised at account deletion |
| 10 | Invitations | code hash, creator, limits, uses | joining | [legal] | 90 days after expiry/revocation; **except** (owner, M1.5): a user's first `invitation_use` row and its `invitation` row are kept until that user's welcome grant is `CREDITED` or finally refused (D57 attribution, SEC-GR1 uniqueness); afterwards the attribution lives in `welcome_grant` (`invitation_id`, `inviter_user_id`) only, which holds no further personal data | row delete (retention job; the exception is enforced in the job and tested, T-PRV-24) |
| 11 | Markets and rules, clarifications, challenges | text created by members | the product | [legal] | life of the community record | deleted with the community; author shown as "Deleted member" after account deletion |
| 12 | Predictions, stakes, forecasts (including zero-stake forecasts) | side, amount, probability, time | settlement, scoring, receipts | [legal] | life of the community record | deleted with the community; after account deletion kept, linked to the tombstone (ledger integrity) |
| 13 | Ledger postings, balances (YAP, one balance per user) | amounts in yip, reasons, item references | accounting, reserve identity (REQ-W6) | [legal: legal obligation? financial-record retention] | **open (legal)**; at least as long as any reserve report or reconciliation depends on them; not shortened by community deletion | at the end of financial retention; community deletion does **not** remove it — markets, predictions and challenges referenced by postings are tombstoned (personal content removed), never deleted ([database design](database-design.md))em texts but keeps postings with opaque item ids |
| 14 | Comments | text, author, times | discussion | [legal] | life of the community record; deleted comments: text erased at once, row kept as "deleted" | text erase; community deletion |
| 15 | Resolutions, disputes, votes, evidence notes and links | text, outcome, decisions | resolution record | [legal] | life of the community record | community deletion |
| 16 | Evidence image files | re-encoded image | resolution evidence | [legal] | **180 days after the item settles**; moderated (hidden) files 30 days after the decision; kept while a moderation case is open | file unlink + deletion journal; hash and row kept |
| 17 | Reports and moderation cases | reporter, target, category, text, decision | moderation | [legal: legitimate interest?] | **12 months** after the case closes | row delete (moderation-action log entries remain, they contain no reporter) |
| 18 | Review requests (held submissions) | submitted text, matched categories, screening version, author-facing decision reason (category, moderator's message to the author, failure class; the staff note is in the audit log only) (M1.6, D67, owner decision 5) | screening | [legal] | 30 days after decision or expiry | row delete |
| 19 | Audit log | actor ids, actions, targets, `ip_hash`, request ids | security, accountability | [legal: legitimate interest?] | **12 months** (auth events), **24 months** (staff, reveals, moderation, corrections, role/policy) | prefix pruning with checkpoint (SEC-AL5) |
| 20 | Community logs | entries with `cmid`s, hashes, commitments, signed heads | verifiability (D23) | [legal] | life of the community record | deleted with the community; signed heads already given to members remain with them |
| 21 | Receipts | signed receipts | member verification | [legal] | life of the community record (members keep their own copies) | community deletion |
| 22 | Notifications, outbox, email bodies | recipient, template, parameters | delivery | [legal] | in-app notifications 90 days; outbox rows and rendered emails 30 days after sending | row delete |
| 23 | Exports | generated bundles | access and portability (REQ-V2) | [legal: legal obligation?] | **7 days** after generation | file unlink |
| 24 | Idempotency records, rate counters | keys, fingerprints, responses | correctness, abuse | [legal] | 24 h (idempotency); 48 h (counters) | row delete |
| 25 | Challenge blocks and "accept challenges" setting | blocker, blocked | harassment prevention | [legal] | until lifted or account deletion of either | row delete |
| 26 | CSP reports | violated directive, blocked URI (no IP) | security | [legal] | 14 days | row delete |
| 27 | Deleted-account tombstones | `user_id`, status `DELETED`, deletion time; no email, no name | ledger and log integrity | [legal] | while any community record references the account | removed when no references remain |
| 28 | Deletion journal | ids and times of erasures | re-applying erasures after a restore (SEC-B4) | [legal] | 60 days (longer than backup retention) | row delete |
| 29 | Backups | encrypted copies of all of the above | recovery | [legal] | **35 days** | expiry at the storage provider |
| 30 | Inactive accounts | — | minimisation | [legal] | accounts with no login for **24 months** and **no YAP** (nothing available, locked or pending) are warned by email and deleted 30 days later **(owner)**; an account that still holds YAP is **not** deleted automatically and is handled as dormant (§7a, PRV-DB1, **legal** L17) | §7 workflow (execution step only, no closing phase needed) |
| 31 | Withdrawal addresses | address, label, status, registration, verification and revocation times | withdrawals (REQ-W3), takeover protection | [legal] | while the account exists; revoked addresses 90 days after revocation unless referenced by a withdrawal | row delete, or address erased from the row at account deletion; withdrawal records keep only `yap_tx_id` (the address stays derivable from the public transaction, PRV-Y15) |
| 32 | Deposit codes | current and revoked codes (or their HMAC), owner, created/revoked times | deposit attribution (REQ-W2) | [legal] | current: while the account exists; revoked: 30 days attribution window + 90 days | revoked at deletion request; row delete after the window |
| 33 | Deposits (incl. suspense) | `yap_tx_id`, `cometbft_tx_hash`, height, sender address, amount, memo, result code, status, attribution | crediting, reconciliation, suspense handling | [legal: financial records] | **open (legal)**, as row 13; suspense rows of non-users until attributed or returned + the same retention | at the end of financial retention; sender address and memo may be erased earlier at account deletion while `tx_id` and amount stay (the chain keeps them anyway) |
| 34 | Withdrawals | address reference, amounts, fee, status history (incl. cancel requests), `yap_tx_id`, `cometbft_tx_hash`, review decisions | payouts, reconciliation, review | [legal: financial records] | **open (legal)**, as row 13 | as row 33 |
| 35 | Welcome grants | user, inviter, community of the invitation, amount, status, refusal reason | grant once per user, abuse caps (D35) | [legal] | as row 13 (it is a posting); inviter link while caps are evaluated + 12 months | inviter link erased after 12 months |
| 36 | Chain-gateway obligations and intents | obligation key, recipient address, amount, nonce, signed bytes, `yap_tx_id`, `cometbft_tx_hash`, status | exactly-once payouts, recovery | [legal: financial records] | **open (legal)**, as row 13 | as row 33 |
| 37 | Reserve reports and balance statements | reports (merged totals, PRV-Y13a); per-member statements with salts and proofs | transparency (REQ-W8) | [legal] | reports: life of the service (to members at ≥ 5 lines, public at ≥ 10, PRV-Y13a); per-member statements and salts: as row 13 | statements of a deleted account erased with the account except where needed for an open dispute about that report |
| 38 | Wallet security events | address added/verified/revoked, withdrawal requested/approved/rejected, step-ups, freezes | security, audit | [legal: legitimate interest?] | as row 19 (staff actions 24 months, user security events 12 months) | as row 19 |
| 39 | Claim records of deleted accounts (`KEEP_CLAIMABLE`) | tombstone `user_id`, kept amount (the member ledger account), HMAC of the claim code, HMAC of the former email address under a dedicated claim key, times | letting a former member claim a kept balance (PRV-DB2) | [legal: L17] | until claimed, or until the owner's decision after the legal answer to L17 and, at the latest, the end of the testnet service (D26′) | row delete after the claim or the decision; the claim key is destroyed when no claim record remains |
| 40 | Market pseudonyms (M1.6, revision 0009 a) | `user_id` ↔ random six-digit label and `pmid` per market | "Participant n" in names-hidden markets (PRV-C1/C2, D70) | [legal] | life of the community record (never reused while the market exists) | deleted with the community; the mapping is never served to members (operator database access only, PRV-G1) |
| 41 | Consent drafts and decisions (M1.6, 0009 g) | draft text and hash per version, the subject's decision and time | subject consent bound to the exact text (D69) | [legal] | 30 days after the market opened (rules v1 then holds the text) or was rejected | row delete (maintenance role) |
| 42 | Provisional grant e-mail identifiers (M1.6, 0009 f) | `k_member`-keyed HMAC of an address an account used before its grant was credited; no address | one grant per address (SEC-GR1, D75) | [legal] | with the account's welcome-grant record (row 35); inert after a final refusal; promoted to the GRANTED list (row 35 retention, kept as a hash after deletion) at a credit | row delete (maintenance role) |
| 43 | Names-hidden commitment secrets (M1.6, 0009 b) | pad salt and totals salt per market tree | padded commitments and member proofs (D46, PRV-H6) | [legal] | life of the community record | deleted with the community; never exported, logged or served |
| 44 | Outcome-influence declarations (M1.6, 0009 i; D76) | per market and member: `YES`/`NO`/`UNSURE`, role (creator or participant), time; corrections as new rows (restricted history) | transparency signal (SEC-MA2/MA3); a dispute ground when influence was not declared | [legal] | life of the community record | deleted with the community; the member sees their own; Open markets show the current value next to an already visible identity; names-hidden markets show only the creator's (never a participant's value, count or distribution); staff read the history only with an audit event (`STAFF_INFLUENCE_DECLARATIONS_READ`) |

| ID | Rule |
|---|---|
| PRV-D1 | The inventory above is complete for the MVP; adding a personal-data field requires adding a row (reviewed in code review). |
| PRV-D2 | "Life of the community record" ends when a closed community's read-only retention ends (§8). |
| PRV-D3 | The `retention` job is idempotent, logs counts (not content), and alerts on failure. |
| PRV-D4 | Application logs contain no email addresses, display names, user text, tokens or codes; they contain request ids, user ids and route templates. |
| PRV-D5 | The email provider receives only recipient address, subject and body of the emails sent; email bodies never contain community content beyond the market title of the user's own notifications **(owner)**, and never other members' hidden facts. |
| PRV-D6 | Deleted personal data remains in encrypted backups until they expire (35 days); after a restore, erasures are re-applied from the deletion journal before reopening (SEC-B4). The privacy notice states this. |
| PRV-D7 | **Nothing on YapChain can be deleted** (PRV-Y15): deposits, withdrawals, returns and anchors are permanent public records. Erasure in YapBet removes YapBet's linkage of a person to those transactions to the extent financial-record retention allows; it never claims to remove the transactions themselves. Anchors contain only roots and reveal no personal data. |
| PRV-D8 | Financial records (rows 13, 33–36) are kept for a period that is a **legal question** (accounting, AML/KYC and custody rules for crypto-assets, L-items of [auth §13](auth-and-security.md)); until counsel decides, they are kept and not pruned. |

## 6. Export

| ID | Rule |
|---|---|
| PRV-X3 | A user requests an export after step-up (SEC-UP3); the worker builds it asynchronously; the user is notified in-app and by email (no link in the email); download requires a session. Available for **7 days** (§5 row 23). |
| PRV-X4 | **Contents** (REQ-V2): profile (email, display name, language, age confirmation, terms versions); sessions and passkeys (metadata, no secrets); memberships and roles; own markets, challenges, predictions, forecasts and revisions, comments, reports made, evidence added (including the re-encoded image files still retained); receipts with inclusion proofs; own settlement lines; YAP history (every posting with reason, amount in yip and, where on chain, the transaction id), deposits (tx id, sender address, amount, status), withdrawals (address, amounts, fee, status history, tx id), withdrawal addresses (current and revoked), current and revoked deposit codes, the welcome grant (amount, status), balance statements with inclusion proofs; own `cmid`s (all key epochs) and pseudonym numbers; own security audit events, including wallet security events. Per community: the community log as visible to the member, with signed heads. |
| PRV-X4a | **Personal account-receipt file** (canonical formats §9 points here): the export contains `wallet/account-receipts.json`, a JSON array, oldest first, of the member's signed account receipts — every `yapbet.deposit-receipt/1`, `yapbet.grant-receipt/1` and `yapbet.withdrawal-receipt/1` (one per stage) envelope (`record`, `key_id`, `signature`) exactly as delivered by `listMyAccountReceipts` — and `wallet/balance-statements.json`, an array of the member's `yapbet.balance-statement/1` containers (each with its signed line and inclusion proof) for every reserve report the member was included in during the retention period, plus the signed key set and the `yapbet.addresses/1` publications needed to verify them. The file contains only the member's own data: no other member's line, salt or receipt; deposit codes appear only in the separate profile section of PRV-X4, never inside receipts. After account deletion the receipts are not re-issued; the tombstone keeps only what PRV-DL11 retains. |
| PRV-X5 | **Never included**: other members' hidden facts, reporter identities on reports against the user, HMAC keys or derived keys, token or code hashes, other members' email addresses, other members' balances or statement salts, the inviter link of the user's grant beyond the inviter's display name, staff review notes. |
| PRV-X6 | **Format**: a ZIP containing a machine-readable JSON part and the verifiable bundle defined in [canonical formats](canonical-formats.md) (receipts, log entries, heads, proofs, public keys), plus a short human-readable summary (HTML without scripts, in the user's language). |

## 7. Account deletion

Account deletion has two phases: **closing**, in which economic participation stops, open obligations finish and the
member takes their YAP out, and the **grace period**, after which personal data is erased. Forfeiting YAP is never the
ordinary path ([API-D20](decisions.md#api-d20--account-deletion-with-a-yap-balance)).

| ID | Rule |
|---|---|
| PRV-DL1 | **Request.** A user requests deletion after step-up (`requestAccountDeletion`); it is never refused because YAP is held. If the account holds no YAP (nothing available, locked or in a withdrawal in progress), the deletion enters the **grace period** at once: status `DELETION_PENDING`, all sessions revoked, a confirmation email states the effective date. Otherwise it enters **closing** (PRV-DL2). **Grace period 7 days** (REQ-V3): the user can log in during it only to read the status, cancel or log out. |
| PRV-DL2 | **Closing** (`CLOSING`). (1) *New participation stops*: no new predictions, forecasts or revisions, challenges, challenge acceptances, markets, communities, comments, invitations, joins, dispute claims or votes, no welcome-grant claim, no deposit instructions or code rotation (API §2 lists the operations); the member's pending `OPEN` challenge offers are withdrawn (as proposer) or declined (as opponent) at request time and `accepts_challenges` is switched off. (2) *Existing obligations finish*: accepted predictions and accepted challenges stay and settle normally; withdrawals in progress complete (or the member cancels them); the member may still perform duties in items they are already part of (resolver proposals with evidence, outcome steps of their own challenges, disputes on their own positions, decisions they are already assigned). (3) *The member takes their YAP out*: sessions stay valid; wallet withdrawals and address management work as usual; the final withdrawal of the whole available balance is **fee-free** (SEC-W14). Deposits that still arrive with the member's code are credited and are withdrawable. (4) The account is shown normally to others (to avoid signalling). (5) The grace period starts automatically once nothing is locked, no withdrawal is in progress and the available balance is zero — or, if the member chose `KEEP_CLAIMABLE` or `FORFEIT` (PRV-DL10), once only that remainder is left; at that moment the deposit code is revoked (DEP-5 keeps attributing it for 30 days) and all sessions are revoked. A credit during the grace period (a deposit with the revoked code, a late refund) returns the account to closing when the member chose `WITHDRAW`. The member can cancel in either phase (`cancelAccountDeletion`). |
| PRV-DL3 | **Owner**: if the user owns communities, ownership passes at execution to the longest-serving active admin; a community without admins is closed (§8). The user is told this before confirming. |
| PRV-DL4 | **At execution** (worker, one transaction per account, after the grace period): email, display name, language, passkeys, sessions, blocks, notifications, review requests and invitations created are erased; status `DELETED`; the account row becomes a tombstone (§5 row 27); memberships become `LEFT`; a deletion-journal entry is written. Financial records stay for their retention period (rows 13, 33–36; PRV-D8, legal L8), linked only to the tombstone. |
| PRV-DL5 | **Positions**: because the grace period starts only when nothing is locked, no position is open at execution. Roles the user held in unsettled items without a position (resolver, reviewer, arbiter) follow the unavailability rules of the [state machines](domain-state-machines.md) (fallback proposer, next decider, silence confirms, event void). |
| PRV-DL6 | **Content**: markets, challenges, comments, resolutions, evidence and votes remain as community records attributed to **"Deleted member"**; in names-hidden markets their pseudonym remains. Comment texts are kept by default; the user may choose at request time to erase their comment texts as well (rows remain as "comment deleted") **(owner, legal)**. Evidence files follow their normal retention (§5 row 16). |
| PRV-DL7 | **Community logs** are immutable and keep only `cmid`s, hashes and commitments of the user's records; commitments to personal content are salted ([canonical formats](canonical-formats.md)), so the erased content cannot be recovered from the log. After deletion nobody but the operator can link the `cmid` to a person, and the operator only while the tombstone `user_id` exists (residual, stated in the privacy notice) **(legal)**. |
| PRV-DL8 | Audit events about the account are kept for their retention period (§5 row 19) with the tombstone id. |
| PRV-DL9 | A deleted email address can sign up again as a new account with no link to the old one, except that a former member who chose `KEEP_CLAIMABLE` may ask for the kept balance with the same address or the claim code (PRV-DB2). |
| PRV-DL10 | **YAP left at the end of closing** (`remainder_handling`, chosen at request or with `updateAccountDeletion` until the grace period starts). **No silent confiscation.** Options, as documented for the owner: (a) **`WITHDRAW` — recommended and default**: the member withdraws everything; the final withdrawal is fee-free (YapBet pays the network fee and, once per closing, the account-creation fee), so even a balance below the normal fee (net < 1 yip after fees) can be taken out in full and no "dust" remains; (b) withdraw the dust together with a later deposit — **not recommended** (makes a leaving member deposit; deposit instructions are off while closing); (c) **`KEEP_CLAIMABLE`** — the remainder stays recorded unchanged as a claimable balance of the deleted account (PRV-DB2), for members without a wallet; (d) **`FORFEIT`** — explicit opt-in, offered only after (a) and (c) were shown with the amount; it buys complete erasure without a retained claim identifier; the YAP moves to `operator_equity:unclaimed`, is held and not spent while L17 is open, and counts as a member liability in reserve reports (PRV-Y13a); (e) sweep to operator equity by default — **rejected**. Whether a member may release custodial testnet YAP at all is legal question **L17**; until it is answered, `FORFEIT` may be disabled by configuration without changing the API. |
| PRV-DL11 | **Wallet data at execution**: withdrawal addresses, deposit codes and sender addresses are erased or detached from the tombstone where financial retention allows (rows 31–34); `yap_tx_id`s and amounts stay in the ledger; nothing on YapChain changes (PRV-D7). **After execution** a deposit with the deleted account's revoked code is not credited to the tombstone; it goes to suspense and is returned to its sender on request (SEC-W12). |

## 7a. Dormant and unclaimed balances

Separate from deletion. Account deletion never creates an unclaimed balance unless the member explicitly chose
`KEEP_CLAIMABLE` or `FORFEIT` (PRV-DL10).

| ID | Rule |
|---|---|
| PRV-DB1 | **Dormant accounts.** An account with YAP (available, locked or pending) and no login for 24 months is **not** deleted (§5 row 30). It is warned by email at 24 months and yearly afterwards; its balance stays a member liability in the ledger and in reserve reports (`members`), unchanged; it remains fully usable on the next login. |
| PRV-DB2 | **Kept balances of deleted accounts** (`KEEP_CLAIMABLE`). The amount stays in the tombstone's member ledger account, unchanged; YapBet keeps a claim record (§5 row 39): the HMAC of the one-time claim code shown to the member and the HMAC of the former email address under a dedicated claim key. A claim (code, or proof of control of the same email address by a login) is handled by staff as a support case and paid to a new account or by a withdrawal obligation, audited. Lost code and lost email → the balance stays recorded until the owner decides after the legal answer (L17). |
| PRV-DB3 | **Nothing is swept to operator equity without a legal answer.** Dormant balances, kept balances and released (`FORFEIT`) YAP are never used, spent or reclassified as operator income while legal question L17 is open; released YAP is held in `operator_equity:unclaimed` and reported as a member liability (PRV-Y13a). Any later policy (escheat, reporting, return, expiry) is an owner decision after counsel's answer and is announced before it applies. |
| PRV-DB4 | **Inaccessible accounts** (lost email, SEC-R4) are dormant accounts: the balance stays under the old account; nothing is moved to another account or swept. |
| PRV-DB5 | **Shutdown** (D26′): at the end of the testnet service, final withdrawals are fee-free for everyone, and dormant, kept and released balances remain claimable as long as the testnet exists. |

## 8. Community closure

| ID | Rule |
|---|---|
| PRV-CC1 | Closure (owner with step-up, or operator as moderation) follows REQ-C8: new items stop, open items are event voids (`COMMUNITY_CLOSED`), invitations are revoked, the community becomes read-only for its members. |
| PRV-CC2 | **Read-only retention 12 months (D9)**: members can read and export during this time; members are reminded by email 30 days before deletion. |
| PRV-CC3 | **Deletion** after the retention period: all community records (§5 rows 9–21 for that community) and evidence files are deleted, except rows referenced by ledger postings, which are tombstoned (personal content removed) and kept for the financial retention period (row 13); a deletion-journal entry is written; the operator keeps only the audit events and a closure record (community id, closure and deletion times, final signed log head hash) so members holding old heads can still prove what they hold. |
| PRV-CC4 | An owner may request early deletion of a closed community; it requires a 30-day notice to members to allow exports **(owner)**. |

## 9. Residual inference (not prevented)

Documented for the privacy notice and the in-product explanation of names-hidden markets:

| Residual | Why it remains |
|---|---|
| Small-group inference, collusion, differencing over batches and markets | [privacy model §3.1](../architecture/privacy-model.md#31-inference-risks-in-hidden-identity-mode); thresholds, rounding and batching reduce resolution, not exposure |
| A participant knows the exact winning-pool ratio from their own payout | own settlement line (PRV-A8) |
| The difference between live and finalised season boards reveals each member's aggregate names-hidden result for the season | REP-H5 ([reputation §5](reputation.md#5-names-hidden-markets-on-the-boards)) |
| Vote vs void reveals coarsely how many members have no position; the deciding reviewer has no position | PRV-R5 |
| If `resolver_may_predict` is on, the resolver's position is disclosed | REQ-P5 |
| Timing of moderation actions may link a pseudonym to a person | PRV-M3 |
| The operator sees everything; a server breach exposes everything, including the link between accounts and YapChain addresses | [threat model](../architecture/threat-model.md) T5, T16 |
| Anyone who knows a member's address sees their deposits to and withdrawals from YapBet, with amounts and times, forever | public chain (PRV-Y1, PRV-Y15) |
| One deposit code links all deposits made with it, across wallets | public memo (PRV-Y3); rotation reduces it |
| Deposit/withdrawal timing around a names-hidden market can correlate with its close and settlement | PRV-Y8 (guidance only) |
| The padded-set bucket of a closed names-hidden market is visible even when aggregates were withheld | PRV-H1 residual (§2.11) |
| Reserve report totals change day by day: the number of welcome grants per period, operator corrections and releases are visible as shifts between `members` and operator-owned amounts; deposits and withdrawals are public on chain anyway; crossing a cohort minimum is visible as reports appearing or pausing | PRV-Y13a (merged totals and cohort minimums limit it to these) |
| **Names-hidden batches (M1.6, stream C; recorded at the integration, not solved):** differencing two successive shown batches reveals the rounded net change of the YES share and pool total in that 30-minute window — when exactly one member predicted in the window, members who know who was active then learn that member's side and a rounded stake | batching and rounding lower the resolution, they do not remove the signal (PRV-A3/A4) |
| Crossing the 3-predictor threshold (withheld → shown) tells every member that the third distinct staker arrived in that window; the range boundaries 3–4 / 5–9 / 10+ do the same at 5 and 10 | thresholds are published state (PRV-A2, PRV-A5) |
| In a small community k − 1 colluding members learn the k-th member's side and rounded stake from the shown figures; resolver/subject disclosure names one position by policy | PRV-API3, privacy model §3.1 |
| A single large stake can move the rounded share or pool total by itself | rounding hides small changes only (PRV-A4) |
| Server-side timing outside the application (database latency under load, network timing) is not normalised; the T-PRV-06 report measures `getMarket` latency with and without a hidden position but asserts nothing | PE-6 |
| A creator's own participation in a names-hidden market cannot change the shown creator declaration (refused, CR-C2), but a creator who corrects the declaration through `setMyInfluenceDeclaration` right after predicting may let members correlate the two in time | D76; corrections are the creator's own public act |

## 10. Decisions needing approval or review

| Item | Recommended default | Needs |
|---|---|---|
| Retention periods in §5 (raw IPs 14 d, evidence files 180 d after settlement, exports 7 d, backups 35 d, reports 12 months, audit 12/24 months, closed community 12 months, inactive accounts 24 months) | as listed | owner (D9) + legal (L8) |
| Comment texts on account deletion | kept as "Deleted member", erasure optional | owner (D9) + legal |
| Pseudonym assignment random in a six-digit space (PRV-C2, D70) and neutral for non-predicting commenters | as stated (D70 approved) | owner |
| Named reviewer cannot predict in names-hidden markets (PRV-R2) | as stated | owner (adds a guard to state machines P1) |
| Votes in names-hidden markets published as tallies only (PRV-R4) | as stated | owner (changes state machines §6.2 step 3 for these markets) |
| Written abuse policy for identity reveal | to be written before the alpha | owner + legal (L9) |
| Legal bases for every row of §5 | placeholders | legal (L4) |
| Zero-stake forecasters count for the community probability only, never for pool figures (PRV-ZF2/ZF3) | option B of §2.10 | owner (D47) |
| Pool total rounding in YAP: 5 YAP below 100 YAP, 10 YAP from 100 YAP (PRV-A4) | as stated | owner |
| D46 padding to a power of two, minimum 8; sorted leaves; `seq` null (PRV-H1–H8) | as stated | owner (D46) |
| Withdrawal/suspense memos empty or constant (PRV-Y4); deposit-code rotation guidance (PRV-Y3) | as stated | owner |
| Salted, padded per-member commitment in reserve reports (PRV-Y13) | required | owner; canonical-formats author |
| Retention of financial records (ledger, deposits, withdrawals, intents) | kept, not pruned, until counsel decides (PRV-D8) | legal |
| Account deletion by closing: participation stops, items settle, fee-free final withdrawal; remainder `WITHDRAW` (default), `KEEP_CLAIMABLE` or opt-in `FORFEIT` held until L17 (PRV-DL1, PRV-DL2, PRV-DL10) | as stated | owner + legal (L17) |
| Dormant, kept and released balances are never swept to operator equity without a legal answer (§7a) | as stated | owner + legal (L17) |
| Reserve report disclosure: merged liability totals; cohort minimums 5 (members) and 10 (public); public status and reports without login (PRV-Y13a) | as stated | owner; counsel for public statements (L13, L15, L16) |
| Public on-chain data linked to a person (addresses, amounts) as personal data; privacy-notice wording on permanence | to be written | legal |

## 11. Acceptance tests (privacy)

`T-PRV-01` … `T-PRV-08` are defined in the [test strategy](test-strategy.md) (leak tests against every endpoint,
feed/notification/log absence, aggregates, boards and profiles, balances, timing, error-path equivalence, admin view
and the reveal path). The following additional tests cover rules not listed there:

| Test | Checks |
|---|---|
| T-PRV-09 | Aggregates: multipliers computed from rounded shares; batch boundaries at `:00`/`:30` UTC; close batch frozen through and after settlement; no recomputation on membership change (PRV-A3–A7) |
| T-PRV-10 | Named reviewer of a names-hidden market cannot predict; votes in names-hidden markets published as tallies only, voters not listed (PRV-R2, PRV-R4) |
| T-PRV-11 | Pseudonyms random six-digit labels (D70), stable, assigned to non-predicting commenters too, unchanged after a simulated `k_member` rotation (PRV-C1, PRV-C2) |
| T-PRV-12 | Exports contain the member's own hidden data and proofs and nothing of others; community-log export holds commitments only for names-hidden markets; no keys or hashes of secrets (PRV-X1–X6) |
| T-PRV-13 | Account deletion: closing refuses exactly the operations of API §2 with `phase = CLOSING`, withdraws/declines open offers, lets positions settle and withdrawals complete; the grace period starts only when nothing is locked or pending and the balance is zero (or the chosen remainder is left); sessions revoked at grace start; erasure, tombstone, "Deleted member" attribution, owner transfer/closure, deletion journal written (PRV-DL1–DL9) |
| T-PRV-14 | Retention job deletes each category at its period (time-travel test with the DB clock) and is idempotent (§5) |
| T-PRV-15 | No receipt email per prediction; settlement notifications go to the same recipient set in one batch regardless of participation (PRV-T3, PRV-N2) |
| T-PRV-16 | Zero-stake forecasts in names-hidden markets: no feed, log, notification or board change; pool figures and the predictor range ignore zero-stake forecasters; the community probability includes them only when the pool threshold holds; reviewer cannot forecast (PRV-ZF1–ZF7) |
| T-PRV-17 | D46: committed set padded to a power of two ≥ 8; leaves sorted by hash; proofs of equal depth; `seq` null; payout lines sorted, own line without `first_seq`; exports before close contain no counts or roots; repeated exports byte-identical (PRV-H1–H8) |
| T-PRV-18 | Wallet operations return only the caller's data; no other member, admin or community endpoint exposes balances, addresses, codes, deposits, withdrawals or grants (PRV-T5, PRV-Y11) |
| T-PRV-19 | Deposit codes: generated from a CSPRNG, unique, not derivable from identity (statistical and code-review check); rotation works; revoked codes attribute for 30 days and are never reissued (PRV-Y2, PRV-Y3) |
| T-PRV-20 | Transactions signed by the gateway carry no personal memo; anchors carry only tag and root (PRV-Y4); no request to a third-party node or explorer is made by the server or automatically by the frontend (PRV-Y6) |
| T-PRV-21 | Reserve report contains no per-member data and no split of member liabilities; a balance statement is served only to its member and never by a public operation; a guessed (member, balance) pair cannot be checked against another member's leaf; reports with fewer than 5 lines are not served to members and with fewer than 10 not publicly; public reserve responses set and read no cookie and contain no member count (PRV-Y13, PRV-Y13a) |
| T-PRV-22 | Account deletion with YAP: never refused; the final withdrawal of the whole balance is fee-free and leaves no dust; `KEEP_CLAIMABLE` keeps the amount on the tombstone with a claim record and returns the claim code once; `FORFEIT` only with `forfeit_acknowledged` and held in `operator_equity:unclaimed`; nothing moves to operator equity by default; deposits after execution go to suspense; addresses and codes detached; ledger `yap_tx_id`s kept (PRV-DL10, PRV-DL11, PRV-DB1–DB3) |
| T-PRV-23 | No notification, email or API field links a deposit or withdrawal to a market or community (PRV-Y7, PRV-Y9) |
