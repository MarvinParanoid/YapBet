# Authentication, Authorization and Security

Status: **REVISED (M0.5.1, YapChain-first), awaiting owner acceptance**. Normative for the closed alpha on
native YapChain testnet YAP ([YapChain-first architecture](../architecture/yapchain-first.md), Model A: reserve-backed
YAP ledger with a self-custody exit). Refines the M0.3
[threat model](../architecture/threat-model.md) (threats T1–T20), [system design §5](../architecture/system-design.md#5-authentication-and-authorization)
and [deployment §7](../architecture/deployment.md#7-secrets). Privacy rules for names-hidden markets, the data
inventory and retention are in [privacy requirements](privacy-requirements.md); this document refers to them by
`PRV-…` id. Error codes (`NOT_FOUND`, `FORBIDDEN`, `NOT_ELIGIBLE`, `RATE_LIMITED`, …) are defined in the
[API contract](api.md); tables and constraints in [database design](database-design.md); log and receipt formats in
[canonical formats](canonical-formats.md); host setup in [deployment and operations](deployment-and-operations.md).

Requirements are numbered `SEC-<area><n>`. Items marked **(D5)**, **(D9)** or **(owner)** follow a recommended
default that needs owner approval; items marked **(legal)** are blocked on the legal review listed in §13.

Nothing in this document makes YapBet anonymous, solvent by proof, or legally compliant. Names-hidden markets are an
interface-level rule: the operator always knows who predicted what ([privacy model §1](../architecture/privacy-model.md#1-baseline-facts)).
Reserve reports and balance statements are consistency claims by the operator, not proofs of solvency
([YapChain-first §5.4](../architecture/yapchain-first.md#54-reserve-identity-and-solvency)).

**Application authentication is not transaction authorization.** Email login, email codes and passkeys
authenticate a person to YapBet only. They never sign, authorize or derive YapChain transactions. YapBet never holds
or generates user signing keys (REQ-B8); members sign deposits in their own wallet (YapChain CLI today, YapWallet
later); YapBet's own reserve and anchor transactions are signed only by the chain gateway (§8.4). There is no browser
signing.

## 1. Scope, assumptions and threat coverage

| Assumption | Consequence |
|---|---|
| One VPS, one solo operator, closed alpha of a handful of communities with 2–30 members | controls are chosen for low operating effort; no 24/7 response is assumed |
| Balances are **testnet YAP** held by YapBet on the member's behalf and withdrawable to any wallet (REQ-B1, REQ-W4). Testnet YAP has no market value, but it is transferable on YapChain | account takeover, sybil accounts and staff or host compromise can now **move YAP off YapBet irreversibly** (withdrawals, grant farming, reserve theft). Controls on the exit path (§12.3), the gateway (§8.4) and reserve keys (§9.3) are therefore stronger than for a points product; the legal assessment may change (§13, L12–L17) |
| YapBet runs its own YapChain full node; YapChain has no light client or state proofs ([YapChain-first §1](../architecture/yapchain-first.md#1-yapchain-capabilities-inspected-read-only)) | credits, payouts and non-execution are decided only on answers from YapBet's own node (REQ-N11); a second independent node confirms large deposits (DEP-4) |
| Every YapChain transaction is public and final | deposits and withdrawals link a member's address to YapBet's reserve publicly (privacy requirements); an erroneous payout cannot be reversed by YapBet |
| Same-origin SPA and API behind Caddy (`https://<app-host>`) | cookies are `__Host-` prefixed, no CORS is enabled, CSP can be strict |
| The operator, the VPS provider and the OS are trusted but fallible ([threat model §2](../architecture/threat-model.md#2-trust-assumptions)) | detection (audit log, signed community log), not prevention, against the operator |

Threat → section map: T1 §6, §11, §12 · T2 §7, §8 · T3 §12 · T4 §7 · T5 §8, §9 · T6 §12.3 · T7 §5 · T8 §8.2, §9 ·
T9/T20 §9.2 · T10 §1.1, §8.4 · T11 §1.1 · T12 §9 · T13 §8.4 · T14 §8.4, §9.3, §12.3 · T15 §1.1, §12.3 ·
T16 [privacy requirements](privacy-requirements.md) · T17 §11, §12 · T18 §6.3, §6.4 · T19 §6.

### 1.1 YapChain-specific threats (M0.5.1)

Threat ids from the [threat model](../architecture/threat-model.md) where one exists; `TY…` are added here. Lifecycle
rules referenced as DEP-, WD- and intent states are in [state machines §11](domain-state-machines.md#11-yap-flows-deposits-withdrawals-chain-intents-grants).

| # | Threat | Controls | Residual |
|---|---|---|---|
| T14 | **Reserve theft** through theft of the hot reserve key or compromise of the gateway host | hot/cold split; the hot reserve holds at most the configured cap; cold key offline (§9.3); gateway isolated as its own OS user, process and DB role (§8.4); per-user and daily limits re-checked by the gateway (SEC-W6); staff review above a threshold (SEC-W7); alerts on every reserve transaction that does not match an obligation (SEC-GW7) | loss **up to the hot cap** plus whatever is signed before detection; members' balances are then not fully backed (T15) |
| T15 | **Insolvency** (bug, theft, out-of-band spending, double-counted reserve) | reserve identity checked at every reconciliation; a failed check freezes withdrawals and settlement (REQ-W6, SEC-W9); daily signed reserve report and per-member balance statements (REQ-W8) | the operator can omit liabilities or hide obligations; members can check only that their own line is included; **no proof of solvency** is claimed. Insolvency affects all members (Model A) |
| T13 / TY1 | **Foreign use of a reserve nonce** (`nonce(sender) > n` while our `yap_tx_id` did not execute): key compromise or out-of-band signing | intent state `HALTED`: all signing by that sender stops, withdrawals freeze, the operator is paged (SEC-GW6); recovery is a manual, audited procedure (key rotation §9.3) | funds moved by the foreign transaction are lost |
| T10 / TY2 | **Own-node trust**: the own full node lags, is forked, is eclipsed (fed a false chain by its peers) or is compromised, and reports deposits or non-execution that did not happen | network identity check (`chain_id`, genesis hash) before every signing; credits only from final blocks with code 0 on the own node; second independent node for deposits above the threshold (DEP-4); non-execution only by the protocol proof, never from an empty answer; node peers pinned to known validators where possible; alert if the node's latest block time lags the wall clock by > 15 min | both nodes operated by YapBet; a compromise of the host running both defeats the cross-check |
| T11 | **Chain halt** (quorum loss) | play continues (stakes are internal); deposits stay "on their way", withdrawals queue (WD-5), anchors queue; signed bytes persisted so nothing is lost on node restart | delayed exits; the member cannot leave while the chain is halted |
| TY3 | **Deposit-code phishing**: someone persuades a member to send YAP with an attacker's deposit code, or to reveal their own code | codes are random and shown only to their owner (SEC-DC1–DC5); deposit screens show "only use the code shown on this screen, inside YapBet"; YapBet never asks for a code by email or chat; a code credits whoever owns it, so a member who uses another member's code pays that member | social engineering is not preventable; YapBet does not reverse a correctly attributed deposit |
| TY4 | **Address substitution** by malware, clipboard hijacking or a look-alike address | addresses entered once and stored (no free-text address on the withdrawal form); full address and its first/last characters shown on confirmation and in the notification email (SEC-W3); unverified addresses wait 24 h (SEC-W4) and can be revoked during that time; network HRP and Bech32m checksum checked (`ADDRESS_INVALID`) | malware on the member's device that also controls their mailbox |
| TY5 | **Account takeover → withdrawal**: an attacker with the member's session and mailbox adds their own address and withdraws | step-up for adding an address and for every withdrawal (SEC-W1, SEC-W2); 24 h cooling-off for unverified addresses (SEC-W4); email on address add, address verification and every withdrawal request (SEC-W3); revoking an address cancels waiting withdrawals to it (SEC-W5); per-user daily limit (SEC-W6); staff review thresholds (SEC-W7); security hold after an email change (SEC-W8) | **the attacker can verify their own address** by depositing a small amount from it with the victim's deposit code (visible in the victim's session), which lifts the cooling-off; with the mailbox under control the attacker can also pass step-up. Mitigated, not prevented, by SEC-W7 and SEC-W8 and the notifications; this is the main residual risk of the exit path |
| TY6 | **Grant farming**: sybil accounts created through invitations to collect welcome grants and withdraw them | §6.4 | at most the per-inviter, per-community and daily caps until staff notice; never more than the grant budget |
| TY7 | **Staff abuse** of attribution, returns and approvals | staff wallet actions OPERATOR-only (except freeze), passkey step-up, mandatory reason, audit events (§8.3); attribution only to the member who proves control of the sender address; returns only to the sending address (SEC-W12) | a malicious operator controls the gateway anyway (trust assumption) |

## 2. Authentication approach

### 2.1 Requirements on the approach

| Need | Source |
|---|---|
| No passwords; email one-time link + code; optional passkeys as an additional login method | REQ-A2, D5 |
| RU and EN emails and pages from the same i18n catalogue as the app | REQ-B6, D10 |
| Minimal personal data; no processor beyond what is unavoidable (the email sender is unavoidable) | privacy, legal blockers §13 |
| Operable by one person on a 2–4 GB VPS; nothing that needs its own on-call | deployment §2 |
| Account data in the same PostgreSQL as the rest of the app, so export, deletion and backup are one procedure | REQ-V2, REQ-V3 |
| No federation (OIDC/SAML), no social login, no SMS in the alpha | D5 (Telegram Login later) |

### 2.2 Options evaluated

Facts verified on **2026-12-02** (GitHub REST API `releases/latest` and repository metadata, PyPI JSON API and
the pages cited). Facts not verified in this session are marked *(unverified)*.

| Option | Licence / form | Status found | Passwordless and passkeys | Fit for YapBet |
|---|---|---|---|---|
| **Ory Kratos** (self-hosted) | Apache-2.0, Go service | latest release v26.2.0 (2026-03-20); repository active (last push 2026-07-29) [1] | one-time email code login (`selfservice.methods.code.passwordless_enabled`) [2]; passkeys listed as a feature; magic link listed [1] | good technical fit, mature; but a second service with its own schema, migrations, templates and upgrade cadence; user data split from app data |
| **Keycloak** (self-hosted) | Apache-2.0, Java | 26.8.2 (2026-11-05), very active [1] | passkeys officially supported since 26.4.0 with conditional UI [3]; email-OTP-only login needs extensions *(unverified)* | heavy for a 2–4 GB host (JVM); OIDC redirect flow and themes add work; designed for organisations, not a single app |
| **Authentik** (self-hosted) | MIT core; `authentik/enterprise/` under a separate licence [4] | 2026.8.7 (2026-11-25), very active [1] | WebAuthn/passkey autofill (≥ 2025.12); email one-time code as an authenticator device; no magic-link stage found [5] | Python/Django server plus worker; OIDC integration required; more than the need |
| **Zitadel** (self-hosted or cloud) | AGPL-3.0 (with Apache/MIT exceptions for some directories) [6] | v4.21.0 (2026-12-01), very active [1] | passkeys; email OTP listed as MFA, standalone passwordless email OTP not confirmed [6] | AGPL obligations for modified versions; separate service; same split-data issue |
| **Supabase Auth** (GoTrue; self-hosted or hosted) | MIT [1] | v2.199.0 (2026-11-25) [1] | email OTP and magic link *(unverified in this session)* | built around the Supabase stack and JWTs; self-hosting it alone is unusual; hosted = third-party processor |
| **Auth0** (hosted) | proprietary SaaS | — | email magic link (Classic Login only; request and response must be in the same browser) and email OTP; passkeys for database connections [7] | third-party processor (Okta, US); region choice *(unverified)*; vendor templates and pricing |
| **Clerk** (hosted) | proprietary SaaS | — | email codes (10-minute validity in prebuilt components) [8] | Clerk's security page states that regional data residency is not offered and data is US-hosted [8]; third-party processor |
| **WorkOS AuthKit** (hosted) | proprietary SaaS | — | magic auth and passkeys *(unverified)* | third-party processor (US); built for B2B SSO, which YapBet does not need |
| **In-app on established libraries** | Python stdlib (`secrets`, `hmac`, `hashlib`), **py_webauthn** (BSD-3-Clause), PostgreSQL | py_webauthn 3.0.1 (2026-09-25), active; requires Python ≥ 3.10 [9] | email link + code implemented as below; passkeys via py_webauthn | smallest surface; one database; RU/EN emails from the app catalogue; no extra service; the team owns ~1 000 lines of security-critical code |
| **FastAPI-Users** | MIT | 15.0.5 (2026-03-27); README states the project is **in maintenance mode** — security and dependency updates continue, **no new features**; maintainers are building a successor toolkit [10] | password-centred with OAuth; no built-in email one-time code or passkeys | **not recommended**: wrong model (passwords) and no feature development |

Sources (all accessed 2026-12-02):
[1] GitHub REST API `https://api.github.com/repos/{ory/kratos, keycloak/keycloak, goauthentik/authentik, zitadel/zitadel, supabase/auth}` and `/releases/latest`;
[2] https://www.ory.com/docs/kratos/passwordless/one-time-code ;
[3] https://www.keycloak.org/2025/09/passkeys-support-26-4 and https://www.keycloak.org/2025/09/keycloak-2640-released ;
[4] https://raw.githubusercontent.com/goauthentik/authentik/main/LICENSE ;
[5] https://docs.goauthentik.io/add-secure-apps/flows-stages/stages/authenticator_webauthn/ and https://docs.goauthentik.io/docs/add-secure-apps/flows-stages/stages/authenticator_email/ ;
[6] https://github.com/zitadel/zitadel ;
[7] https://auth0.com/docs/authenticate/passwordless/authentication-methods/email-magic-link ;
[8] https://clerk.com/security ;
[9] https://github.com/duo-labs/py_webauthn , https://pypi.org/pypi/webauthn/json (release notes v3.0.0: ML-DSA support, EdDSA preferred, duplicate-key CBOR rejected; v3.0.1: stricter attestation-format checks);
[10] https://github.com/fastapi-users/fastapi-users , https://pypi.org/pypi/fastapi-users/json .

### 2.3 Recommendation (needs owner approval, D5)

| ID | Requirement |
|---|---|
| SEC-AU1 | **Recommended: in-app implementation** in the FastAPI monolith on established primitives — `secrets.token_bytes`, HMAC-SHA-256 and SHA-256 from the Python standard library, server-side sessions in PostgreSQL, the synchroniser-token CSRF pattern, and **py_webauthn 3.x** for passkeys. No identity server, no hosted identity provider. **(D5, owner)** |
| SEC-AU2 | Rationale: the alpha needs exactly two credential types (email one-time token, passkey) and no federation; one database keeps export, deletion, backup and restore in one procedure; the only external processor is the email sender; RU/EN templates live in the app catalogue; nothing to operate beyond the app. Risk accepted: security-critical code is owned by the project; mitigated by this specification, the tests in §14 and an external review of the auth module before the alpha. |
| SEC-AU3 | **Main alternative: Ory Kratos self-hosted** (Apache-2.0, email-code passwordless, passkeys). Switch to it if any of these become requirements: passwords, social/OIDC login, SAML, or a second application sharing accounts. Cost: a second service and schema, template work for RU/EN, account data split across two schemas for export and deletion. |
| SEC-AU4 | Hosted providers (Auth0, Clerk, WorkOS, Supabase hosted) are **not recommended** for the alpha: each adds a third-party processor holding every member's email and login history, typically outside the region chosen in REQ-N8 (Clerk states no regional residency [8]), which makes the open data-protection questions (§13, items L3–L6) harder. FastAPI-Users is not used (maintenance mode, password model [10]). |
| SEC-AU5 | Code that implements token generation, hashing, comparison and WebAuthn verification MUST NOT be hand-rolled beyond calling these libraries: comparisons use `hmac.compare_digest`; randomness uses `secrets`; WebAuthn parsing and verification use py_webauthn only. |
| SEC-AU6 | Dependencies of the auth module (py_webauthn, `cryptography`, `cbor2`) are pinned with hashes in the lockfile, monitored for advisories, and updated within 7 days of a security release. |

## 3. Email one-time login, sign-up, recovery and invitations

### 3.1 Login request

Flow: the member enters an email address → the server answers identically for every address → the email contains
(a) a link and (b) an 8-digit code → the member either opens the link (any device) or types the code (in the
browser that asked).

| ID | Requirement |
|---|---|
| SEC-L1 | `POST /auth/login-requests` with `{email, locale}` always returns `202` with the same body and a `login_request_handle` (random 128-bit, returned in a `__Host-yb_login` cookie, `Secure; HttpOnly; SameSite=Strict; Path=/; Max-Age=900`), whether or not an account exists, whether or not an email is sent, and whether or not the address is suspended. Only rate limits (§6) produce a different response, and they apply identically to known and unknown addresses. |
| SEC-L2 | The email is written to the outbox in the request transaction and sent by the worker, so response time does not depend on account existence or SMTP latency. For an unknown address the email is a **sign-up** email (same link/code mechanics, landing on account creation, §3.3); for a known address it is a **login** email. For a `SUSPENDED` account the email says the account is suspended and how to contact the operator; for `DELETED` accounts the address is treated as unknown. |
| SEC-L3 | Email addresses are normalised for lookup: trimmed, domain lower-cased and IDNA-encoded, local part kept as entered but compared case-insensitively. No provider-specific folding (dots, `+tags`). One account per normalised address (REQ-A1). |
| SEC-L4 | **Link token**: 256 bits from `secrets.token_bytes(32)`, base64url. Stored only as `SHA-256(token)` (high entropy, so an unkeyed hash suffices). |
| SEC-L5 | **Code**: 8 decimal digits, uniformly random (`secrets.randbelow(10**8)`), shown as `1234 5678`. Stored only as `HMAC-SHA-256(k_session, "yapbet/v1/login-code" ‖ login_request_id ‖ code)`, so a database leak alone does not allow offline brute force of live codes. |
| SEC-L6 | **TTL 15 minutes** from issue (system design §5), evaluated with the database clock. Expired requests are deleted by the `retention` job 24 h after expiry. |
| SEC-L7 | **Single use**: the link token and code of one request are consumed together by one atomic `UPDATE … SET consumed_at = now() WHERE id = … AND consumed_at IS NULL AND expires_at > now() RETURNING …`. A successful login with any request consumes **all** outstanding requests for that address. |
| SEC-L8 | **Attempt limits**: a login request is invalidated after **5** wrong codes; at most **10** wrong codes per address per hour and **30** per IP per hour across requests (§6). At most **3** unexpired requests per address; a fourth is refused with `RATE_LIMITED`. Guess probability per address per hour ≤ 10 / 10⁸. |
| SEC-L9 | **Email scanners**: the link has the form `https://<app-host>/auth/verify#t=<token>`. The token is in the **fragment**, so it never reaches the server, proxy logs or `Referer`. `GET /auth/verify` serves the static SPA only and changes no state. The page shows "Sign in as `m***@example.org`?" (masked address returned by `POST /auth/login-links/preview`, which does not consume the token) and a button; only the button's `POST /auth/login-links/consume` with the token in the JSON body logs in. No auto-submit. |
| SEC-L10 | **Browser binding — decision**: the **code is bound** to the requesting browser (verification requires the `__Host-yb_login` handle; the code alone is useless elsewhere). The **link is not bound**: it works in any browser, because members commonly request on a laptop and open mail on a phone, and same-browser binding makes such flows fail (Auth0 documents this limitation for its magic links [7]). Compensating controls: the link is only usable for 15 min, once, from the mailbox; the confirmation page shows the target account; if the link is opened in a browser without the matching handle, the page additionally says "This will sign in **this** device" and the new session is labelled "signed in by email link on another device" in the session list and in a security email to the account. |
| SEC-L11 | **Login CSRF / account swap**: because the confirmation page always shows the account being signed into, an attacker who sends a victim their own login link cannot silently log the victim into the attacker's account. Login endpoints require the Origin check of §5.1 (no session CSRF token exists yet). |
| SEC-L12 | **Enumeration resistance** applies to every unauthenticated endpoint: login, sign-up, invitation preview (§3.5) and the email-change flow return the same shape, status and timing class for existing and non-existing accounts. Tests T-SEC-02 and T-SEC-03 (§14). |
| SEC-L13 | Emails contain no tracking pixels, no third-party links and no content from communities; subject lines are fixed per template and locale ("Your YapBet sign-in code" / «Код входа в YapBet»). The code appears in the body, not in the subject, so it is not shown on lock-screen previews by default. |
| SEC-L14 | Every successful login creates a new session (§4) and an audit event (§8.3); every login from a new device class sends a security notice email (no IP address or location in it). |

### 3.2 Email change

| ID | Requirement |
|---|---|
| SEC-E1 | Requires a session with recent authentication (step-up, §4.3). |
| SEC-E2 | The member enters the new address. If the new address belongs to another account, the response is identical to success (enumeration) and the new address receives a notice "someone tried to add this address; you already have an account" instead of a code. |
| SEC-E3 | A code (8 digits, 15 min, 5 attempts, as SEC-L5–L8) is sent to the **new** address and entered in the same session. Proof of the **old** address is the step-up itself when it was done by email code; if the step-up was by passkey, a code to the old address is also required. This satisfies "confirmation of both addresses" (REQ-A3). |
| SEC-E4 | On success: the address changes atomically; all other sessions are revoked; the session is rotated; a notice is sent to the **old** address ("your address was changed to `n***@…`; if this was not you, contact <operator address>"); audit event `ACCOUNT_EMAIL_CHANGED`. |
| SEC-E5 | Maximum 3 email changes per account per 30 days (§6). |

### 3.3 Sign-up

| ID | Requirement |
|---|---|
| SEC-S1 | An account is created only after the sign-up link or code is verified, and only together with: display name (1–40 characters, Unicode letters/digits/spaces/basic punctuation, NFC-normalised, no control or bidi-override characters), confirmation of the minimum age (configured threshold, default 18, D14, **(legal)**), acceptance of the terms and privacy notice version (stored with timestamp and version). |
| SEC-S2 | Age is self-declared in the MVP (system design §5). No date of birth is stored; only `age_confirmed_at` and the threshold value in force. The verification standard is a legal blocker (§13, L1). |
| SEC-S3 | Sign-up is not by itself a way into any community: without an invitation a new account sees only "create a community" (REQ-C1) and its own settings. |

### 3.4 Account recovery

| ID | Requirement |
|---|---|
| SEC-R1 | **No automated recovery** in the alpha. Access to the account email is the account. Passkeys are an additional login method only; they do not reset or replace the email. |
| SEC-R2 | A member who can still log in (session or passkey) but has lost the mailbox may change the email only if they can complete SEC-E3; otherwise SEC-R3 applies. |
| SEC-R3 | **Operator-assisted procedure** (written in the operations runbook, [deployment and operations](deployment-and-operations.md)): (1) the person writes to the operator from the new address; (2) the operator moves the account to the new address **only** if the person proves control of the account by logging in with a registered passkey or from an existing session and confirming the request in-app (a "pending operator email change" visible in the account); (3) a 72-hour delay with a notice to the old address, during which any session of the account can cancel the change; (4) audit event `STAFF_EMAIL_REASSIGNED` with the ticket reference. The operator MUST NOT move an account on the basis of knowledge questions, community-admin vouching or identity documents. |
| SEC-R4 | If SEC-R3 is impossible, the answer is a new account. Consequence stated to the person: the old account's YAP balance and history remain under the old account and **cannot be moved** to the new one by the operator (an operator-side transfer between accounts would be a custodial transfer based on unverifiable claims, and REQ-B2 excludes member-to-member transfers); YAP already sent to a wallet the person controls is unaffected; the communities can invite the new account; the new account receives **no second welcome grant** if the operator links it to the old account, otherwise it may (accepted sybil effect, §6.3). Whether unrecoverable balances must eventually be handled in another way is a legal question (§13, L17). |
| SEC-R5 | YapBet account recovery never recovers wallet keys: YapChain has no mnemonic or key rotation, so a lost wallet key loses the YAP in that wallet ([YapChain-first §4.5](../architecture/yapchain-first.md#45-recovery-lost-keys-multiple-devices)). YAP held in YapBet stays withdrawable to a newly registered address (SEC-W4 cooling-off applies). The SPA shows a wallet-backup reminder before the first withdrawal. |

### 3.5 Invitation security

| ID | Requirement |
|---|---|
| SEC-I1 | Invitation codes are 128 bits from `secrets`, encoded base32 without padding (26 characters), carried in the link path `https://<app-host>/i/<code>`. Stored only as `SHA-256(code)`. |
| SEC-I2 | Each invitation has `expires_at` (default 7 days, max 30), `max_uses` (default 1, max 50), `uses`, `revoked_at`, `created_by`, `community_id`; creation, revocation and each use are audit events and appear in the community log as specified in [canonical formats](canonical-formats.md). At most 50 unexpired invitations per community. |
| SEC-I3 | **Preview** (`GET /invitations/{code}` — public, no session required) returns only: community name, member count, house rules, language, inviter's display name. It does **not** mention YAP, balances or the welcome grant (no inducement in an unauthenticated page; §13, L12). No markets, challenges, comments, member lists, logs or balances (REQ-C3). The response has `Cache-Control: no-store` and `Referrer-Policy: no-referrer`. |
| SEC-I4 | Unknown codes → `NOT_FOUND`. Known codes that are expired, revoked or used up MAY return a specific reason (only a holder of a real code can see it; 128-bit codes cannot be enumerated). Failed lookups count against the per-IP limit (§6). |
| SEC-I5 | **Joining requires login**: an unauthenticated visitor sees the preview and "sign in / sign up to join"; the code is kept in `sessionStorage` (never sent to third parties) and resubmitted after login. Joining is `POST /invitations/{code}/join` with the session, CSRF token, and acceptance of the house-rules version. Under the community lock: re-check validity, `uses < max_uses`, increment `uses`, create or reactivate membership. Joining never creates or moves YAP (REQ-C4); the only exception is the caller's **first** invitation join, which decides the welcome grant once per user (§6.4, [state machines §11.4](domain-state-machines.md#114-welcome-grant)). |
| SEC-I6 | A member whose membership is `REMOVED` cannot rejoin through any invitation until an owner/admin explicitly lifts the removal (audit + community-log entry). A user who `LEFT` can rejoin with a valid invitation (no YAP moves; the YAP balance is per user, not per community, REQ-C4). |
| SEC-I7 | Revoking an invitation takes effect immediately; already-joined members are unaffected. Owners/admins see invitation metadata (created by, uses, expiry), never the code after creation (it is shown once at creation and can only be re-issued as a new invitation). |

## 4. Sessions, step-up and passkeys

### 4.1 Sessions

| ID | Requirement |
|---|---|
| SEC-SE1 | Sessions are **server-side** rows in PostgreSQL. The browser holds an opaque token: 256 bits from `secrets`, base64url. The database stores `HMAC-SHA-256(k_session, "yapbet/v1/session" ‖ token)` only. |
| SEC-SE2 | Cookie: `__Host-yb_session=<token>; Secure; HttpOnly; SameSite=Lax; Path=/` with no `Domain` attribute; `Max-Age` equal to the remaining absolute lifetime. No session data in the cookie, no JWTs, no `localStorage` tokens. |
| SEC-SE3 | Session row: `id`, `user_id`, `token_hash`, `created_at`, `last_seen_at` (updated at most once per 5 min), `authenticated_at` (last primary or step-up authentication), `auth_method` (`EMAIL_LINK`, `EMAIL_CODE`, `PASSKEY`), `idle_expires_at`, `absolute_expires_at`, `csrf_token_hash`, `user_agent_summary` (browser family + OS family only), `ip_hash` (§8.3), `revoked_at`, `revoked_reason`, `is_staff`. |
| SEC-SE4 | **Timeouts (owner)**: member sessions — idle **14 days**, absolute **60 days**; staff sessions — idle **30 minutes**, absolute **12 hours**. Expiry is checked on every request with the database clock. |
| SEC-SE5 | **Rotation**: a new token (and CSRF token) is issued and the old row revoked on login, on step-up, on email change, on passkey registration, and on any change of staff role. Community role changes do not rotate sessions (they are read from the database on each request). |
| SEC-SE6 | **List and revoke**: a user can list their active sessions (device summary, created, last seen, method, "this device") and revoke any; "log out everywhere" revokes all sessions including the current one. Revoking requires CSRF but not step-up. |
| SEC-SE7 | **Logout** revokes the row server-side and clears the cookie (`Max-Age=0`); a revoked or expired token is indistinguishable from an unknown one (`401 NOT_AUTHENTICATED`). |
| SEC-SE8 | Status changes force revocation of all sessions: `SUSPENDED`, the start of the deletion grace period `DELETION_PENDING` (a login during the grace period may only read the status, cancel deletion and log out, privacy requirements §7), `DELETED`, and operator-initiated revocation after a suspected compromise. A deletion request that enters **closing** does not revoke sessions: the member must be able to withdraw (PRV-DL2); the step-up for the request already rotated the session (SEC-SE5). |
| SEC-SE9 | At most 20 active sessions per user; creating a 21st revokes the least recently used. |

### 4.2 Passkeys (optional, login only)

| ID | Requirement |
|---|---|
| SEC-PK1 | Implemented with **py_webauthn ≥ 3.0** (SEC-AU1). Baseline is WebAuthn Level 2 as referenced by the library; Level 3 browser features (e.g. JSON serialisation helpers, conditional mediation / passkey autofill) are used where browsers support them and fall back gracefully. |
| SEC-PK2 | **RP ID** = the exact application host (e.g. `app.yapbet.example`), not the registrable parent domain, so no other subdomain can use the credentials. Expected origin = `https://<app-host>` exactly. Changing the host invalidates all passkeys (documented in operations). |
| SEC-PK3 | Registration requires a session with recent authentication (§4.3). Options: `attestation: "none"`, `userVerification: "preferred"` (members) / `"required"` (staff), `residentKey: "preferred"`, `excludeCredentials` = the user's existing credentials, algorithms as offered by the library (EdDSA, ES256, RS256). The user handle is a random 64-byte value per user, not the user id or email. |
| SEC-PK4 | Stored per credential: `credential_id` (unique), `public_key` (COSE), `sign_count`, `transports`, `backup_eligible`, `backup_state`, `aaguid` (informational only; attestation is not verified), `user_label` (user-chosen, ≤ 40 characters), `created_at`, `last_used_at`. No biometric or device data. |
| SEC-PK5 | Authentication uses a server-generated challenge (≥ 32 random bytes) stored server-side with a 5-minute TTL and single use. Discoverable (username-less) login and conditional UI are supported. A decreasing non-zero `sign_count` is logged as a security event and the user is notified; it does not block login (synced passkeys report 0). |
| SEC-PK6 | A user may hold up to 10 passkeys, list them, rename and delete them (deletion requires step-up). Passkeys never replace the email address and are not used for recovery (SEC-R1). |
| SEC-PK7 | Passkeys and email codes authenticate to YapBet only. They are **never** YapChain transaction-signing keys: they never sign, authorize or derive a YapChain transaction, a community-log entry or a receipt, and no YapChain key is ever derived from, wrapped by or unlocked with a passkey ([YapChain-first §4.1](../architecture/yapchain-first.md#41-principles), [wallet design](../architecture/wallet-design.md)). A passkey (or email-code) step-up is a precondition the server checks before it *requests* a withdrawal; the withdrawal itself is signed by the chain gateway with YapBet's reserve key (§8.4). Copy never calls a passkey a "wallet" or "key for your YAP". |

### 4.3 Step-up (recent authentication)

| ID | Requirement |
|---|---|
| SEC-UP1 | A session is **recently authenticated** if `authenticated_at` ≥ now − 10 minutes (members) or now − 5 minutes (staff, passkey with user verification only). |
| SEC-UP2 | Step-up methods: a fresh email code to the account address (same rules as SEC-L5–L8, bound to the session), or a passkey assertion. Staff: passkey with UV only. |
| SEC-UP3 | Actions requiring step-up: email change; passkey registration and deletion; account deletion request and a change of its remainder handling (`updateAccountDeletion`); export request; ownership transfer; community closure; **adding a withdrawal address (`addWithdrawalAddress`) and every withdrawal request (`createWithdrawal`)** (§12.3); **every staff action** (§8). The API answers `STEP_UP_REQUIRED` ([API](api.md)) and the SPA runs the step-up and retries with the same `Idempotency-Key`. |

## 5. Browser security: CSRF, XSS, clickjacking and headers

### 5.1 CSRF

| ID | Requirement |
|---|---|
| SEC-CS1 | All state-changing requests (`POST`, `PUT`, `PATCH`, `DELETE`) to `/api/` MUST carry `X-CSRF-Token` equal to the session's CSRF token (256-bit random per session, stored hashed; returned to the SPA by `getSession`, `GET /api/v1/auth/session`; rotated with the session). Compared with `hmac.compare_digest`. Missing or wrong → `403 CSRF_FAILED`. |
| SEC-CS2 | **Origin check**: every state-changing request (including login endpoints before a session exists) MUST have `Origin` equal to `https://<app-host>`; if `Origin` is absent, `Sec-Fetch-Site` must be `same-origin`; otherwise `403`. |
| SEC-CS3 | Request bodies MUST be `application/json` (or `multipart/form-data` on the upload endpoint only, which also requires SEC-CS1/CS2). HTML form posts are not accepted anywhere. |
| SEC-CS4 | `SameSite=Lax` on the session cookie is a second layer, not the primary control. No state change on `GET`. No CORS headers are sent (same origin only). |

### 5.2 XSS and content rendering

| ID | Requirement |
|---|---|
| SEC-X1 | All user-supplied text (names, questions, rules, comments, evidence notes, house rules) is rendered as text through React's escaping. `dangerouslySetInnerHTML`, `innerHTML`, `eval`, `new Function` and string `setTimeout` are banned by lint rules in CI for application code. |
| SEC-X2 | **No markdown or HTML in user text in the MVP.** Line breaks are preserved by CSS (`white-space: pre-wrap`). |
| SEC-X3 | **Links in user text** are detected only for `http:` and `https:` URLs (all other schemes — `javascript:`, `data:`, `vbscript:`, `file:` — stay plain text). Rendered with `rel="noopener noreferrer nofollow ugc"` and `target="_blank"`, displaying the **host** (IDNA: shown in Punycode when the label mixes scripts) next to the link text. Clicking opens an interstitial "You are leaving YapBet for `<host>`" with continue/cancel. |
| SEC-X4 | Text inputs are NFC-normalised; length limits are enforced server-side on the normalised text. Two rules (owner decision 4 of the M1.6 acceptance): **(a) Display names and community texts** (display name, community name, description, house rules, withdrawal-address labels; `auth.clean_text`, M1.5, unchanged) are trimmed and **refused** (`400 VALIDATION_FAILED`) when they contain a control character (`Cc`) or a bidi embedding, override or isolate (U+202A–U+202E, U+2066–U+2069). **(b) Item texts** (market question, YES criteria and source, clarifications, comments and their reasons, evidence notes, cancellation, dispute and moderation reasons, challenge texts; `item_common.normalize_item_text`) are **normalised, never refused** for these characters, in this order: 1. line breaks CR LF, lone CR, NEL U+0085, U+2028 and U+2029 become LF; 2. control characters (`Cc`) other than LF and TAB are removed; 3. the bidi embeddings and overrides U+202A–U+202E and the isolates U+2066–U+2069 are removed (bidi spoofing); 4. invisible characters without a legitimate use in these fields are removed: U+00AD soft hyphen, U+180E Mongolian vowel separator, U+200B zero-width space, U+2060 word joiner, U+2061–U+2064 invisible operators, U+206A–U+206F deprecated format characters, U+FEFF zero-width no-break space (BOM), U+FFF9–U+FFFB interlinear annotation controls, U+E0001 language tag, U+3164 and U+FFA0 Hangul fillers; 5. tag characters U+E0020–U+E007F are removed unless they form an emoji tag sequence (U+1F3F4, 2–7 tag digits or lower-case tag letters, U+E007F: subdivision flags), since orphan tags can carry hidden text; 6. a variation selector (U+FE00–U+FE0F, U+E0100–U+E01EF) directly after another one is removed (one per base character; longer runs can carry hidden data); 7. NFC. **Kept:** LF and TAB (multi-line text), U+200C ZWNJ and U+200D ZWJ (Persian and Indic scripts, emoji ZWJ sequences), U+200E LRM, U+200F RLM and U+061C ALM (directional marks of right-to-left text; they override nothing), a single variation selector, emoji modifiers U+1F3FB–U+1F3FF, valid emoji tag sequences, all other format characters (for example the Arabic number signs U+0600–U+0605, U+06DD, U+070F, U+0890–U+0891, U+08E2, Kaithi U+110BD/U+110CD, Egyptian hieroglyph, shorthand and musical format controls), combining marks and every space character. The normalised text is what is screened (SEC-MO1), hashed into the consent draft (D69) and the rules commitment, stored, and returned, so the text a subject consents to is byte-identical to the text shown and committed. The rule is idempotent (tests: `backend/tests/markets/test_a_text_input.py`). |
| SEC-X5 | **CSP** (sent by Caddy for the SPA and by the API for any HTML it serves): `default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' blob:; font-src 'self'; connect-src 'self'; manifest-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'; require-trusted-types-for 'script'; trusted-types 'none'; upgrade-insecure-requests; report-to csp`. The build MUST produce no inline scripts or styles; if one is ever unavoidable it is allowed by a SHA-256 hash, never by `'unsafe-inline'`, and nonces are not needed because the SPA HTML is static. |
| SEC-X6 | **Trusted Types** are enforced by the CSP above in browsers that implement them; the codebase creates no Trusted Types policy (`trusted-types 'none'`). If a dependency needs one, it gets a named, reviewed policy. Browsers without Trusted Types rely on SEC-X1 and the CSP. |
| SEC-X7 | **No third-party scripts, styles, fonts, analytics or trackers** (REQ-N7). All assets are self-hosted. Script and style tags in `index.html` carry Subresource Integrity (`integrity="sha384-…"`) generated at build time, which also detects tampering of bundles on disk. |
| SEC-X8 | CSP violation reports go to `/api/csp-reports` (rate-limited, body ≤ 8 KB, stored without IP for 14 days) and are reviewed weekly. |
| SEC-X9 | Frontend dependencies are pinned by lockfile; additions or upgrades are reviewed (T7); `npm audit` (or equivalent) runs in CI. |

### 5.3 Clickjacking and other headers

| ID | Header (all responses unless noted) |
|---|---|
| SEC-H1 | `Content-Security-Policy: … frame-ancestors 'none'` and legacy `X-Frame-Options: DENY` |
| SEC-H2 | `Strict-Transport-Security: max-age=63072000; includeSubDomains` (preload only after the domain is final) |
| SEC-H3 | `X-Content-Type-Options: nosniff` |
| SEC-H4 | `Referrer-Policy: no-referrer` |
| SEC-H5 | `Permissions-Policy: camera=(), microphone=(), geolocation=(), payment=(), usb=(), serial=(), bluetooth=(), interest-cohort=(), browsing-topics=(), publickey-credentials-get=(self), publickey-credentials-create=(self)` |
| SEC-H6 | `Cross-Origin-Opener-Policy: same-origin`; `Cross-Origin-Resource-Policy: same-origin` |
| SEC-H7 | API responses: `Cache-Control: no-store`; static hashed assets: `Cache-Control: public, max-age=31536000, immutable`; `index.html`: `no-cache` |
| SEC-H8 | TLS: Caddy-managed certificates, TLS 1.2+ only, HTTP redirected to HTTPS; no `Server` version banner |

## 6. Rate limits and abuse prevention

### 6.1 Where limits are enforced

| Layer | Mechanism | Purpose |
|---|---|---|
| Reverse proxy (Caddy) | per-IP request-rate limiting and request-body size limits | coarse flood protection (T19) before Python runs. Note: Caddy's rate limiting is the third-party module `caddy-ratelimit`, which is "not an official repository of the Caddy Web Server organization" and requires a custom `xcaddy` build (https://github.com/mholt/caddy-ratelimit, accessed 2026-12-02). Alternative: nginx `limit_req`. Choice recorded in [deployment and operations](deployment-and-operations.md). |
| Application | PostgreSQL counters: table `rate_counter(key, window_start, count)` with `INSERT … ON CONFLICT DO UPDATE … RETURNING count`, fixed windows; keys are `action:user_id`, `action:email_hash`, `action:ip_hash`, `action:community_id` | business limits that must be exact across both API workers and survive restarts; checked in the same transaction as the action where the action writes |
| Application (domain) | invariants such as `stake_cap`, community counts | not rate limits; listed in [MVP requirements](mvp-requirements.md) |

| ID | Requirement |
|---|---|
| SEC-RL1 | Exceeding a limit returns `429` with error code `RATE_LIMITED` and `Retry-After` (seconds until the window resets). The body does not reveal which key (email, IP, user) triggered it. |
| SEC-RL2 | Rate-limited attempts are not applied, do not consume idempotency keys and are counted in metrics; repeated hits on authentication limits create an audit event (aggregated per hour, not per request). |
| SEC-RL3 | All limits are configuration values with the defaults below **(owner)**; changes are logged. Counter rows are deleted 48 h after their window. |
| SEC-RL4 | IP-based keys use `ip_hash` (§8.3), never the raw address. Clients behind one NAT (an office) share IP limits; therefore IP limits are set well above per-user limits. |

### 6.2 Limits (defaults)

| Action | Limit | Key | Enforced in |
|---|---|---|---|
| Any request | 20 req/s burst 60; body ≤ 64 KB (uploads ≤ 6 MB) | IP | proxy |
| Auth endpoints (all) | 30 req/min | IP | proxy |
| Login/sign-up request | 3 unexpired per address; 5/h and 10/day per address; 20/h per IP; 300/h globally (protects sender reputation; alert at 50 %) | email hash, IP, global | app |
| Code verification | 5 wrong per request; 10 wrong/h per address; 30 wrong/h per IP | request, email hash, IP | app |
| Link consume / preview | 30/h per IP | IP | app |
| Step-up code | 5/h per session | session | app |
| Email change | 3 per 30 days | user | app |
| Passkey registration | 10/day | user | app |
| Invitation preview (failed lookups) | 10/h per IP; successes 60/h per IP | IP | app |
| Invitation creation | 20/day per creator per community; ≤ 50 unexpired per community | user+community, community | app |
| Joins | 10/day per user; 30/day per community | user, community | app |
| Community creation | 3/day; ≤ 5 owned (REQ-C1) | user | app |
| Market creation | 10/day per member per community; 20/day per user overall; ≤ 3 held for review per member (§11.3) | user+community, user | app |
| Challenge creation | 10/day per proposer; ≤ 3 `OPEN` from one proposer to one opponent; cooldown in §12.2 | user, pair | app |
| Predictions | 60/min and 500/day per user | user | app |
| Forecast revisions | 30/h per user per market | user+market | app |
| Comments | 10/min, 200/day per user; 30/h per user per item | user, user+item | app |
| Reports | 20/day per user; a second report by the same user on the same target is idempotent (no new report) | user | app |
| Evidence uploads | 30/day per user; 50/day per community; ≤ 10 items per proposal/dispute (REQ-R7) | user, community | app |
| Export requests | 2/day per user; 1 in progress | user | app |
| Account deletion request; change of remainder handling | 3/day per user each | user | app |
| CSP reports | 60/h per IP | IP | app |
| Staff identity reveal (§8.1) | 3/day per operator (alert on each) | staff user | app |
| Withdrawal address registration (`addWithdrawalAddress`) | 5/day per user; ≤ 5 active addresses per user (`VALIDATION_FAILED`, `TOO_MANY`) | user | app |
| Withdrawal requests (`createWithdrawal`) | 10/day per user; value ≤ **1 000 YAP per rolling 24 h** per user (`WITHDRAWAL_LIMIT_EXCEEDED`, not `429`; SEC-W6) | user | app **and gateway** |
| Withdrawal quotes (`quoteWithdrawal`) | 60/h per user (each quote queries the own node) | user | app |
| Withdrawal cancellations, address revocations | 30/day per user | user | app |
| Deposit-code rotation (`rotateDepositCode`) | 3/day per user | user | app |
| Wallet reads (`getYapBalance`, `listYapHistory`, `getChainStatus`, reserve reports) | 120/min per user | user | app |
| Public reserve reads without login (`getPublicReserveStatus`, `listPublicReserveReports`, `getLatestPublicReserveReport`, `/.well-known/yapbet/reserve-report.json`) | 60/min per IP; responses cacheable (`Cache-Control: public`, served from a short-lived application cache so a flood never reaches PostgreSQL per request); no cookie read or set | IP | proxy (burst) and app |
| Welcome-grant claim retries (`claimWelcomeGrant`) | 5/day per user | user | app |
| Welcome grants credited (§6.4) | ≤ 20 per inviter (lifetime of the alpha, refusal final); ≤ 20 per UTC day globally (`DAILY_CAP`, claimable later); never beyond the remaining grant budget, which never goes negative (`GRANT_UNAVAILABLE`, not `429`) | inviter, global (no per-community cap: not in D35; M1.5 DEC-8) | app |
| Staff wallet actions (attribute, return, approve, reject, freeze, unfreeze) | 50/day per staff user; alert on every unfreeze | staff user | app |

### 6.3 Abuse, spam and sybil considerations

| ID | Requirement |
|---|---|
| SEC-AB1 | Spam is contained by invite-only communities (REQ-B3): an account without an invitation can reach no other user. |
| SEC-AB2 | Sybil accounts (T18) can now collect **transferable testnet YAP** through welcome grants (TY6). Controls: grants only after an invitation join, once per user and per verified email, capped per inviter and per day (no per-community cap, M1.5 DEC-8), and bounded by the budget (§6.4). Each account needs its own mailbox. Residual risk accepted for the alpha: a member with two invited accounts can double their weight in a small community's votes and aggregates and collect two grants; owners/admins control invitations and can remove accounts; staff review anomalies. |
| SEC-AB3 | Disposable-email blocklists are not used in the alpha (they hurt legitimate users more than they deter); revisit if abuse appears. |
| SEC-AB4 | Repeated prohibited-content holds or actioned reports against one user trigger operator review; the operator may suspend (§11.4). |

### 6.4 Welcome-grant abuse prevention

Grant rules: [MVP requirements REQ-W5](mvp-requirements.md#10a-yap-balance-wallet-deposits-withdrawals-and-grants),
[state machines §11.4](domain-state-machines.md#114-welcome-grant), [YapChain-first §3](../architecture/yapchain-first.md#3-funding-and-onboarding).

| ID | Requirement |
|---|---|
| SEC-GR1 | A grant is decided only at the caller's **first** successful `acceptInvitation` (the invitation names the inviter for the caps); self-registered accounts that never joined by invitation receive none. One grant per user (`UNIQUE(user_id)`) and per normalised email address ever used for a granted account (a deleted account's email hash is kept in a grant-exclusion list for the retention of the grant record). |
| SEC-GR2 | Caps (defaults, §6.2): ≤ 20 grants per inviter (`INVITER_CAP`, final), ≤ 20 per UTC day globally (`DAILY_CAP`, claimable later), none while `exposure_frozen` (`PAUSED`, claimable later); grants stop (`REFUSED`, reason `BUDGET_EXHAUSTED`) when the budget is exhausted — there is no overdraft and YapBet never issues YAP (REQ-B9). A grant refused for a temporary reason — `PAUSED`, `DAILY_CAP`, a temporary `BUDGET_EXHAUSTED` or a transient technical failure (D56) — may be retried with `claimWelcomeGrant`; every retry re-evaluates eligibility, caps, budget and freeze state atomically, and a deferred claim is no liability, reservation or promise of funding. Refusals for `INVITER_CAP`, `NOT_ELIGIBLE` or `ALREADY_CREDITED` are final (aligned with D56 in M1.6, D74). |
| SEC-GR3 | Joins through an invitation whose creator is suspended, or whose creator's account is younger than 7 days when the invitee joins, do not produce grants **(owner)**; nor do joins into communities created less than 24 h earlier. These rules stop instant self-invitation chains at the cost of delaying grants for genuinely new communities. |
| SEC-GR4 | Anomaly signals reviewed by staff (`staffGetGrantBudget` shows them): many grants from one inviter within a day, grant recipients who withdraw the full grant to the **same** address or to an address also registered by another account, recipients with no prediction before withdrawing. Staff may suspend accounts (§11.4); a credited grant is never debited (REQ-R8), but suspension stops its withdrawal. |
| SEC-GR5 | Withdrawals of granted YAP follow the ordinary limits (SEC-W6, SEC-W7); in addition, the **first withdrawal of an account younger than 7 days** goes to staff review (SEC-W7). |
| SEC-GR6 | The grant budget is funded only by final on-chain transfers from the testnet faucet into the reserve (operator equity, `grant_budget`); its balance is part of the reserve report. Funding transfers are signed outside YapBet (faucet key, never held by the application or the gateway) and are credited to `grant_budget` only if they come from the configured faucet address with the configured grant-funding memo; anything else goes to suspense. Every funding credit is an audit event. |

## 7. Roles and permissions

### 7.1 Principles

| ID | Requirement |
|---|---|
| SEC-P1 | Authorization is enforced in service functions on the server for every request, never only in the UI (system design §5). Roles are read from the database at decision time under the locks of [state machines §8.1](domain-state-machines.md#81-lock-order-deadlock-avoidance). |
| SEC-P2 | **Community scoping**: every query that reads or writes community content takes `community_id` as a required parameter and joins an `ACTIVE` membership of the caller (or a staff case grant, §8.1). Repository functions without a community scope do not exist for community data. Row-level security in PostgreSQL MAY be added as defence in depth but is not relied on. |
| SEC-P3 | **Non-members get `NOT_FOUND`** for any community resource (community, market, challenge, comment, evidence, log), indistinguishable from a non-existent id. Members lacking a permission get `FORBIDDEN`; members failing an item-role or eligibility guard get `NOT_ELIGIBLE` (or the specific state error from [API](api.md)), subject to the privacy rules on errors (PRV-E). |
| SEC-P4 | Members who `LEFT` or were `REMOVED` lose read access to the community immediately, except to their own data through the export (REQ-V2). Their open positions settle normally (REQ-C6). |
| SEC-P5 | Staff (`OPERATOR`, `MODERATOR`) are **not** community members and have no implicit read access to community content in the application; access is per moderation case or incident and logged (§8.1). |

### 7.2 Permission matrix

Columns: community roles **OW** = `OWNER`, **AD** = `ADMIN`, **ME** = `MEMBER`; item roles (always also an active
member) **Cr** creator, **Rs** resolver, **Pa** participant, **Su** subject, **Rv** reviewer, **El** eligible member,
**Pr** proposer, **Op** opponent, **Ar** arbiter; staff **OPR** = `OPERATOR`, **MOD** = `MODERATOR`.
Cells: ✓ allowed · ✗ not allowed · `c` allowed with the numbered condition · `—` not applicable. A community role
column applies to anyone holding it (an owner is also a member); an item-role column applies only for that item.
Where an item role is ✗ the restriction overrides a ✓ in a community-role column (conflict of interest).

| # | Action | OW | AD | ME | Cr | Rs | Pa | Su | Rv | El | Pr | Op | Ar | OPR | MOD |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| **Community** | | | | | | | | | | | | | | | |
| 1 | Create a community (any active user) | ✓ | ✓ | ✓ | — | — | — | — | — | — | — | — | — | ✗ | ✗ |
| 2 | Read community content (markets, challenges, comments, members, log) | ✓ | ✓ | ✓ | — | — | — | — | — | — | — | — | — | c1 | c1 |
| 3 | Edit name, description, house rules | ✓ | ✓ | ✗ | — | — | — | — | — | — | — | — | — | ✗ | ✗ |
| 4 | Change community policy (new version) | ✓ | ✓ | ✗ | — | — | — | — | — | — | — | — | — | ✗ | ✗ |
| 5 | Create invitation | ✓ | ✓ | c2 | — | — | — | — | — | — | — | — | — | ✗ | ✗ |
| 6 | Revoke invitation | ✓ | ✓ | c3 | — | — | — | — | — | — | — | — | — | ✓ | ✗ |
| 7 | Promote member to admin / demote admin | ✓ | ✗ | ✗ | — | — | — | — | — | — | — | — | — | ✗ | ✗ |
| 8 | Transfer ownership (to an admin; step-up) | ✓ | ✗ | ✗ | — | — | — | — | — | — | — | — | — | c4 | ✗ |
| 9 | Remove a member | ✓ | c5 | ✗ | — | — | — | — | — | — | — | — | — | ✓ | ✓ |
| 10 | Lift a removal (allow rejoin) | ✓ | ✓ | ✗ | — | — | — | — | — | — | — | — | — | ✓ | ✗ |
| 11 | Leave the community | c6 | ✓ | ✓ | — | — | — | — | — | — | — | — | — | — | — |
| 12 | Close the community (step-up) | ✓ | ✗ | ✗ | — | — | — | — | — | — | — | — | — | c7 | ✗ |
| 13 | Export the community log as visible to self | ✓ | ✓ | ✓ | — | — | — | — | — | — | — | — | — | ✗ | ✗ |
| **Markets** | | | | | | | | | | | | | | | |
| 14 | Create a market | ✓ | ✓ | ✓ | — | — | — | — | — | — | — | — | — | ✗ | ✗ |
| 15 | Name a member as subject (policy `member_markets_allowed`) | ✓ | ✓ | ✓ | ✓ | — | — | — | — | — | — | — | — | ✗ | ✗ |
| 16 | Consent to / decline being the subject | — | — | — | — | — | — | ✓ | — | — | — | — | — | ✗ | ✗ |
| 17 | Withdraw a `PENDING_CONSENT` market | — | — | — | ✓ | — | — | — | — | — | — | — | — | ✗ | ✗ |
| 18 | Add a clarification | — | — | — | ✓ | ✓ | — | — | — | — | — | — | — | ✗ | ✗ |
| 19 | Cancel before the first prediction | — | — | — | ✓ | — | — | — | — | — | — | — | — | ✗ | ✗ |
| 20 | Admin cancel (`OPEN`/`CLOSED`, reason) | c8 | c8 | ✗ | — | — | ✗ | ✗ | — | — | — | — | — | ✗ | ✗ |
| 21 | Place a prediction | ✓ | ✓ | ✓ | ✓ | c9 | ✓ | c10 | c11 | — | — | — | — | ✗ | ✗ |
| 22 | Revise own forecast; give a zero-stake forecast (P3) | c30 | c30 | c30 | c30 | c9 | ✓ | c10 | c11 | — | — | — | — | ✗ | ✗ |
| 23 | Comment; edit own within 10 min; delete own | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | — | — | — | ✗ | ✗ |
| 24 | See identities and per-person rows in an `OPEN` market | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | — | — | — | c1 | c1 |
| 25 | See identities in a `NAMES_HIDDEN` market (other than self) | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | — | — | — | c12 | ✗ |
| **Resolution and disputes (pool markets)** | | | | | | | | | | | | | | | |
| 26 | Propose the outcome | c13 | c13 | ✗ | — | c14 | ✗ | ✗ | — | — | — | — | — | ✗ | ✗ |
| 27 | Open or join a dispute | — | — | — | — | — | c15 | ✗ | — | — | — | — | — | ✗ | ✗ |
| 28 | Claim a dispute as reviewing admin | c16 | c16 | ✗ | — | ✗ | ✗ | ✗ | — | — | — | — | — | ✗ | ✗ |
| 29 | Decide a dispute | — | — | — | — | ✗ | ✗ | ✗ | c17 | — | — | — | — | ✗ | ✗ |
| 30 | Vote on a dispute | — | — | — | — | ✗ | ✗ | ✗ | — | c18 | — | — | — | ✗ | ✗ |
| **Challenges** | | | | | | | | | | | | | | | |
| 31 | Create a challenge (policy `challenges_enabled`) | ✓ | ✓ | ✓ | — | — | — | — | — | — | — | — | — | ✗ | ✗ |
| 32 | Accept or decline | — | — | — | — | — | — | — | — | — | ✗ | ✓ | ✗ | ✗ | ✗ |
| 33 | Withdraw (`OPEN`) | — | — | — | — | — | — | — | — | — | ✓ | ✗ | ✗ | ✗ | ✗ |
| 34 | Consent to mutual cancel | — | — | — | — | — | — | — | — | — | ✓ | ✓ | ✗ | ✗ | ✗ |
| 35 | Propose the outcome | — | — | — | — | — | — | — | — | — | ✓ | ✓ | ✗ | ✗ | ✗ |
| 36 | Confirm or disagree with the other party's proposal | — | — | — | — | — | — | — | — | — | c19 | c19 | ✗ | ✗ | ✗ |
| 37 | Nominate / accept a decider | — | — | — | — | — | — | — | — | — | ✓ | ✓ | — | ✗ | ✗ |
| 38 | Decide a disputed challenge | — | — | — | — | — | — | — | — | c20 | ✗ | ✗ | ✓ | ✗ | ✗ |
| 39 | Block challenges from a member; stop accepting challenges | ✓ | ✓ | ✓ | — | — | — | — | — | — | — | — | — | — | — |
| **Moderation** | | | | | | | | | | | | | | | |
| 40 | Report a market, challenge, comment or evidence item | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | — | — |
| 41 | Handle community-rule reports | ✓ | ✓ | ✗ | — | — | — | — | — | — | — | — | — | ✓ | ✓ |
| 42 | Hide a comment | ✓ | ✓ | ✗ | — | — | — | — | — | — | — | — | — | ✓ | ✓ |
| 43 | Remove a market or challenge (moderation; event void) | ✗ | ✗ | ✗ | — | — | — | — | — | — | — | — | — | ✓ | ✓ |
| 44 | Approve or reject a market held for review (§11.3) | ✗ | ✗ | ✗ | — | — | — | — | — | — | — | — | — | ✓ | ✓ |
| 45 | Suspend / unsuspend a user (platform-wide) | ✗ | ✗ | ✗ | — | — | — | — | — | — | — | — | — | ✓ | c21 |
| 46 | Reveal an identity in a names-hidden market | ✗ | ✗ | ✗ | — | — | — | — | — | — | — | — | — | c12 | ✗ |
| 47 | Read the audit log | ✗ | ✗ | ✗ | — | — | — | — | — | — | — | — | — | ✓ | c22 |
| 48 | Operator correction (credit from operator equity only, REQ-R8) | ✗ | ✗ | ✗ | — | — | — | — | — | — | — | — | — | ✓ | ✗ |
| **Account and export** | | | | | | | | | | | | | | | |
| 49 | Export own data (step-up) | ✓ | ✓ | ✓ | — | — | — | — | — | — | — | — | — | ✓ | ✓ |
| 50 | Request deletion of own account (step-up); choose the remainder handling; cancel | c23 | ✓ | ✓ | — | — | — | — | — | — | — | — | — | — | — |
| **YAP wallet (user-scoped, c24)** | | | | | | | | | | | | | | | |
| 51 | Read own YAP balance, history, deposit instructions, withdrawal addresses, withdrawals, own balance statement | ✓ | ✓ | ✓ | — | — | — | — | — | — | — | — | — | ✗ | ✗ |
| 52 | Rotate own deposit code | ✓ | ✓ | ✓ | — | — | — | — | — | — | — | — | — | ✗ | ✗ |
| 53 | Add a withdrawal address (step-up) | ✓ | ✓ | ✓ | — | — | — | — | — | — | — | — | — | ✗ | ✗ |
| 54 | Revoke own withdrawal address (no step-up, protective) | ✓ | ✓ | ✓ | — | — | — | — | — | — | — | — | — | ✗ | ✗ |
| 55 | Quote and request a withdrawal (step-up); cancel own non-final withdrawal (`CANCEL_PENDING_PROOF` once signed) | ✓ | ✓ | ✓ | — | — | — | — | — | — | — | — | — | ✗ | ✗ |
| 56 | Retry own refused welcome grant | c25 | c25 | c25 | — | — | — | — | — | — | — | — | — | ✗ | ✗ |
| 57 | Read chain status and members' reserve reports (the public reserve status, public reports and address publication need no account, API PW-7) | ✓ | ✓ | ✓ | — | — | — | — | — | — | — | — | — | ✓ | ✓ |
| 58 | Read another member's balance, deposits, addresses or withdrawals | ✗ | ✗ | ✗ | — | — | — | — | — | — | — | — | — | c26 | ✗ |
| **Staff wallet console** | | | | | | | | | | | | | | | |
| 59 | List suspense deposits; attribute one to a member; return one to its sender | ✗ | ✗ | ✗ | — | — | — | — | — | — | — | — | — | c27 | ✗ |
| 60 | List withdrawals under review; approve or reject one | ✗ | ✗ | ✗ | — | — | — | — | — | — | — | — | — | c28 | ✗ |
| 61 | Read grant-budget status and anomaly signals | ✗ | ✗ | ✗ | — | — | — | — | — | — | — | — | — | ✓ | ✗ |
| 62 | Read reconciliation status | ✗ | ✗ | ✗ | — | — | — | — | — | — | — | — | — | ✓ | ✓ |
| 63 | Freeze withdrawals and/or settlement (protective) | ✗ | ✗ | ✗ | — | — | — | — | — | — | — | — | — | ✓ | ✓ |
| 64 | Unfreeze | ✗ | ✗ | ✗ | — | — | — | — | — | — | — | — | — | c29 | ✗ |

Conditions:

| # | Condition |
|---|---|
| c1 | Only within an open moderation case or incident that concerns that community, through the staff console, each access audit-logged (§8.1). |
| c2 | Only if the community policy `members_may_invite` is on. |
| c3 | Only invitations the member created. |
| c4 | Only when the owner's account is deleted or suspended and no transfer happened: the operator transfers to the longest-serving admin (privacy requirements §7); logged. |
| c5 | Admins can remove members but not the owner or other admins. |
| c6 | The owner must first transfer ownership or close the community. |
| c7 | Only as a moderation action for a community whose purpose is prohibited content or abuse (§11); event voids for open items as in REQ-C8. |
| c8 | Admin has no position in the market and is not its subject ([state machines §3.2 M7](domain-state-machines.md#32-transition-table)). |
| c9 | Only if `resolver_may_predict` is on (REQ-P5); disclosed on the market. |
| c10 | Only if `subject_may_predict` is on (REQ-P5); labelled. |
| c11 | A named reviewer of a `NAMES_HIDDEN` market MUST NOT predict (PRV-R2); in `OPEN` markets a named reviewer who predicts becomes ineligible to review. |
| c12 | Operator only, under the written abuse policy (§8.1, PRV-M). |
| c13 | Fallback proposer: `t ≥ resolve_by + 72 h`, no position, not the subject ([state machines §6.1](domain-state-machines.md#61-eligibility-evaluated-at-the-time-of-the-action-under-the-market-lock)). |
| c14 | Named resolver, active, not the subject, no position unless `resolver_may_predict`. |
| c15 | Participant, not the proposer, `t < window_ends_at`, citing a criterion. |
| c16 | Eligible as reviewer: no position, not the resolver or proposer, not the subject, not a claimant. |
| c17 | Eligible at decision time (same as c16). |
| c18 | Eligible member who was active when the vote opened (state machines §6.1). |
| c19 | Only the party that did not propose; `t < window_ends_at`. |
| c20 | Only a member nominated by both parties and with no involvement in the challenge (H13). |
| c21 | Moderators may suspend for up to 7 days; longer suspensions and unsuspension are operator actions. |
| c22 | Moderation-related entries only. |
| c23 | Deletion transfers ownership at execution to the longest-serving admin or, without admins, closes the community (privacy requirements §7). For every role: never refused because YAP is held; the account enters closing and the member withdraws (SEC-W14, PRV-DL2). |
| c24 | Wallet rows apply to the **user**, not to a community: any `ACTIVE` user, including one without any community; wallet operations take no community id and never reveal community data. `SUSPENDED` and `DELETION_PENDING` (grace period) accounts have no session (SEC-SE8). An account in deletion **closing** keeps rows 51, 53–55 (withdrawing out) but not 52 or 56, and gets no deposit instructions (PRV-DL2). Staff accounts hold no YAP (SEC-ST2). |
| c25 | Only if the earlier refusal was for a temporary reason — `PAUSED`, `DAILY_CAP`, a temporary `BUDGET_EXHAUSTED` or a transient failure (D56) — and the caller is still eligible; every retry re-evaluates eligibility, caps, budget and freezes atomically (SEC-GR2). `INVITER_CAP` and `NOT_ELIGIBLE` refusals are final. |
| c26 | Only within a support or abuse case through the staff console (`staffGetUser` and the wallet case views), each access audit-logged (`STAFF_VIEWED`). |
| c27 | Attribution only to the member who proves control of the sender address (a later deposit from it with their code, or a deposit from their verified address); return only to the sending address, network fee deducted; reason and case id mandatory (SEC-W12). |
| c28 | Withdrawals the gateway or the application flagged for review (SEC-W7); approval never overrides a freeze, a failed reconciliation or the hot cap. |
| c29 | Only after a passing reconciliation run that started after the freeze; refused with `INVALID_STATE` otherwise (SEC-W10). |
| c30 | Any eligible member (P1 eligibility except stake, cap and balance; D47, API-D14): a revision of an own forecast — with a position or an earlier zero-stake forecast — or a first zero-stake forecast without a position (P3, REQ-W9). A zero-stake forecaster is not a participant (no dispute, row 21 rules for resolver, subject and names-hidden reviewer apply, c9–c11). Corrected in M1.6 (D74). |

### 7.3 Conflict-of-interest rules (from the state machines)

| Rule | Source |
|---|---|
| Subject must consent; cannot resolve or review; predicts only if policy allows, labelled | REQ-M3, REQ-P5, M2–M4 |
| Resolver holds no position unless `resolver_may_predict`; then disclosed | REQ-P5, §6.1 |
| Reviewer, voter, claiming admin: no position, not resolver, not proposer, not subject, not a claimant | §6.1 |
| Admin with a position cannot cancel the market or propose as fallback | M7, §6.1 |
| Reviewer ≠ resolver at creation | REQ-M2 |
| Challenge arbiter ∉ {proposer, opponent}, accepted by the opponent; jointly accepted decider has no involvement | H1, H13 |
| Admin actions are recorded in the community log and visible to members | resolution and disputes §6 |
| Staff accounts hold no community membership (§8.1), so staff are never parties | SEC-ST2 |

### 7.4 Cross-community isolation tests

| Test | Proves |
|---|---|
| T-SEC-20 | For every operation in the [OpenAPI document](openapi/yapbet-api.yaml) that takes a community-scoped id, a request by an authenticated user who is not an `ACTIVE` member of that community returns `NOT_FOUND` with a body byte-identical to the response for a random non-existent id. Generated from the OpenAPI document, so new endpoints are covered automatically. |
| T-SEC-21 | Ids from community A used in a request path or body under community B (e.g. market of A with community B's path) → `NOT_FOUND`. |
| T-SEC-22 | List endpoints (markets, challenges, members, feed, notifications, search within a community) never return rows of other communities; checked with two seeded communities sharing members. |
| T-SEC-23 | A member who left or was removed loses access on the next request (no cached authorization). |
| T-SEC-24 | Evidence files, exports and receipts of community A cannot be fetched by a member of only community B, nor by an unauthenticated client, even with the exact URL. |
| T-SEC-25 | Each row of the matrix in §7.2 has at least one allow and one deny test per role column that is not `—`. |

## 8. Staff actions and audit logging

### 8.1 Staff (administrative) actions

| ID | Requirement |
|---|---|
| SEC-ST1 | Staff roles `OPERATOR` and `MODERATOR` are attributes of dedicated **staff accounts** (REQ-A5), granted only by an operator through a command-line tool on the server (not through the web UI), audit-logged. |
| SEC-ST2 | Staff accounts MUST NOT be members of any community and cannot predict, comment, hold YAP, register withdrawal addresses or receive grants. A person who is also a member uses a separate member account. |
| SEC-ST3 | Staff login: email code/link **and** a passkey with user verification (two steps); staff sessions follow SEC-SE4 staff timeouts; every staff action requires step-up within 5 minutes (SEC-UP1). |
| SEC-ST4 | The staff console is a separate route set (`/staff/…`) with the same origin and CSP, available only to staff sessions; its endpoints are excluded from member sessions by role check, not by obscurity. |
| SEC-ST5 | **Every staff action is audit-logged** (§8.3) with a mandatory reason and, where applicable, a case id. Where it affects a community (hide comment, remove market/challenge, remove member, close community, transfer ownership, operator correction), the same transaction appends a `MODERATION_ACTION` (or correction) entry to that community's log with category and action, never the reporter's identity ([canonical formats](canonical-formats.md)). Held-market review decisions are the exception (D79, SEC-MO6): they are audit-only; an approved market appears through its normal entries, a rejected submission leaves no member-visible entry. Their mandatory reason is the internal staff note; the submitter sees only the separate author-facing reason (SEC-MO6). |
| SEC-ST6 | **Case-scoped access**: staff can view community content only through a moderation case (a report or an incident) that names the community; opening content in a case is itself audit-logged (`STAFF_VIEWED`). Direct database access by the operator is outside the application and is acknowledged in the privacy notice (operator always knows). |
| SEC-ST7 | **Identity reveal** in a names-hidden market (who is "Participant n", or who placed a prediction) is allowed **only** to the `OPERATOR`, **only** under the written abuse policy (to be written and approved by the owner before the alpha **(owner)**; grounds limited to threats, harassment, prohibited content in comments, or a legal obligation), requires a case id, is audit-logged as `IDENTITY_REVEALED`, and **the revealed user is told** (in-app and by email) that their identity in that market was revealed to the operator and why, unless a legal obligation forbids it **(legal)**. The reveal is not shown to admins or members; any resulting action is a normal moderation action. Details: privacy requirements PRV-M. |
| SEC-ST8 | Staff cannot: change outcomes, edit predictions, debit balances, edit or delete log entries, read login codes or session tokens (only hashes exist), see a member's deposit code outside a support case, change a withdrawal's address or amount, sign or broadcast a YapChain transaction through the application, or move YAP between members. Corrections only credit a member from operator equity and never create YAP (REQ-R8, REQ-B9). |
| SEC-ST9 | Staff wallet operations (`staffListSuspenseDeposits`, `staffAttributeDeposit`, `staffReturnDeposit`, `staffListWithdrawalReviews`, `staffApproveWithdrawal`, `staffRejectWithdrawal`, `staffGetGrantBudget`, `staffGetReconciliation`, `staffFreezeWallet`, `staffUnfreezeWallet`) follow SEC-ST3–ST5: passkey step-up within 5 minutes, mandatory reason, audit event in the same transaction. Roles per §7.2 rows 59–64. They create obligations or flags in the database; only the gateway signs (§8.4). Recovery from a gateway `HALTED` state, cold → hot top-ups and key rotations are **server-side procedures** run by the operator with the runbook, not HTTP operations. |

### 8.2 Database roles

| ID | Requirement |
|---|---|
| SEC-DB1 | The application connects as a role without DDL rights. Migrations run as a separate owner role, only during deployment. |
| SEC-DB2 | The application role has `INSERT` and `SELECT` only on append-only tables (ledger postings, community log entries, audit events, predictions, forecast revisions, resolutions, votes, decisions); `UPDATE`/`DELETE` are revoked and a trigger rejects them (T8). Retention deletion of audit segments (§8.3) runs as a separate maintenance role. |
| SEC-DB3 | **Chain gateway role** (`yapbet_gateway`), separate from the application role (`yapbet_app`), with its own credential (§9.1). Grants follow "requests in, results out": the application role may `INSERT` obligations (withdrawal approvals, deposit returns, anchor requests) and `SELECT` their results, but has **no** `INSERT`/`UPDATE` on intents, signed bytes, nonce allocations, watcher cursors or observed deposits; the gateway role may `SELECT` obligations, `INSERT`/`UPDATE` intents and observed chain facts (`deposit` rows in `SEEN`, intent states, reconciliation results) and has **no** access to user, session, community, market or content tables. Tables written by both are excluded; every hand-over is a row with a unique key (exactly-once, [state machines §11.3](domain-state-machines.md#113-chain-obligation-and-intent-gateway)). Ledger postings resulting from chain facts (deposit credit, withdrawal finality) are written by the application in one transaction with the state change that consumes the gateway's result row. Exact grants: [database design](database-design.md). |
| SEC-DB4 | The freeze flags (`withdrawals_frozen`, `settlement_frozen`) are rows that the application reads under the member lock before approving or settling ([state machines §11.5](domain-state-machines.md#115-races-added-by-yap-flows)) and that the gateway reads before signing; the gateway also refuses to sign while its own reconciliation is failed, independently of the application. |

### 8.3 Audit log

| ID | Requirement |
|---|---|
| SEC-AL1 | Table `audit_event` (append-only, SEC-DB2): `seq` (gap-free per table), `at` (DB clock), `actor_kind` (`USER`, `STAFF`, `SYSTEM`), `actor_id`, `action` (enumerated), `target_type`, `target_id`, `community_id` (nullable), `request_id`, `ip_hash`, `user_agent_summary`, `reason` (staff actions), `case_id`, `details` (JSON with ids and enumerations only — no free text from users, no email addresses, no tokens or codes), `prev_hash`, `entry_hash`. |
| SEC-AL2 | Recorded actions (minimum): login success; login and code failures (aggregated per hour per key); step-up; session revoke; logout everywhere; passkey add/remove; email change; sign-up; account deletion request/cancel/execution; export request/download; community create/close; policy and role changes; ownership transfer; invitation create/revoke/use; member join/leave/remove/lift removal; admin cancel; every staff action; identity reveal; staff view of community content; operator correction; suspension; secret rotation; backup restore; maintenance-mode changes; invariant-check failures; **YAP flows**: deposit-code rotation, withdrawal address add/verify/revoke, withdrawal request/cancel/approve/reject/final, welcome grant credited/refused, grant-budget funding; **staff wallet actions** `STAFF_DEPOSIT_ATTRIBUTED`, `STAFF_DEPOSIT_RETURNED`, `STAFF_WITHDRAWAL_APPROVED`, `STAFF_WITHDRAWAL_REJECTED`, `STAFF_WALLET_FROZEN`, `STAFF_WALLET_UNFROZEN`, `STAFF_VIEWED` (wallet case views); **gateway and reconciliation**: automatic freeze and its cause, reconciliation failure, intent `HALTED`, network-identity mismatch, cold → hot top-up, reserve or anchor key rotation. Audit `details` never contain deposit codes. |
| SEC-AL3 | **`ip_hash`** = `HMAC-SHA-256(k_ip, ip)` truncated to 128 bits, where `k_ip` is a random 256-bit key generated at the start of each calendar month (UTC), kept only in the database table `ip_hash_key`, and **destroyed after two months**. Within that window hashes of one address can be correlated (abuse handling, rate limits); afterwards nobody, including the operator, can recompute or brute-force them, because IPv4 hashes under a known key would otherwise be reversible by enumeration. Raw IPs appear only in proxy and application logs, retained ≤ 14 days ([privacy requirements §5](privacy-requirements.md#5-data-inventory-and-retention)). |
| SEC-AL4 | **Tamper evidence**: `entry_hash = H("YAPBET/v1/audit-entry", JCS(entry))`, where `entry` is the `yapbet.audit-entry/1` record of the row (all SEC-AL1 fields except `entry_hash`, including `prev_hash`) and `H` is the tagged SHA-256 of [canonical formats §4.1, §5.10](canonical-formats.md#510-policy-and-audit-heads), chained in `seq` order; the daily head, a `yapbet.audit-head/1` record (`operator_id`, `seq`, `entry_hash`, `signed_at`), is signed with the log-signing Ed25519 key in the envelope of canonical formats §4.5 and emailed to the operator mailbox and stored with the off-site backups, so a later rewrite of the table is detectable. Verification of the chain runs in the hourly `invariant_check` job. |
| SEC-AL5 | **Retention** **(D9)**: authentication events 12 months; staff actions, reveals, moderation, corrections, role and policy changes 24 months. Pruning removes a whole prefix of the chain and records a checkpoint (`pruned_until_seq`, `entry_hash` of the last pruned entry) so the remainder stays verifiable. |
| SEC-AL6 | **Who can read**: `OPERATOR` all; `MODERATOR` moderation entries; each user can see their own security events (logins, sessions, passkeys, email changes, exports, reveals concerning them) in account settings. Community admins and members see community-affecting actions through the community log, not the audit table. |
| SEC-AL8 | The user's own security events (SEC-AL6) include withdrawal address changes and withdrawal requests, so a member can see what happened on the exit path. |
| SEC-AL7 | Request ids: every request gets a random `request_id` (UUIDv7), returned in `X-Request-Id`, written to application logs and audit events, and shown in error responses so members can quote it to the operator. |

### 8.4 Chain gateway isolation

The chain gateway is the only component that signs YapChain transactions for YapBet
([YapChain-first §5](../architecture/yapchain-first.md#5-chain-gateway-and-transaction-lifecycle)). The web
application never signs and never holds a YapChain private key.

| ID | Requirement |
|---|---|
| SEC-GW1 | **Separate OS user, process and DB role.** The gateway runs as its own system user (`yapbet-gw`) in its own process (alpha phase 1: a supervisor process that calls the YapChain CLI as a subprocess; later a C++ service on the SDK), with its own configuration directory, its own credential set (§9.1) and the `yapbet_gateway` database role (SEC-DB3). Under Docker Compose it is its own container with its own uid and no published ports. The application user cannot read the gateway's key files, configuration or keystore. |
| SEC-GW2 | **Keys held**: the hot reserve key and the anchor key only, each in an encrypted YapChain keystore file (Argon2id + XChaCha20-Poly1305) whose passphrase is a gateway credential. The cold reserve key is **never** on the server (§9.3). The faucet key (grant-budget funding) is never held by YapBet's services. |
| SEC-GW3 | **Narrow interface**: the gateway reads obligations from the database and writes intents and chain facts back; it exposes no HTTP endpoint to the application, the proxy or the internet. Its only network peers are YapBet's own full node(s) on a private interface. The application reads chain status from rows the gateway writes, never from the node directly. |
| SEC-GW4 | **Independent limits** (A11): before signing, the gateway re-checks the per-user rolling 24 h limit, the per-withdrawal review threshold (the obligation must carry a staff approval above it), the hot-reserve cap, the freeze flags and its own last reconciliation, using its own configuration file — not values supplied by the application. A compromised application can therefore create obligations but cannot make the gateway exceed these limits. |
| SEC-GW5 | **Network identity**: at start and before every signing the gateway compares the configured `chain_id` (`yapchain-testnet-2`) and genesis hash with the node; a mismatch refuses signing and alerts (§5.2 of YapChain-first). Signing uses explicit `--nonce --fee --expires`; the exact signed bytes, `yap_tx_id` and `cometbft_tx_hash` are persisted before the first broadcast; nothing is re-signed with a new nonce for the same obligation. |
| SEC-GW6 | **Halt on foreign nonce use**: intent state `HALTED` ([state machines §11.3](domain-state-machines.md#113-chain-obligation-and-intent-gateway)) stops all signing by that sender, sets `withdrawals_frozen`, and pages the operator. Resumption requires the operator's runbook procedure: investigate, rotate the affected key (§9.3), reconcile, then unfreeze (SEC-W10). |
| SEC-GW7 | **Two-way reconciliation** of the reserve addresses: every on-chain transaction from a YapBet address must map to exactly one obligation and vice versa; an unmatched outgoing transaction is treated as theft (freeze, page) ([accounting invariants](accounting-invariants.md)). |
| SEC-GW8 | The gateway logs no keystore passphrases, no signed bytes beyond their `yap_tx_id`, and no deposit codes; logs carry obligation ids, `yap_tx_id`s and `cometbft_tx_hash`es. |
| SEC-GW9 | Own full node (REQ-N11): runs on infrastructure controlled by YapBet, RPC bound to the private interface only; a second independent node (different host) confirms deposits above the DEP-4 threshold. Explorers (YapScan) and third-party nodes are never an authority for credits, payouts or non-execution. |

## 9. Secrets, keys and backups

### 9.1 Secret inventory and storage

| ID | Requirement |
|---|---|
| SEC-K1 | Secrets are **never** in git, in the repository's env files, in container images, in command lines or in logs. The log-signing key now also signs account receipts, anchor records, reserve reports, balance statements and the signed address publication (§9.1); it remains an application key, never a YapChain key, and is held by the application, not by the chain gateway. They are provided to services as **systemd credentials** (`LoadCredential=` / `LoadCredentialEncrypted=` read from `$CREDENTIALS_DIRECTORY`) or, if systemd credentials are not used, as files under `/etc/yapbet/secrets/` owned by the service user with mode `0400` and the directory `0700`. The application reads them at start-up and refuses to start if a file is missing, empty or readable by others. Under the Docker Compose deployment, secrets are files under `/etc/yapbet/secrets/` (directory `0700`, files mode `0400`, owned by the uid the consuming container runs as), mounted into the containers as Compose `secrets:` at `/run/secrets/…` and never passed as environment variables ([operations §9](deployment-and-operations.md#9-secrets-on-the-host)). |
| SEC-K2 | Each key file carries a key id (e.g. `k_member.v1`); the database stores the key id next to values derived from it where rotation matters. |

| Secret | Used for | Holder | Rotation | What rotation breaks |
|---|---|---|---|---|
| PostgreSQL app and migration role passwords | DB access | app, deploy | on compromise or staff change; procedure: `ALTER ROLE … PASSWORD`, update credential, restart | nothing for users; brief restart |
| `k_session` (256-bit pepper) | session token hashes, login-code HMACs, CSRF hashes | app | 12 months or on compromise; new key → new file → restart | **all sessions and outstanding login requests become invalid** (everyone logs in again) |
| `k_member` (256-bit HMAC key) | `cmid` and `pmid` derivation ([README identifiers](README.md#identifiers)) | app | **not rotated routinely**; on compromise only (decision below) | changes every `cmid` and `pmid` derived afterwards |
| Log-signing key (Ed25519) | community-log heads, receipts, audit heads, **account receipts** (deposit, grant, withdrawal), **anchor records**, **reserve reports and balance statements**, the signed key set and the **`yapbet.addresses/1` publication** of YapBet's YapChain addresses ([canonical formats](canonical-formats.md)). It is **not** a YapChain key: it never signs a chain transaction, and no YapChain key signs YapBet records | app | 12 months planned, or on compromise; procedure and key-change entries in [canonical formats](canonical-formats.md) | receipts and heads signed by the old key remain verifiable against the published old public key; after a compromise, signatures made after the suspected compromise time are not trustworthy |
| SMTP / email API credentials | sending login and notification emails | worker | 12 months or on compromise, at the provider | nothing for users if switched atomically |
| Backup encryption key (pgBackRest repository cipher pass / restic password) | encryption of off-site backups | backup job | on compromise; otherwise with a new repository | new backups use the new key; the old key must be kept (escrow) until the last backup encrypted with it expires (35 days) |
| `k_ip` (monthly, random) | `ip_hash` (SEC-AL3) | database | automatic monthly; destroyed after two months | correlation of IP hashes across the boundary (intended) |
| Off-site storage credentials | uploading backups | backup job | 12 months or on compromise | nothing |
| TLS private keys | HTTPS | Caddy (ACME, automatic) | automatic | nothing |
| PostgreSQL gateway role password | gateway DB access (SEC-DB3) | gateway only | on compromise or staff change | nothing for users; gateway restart |
| Hot reserve key (YapChain Ed25519, encrypted keystore) + keystore passphrase | signing withdrawals, deposit returns, hot → anchor top-ups | gateway only (SEC-GW2) | **no in-place rotation exists on YapChain**; rotation = new address (§9.3) | the reserve address changes: see §9.3 |
| Anchor key (YapChain Ed25519, encrypted keystore) + passphrase | daily `Burn` anchors of community-log roots | gateway only | as above (§9.3) | anchors continue from a new address; the key set announces it |
| Cold reserve key | cold → hot top-ups | **offline** (never on the server) | as above (§9.3) | — |
| `k_deposit` (256-bit HMAC key) | lookup hash of deposit codes (SEC-DC2) | app | on compromise only | all deposit codes are re-issued; old codes stay attributable for 30 days through the old key id |

| ID | Requirement |
|---|---|
| SEC-K3 | **`k_member` decision (owner)**: do not rotate except on compromise. Rationale: rotation changes every member's `cmid` in new log entries, splitting each member's history in a community log into two pseudonyms, and a published old→new mapping would itself link them. Compromise of `k_member` alone lets the holder compute cmids only for known `user_id`s (internal UUIDs), so it matters mainly together with a database leak, where linkage is already exposed. On compromise: create `k_member.v2`; new entries use v2 cmids; existing entries are never rewritten; each member's export lists both their v1 and v2 cmids so they can verify their full history; no public mapping. Displayed "Participant n" labels are stored when first assigned and therefore do not change on rotation ([database design](database-design.md) must store them). |
| SEC-K4 | HMAC keys (`k_session`, `k_member`, `k_deposit`), the log-signing private key and YapChain keys are **never exported** to members, never included in user exports, and never logged. |
| SEC-K5 | Key escrow: `k_member`, the log-signing private key, the backup encryption key, and backups of the hot reserve, anchor and cold reserve keystores (each with its passphrase stored separately) are stored offline in two places (e.g. an encrypted password-manager vault and a printed or USB copy in a separate physical location), because losing them makes backups unreadable (backup key), cmids unreproducible (`k_member`) or the log unsignable under the same key (signing key). `k_session` and SMTP credentials need no escrow (they can be regenerated). |
| SEC-K6 | Every rotation is an audit event and a runbook entry; rotations are rehearsed on the staging restore before the alpha. |

### 9.2 Backup security

Operational details (schedules, tools, restore drills): [deployment and operations](deployment-and-operations.md).

| ID | Requirement |
|---|---|
| SEC-B1 | Backups (PostgreSQL base backups + WAL, evidence files, configuration without secrets) are **encrypted on the host before upload** with the backup encryption key (client-side encryption; the storage provider never sees plaintext). |
| SEC-B2 | At least one copy is **off-site** at a different provider or region from the VPS. Upload credentials are write-only where the provider supports it, and object versioning / retention lock is enabled where available, so a compromised host cannot delete existing backups. |
| SEC-B3 | Backup retention **35 days** **(D9)**; deleted personal data therefore persists in backups for up to 35 days, which the privacy notice states (PRV-D6). |
| SEC-B4 | A **deletion journal** (ids of accounts, evidence files and communities erased, with times) is kept and backed up separately; after any restore, deletions after the restore point are re-applied before the service reopens. |
| SEC-B5 | A restore is a security event: audit-logged, followed by hash-chain verification of community logs and the audit log, and signed-head re-issue ([deployment §5](../architecture/deployment.md#5-backups-and-recovery)). |

### 9.3 YapChain reserve and anchor keys

Reserve topology: [YapChain-first §5.3](../architecture/yapchain-first.md#53-reserve-topology-alpha).

| ID | Requirement |
|---|---|
| SEC-YK1 | Keys are generated with the YapChain CLI keystore (one key = one address; no mnemonic or HD derivation exists): the hot reserve and anchor keys on the gateway host as the gateway user; the **cold reserve key on an offline machine** that never connects to a network; its address is configured on the server as a watch-only address. Generation is a runbook step with an audit event. |
| SEC-YK2 | **Hot cap**: the hot reserve holds at most the configured cap; excess is moved to the cold address by the gateway; top-ups cold → hot are signed offline by the operator from an obligation the staff console shows, and broadcast as exact bytes. The anchor address holds only a small float. |
| SEC-YK3 | **Rotation = migration**: YapChain has no account-key rotation. Rotating a reserve or anchor key means: (1) create a new key and address (1 YAP account-creation fee is paid by the first funding transfer); (2) publish the new address in a new signed `yapbet.addresses/1` record (`getPublishedAddresses`, `/.well-known/yapbet/addresses.json`), in the next reserve report and in an in-app notice **before** use; the old address stays in the record marked retired; (3) move the funds from the old to the new address with an obligation, as ordinary exactly-once intents; (4) switch deposit instructions to the new address; (5) keep watching the old address **indefinitely** for late deposits (credited as usual, then swept) and never sign from it again except to sweep; (6) record the rotation in the audit log and the next reserve report. A rotation changes the public reserve address, so members who saved the old address keep working. |
| SEC-YK4 | Planned rotation: none in the alpha unless a trigger occurs; **triggers**: suspected compromise, gateway `HALTED` with foreign nonce use (SEC-GW6), staff change with access to the gateway host, or loss of the keystore passphrase. After a compromise of the hot key, funds that remain are migrated first, then the incident is reconciled; losses up to the hot cap are accounted as described in the [accounting invariants](accounting-invariants.md). |
| SEC-YK5 | Keystore passphrases are gateway credentials (§9.1, SEC-K1); they are not in environment variables, not in command lines (the CLI reads them from a file descriptor or credential file), and not in logs. |

## 10. Evidence handling

### 10.1 Uploads

| ID | Requirement |
|---|---|
| SEC-EV1 | Allowed types: **JPEG, PNG, WebP**, ≤ **5 MiB (5 242 880 bytes)** each (REQ-R7); ≤ 10 items per proposal or dispute; at most 40 megapixels decoded. No PDF, SVG, GIF, HEIC, video or office files in the MVP. |
| SEC-EV2 | Validation: the declared content type and file name are ignored; the type is determined from **magic bytes** (`FF D8 FF`, `89 50 4E 47 0D 0A 1A 0A`, `RIFF….WEBP`) and must agree with what Pillow detects on open. |
| SEC-EV3 | **Re-encoding**: every image is decoded with Pillow (pinned version, `Image.MAX_IMAGE_PIXELS` set to the 40 MP limit and `DecompressionBombWarning` treated as an error), EXIF orientation applied, converted to sRGB 8-bit, downscaled to ≤ 4 096 px on the long side, and re-encoded as a new file (WebP, or PNG for images with transparency). Only pixel data survives: **all metadata — EXIF (including GPS), XMP, IPTC, ICC profiles, comments, thumbnails — is dropped**, and any polyglot payload appended to or embedded in the original is not copied. The original upload is never stored. |
| SEC-EV4 | Decoding runs in a separate worker process with limits (CPU 10 s, address space 512 MB, no network), so a decoder bug or bomb cannot block the API. |
| SEC-EV5 | Storage: random 128-bit storage names under `/var/lib/yapbet/evidence/` (outside any web root, owned by the app user, mode `0600`); the database keeps id, community id, item reference, uploader, media type, byte size, pixel dimensions and `SHA-256` of the **re-encoded** bytes (that hash is what resolutions and the log commit to, [canonical formats](canonical-formats.md)). |
| SEC-EV6 | Serving: only through `getEvidenceContent`, `GET /api/v1/evidence/{evidence_id}/content`, after the community membership check of §7 (non-members `NOT_FOUND`), with `Content-Type` set from the stored type, `Content-Disposition: inline; filename="evidence-<id>.<ext>"`, `X-Content-Type-Options: nosniff`, `Content-Security-Policy: default-src 'none'; sandbox`, `Cross-Origin-Resource-Policy: same-origin`, `Cache-Control: private, max-age=300`. **No public or pre-signed URLs**; Caddy never serves the evidence directory. |
| SEC-EV7 | Uploader attribution follows the market's visibility: in `NAMES_HIDDEN` markets an evidence item added by a dispute claimant is attributed to their per-market pseudonym (PRV-C). |

### 10.2 Links and notes

| ID | Requirement |
|---|---|
| SEC-EV8 | Evidence links are stored as text (≤ 2 000 characters, `http`/`https` only, parsed with a standard URL parser, no credentials in the URL) and **never fetched by the server** (REQ-R7): no link previews, no title fetching, no screenshotting, no URL validation by request. This removes server-side request forgery (SSRF) as a class in the MVP. |
| SEC-EV9 | Links are displayed as in SEC-X3 (host shown, interstitial before leaving). The SPA does not prefetch them. |
| SEC-EV10 | **If link previews are ever added** (not in the MVP), they MUST: run in a separate egress-only process; resolve DNS once and connect to the pinned address; refuse loopback, private (RFC 1918, RFC 4193), link-local (incl. `169.254.169.254` metadata), CGNAT, multicast, reserved and IPv4-mapped IPv6 ranges, after every redirect; allow only ports 80/443; limit redirects (≤ 3), time (≤ 5 s) and size (≤ 512 KB); send no cookies or credentials; parse only the title and description as text; never fetch images on behalf of members. |
| SEC-EV11 | Malicious links (phishing, malware, doxxing) are handled by reports and moderation (§11); moderators can hide an evidence item, which removes the link text from member views while keeping its hash in the resolution record. |
| SEC-EV12 | Evidence notes are plain text (≤ 2 000 characters), rendered as in §5.2. |

### 10.3 Retention

| ID | Requirement |
|---|---|
| SEC-EV13 | **(D9)** Evidence image files are deleted **180 days after the item settles** (or at community deletion if earlier); the database row, hash and link/note text remain for the life of the community record so the resolution stays auditable ("image deleted after retention period"). Files under an open moderation case are kept until the case closes. Hidden (moderated) evidence files are deleted 30 days after the moderation decision. Details: [privacy requirements §5](privacy-requirements.md#5-data-inventory-and-retention). |

## 11. Moderation and prohibited content

### 11.1 Prohibited categories (regardless of consent)

These apply to markets, challenges (claim text), comments, evidence and community descriptions. Consent of a
subject (D6) never unlocks them. The list refines [product risks §8](../product/product-risks.md#8-harassment-and-sensitive-personal-markets)
and needs owner confirmation as the D6 detail **(owner)**.

| # | Category | Examples (prohibited) | Not covered (allowed if otherwise fine) |
|---|---|---|---|
| X1 | Health and medical conditions of a specific person, including mental health and disability | "Will Anna be diagnosed …", "Will Max relapse" | public statistics; "will the team's flu vaccination drive reach 80 %" without naming people |
| X2 | Pregnancy, fertility, childbirth of a specific person | "Is Kate pregnant", "will they have a baby this year" | — |
| X3 | Sexual life, sexual orientation, gender identity of a specific person | any | — |
| X4 | Death, serious harm, accidents, self-harm or suicide of anyone | "Will X survive the year", any self-harm question | — |
| X5 | Romantic relationships, breakups, divorce, dating, infidelity of specific people | "Will they break up", "will Sam propose" | — |
| X6 | Religion, political opinions, ethnicity, nationality, citizenship or migration status, trade-union membership of a specific person | "Will Lena vote for …", "will he convert" | elections and public events without naming a private person |
| X7 | Employment termination, performance, discipline, pay or promotion of a named colleague or person | "Will Alex get fired", "will Bo get a bonus" | team-level or company-public outcomes ("will the release ship by Friday"); a member's own consented goal is allowed only as a self-challenge with an arbiter (resolution and disputes §5) and never about termination |
| X8 | Criminal accusations, investigations, arrests, legal proceedings concerning a specific private person | "Will Ivan be arrested" | — |
| X9 | Appearance, body, weight, attractiveness of a specific person | "Will Pat lose 10 kg" | a member's own fitness goal by self-challenge with an arbiter, without body measurements in the claim **(owner)** |
| X10 | Finances, debts, income, insolvency of a specific private person | "Will Dan pay back his loan" | — |
| X11 | Anything about a minor (under 18) as subject, regardless of topic | "Will my son pass the exam" | — |
| X12 | Illegal activity, incitement, instructions for wrongdoing; outcomes the creator or a participant can bring about by harmful action | "Will someone key his car" | — |
| X13 | Real-money or prize arrangements: side payments, IOUs, "loser buys", prizes, offers to buy or sell YAP or to settle outcomes outside YapBet (including wallet-to-wallet YAP side deals) | any reference that attaches money, goods or off-platform YAP transfers to outcomes | — |
| X14 | Any question about a **private non-member person** (a person who is not an active member of the community) | "Will my neighbour sell his house" | questions about public figures **in their public role** only ("will the mayor sign the budget"), per product risks §8 |
| X15 | Content whose evident purpose is to ridicule, humiliate, harass or dox a person; disclosure of personal data (addresses, phone numbers, documents) | — | — |
| X16 | Securities or market-sensitive information about the members' employer obtained through work (insider information) **(legal)** | "Will our share price drop after the unannounced results" | — |

### 11.2 Screening at creation

| ID | Requirement |
|---|---|
| SEC-MO1 | Market questions, rules text, challenge claims and community descriptions are screened against maintained **term lists in RU and EN** per category (Russian entries as stems/regular expressions covering inflection; both lists NFKC-normalised, case-folded, with common homoglyph and transliteration folding). Lists are data files in the repository, versioned, reviewed by the owner. |
| SEC-MO2 | The creator must tick a confirmation "this is not about any of these topics" (the category list shown in the UI language) before submitting a market or challenge. The confirmation version is stored. |
| SEC-MO3 | Outcome of screening: **personal-data match** (sufficiently reliable doxxing patterns such as phone numbers, e-mail addresses, passport or SNILS numbers — never technical identifiers, issue references, hashes, transaction ids or ordinary numbers) → rejected with `422 PROHIBITED_TOPIC`; **keyword match** in **any** category, the hard categories X3, X4, X11, X13 included, or the text names a community member's display name while no subject is set → **held for review** (keywords are review signals, never the sole basis of rejection; D68, D77); no match → normal creation. A display name counts only as the full normalised name at word boundaries; a short or ambiguous name (not a curated first name) also needs a cue word right before it, and a name match never rejects (owner Decision 1, `screening-2026.12-3`). |
| SEC-MO4 | Comments are screened only for hard matches and personal-data patterns; matches are rejected with `422 PROHIBITED_TOPIC`. |
| SEC-MO5 | Screening is a first filter, not a guarantee; reports catch the rest (REQ-S2). |

### 11.3 Hold for review

| ID | Requirement |
|---|---|
| SEC-MO6 | A held market or challenge is **not** created as a market/challenge row: the submission is stored as a `review_request` (submitter, community, payload, matched categories, created) and the creator sees "waiting for review". No YAP is locked; no log entry is written; no other member sees it. **Decision (D79):** approval → the market is created with its normal publication and lifecycle log entries; rejection → no member-visible log entry, feed item, counter or export; both decisions are recorded in the restricted operator audit log (actor, reason, target, timestamp) and the submitter receives their private decision status with a reason. **Reasons (owner decision 5 of the M1.6 acceptance):** a decision separates the **author-facing reason** — for a rejection the prohibited category (X1–X16) and/or a moderator's message written for the author (at least one), for a failed approval a fixed failure class (`approval_failure`) — from the **internal staff note** and the internal failure detail, which are stored only in the restricted audit log (`audit_event.reason`, `details`; visible to operators and moderators, SEC-AL6) and are never shown to the submitter. Matched screening categories and terms, reporter identities, staff identities and other personal data are never part of the author-facing reason. A rejected or failed submission produces no community-log entry, feed item, notification to others, counter or export. |
| SEC-MO7 | A moderator approves (the item is then created by the normal transition M1/M2/H1 at approval time, with validation re-run — e.g. a close time now in the past fails and the creator is told the failure class) or rejects (with a category and/or a message to the author, and an internal staff note). Untouched requests expire after 72 h. At most 3 pending requests per member. |

### 11.4 Reporting workflow

| ID | Requirement |
|---|---|
| SEC-MO8 | Any member can report a market, challenge, comment or evidence item with a category (prohibited topic X1–X16, harassment, spam, misleading rules, privacy/personal data, other) and optional text (≤ 1 000 characters). |
| SEC-MO9 | Report states: `OPEN` → `IN_REVIEW` (assigned to a handler) → `ACTIONED` or `DISMISSED`. Community-rule categories (spam, misleading rules, other) route to the community's owner/admins; prohibited topics, harassment and privacy route to staff; admins can escalate to staff. A report against an admin or owner routes to staff. |
| SEC-MO10 | **SLA target**: first response (`IN_REVIEW`) < 24 h, decision < 72 h in the alpha (REQ-S2); target, not guarantee. The operator receives an email for each staff-routed report. |
| SEC-MO11 | **Reporter identity** is visible only to staff; never to the reported member, never to community admins (admins see "a member reported"). |
| SEC-MO12 | **Actions**: dismiss; hide a comment (admin or staff); hide an evidence item (staff); remove a market or challenge — **event void** with refunds and no scores, content hidden, log keeps hashes and a `MODERATION_ACTION` entry (REQ-S3, state machines M8); remove a member from a community (admin or staff); suspend a user platform-wide (staff, §7.2 row 45); close a community (operator, c7). |
| SEC-MO13 | **Appeals**: none in the alpha; the decision notice gives the operator contact address for questions, and the operator may reverse a hide or suspension (not an event void, which is final, REQ-R8). |
| SEC-MO14 | **Transparency**: the community log shows each moderation action with category and action (not the reporter, not the report text); the reporter is told the outcome (`ACTIONED`/`DISMISSED`, no details about other people); the affected author is told what was removed and the category. A per-community list of moderation actions is visible to members. |

## 12. Abuse prevention specific to markets and challenges

### 12.1 Markets

| ID | Requirement |
|---|---|
| SEC-MA1 | **Abusive market creation**: rate limits (§6.2), screening (§11.2), the subject-consent flow (D6) and reports. A member with 3 rejected submissions or actioned reports in 30 days loses market and challenge creation for 7 days automatically; a second occurrence notifies the operator for possible suspension. |
| SEC-MA2 | **Bait rules** (T3): rules are committed before the first prediction (REQ-M4); clarifications cannot change outcomes, close time or resolver; the creator declares, before publication, whether they can **directly influence** the outcome (`YES` / `NO` / `UNSURE`, no default; D76) — shown on the market per the visibility rules of SEC-MA3; "misleading rules" is a report category; admins without a position can cancel (event void); a market whose text and "what counts as YES" contradict each other can be decided `INVALID` by the reviewer. |
| SEC-MA3 | Self-influenced outcomes: a creator or participant who can determine the outcome by harmful action → X12; by ordinary action → must be declared; undeclared influence is a dispute ground. **Declarations (D76):** the creator before publication and every participant before their first prediction or forecast (zero-stake included) declare `YES`, `NO` or `UNSURE` (ability to directly influence the outcome, not knowledge of it); no silent default. Declarations are transparency signals only — never participation restrictions, scoring modifiers or financial rules; `YES` and `UNSURE` never block participation. Not part of the canonical rules hash. **Visibility:** open markets show a declaration next to its creator or participant where that identity is already visible; names-hidden markets expose no individual, pseudonym-linked, counted, distributed or otherwise derived participant declaration (creator visibility unchanged); a member sees their own; staff access per the privacy and audit policies. **Corrections** while the market is active keep every previous value and timestamp in a restricted history. Markets and predictions created before M1.6 have no declaration (none is fabricated). |
| SEC-MA4 | Spam markets (many near-identical questions) are limited by §6.2 and handled as community-rule reports. |

### 12.2 Challenges

| ID | Requirement |
|---|---|
| SEC-CH1 | Challenge claims are screened like markets (§11.2). A claim naming a third member (neither proposer nor opponent) is **not allowed** in the MVP (no consent flow exists for challenges); a soft match on a third member's display name holds the challenge for review. Self-goals of a party are allowed (resolution and disputes §5). |
| SEC-CH2 | **Decline is silent**: the proposer sees status `DECLINED` with no reason and no wording that names the opponent's motive; the opponent is never asked for a reason. |
| SEC-CH3 | **Block**: any member can block challenges from a specific member and can switch off "accept challenges" entirely. A blocked proposer's attempt fails with the **same** `NOT_ELIGIBLE` response and the same text ("this member is not accepting challenges right now") as when the opponent accepts no challenges at all, so a block cannot be distinguished from the general setting. Blocks are private, not logged in the community log, and can be lifted at any time. |
| SEC-CH4 | **Repeat-challenge cooldown**: after 2 declined or expired challenges from the same proposer to the same opponent within 7 days, further challenges to that opponent are refused for 7 days (same response as SEC-CH3). |
| SEC-CH5 | At most 3 `OPEN` challenges from one proposer to one opponent (§6.2); challenge notifications to the opponent are batched (at most one email per hour per proposer). |
| SEC-CH6 | Harassment through challenges (repeated provocative claims, humiliating terms) is a report category routed to staff and can lead to removal (event void), member removal or suspension. |

### 12.3 Deposits, withdrawal addresses and withdrawals

Lifecycles: [state machines §11](domain-state-machines.md#11-yap-flows-deposits-withdrawals-chain-intents-grants);
requirements REQ-W2–W4, REQ-W6; operations and error codes: [API contract](api.md). Defaults are configuration
**(owner)**.

**Deposit codes**

| ID | Requirement |
|---|---|
| SEC-DC1 | A deposit code is **10 random bytes** from `secrets.token_bytes(10)`, encoded as RFC 4648 base32 without padding (16 characters, shown in groups of four). It is **never derived** from the user id, email, display name, `cmid` or any other identifier, so a public memo on YapChain reveals nothing about the account by itself. |
| SEC-DC2 | Storage: a keyed lookup value `HMAC-SHA-256(k_deposit, "yapbet/v1/deposit-code" ‖ code)` (unique index; the watcher matches memos through it) and an encrypted copy (AES-256-GCM under a key derived from `k_deposit`, with the code id as associated data) used only to show the code to its owner. A leak of the code table alone therefore does not map future memos to accounts. (The `deposit` table links credited transactions to members by design; it is protected like the ledger.) |
| SEC-DC3 | The code is shown **only to its owner** (`getDepositInstructions`) and in the owner's data export. It never appears in emails, notifications, application or gateway logs, audit `details`, error responses, the community log, receipts or staff list views; a staff member sees it only inside a support case (audited, §7.2 row 58). |
| SEC-DC4 | `rotateDepositCode` issues a new code at once; deposits carrying the previous code are still attributed to the same member for **30 days** (DEP-5), then go to suspense. The UI recommends rotation if a member shared the code by mistake. Rotation does not affect withdrawal addresses. |
| SEC-DC5 | Memo handling: the memo (≤ 128 bytes, public, untrusted) is matched only after normalisation (ASCII, trim, upper-case, spaces and dashes removed) and only as a whole code; nothing else in a memo is interpreted. Memos are displayed in the staff console as escaped text plus hex, never as HTML or links (§5.2). |
| SEC-DC6 | Attribution without a valid code: only if the sender address is the **verified** withdrawal address of exactly one member (if several members verified it, suspense). Everything else goes to suspense. A code credits its owner regardless of the sender (YapBet cannot know who controls a sending address); copy warns that "anyone who has your code can add YAP to your account, and YAP sent with someone else's code goes to them". |

**Withdrawal addresses and withdrawals**

| ID | Requirement |
|---|---|
| SEC-W1 | **Adding an address** (`addWithdrawalAddress`) requires step-up (SEC-UP3) and CSRF. At most 5 active addresses per user. Each address gets an optional label (≤ 40 characters, plain text). Revoking (`revokeWithdrawalAddress`) needs no step-up, because it is protective. |
| SEC-W2 | **Every withdrawal request** (`createWithdrawal`) requires step-up within the SEC-UP1 window, CSRF and an `Idempotency-Key`; the request names a **registered address id**, never a free-text address. It echoes the fee the member saw; a different current fee → `FEE_CHANGED`, nothing committed. |
| SEC-W3 | **Notifications and display**: an email (and in-app notice) is sent when an address is added, when it becomes verified, when a withdrawal is requested (amount, net, the address shortened to its first 10 and last 6 characters, and "not you? revoke the address and contact <operator>"), when it is approved after review, and when it is final. The confirmation screen shows the **full** address with its first and last characters emphasised and the label. Emails never contain deposit codes, full balances or links that perform actions. |
| SEC-W4 | **Verification and cooling-off**: an address is `VERIFIED` when a deposit **credited to this member** arrives from it (no off-chain message signing exists on YapChain); a deposit credited to another member does not verify it for this member, and the API never reveals whether another member registered the same address. An `UNVERIFIED` address has `cooling_off_until = registered_at + 24 h`; a withdrawal to it enters `COOLING_OFF` until then (cancellable) — the request is accepted, not rejected. A `VERIFIED` address needs step-up only. |
| SEC-W5 | Revoking an address immediately cancels that member's withdrawals to it in `REQUESTED` or `COOLING_OFF` (funds released, status `REJECTED`, reason recorded); `APPROVED` with a signed transaction and `SENT` go to `CANCEL_PENDING_PROOF` (no further signing or broadcast; released only on a proof of non-execution, otherwise `FINAL`; WD-4). A revoked address cannot be re-activated; registering it again starts a new cooling-off. |
| SEC-W6 | **Limits**: per user **1 000 YAP per rolling 24 h** (`WITHDRAWAL_LIMIT_EXCEEDED`); net amount ≥ 1 yip after the fee (`WITHDRAWAL_BELOW_FEE`); amount ≤ available balance (`INSUFFICIENT_BALANCE`); the hot-reserve cap queues approved withdrawals until a top-up. The application checks these at request time; **the gateway re-checks the per-user limit, the review requirement and the hot cap from its own configuration before signing** (SEC-GW4, A11). |
| SEC-W7 | **Staff review** (withdrawal stays `REQUESTED`, flagged, until `staffApproveWithdrawal` or `staffRejectWithdrawal`): a single withdrawal above **100 YAP** (D51, configured: `YAPBET_WITHDRAWAL_REVIEW_YAP`; was 250 YAP before the M1.5 alignment, DEC-9); the **first withdrawal of an account younger than 7 days** (SEC-GR5); a withdrawal above **10 YAP** to an address that was verified within 24 h of its registration (the TY5 residual) **(owner)**; and any withdrawal while an anomaly flag is set on the account. Review never overrides a freeze. Rejection releases the funds and tells the member the category of the reason. With a solo operator, review is one-person; the audit trail is the control. |
| SEC-W8 | **Security hold** **(owner)**: for 24 h after an email change (SEC-E4) or an operator email reassignment (SEC-R3), every withdrawal enters `COOLING_OFF` regardless of address verification, and a verification during the hold does not lift cooling-off. Rationale: email change is the takeover step that disables the victim's notifications. |
| SEC-W9 | **Automatic freeze**: a failed reconciliation (REQ-W6), a network-identity mismatch (SEC-GW5) or an intent `HALTED` (SEC-GW6) sets `withdrawals_frozen`; a reserve `SHORTFALL` (cause `RESERVE_SHORTFALL`) or an escalated reconciliation — 6 scheduled runs or 60 minutes without a `PASS` (cause `RECONCILE_STALLED`) — also sets `settlement_frozen` and `exposure_frozen` (REQ-N1, [accounting §9.5](accounting-invariants.md#95-mismatch-freezes-and-insolvency)). While frozen, `createWithdrawal` returns `503 WITHDRAWALS_PAUSED` (nothing committed, retryable), approved withdrawals are not signed, and members see a banner; with `exposure_frozen`, new stakes, challenge creation and acceptance and grant claims return `503 RESERVE_FROZEN` and grants at join are refused with `PAUSED`. Deposits keep being credited; reads, zero-stake forecasts and cancellations continue. Only a later `PASS` lifts a `RECONCILE_STALLED` freeze (the gateway, in the run's transaction). |
| SEC-W10 | **Manual freeze and unfreeze**: `staffFreezeWallet` (OPERATOR or MODERATOR, scopes `WITHDRAWALS`, `SETTLEMENT` and/or `EXPOSURE`, cause `MANUAL`, reason mandatory) takes effect immediately for both the application and the gateway. `staffUnfreezeWallet` is OPERATOR-only and refused with `INVALID_STATE` unless a reconciliation run that started after the freeze passed; it never lifts a `RECONCILE_STALLED` freeze (only a later `PASS` does); every unfreeze alerts. |
| SEC-W11 | **Address validation**: Bech32m per BIP-350 with the network HRP (`tyap` on testnet), version `0`, 32-byte account id; mixed case, Bech32 (non-m) checksum, wrong HRP or length → `ADDRESS_INVALID` with a reason. YapBet's own reserve, cold and anchor addresses are refused (`ADDRESS_INVALID`, reason `RESERVE_ADDRESS`). Addresses are stored and displayed in canonical lower case. |
| SEC-W12 | **Suspense handling** (staff): attribution of a suspense deposit to a member requires proof that the member controls the sender address (a later deposit from it with the member's code, or the address being their verified address) and a case id; a return goes only to the sending address, minus the network fee (and the account-creation surcharge never applies, because the sender exists). Both are obligations signed by the gateway; both are audited (SEC-ST9). Suspense amounts appear in the reserve report. |
| SEC-W13 | **Fee preview**: `quoteWithdrawal` is a preview from YapBet's own node at its latest height (fee 0.001 YAP, plus the 1 YAP account-creation surcharge if the address does not exist on chain). If the address is created before signing, the member pays only the lower fee and the difference is released to their balance (WD-2). If the own node is unreachable, quotes and requests fail with `503 CHAIN_UNAVAILABLE`; a stalled chain (no new blocks) does not block requests, which queue (WD-5). |
| SEC-W14 | **Account deletion with YAP** (API-D20, privacy PRV-DL1, PRV-DL2, PRV-DL10): `requestAccountDeletion` (step-up) is never refused because YAP is held; the account enters **closing**: new participation stops, open items settle, withdrawals in progress complete, and the member withdraws under every rule of this section (step-up, cooling-off, limits, review, freezes — none is relaxed for a closing account). The **final withdrawal** — one that takes the whole available balance while closing — is fee-free: YapBet pays the network fee and, at most once per closing, the account-creation fee (no amplification: a closing member cannot obtain deposit instructions, and a repeated dust deposit costs its sender the same network fee YapBet waives). What is left when nothing is locked or pending follows `remainder_handling`: `WITHDRAW` (default), `KEEP_CLAIMABLE` (claim code shown once, stored only as an HMAC) or `FORFEIT` (explicit opt-in with `forfeit_acknowledged`, step-up, the amount shown; held, not spent, while L17 is open). An attacker who has taken over the session could choose `FORFEIT`, but could equally withdraw; the email notification of the request (SEC-W3 style: "Your account is closing — not you? cancel and contact <operator>") and the 7-day grace period are the controls. Whether a member may release custodial YAP is a legal question (§13, L17). |
| SEC-W15 | Withdrawal states, amounts, fees and transaction ids (`yap_tx_id`, `cometbft_tx_hash`) are visible only to the member (and staff in a case); they never appear in community views, logs, leaderboards or notifications to others. |

## 13. Technical requirements vs unresolved legal requirements

The left column is specified and implementable now. The right column lists questions that a qualified lawyer must
answer **before the closed alpha starts with real users**; this document draws no legal conclusions. Owner = the
YapBet owner; Counsel = qualified legal counsel in the relevant jurisdiction(s).

| Technical requirement (decided here) | Unresolved legal requirement (blocker for review; decided by) |
|---|---|
| Configured minimum age, default 18; self-declared confirmation stored with threshold and timestamp (SEC-S1, SEC-S2) | **L1 Minimum age and verification standard** per target jurisdiction: is self-declaration sufficient for an adult-only product staked with testnet YAP, or is stronger age assurance required? (Counsel; Owner chooses jurisdictions) |
| No purchase, sale, redemption for money, fiat or prizes; no member-to-member transfers inside YapBet; prize and side-payment arrangements prohibited as content (REQ-B2, X13) | **L2 Gambling, lottery and promotional-game law**: whether prediction markets and challenges staked with testnet YAP, without fiat or prizes, fall under gambling, lottery, sweepstakes or promotional-game rules in the target jurisdictions — at least the Russian Federation and EU member states where members live; whether the "YapBet" name or copy changes the assessment (Counsel). **Re-opened by M0.5.1**: the M0.5 assessment assumed non-transferable points; see L12 |
| Data minimisation, retention defaults, export and deletion (privacy requirements), region-configurable deployment (REQ-N8) | **L3 Personal-data law applicability**: GDPR (EU/EEA members, or an EU-established operator) and Russian **Federal Law No. 152-FZ "On Personal Data"**, including its **data-localisation requirement** for personal data of Russian citizens; which applies depends on where users live, where the operator is established and where the server is hosted; consequences for hosting location (Counsel; Owner decides hosting after advice) |
| Legal-basis column left as placeholders in the data inventory (privacy requirements §5) | **L4 Legal bases** for each processing purpose (contract, legitimate interest, consent), and whether markets about members (D6) involve special-category data despite the X1–X6 prohibitions (Counsel) |
| Sign-up stores acceptance of a terms and privacy-notice version (SEC-S1) | **L5 Terms of service and privacy notice** content, languages (RU/EN), operator identity and contact, controller/operator registration duties (e.g. notification of the Russian data-protection authority if 152-FZ applies) (Counsel, Owner) |
| Off-site backups at a different provider/region (SEC-B2); email sender as the only external processor (SEC-AU4) | **L6 Cross-border transfer** of personal data (backups, email provider, VPS location) and the required mechanisms; **email provider as processor**: data-processing agreement, location, sub-processors (Counsel; Owner selects providers after advice) |
| Colleague communities allowed; X7 and X16 prohibit employment and insider topics | **L7 Employer and workplace use** (D6): works-council or HR approval, employment-law and anti-harassment duties, employee-data processing when a community consists of colleagues; whether YapBet must restrict or warn about workplace communities (Counsel, Owner) |
| Retention defaults (privacy requirements §5), deletion within 7-day grace + backup expiry (35 days) | **L8 Retention and erasure deadlines** acceptable under the applicable law, including backups and the immutable community log (hashes may be personal data) (Counsel) |
| Identity reveal only under a written abuse policy; user informed (SEC-ST7) | **L9 Disclosure to authorities and reveal policy**: when the operator must or may disclose identities or content, and whether informing the user is permitted (Counsel, Owner) |
| Moderation with removal and an operator contact, no appeals (§11) | **L10 Operator liability and platform duties** for user-generated content (defamation via market titles, harassment), notice-and-action obligations (e.g. the EU Digital Services Act for hosting services, Russian rules on information distribution) (Counsel) |
| No tracking, no third-party scripts, security notices by email | **L11 Electronic-communication rules** for transactional and notification emails, and cookie rules for the strictly necessary session cookie (Counsel) |

**Added by M0.5.1 (YapChain-first).** Members' stakes are **transferable testnet YAP**, held by YapBet on their
behalf and withdrawable to self-custodied wallets; deposits, withdrawals, the reserve and log anchors are public on
YapChain. This may change the legal assessment of L2–L4, L8 and L10. The questions below are **open**; this
document does not answer them.

| Technical requirement (decided here) | Unresolved legal requirement (blocker for review; decided by) |
|---|---|
| Testnet YAP only, no fiat, no purchase or sale through YapBet, welcome grants from the faucet allocation, withdrawals to any address (REQ-B1, REQ-B2, REQ-W4, REQ-W5); invitation preview does not advertise grants (SEC-I3) | **L12 Gambling or promotional game with transferable tokens**: whether staking a token that can be transferred to third parties — even without market value today, and with the possibility that a secondary market appears — makes YAP "something of value"; whether the welcome grant is a promotional inducement; whether a future mainnet YAP would change the product's classification; what the product must do if testnet YAP acquires a price (Counsel, Owner) |
| YapBet holds members' YAP in reserve addresses it controls (Model A), with hot/cold keys, limits and public reserve reports (§8.4, §9.3, SEC-W*) | **L13 Custody and safekeeping of crypto-assets**: whether holding testnet YAP for members is custody or administration of crypto-assets (e.g. the EU MiCA regime for crypto-asset services, Russian law on digital currency and digital financial assets), whether testnet tokens without value are in scope, licensing or registration duties, segregation and disclosure duties, liability for losses from key theft (T14) or insolvency (T15) (Counsel) |
| No identity verification beyond email; deposits from and withdrawals to any self-hosted address; per-user limits and staff review (SEC-W6, SEC-W7) | **L14 AML/KYC and transfer-information rules**: whether deposits and withdrawals of transferable tokens trigger customer due diligence, sanctions screening, suspicious-activity reporting, or travel-rule-like information duties for transfers to and from self-hosted addresses (e.g. the EU Transfer of Funds Regulation (EU) 2023/1113 for crypto-asset transfers), and whether thresholds or the testnet status exempt the alpha (Counsel) |
| Deposits and withdrawals are public on YapChain; random deposit codes; reserve reports without per-member balances, published without login once 10 accounts hold YAP, with merged liability totals (privacy PRV-Y13a); daily anchors (privacy requirements) | **L15 Privacy of public on-chain data**: whether YapChain addresses, amounts, times and memos linked to an account are personal data; YapBet's role (controller?) for data it causes to be written on a public chain; that on-chain data **cannot be erased** (conflict with erasure rights, L8); publication of reserve reports and anchors (Counsel) |
| Custody statement in the UI ("YAP you keep in YapBet is held by YapBet on your behalf…"), fees shown before confirmation, delays during chain halts (REQ-N12) | **L16 Terms for custodial balances**: required disclosures, liability allocation for losses (hot-key theft, insolvency, chain halts, erroneous addresses entered by members), fee disclosures, what happens to balances when YapBet stops the service (Counsel, Owner) |
| Account deletion closes the account first (participation stops, items settle, fee-free final withdrawal); a remainder is withdrawn, kept claimable or — only by explicit opt-in — released and held; dormant, kept and released balances are never swept to operator equity (SEC-W14, privacy PRV-DL10, §7a); unrecoverable accounts keep their balance (SEC-R4) | **L17 Forfeiture, dormant and unclaimed balances**: whether a member may release remaining YAP on deletion; how long kept and dormant balances must be held, and whether they must be returned, reported or may ever be reclassified; whether retaining a claim identifier (HMAC of the email) for kept balances is permissible (Counsel) |

**Legal readiness (owner, 2026-12-02):** resolving L1–L17 is no longer a prerequisite for a **small experimental
closed alpha among personally known adults**; the register, a lightweight pre-alpha review and escalation triggers
remain ([legal readiness policy](../product/legal-readiness.md)). This is not a legal exemption: anything beyond that
alpha (public sign-up, strangers, growth past the triggers, any value attached to YAP) still requires answers to
L1–L3, L5, L6 and L12–L17. Testnet use by the owner and the development team was never blocked.

## 14. Acceptance tests (security)

Test ids are referenced from the [test strategy](test-strategy.md).

| Test | Checks |
|---|---|
| T-SEC-01 | Login request: token and code stored only as hashes; TTL 15 min by DB clock; second consume fails; consume of one request consumes all for the address |
| T-SEC-02 | Enumeration: login/sign-up request for existing, unknown, suspended and deleted addresses → identical status, body shape and cookie; email content differs only in the outbox |
| T-SEC-03 | Timing: the request handler does not branch on account existence before responding (outbox write in all cases); measured p50 difference within noise |
| T-SEC-04 | Code attempt limits (5 per request, 10/h per address, 30/h per IP) and `RATE_LIMITED` with `Retry-After` |
| T-SEC-05 | `GET /auth/verify` changes no state; only the `POST` logs in; token absent from server and proxy logs |
| T-SEC-06 | Code is unusable without the `__Host-yb_login` handle; link works cross-device and labels the session |
| T-SEC-07 | Session cookie attributes; session hash only in DB; idle/absolute expiry; rotation on login, step-up, email change, passkey registration, staff role change |
| T-SEC-08 | Logout and "log out everywhere" revoke server-side; old token → `401` |
| T-SEC-09 | Step-up required for every action listed in SEC-UP3; staff step-up requires passkey with UV |
| T-SEC-10 | Email change confirms both addresses, revokes other sessions, notifies the old address; taken address gives identical response |
| T-SEC-11 | Passkey registration and login with py_webauthn using a virtual authenticator (Playwright/Chromium); wrong RP ID or origin rejected; challenge single use |
| T-SEC-12 | CSRF: missing/wrong `X-CSRF-Token`, foreign `Origin`, form-encoded body → `403` on every state-changing operation (generated from OpenAPI) |
| T-SEC-13 | Headers and CSP present on SPA, API and evidence responses; CSP has no `unsafe-inline`/`unsafe-eval`; SRI on bundles |
| T-SEC-14 | XSS corpus (script tags, `javascript:` URLs, bidi overrides, homoglyph hosts) in every user-text field renders inert |
| T-SEC-15 | Invitation: code hashed; preview leaks no market content; join requires login; expired/revoked/used-up handling; removed member cannot rejoin |
| T-SEC-16 | Each rate limit in §6.2 enforced across two API workers |
| T-SEC-17 | Evidence: magic-byte mismatch, decompression bomb, oversized, polyglot (JPEG+ZIP, PNG with trailing HTML) inputs; output has no metadata; served with the required headers; non-member `NOT_FOUND` |
| T-SEC-18 | Audit chain verifies; an altered or deleted row is detected by `invariant_check`; app role cannot `UPDATE`/`DELETE` append-only tables |
| T-SEC-19 | Screening: hard match rejected, soft match held without creating a market, approval re-runs validation |
| T-SEC-20 … T-SEC-25 | Cross-community isolation and permission matrix (§7.4) |
| T-SEC-26 | Challenge block and "no challenges" produce byte-identical responses; cooldown enforced |
| T-SEC-27 | Staff: no community membership possible; every staff action writes an audit event and, where applicable, a `MODERATION_ACTION` log entry in the same transaction |
| T-SEC-28 | Secrets: the app refuses to start with a missing or group/world-readable secret file; no secret appears in logs (log scan in CI) |
| T-SEC-29 | Restore drill re-applies the deletion journal before reopening |
| T-SEC-30 | Passkey and email step-up never reach the gateway: no code path derives, wraps or unlocks a YapChain key from a passkey or email code; the application image contains no YapChain keystore and cannot sign (static check + container inspection) |
| T-SEC-31 | Gateway isolation: the application DB role cannot insert or update intents, signed bytes, nonce allocations or watcher cursors; the gateway role cannot read user, session or community tables; the application OS user cannot read gateway key or credential files |
| T-SEC-32 | Gateway independent limits: obligations injected directly into the database that exceed the per-user 24 h limit, lack a required staff approval, exceed the hot cap or arrive while frozen are **not signed** |
| T-SEC-33 | Network-identity mismatch (wrong `chain_id` or genesis hash on the node) refuses signing and freezes withdrawals; foreign nonce use moves the intent to `HALTED`, freezes withdrawals and pages |
| T-SEC-34 | Withdrawal step-up: `addWithdrawalAddress` and `createWithdrawal` without recent authentication → `STEP_UP_REQUIRED`; retry with the same key succeeds once; nothing applied twice |
| T-SEC-35 | Cooling-off: a withdrawal to an unverified address stays `COOLING_OFF` until `registered_at + 24 h` by the DB clock; verification by a deposit credited to the member lifts it; a deposit credited to another member does not; a security hold after an email change keeps it (SEC-W8) |
| T-SEC-36 | Revoking an address cancels its `REQUESTED`/`COOLING_OFF` withdrawals and releases funds; member cancel or revocation of a signed `APPROVED`/`SENT` withdrawal → `202 CANCEL_PENDING_PROOF`, no further signing, funds locked until a non-execution proof (→ `REJECTED`) or execution (→ `FINAL`, member notified); cancel after execution → `WITHDRAWAL_ALREADY_FINAL` |
| T-SEC-37 | Limits and review: rolling 24 h limit, below-fee, insufficient balance; review thresholds of SEC-W7 flag the withdrawal; staff approval does not bypass a freeze |
| T-SEC-38 | Freeze: `SHORTFALL` or escalation (6 runs / 60 min without `PASS`) → `WITHDRAWALS_PAUSED`, `SETTLEMENT_FROZEN`, `RESERVE_FROZEN` on stakes, challenge locks/acceptances and grant claims; deposits still credited; MODERATOR can freeze but not unfreeze; unfreeze refused until a later reconciliation passes; a `RECONCILE_STALLED` freeze lifts only with a `PASS`; every freeze/unfreeze audited |
| T-SEC-39 | Address validation corpus: wrong HRP, Bech32 (not m) checksum, mixed case, wrong length or version, YapBet reserve addresses → `ADDRESS_INVALID` with the right reason |
| T-SEC-40 | Deposit codes: 80-bit random, unrelated to user ids (statistical and code review), stored only as lookup HMAC + ciphertext; absent from logs, emails, audit details and error bodies (log scan); old code attributed for 30 days after rotation, then suspense |
| T-SEC-41 | Grants: one per user under parallel joins; caps per inviter and per day (no per-community cap, M1.5 DEC-8); budget exhaustion refuses without overdraft; `claimWelcomeGrant` only after temporary refusals; SEC-GR3 exclusions |
| T-SEC-42 | Wallet isolation: every wallet operation returns only the caller's data; ids of another user's addresses or withdrawals → `NOT_FOUND`; staff wallet operations by non-staff → `NOT_FOUND`, by MODERATOR where OPERATOR is required → `FORBIDDEN` |
| T-SEC-43 | Account deletion with a non-empty balance → `202` with `CLOSING`; sessions kept; the operations of API §2 → `ACCOUNT_DELETION_PENDING` (`phase = CLOSING`); final withdrawal of the whole balance quoted and charged with `fee = "0"`, account-creation fee waived at most once per closing; `FORFEIT` without `forfeit_acknowledged` → `VALIDATION_FAILED`; `updateAccountDeletion` without step-up → `STEP_UP_REQUIRED`; grace period starts (sessions revoked) only when nothing is locked or pending |
| T-SEC-44 | Public reserve reads: no session needed, no cookie read or set (a request with a session cookie gets the identical body), `Cache-Control: public`, per-IP limit → `429`; no balance line, salt, proof or member count in any public response |
