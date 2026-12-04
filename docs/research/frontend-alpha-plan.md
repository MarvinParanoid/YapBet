# Minimal production frontend plan for the closed STANDALONE alpha

Status: **RESEARCH / PLANNING PROPOSAL (2026-12-04) for owner review. Nothing is implemented.** It refines
[frontend integration](../spec/frontend-integration.md) (M0.5.1, written for the chain-backed alpha) for the
STANDALONE alpha described in the [scope matrix](alpha-scope-matrix.md). Where the two disagree, this document is a
proposal and the older one stays authoritative until the owner accepts the change.

Labels: **[F]** verified fact (read in code or documents at `5f9de1a`), **[A]** assumption, **[R]** recommendation.

## 1. Principles

1. **Currency-focused and infrastructure-agnostic [R].** Ordinary screens show "YAP" like any in-app currency. No
   "simulation" strips, no repeated warnings, no chain vocabulary (REQ-B7, CP-1 stay).
2. **Honest where it matters [R].** The internal nature of STANDALONE YAP is disclosed accurately in three places only:
   onboarding (a short, one-time card), the participation rules (a page, versioned and accepted at sign-up), and the
   technical views (receipt detail and an "About YAP" sheet). It never claims chain backing, custody, a reserve or
   convertibility to money. Wording is part of matrix row LEG-03.
3. **Mode must not leak into history [R].** The UI never branches on a mode flag when it renders a balance row,
   history row, market, challenge or receipt. Identifiers, timestamps and labels come from the API as they are, so a
   later one-way migration leaves ordinary history looking identical (matrix SA-06). Mode is read in **one** place:
   the rules and technical-detail copy, from a read-only descriptor (gap G2).
4. **The server is the only authority [F, FE integration FE-6, §2.2].** The browser renders and collects intents.
   Client-side pool and challenge arithmetic is for estimates only.
5. **No third parties [F, REQ-N7].** Fonts and assets self-hosted, no analytics, strict CSP.
6. **No key handling [F, REQ-B8].** Not applicable in STANDALONE and still enforced by the wire-level assertion.

## 2. Visual identity

The owner's direction (2026-12-03) is that the YapChain-Ecosystem landing page is the preferred visual reference
([M1.10 non-goals row](../spec/m1-roadmap.md)). Read read-only from `YapChain-Ecosystem/site/assets/styles.css`
[F]. Present demo and prototype use the "Social Ledger" indigo/paper theme (`demo/src/styles.css`, tokens
`--brand #4a40d4`, `--paper`) [F], so **the palette must change; component structure and layout can stay**.

### 2.1 Tokens to adopt (dark theme, from the Ecosystem site) [F]

| Token | Value | Use |
|---|---|---|
| `--bg` | `#121413` | page; with the 28 px dot grid `radial-gradient(rgba(255,255,255,.035) 1px, transparent 1px)` on `body` only |
| `--bg-2`, `--surface`, `--surface-2` | `#171a19`, `#1c201e`, `#232825` | alternate bands, cards, raised cards |
| `--line`, `--line-2` | `#2c322f`, `#3a423e` | 1 px rules (the identity is rules, not shadows) |
| `--text`, `--muted`, `--faint` | `#eceee9`, `#a3aba5`, `#8a938c` | text levels |
| `--acid` | `#c8ff3c` | accent, links, primary button fill, focus ring |
| `--acid-ink` | `#121413` | text on acid fill |
| `--acid-soft`, `--acid-line` | `rgba(200,255,60,.12)`, `rgba(200,255,60,.45)` | tints, hover borders |
| `--warn`, `--warn-soft` | `#ffd36b`, `rgba(255,211,107,.1)` | cautions, held/pending |
| `--plan` | `#8d968f` | "planned" or inactive |
| `--radius` | `12px` (buttons 10, badges 6) | |
| Fonts | IBM Plex Sans 400/600/700, IBM Plex Mono 400/600, Latin and Cyrillic, self-hosted woff2 | UI and numerals; Mono for amounts, ids, kickers |

Technical-editorial devices to reuse: uppercase Mono kickers with a lime dot, big tight headings (`letter-spacing
-.02em`, `line-height 1.08`), hairline-bordered cards, `.badge-warn`, lime underline links, sticky translucent header
with blur, `focus-visible: 2px solid acid`.

### 2.2 What differs from the Ecosystem page, and how to handle it [R]

| Topic | Ecosystem site | Production need | Proposal |
|---|---|---|---|
| Themes | dark only (`color-scheme: dark`) | existing axe suites test light and dark (frontend §7); the demo has both | Dark is the default and the design reference. Keep a **light theme** as a derived "graphite paper" variant (off-white `#f2f3ef` surfaces, graphite text) where acid is only ever a **fill with dark ink**, never text on light; use a darker lime-green (assumed about `#3f6b00`, to be checked by axe) for links and positive numbers. If the owner prefers dark only, drop the light axe runs (P1 owner decision). |
| Semantic colours | none | YES/NO/void/warn states on every market | Add `--yes` (acid), `--no` (a warm `#ff8f74` as in the current dark theme `demo/src/styles.css`), `--void` (`--plan`); never rely on colour alone (labels, icons, the current `Stamp` text). |
| Serif receipts | none | demo uses IBM Plex Serif for receipts and stamps | Drop serif; receipts use Mono and hairline cards ("technical editorial"). Removes the `@fontsource/ibm-plex-serif` dependency. |
| Density | marketing, airy | feeds, forms, tables | Keep the demo's dense layout; apply only colour, type and borders. 16 px minimum control text, 44 px targets (the Ecosystem button is 48 px). |
| Hero and decor | animated hero, GIFs | none | Not reused. |

**Effort of re-theming [A]:** the demo's `styles.css` is 2068 lines using CSS custom properties; most of the change is
the `:root` and `:root[data-theme='dark']` blocks plus a pass over hard-coded colours. Estimated 3 to 5 days
including a screenshot review by the owner.

## 3. Reusable code and what must be rebuilt

**Base: `demo/`, not `prototype/` [R].** The demo is the prototype plus YAP-aware money, one global balance, the
welcome grant and a wallet (`demo/README.md`) [F], which is the shape the production app needs. `prototype/` stays
the frozen reference (FE-1) and is retired after the alpha starts (matrix OPS-15). Paths below are relative to the
repository root, line counts from `wc -l` at `5f9de1a`.

### 3.1 Reuse (copy into a new `web/` package, then adapt)

| Path (demo) | Lines | Reuse | Adaptation |
|---|---|---|---|
| `demo/src/ui/components.tsx` (Avatar, AvatarStack, CommunityBadge, Who, Yap, SplitBar, Stamp, StatusPill, VisibilityPill, Empty, Skeleton, Seg, Dialog, Toasts, Num, YapCoin, Logo) | 250 | **yes, largely as is** | take names from API payloads instead of the seed; `Yap` takes a yip string and formats exactly (FE-7); avatar colour from a stable hash of the opaque id |
| `demo/src/ui/router.tsx` | 71 | **yes** | hash routes to History API paths (FE-4), keep focus management |
| `demo/src/ui/format.ts` | 65 | **yes** | ISO timestamps from the API; relative times use server-corrected now (frontend §6.5) |
| `demo/src/state/money.ts` (`parseYap`, `fmtYapNumber`, `YIP_PER_YAP`) | 125 | **partly** | the parsing and formatting survive; **change `number` to `bigint`** (FE-7); delete `demoAddress`, `demoTxIds`, `demoDepositCode`, `NETWORK_FEE`, `ACCOUNT_CREATION_FEE`, `MIN_DEPOSIT` (chain simulation) |
| `demo/src/domain/pool.ts`, `challenge.ts`, `scoring.ts`, `settlement.test.ts`, `fixtures/m02-reference.json` | 132, 117, 31, 134 | **yes, estimates only** | port to `bigint`; keep the 800 M0.2 reference cases as unit tests; never used to decide validity or scores |
| `demo/src/i18n/en.ts`, `ru.ts`, `index.ts` | 774, 778, 33 | **yes** (the `satisfies` completeness check and pseudo-locale included) | delete `demo.*`, `proto.*`, `wallet.*` simulation keys (lines about "Simulated YAP", "Simulate a deposit", "Reset demo"); add `errors.*` for every API error code; rewrite rules and onboarding copy (LEG-03) |
| `demo/src/styles.css` | 2068 | **yes, re-tokened** (§2) | new palette and fonts; delete the proto-panel and demo-notice rules |
| `demo/src/screens/Market.tsx` | 859 | **yes (largest win)** | replace store reads and `run(action)` with view hooks; keep the layout of prediction form, forecast, pool summary, resolution, dispute, settlement, comments; add PF-05, PF-07 (§6) |
| `demo/src/screens/Challenge.tsx` | 337 | **yes** | same; make challenges prominent (PF-06); outcome, disagreement, arbiter and decider panels from the M1.7/M1.8 states |
| `demo/src/screens/Community.tsx` | 443 | **yes** | tabs, settings, members, invitations; add exclusions picker later (PF-01) |
| `demo/src/screens/CreateMarket.tsx`, `CreateChallenge.tsx` | 180, 142 | **yes** | server-side validation and held-for-review result; draft revision (gap G1) |
| `demo/src/screens/Home.tsx`, `Join.tsx`, `Welcome.tsx`, `Activity.tsx`, `Profile.tsx`, `parts.tsx` | 117, 84, 77, 41, 101, 212 | **yes** | `Join` becomes the real invitation landing; `Welcome` becomes the login entry; `parts.tsx` (PoolSummary, MarketRow, ActivityFeed, Participants, SettlementStamp) reused |
| `demo/e2e/a11y.spec.ts`, `flows.spec.ts`, `helpers.ts` | 146, 210, 47 | **starting point** | `onboard` and `actAs` replaced by real login contexts; keep the axe matrix and the 360/390/430 px checks |
| Fonts via `@fontsource/ibm-plex-sans`, `-mono` | n/a | **yes** | drop `ibm-plex-serif` |

Rough reuse ratio **[A]**: of about 11 700 lines in `demo/`, about 5 400 (screens, components, domain, i18n,
format) carry over with edits, about 2 000 of CSS carry over re-tokened, and about 2 300 (store, logic, seeds,
selectors, proto panel, notice, wallet, tests of the simulator) are discarded.

### 3.2 Rebuild (mock-only or wrong for STANDALONE)

| Path (demo) | Why it goes | Replacement |
|---|---|---|
| `demo/src/state/store.tsx`, `logic.ts` (788), `types.ts`, `util.ts` | whole state in `localStorage`; rules in the browser | TanStack Query cache over the generated client; server errors |
| `demo/src/state/seed.ts`, `seedPodliva.ts`, `seedTuning.ts`, `teaser.test.ts`, `flows.test.ts` | fictional data and simulator tests | API fixtures validated against OpenAPI; E2E fixtures from the backend e2e driver |
| `demo/src/state/selectors.ts` | boards, tasks, activity, names-hidden aggregates computed client-side (a privacy leak risk) | `listMyTasks`, `listCommunityActivity`, boards (gap G3), server-published aggregates |
| `demo/src/ui/ProtoPanel.tsx`, `DemoNotice.tsx`, `screens/Design.tsx` | prototype-only | not shipped |
| `demo/src/screens/Wallet.tsx` (235) | Add YAP, address, deposit code, withdrawal and fee simulation | **Balance** and **History** screens only (matrix FE-02 defers the rest to the beta); reuse its balance card and history list layout |
| UX experiment switches (forecast mode, pool display, receipt detail) | prototype experiments (D29 to D34 fixed) | default branch only |
| Mock hashes (`mockHash`) and receipts | not cryptography | `getReceipt`, `listMyInclusionProofs`, signed heads |

**Must-not-reuse list for "no fabricated chain artefacts" [R]:** `demoAddress`, `demoTxIds`, `demoDepositCode`,
`isTestnetAddress`, the "tyap1" strings, "CometBFT", "reserve address", "block height" and every `wallet.sim*` key. A CI
lint on `web/src/**` for these words (and the CP-1 list) enforces it.

## 4. API client approach

Follows [frontend integration FE-2, FE-3, FE-7](../spec/frontend-integration.md) unchanged **[R]**:

- **Typed client generated from `docs/spec/openapi/yapbet-api.yaml`** with `openapi-typescript` (types) and
  `openapi-fetch` (runtime), both pinned exactly; the generated file is committed and CI fails if regeneration
  changes it. 170 operations today [F], 138 implemented (matrix §6).
- **TanStack Query v5** for server state; per-screen view hooks (`useMarket`, `useCommunity`, ...) hide operation
  names from components. Refetch on focus and on an interval while an item is time-sensitive; no WebSocket or SSE
  (FE-5).
- Cross-cutting: `X-CSRF-Token` from `getSession().csrf_token` (re-read after login, step-up, email change, passkey
  registration); `Idempotency-Key` per user action, kept across retries; `If-Match` for policy edits; RFC 9457 errors
  mapped to the `errors.*` dictionary by `code`; `server_time` offset for countdowns; money as yip strings through the
  exact `bigint` module.
- **Mode awareness without chain vocabulary:** the client asks for nothing chain-shaped. The one mode-dependent read
  is the descriptor of gap G2, used only by rules and technical-view copy.
- **Spec drift guard:** the OpenAPI document in the repository is the source; a mode-specific view of it (matrix
  SA-05) is what the client is generated from, so removed chain operations are absent from the client types.

## 5. Screens, operations and backend gaps

Routes drop the `#` of the demo. "Gap" refers to §8. Count: **28 screens** (24 member-facing including two static
pages and the system states, 4 staff), **26 needed at admission**, 2 may follow in the alpha (boards, profile).

### 5.1 Member screens

| # | Screen and route | Read operations | Write operations | Gap / note |
|---|---|---|---|---|
| S01 | Sign in `/welcome` | `getSession` | `requestEmailLogin` (+ locale) | passkey button (P1): `beginPasskeyAuthentication`, `finishPasskeyAuthentication` |
| S02 | Check your e-mail `/login/verify` | none | `verifyLoginCode` | code is bound to the browser by the `__Host-yb_login` cookie (SEC-L10) |
| S03 | Link confirmation `/auth/verify#t=` | none | `previewLoginLink` (masked address, `this_device`), `consumeLoginLink` | token in the URL fragment only (SEC-L9) |
| S04 | Complete sign-up `/signup` | none | `completeSignup` (name, language, age confirmation, rules version) | accepts the rules page version (S23) |
| S05 | Home `/` | `listMyCommunities`, `listMyTasks`, `getYapBalance`, `getSession` | none | "Waiting for you" tasks first |
| S06 | Invitation landing `/i/:code` | `getInvitationPreview` | `acceptInvitation`, `claimWelcomeGrant` | preview shows no YAP or grant advertising (SEC-I3); one-time welcome card after the first join |
| S07 | Create community `/c/new` | none | `createCommunity` | |
| S08 | Community `/c/:cid` (tabs: Markets, Challenges, Activity, Members) | `getCommunity`, `listMarkets`, `listChallenges`, `listCommunityActivity`, `listMembers`, `listMyTasks` | none | Challenges tab promoted (PF-06) |
| S09 | Create market `/c/:cid/new-market` | `getCommunity`, `listMembers` | `createMarket`; draft revision **(gap G1)** | visibility, resolver, reviewer, subject; held-for-review result with author-facing reason; PF-01 exclusions field **(gap G5)** |
| S10 | Market `/c/:cid/m/:mid` | `getMarket`, `quotePrediction`, `listComments`, `getMyInfluenceDeclaration`, `getDispute`, `getMarketSettlement`, `listLogEntries`, `listMarketPredictions` | `placePrediction`, `reviseForecast`, `setMyInfluenceDeclaration`, `postComment`, `deleteComment`, `hideComment`, `addClarification`, `reportContent`, `cancelMarket`, `withdrawMarket`, `consentToMarket`, `declineMarketConsent`, `proposeResolution`, `openDispute`, `decideDispute`, `castDisputeVote` | the heaviest screen; panels by status. `editComment` missing (gap G8); evidence is link or note text only (D112) |
| S11 | Create challenge `/c/:cid/new-challenge` | `listMembers`, `getChallengePreferences` | `createChallenge` | |
| S12 | Challenge `/c/:cid/ch/:chid` | `getChallenge`, `quoteChallengeAcceptance`, `getChallengeSettlement` | `acceptChallenge`, `declineChallenge`, `withdrawChallenge`, `consentToCancelChallenge`, `proposeChallengeOutcome`, `confirmChallengeOutcome`, `disputeChallengeOutcome`, `nominateChallengeDecider`, `decideChallenge`, `declineChallengeArbitration`, `reportContent` | rules copy "How challenges work" (frontend §4.9) |
| S13 | My activity `/activity` | `listMyPredictions`, `listMyChallenges`, `listMyTasks` | none | |
| S14 | Notifications `/notifications` | `listNotifications` | `markNotificationsRead` | in-app only (D111); preferences screen is gap G7 |
| S15 | Balance `/balance` | `getYapBalance` | `claimWelcomeGrant` | available, locked in positions, grant line; no "Add"/"Withdraw" actions |
| S16 | History `/balance/history` | `listYapHistory`, `listMyAccountReceipts` | none | row kinds as returned (grant, prediction, payout, refund, correction); **no mode-specific rows** |
| S17 | Receipt and verification `/receipts/:rid` | `listMyReceipts`, `getReceipt`, `getLatestSignedHead`, `listSignedHeads`, `listMyInclusionProofs`, `getVerificationKeys` | none | concise by default (D33); technical detail shows real hashes and signature status; the only place with the "internal currency, no chain" statement (G2) |
| S18 | Community settings `/c/:cid/settings` | `getCommunity`, `listInvitations`, `listMembers` | `updateCommunity` (`If-Match`), `createInvitation`, `revokeInvitation`, `changeMemberRole`, `removeMember`, `transferOwnership`, `closeCommunity`, `leaveCommunity`, `updateChallengePreferences` | `liftMemberRemoval` missing (gap G8) |
| S19 | Leaderboards `/c/:cid/boards` (P1) | `getResultsBoard`, `getForecastingBoard` | none | **gap G3**: neither route exists; screen built behind a capability flag |
| S20 | Member profile `/c/:cid/u/:uid` (P1) | `getMemberProfile` | none | **gap G4** |
| S21 | Account `/account` | `getMe`, `listSessions`, `listPasskeys` | `updateMe`, `requestEmailChange`, `confirmEmailChange`, `cancelEmailChange`, `revokeSession`, `logoutEverywhere`, `logout`, `requestStepUpCode`, `verifyStepUpCode`, `beginPasskeyRegistration`, `finishPasskeyRegistration`, `deletePasskey` | export and deletion are an e-mail to the operator in the alpha (matrix DR-01); the self-service forms are gap G6 (P1) |
| S22 | My submissions `/review-requests` | `listMyReviewRequests` | none | statuses PENDING, APPROVED, REJECTED, EXPIRED, APPROVAL_FAILED (frontend §4.8) |
| S23 | Rules, privacy and About YAP `/rules` | none (static, RU/EN, versioned) | none | participation rules, challenge and resolution rules, privacy notice, prohibited topics, STANDALONE disclosure; versions recorded at sign-up |
| S24 | System states: not found/no access, maintenance, session expired, account suspended, settlement-paused notice | `getSession` | none | settlement freeze is only visible through errors (`SETTLEMENT_FROZEN`) and staff reads; a member-visible read is gap G9 |

### 5.2 Staff screens (minimal, staff-only, passkey and step-up)

| # | Screen | Read operations | Write operations | Note |
|---|---|---|---|---|
| T01 | Staff sign-in | `getSession` | `beginPasskeyAuthentication`, `finishPasskeyAuthentication`, `requestStepUpCode`, `verifyStepUpCode` | staff never use the e-mail login path for actions (D62) |
| T02 | Moderation queue | `staffListReports`, `staffGetReport`, `staffListReviewRequests` | `staffDecideReport`, `staffDecideReviewRequest` | staff note vs author-facing message separated (frontend §4.8) |
| T03 | People and content | `staffGetUser`, `getCommunityClosure` | `staffSuspendUser`, `staffReinstateUser`, `staffRemoveMarket`, `staffRemoveChallenge`, `staffRemoveComment`, `staffRemoveEvidence`, `staffRemoveMember`, `staffRevokeInvitation`, `staffCloseCommunity` | removals only void and refund (D115) |
| T04 | Operations | `staffListAuditEvents`, `staffGetGrantBudget`, `staffGetReconciliation` | `staffFreezeWallet`, `staffUnfreezeWallet` | "reconciliation" in STANDALONE shows the conservation check (matrix SA-03); the response shape will need to be mode-aware (gap G2). `staffRevealIdentity` stays API/CLI in the alpha (P1 UI) |

## 6. Required gameplay coverage

| Required gameplay (task list) | Screens | Backend state [F] |
|---|---|---|
| Registration and login (passkeys, magic link as implemented) | S01 to S04, S21, T01 | implemented: e-mail link plus code, passkeys (login and step-up); **no real e-mail transport yet** (matrix OPS-17) |
| Invitations and communities | S06, S07, S08, S18 | implemented (M1.5) |
| Market feed | S05, S08, S13 | implemented (`listMarkets`, `listCommunityActivity`) |
| Market creation | S09 | implemented; **draft revision API missing (G1, D86)** |
| Predictions and stakes | S10 | implemented |
| Social challenges | S11, S12 | implemented (M1.7/M1.8) |
| Resolution and disputes (votes, H13) | S10, S12 | implemented (M1.8: dispute decider chain, votes, `nominateChallengeDecider`, `decideChallenge`) |
| Comments | S10 | implemented except `editComment` (G8) |
| Tasks and notifications | S05, S13, S14 | implemented (`listMyTasks`, `listNotifications`) |
| Balance and operation history | S15, S16 | implemented (`getYapBalance`, `listYapHistory`); STANDALONE contract pending (matrix SA-05) |
| Basic leaderboards | S19, S20 | **backend gap: no board, season or profile route** (G3, G4) |
| Essential moderation (reports; minimal staff console) | S10/S12 report dialog, S22, T02 to T04 | implemented (`reportContent`, staff queue, removals, suspension, closure) |
| Responsive mobile layout | all | demo layouts from 360 px; keep M0.4.1 rules |

### 6.1 Product Feedback #001

| Item | Plan | Backend need |
|---|---|---|
| **PF-01** creators exclude selected members | A members-picker in S09 (and a read-only "Not open to: n members" line in S10 for the excluded person, text agreed in the PF-01 spec); built behind a capability flag | **yes, new**: eligibility rule, API field on `createMarket`, exclusion list privacy, effect on existing positions. PF-02: the server enforces for stakes and zero-stake forecasts with a stable error code. Needs a short spec first (D106). Matrix row FE-07: P1, owner to confirm |
| PF-02 | server-side only; the UI shows the refusal text | as above |
| PF-03 | influence declaration panel unchanged; no coupling to exclusion | none |
| PF-04 | not done: excluded members still see the market | none |
| **PF-05** optional collapsed probability | in S10 (and S12) the "My probability" control is a collapsed disclosure ("Add my probability, optional"); the stake works with no probability and no explanation of scoring on the main path; scoring help inside the disclosure | none (`placePrediction` forecast is already optional, D29) |
| **PF-06** prominent challenges | challenge call-to-action next to "New market" on S05 and S08, a Challenges tab with open dares at the top of S08, and plain "Dare someone" copy; challenge cards use the same visual weight as markets | none |
| **PF-07** visible resolver | S10 header and market cards show "Resolved by: Name" (and the named reviewer) in both visibilities; the read model already carries the resolver and reviewer [F, M1.8 plan §9.6] | none |
| PF-08 proportionate screening | held-for-review notices are short and factual; no "forbidden words" explanation | none |

## 7. Copy and disclosure rules for STANDALONE [R]

Replace the chain-oriented CP-1 to CP-8 of [frontend §7.1](../spec/frontend-integration.md) by:

| Rule | Statement |
|---|---|
| SC-1 | Ordinary screens: "YAP", "Your YAP", "locked in predictions". No "address", "transaction", "fee", "block", "chain", "token", "wallet", "reserve", "deposit", "withdraw". |
| SC-2 | No "simulation", "demo", "test" or "play money" banner or per-screen warning. The nature of YAP is explained once at onboarding and in the rules. |
| SC-3 | Onboarding card (one time, after sign-up): "YAP is YapBet's in-app currency. It has no money value, cannot be bought, sold or withdrawn, and exists only inside YapBet. [Read the rules]". Wording is owner and counsel approved (matrix LEG-03). |
| SC-4 | The rules page and the receipt technical view state accurately: the balance is kept by YapBet; history is verifiable through signed receipts and log heads issued by YapBet; there is **no blockchain record**; the operator may reset, pause or end the alpha with notice; YAP may later be converted in a one-way migration. No claim of backing, custody of external assets, solvency or insurance. |
| SC-5 | Authentication copy never implies keys or wallets; passkeys are "a way to sign in". |
| SC-6 | Names-hidden copy: "hidden from other members, not from YapBet's operator" (D42). |
| SC-7 | No amount, status or label in ordinary rows depends on the deployment mode (§1.3). |
| SC-8 | No promise of future value, prizes, redemption or migration timing. |

## 8. Backend gaps found [F unless marked]

| ID | Gap | Needed by | Matrix row |
|---|---|---|---|
| G1 | **D86 consent-draft revision API** does not exist in OpenAPI or routes (only `consentToMarket`/`declineMarketConsent` with `draft_hash`) | S09 for markets about a member (P0 gate, D86) | AU-05 |
| G2 | **STANDALONE contract**: a read-only mode descriptor for rules and technical views; mode-aware `getYapBalance`/`listYapHistory` without chain fields; chain-shaped operations absent or stably refused; staff reconciliation answer for the conservation check; STANDALONE grant budget | S15 to S17, T04, S23 | SA-01 to SA-05 |
| G3 | Boards: `listSeasons`, `getResultsBoard`, `getForecastingBoard` have no routes | S19 (P1) | RP-01 |
| G4 | `getMemberProfile` has no route | S20 (P1) | RP-03 |
| G5 | PF-01/PF-02 exclusion field, rule and error code (not in OpenAPI) | S09, S10 (P1) | FE-07 |
| G6 | Export and deletion operations (8) have no routes | S21 forms (P1; operator procedure before) | DR-01, DR-02 |
| G7 | `getNotificationPreferences`, `updateNotificationPreferences` | S14 (P1; defaults apply) | AC-08 |
| G8 | `editComment`, `liftMemberRemoval`, `staffLiftRemoval`, `staffTransferOwnership`, `renamePasskey` | S10, S18, T03, S21 (P1) | AC-08 |
| G9 | A member-visible read of the settlement freeze state (today it appears through error details and staff reads) **[A]** that a small `getSession` or descriptor field would be enough | S24 notice | SA-05 |
| G10 | **E-mail transport adapter** (only `log`/`file` development sinks exist) | S01 to S03 in production | OPS-17 |
| G11 | E2E support **[A]**: the backend has a database test clock (`yb_now()` with a `test_clock` offset, `db/clock.py`) and an e2e driver CLI (`cli/e2e_driver.py`), and a file outbox sink; the Playwright suite needs a small harness that reads login codes from the file sink and advances the test clock (no production endpoint) | Playwright flows | OPS-17, test strategy |

Not gaps (decided out): image evidence (D112), `claimDispute` (D107), admin report routing (D113).

## 9. Accessibility and internationalisation

- **Accessibility [F, frontend §7].** Port `e2e/a11y.spec.ts` (axe, WCAG 2.0/2.1 A/AA, light and dark, EN and RU,
  360/390/430 px) as a blocking CI job; keyboard-only prediction; reduced motion; focus to `#main` on route change;
  `role="alert"` for inline errors, `aria-live="polite"` toasts; skeletons with `aria-busy`; disabled triggers keep their
  accessible name. The acid accent needs contrast checks on both themes (dark: `#c8ff3c` on `#121413` passes
  comfortably; the light variant is the risk, §2.2). Manual NVDA and VoiceOver passes are P1 (matrix FE-04); a keyboard
  pass on every screen is P0.
- **Languages [F].** RU and EN dictionaries reused; `ru` is type-checked against `en`; a missing key fails the build;
  pseudo-locale for layout tests; server returns codes and parameters, not sentences; member content is never
  translated; e-mails are rendered server-side in `user.language`; numbers and dates by `Intl` with exact YAP
  formatting from yip strings. **[R]** Native RU review of all participant copy before admission (matrix FE-05), because
  the rules and disclosures carry legal weight; Russian plural forms need ICU-style rules for counts and durations
  (the demo's `en.ts`/`ru.ts` use plain strings **[A]**, to be checked).
- **Mobile [F].** Layouts from 360 px, sticky primary action above the tab bar, collapsible rules above forms, no
  horizontal overflow in EN, RU and pseudo-locale.

## 10. Testing

- **Unit and component (Vitest).** Money module (yip to YAP round trips, 7-decimal rejection, `bigint` edge
  `18446744073709551615`, RU and EN separators), the 800 M0.2 reference cases ported, component tests against
  recorded API responses **validated against the OpenAPI schemas** so fixtures cannot drift.
- **Playwright against the real API [F plan, R details].** Compose stack: api, worker, PostgreSQL, Caddy, **no node and
  no gateway** (STANDALONE). One browser context per person with a real login (code read from the file outbox sink),
  the database test clock for deadlines, never the UI. Flows by the owner's letters:
  A join with grant, B market end to end, C partial challenge acceptance, D one-sided refund, E cancel, F dispute with a
  named reviewer and with a vote, F2 no eligible decider, G boards (when G3 lands), H receipt, I names-hidden, L
  zero-stake forecast, plus H13 joint decider, report and staff decision, review-held submission, account and sessions.
  The wallet flows J and K are **dropped** (beta).
- **Wire-level assertions [F, frontend §8].** Names-hidden market responses never contain another member's id, cmid or
  display name; no request carries a key-like field; **new:** no response, receipt or export in STANDALONE contains a
  chain artefact (`tx_id`, address, deposit code) and a copy lint fails on chain vocabulary outside a `beta/` folder.
- **Accessibility, copy and money lints** as in frontend §8; **visual** screenshot set (EN and RU, light and dark,
  mobile and desktop) for the owner review.
- **Browsers.** Chromium and WebKit (mobile viewport) at admission; Firefox P1; one manual real-phone check (iOS and
  Android) P1.
- **Regression.** `prototype/` and `demo/` keep their own jobs until retirement (FE-1); `web/` gets its own CI job.

## 11. Effort estimates (focused agent-assisted working days, one developer; ranges are guesses)

Calibration: M1.5 to M1.8 landed within about two calendar days of parallel agent streams; frontend work needs more
human review of visuals and copy. Owner review rounds, counsel and native RU review are calendar items outside the
ranges.

| Work package | Content | Days |
|---|---|---|
| W1 Foundation | `web/` package, generated client, TanStack Query, path router, error and money modules, CI jobs, re-tokened theme (§2), RU/EN scaffolding, lint rules | 5 to 8 |
| W2 Auth and onboarding | S01 to S04, S06, S23 (rules shell), session and CSRF handling, step-up dialog | 3 to 5 |
| W3 Communities | S05, S07, S08, S18, S21, S22 | 4 to 6 |
| W4 Markets | S09, S10 (prediction, forecast, comments, consent, influence declaration, resolution, dispute, vote, settlement) | 7 to 11 |
| W5 Challenges | S11, S12 and PF-06 | 3 to 5 |
| W6 Money and trust | S13 to S17 | 2 to 4 |
| W7 Staff console | T01 to T04 | 3 to 5 |
| W8 Quality | axe matrix, E2E flows, wire assertions, screenshots, bug-fix pass, owner review round | 6 to 10 |
| **Total admission scope (W1 to W8)** | | **33 to 54** (one developer); **22 to 36** with two parallel streams after W1 |
| P1 follow-ups | S19 boards (2 to 3 once G3 exists), S20 profile (1 to 2), PF-01 UI (1 to 2), passkey sign-in UI (1), export and deletion forms (2 to 3), notification preferences (1), Firefox, screen-reader and device checks (2 to 3) | 10 to 15 |

Note: the matrix §7 quotes 25 to 40 days for A-M1.10 on the assumption of reuse efficiency **[A]**; this bottom-up
range is more conservative at the top. The lower end holds only if the S10 screen is adapted from `demo/` as
planned. The estimate **excludes** backend gaps G1 to G11 (see the matrix) and the theme decision (dark only would save
about 1 to 2 days of light-theme work).

## 12. Risks and open questions

- **Light theme.** Keeping the acid accent readable on light is the main visual-system risk; owner to choose between
  a derived light variant and dark only (§2.2).
- **Copy is the product's legal surface.** Rules and onboarding text need owner and counsel approval and a native RU
  read before S23 and S01 can be finished (matrix LEG-03).
- **`bigint` migration of the demo domain code** is mechanical but touches `pool.ts`, `challenge.ts` and every `Yap`
  consumer; the 800 reference cases make it safe.
- **Names-hidden screens** must not compute anything from participant lists; the demo's `selectors.ts` is the
  main hazard and is deliberately not reused.
- **Backend contract timing.** S15 to S17 and T04 depend on the STANDALONE contract (G2); freezing the mode-specific
  OpenAPI view early lets W1 to W5 start without waiting.
