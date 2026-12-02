# MVP Decisions (M0.5)

Status: **DRAFT for owner decision (M0.5)**. One table for every decision the points-based MVP depends on. The
specification follows the **recommended default** throughout; if the owner chooses an alternative, the listed
documents change. Nothing here is closed silently: "Owner approval" = **yes** means the default is a proposal until
the owner approves it. The canonical register remains [docs/product/decision-register.md](../product/decision-register.md).

D20 (source of YAP) and D21 (YapChain interface request) stay **deferred to blockchain integration** and are not
needed by the MVP. D28–D34 were accepted as working defaults at M0.4 acceptance and are not repeated here, except
where M0.5 adds detail.

## 1. Decisions that need the owner

| # | Decision | Recommended default | Alternatives | Rationale | Security and UX consequences | Owner approval |
|---|---|---|---|---|---|---|
| D2 | Wallet for core use | Confirmed: no wallet, no YAP, no blockchain library in the MVP (REQ-B1) | — (approved 2026-12-01) | Already approved; M0.5 only makes it a hard requirement | No custody risk; nothing to recover | no (approved) |
| D5 | Login method and implementation | Email one-time **link + 8-digit code**, optional **passkeys**; built **inside the FastAPI app** on standard pieces (server-side sessions in PostgreSQL, `py_webauthn` 3.x); member sessions 14 d idle / 60 d absolute; staff 30 min / 12 h with passkey required; no automated account recovery ([auth §2–5](auth-and-security.md)) | Self-hosted Ory Kratos (main alternative: if passwords, OIDC or SAML are ever needed) · Keycloak / Authentik / Zitadel · hosted providers (Auth0, Clerk, …) · Telegram login | Two credential types only; one database for export, deletion and backup; the email sender is the only outside processor; RU/EN emails from the app | Login depends on email delivery; losing email access means operator-assisted recovery only; self-built session code needs the security tests T-SEC-* | **yes** |
| D6 (detail) | Prohibited categories | List X1–X16 ([auth §11](auth-and-security.md)); private non-members prohibited, public figures allowed in their public role | stricter: no markets about any person · looser: only the M0.1 sensitive list | Consent (D6) protects members; non-members cannot consent | Some harmless questions get blocked or held for review | **yes** |
| D7 | Resolution and dispute defaults | Resolver = creator; **resolver positions off** by default (policy switch); dispute window 48 h (24–72); reviewer order named reviewer → eligible admin → eligible-member vote (tie → `INVALID`) → event void; resolver grace resolve-by + 72 h (admin may propose), + 144 h → void; one level of review, no appeals; named reviewer of a names-hidden market cannot predict ([state machines §3, §6](domain-state-machines.md)) | resolver positions on by default (prototype default) with disclosure · confirmation by all participants when the resolver predicts (M0.3) · appeals to the operator | Simplest trust story for small groups; every failure path ends in refunds | Creators who want to predict must name another resolver or enable the policy | **yes** |
| D8 | Visibility modes | `OPEN` (default) and `NAMES_HIDDEN` (interface-level, communities ≥ 4 members, aggregates after ≥ 3 predictors, 5 % rounding, count ranges, 30-min batches, frozen at close; not in the community log per prediction); Blind deferred ([privacy requirements](privacy-requirements.md)) | Open only · Blind as operator-hidden totals | Accepted M0.3 direction; D30 name | Not anonymity: the operator always knows; small-group inference remains; several features (live boards, creator cancel, disclosures) are delayed or coarsened to avoid leaks | **yes** |
| D9 | Retention and deletion | Raw IPs 14 d; IP hashes unlinkable after 2 months (key destroyed); evidence images 180 d after settlement; exports 7 d; backups 35 d with a deletion journal re-applied after restore; reports 12 months; audit log 12 months (sign-in) / 24 months (staff, moderation); closed community read-only 12 months; inactive accounts 24 months; account deletion after a 7-day grace, tombstones, content shown as "Deleted member" ([privacy §5](privacy-requirements.md#5-data-inventory-and-retention)) | keep forever · shorter periods · delete comments with the account | Minimises personal data while keeping settlements verifiable | Hashes and ids stay in logs after deletion — whether that is personal data is a legal question (L8) | **yes** + legal review |
| D15 | Seasons vs balances | Balances never reset; leaderboards per **calendar quarter (UTC)**, an item counted in the season of its settlement time; plus all-time ([reputation](reputation.md)) | monthly seasons · balance resets per season | Resets would be issuance; quarters give enough forecasts for the ≥ 10 threshold | Members who run out of points stay out (see D35) | **yes** |
| D22 | Challenge disagreement | Arbiter (if accepted at acceptance) → a member both parties accept within 48 h → event void; decider has 72 h; no outcome proposal within 14 days of close → void ([state machines §5](domain-state-machines.md)) | operator decides · community vote | Neither party is neutral; the safe failure is refunds | A stubborn loser can force a void (visible on profiles) | **yes** |
| D23 (formats) | Verification formats | JCS (RFC 8785) with integers as strings, tagged SHA-256, Ed25519 operator key, per-community hash-chained log with signed heads, RFC 9162-style Merkle sets, no anchoring in the MVP ([canonical formats](canonical-formats.md)) | Merkle-tree log with consistency proofs (RFC 9162) now · COSE/CBOR encoding | Direction approved; standard constructions only | Proves what the operator signed, not truth, completeness or honesty (§11) | **yes** (format confirmation) |
| D24 | Balance scope | Points per member **per community** | per user global | Communities are independent games; no cross-community transfer | A member's skill in one group does not fund play in another | **yes** |
| D35 | Replenishing points | **None** in the alpha: the allowance is granted once per community; operator corrections only for bugs or fraud | weekly floor top-up · admin grants | Every top-up is issuance and changes the economic meaning of results | A member who loses everything can only forecast through others' markets — measure in the alpha | **yes** |
| D36 | Scoring edge cases | Challenge probabilities recorded but **not scored**; a permitted resolver's forecast is scored; a subject's forecast is never scored; no imputation for missing forecasts ([reputation](reputation.md)) | score challenges as absolute Brier · exclude resolvers | M0.2: two-person scores are unreliable; subjects have privileged information | Fewer scored forecasts per member | **yes** |
| D37 | Names-hidden results on boards | Excluded from live boards; included only in **finalised** season totals | never on shared boards | Live inclusion would reveal per-market results | Comparing live and final boards reveals each member's season total from hidden markets (documented residual, REP-H5) | **yes** |
| D38 | Email delivery | Transactional email provider with an EU region and tracking disabled | own SMTP server (deliverability risk) · RU provider (if 152-FZ requires) | Login depends on reliable delivery | The provider is a personal-data processor (legal L6) | **yes** + legal review |
| D39 | Hosting region | Decided after legal review of GDPR / 152-FZ (L3) | EU VPS · RU VPS · both | Data-localisation rules may force the choice | Determines who may join the alpha | **yes** + legal (blocker) |
| D40 | Corrections | Operator corrections only **add** points by issuance to one member, with a logged reason; never debit; never re-settle; optional second-person approval ([accounting §8](accounting-invariants.md#8-corrections)) | reversing settlements · mandatory two-person rule | No negative balances; a solo operator cannot satisfy a two-person rule | A bug that overpays stays overpaid (points have no value) | **yes** |
| D41 | Prototype after M1 | Freeze the prototype; copy reusable code into `web/` in M1.7; retire it at the end of M1.9 with a git tag | keep a permanent mock demo build | Avoids two frontends drifting | The public README screenshots stay from the prototype until the alpha | **yes** |
| D42 | Identity reveal in names-hidden markets | Only under a written abuse policy (to be written before the alpha), logged, the member told | never reveal | Moderation of abuse needs it | The mode is explicitly not anonymity | **yes** |
| D43 | Member-key rotation | `k_member` (cmid/pmid HMAC key) is never rotated except on compromise; rotation changes every cmid and is announced in the log | scheduled rotation | Rotation breaks cross-references in exports | A compromised key lets an attacker link members across communities | **yes** |
| D44 | Roadmap naming | M1.1–M1.9 build the MVP; the alpha run becomes M1.10; beta depends on "M1.10 go" ([M1 roadmap](m1-roadmap.md)) | keep M1.0/M1.1 | Matches the M0.5 assignment | — | **yes** |
| D45 | API deprecation notice | ≥ 30 days during the alpha, ≥ 90 days after ([API §1](api.md)) | none in the alpha | Only one client exists in the alpha | — | **yes** |
| D46 | Post-close metadata in names-hidden markets | Pad each names-hidden prediction set to the next power of two with salted dummy leaves, and omit `first_seq` from the member's own payout line (tie-break still applied internally); **not yet reflected in the formats** — a change to [canonical formats](canonical-formats.md) in M1.6 if approved | accept the leak and document it | Today an inclusion proof's `tree_size` tells a member the exact number of predictions and revisions after close, and `first_seq` their own position — more precise than the coarse ranges of PRV-A | Padding costs a few hashes; without it, exact activity counts leak after close (not identities) | **yes** |

## 2. Implementation details resolved in M0.5 (no owner approval needed; reversible)

| Topic | Resolution | Where |
|---|---|---|
| Point unit | whole points, `BIGINT`, scale 0; JSON integers bounded by 2^53 − 1, fail closed | [README](README.md), [API](api.md) |
| Probability | integer percent 1–99; Brier as integer `brier_e4`, exact rational means | [reputation](reputation.md) |
| Display ratios | exact fractions `{num, den}` in the API | [API](api.md) |
| Clock | `yb_now()` = `clock_timestamp()` read after the item lock; monotonic per item | [state machines §2](domain-state-machines.md#2-authoritative-time) |
| Isolation | `READ COMMITTED` + fixed lock order; one item per transaction | [state machines §8](domain-state-machines.md) |
| Enum storage | text domains with `CHECK`, not PostgreSQL enum types | [database design](database-design.md) |
| Balances | cached `ledger_account.balance`, written only by entry triggers; deferred zero-sum trigger per posting | [DDL](schema/ddl.sql) |
| One side per member | `market_position` row with pmid and display number | [database design](database-design.md) |
| Migrations | Alembic with hand-written SQL; expand/contract; applied revisions immutable | [database design](database-design.md) |
| Errors | RFC 9457 problem+json with stable `code` and `params` | [API §3](api.md) |
| Idempotency | `Idempotency-Key`, 24 h, stored with the effect; 409 `IDEMPOTENCY_IN_PROGRESS` | [API §5](api.md#5-idempotency) |
| Frontend data layer | TanStack Query v5 + `openapi-typescript`/`openapi-fetch` (pinned); History API router | [frontend integration](frontend-integration.md) |
| Deployment | Docker Compose on one VPS; Caddy; PostgreSQL 18; pgBackRest; Prometheus + Alertmanager + external dead-man's switch | [operations](deployment-and-operations.md) |
| Tests | real PostgreSQL (never SQLite), Hypothesis, Schemathesis, Playwright, axe | [test strategy](test-strategy.md) |

## 3. Legal questions (not decided by the specification)

Listed in [auth §13](auth-and-security.md#13-technical-requirements-vs-unresolved-legal-requirements): L1 minimum age and
verification; L2 gambling, lottery or promotional-game classification of free play-money markets (RU, EU); L3
GDPR / 152-FZ applicability and data localisation; L4 legal bases; L5 terms of service and privacy notice; L6
processors and cross-border transfer; L7 workplace communities; L8 retention vs immutable logs; L9 disclosure to
authorities; L10 platform liability (e.g. DSA); L11 email and cookie rules. **The alpha must not admit real users
until L1–L3, L5 and L6 are answered.**
