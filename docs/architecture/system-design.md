# System Design

> **Superseded in part by the [YapChain-first architecture](yapchain-first.md) (M0.5.1, 2026-12-02):** the chain gateway and the own YapChain full node are part of the first alpha, not a later stage.

Status: **ACCEPTED direction (M0.3, 2026-12-01: D16, D17)**; nothing here is implemented. Companion documents:
[domain model](domain-model.md) · [chain integration](chain-integration.md) · [wallet design](wallet-design.md) ·
[accounting and settlement](accounting-and-settlement.md) · [privacy model](privacy-model.md) ·
[verifiable markets](verifiable-markets.md) · [resolution and disputes](resolution-and-disputes.md) ·
[threat model](threat-model.md) · [deployment](deployment.md) · [ADRs](adr/README.md).

## 1. Requirements that drive the architecture

| # | Requirement | Source |
|---|---|---|
| R1 | One developer builds and operates it; target ≈ €10/month VPS | M0.1 P7, ecosystem constraint |
| R2 | Exact integer money, double-entry ledger, idempotent settlement, INV-1…INV-10 | M0.2 settlement invariants |
| R3 | Strict ordering per market (close boundary, first-valid-operation-wins for challenges) | M0.2 INV-9, challenge lifecycle |
| R4 | Points prototype first, YAP later, never converting one into the other | D4, D-M4 |
| R5 | Private community content never leaves the operator except to members | M0.1 P4, privacy model |
| R6 | Verifiable records: signed receipts, append-only log, later public anchoring | M0.1 corrections, verifiable markets |
| R7 | YapChain access only through the official SDK (no re-implemented signing for the operator) | M0.1 roadmap §4, SDK requirements |
| R8 | Mobile-first web UI, RU/EN | M0.1 UX concepts, D10 |
| R9 | Load: tens to a few thousand registered users; tiny write rates | [deployment](deployment.md) |

Non-requirement: horizontal scaling, multi-region, high availability. A few minutes of downtime are
acceptable; losing committed ledger entries is not.

## 2. Architecture style

| | Modular monolith (recommended) | Small service-oriented architecture |
|---|---|---|
| Deployables | one application (API + background worker from the same code) + PostgreSQL; later one chain-gateway sidecar | 4–6 services (identity, markets, ledger, notifications, chain, reputation) + broker |
| Money consistency | one database transaction covers a stake, its ledger posting, its log entry and its outbox row | distributed transactions or sagas across ledger and markets — the hardest part of the system becomes harder |
| Ordering | per-market row lock / advisory lock in one database | needs a shared sequencer or ordered broker |
| Operations | one process supervisor, one backup | several processes, a broker, tracing, version skew |
| Solo burden | low | high |
| When it would be justified | — | separate scaling or separate trust domains; neither applies except the chain key (below) |

**Decision proposed (ADR-0002): modular monolith with enforced module boundaries**, plus exactly one
justified process boundary: the **chain gateway** that holds the reserve and anchoring keys and talks to
YapChain through the C++ SDK. It is separate because (a) the SDK is C++23 while the application language is
not, and (b) the signing keys should not live in the web-facing process.

```mermaid
flowchart LR
  subgraph Client["Browser (untrusted)"]
    SPA["Web app (SPA/PWA)"]
  end
  subgraph Host["VPS (operator trust domain)"]
    RP["Reverse proxy (TLS)"]
    API["App: API process"]
    WK["App: worker process\n(outbox, digests, anchoring,\nreconciliation, deadlines)"]
    DB[("PostgreSQL\nledger, markets, log")]
    GW["Chain gateway (stage 2+)\nC++ SDK, reserve + anchor keys"]
    NODE["YapChain full node\n(non-validator, stage 2+)"]
  end
  CHAIN(("YapChain network"))
  SPA -- HTTPS --> RP --> API
  API <--> DB
  WK <--> DB
  WK -- "local socket: intents, status" --> GW
  GW -- "RPC (local)" --> NODE --- CHAIN
```

Trust boundaries:
1. **Browser ↔ server.** The browser is untrusted for authorization of anything except, under future
   self-custody, signatures made with the user's own key.
2. **App ↔ chain gateway.** The app can *request* transfers (intents); only the gateway signs. The gateway
   enforces its own limits (per-intent and daily withdrawal caps, recipient checks) so that a compromised API
   process cannot drain the reserve in one step.
3. **Gateway ↔ node.** Node answers are trusted only from the operator's own node, cross-checked against a
   second independent node before treating a result as final for large amounts (ABCI queries have no proofs).
4. **Operator ↔ members.** Members rely on signed receipts and, later, public anchors to detect some kinds
   of operator misbehaviour (see [verifiable markets](verifiable-markets.md)).

## 3. Modules

| Module | Responsibility | Owns tables (see domain model) |
|---|---|---|
| identity | accounts, login identities, sessions, passkeys (as login) | `user`, `login_identity`, `session` |
| communities | communities, memberships, roles, invitations, policies, pseudonyms | `community`, `membership`, `invitation`, `community_policy` |
| markets | markets, rule versions, predictions and revisions, close | `market`, `market_rules`, `prediction`, `forecast_revision` |
| challenges | two-person challenges | `challenge` |
| ledger | double-entry postings, balances, idempotency | `ledger_account`, `posting`, `entry` |
| settlement | deterministic settlement and refunds (pure functions) | — (writes postings via ledger) |
| resolution | resolutions, evidence, disputes, reviewers | `resolution`, `evidence`, `dispute` |
| reputation | Brier scores, leaderboards | `forecast_score`, `season` |
| evidence-log | hash-chained event log, receipts, commitments, anchors | `log_entry`, `receipt`, `commitment`, `anchor` |
| moderation | reports, removals, D6 policy checks | `report`, `moderation_action` |
| notify | email/digest, later Telegram | `notification` |
| chain (stage 2+) | deposits, withdrawals, outbox, reconciliation (client of the gateway) | `deposit`, `withdrawal`, `tx_intent`, `tx_attempt` |

Rule: modules call each other only through their public service functions; only `ledger` writes postings;
only `evidence-log` writes log entries. Settlement is a pure function (port of the M0.2 reference
`yapbet_sim/mechanisms/parimutuel.py` and `challenge.py`), so the M0.2 tests become the first production tests.

## 4. Technology stack

Evaluated against R1–R9. Candidates named by the owner (FastAPI, PostgreSQL, React/TypeScript) were evaluated,
not assumed.

### 4.1 Database — PostgreSQL (recommended, high confidence)

Needed: ACID transactions spanning ledger + market + log + outbox; `CHECK (balance >= 0)`; unique
idempotency keys; row locks for per-market ordering; `SERIALIZABLE` where needed; point-in-time recovery.
PostgreSQL provides all of these and the ecosystem already uses it (Yapped: PostgreSQL 17; YapScan proposal).
SQLite would suffice for the alpha's load but makes concurrent writer processes and PITR awkward; no gain.

### 4.2 Backend language and framework

| Criterion | Python + FastAPI (+ SQLAlchemy 2, Alembic) | Python + Django | TypeScript + Next.js (as Yapped) | Go |
|---|---|---|---|---|
| Reuse of M0.2 settlement code and its 55 tests | **direct** | direct | rewrite + port tests | rewrite |
| Exact big-integer arithmetic (u128 intermediates) | native `int` | native | `BigInt` everywhere; JSON needs care | `math/big` / u128 by hand |
| Admin/moderation UI for a solo operator | build or add a library | **built-in admin** | build | build |
| Fit with ecosystem proposals | YapScan proposal is FastAPI | — | Yapped is Next.js | — |
| Typed API contract to the frontend | OpenAPI generated from models | DRF/ninja add-ons | shared TS types | OpenAPI |
| Async I/O for gateway/notifications | yes | partial | yes | yes |
| Operational footprint | one process + worker | same | one Node process | single binary (smallest) |

**Recommendation (ADR-0003): Python 3.12+ with FastAPI, SQLAlchemy 2 and Alembic; background worker in the
same codebase** (a simple PostgreSQL-backed job loop with `SELECT … FOR UPDATE SKIP LOCKED`, no broker).
Reasons: direct reuse of the M0.2 reference settlement and its tests, native exact integers, consistency with
the YapScan proposal. Cost: no built-in admin; moderation tooling is a small set of server-rendered admin
pages. **Main alternative: TypeScript full stack (Next.js + Prisma + PostgreSQL)** as in Yapped — one
language end to end and an existing codebase pattern, at the price of porting the settlement code and handling
money as `BigInt`. This choice is an owner decision (D17); the rest of the architecture does not depend on it.

### 4.3 Frontend — React + TypeScript SPA, installable as a PWA (recommended)

Needed: mobile-first UI, RU/EN i18n, and — only in a later self-custody stage — Web Crypto signing in the
browser, which works (feasibility check F1). React + TypeScript + Vite, served as static files by the reverse
proxy; a PWA manifest gives an "installed" home-screen app (relevant to storage durability, see wallet design).
Server-side rendering is not needed (no public SEO surface; private communities). Strict CSP, no third-party
scripts, Subresource Integrity on the built bundle.

### 4.4 Other components

| Need | Choice | Note |
|---|---|---|
| Reverse proxy, TLS | Caddy | automatic certificates, static file serving |
| Email | transactional email provider (free tier) via SMTP | magic links, digests |
| Jobs | PostgreSQL job table in the worker | no Redis/RabbitMQ |
| Chain gateway (stage 2+) | small C++23 program linking the YapChain SDK (M2.8.5), exposing a local Unix-socket JSON API | same language and toolchain as YapChain; or the SDK's own CLI if it offers the needed calls |
| Backups | `pg_dump` + WAL archiving (pgBackRest or WAL-G) to off-site storage | see deployment |
| Monitoring | node/postgres exporters + a minimal alerting script, or Uptime Kuma | see deployment |

## 5. Authentication and authorization

Kept strictly separate from wallet signing (see [wallet design §2](wallet-design.md#2-five-functions-that-must-not-be-conflated)).

- **Application authentication (MVP):** email magic links (single-use, 15-minute expiry) creating a server
  session in an `HttpOnly; Secure; SameSite=Lax` cookie. **Passkeys (WebAuthn) as an optional second login
  method** — they authenticate to YapBet; they do not sign YapChain transactions. Telegram Login later (D11).
- **Authorization:** role per membership (owner, admin, member) plus per-market roles (creator, resolver,
  reviewer) derived from data, checked in service functions, never in the UI only.
- **Step-up for sensitive actions** (stage 2+: registering a withdrawal address, withdrawing): fresh
  re-authentication (passkey or new magic link) and a time delay for newly registered addresses.
- **Adult-only (D14):** self-declared age gate at sign-up in the MVP; verification method is a legal question.

## 6. Key flows (summary)

| Flow | Transaction boundary (one DB transaction) | Details |
|---|---|---|
| Place stake + forecast | lock market row → check open, caps, balance → insert prediction → ledger posting → log entry → receipt | [domain model §5](domain-model.md#5-transaction-boundaries) |
| Close market | lock market → state `CLOSED` → compute prediction-set root → log entry | close is time-driven by the worker; requests after close are rejected by sequence |
| Resolve → finalize | resolution proposed (tx1); dispute window; finalize: settlement postings + scores + log entry (tx2) | [resolution](resolution-and-disputes.md) |
| Withdraw (S2) | tx1: debit user → pending + create intent; gateway signs/broadcasts; tx2: final → posting | [accounting §6](accounting-and-settlement.md#6-on-chain-operations-intents-outbox-and-reconciliation) |
| Anchor (S1) | worker builds daily root → intent → gateway → final → `anchor` row | [verifiable markets](verifiable-markets.md) |

## 7. Staging

| Stage | Chain | What exists |
|---|---|---|
| S0 prototype / closed alpha | none (I0 points) | app, PostgreSQL, signed receipts, hash-chained log, export |
| S1 public anchoring | YapChain anchoring only | + chain gateway, own full node, daily anchors (Burn 1 yip with memo) |
| S2 YAP ledger with exit | I2 reserve-backed ledger **with** deposits from / withdrawals to user-controlled addresses, introduced together | + YAP communities, reserve, outbox for withdrawals, deposit attribution; no YAP balance without a working withdrawal |
| S3 wallet UX and automation | same model | + payment requests/deep links if available, saved addresses, clearer states; candidate critical checkpoints |
| S4 (research) | wallet-native or embedded custody, per-stake proofs, more decentralized mechanisms | only on evidence that users want it |

Details and justification: [chain integration §5](chain-integration.md#5-recommendation-and-staged-path).

## 8. What this architecture deliberately does not do

No smart contracts or new YapChain operations; no operator-held user keys (I3); no microservices; no message
broker; no cryptographic anonymity; no real money; no production wallet in the MVP; no custom cryptography.
