# YapBet MVP Specification (M0.5)

Status: **COMPLETE (M0.5), awaiting owner acceptance**. Implementation-ready specification of the points-based YapBet MVP
(stage S0). It supersedes the conceptual M0.3 documents where they differ; every difference is listed in the
[M0.5 report](../research/m0.5-specification-report.md). The accepted M0.2 economic rules are **not** changed.

Scope in one line: adult members of private, invitation-only communities predict on binary questions and challenge
each other with non-convertible play-money points; outcomes are resolved by members with evidence, disputes and
review; every accepted action is recorded in an operator-signed, hash-chained community log.

Out of scope for the MVP: real money, purchasable or redeemable points, YAP, wallets, any blockchain dependency,
public market discovery, cryptographic anonymity, native apps, mandatory Telegram, Yapped, AMMs, order books and
position trading.

## Documents

| # | Document | Content |
|---|---|---|
| 1 | [MVP requirements](mvp-requirements.md) | Numbered functional and non-functional requirements, policy defaults, exclusions |
| 2 | [Domain state machines](domain-state-machines.md) | Markets, predictions, challenges, resolutions, disputes, settlements; authoritative time; ordering and concurrency |
| 3 | [Database design](database-design.md) | Modules, tables, keys, constraints, indexes, transactions, locking, jobs, migrations, recovery; [DDL](schema/ddl.sql) |
| 4 | [Accounting invariants](accounting-invariants.md) | Ledger, balances, stake locking, settlement postings, conservation, idempotency, crash recovery; [economic vectors](vectors/economics/) |
| 5 | [API contract](api.md) | Conventions, errors, pagination, idempotency, concurrency, privacy rules; [OpenAPI 3.1](openapi/yapbet-api.yaml) |
| 6 | [Authentication and authorization](auth-and-security.md) | Login, sessions, recovery, passkeys, CSRF/XSS, rate limits, invitations, roles, admin actions, audit, moderation, evidence handling, secrets, backups |
| 7 | [Privacy requirements](privacy-requirements.md) | Names-hidden rules on every output channel, data inventory, retention, export, deletion |
| 8 | [Canonical receipt and log formats](canonical-formats.md) | Encoding, hashing, signatures, keys, log, receipts, commitments, exports, verification; [JSON Schemas](schemas/), [test vectors](vectors/crypto/) |
| 9 | [Reputation](reputation.md) | Results and forecasting boards, Brier, eligibility, seasons, ties |
| 10 | [Frontend integration plan](frontend-integration.md) | Screen → API mapping, reusable vs mock-only code, states, session, concurrency, a11y, i18n |
| 11 | [Test and acceptance strategy](test-strategy.md) | Test layers, acceptance suites, concurrency and crash cases, CI |
| 12 | [Deployment and operations](deployment-and-operations.md) | Closed-alpha profile, TLS, health, logs, monitoring, backups, restore, upgrade, rollback |
| 13 | [M1 implementation roadmap](m1-roadmap.md) | M1.1–M1.9 with scope, deliverables, dependencies, non-goals, acceptance, tests, stop conditions |
| — | [Decisions](decisions.md) | Decision table for the MVP: recommended defaults, alternatives, consequences, owner approval needed |

Machine-readable artefacts: [`openapi/`](openapi/), [`schemas/`](schemas/), [`schema/ddl.sql`](schema/ddl.sql),
[`vectors/`](vectors/), generators and verifiers in [`tools/`](tools/). How to validate them:
[test strategy §9](test-strategy.md#9-validating-the-specification-artefacts).

## Conventions used in every document

### Normative words

**MUST**, **MUST NOT**, **SHOULD**, **MAY** as in RFC 2119/8174. Requirement ids (`REQ-…`), invariant ids (`INV-…`,
`ACC-…`), privacy rules (`PRV-…`), security requirements (`SEC-…`) and test ids (`T-…`) are stable and referenced
across documents.

### Units and number types

| Quantity | Representation | Notes |
|---|---|---|
| Points | `BIGINT`, whole points, `≥ 0` except the issuance account | 1 point is the smallest unit (scale 0). The ledger keeps an `asset` column fixed to `POINTS` so the M0.3 single-asset rule stays enforceable; YAP is not in the MVP |
| Intermediate products in settlement | arbitrary-precision integers (Python `int`) | `D · S_i` never overflows; no floating point anywhere in money paths |
| Probability | integer percent `1…99` for YES | 0 and 100 are not accepted (infinite confidence is not a forecast); `null` = no forecast |
| Brier score | integer `brier_e4 = (p − 100·o)²` with `o ∈ {0,1}`, range `0…10 000` | Mean = exact rational `Σ brier_e4 / (10 000 · n)`; displayed rounded to 3 decimals; ordering compares rationals exactly ([reputation](reputation.md)) |
| Payout multiplier (display) | exact rational, rendered with 2 decimals | display only, never stored as money |
| Time | `timestamptz` (UTC), microsecond precision | authoritative clock = the PostgreSQL server ([state machines §2](domain-state-machines.md#2-authoritative-time)) |
| Durations | integer seconds in storage; ISO 8601 in the API (`PT48H`) | |

### Identifiers

- Internal primary keys: UUIDv7 (`uuid`), generated by the application. They are opaque in the API.
- **Community-scoped member id** (`cmid`): `HMAC-SHA-256(k_member, "yapbet/v1/cmid" ‖ community_id ‖ user_id)`,
  base32, used in community logs and exports so two communities' logs cannot be joined by members.
- **Per-market pseudonym** (`pmid`): `HMAC-SHA-256(k_member, "yapbet/v1/pmid" ‖ market_id ‖ user_id)`; shown as
  "Participant n" in names-hidden markets, where `n` is a random number 1–99 (unique in the market) assigned and
  stored at the member's first prediction or first comment there — never the order of arrival, which would leak
  how many predicted and when ([privacy requirements](privacy-requirements.md), PRV-C2).
- Invitation codes and login tokens are random (≥ 128 bits) and stored only as SHA-256 hashes.

Exact encodings: [canonical formats §3](canonical-formats.md#3-identifiers-and-keys).

### Enumerations (single source of truth)

| Enum | Values |
|---|---|
| `side` | `YES`, `NO` |
| `outcome` (resolution) | `YES`, `NO`, `INVALID`, `CANCELLED` |
| `visibility` | `OPEN`, `NAMES_HIDDEN` |
| `market_status` | `PENDING_CONSENT`, `OPEN`, `CLOSED`, `PROPOSED`, `DISPUTED`, `SETTLED`, `REJECTED` |
| `challenge_status` | `OPEN`, `ACCEPTED`, `CLOSED`, `PROPOSED`, `DISPUTED`, `SETTLED`, `DECLINED`, `WITHDRAWN`, `EXPIRED`, `CANCELLED_MUTUAL` |
| `settlement_kind` | `WINNER`, `ONE_SIDED_REFUND`, `NO_STAKES`, `EVENT_VOID` |
| `settlement_reason` | `WINNER`, `NO_WINNING_STAKE`, `NO_LOSING_STAKE`, `NO_STAKES`, `INVALID`, `CANCELLED` (as in the M0.2 reference) |
| `void_cause` (why an outcome is `CANCELLED`) | `CREATOR_CANCELLED`, `ADMIN_CANCELLED`, `MODERATION_REMOVED`, `RESOLVER_UNAVAILABLE`, `NO_ELIGIBLE_REVIEWER`, `CHALLENGE_NO_AGREEMENT`, `COMMUNITY_CLOSED` (a vote tie is not a cancellation: it yields outcome `INVALID`) |
| `dispute_status` | `OPEN`, `VOTING`, `DECIDED` |
| `dispute_decision` | `CONFIRM`, `CHANGE`, `INVALID` |
| `community_role` | `OWNER`, `ADMIN`, `MEMBER` |
| `staff_role` | `OPERATOR`, `MODERATOR` (YapBet staff; not community members) |
| `membership_status` | `ACTIVE`, `LEFT`, `REMOVED` |
| `user_status` | `ACTIVE`, `SUSPENDED`, `DELETION_PENDING`, `DELETED` |
| `prediction_result` (derived) | `WON`, `LOST`, `REFUNDED`, `LATE_REFUNDED`; the API adds `PENDING` before settlement |
| `ambiguity_rule` | `RESOLVER_DECIDES`, `INVALID` |
| `community_status` (API view, derived from `closed_at`) | `ACTIVE`, `CLOSED` |

Storage-level enums (`asset`, `account_kind`, `posting_kind`, `evidence_kind`, `decider_step`, …) are defined in the
[DDL](schema/ddl.sql) and [accounting invariants](accounting-invariants.md); a community's closure is the
`closed_at` timestamp, not a status enum.

Lower-case forms are never used in stored data or canonical records; the API uses the same upper-case values.

### Roles relative to an item

| Item role | Who |
|---|---|
| Creator | member who created the market or challenge |
| Resolver | member named in the market rules to propose the outcome (default: creator) |
| Participant | member with at least one accepted prediction in the market (pools) or a party to the challenge |
| Subject | member the question is about (D6); must consent |
| Reviewer | member who decides a dispute (named in rules, or eligible admin) |
| Eligible member | active member with no position, not resolver, not subject, not creator of the disputed proposal |
| Proposer / Opponent | the two parties of a challenge |
| Arbiter | optional third member named at challenge creation and accepted by the opponent at acceptance |

### Relationship to earlier documents

| Earlier document | Status after M0.5 |
|---|---|
| [Domain model](../architecture/domain-model.md) | conceptual; superseded by [database design](database-design.md) and [state machines](domain-state-machines.md) for S0 |
| [Accounting and settlement](../architecture/accounting-and-settlement.md) | S0 parts superseded by [accounting invariants](accounting-invariants.md); S1+ parts unchanged |
| [Resolution and disputes](../architecture/resolution-and-disputes.md) | procedure kept; exact transitions in [state machines](domain-state-machines.md) |
| [Verifiable markets](../architecture/verifiable-markets.md) | concepts kept; formats in [canonical formats](canonical-formats.md); anchoring (S1) not part of the MVP |
| [Privacy model](../architecture/privacy-model.md) | kept; enforcement rules in [privacy requirements](privacy-requirements.md); "Hidden Identity" is shown to users as "Names hidden" (D30) |
| [Threat model](../architecture/threat-model.md), [deployment](../architecture/deployment.md) | refined by [auth and security](auth-and-security.md) and [deployment and operations](deployment-and-operations.md) |
| M0.2 reference (`research/economics/yapbet_sim/`) | **normative** for settlement arithmetic; the production implementation must reproduce its outputs on the [economic vectors](vectors/economics/) |
