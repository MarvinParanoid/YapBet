# API Contract

Status: **DRAFT (M0.5)**. Conventions of the YapBet HTTP API. The machine-readable contract is the
[OpenAPI 3.1 document](openapi/yapbet-api.yaml) (133 operations); this document is normative for everything the
OpenAPI document cannot express (idempotency, concurrency, privacy, precedence of errors). Where the two disagree,
this document wins and the OpenAPI document has a bug. Names of enums and units follow the
[spec conventions](README.md#conventions-used-in-every-document); sessions, CSRF, roles, rate limits and evidence
handling are defined in [auth and security](auth-and-security.md); names-hidden rules per channel in
[privacy requirements](privacy-requirements.md); receipts, log entries and proofs in
[canonical formats](canonical-formats.md).

## 1. Overview and versioning

### 1.1 Shape of the API

| Aspect | Rule |
|---|---|
| Base path | `/api/v1`, same origin as the web app (no CORS is enabled, [auth §1](auth-and-security.md#1-scope-assumptions-and-threat-coverage)) |
| Media types | requests and responses `application/json; charset=utf-8`; errors `application/problem+json` (§3); evidence upload `multipart/form-data`; evidence image bytes `image/webp` or `image/png`; export `application/zip`. A body with another `Content-Type` → `415 UNSUPPORTED_MEDIA_TYPE` (this also blocks form-based CSRF) |
| Body size | JSON ≤ 64 KB; image upload ≤ 5 MiB = 5 242 880 bytes (`413 PAYLOAD_TOO_LARGE`) |
| Resource layout | community-scoped collections under `/communities/{community_id}/…`; items addressed by their own id (`/markets/{id}`, `/challenges/{id}`, `/evidence/{id}`, `/receipts/{id}`), authorised through their community; the caller's own data under `/users/me/…`; authentication under `/auth/…`; staff console under `/staff/…` with its own security scheme (§2) |
| Success envelope | single resource `{"data": …, "server_time": "…"}`; list `{"data": […], "next_cursor": "…" \| null, "server_time": "…"}`; operations without a result return `204` with no body |
| Identifiers | opaque UUIDv7 strings; members are referenced by a community-scoped `member_id` plus `cmid` (§8.7); user ids appear only in the caller's own `Me` and in staff operations |
| Methods | `GET` is safe; `POST` creates or performs a transition (transitions are sub-resources such as `/acceptance`, `/cancellation`); `PATCH` partially updates; `PUT` replaces a small settings object; `DELETE` removes or revokes |

Operations per tag:

| Tag | Operations | Tag | Operations |
|---|---|---|---|
| `auth` | 19 | `settlement` | 2 |
| `users` | 4 | `leaderboards` | 3 |
| `communities` | 5 | `points` | 1 |
| `invitations` | 5 | `receipts` | 2 |
| `members` | 9 | `verification` | 5 |
| `markets` | 8 | `activity` | 1 |
| `predictions` | 5 | `tasks` | 1 |
| `comments` | 5 | `notifications` | 4 |
| `challenges` | 14 | `reports` | 4 |
| `resolution` | 1 | `staff` | 19 |
| `evidence` | 4 | `export` | 4 |
| `disputes` | 5 | `account` | 3 |
| **Total** | **133** | | |

### 1.2 Versioning, compatible changes and deprecation

| Rule | Statement |
|---|---|
| API-V1 | The **major version is in the URL** (`/api/v1`). A breaking change ships as `/api/v2`; both run side by side during the deprecation period. |
| API-V2 | Compatible (additive) changes within v1: new operations; new **optional** request fields; new response fields; new error codes; new values of the enums marked *extensible* (`ActivityKind`, `TaskKind`, `NotificationKind`, `MarketAction`, `ChallengeAction`, `ReceiptKind`, log `entry_type`, audit `action`). Clients MUST ignore unknown response fields and unknown extensible-enum values, and map unknown error codes to a generic message showing `request_id`. |
| API-V3 | Breaking changes: removing or renaming an operation, field or enum value; changing a type, unit, default or meaning; making an optional request field required; adding a value to a **closed** enum (all enums of the [spec conventions](README.md#enumerations-single-source-of-truth) are closed); changing the status code or HTTP status of an error. |
| API-V4 | Response schemas use `additionalProperties: false` / `unevaluatedProperties: false`. That describes what *this* version emits (and makes the names-hidden views structurally closed, §8.3); generated clients MUST be configured to tolerate extra fields so that API-V2 holds. Request schemas are closed on the server: unknown request fields → `400 VALIDATION_FAILED` (`UNKNOWN_FIELD`). |
| API-V5 | Deprecation: the operation is marked `deprecated: true` in the OpenAPI document, responses carry `Deprecation` (RFC 9745) and `Sunset` (RFC 8594) headers, and the notice period is **≥ 30 days during the closed alpha** (one first-party client shipped together with the API; the period covers long-open tabs and cached bundles) and **≥ 90 days afterwards** **(owner)**. |
| API-V6 | `info.version` of the OpenAPI document is the contract version (`1.0.0-draft.m0.5`); it changes with every published change of the document. |

### 1.3 Numbers and units

| Quantity | JSON representation | Rule |
|---|---|---|
| Points (`Points`, `PositivePoints`, `SignedPoints`) | JSON integer | Whole points. The schema bound is \|value\| ≤ 2⁵³ − 1 = 9 007 199 254 740 991 so that every JSON parser, including JavaScript's, represents it exactly. MVP values are far below it: request amounts are ≤ 10 000 by schema (`stake_cap` maximum); a community of the alpha size (≤ 30 members, allowance ≤ 10 000) holds ≤ 300 000 issued points plus corrections. The server checks the bound on every emitted points value and fails closed (`500 INTERNAL_ERROR`, alert) instead of emitting an inexact number. |
| Probability | JSON integer `1…99`, or `null` | 0 and 100 are rejected; `null` = no forecast. |
| Display ratios (payout multipliers, Brier means, implied probability, community probability in Open markets) | `Rational` `{"num": n, "den": d}`, lowest terms, `d ≥ 1` | **No floating-point number appears anywhere in the API** (checked by the validator, §11). Clients render rationals with exact integer arithmetic: multipliers to 2 decimals, Brier means to 3 decimals half up ([reputation §2.4](reputation.md#24-brier-score-mean-display-tiers)). The forecasting board additionally sends `mean_display` (a string) so that no client re-rounds differently. |
| Rounded names-hidden aggregates | integers that are multiples of 5 (`Percent5`), rounded pool totals, coarse count enums | [PRV-A4, PRV-A5](privacy-requirements.md#22-aggregates) |
| Durations | ISO 8601 string, days and hours only (`PT48H`, `P7D`) | §7 |
| Enumerations | upper-case strings as in the [spec conventions](README.md#enumerations-single-source-of-truth) | the only lower-case values are language tags (`en`, `ru`) and media types |

**Decision (rationals).** Alternatives were decimal strings (`"1.83"`) and omitting display ratios. Decimal strings
move a rounding rule and its edge cases into the server for a display concern and still need a rule for the client
when it derives figures; omitting them would force clients to recompute from pools, which is impossible for
names-hidden markets, where multipliers must be computed from the *rounded* shares (PRV-A4). Rationals are exact,
small, and leave presentation to the client. Points are never rationals.

### 1.4 Text

User-written text is plain text, NFC-normalised by the server, lengths counted in Unicode code points, returned as
written and never interpreted as HTML or Markdown ([auth §5.2](auth-and-security.md#52-xss-and-content-rendering)). The
UI language is the user's `locale`; API data is language-neutral (codes and enums). `detail` in errors is English
for logs and support and is never shown as UI copy (§3).

## 2. Authentication, sessions and CSRF

Everything in this section is specified in [auth and security](auth-and-security.md); the API only names the
mechanisms.

| Mechanism | API surface |
|---|---|
| Session | Cookie `__Host-yb_session` (security scheme `sessionCookie`), set by `consumeLoginLink`, `verifyLoginCode`, `completeSignup` and `finishPasskeyAuthentication`; attributes and lifetimes per [SEC-SE1–SE9](auth-and-security.md#41-sessions). No bearer tokens. |
| CSRF | Every `POST`, `PUT`, `PATCH`, `DELETE` with a session carries `X-CSRF-Token` (security scheme `csrfHeader`), whose value is `SessionInfo.csrf_token` from `getSession`; mechanism per [§5.1](auth-and-security.md#51-csrf). Missing or wrong → `403 CSRF_FAILED`. The token rotates with the session (login, step-up, email change, passkey registration); the client re-reads `getSession` after these. |
| Login without a session | `requestEmailLogin` sets the `__Host-yb_login` handle cookie that binds the typed code (`verifyLoginCode`) to the browser; link tokens are posted from the URL fragment to `previewLoginLink` / `consumeLoginLink`. These public operations use the `Origin` check instead of a CSRF token (SEC-L11) and answer identically for known and unknown addresses (SEC-L12). |
| Passkeys | WebAuthn ceremonies as opaque JSON (`WebAuthnOptions.public_key`, `credential`): `beginPasskeyRegistration`/`finishPasskeyRegistration`, `beginPasskeyAuthentication`/`finishPasskeyAuthentication` (`purpose` `LOGIN` or `STEP_UP`). |
| Step-up | Operations listed in [SEC-UP3](auth-and-security.md#43-step-up-recent-authentication) answer `403 STEP_UP_REQUIRED` without recent authentication. The client runs `requestStepUpCode` + `verifyStepUpCode` (members) or a passkey `STEP_UP` (members and staff) and **retries with the same `Idempotency-Key`** (nothing was applied). |
| Staff | Separate staff accounts; `/staff/…` operations use the `staffSession` scheme whose role list names the allowed staff roles; every staff action requires a passkey step-up within 5 minutes. Non-staff callers get `404 NOT_FOUND` (§8.2). |
| Account status | `SUSPENDED` and `DELETION_PENDING` revoke all sessions (SEC-SE8), so a stale cookie gets `401`. A login during the deletion grace period may only call `getSession`, `getMe`, `getAccountDeletion`, `cancelAccountDeletion` and `logout`; everything else → `403 ACCOUNT_DELETION_PENDING` (PRV-DL1). |

Public operations (no session required): `requestEmailLogin`, `previewLoginLink`, `consumeLoginLink`,
`verifyLoginCode`, `completeSignup`, `beginPasskeyAuthentication`/`finishPasskeyAuthentication` with `LOGIN`,
`getInvitationPreview`, `getVerificationKeys`. The signed key set returned by `getVerificationKeys` is also served,
as the bare envelope, at `/.well-known/yapbet/keys.json` ([canonical formats §3.7](canonical-formats.md#37-published-key-set)).

## 3. Error model

### 3.1 Problem details

Every error is an RFC 9457 problem object with media type `application/problem+json` and a stable `code`:

```json
{
  "type": "about:blank",
  "title": "Unprocessable Content",
  "status": 422,
  "code": "OVER_STAKE_CAP",
  "detail": "Position plus stake exceeds the stake cap of this market.",
  "instance": "urn:yapbet:request:0190f3a4-1c2b-7d3e-8f4a-5b6c7d8e9f01",
  "request_id": "0190f3a4-1c2b-7d3e-8f4a-5b6c7d8e9f01",
  "server_time": "2026-12-02T10:30:00.123456Z",
  "params": { "stake_cap": 250, "max_additional_stake": 40 }
}
```

| Member | Rule |
|---|---|
| `type` | always `about:blank` in v1: the problem type is identified by `code`, so no dereferenceable problem-type URIs are needed (alternative considered: one URI per code; deferred — adding them later is a v1-compatible change only if `type` stays informative). |
| `title`, `status` | HTTP reason phrase and status. Each code has exactly one HTTP status (table §3.3). |
| `code` | stable machine-readable code, `^[A-Z][A-Z0-9_]*$`. Clients branch on `code` only. |
| `detail` | English, for logs and support; never UI copy; never contains data the caller may not see. |
| `request_id`, `instance` | the request id (also in `X-Request-Id`, SEC-AL7). |
| `server_time` | as in success responses (§7). |
| `errors[]` | only with `VALIDATION_FAILED`: `{pointer, code, message}`; `pointer` is a JSON Pointer into the body (`/stake`) or `#query/<name>` / `#header/<name>`; field codes `REQUIRED`, `INVALID_TYPE`, `INVALID_FORMAT`, `TOO_SHORT`, `TOO_LONG`, `OUT_OF_RANGE`, `NOT_ALLOWED`, `NOT_A_MEMBER`, `MUST_DIFFER`, `TOO_EARLY`, `TOO_LATE`, `TOO_MANY`, `UNKNOWN_FIELD`. |
| `params` | code-specific values for UI interpolation and recovery (`min_stake`, `stake_cap`, `max_additional_stake`, `available`, `current_version`, `current_terms`, `current_house_rules_version`, `reason`, `categories`, `retry_after_seconds`). Only public item state or the caller's own data (PRV-E1). |

The OpenAPI document lists, per operation and HTTP status, the exact set of codes the operation can return (as an
`enum` on `code`). An operation returning a code outside its documented set is a bug (test T-API-01).

### 3.2 General precedence

Checks run in this order, so that an earlier, less informative answer always hides later ones:
(1) proxy limits and body size → (2) authentication `401` → (3) CSRF `403` → (4) existence and membership `404`
(§8.2) → (5) request validation `400` → (6) idempotency replay / conflict (§5) → (7) account state `403`
(`ACCOUNT_SUSPENDED`, `ACCOUNT_DELETION_PENDING`, `STEP_UP_REQUIRED`) → (8) application rate limits `429` →
(9) item lock, `advance` (state machines §1) → (10) role and eligibility `403` → (11) state `409` → (12) amounts and
policy `422`. Operation-specific orders that matter for privacy are in §8.4.

### 3.3 Error codes

`Retryable` = the same request with the same `Idempotency-Key` may succeed later without the user changing
anything. "Operations" = number of operations whose contract lists the code.

| Code | HTTP | Retryable | Meaning | Operations |
|---|---|---|---|---|
| `VALIDATION_FAILED` | 400 | no | Request does not match the schema or a field rule; see `errors[]`. | 128 |
| `INVALID_CURSOR` | 400 | no | Cursor is malformed, expired or belongs to another query or user. | 26 |
| `IDEMPOTENCY_KEY_REQUIRED` | 400 | no | `Idempotency-Key` header missing on an operation that requires it. | 59 |
| `TOKEN_INVALID` | 400 | no | One-time token, code or signup ticket is unknown, expired or already used. | 6 |
| `PASSKEY_VERIFICATION_FAILED` | 400 | no | WebAuthn ceremony failed verification or expired. | 2 |
| `NOT_AUTHENTICATED` | 401 | no | No valid session. | 126 |
| `FORBIDDEN` | 403 | no | Authenticated, item visible, but the caller's role does not allow the action. | 22 |
| `CSRF_FAILED` | 403 | no | `X-CSRF-Token` missing or wrong. | 76 |
| `STEP_UP_REQUIRED` | 403 | no | The action needs recent authentication (SEC-UP1–UP3); run a step-up and retry with the same `Idempotency-Key`. | 27 |
| `REMOVED_FROM_COMMUNITY` | 403 | no | The caller was removed from this community and the removal has not been lifted (SEC-I6). | 1 |
| `CREATION_RESTRICTED` | 403 | no | Market and challenge creation is paused for the caller after repeated rejected submissions (SEC-MA1). | 2 |
| `ACCOUNT_SUSPENDED` | 403 | no | The caller's account is suspended. | 76 |
| `ACCOUNT_DELETION_PENDING` | 403 | no | Account deletion is pending; the account may only read its deletion status, cancel it and log out (PRV-DL1). | 99 |
| `NOT_PARTICIPANT` | 403 | no | The action needs the caller to hold a position (market) or be a party (challenge). | 10 |
| `NOT_ELIGIBLE` | 403 | no | The caller is not eligible for this role now (resolver, fallback proposer, reviewer, voter, decider, clarifier). | 11 |
| `RESOLVER_CANNOT_PREDICT` | 403 | no | The caller is this market's resolver and the market does not allow resolver positions. | 1 |
| `SUBJECT_CANNOT_PREDICT` | 403 | no | The caller is this market's subject and the market does not allow subject positions. | 1 |
| `NOT_FOUND` | 404 | no | Does not exist **or** the caller may not know it exists (api.md §8.2). | 98 |
| `MARKET_CLOSED` | 409 | no | The market does not accept predictions or forecast revisions (status ≠ `OPEN` or `t ≥ close_at`). | 3 |
| `INVALID_STATE` | 409 | no | The item's current state does not allow this transition (includes losing a race to another actor). | 45 |
| `CHALLENGE_EXPIRED` | 409 | no | `t ≥ accept_deadline`. | 3 |
| `DISPUTE_WINDOW_CLOSED` | 409 | no | `t ≥ window_ends_at`; the proposal may have been settled by this very request. | 3 |
| `TERMS_CHANGED` | 409 | no | Echoed terms (challenge terms version and `A`, or house-rules version) differ from the current ones; `current_terms` included. | 2 |
| `ALREADY_MEMBER` | 409 | no | The caller is already an active member. | 1 |
| `ALREADY_CLAIMANT` | 409 | no | The caller already joined this dispute. | 1 |
| `ALREADY_VOTED` | 409 | no | The caller already voted in this dispute. | 1 |
| `COMMUNITY_CLOSED` | 409 | no | The community is closed (read-only). | 12 |
| `OWNER_MUST_TRANSFER` | 409 | no | The owner cannot leave before transferring ownership. | 1 |
| `EDIT_WINDOW_CLOSED` | 409 | no | Comment edit window (10 min) is over. | 1 |
| `EXPORT_NOT_READY` | 409 | yes | The export is still being produced. | 1 |
| `IDEMPOTENCY_IN_PROGRESS` | 409 | yes | A request with the same key is still being processed; retry after `Retry-After`. | 59 |
| `INVITATION_UNAVAILABLE` | 410 | no | Invitation expired, revoked, used up or its community closed; `reason` included. | 2 |
| `CONTENT_REMOVED` | 410 | no | The content was removed by moderation or its author. | 2 |
| `EXPORT_EXPIRED` | 410 | no | The export file was deleted after its retention. | 1 |
| `VERSION_CONFLICT` | 412 | no | `If-Match` does not match the community's current version; `current_version` included. | 6 |
| `PAYLOAD_TOO_LARGE` | 413 | no | Body exceeds the limit (64 KiB JSON, 5 MiB image). | 80 |
| `UNSUPPORTED_MEDIA_TYPE` | 415 | no | Wrong `Content-Type`, or an image that is not JPEG, PNG or WebP by content. | 80 |
| `IDEMPOTENCY_KEY_REUSED` | 422 | no | Same `Idempotency-Key` with a different request fingerprint. | 59 |
| `OTHER_SIDE` | 422 | no | The caller already holds a position on the other side of this market. | 1 |
| `BELOW_MIN_STAKE` | 422 | no | Stake below the market's `min_stake`; `limits` included. | 1 |
| `OVER_STAKE_CAP` | 422 | no | Own position + stake would exceed `stake_cap` (or `a`/`c` above the cap); `limits` included. | 2 |
| `INSUFFICIENT_BALANCE` | 422 | no | Stake exceeds the caller's available balance; `limits` included. | 3 |
| `TOO_SMALL` | 422 | no | Challenge acceptance with `A = floor(a·F/c) < 1`. | 2 |
| `PROHIBITED_TOPIC` | 422 | no | Text matches the prohibited-topic screening (REQ-S1). | 7 |
| `NAMES_HIDDEN_NEEDS_4_MEMBERS` | 422 | no | `NAMES_HIDDEN` requires ≥ 4 active members. | 1 |
| `COMMUNITY_TOO_SMALL` | 422 | no | Markets need ≥ 2 active members. | 1 |
| `POLICY_DISALLOWS` | 422 | no | Community policy disables this (challenges, markets about members, member invitations). | 3 |
| `OWNED_COMMUNITY_LIMIT` | 422 | no | The caller already owns the maximum number of communities (default 5). | 1 |
| `EVIDENCE_LIMIT_REACHED` | 422 | no | More than 10 evidence items on one proposal or dispute claim. | 5 |
| `IMAGE_REJECTED` | 422 | no | Image could not be decoded or re-encoded (corrupt, too many pixels, animated). | 1 |
| `PRECONDITION_REQUIRED` | 428 | no | `If-Match` header missing. | 6 |
| `RATE_LIMITED` | 429 | yes | Rate limit exceeded; wait `Retry-After` seconds. | 133 |
| `INTERNAL_ERROR` | 500 | yes | Unexpected error; nothing was committed. Retry with the same `Idempotency-Key`. | 133 |
| `SERVICE_UNAVAILABLE` | 503 | yes | Overload or dependency failure; `Retry-After` may be present. | 133 |
| `MAINTENANCE` | 503 | yes | Planned maintenance (read-only or down); `Retry-After` present. | 133 |
| `SETTLEMENT_FROZEN` | 503 | yes | Settlement is frozen after a failed invariant check (REQ-N1); actions that would settle are refused and nothing was committed. Reads continue. | 10 |

Notes:

- `NOT_FOUND` is deliberately used instead of `FORBIDDEN` wherever existence must not leak (§8.2).
- Several business rules have no dedicated code because they are field validation (`VALIDATION_FAILED` with a
  pointer): dates outside their windows, probability outside 1–99, a resolver or reviewer who is not an active
  member, a missing evidence list (`/evidence`, `REQUIRED`), an ineligible challenge decider nominee.
- `5xx` responses mean nothing was committed (the request transaction rolled back); retrying with the same key is
  safe (§5). `SETTLEMENT_FROZEN` is returned only by operations that would settle in the same transaction; reads
  and other writes continue (REQ-N1).
- The prototype's error codes map as follows: `CLOSED`/`NOT_OPEN` → `MARKET_CLOSED` or `INVALID_STATE`;
  `BELOW_MIN` → `BELOW_MIN_STAKE`; `OVER_CAP` → `OVER_STAKE_CAP`; `INSUFFICIENT` → `INSUFFICIENT_BALANCE`;
  `NOT_MEMBER` → `NOT_FOUND`; `HIDDEN_NEEDS_4` → `NAMES_HIDDEN_NEEDS_4_MEMBERS`; `EXPIRED` → `CHALLENGE_EXPIRED`;
  `WINDOW_OVER` → `DISPUTE_WINDOW_CLOSED`; `ALREADY_DISPUTED` → `ALREADY_CLAIMANT`; `NOT_ADMIN` → `FORBIDDEN`;
  `NOT_OPPONENT` → `NOT_PARTICIPANT` or `FORBIDDEN`; `MISSING_FIELDS`, `BAD_DATES`, `BAD_AMOUNT`,
  `BAD_PROBABILITY`, `EVIDENCE_REQUIRED`, `SAME_PARTY` → `VALIDATION_FAILED`; `NOT_YET_CLOSED` → `INVALID_STATE`;
  `PROBABILITY_REQUIRED` → none (the forecast is optional, D29); `SIMULATED_FAILURE` → none.

## 4. Pagination, filtering and sorting

| Rule | Statement |
|---|---|
| PG-1 | Every list is **cursor-paginated**: `limit` (default 25, maximum 100) and `cursor` (from the previous page's `next_cursor`). `next_cursor` is `null` on the last page. There are no page numbers and **no total counts** (totals are expensive and, for some lists, a privacy signal). |
| PG-2 | Cursors are opaque base64url strings (≤ 512 characters) produced by the server: the keyset position (immutable sort key + id) plus a fingerprint of the user, the operation and its filters, authenticated with an HMAC so they cannot be forged or edited. A cursor used with another user, operation or filter set, a tampered cursor, or one older than 24 h → `400 INVALID_CURSOR`. |
| PG-3 | Keyset pagination on an immutable key makes pages stable under concurrent inserts: no duplicates, no gaps among items that existed when the first page was read (T-API-05). Items whose state changes between pages may leave a filtered view (a market moving from `OPEN` to `BEING_RESOLVED`); clients accept that. |
| PG-4 | Filtering uses only the documented query parameters; an unknown query parameter → `400 VALIDATION_FAILED` (`UNKNOWN_FIELD`), so typos do not silently return unfiltered data. Filters on the caller's cross-community lists (`community_id`) never error: a foreign or unknown id yields an empty page. |
| PG-5 | **Sorting is fixed per list and view** (no `sort` parameter). No list is ordered by another member's activity, and names-hidden markets are never ordered by prediction activity (PRV-T1). Orders: feed views as described on `listMarkets`; challenge views on `listChallenges`; activity, notifications, receipts, points history, signed heads, exports and seasons newest first; comments and Open-market predictions oldest first; log entries by ascending `index` (with `from_index`); tasks by `due_at` ascending, undated last; members by display name (`cmid` as tie-break). |

## 5. Idempotency

### 5.1 Which operations

| Class | `Idempotency-Key` | Operations |
|---|---|---|
| State-changing operations with a session | **required** (`400 IDEMPOTENCY_KEY_REQUIRED` without it) | every `POST`/`PATCH` with a session, except the rows below (the OpenAPI document marks the header `required: true`) |
| Naturally idempotent operations | optional; honoured if sent | `DELETE` operations, `PUT` of a full settings object (`updateNotificationPreferences`, `updateChallengePreferences`), `markNotificationsRead`, `logoutEverywhere`, `renamePasskey`, `requestStepUpCode`, `beginPasskeyRegistration` |
| Single-use credentials | not used | `logout`, `verifyStepUpCode`, and the public login operations (`requestEmailLogin`, `previewLoginLink`, `consumeLoginLink`, `verifyLoginCode`, `completeSignup`, passkey `LOGIN`): a key needs a user scope, and the one-time token or code already makes a repeat harmless |

The key is a client-generated UUID (any version; the frontend uses `crypto.randomUUID()`) created when the member
confirms an intent, reused unchanged for every retry of that intent, and replaced when the member changes any input
([frontend §6.2](frontend-integration.md#62-duplicate-submissions-and-idempotency)).

### 5.2 Semantics

| Rule | Statement |
|---|---|
| ID-1 Scope | Keys are scoped to the authenticated user: `(user_id, key)`. The same UUID from two users is two keys. |
| ID-2 Fingerprint | `SHA-256` over: method, route template, path parameter values, query parameters sorted by name, the `If-Match` value, and the body canonicalised with RFC 8785 (JCS) — for `multipart/form-data`, the SHA-256 of the file bytes instead. Headers such as `X-CSRF-Token`, cookies and `User-Agent` are not part of it (they change across a retry after re-login or step-up). |
| ID-3 Claim | The key row `(user_id, key, fingerprint, state)` is inserted at the **start of the request transaction** (`INSERT … ON CONFLICT DO NOTHING`), and the stored response is written **in the same transaction as the effect** ([state machines §9.1](domain-state-machines.md#91-idempotency-keys)). The effect and its idempotency record therefore commit or roll back together. |
| ID-4 Replay | Same key, same fingerprint, completed → the stored status, body and `ETag` are returned byte-identically with `Idempotent-Replayed: true`. The body's `server_time` is the original one; the client's clock offset logic ignores replayed responses. A replay re-checks only that the caller is the same user; it does not re-run authorization (it reveals nothing the user did not already receive). |
| ID-5 Reuse | Same key, different fingerprint → `422 IDEMPOTENCY_KEY_REUSED` (client bug; the frontend discards the key and asks for a new confirmation). |
| ID-6 In flight | Same key while the first request is still running → the second request waits on the key row for up to **5 s** (it is locked by the first transaction); if the first commits, the second gets the replay; if the wait times out → `409 IDEMPOTENCY_IN_PROGRESS` with `Retry-After: 1`. |
| ID-7 Failures | Only successful (`2xx`) outcomes are stored. A `4xx` or `5xx` rolls back the transaction including the key row, so a retry with the same key is evaluated afresh at its own time (TIME-6): a retry after `MARKET_CLOSED` gets `MARKET_CLOSED` again; a retry after `5xx` may succeed. Nothing is ever applied twice, because an effect exists only together with its stored response. |
| ID-8 Rate limits and step-up | A `429` or `STEP_UP_REQUIRED` attempt consumes nothing ([SEC-RL2](auth-and-security.md#61-where-limits-are-enforced)); retry with the same key. |
| ID-9 Retention | Stored responses are kept **24 h** after completion, then deleted by the `retention` job. A key reused after that is a new request; clients therefore never retry an intent older than 24 h (the frontend expires drafts after 24 h). |
| ID-10 Side effects | Emails, notifications and log entries are written in the same transaction (outbox), so replays never resend them. |
| ID-11 Internal keys | Ledger, settlement and log uniqueness keys are independent of client keys ([state machines §9.2](domain-state-machines.md#92-internal-keys)); idempotency keys protect the request, internal keys protect the effect. |

## 6. Optimistic concurrency

| Rule | Statement |
|---|---|
| OC-1 Community version | `Community.version` increases on every change of name, description, house rules, policy, roles, ownership, member removal or lift, and closure — not on joins, leaves or invitations (they would cause spurious conflicts in admin forms). `getCommunity` and every operation that returns the community send `ETag: "v<version>"` (strong). |
| OC-2 `If-Match` | Required on `updateCommunity`, `closeCommunity`, `changeMemberRole`, `removeMember`, `liftMemberRemoval`, `transferOwnership` ([state machines §9.3](domain-state-machines.md#93-optimistic-checks-on-user-visible-terms)). Missing → `428 PRECONDITION_REQUIRED`; stale → `412 VERSION_CONFLICT` with `params.current_version`. The check runs under the community row lock, so two admins cannot both apply changes based on the same version. The client refetches, shows what changed and lets the admin re-apply. |
| OC-3 Challenge terms | `quoteChallengeAcceptance` returns `terms = {terms_version, matched_stake}` for the chosen `F`; `acceptChallenge` echoes `amount` and `terms`. The server recomputes `A = floor(a·F/c)` and rejects any difference in `terms_version` or `matched_stake` with `409 TERMS_CHANGED` and `params.current_terms`. The opponent never accepts numbers they did not see. |
| OC-4 House rules | `acceptInvitation` echoes `house_rules_version`; a newer version → `409 TERMS_CHANGED` with `params.current_house_rules_version`. |
| OC-5 Predictions | Predictions do **not** echo the pool (D31, state machines §9.3); the quote is labelled as an estimate. |
| OC-6 Races | All other conflicts are decided by the item lock and state guards: the first valid action wins and later ones get `INVALID_STATE`, `MARKET_CLOSED`, `CHALLENGE_EXPIRED` or `DISPUTE_WINDOW_CLOSED` ([state machines §8.2](domain-state-machines.md#82-races-and-their-outcomes)). |
| OC-7 Conditional `GET` | `If-None-Match`/`304` is not supported in the MVP. No market, comment or aggregate resource carries `ETag` or `Last-Modified` (§8.4). Authenticated JSON responses carry `Cache-Control: no-store`. |

## 7. Time

| Rule | Statement |
|---|---|
| TM-1 | Every JSON response — success envelope and problem — contains `server_time`: the database clock (`clock_timestamp()`) when the response was produced; for a write, at or after the recorded `t` of the action (TIME-1, TIME-6). Clients base countdowns on it ([frontend §6.5](frontend-integration.md#65-countdowns-from-server_time)). Replays carry the original value (ID-4). |
| TM-2 | Timestamps are RFC 3339 in UTC with the `Z` suffix. The server emits microsecond precision (`2026-12-02T10:30:00.123456Z`); inputs may carry 0–6 fractional digits and MUST use `Z` (offsets are rejected by the schema pattern, so no time-zone ambiguity reaches the server). |
| TM-3 | Durations are ISO 8601 with days and hours only (`PT48H`, `P7D`, `PT1H`); storage uses integer seconds. |
| TM-4 | Deadlines are exclusive and decided by the database clock after the item lock ([TIME-1, TIME-3](domain-state-machines.md#2-authoritative-time)). A request's `t` is its own; retrying never extends a deadline. Validation of future times (`close_at ≥ now + 15 min`) uses the same clock. |
| TM-5 | Names-hidden aggregates carry `as_of`, the batch boundary (`:00`/`:30` UTC or `close_at`), never a prediction time (PRV-A3). |

## 8. Privacy and authorization rules applied to every endpoint

### 8.1 Server-side enforcement

Every request is authorised by the server, in the service function, under the locks of
[state machines §8.1](domain-state-machines.md#81-lock-order-deadlock-avoidance): authenticate → resolve the item's
community → require an `ACTIVE` membership (SEC-P2) → community-role and item-role checks per the
[permission matrix](auth-and-security.md#72-permission-matrix) → state guards. **Frontend hiding is never an
authorization mechanism**: the client receives only data the caller may see, and the response schemas of
names-hidden views have no fields for data the caller may not see (§8.3), so a generated client cannot even
represent it.

### 8.2 `404` instead of `403`

| Situation | Response |
|---|---|
| Any community-scoped id (community, market, challenge, comment, evidence, member, invitation, report, log) when the caller is not an `ACTIVE` member of that community — including members who left or were removed | `404 NOT_FOUND` |
| A `PENDING_CONSENT` or `REJECTED` market, for anyone but its creator and subject | `404 NOT_FOUND` |
| Another user's session, passkey, receipt, export, notification or review request | `404 NOT_FOUND` |
| Any `/staff/…` operation called by a non-staff account | `404 NOT_FOUND` |
| An item visible to the caller, but the caller's community role does not allow the action | `403 FORBIDDEN` |
| An item visible to the caller, but an item role or eligibility guard fails | `403 NOT_ELIGIBLE` / `NOT_PARTICIPANT` / `RESOLVER_CANNOT_PREDICT` / `SUBJECT_CANNOT_PREDICT` (subject to §8.4) |

A `404` for a hidden resource is **byte-identical** to the `404` for a random non-existent id except for
`request_id`, `instance` and `server_time` (same `detail`, same headers, same timing class; T-SEC-20). Existence
checks run before validation, so a malformed body cannot be used to probe existence either.

### 8.3 Names-hidden markets

A *hidden fact* is whether a specific member has a position in a `NAMES_HIDDEN` market, and any detail or timing of
their predictions, forecasts or result ([privacy requirements §2](privacy-requirements.md#2-names-hidden-markets-rules-per-output-channel)).
Only the member and the operator may learn it. The API implements this structurally:

| Output | API rule | Contract mechanism |
|---|---|---|
| Market view | aggregates only, from the last published batch, only with ≥ 3 distinct predictors; counts as ranges `RANGE_3_4`, `RANGE_5_9`, `RANGE_10_PLUS`; shares and community probability rounded to 5 %; pool total rounded (50/100); multipliers from rounded shares; no field that changes on a prediction | `NamesHiddenMarket` (`unevaluatedProperties: false`) with `HiddenAggregates` = `AggregatesWithheld` (no count at all) or `AggregatesShown` |
| Per-person predictions | none | `listMarketPredictions` returns an empty page with `visibility: NAMES_HIDDEN` (`maxItems: 0`), identical for every caller and state |
| Payout estimate | from the published rounded share only, never the live pool | `PredictionQuoteResult` with `basis: PUBLISHED_BATCH` |
| Own position | full detail, only to the member | `my_position` |
| Comments | pseudonym "Participant n" (n random in 1…99, assigned at first prediction **or** first comment), resolver named | `PseudonymousComment`; `NamedComment` with `author_role: RESOLVER` |
| Dispute | claimants by pseudonym; votes as a tally after the vote closes; eligible-voter list and count never shown | `NamesHiddenMarketDispute` (no `votes`), `DisputeClaimant` |
| Evidence by claimants | pseudonym | `EvidenceAuthor` |
| Settlement | own line + frozen close-batch aggregates | `NamesHiddenMarketSettlement` (no `lines`) |
| Activity feed | only opened, closed, settled | `listCommunityActivity` (PRV-F1) |
| Notifications | no per-prediction notification; recipient sets do not depend on hidden facts | `NotificationKind` has no such kind (PRV-N1–N3) |
| Profiles, boards | other members: Open markets only; live boards exclude names-hidden contributions; finalised boards include them in season totals only | `MemberProfile`, `ResultsBoard`/`ForecastingBoard` with `finalised` (REP-H2/H3) |
| Balances | other members' balances never returned | only `MyMembership.balance` and `MemberProfile.private.balance` (PRV-T5) |
| Log, heads | no per-prediction entries; closed-market root only | `listLogEntries` (state machines §8.4) |
| Receipts, proofs | only the member's own | `listMyReceipts`, `listMyInclusionProofs` |
| Exports | own hidden data only | PRV-X1/X2 |
| Resolver/subject disclosure | only when the policy allows them to predict, from the published batch | `resolver_has_position`, `subject_has_position` (PRV-API3) |

The structural closure is tested by the validator (§11): an instance of a names-hidden view that contains a pool,
a predictor count, a participant list, other members' settlement lines or a voter list is **rejected by the
schema**.

### 8.4 Errors, headers and timing

| Rule | Statement |
|---|---|
| PE-1 | An error's status, code, `detail` and `params` never depend on another member's hidden facts (PRV-E1). They may depend on public item state and on the caller's own facts (PRV-E2). |
| PE-2 | **Fixed precedence for `placePrediction`**: (1) `401`/`403 CSRF_FAILED`; (2) `404` (non-member, unknown, pending market); (3) `400 VALIDATION_FAILED`; (4) `409 MARKET_CLOSED` (status ≠ `OPEN` or `t ≥ close_at` — public); (5) role conflicts from the published rules: `RESOLVER_CANNOT_PREDICT`, `SUBJECT_CANNOT_PREDICT`, `NOT_ELIGIBLE` for the named reviewer of a names-hidden market (PRV-R2); (6) `OTHER_SIDE` (own position); (7) `BELOW_MIN_STAKE`; (8) `OVER_STAKE_CAP` (own position); (9) `INSUFFICIENT_BALANCE` (own balance). The resolver of a market therefore gets the same `RESOLVER_CANNOT_PREDICT`, with the same text, whatever anyone else did. |
| PE-3 | Eligibility errors on `claimDispute`, `decideDispute`, `castDisputeVote`, `proposeResolution` (fallback admin), `cancelMarket` (admin) and `openDispute` depend only on the caller's own position and public roles (PRV-R3, PRV-R6). "Already claimed" (`INVALID_STATE`) reveals only that an admin claimed, which is public by design. |
| PE-4 | `Problem.params` carries only the caller's own limits (`max_additional_stake` = cap minus *own* position). |
| PE-5 | No `ETag`, `Last-Modified`, "last activity" or list order derived from prediction writes on any shared resource (PRV-T, PRV-T1, PRV-T2). |
| PE-6 | Response size and latency of names-hidden views do not vary with hidden facts beyond the published aggregates (the shape is fixed by the schema; aggregates are read from the stored batch, never computed on read). Residual: database latency under load is not normalised. |
| PE-7 | Rate-limit responses never say which key (email, IP, user) triggered them ([SEC-RL1](auth-and-security.md#61-where-limits-are-enforced)). |

### 8.5 Open issue: creator cancellation of a names-hidden market

Transition M6 lets the creator cancel "before the first prediction". In a names-hidden market the success or
failure of that request tells the creator whether anyone has predicted, with per-request timing — a hidden-fact
signal that bypasses batching and the ≥ 3 threshold (PRV-T). **Proposed rule (owner decision; not yet in the state
machines):** for `NAMES_HIDDEN` markets the creator may cancel only until the first aggregate batch boundary after
`opened_at`, regardless of predictions (any stakes are refunded by the event void); afterwards only an admin
without a position may cancel (M7). The contract is unaffected (same operation and codes); only the guard changes,
and `actions` never contains `CANCEL` on the basis of hidden facts.

### 8.6 Other privacy rules on every endpoint

- No email address of another user appears in any member-facing response; user ids appear only in the caller's
  own `Me` and in staff operations.
- `member_id` is per community (the membership id), so ids from two communities cannot be joined; `cmid` is the
  community-scoped id used in log entries ([spec conventions, identifiers](README.md#identifiers)).
- Reporter identity is never shown to community admins or the reported member (SEC-MO11).
- Identity reveal is an operator-only staff operation, audited, and the user is told (`staffRevealIdentity`,
  PRV-M2).
- Invitation previews contain no market content (REQ-C3) and are not cached (`Cache-Control: no-store`).
- Evidence images are served only through `getEvidenceContent` to members, with the headers of
  [SEC-EV6](auth-and-security.md#101-uploads); there are no public or pre-signed URLs.

## 9. Rate limits

| Rule | Statement |
|---|---|
| RL-1 | Limits and keys are defined in [auth §6.2](auth-and-security.md#62-limits-defaults); exceeding one → `429 RATE_LIMITED` with `Retry-After` (seconds) and `params.retry_after_seconds`. |
| RL-2 | Responses of rate-limited operations carry the IETF `RateLimit-Policy` and `RateLimit` header fields (draft-ietf-httpapi-ratelimit-headers, structured-field syntax), e.g. `RateLimit-Policy: "predictions";q=60;w=60` and `RateLimit: "predictions";r=12;t=30`. Only **user-keyed** limits are described; limits keyed by email or IP on public authentication operations are not advertised (enumeration, SEC-L12). The draft may change before publication; clients treat these headers as advisory and rely on `Retry-After` and the `429` status. |
| RL-3 | Proxy-level limits (requests per second, body size) can answer before the application; such a `429`/`413` may not be a problem object, so clients key on the HTTP status. |
| RL-4 | Business limits that are not rates (stake cap, ≤ 5 owned communities, ≤ 50 unexpired invitations, ≤ 10 evidence items, ≤ 3 pending review requests) use their own codes or `VALIDATION_FAILED`, not `429`, except where auth §6.2 defines them as rate limits (e.g. 3 unexpired login requests). |

Operation → limit (defaults; values are configuration):

| Operations | Limit (auth §6.2) |
|---|---|
| `requestEmailLogin` | 3 unexpired per address; 5/h, 10/day per address; 20/h per IP |
| `verifyLoginCode`, `verifyStepUpCode` | 5 wrong per request; 10 wrong/h per address; 30 wrong/h per IP |
| `previewLoginLink`, `consumeLoginLink` | 30/h per IP |
| `requestStepUpCode` | 5/h per session |
| `requestEmailChange` | 3 per 30 days |
| `finishPasskeyRegistration` | 10/day |
| `getInvitationPreview` | failed lookups 10/h per IP; successes 60/h per IP |
| `createInvitation` | 20/day per creator per community |
| `acceptInvitation` | 10/day per user; 30/day per community |
| `createCommunity` | 3/day |
| `createMarket` | 10/day per member per community; 20/day per user |
| `createChallenge` | 10/day per proposer; ≤ 3 `OPEN` per proposer–opponent pair |
| `placePrediction` | 60/min and 500/day per user |
| `reviseForecast` | 30/h per user per market |
| `postComment`, `editComment` | 10/min, 200/day per user; 30/h per user per item |
| `reportContent` | 20/day per user |
| `createEvidenceUpload` | 30/day per user; 50/day per community |
| `requestDataExport` | 2/day per user; 1 in progress |
| `requestAccountDeletion` | 3/day per user |
| `staffRevealIdentity` | 3/day per operator |

## 10. Mapping from the prototype

Brief mapping for the M0.4.1 prototype; the full screen-by-screen plan is in
[frontend integration](frontend-integration.md).

| Prototype action (`logic.ts`) | Operation(s) |
|---|---|
| `ONBOARD` | `requestEmailLogin` → `consumeLoginLink` / `verifyLoginCode` → `completeSignup`; later `updateMe` |
| `JOIN` | `getInvitationPreview` → `acceptInvitation` |
| `PLACE` | `quotePrediction` → `placePrediction` (the prototype's free-text `reason` is dropped from the MVP: not in REQ-P1; comments serve the purpose, [frontend §2.2](frontend-integration.md#22-mock-only-not-copied-or-deleted-during-m17)) |
| `REVISE` | `reviseForecast` |
| `CREATE_MARKET` | `createMarket` (`201` created or `202` held for review) |
| `CLARIFY` | `addClarification` |
| `COMMENT` | `postComment` (`editComment`, `deleteComment`, admin `hideComment`) |
| `PROPOSE` | `createEvidenceUpload` (images) → `proposeResolution` |
| `ADD_EVIDENCE` | `addEvidence` |
| `DISPUTE` | `openDispute` (opens or joins) |
| `DECIDE` | `claimDispute` (admin step) → `decideDispute` |
| `VOTE` | `castDisputeVote` |
| `CANCEL_MARKET` | `cancelMarket` |
| `CREATE_CHALLENGE` | `createChallenge` |
| `ACCEPT_CHALLENGE` | `quoteChallengeAcceptance` → `acceptChallenge` (echo `terms`) |
| `DECLINE_CHALLENGE` / `WITHDRAW_CHALLENGE` / `CANCEL_CONSENT` | `declineChallenge` / `withdrawChallenge` / `consentToCancelChallenge` |
| `PROPOSE_CHALLENGE` | `proposeChallengeOutcome` |
| `RESPOND_CHALLENGE` (`confirmed` / `disagreed`) | `confirmChallengeOutcome` / `disputeChallengeOutcome`, then `nominateChallengeDecider` |
| `ARBITER_DECIDE` | `decideChallenge` |
| `UPDATE_SETTINGS` | `getCommunity` (`ETag`) → `updateCommunity` (`If-Match`) |
| `FINALIZE_NOW`, `TICK`, `ACT_AS`, `PROTO` | none (time is the database clock; identity is the session) |

| Prototype selector or screen | Operation(s) |
|---|---|
| `balance` | `getCommunity` → `my_membership.balance` |
| `marketStatus`, `challengeStatus` | `status` fields (server enums) |
| `hiddenAggregates`, `hiddenBatchCutoff`, `communityProbability` | `NamesHiddenMarket.aggregates` / `OpenMarket.pool` (server-computed) |
| `visibleParticipants` | `listMarketPredictions` |
| `tasksFor` ("Waiting for you") | `listMyTasks` |
| `recentActivity` | `listCommunityActivity` |
| `economicBoard` / `forecastBoard` | `getResultsBoard` / `getForecastingBoard` |
| `myMarkets` / `myChallenges` | `listMarkets?view=MINE`, `listMyPredictions` / `listMyChallenges` |
| Screen 15 profile | `getMemberProfile` |
| Screen 18 points history | `listPointsHistory` |
| Screen 19 settings | `getCommunity`, `updateCommunity`, `listInvitations`, `createInvitation`, `revokeInvitation`, `listMembers`, `changeMemberRole`, `removeMember`, `transferOwnership`, `closeCommunity` |
| Screen 20 receipts | `listMyReceipts`, `getReceipt`, `getLatestSignedHead`, `listMyInclusionProofs`, `getVerificationKeys` |
| Market history | `listLogEntries?item_id=` |

## 11. Validation

`docs/spec/tools/validate_openapi.sh` runs three independent checks with pinned versions and exits non-zero on any
error:

| Step | Tool (pinned) | Checks |
|---|---|---|
| 1 | `openapi-spec-validator` 0.9.0 (Python, via `uv`) | OpenAPI 3.1 document structure and JSON Schema 2020-12 dialect |
| 2 | `@redocly/cli` 2.77.0 `lint` (Node.js, via `npx`), built-in `recommended` ruleset | independent parser, `$ref` resolution, unused components, enum/type consistency, operation rules |
| 3 | contract checks (`jsonschema` 4.26.0, `PyYAML` 6.0.3) | unique `operationId`s; every session write has `Idempotency-Key` (except §5.1) and a `422`; every community-scoped path documents `404`; no `type: number`; 28 instance cases proving that names-hidden views reject pools, counts, participant and voter lists and other members' settlement lines, and that points, probabilities and rationals reject out-of-range values |

Result on this version: all three steps pass with **0 errors and 0 warnings**. One defect was found only by step 2
during authoring: YAML 1.1 parsers read an unquoted `YES`/`NO`/`OFF` as booleans; enum values `'YES'`, `'NO'`,
`'OFF'` are therefore quoted in the document, and editors MUST keep them quoted.

## 12. Decisions and cross-document items

| # | Decision in this contract | Alternatives | Owner attention |
|---|---|---|---|
| API-D1 | RFC 9457 problem objects with a stable `code`, `params`, `request_id` | flat `{code, message, params, request_id}` | — (adopted by [frontend §5](frontend-integration.md#5-errors), [test strategy](test-strategy.md) T-API-03 and [roadmap](m1-roadmap.md) M1.2) |
| API-D2 | Envelope `{data, server_time}` on every success | `server_time` as a header only | — |
| API-D3 | Display ratios as exact rationals (§1.3) | decimal strings; omit | — |
| API-D4 | Names-hidden views as separate closed schemas (`oneOf` by `visibility`) | one schema with nullable fields | — |
| API-D5 | One `openDispute` for open and join (two participants disputing at once both succeed) | separate `openDispute`/`joinDispute` (the second racer would get `INVALID_STATE` and need a retry) | — |
| API-D6 | Evidence images: upload first (`createEvidenceUpload`, synchronous re-encoding), then reference `upload_id`; unreferenced uploads expire after 24 h | images inline in the proposal request (multipart with JSON); pre-signed object-store URLs (excluded by SEC-EV6) | — |
| API-D7 | Payout estimates via `quotePrediction`; names-hidden estimates only from published rounded shares | client-side computation from the pool (impossible for names-hidden without leaking) | — |
| API-D8 | Only successful outcomes are stored under an idempotency key (ID-7) | also store `4xx` (Stripe-style) — would make a retry after a transient business error return the stale error for 24 h | — |
| API-D9 | Operator corrections (REQ-R8) are not an HTTP operation in the MVP; they are a server-side procedure ([accounting](accounting-invariants.md)) | staff endpoint | owner, if the staff console should offer it |
| API-D10 | Deprecation notice ≥ 30 days in the alpha, ≥ 90 days later (API-V5) | — | owner |
| API-D11 | Creator cancellation in names-hidden markets (§8.5) | keep M6 as is and accept the leak | **owner** |
