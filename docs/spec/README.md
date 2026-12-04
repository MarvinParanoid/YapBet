# YapBet MVP Specification (M0.5, realigned in M0.5.1)

Status: **ACCEPTED (M0.5.1, YapChain-first, 2026-12-02)**, with corrections A–F. Implementation-ready specification of the
YapBet MVP on **native YapChain testnet YAP**, following the [YapChain-first architecture](../architecture/yapchain-first.md)
(Model A: reserve-backed YAP ledger with a self-custody exit). M0.5 described a points-based MVP; the owner rejected
that direction on 2026-12-02. What changed and why: [M0.5.1 report](../research/m0.5.1-yapchain-first-report.md);
the original M0.5 report is kept for history ([M0.5 report](../research/m0.5-specification-report.md)). The
accepted M0.2 economic mechanisms are **not** changed.

Scope in one line: adult members of private, invitation-only communities predict on binary questions and challenge
each other with testnet YAP held in a reserve-backed YapBet balance (deposited from their own wallets or granted
from the testnet faucet allocation, withdrawable to their own wallets at any time); outcomes are resolved by members
with evidence, disputes and review; every accepted action is recorded in an operator-signed, hash-chained community
log anchored on YapChain.

Out of scope for the MVP: fiat conversion, purchases, redemption for money, real-value prizes, a YapBet token,
community currencies, a production points economy, points-to-YAP migration, YapBet-held user signing keys, browser
transaction signing, smart contracts, public market discovery, cryptographic anonymity, native apps, mandatory
Telegram, Yapped, AMMs, order books and position trading. Mock points exist only in demos, isolated development and
automated tests.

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
| 13 | [M1 implementation roadmap](m1-roadmap.md) | YapChain-first M1.1–M1.13 with scope, deliverables, dependencies, non-goals, acceptance, tests, stop conditions |
| 14 | [YapChain interface at the pin](yapchain-pinned-interface.md) | Verified nonce, expiry, non-execution proof, execution lookups, identifiers, fees, CLI output and gaps at YapChain `093927a` |
| 15 | [Standalone deployment mode](standalone-contract.md) | The mode record, bounded internal issuance, SA-* invariants, `getCapabilities`, `NOT_AVAILABLE_IN_MODE` (Stream B contract freeze CF1; D120–D126) |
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

Native YapChain facts used throughout (protocol v2, `yapchain-testnet-2`, read at YapChain `d56e2d7`):
`min_fee` 1 000 yip, `account_creation_fee` 1 000 000 yip (burned, paid by the sender of the creating transfer),
`max_memo_bytes` 128, `max_tx_ttl_ms` 3 600 000; details in [YapChain-first §1](../architecture/yapchain-first.md#1-yapchain-capabilities-inspected-read-only).

| Quantity | Representation | Notes |
|---|---|---|
| YAP amounts | `BIGINT` **yip** (1 YAP = 1 000 000 yip), `≥ 0` for every account except the contra account `chain_reserve` | the protocol unit; no other unit is stored. The ledger keeps `asset = 'YAP'` (single asset). In the API amounts are **decimal strings of yip** (`"25000000"`), because protocol amounts are `u64` and can exceed 2^53; the UI shows YAP with up to 6 decimals |
| Intermediate products in settlement | arbitrary-precision integers (Python `int`) | `D · S_i` never overflows; no floating point anywhere in money paths |
| Probability | integer percent `1…99` for YES | 0 and 100 are not accepted (infinite confidence is not a forecast); `null` = no forecast |
| Brier score | integer `brier_e4 = (p − 100·o)²` with `o ∈ {0,1}`; with `p ∈ 1…99` the range is `1…9 801` | Mean = exact rational `Σ brier_e4 / (10 000 · n)`; displayed rounded to 3 decimals; ordering compares rationals exactly ([reputation](reputation.md)) |
| Payout multiplier (display) | exact rational, rendered with 2 decimals | display only, never stored as money |
| Time | `timestamptz` (UTC), microsecond precision | authoritative clock = the PostgreSQL server ([state machines §2](domain-state-machines.md#2-authoritative-time)) |
| Durations | integer seconds in storage; ISO 8601 in the API (`PT48H`) | |

### Identifiers

- Internal primary keys: UUIDv7 (`uuid`), generated by the application. They are opaque in the API.
- **Community-scoped member id** (`cmid`): `HMAC-SHA-256(k_member, "yapbet/v1/cmid" ‖ community_id ‖ user_id)`,
  base32, used in community logs and exports so two communities' logs cannot be joined by members.
- **Per-market pseudonym** (`pmid`): `HMAC-SHA-256(k_member, "yapbet/v1/pmid" ‖ market_id ‖ user_id)`; shown as
  "Participant n" in names-hidden markets, where `n` is a random six-digit number (unique in the market, D70) assigned
  and stored at the member's first prediction, zero-stake forecast or comment there — never the order of arrival, which would leak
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
| `deposit_status` | `SEEN` (final block, code 0, not yet attributed), `CREDITED`, `SUSPENSE`, `RETURNED` |
| `withdrawal_status` | `REQUESTED`, `COOLING_OFF`, `APPROVED`, `SENT`, `CANCEL_PENDING_PROOF`, `FINAL`, `REJECTED` |
| `intent_status` (chain gateway) | `PLANNED` (only inside the allocating transaction), `SIGNED`, `BROADCAST`, `UNKNOWN`, `FINAL`, `NOT_EXECUTED`, `HALTED`, `CANCELLED` |
| `obligation_cancel_state` | `NONE`, `CANCEL_REQUESTED`, `CANCELLED` |
| `obligation_exec_state` (derived, not stored) | `NEVER_SIGNED`, `SIGNED`, `PROVEN_NOT_EXECUTED`, `EXECUTED`, `HALTED` |
| `reconcile_result` | `PASS`, `INCONCLUSIVE`, `SHORTFALL`, `SURPLUS` |
| `deletion_phase` (`deletion_request.phase`; the API's `AccountDeletion.status`) | `CLOSING`, `PENDING` |
| `remainder_handling` | `WITHDRAW`, `KEEP_CLAIMABLE`, `FORFEIT` |
| `address_status` | `UNVERIFIED`, `VERIFIED` (a deposit from it arrived), `REVOKED` |
| `grant_status` | `CREDITED`, `REFUSED` (budget or limits) |
| `prediction_result` (derived) | `WON`, `LOST`, `REFUNDED`, `LATE_REFUNDED`; the API adds `PENDING` before settlement |
| `ambiguity_rule` | `RESOLVER_DECIDES`, `INVALID` |
| `community_status` (API view, derived from `closed_at`) | `ACTIVE`, `CLOSED` |

Ledger enums (exact lists in [accounting invariants](accounting-invariants.md)):

| Enum | Values |
|---|---|
| `account_kind` | `MEMBER`, `MARKET_ESCROW`, `CHALLENGE_ESCROW`, `PENDING_WITHDRAWAL`, `SUSPENSE_DEPOSIT`, `OPERATOR_EQUITY`, `GRANT_BUDGET`, `UNCLAIMED`, `OPERATOR_FEES`, `NETWORK_FEES`, `CHAIN_RESERVE` |
| `posting_kind` | `DEPOSIT_CREDIT`, `DEPOSIT_SUSPENSE`, `DEPOSIT_RETURN`, `GRANT`, `GRANT_BUDGET_FUNDING`, `OPERATOR_FUNDING`, `OPERATOR_TRANSFER`, `STAKE`, `CHALLENGE_LOCK`, `CHALLENGE_ACCEPT`, `CHALLENGE_RELEASE`, `SETTLEMENT`, `REFUND`, `WITHDRAWAL_REQUEST`, `WITHDRAWAL_FINAL`, `WITHDRAWAL_REJECT`, `FEE_WAIVER`, `ANCHOR_FEE`, `RESERVE_TRANSFER_FEE`, `RESERVE_LOSS`, `CORRECTION`, `UNCLAIMED_SWEEP`, `UNCLAIMED_CLAIM` |

Other storage-level enums (`asset` = `YAP`, `evidence_kind`, `decider_step`, …) are defined in the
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
