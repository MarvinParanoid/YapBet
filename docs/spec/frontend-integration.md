# Frontend Integration Plan

Status: **REVISED (M0.5.1, YapChain-first), awaiting owner acceptance**. How the accepted M0.4.1 prototype
([prototype/](../../prototype/README.md)) becomes the production frontend of the MVP on native YapChain testnet YAP
([YapChain-first](../architecture/yapchain-first.md)) without a wholesale rewrite. The prototype shows **points**
(allowance, per-community balance); every such screen and string changes to YAP (§2.3), and wallet screens are new
(§4.3). The prototype is the **visual and interaction baseline**
(D28–D34 are working defaults, not validated with users). The server is the only authority for state, money,
deadlines, visibility and scores; the frontend renders what the API returns and collects intents. The browser
never holds a YapChain key, never signs a transaction and never talks to a YapChain node or explorer API (REQ-B8,
REQ-N11): deposits are signed in the member's own wallet; withdrawals are requested from YapBet and signed by its
chain gateway.

Operation names below are the operationIds of [the OpenAPI document](openapi/yapbet-api.yaml); if they ever
differ, the OpenAPI document wins and this document is updated (see [API contract](api.md) for conventions, error
codes and headers).

## 1. Decisions in this document

| # | Decision | Choice | Alternatives considered |
|---|---|---|---|
| FE-1 | Migration path | **Incremental**: copy the reusable prototype code into a new `web/` package at the start of M1.10, put a typed data layer under the existing screens, and replace mock state screen by screen. The `prototype/` directory is **frozen** as the accepted reference (no new features) and **retired at the end of M1.12** (CI jobs removed, git tag `prototype-m0.4.1` kept, doc links pointed at the tag) | (a) evolve `prototype/` in place — rejected: the accepted baseline would disappear and the mock reducer would have to be kept consistent with server rules; (b) keep a mock "demo build" permanently — rejected: a second implementation of the domain rules drifts from the server; (c) rewrite — rejected (cost, loses the reviewed UI) |
| FE-2 | Server state | **TanStack Query v5** (`@tanstack/react-query`, exact version pinned in `package-lock.json`) | SWR (fewer mutation primitives); Redux Toolkit Query (heavier, brings Redux); hand-written hooks (re-implements caching, retries, invalidation) |
| FE-3 | API client | **Types generated from the OpenAPI document by `openapi-typescript`, runtime calls through `openapi-fetch`**; both pinned exactly; the generated file is committed and CI fails if regeneration changes it | orval (generates React Query hooks; more generated code to review); `@hey-api/openapi-ts` (similar, younger); OpenAPI Generator (Java toolchain, large output). Chosen for the smallest runtime (a thin `fetch` wrapper), types-only generation that is easy to review, and no code executed from the generator at runtime (T7) |
| FE-4 | Routing | **History API router**: the prototype's own 70-line `router.tsx` adapted from `location.hash` to `location.pathname` + `pushState`/`popstate`, keeping its route table and focus management. The reverse proxy serves `index.html` for every non-API, non-asset path | React Router 7 or TanStack Router (more features than 12 routes need; another dependency to pin and review) |
| FE-5 | Real-time updates | **No WebSocket/SSE in the MVP**: refetch on focus, on interval while an item is in a time-sensitive state (§6.4), and after mutations | SSE (adds a long-lived connection type to operate and test; revisit after M1.11 measurements) |
| FE-6 | Client-side computation | Only **estimates and formatting**. The `domain/` settlement port may compute payout previews (D31) labelled as estimates; it never decides validity, status, visibility, scores or boards | — |
| FE-7 | Money in the client | YAP amounts arrive as yip decimal strings ([API §1.3](api.md#13-numbers-and-units)); the client parses them with `BigInt`, formats YAP with up to 6 decimals (trailing zeros trimmed, locale separators), and parses member input ("12,5" / "12.5" YAP) into yip with an exact decimal-string routine that rejects more than 6 decimals. No `Number` or float arithmetic on money anywhere; a lint rule forbids `Number(`/`parseFloat` on yip fields | YAP as JS numbers (inexact above 2⁵³, rounding drift); a decimal library (extra dependency for what `BigInt` does exactly) |
| FE-8 | Wallet screens | Built new in the prototype's visual language (§4.3); blockchain vocabulary only there (§7.1) | linking out to a wallet or explorer for everything (no balance-aware guidance, explorer not available) |

## 2. Reusable vs mock-only code

### 2.1 Reused (copied into `web/`, then adapted)

| Prototype code | Reuse | Adaptation |
|---|---|---|
| `src/screens/*.tsx` (except `Design.tsx`) | **yes**: layout, copy, states, interaction (D28–D34) | replace `useApp().s` reads and `run(action)` calls with the view hooks of §3; delete branches that exist only for the prototype ("Skip to end of window", acting-as hints) |
| `src/ui/components.tsx` (Avatar, CommunityBadge, Pts, SplitBar, Stamp, StatusPill, VisibilityPill, Empty, Skeleton, Seg, Dialog, Toasts, Num) | **yes** | `useName()` and `Who` take names from API payloads instead of the seed; `Avatar` colours from a stable hash of the opaque id; `Pts` becomes `Yap` (yip string in, formatted YAP out, FE-7) |
| `src/ui/format.ts` | **yes** | timestamps become ISO strings from the API; relative times use server-corrected now (§6.5) |
| `src/ui/router.tsx` | **yes** (FE-4) | hash → path; add `replace` for redirects after login |
| `src/i18n/en.ts`, `ru.ts`, `index.ts` | **yes**: dictionaries, `satisfies` completeness check, pseudo-locale for layout tests | add `errors.*` keys for every API error code (§5); remove `proto.*` keys |
| `src/styles.css`, `@fontsource` fonts | **yes** | none expected; fonts stay self-hosted (REQ-N7) |
| `src/domain/pool.ts`, `challenge.ts` | **yes, as client-side estimates only**: payout preview, "they then risk", `TOO_SMALL` pre-check, implied odds | ported from `number` points to `bigint` yip (same integer rules; M0.2 arithmetic is unit-free); the server recomputes everything; the 800 M0.2 reference cases stay as unit tests (scaled to yip) so previews agree with settlement; every number they produce is labelled "estimate" (D31) |
| `src/domain/scoring.ts` | **display helpers only** (tier labels) | boards come from the API ([reputation](reputation.md)); `brier()` float code is not used for any displayed score |
| `e2e/a11y.spec.ts`, `e2e/flows.spec.ts`, `e2e/helpers.ts` | **yes, as the starting point** of the production E2E suites | `onboard`, `actAs`, `tick` replaced by real login per browser context and the test clock (§8, [test strategy](test-strategy.md)) |
| Vitest component tests | **yes** | run against recorded API fixtures (JSON responses validated against the OpenAPI schemas) |

### 2.2 Mock-only (not copied, or deleted during M1.10)

| Prototype code | Why it must go | Replaced by |
|---|---|---|
| `src/state/store.tsx` (whole state in `localStorage`, `run` with simulated latency/failure) | the browser is not a database; one user per device | TanStack Query cache + API |
| `src/state/logic.ts` (`validate`, `reduce`, `advance`, `tallyVote`, `chooseReviewer`, …) as the authority | rules, deadlines and eligibility are server-side ([state machines](domain-state-machines.md)) | API mutations; server errors (§5). Some checks may be mirrored as **form hints only** (e.g. "amount over cap"), never to block a request the server would accept |
| `src/state/seed.ts`, `types.ts` (`AppState`) | fictional data, readable ids | generated API types; E2E seed through a test fixture service |
| Prototype clock (`TICK`, `FINALIZE_NOW`, "Skip to end of window") | time is the database clock (TIME-1) | `server_time` (§6.5); test clock in test deployments only |
| "Acting as" (`ACT_AS`) and `ProtoPanel.tsx` | no authentication | real sessions; per-user browser contexts in E2E |
| UX experiment switches (forecast mode, pool display, receipt detail, hidden-mode name) | D29–D34 defaults are fixed for the MVP | the default branch only; alternatives remain visible in the frozen prototype |
| Mock receipts, FNV digests (`mockHash`), log placeholders | not cryptography | receipts, heads and proofs from the API ([canonical formats](canonical-formats.md)); the browser displays and may verify signatures (§4) |
| Client-side names-hidden aggregates (`hiddenAggregates`, `hiddenBatchCutoff`) and `visibleParticipants` | computing from full data in the browser leaks identities | server returns only the published aggregates ([privacy requirements](privacy-requirements.md)) |
| `selectors.ts` boards, tasks, activity (`forecastBoard`, `economicBoard`, `tasksFor`, `recentActivity`) | server-side rules, privacy filtering | `getForecastingBoard`, `getResultsBoard`, `listMyTasks`, `listCommunityActivity` |
| `looksProhibited` keyword list | intentionally incomplete; client checks are bypassable | server screening (REQ-S1); client may pre-warn using the server's response |
| `screens/Design.tsx` (`#/design`) | visual-direction exploration | not shipped |
| Points economy: allowance on join (`JOIN` posts 1 000 points), per-community balances, "points" copy, `Pts` amounts as plain numbers | **removed by the owner decision of 2026-12-02** (REQ-B1, REQ-B2): the only currency is YAP, one balance per user; mock points stay only in demos and tests | `getYapBalance`, welcome grant (§4.4), YAP copy (§2.3) |
| Free-text `reason` on a prediction (`PLACE`) | **dropped from the MVP**: not in REQ-P1 and not in the API (`placePrediction` has no such field); a free-text field attached to a stake would also need moderation and would be a per-prediction signal in names-hidden markets | market comments (`postComment`) serve the purpose |

### 2.3 Prototype changes needed (points → YAP)

The frozen prototype keeps showing points (it is the accepted M0.4.1 baseline). The copied screens in `web/` change
as follows; the owner reviews the result against D28 together with the new wallet screens:

| Prototype element | Change in `web/` |
|---|---|
| Header balance "1 000 pts" per community (screen 3) | global "Your YAP: 100" from `getYapBalance` (available; locked shown on tap); same value in every community |
| Onboarding / join (flow A: "receive 1 000 points") | join moves no YAP; a one-time welcome-grant notice after the first invitation join (§4.4) |
| Screen 18 "Points history" (per community) | "YAP history" in the wallet (global, `listYapHistory`); community screens link to it |
| Stake inputs, quick amounts, caps ("max 250") | YAP input with up to 6 decimals; defaults from policy (`min_stake` 0.01 YAP, `stake_cap` 25 YAP); quick amounts 0.5 / 1 / 5 YAP |
| Community settings: allowance field | removed; `min_stake`/`stake_cap` edited in YAP |
| Names-hidden pool total "≈ 350 pts" | "≈ 35 YAP" (rounded server-side to 5/10 YAP, PRV-A4) |
| Copy "points have no value" (play-money statements) | replaced by the custody and testnet statements of §7.1 (legal review pending, auth §13) |
| i18n keys `pts`, `points.*`, `allowance.*` | `yap.*`, `wallet.*`; RU/EN reviewed natively |

## 3. Data layer shape

```
web/src/api/schema.d.ts      generated by openapi-typescript (committed, CI-checked)
web/src/api/client.ts        openapi-fetch instance: base URL /api/v1, credentials 'same-origin', CSRF header,
                             Idempotency-Key injection, server_time capture, error normalisation
web/src/api/keys.ts          query-key factory: ['community', cid], ['market', cid, mid], ['boards', cid, kind, season] …
web/src/api/hooks/*.ts       one module per area: useMarket, usePlacePrediction, useAcceptChallenge …
web/src/screens/*.tsx        prototype screens consuming the hooks
```

- Screens never call `fetch` directly and never import generated types into JSX files beyond the view hooks.
- Every mutation hook: generates the `Idempotency-Key` per user intent (§6.2), disables its trigger while pending,
  maps errors (§5), and invalidates the affected keys on success (market, balance, tasks, activity, receipts).
- Response payloads include `server_time`; the client keeps a single clock offset (§6.5).
- Money is a yip decimal string, scores are integers or `{num, den}` pairs in the API; the client formats them and
  never does float arithmetic on money (FE-7).

## 4. Screen and flow mapping

### 4.1 Screens (screen inventory rows 1–20)

Rows follow the [screen inventory](../design/screen-inventory.md). Routes drop the `#`.

| # | Screen | Route | Reads | Writes |
|---|---|---|---|---|
| 1 | Welcome and onboarding | `/welcome`, `/login`, `/login/verify` (new) | `getSession` | `requestEmailLogin`, `consumeLoginLink` / `verifyLoginCode`, `completeSignup` (age confirmation, display name, language, terms on first login) |
| 2 | Invitations and invite landing | `/`, `/i/:code` (the invitation link of [SEC-I1](auth-and-security.md#35-invitation-security)) | `listMyCommunities`, `getInvitationPreview` (name, member count, house rules; no market content, REQ-C3; no YAP or grant advertising, SEC-I3) | `acceptInvitation` (joins; the first invitation join returns `welcome_grant`, §4.4) |
| 3 | Community dashboard | `/c/:cid` | `getCommunity` (header, policy), `getYapBalance` (global balance in the header), `listMyTasks` (community-scoped "Waiting for you"), `listCommunityActivity` | — |
| 4 | Market feed | `/c/:cid` (Markets tab) | `listMarkets` (filters Open, Closing soon, Being resolved, Resolved, Mine; cursor pagination) | — |
| 5 | Market details | `/c/:cid/m/:mid` | `getMarket` (rules and versions, status, deadlines, published pool figures or names-hidden aggregates, own position or own zero-stake forecast, settlement), `listComments`, `listLogEntries?item_id=` (market history) | `postComment`, `editComment`, `deleteComment`, `addClarification`, `reportContent` |
| 6 | Prediction placement and forecast | same | `getMarket` (pool figures for the estimate, `actions`), `getYapBalance` (available) | `quotePrediction` (estimate), `placePrediction` (side, stake in YAP, optional probability), `reviseForecast` (probability or `null`; without a position it records a **zero-stake forecast**, §4.5) |
| 7 | Market creation | `/c/:cid/new-market` | `getCommunity` (policy, members for resolver/reviewer/subject pickers) | `createMarket` (→ `OPEN`, or `PENDING_CONSENT` with a subject) |
| 8 | Challenge creation | `/c/:cid/new-challenge` | `getCommunity`, `listMembers` | `createChallenge` |
| 9 | Challenge acceptance (partial matching) | `/c/:cid/ch/:chid` | `getChallenge` (terms, status, deadlines), `quoteChallengeAcceptance` (`terms` for the chosen `F`) | `acceptChallenge` (`amount` = `F` and the echoed `terms` = `terms_version` + matched stake `A`, optional probability), `declineChallenge`, `withdrawChallenge`, `consentToCancelChallenge` |
| 10 | My predictions and challenges | `/activity` | `listMyPredictions`, `listMyChallenges`, `listMyTasks` (all communities) | — |
| 11 | Market resolution | market page, `CLOSED` | `getMarket` (eligibility flags: `can_propose`) | `proposeResolution` (outcome, evidence ids, optional event time) |
| 12 | Evidence submission | market / challenge page | — | `createEvidenceUpload` (image upload), `addEvidence` (link, note, image id) |
| 13 | Dispute flow | market page, `PROPOSED`/`DISPUTED` | `getMarket` (dispute, decider step, own eligibility, vote state) | `openDispute` (opens or joins), `claimDispute` (admin), `decideDispute`, `castDisputeVote` |
| 14 | Settlement and refunds | market page, `SETTLED` | `getMarket` (settlement kind, reason, void cause, own line, payouts table for `OPEN` visibility only, own "scored / not scored") | — |
| 15 | User profile | `/c/:cid/u/:uid` (community-scoped; the prototype's `/u/:id` showed all communities) | `getMemberProfile` ([reputation §7](reputation.md#7-profiles)) | — |
| 16 | Economic leaderboard | `/c/:cid/boards?kind=results&season=` | `getResultsBoard` | — |
| 17 | Forecasting leaderboard | `/c/:cid/boards?kind=forecasting&season=` | `getForecastingBoard` | — |
| 18 | YAP history (was points history) | `/wallet/history` (global; the old per-community route redirects) | `listYapHistory` (own postings with reasons, links to markets/challenges, transaction ids for deposits and withdrawals), `getYapBalance` | — |
| 19 | Community settings | `/c/:cid/settings` | `getCommunity` (policy with `version`), `listInvitations`, `listMembers` | `updateCommunity` (`If-Match`), `createInvitation`, `revokeInvitation`, `changeMemberRole`, `removeMember`, `transferOwnership`, `closeCommunity`, `leaveCommunity` |
| 20 | Receipts and verification | `/c/:cid/m/:mid/receipt/:rid` (and challenge equivalent) | `listMyReceipts`, `getReceipt`, `getLatestSignedHead`, `listMyInclusionProofs`, `getVerificationKeys` | `requestDataExport` (the export contains the community-log bundle) |

New screens without a prototype counterpart (built in M1.10 in the same visual language, reviewed by the owner):

| Screen | Operations |
|---|---|
| Login: email entry, "check your email", link/code verification, passkey sign-in | `requestEmailLogin`, `previewLoginLink`, `consumeLoginLink`, `verifyLoginCode`, `completeSignup`, `beginPasskeyAuthentication`, `finishPasskeyAuthentication` |
| Public reserve page (§4.3, no login) | `getPublicReserveStatus`, `getLatestPublicReserveReport`, `listPublicReserveReports`, `getPublishedAddresses`, `getVerificationKeys` |
| Wallet screens (§4.3) | `getYapBalance`, `listYapHistory`, `getDepositInstructions`, `rotateDepositCode`, `listWithdrawalAddresses`, `addWithdrawalAddress`, `revokeWithdrawalAddress`, `quoteWithdrawal`, `createWithdrawal`, `listWithdrawals`, `getWithdrawal`, `cancelWithdrawal`, `claimWelcomeGrant`, `getMyBalanceStatement`, `listMyAccountReceipts`, `listReserveReports`, `getLatestReserveReport`, `getChainStatus`, `getPublishedAddresses` |
| Account: display name, email change, language, sessions, passkeys, data export, deletion | `getMe`, `updateMe`, `requestEmailChange`, `confirmEmailChange`, `cancelEmailChange`, `listSessions`, `revokeSession`, `beginPasskeyRegistration`, `finishPasskeyRegistration`, `listPasskeys`, `renamePasskey`, `deletePasskey`, `requestDataExport`, `listExports`, `downloadExport`, `requestAccountDeletion`, `getAccountDeletion`, `updateAccountDeletion`, `cancelAccountDeletion` (account closing flow, §4.7) |
| Subject consent request (REQ-M3) | `getMarket` (status `PENDING_CONSENT`, visible to creator and subject only), `consentToMarket`, `declineMarketConsent` |
| Create community | `createCommunity` |
| Notifications list | `listNotifications`, `markNotificationsRead` |
| Report dialog (REQ-S2) | `reportContent` |
| Challenge outcome response and decider nomination (REQ-H5, D22) | `proposeChallengeOutcome`, `confirmChallengeOutcome`, `disputeChallengeOutcome`, `nominateChallengeDecider`, `decideChallenge` |
| Staff console (moderation queue, review requests, withdrawal reviews, suspense deposits, grant budget, reconciliation, freeze/unfreeze) — minimal, staff-only, passkey step-up | `staffListReviewRequests`, `staffDecideReviewRequest`, `staffListWithdrawalReviews`, `staffApproveWithdrawal`, `staffRejectWithdrawal`, `staffListSuspenseDeposits`, `staffAttributeDeposit`, `staffReturnDeposit`, `staffGetGrantBudget`, `staffGetReconciliation`, `staffFreezeWallet`, `staffUnfreezeWallet`, the moderation operations; rules in [auth and security](auth-and-security.md) |
| Not found / no access (identical), maintenance, settlement frozen banner, chain-delay and withdrawals-paused banners (§4.6) | `getChainStatus` |

### 4.2 Flows A–I

Flows A–I are the owner's flows; J–L are added by the YapChain-first realignment (the heading keeps its anchor for
other documents).

| Flow | Operations in order (happy path) | Notes |
|---|---|---|
| A. Join and receive the welcome grant | `getInvitationPreview` → (login if needed) → `acceptInvitation` (→ `welcome_grant`) → `getCommunity`, `getYapBalance` | the member arrives by opening an invitation link `/i/<code>` received from another member (SEC-I1). Invitations are bearer codes, not addressed to accounts, so there is no list of "my invitations": the home screen lists only the member's communities. Joining moves no YAP (REQ-C4); the first invitation join decides the one grant per user (100 YAP by default, REQ-W5); later joins show nothing |
| B. Market end to end | `createMarket` → `placePrediction` (two users) → *time passes* (`MARKET_CLOSED` by `advance`) → `proposeResolution` (with `addEvidence`) → *window ends* → `getMarket` shows `SETTLED` → `listMyReceipts` | no "skip to end" in production; E2E uses the test clock |
| C. Partial challenge acceptance | `getChallenge` → `quoteChallengeAcceptance` → `acceptChallenge` with `F < c` (echo `terms`) → *close* → `proposeChallengeOutcome` → `confirmChallengeOutcome` | `TERMS_CHANGED` → refetch, re-confirm |
| D. One-sided refund | `placePrediction` (one side only) → close → `proposeResolution` → window ends → settlement `ONE_SIDED_REFUND`, forecasts scored | copy from X5 kept |
| E. Cancel an invalid market | `cancelMarket` (creator before first prediction, or admin without position, with reason) → `SETTLED`/`EVENT_VOID` | no scores |
| F. Dispute | `openDispute` (a second participant joins with the same operation) → decider: `decideDispute` (named reviewer or claimed admin, `claimDispute`) or `castDisputeVote` → `SETTLED` | F2: no eligible decider → `NO_ELIGIBLE_REVIEWER` void |
| G. Leaderboards | `getResultsBoard`, `getForecastingBoard` (season selector) | [reputation](reputation.md) |
| H. Receipt | `listMyReceipts` → `getReceipt` → optional `listMyInclusionProofs`, `getLatestSignedHead`, `getVerificationKeys` | concise by default (D33); technical details show real hashes and signature status |
| I. Names-hidden market | `createMarket` with `NAMES_HIDDEN` (server rejects in communities < 4 members) → `getMarket` returns only published aggregates (≥ 3 predictors, rounded, batched) → pseudonymous comments | the client never receives other members' identities for this market; E2E asserts it on the wire (§8) |
| J. Add YAP (deposit) | `getDepositInstructions` → member sends a `Transfer` with the code as memo from their wallet → `getYapBalance` / `listYapHistory` (polling, §6.4) shows "arrived" | YapBet sees nothing before a final block (DEP-1); E2E uses the localnet/testnet harness wallet |
| K. Withdraw YAP | `listWithdrawalAddresses` (→ `addWithdrawalAddress`, step-up) → `quoteWithdrawal` → confirm → `createWithdrawal` (step-up, echo `fee`) → `getWithdrawal` until `FINAL` | `FEE_CHANGED` → re-quote and re-confirm; `COOLING_OFF` shows the end time and a cancel button |
| L. Zero-stake forecast | `getMarket` (`actions` contains `FORECAST`) → `reviseForecast` → `getForecastingBoard` after settlement | no YAP moves; the member is then not eligible to review or vote in this market |

### 4.3 Wallet screens

Route group `/wallet` (global, not community-scoped), reachable from the balance in every header. This is the only
place where YapChain words appear (§7.1). Every screen shows the custody statement once, above the fold.

| Screen | Route | Reads | Writes | Content and states |
|---|---|---|---|---|
| Balance | `/wallet` | `getYapBalance`, `getChainStatus` | — | available (large), locked in predictions and challenges, deposits arriving, withdrawals in progress, total held by YapBet; welcome-grant line; links to Add YAP, Withdraw, History, Reserve report; chain-delay banner (§4.6) |
| Add YAP | `/wallet/add` | `getDepositInstructions`, `getChainStatus`, `getPublishedAddresses` (the client checks that `reserve_address` is in the signed publication before showing it; mismatch → error, no address shown) | `rotateDepositCode` (confirm dialog: "Your old code keeps working for 30 days") | network name and `chain_id` ("YapChain test network"); reserve address with **copy** button and a QR code rendered locally (no third-party service); **deposit code** with copy button and the warning "Without this code we cannot tell the YAP is yours"; minimum 0.01 YAP; network fee 0.001 YAP paid by your wallet; two instruction tabs: **YapChain CLI** (`cli_example`, copyable) and **YapWallet** ("when available": field-by-field — recipient, amount, memo = code); after sending: "We add YAP once the network has finalised it, usually within a minute"; a link to the history. Never asks for a key, keystore, mnemonic or signed transaction |
| History | `/wallet/history` | `listYapHistory`, `listMyAccountReceipts` (signed deposit, grant and withdrawal receipts, opened from an entry like community receipts, D33) | — | newest first; reason labels in plain words ("Added from your wallet", "Welcome grant", "Prediction", "Payout", "Refund", "Sent to your wallet", "Returned"); transaction id (shortened, copyable) for deposits and withdrawals; explorer link only if `explorer_url`/configured (`target=_blank`, interstitial of SEC-X3) |
| Withdrawal addresses | `/wallet/addresses` | `listWithdrawalAddresses` | `addWithdrawalAddress` (step-up), `revokeWithdrawalAddress` | list with status "Confirmed by a deposit" (`VERIFIED`) / "Not yet confirmed" (`UNVERIFIED`) / revoked; `cooling_off_until` as "usable from …"; add form: paste address (`tyap1…`), optional label, inline `ADDRESS_INVALID` reasons ("This is not a YapChain test-network address", "Check for typos — the checksum does not match", "This is a YapBet address"); after add: "We sent you an email. New addresses can be used after 24 hours unless you first add YAP from them." Revoke: "Waiting withdrawals to this address will be cancelled" |
| Withdraw | `/wallet/withdraw` | `getYapBalance`, `listWithdrawalAddresses`, `quoteWithdrawal` (debounced 500 ms, on amount/address change) | `createWithdrawal` | address picker (verified first); amount in YAP with "Max"; **fee preview** labelled "estimate until sent": network fee 0.001 YAP, plus "1 YAP one-time fee to create this address on the network" when `account_creation_fee > 0`; "You will receive" = `net_amount`; limit line (`remaining` of `daily_limit`); notices for cooling-off ("will be sent after …") and review ("checked by YapBet staff before sending"); confirm → step-up dialog → retry with the same `Idempotency-Key`; `FEE_CHANGED` → show the new fee and ask again |
| Withdrawal status | `/wallet/withdrawals/:wid` | `getWithdrawal` (polling §6.4) | `cancelWithdrawal` (any non-final state; `200` → cancelled, `202` → "Cancelling — waiting for proof that the transaction did not go through") | stepper **Requested → (Waiting 24 h) → Approved → Sent → Confirmed** mapped from `REQUESTED`, `COOLING_OFF`, `APPROVED`, `SENT`, `FINAL`; `CANCEL_PENDING_PROOF` shows "Cancelling" with the amount still locked and no cancel button; `FINAL` with `cancel_reason` shows "Your cancellation came too late: the YAP was sent"; `REJECTED` with `end_reason` in plain words ("You cancelled", "Not approved by YapBet", "Address removed", "The network fee rose above YapBet's limit" for `FEE_INCREASED`), amount returned; transaction id (`yap_tx_id`, with `cometbft_tx_hash` under "technical details" for explorers) from `SENT`; "View on explorer" **only when available** (`explorer_url` ≠ `null`); `delay` banner ("Waiting for the network", "Withdrawals are paused", "Topping up the YapBet reserve", "Being checked by staff"); "Sent" never shows as "Confirmed" until `FINAL` |
| Reserve report and my statement | `/wallet/reserve` | `getLatestReserveReport`, `listReserveReports`, `getMyBalanceStatement`, `getPublicReserveStatus` | — | reserve addresses and balances at a height; two liability totals ("owed to members", "unassigned deposits") and operator-owned amounts; latest reconciliation result and time; "Your balance is included" with the statement's signature status (verified in the browser with the published key, like receipts); the sentence "This is YapBet's own signed statement, not an independent proof that YapBet can pay everyone" (REQ-W8, PRV-Y14); no other member's balance; below the member cohort minimum (`404`): "Reserve reports start when at least 5 members hold YAP" with the reconciliation status only (PRV-Y13a) |
| **Public Reserve page** (no login) | `/reserve` (public route, also linked from the login page footer) | `getPublicReserveStatus`, `getLatestPublicReserveReport`, `listPublicReserveReports` (history, paginated), `getPublishedAddresses`, `getVerificationKeys` | — | network name, `chain_id` and genesis hash; the published reserve addresses from the signed `yapbet.addresses/1` record (signature checked in the browser); latest reconciliation as **"Checked: matches"** (`PASS`), **"Not checked this time"** (`INCONCLUSIVE`, with the last match time), **"Mismatch: less on the network than recorded"** (`SHORTFALL`), **"Mismatch: more on the network than recorded"** (`SURPLUS`) with the block height and time observed; the latest public report (reserve, "owed to members", "unassigned deposits", operator-owned amounts, operator equity — negative shown as "declared shortfall"), its record hash, signature status and the `prev_report_hash` chain; the latest anchor reference (transaction id, block, time); the label **"YapBet's own signed statement — not an independent proof of solvency. It cannot show that every liability is listed."** on every figure block; no member data, no login prompt over the content. If no report is public yet: "Reserve reports are published once at least 10 members hold YAP" plus status and addresses. No session cookie is sent (`credentials: 'omit'`), so the page is cacheable and identical for everyone |

The public Reserve page `/reserve` is the one screen outside `/wallet` that uses YapChain words; it follows the
wallet copy rules (§7.1) and needs no session.

Before the first withdrawal the screen shows the wallet-backup reminder of YapChain-first §4.5 ("If you lose your
wallet key, YAP in that wallet is lost. YAP kept in YapBet stays recoverable through your email").

### 4.4 Onboarding with the welcome grant

| Step | Screen behaviour |
|---|---|
| Invitation preview | community name, member count, house rules; nothing about YAP or a grant (SEC-I3) |
| After the first `acceptInvitation` | `welcome_grant.status = CREDITED` → one-time card "Your YAP: 100 — a welcome grant to start predicting" with the custody sentence and a "What is YAP?" sheet (testnet YAP, no money value, can be sent to your own wallet); `REFUSED` → "Welcome grants are paused right now" (`BUDGET_EXHAUSTED`, `DAILY_CAP`, `PAUSED`: "We will let you claim it later", button `claimWelcomeGrant` when `claimable`) or no card (`NOT_ELIGIBLE` and caps: neutral copy, no blame on the inviter) |
| Without YAP | the member can still make zero-stake forecasts (§4.5) and add YAP from a wallet (§4.3) |
| Later joins | nothing about YAP (joining never moves YAP, REQ-C4) |

### 4.5 Zero-stake forecast UI

- On the market page the forecast control ("Your forecast: 1–99 %") is shown when `actions` contains `FORECAST` or
  `REVISE_FORECAST`; it is independent of the stake form. Without a position the confirmation says "No YAP is
  used. Your forecast counts on the forecasting board. You will not be able to review or vote on this market's
  outcome" (eligibility rule, PRV-ZF7).
- After saving, the market shows "Your forecast: 62 % (no stake)" from `my_zero_stake_forecast`; a later
  prediction turns it into an ordinary position and the forecast continues.
- Errors: `RESOLVER_CANNOT_PREDICT`, `SUBJECT_CANNOT_PREDICT`, `NOT_ELIGIBLE`, `MARKET_CLOSED` as for predictions;
  `null` for a first forecast is not offered by the UI.
- `INFLUENCE_DECLARATION_CONFLICT` (predictions and forecasts; only the market's creator): "Your declaration on this
  market is changed in the declaration panel, not with a prediction"; the UI offers `setMyInfluenceDeclaration`.
- Boards show "k of n forecasts without a stake" (`stake_free_n`, [reputation](reputation.md)).
- Names-hidden markets: the member's own forecast only; aggregates never mention forecasters separately.

### 4.6 Chain delay and pause states

| Condition (from `getChainStatus`, `Withdrawal.delay`, `WalletOverview.chain_delayed`) | UI |
|---|---|
| `stalled` or `!node_reachable` | wallet banner "The YapChain network is slow right now. Deposits and withdrawals will continue automatically; predictions are not affected" (REQ-N12); deposits stay "on its way" only in the copy, never as a balance change |
| `withdrawals.paused` (`WITHDRAWALS_PAUSED`) | Withdraw button disabled with "Withdrawals are paused while YapBet checks its records" (reason-specific text); waiting withdrawals show the same banner; cancel stays available |
| `withdrawals.queued` / `delay = HOT_RESERVE_REFILL` | "Your withdrawal is queued and will be sent automatically" |
| `CHAIN_UNAVAILABLE` on quote/create | "We cannot reach the network to calculate the fee. Try again in a minute"; no withdrawal is created |
| Everything else (markets, challenges, settlement) | unaffected; no chain banner outside the wallet screens unless the member opens the balance |

### 4.7 Account closing and deletion

Route `/account/delete` (account screen). Copy never says "forfeit" or "lose" before the member opens the last option.

| Step | Screen behaviour | Operations |
|---|---|---|
| 1. Explain | what happens: participation stops; open predictions and accepted challenges finish normally; open challenge offers are withdrawn; withdrawals in progress complete; YAP can be withdrawn, the last withdrawal is free; personal data is erased 7 days after everything is settled; what stays (community records as "Deleted member", financial records per law, the public chain forever, PRV-Y15); owned communities and who receives them (PRV-DL3) | `getYapBalance`, `getMe` |
| 2. Confirm | email confirmation field, optional "also erase my comment texts", step-up dialog | `requestAccountDeletion` (default `remainder_handling = WITHDRAW`) |
| 3. Closing dashboard | shown while `status = CLOSING` (banner on every screen: "Your account is closing"): checklist from `AccountDeletion.closing` — "Open predictions: n (they settle normally)", "Accepted challenges: n", "Withdrawals in progress", "YAP available: x" with **"Withdraw everything — free"** (opens Withdraw with the full amount; the quote shows "Network fee paid by YapBet" from `fees.operator_paid_fee`); progress text "Your data will be deleted 7 days after the last item is settled and your YAP is out"; **Cancel closing** | `getAccountDeletion`, `quoteWithdrawal`, `createWithdrawal`, `cancelAccountDeletion` |
| 4. No wallet? | collapsed section "I can't withdraw": first **Keep it claimable** — "Your YAP stays recorded. Save this claim code; with it, or by signing in with the same email, you can ask for it later" (code shown once, copy button, confirmation "I saved the code"); then, only after that option is shown, **Give up my remaining YAP** — shows the exact amount, states that it cannot be undone by YapBet, that YapBet will hold it and not use it while the legal question is open, and requires a checkbox and step-up | `updateAccountDeletion` (`KEEP_CLAIMABLE`, or `FORFEIT` + `forfeit_acknowledged`) |
| 5. Grace period | after all is settled: email "Your account will be deleted on …"; a login shows only the date, **Cancel deletion** and log out | `getAccountDeletion`, `cancelAccountDeletion` |

### 4.8 Held submissions and review decisions

`listMyReviewRequests` gives the submitter's own held submissions (D79). The decision is private to the submitter and
shows only author-facing reasons (owner decision 5 of the M1.6 acceptance); the UI never shows, and the API never
returns, the staff note, the deciding staff member, the matched screening categories or terms, or reporter identities.

| `status` | Copy |
|---|---|
| `PENDING` | "Waiting for review. A moderator will look at it within 72 hours." |
| `APPROVED` | "Approved" with a link to `created_item` (a market about a member still waits for the member's consent) |
| `REJECTED` | "Not approved" + the title of `rejection_category` from the prohibited-category list ([auth §11.1](auth-and-security.md#111-prohibited-categories-regardless-of-consent)) when present + `author_message` as written when present |
| `EXPIRED` | "Nobody reviewed it in time. You can submit it again." |
| `APPROVAL_FAILED` | "It was approved, but it no longer meets the creation rules:" + the text for `approval_failure` below; "Edit and submit it again." |

| `approval_failure` | Text |
|---|---|
| `TIMES_NO_LONGER_VALID` | "The closing or resolution time is no longer valid. Choose new times." |
| `ROLE_NOT_AVAILABLE` | "A member you named as resolver, reviewer or subject can no longer take that role." |
| `COMMUNITY_RULES_CHANGED` | "The community's rules changed (it may be closed, too small, or no longer allow this kind of market)." |
| `SUBMITTER_NOT_ELIGIBLE` | "You can no longer create markets in this community right now." |
| `CONTENT_NOT_ALLOWED` | "The text is not allowed under the current topic rules." |
| `NO_LONGER_VALID` | "The submission no longer meets the creation rules." |

The staff console (`staffDecideReviewRequest`) separates the internal **staff note** (required; audit log only) from
the author-facing **category** and **message to the author** (a rejection needs at least one), and labels the
message field "Shown to the author".

### 4.9 Challenge rules shown to participants

Shown on the challenge creation and acceptance confirmation and behind "How challenges work" on every challenge page
(RU/EN; plain words, no internal codes). The rules follow the M1.7 lifecycle (D88, D89, D92, D103).

1. **Stakes.** The proposer locks their stake when creating the challenge. If the opponent accepts less than the full
   amount asked, the proposer's stake shrinks in proportion and the rest is returned at once.
2. **Before acceptance** the opponent can decline and the proposer can withdraw; an unanswered challenge expires at its
   deadline. Every one of these returns the proposer's stake in full.
3. **Cancelling together.** Before the close both sides can agree to cancel; everyone gets their stake back. While
   YapBet has paused settlements for a reserve check, cancelling is not possible; try again after the pause.
4. **After the close** either side proposes the outcome with evidence. The other side confirms or disagrees within the
   dispute window; silence counts as confirmation.
5. **No proposal.** If nobody proposes an outcome within 14 days after the close, the challenge is void and everyone
   gets their stake back.
6. **Disagreement.** If an arbiter was agreed when the challenge was accepted, the arbiter decides within 72 hours.
   Without an arbiter, the two sides have 48 hours to name the **same** eligible member (anyone active in the
   community except the two of you); that member then decides within 72 hours. If the two sides do not name the same
   member in time, or the arbiter or the chosen member does not decide in time, the challenge is void and everyone gets
   their stake back. **An arbiter may decline.** The arbiter who was agreed can decline to decide, as long as they have
   not decided and their 72 hours have not run out. Both sides are told, and the challenge then continues as one without
   an arbiter: you have 48 hours from the refusal to name the same eligible member (the arbiter who declined cannot be
   chosen), otherwise the challenge is void and everyone gets their stake back. Nothing is lost or locked by a refusal,
   and the whole path never takes longer than 72 + 48 + 72 hours after the disagreement. A refusal is recorded in
   YapBet's restricted audit log, not in the community's public record, so someone checking only the public record sees
   that the challenge was voided but not that an arbiter declined first. The community does not vote on a challenge.
7. **Pauses.** If YapBet pauses settlements for a reserve check, deadlines keep running, but no money moves until the
   pause ends. If the arbiter's 72 hours run out during a pause, the arbiter can no longer decide; when the pause ends,
   the challenge is settled as void and everyone gets back exactly their stake. Nothing is lost through a pause.
8. **Fees.** YapBet takes nothing: the winner receives both stakes; a void returns each stake.
9. **Nobody at YapBet picks the winner.** The operator and the moderators never decide who wins a challenge. If a
   challenge has to be removed (it breaks the rules) or the community is closed, the challenge is voided and every stake
   goes back exactly as it was locked: the proposer gets their stake back and so does the opponent. Removal and closure
   can only void and refund; they can never give one side the other side's stake. When YapBet closes a community, every
   open market and challenge in it is voided one by one and refunded; this can take a little while (and waits during a
   settlement pause), and the closure is only reported as finished when nothing is left to refund.

### 4.10 Market resolution and disputes shown to participants

Shown behind "How resolving works" on every market page (RU/EN; plain words, no internal codes). The rules follow the
M1.8 lifecycle (D107, D114; state machines §3 and §6.2).

1. **Who resolves.** The market names a resolver. After the market closes the resolver proposes the outcome (YES, NO or
   INVALID) with evidence: links or short notes. YapBet never fetches the links; it shows them as plain text for you to
   open at your own risk. If the resolver does not propose in time, an administrator of the community may do it after a
   grace period (72 hours after the "resolve by" time).
2. **If nobody resolves.** If there is still no proposal 144 hours after the "resolve by" time, the market is void and
   every member gets exactly their stake back. A resolver who disappears cannot keep anyone's YAP.
3. **Disputing.** After a proposal there is a dispute window (set when the market was created). If you hold a position
   in the market you may dispute the proposal during the window by naming what is wrong; other participants can join the
   dispute. The proposer cannot dispute their own proposal. If nobody disputes, the proposal stands when the window ends.
4. **Who decides a dispute.** If the market names a reviewer who is eligible, the reviewer decides within 72 hours
   (confirm, change the outcome, or declare it INVALID). If the market has no eligible reviewer, or the reviewer does
   not decide in time, the members of the community who have **no stake and no forecast in this market** vote for 48
   hours (YES, NO or INVALID). Votes stay hidden until the vote ends. The outcome with the most votes wins; a tie or no
   votes means INVALID. If fewer than two members are eligible to vote, the market is void.
5. **What INVALID and void mean.** Every stake is returned exactly; nobody wins or loses and nothing is scored. YapBet
   takes no fee.
6. **Hidden-name markets.** Disputes show claimants by their market pseudonym; after a vote you see the tally, never who
   voted for what.
7. **Pauses.** If YapBet pauses settlements for a reserve check, deadlines keep running, but no money moves until the
   pause ends; the market then settles exactly as it would have without the pause. Opening a dispute and voting still
   work during a pause.
8. **Nobody at YapBet picks an outcome.** Moderators and the operator can remove a market that breaks the rules, and
   closing a community voids what is still open (market by market, and not finished while a settlement pause is on);
   both only void and refund every stake exactly. They never choose who wins.

## 5. Errors

Errors are RFC 9457 problem objects (`application/problem+json`) with the members `type`, `title`, `status`,
`code`, `detail`, `instance`, `request_id`, `server_time`, `params` and, for `VALIDATION_FAILED` only, `errors[]`
(`{pointer, code, message}`) ([API §3](api.md#3-error-model)). `detail` is English for logs and support and is
**never shown**. The client branches on `code` only and maps it to a dictionary key `errors.<CODE>` in EN and RU,
interpolating `params` (e.g. `min_stake`, `stake_cap`, `max_additional_stake`, `available`). Unknown codes fall back
to `errors.UNKNOWN` showing the `request_id`. A CI test fails if an error code in the OpenAPI document has no EN or
RU string (T-API-06).

Mapping of the [API error codes](api.md#33-error-codes) to the prototype's existing copy (new keys in italics; codes
not listed get their own new key with generic behaviour):

| API code | Prototype key reused | UI behaviour |
|---|---|---|
| `MARKET_CLOSED` | `errors.CLOSED` | refetch market; panel switches to the closed state |
| `OTHER_SIDE` | `errors.OTHER_SIDE` | keep form; offer "add to your side" |
| `INSUFFICIENT_BALANCE` | `errors.INSUFFICIENT` | refetch balance; on stake forms offer "Add YAP" (link to `/wallet/add`) |
| `BELOW_MIN_STAKE` / `OVER_STAKE_CAP` | `errors.BELOW_MIN` / `errors.OVER_CAP` | show the limit from `params` (`min_stake`, `stake_cap`, `max_additional_stake`) |
| `NAMES_HIDDEN_NEEDS_4_MEMBERS` | `errors.HIDDEN_NEEDS_4` | inline |
| `PROHIBITED_TOPIC` | `errors.PROHIBITED_TOPIC` | inline, with the category list link (`params.categories`) |
| `NOT_ELIGIBLE` | `errors.NOT_ELIGIBLE` | refetch item (eligibility may have changed) |
| `NOT_PARTICIPANT`, `RESOLVER_CANNOT_PREDICT`, `SUBJECT_CANNOT_PREDICT` | *`errors.NOT_PARTICIPANT`*, *`errors.RESOLVER_CANNOT_PREDICT`*, *`errors.SUBJECT_CANNOT_PREDICT`* | inline; the action is hidden after a refetch |
| `TOO_SMALL` | `errors.TOO_SMALL` | inline on the amount |
| `CHALLENGE_EXPIRED` | `errors.EXPIRED` | refetch challenge |
| `DISPUTE_WINDOW_CLOSED` | `errors.WINDOW_OVER` | refetch market (it may have settled) |
| `ALREADY_CLAIMANT` | `errors.ALREADY_DISPUTED` | refetch dispute |
| `INVALID_STATE` | `errors.NOT_OPEN` | refetch item, explain "someone acted first" |
| `TERMS_CHANGED` | *`errors.TERMS_CHANGED`* | refetch challenge (or invitation preview), show new terms, require a new confirmation (new key) |
| `VERSION_CONFLICT` | *`errors.VERSION_CONFLICT`* | refetch the community, show what changed, let the admin re-apply |
| `IDEMPOTENCY_KEY_REUSED` | *`errors.IDEMPOTENCY_KEY_REUSED`* | client bug: discard the key, ask the user to review and confirm again; reported to logs with `request_id` |
| `VALIDATION_FAILED` | per entry of `errors[]`, by `pointer` and field `code`: `errors.MISSING_FIELDS` (`REQUIRED`), `errors.BAD_DATES` (`TOO_EARLY`/`TOO_LATE` on a date), `errors.BAD_AMOUNT`, `errors.BAD_PROBABILITY` (`OUT_OF_RANGE` on `/probability`), `errors.EVIDENCE_REQUIRED` (`REQUIRED` on `/evidence`), `errors.SAME_PARTY` | inline per field |
| `NOT_AUTHENTICATED` | *`errors.SESSION_EXPIRED`* | §6.3 |
| `STEP_UP_REQUIRED` | *`errors.STEP_UP_REQUIRED`* | run the step-up dialog, then retry with the **same** `Idempotency-Key` ([API §2](api.md#2-authentication-sessions-and-csrf)) |
| `FORBIDDEN` | `errors.NOT_ADMIN` | — |
| `NOT_FOUND` | *`errors.NOT_FOUND`* (replaces `errors.NOT_MEMBER`) | "not found or no access" page (one text for both, privacy) |
| `RATE_LIMITED` | *`errors.RATE_LIMITED`* | show `Retry-After` (`params.retry_after_seconds`); no automatic retry |
| `SETTLEMENT_FROZEN` / `MAINTENANCE` | *`errors.SETTLEMENT_FROZEN`*, *`errors.MAINTENANCE`* | banner; actions disabled; reads continue |
| `RESERVE_FROZEN` | *`errors.RESERVE_FROZEN`* | banner "New predictions and challenges are paused while YapBet checks its reserve. Your YAP and deposits are not affected"; stake forms disabled; zero-stake forecasts stay available; no automatic retry |
| `WITHDRAWAL_ALREADY_FINAL` | *`errors.WITHDRAWAL_ALREADY_FINAL`* | refetch the withdrawal; "Too late to cancel: the YAP was already sent" |
| `ADDRESS_INVALID` | *`errors.ADDRESS_INVALID.<reason>`* | inline on the address field |
| `ADDRESS_ALREADY_REGISTERED` | *`errors.ADDRESS_ALREADY_REGISTERED`* | inline; highlight the existing entry |
| `FEE_CHANGED` | *`errors.FEE_CHANGED`* | refetch the quote, show the new fee, require a new confirmation (new key) |
| `WITHDRAWAL_BELOW_FEE` / `WITHDRAWAL_LIMIT_EXCEEDED` | *`errors.WITHDRAWAL_BELOW_FEE`*, *`errors.WITHDRAWAL_LIMIT_EXCEEDED`* | inline on the amount with `params.fee` / `params.remaining` |
| `WITHDRAWALS_PAUSED` / `CHAIN_UNAVAILABLE` | *`errors.WITHDRAWALS_PAUSED`*, *`errors.CHAIN_UNAVAILABLE`* | banner (§4.6); no automatic retry |
| `GRANT_UNAVAILABLE` | *`errors.GRANT_UNAVAILABLE.<reason>`* | neutral copy (§4.4) |
| `ACCOUNT_DELETION_PENDING` | *`errors.ACCOUNT_DELETION_PENDING.<phase>`* | `CLOSING`: "Your account is closing — new predictions, challenges and deposits are switched off" with a link to the closing screen (§4.7); `GRACE`: the grace-period screen |
| network error, timeout, 502/504, `INTERNAL_ERROR`, `SERVICE_UNAVAILABLE` | `errors.SIMULATED_FAILURE` rewritten as *`errors.NETWORK`* | §6.1 |

## 6. Behaviour under failure and concurrency

### 6.1 Loading and network failures

| Situation | Behaviour |
|---|---|
| First load of a screen | `Skeleton` blocks (existing component) in the shape of the content; no spinner-only pages |
| Background refetch | keep showing cached data; no skeleton; a quiet "updated" timestamp where relevant |
| Query failure | inline error card with "Try again"; cached data, if any, stays visible and is marked stale |
| Mutation network failure / timeout / 502–504 / `INTERNAL_ERROR` / `SERVICE_UNAVAILABLE` | automatic retry up to **2** times (1 s, 3 s) with the **same `Idempotency-Key`**; then the message "We could not confirm whether this was saved" with "Check again" (re-sends the same key; the server returns the stored response if the first attempt was applied) |
| Mutation 4xx | no retry; mapped error (§5) |
| Offline (`navigator.onLine === false`) | banner; mutations not sent; drafts kept |

### 6.2 Duplicate submissions and idempotency

- The key (UUIDv4 from `crypto.randomUUID()`) is created when the member presses the **confirm** button for an
  intent and kept until success, a 4xx other than a network-class error, or a change of any field of the form (a
  changed form is a new intent).
- The trigger is disabled (`aria-disabled`, label "Saving…") while the request is pending; double-click and
  Enter-repeat cannot send a second intent.
- Two tabs placing different predictions use different keys and both may succeed (state machines §8.2); the
  second tab's view is refreshed by invalidation and focus refetch.

### 6.3 Session expiration

1. Any `401 NOT_AUTHENTICATED` stops the mutation, stores the draft (form fields, route, idempotency key) in
   `sessionStorage` (never tokens, never other members' data), and navigates to `/login?return=<path>`.
2. After login the route is restored and the draft refilled. **Nothing is re-submitted automatically**; the member
   confirms again, which re-uses the stored key, so a request that was in fact applied is not applied twice.
3. Drafts expire after 24 h (the server's key retention) and are cleared on logout.
4. Session cookies are HttpOnly; the client never reads them ([auth and security](auth-and-security.md)).

### 6.4 Concurrent updates and freshness

| Trigger | Action |
|---|---|
| `VERSION_CONFLICT`, `TERMS_CHANGED`, `MARKET_CLOSED`, `INVALID_STATE`, `DISPUTE_WINDOW_CLOSED`, `CHALLENGE_EXPIRED`, `NOT_ELIGIBLE` | refetch the item, then show the explanation next to the new state; never silently re-apply |
| Successful mutation | invalidate the item, own balance, tasks, activity, receipts |
| Window focus / reconnect | refetch active queries |
| Item in `OPEN` (within 1 h of close), `PROPOSED`, `DISPUTED`, challenge `OPEN` | refetch every 30 s while the page is visible |
| Item reaches a deadline on the corrected clock | refetch once (the server applies the transition lazily on read) |
| Add YAP screen open; withdrawal in `APPROVED`/`SENT`; wallet with `pending_deposits > 0` | refetch `getYapBalance` / `getWithdrawal` every 10 s while visible (60 s while `stalled`) |
| Withdrawal in `COOLING_OFF` | refetch at `cooling_off_until` on the corrected clock |

Prediction confirmation does not echo the pool (state machines §9.3): the estimate shown may differ from the final
payout, and the copy says so (D31).

`quotePrediction` with `basis: NONE` shows no payout figure. The screen still shows the member's own stake, the maximum
possible loss (`amount_at_risk`) and the market's payout rules, with a reason-specific line: `INSUFFICIENT_DATA`
(names hidden, the published rounded share of the chosen side is 0 % or 100 %) → "Insufficient data for a payout
estimate."; `AGGREGATES_NOT_SHOWN` → "Pool figures are not shown yet."; `NO_OPPOSING_STAKE` → "Nobody has predicted
the other side yet; a one-sided pool is refunded." The client never substitutes its own share or multiplier.

### 6.5 Countdowns from `server_time`

- Each response carries `server_time`. The client keeps `offset = server_time − Date.now()` from the most recent
  response (smoothed: ignore samples with a round trip over 2 s) and computes `now = Date.now() + offset`.
- Countdowns, "closes in", "dispute until" and deadline-based enabling use the corrected `now`. At zero the UI shows
  "closing…" and refetches; the server response decides (TIME-1, TIME-6). A device with a wrong clock therefore shows
  correct countdowns.
- Absolute times are shown in the device's time zone with the zone abbreviation; tooltips show UTC.

## 7. Accessibility, localisation, mobile

| Topic | Rule |
|---|---|
| Automated accessibility | the M0.4.1 axe suite (WCAG 2.0/2.1 A/AA, light and dark), keyboard-only prediction, reduced motion, focus to `#main` on navigation are ported to the production E2E suite and stay **blocking in CI** |
| New states | loading skeletons have `aria-busy`; errors use `role="alert"` (inline) or the existing toast region (`aria-live="polite"`); disabled triggers keep their accessible name |
| Manual | before the alpha (M1.12): keyboard pass on all screens; screen-reader passes with NVDA + Firefox (Windows) and VoiceOver + Safari (iOS) on flows A, B, C, F, H, J, K; findings fixed or recorded as known issues (REQ-N5). The prototype had none (M0.4.1 report §3) |
| Languages | EN and RU dictionaries reused; `ru` stays type-checked against `en`; a missing key fails the build |
| Server text | the API returns codes and parameters, not UI sentences; member-written content (questions, comments) is shown as written, never machine-translated |
| Emails | rendered **server-side** in the recipient's language (`user.language`), from templates reviewed together with the UI copy; links point to path routes |
| Number and date format | `Intl` with the UI language for dates and Brier values (3 decimals, locale separator); YAP from yip strings by the exact formatter of FE-7 with locale grouping and decimal separator (never via `Intl.NumberFormat` on a float) |
| Copy review | native RU review and legal review of YAP, custody and testnet statements before the alpha (prototype copy was not reviewed; legal items in [auth §13](auth-and-security.md#13-technical-requirements-vs-unresolved-legal-requirements)) |
| Mobile | M0.4.1 rules kept: layouts from 360 px; sticky primary action above the tab bar without covering content; rules collapsible above the form; no horizontal overflow in EN/RU/pseudo-locale; the 360/390/430 px checks of `a11y.spec.ts` are kept |
| Browsers | Chromium, Firefox and WebKit in CI E2E (the prototype tested Chromium only); one manual pass on a real iOS and Android phone before the alpha |
| Third parties | none: no analytics, trackers, CDNs or remote fonts (REQ-N7); strict CSP from [auth and security](auth-and-security.md) |

### 7.1 Copy rules (YAP and wallet)

| Rule | Statement |
|---|---|
| CP-1 | Outside the wallet screens (§4.3) no blockchain vocabulary: no "address", "transaction", "fee", "gas", "block", "chain", "token", "on-chain", "wallet connect". Use "YAP", "Your YAP", "Add YAP", "Send to your wallet", "locked in predictions" (REQ-B7). |
| CP-2 | On wallet screens each technical word appears with a plain explanation the first time ("address — where your wallet receives YAP", "network fee — paid to YapChain, not to YapBet"). |
| CP-3 | Custody statement, verbatim intent (YapChain-first §4.1): EN "YAP you keep in YapBet is held by YapBet on your behalf. You can send it to your own wallet at any time." RU «YAP, которые вы держите в YapBet, хранятся у YapBet от вашего имени. Вы можете в любой момент отправить их в свой кошелёк.» Shown on the balance screen, Add YAP, Withdraw, the welcome-grant card and in the terms. |
| CP-4 | Testnet: "YAP on the YapChain test network has no money value and cannot be bought or sold through YapBet." No "win", "earn", "cash out", "money", "bet", "odds" (REQ-B7). |
| CP-5 | Authentication copy never implies signing: passkeys are "a way to sign in to YapBet", never "your key" or "your wallet"; YapBet never asks for a wallet key, recovery phrase, keystore file or password (stated on Add YAP and in emails: "YapBet will never ask for your wallet key"). |
| CP-6 | Never claim anonymity, safety of funds, insurance, solvency or legal compliance; reserve reports and the public reserve status are "YapBet's own signed statement, not an independent proof of solvency", balance statements "show that your balance is included". |
| CP-7 | Deposits are never tied to a market ("Add YAP to predict on X" is forbidden; PRV-Y); wallet notifications never name a market. |
| CP-8 | Status words are exact: "on its way" only for what the member reports sending (YapBet cannot see it before finality); "arrived" only when credited; "sent" ≠ "confirmed" (`SENT` vs `FINAL`). |

## 8. Testing the integrated frontend

- **Component tests** (Vitest): screens rendered with recorded API responses that are validated against the
  OpenAPI schemas, so fixtures cannot drift from the contract.
- **E2E** (Playwright): flows A–L against the real API, PostgreSQL, worker, chain gateway and a YapChain localnet
  node in Docker Compose (deposits are sent by a test wallet through the CLI harness). Each person is a
  separate browser context with its own session created through a test-only login helper (email sink). Time moves
  through the test clock of the test deployment, never through the UI ([test strategy](test-strategy.md)).
- **Wire-level privacy assertion** in flow I: the E2E records all API responses of a names-hidden market and fails if
  any contains another member's id, cmid or display name.
- **Money formatting tests**: yip ↔ YAP round trips for `"0"`, `"1"`, `"999999"`, `"1000000"`,
  `"18446744073709551615"`, RU and EN separators; inputs with 7 decimals, exponents or negative values are rejected.
- **Copy lint**: a test fails if CP-1 words appear in dictionary keys outside `wallet.*`.
- **Wire-level key assertion**: no request body of any flow contains a field named like a key, mnemonic or signed
  transaction.
- The prototype's 832 unit tests and 24 E2E tests keep running against `prototype/` until its retirement (FE-1).

## 9. Migration steps (M1.10)

| Step | Content | Done when |
|---|---|---|
| 1 | Create `web/` from the reusable prototype code (§2.1), add the generated client, TanStack Query, path router, reverse-proxy fallback | `web/` builds; prototype untouched |
| 2 | Introduce view hooks per screen; FE-7 money module; first screens: login, home, invitation landing, community header with the YAP balance, welcome grant (flow A) | flow A passes end to end |
| 2a | Wallet screens (§4.3, §4.6): balance, Add YAP, history, addresses, withdraw, status, reserve report (flows J, K) | flows J and K pass against localnet; copy reviewed against §7.1 |
| 3 | Market detail, prediction, zero-stake forecast, creation, resolution, disputes, settlement (B, D, E, F, L) | flows pass; axe clean |
| 4 | Challenges (C), receipts (H), names-hidden (I), boards and profile (G) | all flows pass |
| 5 | New screens (§4.1), account, notifications, staff console | owner review of new screens against D28 |
| 6 | Delete leftovers (`logic.ts` authority paths, `seed.ts`, proto keys, points strings); screenshot set for the owner | no import of mock-only modules (lint rule); no `points`/`allowance` key in `web/` dictionaries |

P0 note: the first end-to-end testnet slice (roadmap M1.3/M1.4) needs only a thin UI for P0 operations
([API §1.5](api.md#15-priorities-and-scope-review)); it may be built from these screens early, but the copy rules
and FE-7 apply from the first build.
