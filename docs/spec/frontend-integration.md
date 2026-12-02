# Frontend Integration Plan

Status: **DRAFT (M0.5)**. How the accepted M0.4.1 prototype ([prototype/](../../prototype/README.md)) becomes the
production frontend of the MVP without a wholesale rewrite. The prototype is the **visual and interaction baseline**
(D28–D34 are working defaults, not validated with users). The server is the only authority for state, money,
deadlines, visibility and scores; the frontend renders what the API returns and collects intents.

Operation names below are the operationIds of [the OpenAPI document](openapi/yapbet-api.yaml); if they ever
differ, the OpenAPI document wins and this document is updated (see [API contract](api.md) for conventions, error
codes and headers).

## 1. Decisions in this document

| # | Decision | Choice | Alternatives considered |
|---|---|---|---|
| FE-1 | Migration path | **Incremental**: copy the reusable prototype code into a new `web/` package at the start of M1.7, put a typed data layer under the existing screens, and replace mock state screen by screen. The `prototype/` directory is **frozen** as the accepted reference (no new features) and **retired at the end of M1.9** (CI jobs removed, git tag `prototype-m0.4.1` kept, doc links pointed at the tag) | (a) evolve `prototype/` in place — rejected: the accepted baseline would disappear and the mock reducer would have to be kept consistent with server rules; (b) keep a mock "demo build" permanently — rejected: a second implementation of the domain rules drifts from the server; (c) rewrite — rejected (cost, loses the reviewed UI) |
| FE-2 | Server state | **TanStack Query v5** (`@tanstack/react-query`, exact version pinned in `package-lock.json`) | SWR (fewer mutation primitives); Redux Toolkit Query (heavier, brings Redux); hand-written hooks (re-implements caching, retries, invalidation) |
| FE-3 | API client | **Types generated from the OpenAPI document by `openapi-typescript`, runtime calls through `openapi-fetch`**; both pinned exactly; the generated file is committed and CI fails if regeneration changes it | orval (generates React Query hooks; more generated code to review); `@hey-api/openapi-ts` (similar, younger); OpenAPI Generator (Java toolchain, large output). Chosen for the smallest runtime (a thin `fetch` wrapper), types-only generation that is easy to review, and no code executed from the generator at runtime (T7) |
| FE-4 | Routing | **History API router**: the prototype's own 70-line `router.tsx` adapted from `location.hash` to `location.pathname` + `pushState`/`popstate`, keeping its route table and focus management. The reverse proxy serves `index.html` for every non-API, non-asset path | React Router 7 or TanStack Router (more features than 12 routes need; another dependency to pin and review) |
| FE-5 | Real-time updates | **No WebSocket/SSE in the MVP**: refetch on focus, on interval while an item is in a time-sensitive state (§6.4), and after mutations | SSE (adds a long-lived connection type to operate and test; revisit after M1.8 measurements) |
| FE-6 | Client-side computation | Only **estimates and formatting**. The `domain/` settlement port may compute payout previews (D31) labelled as estimates; it never decides validity, status, visibility, scores or boards | — |

## 2. Reusable vs mock-only code

### 2.1 Reused (copied into `web/`, then adapted)

| Prototype code | Reuse | Adaptation |
|---|---|---|
| `src/screens/*.tsx` (except `Design.tsx`) | **yes**: layout, copy, states, interaction (D28–D34) | replace `useApp().s` reads and `run(action)` calls with the view hooks of §3; delete branches that exist only for the prototype ("Skip to end of window", acting-as hints) |
| `src/ui/components.tsx` (Avatar, CommunityBadge, Pts, SplitBar, Stamp, StatusPill, VisibilityPill, Empty, Skeleton, Seg, Dialog, Toasts, Num) | **yes** | `useName()` and `Who` take names from API payloads instead of the seed; `Avatar` colours from a stable hash of the opaque id |
| `src/ui/format.ts` | **yes** | timestamps become ISO strings from the API; relative times use server-corrected now (§6.5) |
| `src/ui/router.tsx` | **yes** (FE-4) | hash → path; add `replace` for redirects after login |
| `src/i18n/en.ts`, `ru.ts`, `index.ts` | **yes**: dictionaries, `satisfies` completeness check, pseudo-locale for layout tests | add `errors.*` keys for every API error code (§5); remove `proto.*` keys |
| `src/styles.css`, `@fontsource` fonts | **yes** | none expected; fonts stay self-hosted (REQ-N7) |
| `src/domain/pool.ts`, `challenge.ts` | **yes, as client-side estimates only**: payout preview, "they then risk", `TOO_SMALL` pre-check, implied odds | the server recomputes everything; the 800 M0.2 reference cases stay as unit tests so previews agree with settlement; every number they produce is labelled "estimate" (D31) |
| `src/domain/scoring.ts` | **display helpers only** (tier labels) | boards come from the API ([reputation](reputation.md)); `brier()` float code is not used for any displayed score |
| `e2e/a11y.spec.ts`, `e2e/flows.spec.ts`, `e2e/helpers.ts` | **yes, as the starting point** of the production E2E suites | `onboard`, `actAs`, `tick` replaced by real login per browser context and the test clock (§8, [test strategy](test-strategy.md)) |
| Vitest component tests | **yes** | run against recorded API fixtures (JSON responses validated against the OpenAPI schemas) |

### 2.2 Mock-only (not copied, or deleted during M1.7)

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
| Free-text `reason` on a prediction (`PLACE`) | **dropped from the MVP**: not in REQ-P1 and not in the API (`placePrediction` has no such field); a free-text field attached to a stake would also need moderation and would be a per-prediction signal in names-hidden markets | market comments (`postComment`) serve the purpose |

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
- Money and scores are integers or `{num, den}` pairs in the API; the client formats them and never does float
  arithmetic on money.

## 4. Screen and flow mapping

### 4.1 Screens (screen inventory rows 1–20)

Rows follow the [screen inventory](../design/screen-inventory.md). Routes drop the `#`.

| # | Screen | Route | Reads | Writes |
|---|---|---|---|---|
| 1 | Welcome and onboarding | `/welcome`, `/login`, `/login/verify` (new) | `getSession` | `requestEmailLogin`, `consumeLoginLink` / `verifyLoginCode`, `completeSignup` (age confirmation, display name, language, terms on first login) |
| 2 | Invitations and invite landing | `/`, `/i/:code` (the invitation link of [SEC-I1](auth-and-security.md#35-invitation-security)) | `listMyCommunities`, `getInvitationPreview` (name, member count, house rules, allowance; no market content, REQ-C3) | `acceptInvitation` (joins, allowance posting) |
| 3 | Community dashboard | `/c/:cid` | `getCommunity` (header, own balance, policy), `listMyTasks` (community-scoped "Waiting for you"), `listCommunityActivity` | — |
| 4 | Market feed | `/c/:cid` (Markets tab) | `listMarkets` (filters Open, Closing soon, Being resolved, Resolved, Mine; cursor pagination) | — |
| 5 | Market details | `/c/:cid/m/:mid` | `getMarket` (rules and versions, status, deadlines, published pool figures or names-hidden aggregates, own position, settlement), `listComments`, `listLogEntries?item_id=` (market history) | `postComment`, `editComment`, `deleteComment`, `addClarification`, `reportContent` |
| 6 | Prediction placement | same | `getMarket` (pool figures for the estimate) | `quotePrediction` (estimate), `placePrediction` (side, stake, optional probability), `reviseForecast` (probability or `null`) |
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
| 18 | Points history | `/c/:cid/points` | `listPointsHistory` (own postings with reasons and links), own balance | — |
| 19 | Community settings | `/c/:cid/settings` | `getCommunity` (policy with `version`), `listInvitations`, `listMembers` | `updateCommunity` (`If-Match`), `createInvitation`, `revokeInvitation`, `changeMemberRole`, `removeMember`, `transferOwnership`, `closeCommunity`, `leaveCommunity` |
| 20 | Receipts and verification | `/c/:cid/m/:mid/receipt/:rid` (and challenge equivalent) | `listMyReceipts`, `getReceipt`, `getLatestSignedHead`, `listMyInclusionProofs`, `getVerificationKeys` | `requestDataExport` (the export contains the community-log bundle) |

New screens without a prototype counterpart (built in M1.7 in the same visual language, reviewed by the owner):

| Screen | Operations |
|---|---|
| Login: email entry, "check your email", link/code verification, passkey sign-in | `requestEmailLogin`, `previewLoginLink`, `consumeLoginLink`, `verifyLoginCode`, `completeSignup`, `beginPasskeyAuthentication`, `finishPasskeyAuthentication` |
| Account: display name, email change, language, sessions, passkeys, data export, deletion | `getMe`, `updateMe`, `requestEmailChange`, `confirmEmailChange`, `listSessions`, `revokeSession`, `beginPasskeyRegistration`, `finishPasskeyRegistration`, `listPasskeys`, `renamePasskey`, `deletePasskey`, `requestDataExport`, `listExports`, `downloadExport`, `requestAccountDeletion`, `getAccountDeletion`, `cancelAccountDeletion` |
| Subject consent request (REQ-M3) | `getMarket` (status `PENDING_CONSENT`, visible to creator and subject only), `consentToMarket`, `declineMarketConsent` |
| Create community | `createCommunity` |
| Notifications list | `listNotifications`, `markNotificationsRead` |
| Report dialog (REQ-S2) | `reportContent` |
| Challenge outcome response and decider nomination (REQ-H5, D22) | `proposeChallengeOutcome`, `confirmChallengeOutcome`, `disputeChallengeOutcome`, `nominateChallengeDecider`, `decideChallenge` |
| Staff console (moderation queue, corrections, settlement freeze) — minimal, staff-only, passkey step-up | see [auth and security](auth-and-security.md) |
| Not found / no access (identical), maintenance, settlement frozen banner | — |

### 4.2 Flows A–I

| Flow | Operations in order (happy path) | Notes |
|---|---|---|
| A. Join and receive 1 000 points | `getInvitationPreview` → (login if needed) → `acceptInvitation` → `getCommunity` | the member arrives by opening an invitation link `/i/<code>` received from another member (SEC-I1). Invitations are bearer codes, not addressed to accounts, so there is no list of "my invitations": the home screen lists only the member's communities. Allowance by the server (REQ-C4); re-join grants nothing |
| B. Market end to end | `createMarket` → `placePrediction` (two users) → *time passes* (`MARKET_CLOSED` by `advance`) → `proposeResolution` (with `addEvidence`) → *window ends* → `getMarket` shows `SETTLED` → `listMyReceipts` | no "skip to end" in production; E2E uses the test clock |
| C. Partial challenge acceptance | `getChallenge` → `quoteChallengeAcceptance` → `acceptChallenge` with `F < c` (echo `terms`) → *close* → `proposeChallengeOutcome` → `confirmChallengeOutcome` | `TERMS_CHANGED` → refetch, re-confirm |
| D. One-sided refund | `placePrediction` (one side only) → close → `proposeResolution` → window ends → settlement `ONE_SIDED_REFUND`, forecasts scored | copy from X5 kept |
| E. Cancel an invalid market | `cancelMarket` (creator before first prediction, or admin without position, with reason) → `SETTLED`/`EVENT_VOID` | no scores |
| F. Dispute | `openDispute` (a second participant joins with the same operation) → decider: `decideDispute` (named reviewer or claimed admin, `claimDispute`) or `castDisputeVote` → `SETTLED` | F2: no eligible decider → `NO_ELIGIBLE_REVIEWER` void |
| G. Leaderboards | `getResultsBoard`, `getForecastingBoard` (season selector) | [reputation](reputation.md) |
| H. Receipt | `listMyReceipts` → `getReceipt` → optional `listMyInclusionProofs`, `getLatestSignedHead`, `getVerificationKeys` | concise by default (D33); technical details show real hashes and signature status |
| I. Names-hidden market | `createMarket` with `NAMES_HIDDEN` (server rejects in communities < 4 members) → `getMarket` returns only published aggregates (≥ 3 predictors, rounded, batched) → pseudonymous comments | the client never receives other members' identities for this market; E2E asserts it on the wire (§8) |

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
| `INSUFFICIENT_BALANCE` | `errors.INSUFFICIENT` | refetch balance |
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

Prediction confirmation does not echo the pool (state machines §9.3): the estimate shown may differ from the final
payout, and the copy says so (D31).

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
| Manual | before the alpha (M1.8): keyboard pass on all screens; screen-reader passes with NVDA + Firefox (Windows) and VoiceOver + Safari (iOS) on flows A, B, C, F, H; findings fixed or recorded as known issues (REQ-N5). The prototype had none (M0.4.1 report §3) |
| Languages | EN and RU dictionaries reused; `ru` stays type-checked against `en`; a missing key fails the build |
| Server text | the API returns codes and parameters, not UI sentences; member-written content (questions, comments) is shown as written, never machine-translated |
| Emails | rendered **server-side** in the recipient's language (`user.language`), from templates reviewed together with the UI copy; links point to path routes |
| Number and date format | `Intl` with the UI language; Brier values with 3 decimals and the locale's separator; points with grouping |
| Copy review | native RU review and legal review of play-money statements before the alpha (prototype copy was not reviewed) |
| Mobile | M0.4.1 rules kept: layouts from 360 px; sticky primary action above the tab bar without covering content; rules collapsible above the form; no horizontal overflow in EN/RU/pseudo-locale; the 360/390/430 px checks of `a11y.spec.ts` are kept |
| Browsers | Chromium, Firefox and WebKit in CI E2E (the prototype tested Chromium only); one manual pass on a real iOS and Android phone before the alpha |
| Third parties | none: no analytics, trackers, CDNs or remote fonts (REQ-N7); strict CSP from [auth and security](auth-and-security.md) |

## 8. Testing the integrated frontend

- **Component tests** (Vitest): screens rendered with recorded API responses that are validated against the
  OpenAPI schemas, so fixtures cannot drift from the contract.
- **E2E** (Playwright): flows A–I against the real API, PostgreSQL and worker in Docker Compose. Each person is a
  separate browser context with its own session created through a test-only login helper (email sink). Time moves
  through the test clock of the test deployment, never through the UI ([test strategy](test-strategy.md)).
- **Wire-level privacy assertion** in flow I: the E2E records all API responses of a names-hidden market and fails if
  any contains another member's id, cmid or display name.
- The prototype's 832 unit tests and 24 E2E tests keep running against `prototype/` until its retirement (FE-1).

## 9. Migration steps (M1.7)

| Step | Content | Done when |
|---|---|---|
| 1 | Create `web/` from the reusable prototype code (§2.1), add the generated client, TanStack Query, path router, reverse-proxy fallback | `web/` builds; prototype untouched |
| 2 | Introduce view hooks per screen; first screens: login, home, invitation landing, community header, points (flow A) | flow A passes end to end |
| 3 | Market detail, prediction, creation, resolution, disputes, settlement (B, D, E, F) | flows pass; axe clean |
| 4 | Challenges (C), receipts (H), names-hidden (I), boards and profile (G) | all flows pass |
| 5 | New screens (§4.1), account, notifications, staff console | owner review of new screens against D28 |
| 6 | Delete leftovers (`logic.ts` authority paths, `seed.ts`, proto keys); screenshot set for the owner | no import of mock-only modules (lint rule) |
