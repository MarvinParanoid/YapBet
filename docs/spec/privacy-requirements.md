# Privacy Requirements

Status: **DRAFT (M0.5)**. Normative for the MVP. Turns the [privacy model](../architecture/privacy-model.md) into
enforceable rules for every output channel, and defines the data inventory, retention, export, deletion and community
closure. Security controls (sessions, audit log, secrets, evidence files) are in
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
| PRV-G3 | **Minimisation.** YapBet collects: email address, display name, language, age confirmation, terms acceptance, the content members create, and the technical data listed in §5. No real name, phone number, date of birth, location, contacts, device identifiers, analytics or advertising identifiers. |
| PRV-G4 | **Scoped identifiers.** Community logs and exports use the community-scoped `cmid`, names-hidden displays use per-market pseudonyms; the HMAC key `k_member` is never exported ([README identifiers](README.md#identifiers), SEC-K4). These hide linkage from members, not from the operator. |
| PRV-G5 | Open markets and challenges are not private within the community: identities, sides, stakes, probabilities (if given) and times are visible to members (privacy model §2). Challenges are always named (REQ-H6). |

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
| PRV-T5 | Other members' balances are not shown by any endpoint; leaderboards exclude names-hidden contributions until the season is finalised (PRV-L1), so neither a stake lock nor a settlement in a names-hidden market is visible to others. |

### 2.2 Aggregates

| ID | Rule |
|---|---|
| PRV-A1 | `NAMES_HIDDEN` can be chosen only in communities with **≥ 4 active members** at creation (REQ-M2). A later drop below 4 does not change the market; PRV-A2 still applies. |
| PRV-A2 | Aggregates (pool shares, payout multipliers, community probability, total pool, predictor count) are shown only when the published batch contains **≥ 3 distinct predictors**; before that the market shows "too few predictions to show" and nothing else about activity. The probability aggregate additionally needs ≥ 3 distinct members with a current forecast. |
| **PRV-A3** | **Batching**: aggregates are recomputed by the `hidden_aggregates` job at fixed wall-clock boundaries every **30 minutes** (`:00` and `:30` UTC) and **at close**, from predictions and revisions with `t <` the boundary; between batches the published values do not change. The batch time, not the prediction time, is what members see ([state machines §10](domain-state-machines.md#10-background-jobs)). |
| PRV-A4 | **Rounding**: YES pool share rounded to the nearest 5 % (NO = 100 % − YES, so shares sum to 100 %); payout multipliers (D31) computed **from the rounded shares**, never from exact pools; community probability rounded to 5 %; total pool rounded to the nearest 50 points below 1 000 and to the nearest 100 from 1 000. |
| PRV-A5 | **Coarse counts**: predictor counts shown only as ranges **3–4, 5–9, 10+**. |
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
| PRV-C2 | `n` is drawn uniformly at random from unused numbers in 1…99 at the member's first prediction **or** first comment in that market, stored, and never changed (it survives a `k_member` rotation, SEC-K3). It is **not** the order of first prediction, which would reveal counts and timing. |
| PRV-C3 | Dispute claims, evidence added by claimants, and reports in names-hidden markets carry the same pseudonym. |
| PRV-C4 | Admins handling a report see the content and the pseudonym only (privacy model §2.1 rule 7). |

### 2.7 Settlement, results and leaderboards

| ID | Rule |
|---|---|
| PRV-S1 | Each member sees only **their own settlement line** (stake, payout, refund kind, score) plus the frozen aggregates and the outcome. |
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
| PRV-X1 | A member's export contains **their own** names-hidden data: predictions, forecasts, receipts, settlement lines, pseudonym numbers and the inclusion proofs for their own private leaves. |
| PRV-X2 | The **community-log export** contains, for names-hidden markets, only the log entries (which hold commitments and roots, not per-prediction data) plus the member's own proofs; never other members' leaves. |

## 3. Eligibility and conflict checks without disclosure

Eligibility depends on positions ([state machines §6.1](domain-state-machines.md#61-eligibility-evaluated-at-the-time-of-the-action-under-the-market-lock)).
In names-hidden markets the system performs the checks without showing anyone who predicted.

| ID | Rule |
|---|---|
| PRV-R1 | The resolver cannot predict unless the policy allows it (default off); creation-time rules make this visible, so the resolver's eligibility never needs a hidden fact. |
| PRV-R2 | **A named reviewer of a names-hidden market MUST NOT predict in it** (prediction refused with `NOT_ELIGIBLE` for the reviewer, which only concerns their own role). Otherwise the step "named reviewer is not eligible → next step" at dispute time would publicly reveal that the reviewer has a position. In Open markets the existing rule applies. |
| PRV-R3 | **Admin claim** (decider step 2): each eligible admin is notified privately; an ineligible admin who tries to claim is told it is because of their own position (PRV-E2). The fact that an admin claimed is public; which admins were eligible is not. |
| PRV-R4 | **Member vote** (step 3): votes in names-hidden markets are published as **tallies only** (YES / NO / INVALID counts); the voters are not listed in the `DISPUTE_DECIDED` entry or anywhere else visible to members, because voters are by definition members without a position. Each voter receives a receipt for their vote; the log commits to the votes by a root. The number of eligible voters is not shown. |
| PRV-R5 | Residual (documented): whether a vote takes place (≥ 2 eligible members) or the market is voided `NO_ELIGIBLE_REVIEWER` reveals coarsely whether almost every member has a position; the reviewer who decides is known not to have a position. |
| PRV-R6 | Admin cancel, fallback proposal and dispute rights depend only on the caller's own position (PRV-E2). |

## 4. Moderation and identity reveal

| ID | Rule |
|---|---|
| PRV-M1 | Admins and moderators see reported content with pseudonyms; they cannot reveal identities. |
| PRV-M2 | Only the **operator** can reveal who is behind a pseudonym or a hidden prediction, only under the written abuse policy **(owner)**, only with a case id, audit-logged as `IDENTITY_REVEALED`, and the revealed member is told (unless a legal obligation forbids it **(legal)**), as specified in SEC-ST7. |
| PRV-M3 | A reveal informs the operator's moderation decision; it is not published. Resulting actions (hide comment, remove member, suspend) are normal moderation actions. Residual: a member removal close in time to a pseudonymous comment's removal can let members infer the link; the operator SHOULD delay unrelated-looking actions where safety allows. |
| PRV-M4 | The written abuse policy is a prerequisite for the alpha; until it exists, no reveal is permitted. |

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
| 10 | Invitations | code hash, creator, limits, uses | joining | [legal] | 90 days after expiry/revocation | row delete |
| 11 | Markets and rules, clarifications, challenges | text created by members | the product | [legal] | life of the community record | deleted with the community; author shown as "Deleted member" after account deletion |
| 12 | Predictions, stakes, forecasts | side, amount, probability, time | settlement, scoring, receipts | [legal] | life of the community record | deleted with the community; after account deletion kept, linked to the tombstone (ledger integrity) |
| 13 | Ledger postings, balances | amounts, reasons | accounting | [legal] | life of the community record | deleted with the community |
| 14 | Comments | text, author, times | discussion | [legal] | life of the community record; deleted comments: text erased at once, row kept as "deleted" | text erase; community deletion |
| 15 | Resolutions, disputes, votes, evidence notes and links | text, outcome, decisions | resolution record | [legal] | life of the community record | community deletion |
| 16 | Evidence image files | re-encoded image | resolution evidence | [legal] | **180 days after the item settles**; moderated (hidden) files 30 days after the decision; kept while a moderation case is open | file unlink + deletion journal; hash and row kept |
| 17 | Reports and moderation cases | reporter, target, category, text, decision | moderation | [legal: legitimate interest?] | **12 months** after the case closes | row delete (moderation-action log entries remain, they contain no reporter) |
| 18 | Review requests (held submissions) | submitted text | screening | [legal] | 30 days after decision or expiry | row delete |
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
| 30 | Inactive accounts | — | minimisation | [legal] | accounts with no login for **24 months** are warned by email and deleted 30 days later **(owner)** | §7 workflow without grace extension |

| ID | Rule |
|---|---|
| PRV-D1 | The inventory above is complete for the MVP; adding a personal-data field requires adding a row (reviewed in code review). |
| PRV-D2 | "Life of the community record" ends when a closed community's read-only retention ends (§8). |
| PRV-D3 | The `retention` job is idempotent, logs counts (not content), and alerts on failure. |
| PRV-D4 | Application logs contain no email addresses, display names, user text, tokens or codes; they contain request ids, user ids and route templates. |
| PRV-D5 | The email provider receives only recipient address, subject and body of the emails sent; email bodies never contain community content beyond the market title of the user's own notifications **(owner)**, and never other members' hidden facts. |
| PRV-D6 | Deleted personal data remains in encrypted backups until they expire (35 days); after a restore, erasures are re-applied from the deletion journal before reopening (SEC-B4). The privacy notice states this. |

## 6. Export

| ID | Rule |
|---|---|
| PRV-X3 | A user requests an export after step-up (SEC-UP3); the worker builds it asynchronously; the user is notified in-app and by email (no link in the email); download requires a session. Available for **7 days** (§5 row 23). |
| PRV-X4 | **Contents** (REQ-V2): profile (email, display name, language, age confirmation, terms versions); sessions and passkeys (metadata, no secrets); memberships and roles; own markets, challenges, predictions, forecasts and revisions, comments, reports made, evidence added (including the re-encoded image files still retained); points history (postings); receipts with inclusion proofs; own settlement lines; own `cmid`s (all key epochs) and pseudonym numbers; own security audit events. Per community: the community log as visible to the member, with signed heads. |
| PRV-X5 | **Never included**: other members' hidden facts, reporter identities on reports against the user, HMAC keys or derived keys, token or code hashes, other members' email addresses. |
| PRV-X6 | **Format**: a ZIP containing a machine-readable JSON part and the verifiable bundle defined in [canonical formats](canonical-formats.md) (receipts, log entries, heads, proofs, public keys), plus a short human-readable summary (HTML without scripts, in the user's language). |

## 7. Account deletion

| ID | Rule |
|---|---|
| PRV-DL1 | A user requests deletion after step-up. Status becomes `DELETION_PENDING`; all sessions are revoked; a confirmation email states the effective date. **Grace period 7 days** (REQ-V3): the user can log in during it only to cancel. |
| PRV-DL2 | During the grace period the account is shown normally to others (to avoid signalling), cannot create markets, challenges, predictions, comments or invitations, and their pending `OPEN` challenges are withdrawn (as proposer) or declined (as opponent) at request time. |
| PRV-DL3 | **Owner**: if the user owns communities, ownership passes at execution to the longest-serving active admin; a community without admins is closed (§8). The user is told this before confirming. |
| PRV-DL4 | **At execution** (worker, one transaction per account): email, display name, language, passkeys, sessions, blocks, notifications, review requests and invitations created are erased; status `DELETED`; the account row becomes a tombstone (§5 row 27); memberships become `LEFT`; a deletion-journal entry is written. |
| PRV-DL5 | **Positions**: accepted predictions and accepted challenges stay and settle normally (REQ-V3); payouts are posted to the tombstone account. Roles the user held in unsettled items (resolver, reviewer, arbiter, challenge party) follow the unavailability rules of the [state machines](domain-state-machines.md) (fallback proposer, next decider, silence confirms, event void). |
| PRV-DL6 | **Content**: markets, challenges, comments, resolutions, evidence and votes remain as community records attributed to **"Deleted member"**; in names-hidden markets their pseudonym remains. Comment texts are kept by default; the user may choose at request time to erase their comment texts as well (rows remain as "comment deleted") **(owner, legal)**. Evidence files follow their normal retention (§5 row 16). |
| PRV-DL7 | **Community logs** are immutable and keep only `cmid`s, hashes and commitments of the user's records; commitments to personal content are salted ([canonical formats](canonical-formats.md)), so the erased content cannot be recovered from the log. After deletion nobody but the operator can link the `cmid` to a person, and the operator only while the tombstone `user_id` exists (residual, stated in the privacy notice) **(legal)**. |
| PRV-DL8 | Audit events about the account are kept for their retention period (§5 row 19) with the tombstone id. |
| PRV-DL9 | A deleted email address can sign up again as a new account with no link to the old one. |

## 8. Community closure

| ID | Rule |
|---|---|
| PRV-CC1 | Closure (owner with step-up, or operator as moderation) follows REQ-C8: new items stop, open items are event voids (`COMMUNITY_CLOSED`), invitations are revoked, the community becomes read-only for its members. |
| PRV-CC2 | **Read-only retention 12 months (D9)**: members can read and export during this time; members are reminded by email 30 days before deletion. |
| PRV-CC3 | **Deletion** after the retention period: all community records (§5 rows 9–21 for that community) and evidence files are deleted; a deletion-journal entry is written; the operator keeps only the audit events and a closure record (community id, closure and deletion times, final signed log head hash) so members holding old heads can still prove what they hold. |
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
| The operator sees everything; a server breach exposes everything | [threat model](../architecture/threat-model.md) T5, T16 |

## 10. Decisions needing approval or review

| Item | Recommended default | Needs |
|---|---|---|
| Retention periods in §5 (raw IPs 14 d, evidence files 180 d after settlement, exports 7 d, backups 35 d, reports 12 months, audit 12/24 months, closed community 12 months, inactive accounts 24 months) | as listed | owner (D9) + legal (L8) |
| Comment texts on account deletion | kept as "Deleted member", erasure optional | owner (D9) + legal |
| Pseudonym assignment random in 1…99 (PRV-C2) and neutral for non-predicting commenters | as stated | owner (changes README identifier text) |
| Named reviewer cannot predict in names-hidden markets (PRV-R2) | as stated | owner (adds a guard to state machines P1) |
| Votes in names-hidden markets published as tallies only (PRV-R4) | as stated | owner (changes state machines §6.2 step 3 for these markets) |
| Written abuse policy for identity reveal | to be written before the alpha | owner + legal (L9) |
| Legal bases for every row of §5 | placeholders | legal (L4) |

## 11. Acceptance tests (privacy)

`T-PRV-01` … `T-PRV-08` are defined in the [test strategy](test-strategy.md) (leak tests against every endpoint,
feed/notification/log absence, aggregates, boards and profiles, balances, timing, error-path equivalence, admin view
and the reveal path). The following additional tests cover rules not listed there:

| Test | Checks |
|---|---|
| T-PRV-09 | Aggregates: multipliers computed from rounded shares; batch boundaries at `:00`/`:30` UTC; close batch frozen through and after settlement; no recomputation on membership change (PRV-A3–A7) |
| T-PRV-10 | Named reviewer of a names-hidden market cannot predict; votes in names-hidden markets published as tallies only, voters not listed (PRV-R2, PRV-R4) |
| T-PRV-11 | Pseudonyms random in 1…99, stable, assigned to non-predicting commenters too, unchanged after a simulated `k_member` rotation (PRV-C1, PRV-C2) |
| T-PRV-12 | Exports contain the member's own hidden data and proofs and nothing of others; community-log export holds commitments only for names-hidden markets; no keys or hashes of secrets (PRV-X1–X6) |
| T-PRV-13 | Account deletion: grace period, erasure, tombstone, positions settle, "Deleted member" attribution, owner transfer/closure, deletion journal written (PRV-DL1–DL9) |
| T-PRV-14 | Retention job deletes each category at its period (time-travel test with the DB clock) and is idempotent (§5) |
| T-PRV-15 | No receipt email per prediction; settlement notifications go to the same recipient set in one batch regardless of participation (PRV-T3, PRV-N2) |
