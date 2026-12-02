# MVP Requirements

Status: **DRAFT (M0.5)**. Numbered requirements for the points-based MVP (S0). "MVP" means the closed alpha built in
M1 ([roadmap](m1-roadmap.md)). Acceptance tests that cover each requirement are listed in the
[test strategy](test-strategy.md). Decisions that these requirements depend on are in [decisions](decisions.md);
requirements marked **(D…)** follow the recommended default and change if the owner decides otherwise.

## 1. Product boundaries

| ID | Requirement |
|---|---|
| REQ-B1 | The application MUST work without YapChain, YapWallet, YapScan or any blockchain library. No blockchain dependency is installed in the MVP. |
| REQ-B2 | Points MUST have no monetary value: no purchase, sale, transfer between members, redemption, prizes, or conversion to YAP or anything else. No API exists for any of these. |
| REQ-B3 | Communities are private and invitation-only. No public listing, search or discovery of communities or markets. |
| REQ-B4 | Only adults may use YapBet. Sign-up requires confirming the minimum age (D14; the threshold is a legal decision, configured, default 18). |
| REQ-B5 | YapBet takes no rake and provides no liquidity: every payout comes from members' stakes in the same market or challenge. |
| REQ-B6 | The UI and API are available in Russian and English with equivalent content. |
| REQ-B7 | The product never uses the words "bet", "gamble", "odds" in a betting sense, "anonymous" or "win money" in user-facing copy (M0.1 positioning; privacy model §7). "Challenge", "prediction", "points" are used instead. |

## 2. Accounts

| ID | Requirement |
|---|---|
| REQ-A1 | A person signs up with an email address and a display name, confirms the age requirement and accepts the terms and the house rules of the community they join. One account per email address. |
| REQ-A2 | Login by one-time email link or code; optional passkey (WebAuthn) as an additional login method (D5). No passwords. |
| REQ-A3 | A user can list and revoke their sessions and passkeys, change display name, email (with confirmation of both addresses) and language. |
| REQ-A4 | A user can export their data (§9) and request account deletion (§9). |
| REQ-A5 | Staff (operator, moderator) accounts are separate accounts with a staff role and MUST use a passkey for staff actions ([auth](auth-and-security.md)). |

## 3. Communities, invitations, membership

| ID | Requirement |
|---|---|
| REQ-C1 | Any active user may create a community (name, description, house rules, language). The creator becomes `OWNER`. Limit: 5 communities owned per user (configurable). |
| REQ-C2 | Owners and admins create invitations: a link with a random code, an expiry (default 7 days, max 30), a use limit (default 1, max 50), revocable. Members MAY invite if the community policy allows (default: off). |
| REQ-C3 | Opening an invitation shows the community name, member count, house rules and the allowance — no market content — before joining. |
| REQ-C4 | On first join a member receives the community allowance (default **1 000 points**, policy `allowance`) by a recorded issuance posting. Re-joining after leaving restores the old balance and grants nothing. |
| REQ-C5 | Roles: `OWNER` (one per community; transferable to an admin), `ADMIN`, `MEMBER`. Permissions: [auth §7](auth-and-security.md). |
| REQ-C6 | A member may leave; an admin may remove a member (not the owner). Open positions and challenges of a departed member stay and settle normally; roles they held in unsettled items follow the unavailability rules ([state machines §6](domain-state-machines.md)). |
| REQ-C7 | Community policy is versioned. A market or challenge uses the policy version in force when it was created. Policy fields and defaults: §10. |
| REQ-C8 | A community can be closed by its owner: new markets and challenges stop; open items are cancelled as event voids (refunds, no scores); the community becomes read-only for its members for the retention period (D9). |

## 4. Markets

| ID | Requirement |
|---|---|
| REQ-M1 | A member creates a binary market with: question, what counts as YES, source to check ("where to check"), close time, resolve-by time, resolver, optional named reviewer, ambiguity rule (`RESOLVER_DECIDES` or `INVALID`), visibility (`OPEN` / `NAMES_HIDDEN`), optional subject member. |
| REQ-M2 | Validation: close time in the future (≥ 15 min, ≤ 365 days); resolve-by ≥ close time and ≤ close + 30 days; resolver and reviewer are active members; reviewer ≠ resolver; `NAMES_HIDDEN` only in communities with ≥ 4 active members; the community has ≥ 2 active members; prohibited-topic screening (§8). |
| REQ-M3 | A market naming a subject member requires that member's consent before it opens (`PENDING_CONSENT`, D6). Declining or 72 h of silence rejects it. The subject cannot resolve or review. |
| REQ-M4 | The rules are fixed when the market opens (rules version 1, committed to the log before any prediction can be accepted). Creator and resolver may add clarifications (append-only, versioned, logged); a clarification cannot change the outcomes, the close time or the resolver. |
| REQ-M5 | The creator may cancel a market before its first prediction (names-hidden markets: only until the first aggregate batch after opening, regardless of predictions, so that the answer reveals nothing); an admin without a position may cancel it while it is open or closed (not once an outcome is proposed — then the dispute procedure applies); moderation may remove it at any time before settlement. Every cancellation is an event void with refunds and no scores. |
| REQ-M6 | Markets close automatically at the close time ([state machines §2](domain-state-machines.md#2-authoritative-time)); there is no early close in the MVP. |
| REQ-M7 | Members can comment on markets (plain text, ≤ 2 000 characters, editable for 10 minutes, deletable by the author; moderation). In `NAMES_HIDDEN` markets comments show the per-market pseudonym. |

## 5. Predictions

| ID | Requirement |
|---|---|
| REQ-P1 | An active member places a prediction on `YES` or `NO` with a whole-point stake ≥ `min_stake` while the market is `OPEN`. A member's further predictions in the same market MUST be on the same side (`OTHER_SIDE` otherwise). |
| REQ-P2 | A member's total stake in one market MUST NOT exceed `stake_cap`; a stake MUST NOT exceed the member's available balance. |
| REQ-P3 | Stakes cannot be withdrawn or reduced before settlement (M0.2 §7). |
| REQ-P4 | The probability forecast is optional (D29). A member with a prediction in the market MAY set or revise it while the market is open; the last revision accepted before close is the one scored ([reputation](reputation.md)). Predictions without a probability are never scored. |
| REQ-P5 | The resolver MAY predict only if the community policy `resolver_may_predict` is on (default **off**, D7); if on, the market shows that the resolver has a position (in names-hidden markets, from the next aggregate batch, PRV-API3). The subject MAY predict only if the policy allows it (default off). A named reviewer of a names-hidden market MUST NOT predict in it (PRV-R2). |
| REQ-P6 | Every accepted prediction and forecast revision yields a signed receipt ([canonical formats](canonical-formats.md)). |
| REQ-P7 | Before confirming, the member sees amount at risk, estimated gross payout and net gain at the current pool, labelled as estimates that change with later predictions (D31). |

## 6. Challenges

| ID | Requirement |
|---|---|
| REQ-H1 | A member challenges another active member of the same community (the claim must not be about a third member; there is no consent flow for challenges, SEC-CH1): claim text, what counts as YES, source, the side the proposer backs, stake `a`, amount asked `c` (odds `a : c`), acceptance deadline, close time, optional arbiter. `1 ≤ a, c ≤ stake_cap`; deadline ≤ close time. The proposer's `a` is locked at creation. |
| REQ-H2 | The opponent accepts any amount `F` with `1 ≤ F ≤ c` before the deadline, after a confirmation step showing max loss, gross payout and net gain (D32). The proposer's matched stake is `A = floor(a·F/c)`; `a − A` is released to the proposer immediately. If `A < 1` the acceptance is rejected (`TOO_SMALL`). |
| REQ-H3 | Before acceptance the opponent may decline and the proposer may withdraw; after the deadline the challenge expires. Each releases `a` in full. |
| REQ-H4 | After acceptance and before close both parties may agree to cancel (both consent) → full refunds. |
| REQ-H5 | After close, either party proposes the outcome with evidence; the other confirms or disagrees within the dispute window; silence confirms. Disagreement → arbiter decides if one was accepted; otherwise both parties may jointly accept an eligible member within 48 h; otherwise event void (D22). |
| REQ-H6 | Challenges are visible to the community with both names (privacy model §2). Optional probabilities on challenges are recorded on the parties' receipts but are not scored in the MVP ([reputation §3](reputation.md)). |

## 7. Resolution, evidence, disputes, settlement

| ID | Requirement |
|---|---|
| REQ-R1 | After close the resolver proposes `YES`, `NO` or `INVALID` with at least one evidence item (link, note or image) and, optionally, the event time if the outcome became known before close. |
| REQ-R2 | If the resolver has not proposed by resolve-by + 72 h, any eligible admin may propose; if nobody has proposed by resolve-by + 144 h, the market is cancelled (`RESOLVER_UNAVAILABLE`) as an event void. |
| REQ-R3 | Any participant may dispute a proposal within the dispute window (default 48 h), citing a criterion. Further participants join the same dispute. Disputes are free. |
| REQ-R4 | A disputed proposal is decided by the first available of: the named reviewer (if eligible), an eligible admin (the first to claim it), a vote of eligible members (≥ 2 eligible members; simple majority over 48 h; tie or no votes → `INVALID`); otherwise the market is cancelled (`NO_ELIGIBLE_REVIEWER`). Decisions: confirm, change the outcome, or `INVALID`. One level of review; no appeals. |
| REQ-R5 | Settlement follows the M0.2 rules exactly (zero rake, largest-remainder residuals, one-sided refunds keep scores, event voids refund without scores, event-time cutoff refunds late predictions without scoring them) and is reproducible from the committed inputs. |
| REQ-R6 | Settlement happens once, atomically, when the dispute window passes without a dispute or when a dispute is decided. Re-running it is a no-op. |
| REQ-R7 | Evidence: up to 10 items per proposal or dispute; links are stored as text and never fetched by the server; images (JPEG, PNG, WebP, ≤ 5 MiB = 5 242 880 bytes) are re-encoded and served only to members of the community ([auth §10](auth-and-security.md)). |
| REQ-R8 | A settled market cannot be re-settled. An operator correction for a proven bug or fraud is a separate, logged procedure that can only add points by issuance (never debit members) ([accounting §8](accounting-invariants.md)). |

## 8. Moderation and safety

| ID | Requirement |
|---|---|
| REQ-S1 | Prohibited market and challenge categories (regardless of consent): [auth §11](auth-and-security.md). Creation screens the text against a maintained term list (RU/EN) and asks the creator to confirm the category list; matches are blocked or held for review. A held submission is a `review_request`, not a market: the market is created only when a moderator approves it (SEC-MO6/7). |
| REQ-S2 | Any member can report a market, challenge, comment or evidence item. Admins handle community-rule reports; moderators handle prohibited content and abuse. Target first response < 24 h in the alpha. |
| REQ-S3 | Removal of a market or challenge is an event void (refunds, no scores); the content is hidden; the log keeps hashes and a moderation entry. |
| REQ-S4 | Rate limits and abuse controls: [auth §6](auth-and-security.md). |

## 9. Privacy, export and deletion

| ID | Requirement |
|---|---|
| REQ-V1 | Names-hidden markets reveal identities to nobody except the operator, on any channel (API, aggregates, activity feed, notifications, exports, errors, timing). Rules: [privacy requirements](privacy-requirements.md). Hiding MUST be enforced by the server. |
| REQ-V2 | A user can download an export of their data (profile, memberships, own predictions, forecasts, challenges, comments, evidence they added, points history, receipts) and, per community, the community log as visible to them, in a verifiable bundle ([canonical formats §9](canonical-formats.md)). |
| REQ-V3 | Account deletion: a 7-day grace period, then personal data is erased or replaced by tombstones; open positions settle normally; community logs keep only ids and hashes (D9). An owner's deletion passes ownership to the longest-serving admin, or closes the community if there is none (PRV-DL3). |
| REQ-V4 | Retention periods and the data inventory: [privacy requirements §5](privacy-requirements.md). |

## 10. Community policy fields and defaults

| Field | Default | Allowed |
|---|---|---|
| `allowance` | 1 000 | 100–10 000, set at community creation and fixed afterwards |
| `min_stake` | 1 | 1–100 |
| `stake_cap` (per member per market; per side of a challenge) | 250 | 1–10 000 |
| `dispute_window` | 48 h | 24–72 h |
| `resolver_may_predict` | off | on/off |
| `subject_may_predict` | off | on/off |
| `default_visibility` | `OPEN` | `OPEN`, `NAMES_HIDDEN` |
| `members_may_invite` | off | on/off |
| `challenges_enabled` | on | on/off |
| `member_markets_allowed` (markets about members, D6) | on | on/off |

A policy change creates a new version and applies only to markets and challenges created afterwards.

## 11. Non-functional requirements

| ID | Requirement |
|---|---|
| REQ-N1 | Correctness over availability: on an invariant violation the affected operation fails; a failed conservation check stops settlement globally and alerts (fail closed). |
| REQ-N2 | Every money movement is an immutable, balanced ledger posting with a reason; no balance is ever edited directly. |
| REQ-N3 | All state-changing API calls are idempotent under client retries ([API §5](api.md)). |
| REQ-N4 | Deadlines are decided by the database clock only ([state machines §2](domain-state-machines.md#2-authoritative-time)). |
| REQ-N5 | Accessibility: WCAG 2.1 AA for all member-facing screens (automated axe checks plus manual keyboard and screen-reader passes before the alpha). |
| REQ-N6 | Layouts work from 360 px wide; primary actions reachable on phones without fixed elements covering content (M0.4.1 baseline). |
| REQ-N7 | No third-party scripts, trackers or analytics in the frontend. |
| REQ-N8 | Personal data is stored in the deployment's region chosen after legal review ([decisions](decisions.md), legal blockers). |
| REQ-N9 | No resource or scalability guarantees are claimed. The alpha target is a handful of communities of 2–30 members; capacity is measured in M1.8, not assumed. |
| REQ-N10 | Recovery: daily verified backups, point-in-time recovery, a tested restore before the alpha ([operations](deployment-and-operations.md)). |
