# Threat Model

Status: **PROPOSED (M0.3)**. Scope: the recommended architecture ([system design](system-design.md)) across stages
S0 (points) to S2 (YAP with self-custody exit) and S3 (wallet UX). "Blocks MVP" means the closed alpha (S0) cannot responsibly start
without the listed mitigation.

## 1. Assets

| Asset | Stage | Value |
|---|---|---|
| Play balances (points) | S0+ | none in money; social/fairness value |
| YAP reserve (hot, cold), anchor address | S1+ | YAP; testnet/mainnet value open (A9) |
| Integrity of markets, resolutions, settlements, scores | all | the product's core trust |
| Personal data: identities, emails, community membership, predictions, reasons, evidence | all | privacy, legal |
| Keys: log-signing, reserve hot/cold, anchor, session secrets, server HMAC key | all / S1+ | integrity and custody |
| Availability of the service and the evidence log | all | social |

## 2. Trust assumptions

- The operator (solo developer) is honest but fallible; members can detect some operator misbehaviour
  (verifiable markets) but cannot prevent it.
- The VPS provider and the OS are trusted; full server compromise is in scope as an adversary, not prevented.
- YapChain safety holds (< 1/3 Byzantine power); liveness can fail.
- The operator's own full node is trusted for reads; a second independent node is used to confirm large withdrawals.
- Members' devices are their own responsibility; YapBet holds no user signing keys.

## 3. Threats

| # | Threat | Assets at risk | Attacker capabilities | Mitigations | Residual risk | Blocks MVP? |
|---|---|---|---|---|---|---|
| T1 | **Malicious users** (spam, abusive markets, rule-gaming, multi-accounts) | integrity, other members | normal account, many invites | invite-only communities, rate limits, stake caps (D-M3), D6 checks, reports, admin removal | spam inside a community until removed | yes: rate limits, reports, D6 checks |
| T2 | **Malicious community admin** | integrity of their community, members' privacy | admin role | admins with a position cannot cancel/review; all admin actions logged and member-visible; Hidden Identity mode hides identities from admins | admins can still remove members and close the community; colluding admins in tiny groups | yes: position-based ineligibility, logging |
| T3 | **Malicious market creator** (bait rules, hidden conditions, self-influenced outcome) | other members' stakes | creates markets | rules commitment before first prediction; append-only clarifications; conflict declaration; disputes; event void fallback | members accept unclear rules | no (procedures are part of MVP scope) |
| T4 | **Malicious resolver** | stakes, scores | proposes outcomes | evidence requirement; dispute window; reviewer without position; void fallback; resolver history on profiles | collusion of resolver and the only eligible reviewer | yes: dispute procedure |
| T5 | **Malicious or compromised operator** | everything | DB and code control | signed receipts, hash-chained log, commitments, member export, verification tool; S1 public anchors; gateway caps limit reserve loss; cold reserve offline | operator can censor, alter unchecked data, read all private data, print points; members detect only what they check | no (accepted for play money; documented) |
| T6 | **Compromised user wallet** (S2+) | user's withdrawn YAP | user key theft | outside YapBet; registered withdrawal addresses with step-up and cooling-off limit redirection | user's own funds outside YapBet | no |
| T7 | **Compromised frontend** (malicious update, XSS, dependency) | sessions, actions as the user, private data | runs code in the YapBet origin | strict CSP, no third-party scripts, SRI on bundles, pinned dependencies with lockfile review, Trusted Types, step-up for withdrawals; no keys in the browser | an attacker with deploy access can act as any logged-in user in the app | yes: CSP, dependency pinning |
| T8 | **Compromised backend process** | ledger, data, ability to request withdrawals | code execution as the app user | gateway is a separate process/user that enforces caps and refuses foreign nonces; DB roles (insert-only on log/postings); reserve cold key offline | full play-ledger control; hot-wallet float loss up to the cap | partly: DB roles (S0); gateway caps (S2) |
| T9 | **Database corruption** | ledger, log | disk/software failure | PostgreSQL checksums, WAL archiving + PITR, daily verified restores, invariant checks (A1–A5) on start-up and daily, log hash-chain verification | loss since last WAL segment | yes: backups + restore test |
| T10 | **Blockchain RPC inconsistency** | deposit credits, withdrawal finality, anchors | lagging/forked/lying node, index gaps | own full node; second independent node for large amounts; never infer failure from missing index entries; non-execution only by protocol proof; chain-id/genesis checks | both nodes wrong (operator-controlled infra) | no (S1+) |
| T11 | **Quorum loss** on YapChain | anchors, deposits, withdrawals | network halt | play is off chain (H1) and continues; intents stay pending and resume; UI shows "network delayed" | delayed anchors and withdrawals | no |
| T12 | **Lost signing keys** (log-signing, reserve, anchor) | verifiability, reserve | key loss | encrypted keystores, offline backups in two places, documented rotation (log key) and reserve migration (new address + public notice) | reserve key loss without backup = loss of those YAP (accounts cannot rotate keys) | S0: log key backup yes |
| T13 | **Duplicate execution attempts** | reserve | crashes, retries, races, reserve migration | intent keys, nonce binding, persisted bytes, gateway refuses a second body per nonce without non-execution proof; obligation-level rules (one binding per obligation, re-binding only with proofs, fulfilment posted once, memo reference, two-way reconciliation — accounting §6.3) | none known if keys sign only via gateway | no (S1+) |
| T14 | **Escrow / reserve theft** | reserve | hot key theft, gateway compromise | hot/cold split, hot cap, per-user and daily limits, withdrawal cooling-off, alerts, separate OS user for the gateway | up to the hot cap | no (S2) |
| T15 | **Reserve insolvency** | users' YAP balances | bugs, theft, out-of-band spending | reconciliation (A4/A5), freeze on mismatch, public reserve | users lose part of balances if the operator cannot top up | no (S2+) |
| T16 | **Privacy leakage** | personal data, predictions | members, admins, observers, breach | Hidden Identity mode rules, scoped identifiers, nothing personal on chain, minimal logs, export/erasure, encryption at rest for backups | small-set inference; operator sees all; breach exposes all | yes: nothing on chain; minimal data |
| T17 | **Abuse and harassment** | members' wellbeing | markets/comments about people | D6 prohibitions regardless of consent, consent flow, reports, removal as event void, member removal | harm before removal | yes |
| T18 | **Sybil accounts** | allowances, votes, aggregates | multiple identities | invite-only, one email per account, votes only among eligible members, allowances worthless (points) | a member's second account in a small community | no (points); revisit before YAP allowances |
| T19 | **Denial of service** | availability | request floods | reverse-proxy rate limits, small attack surface (no public communities), caching of static assets | a determined DDoS takes the VPS down | no |
| T20 | **Backup and restore failures** | ledger, log | silent backup failure | monitored backup freshness, monthly restore test with invariant check, off-site copy | restore loses data since last good backup | yes: tested restore before alpha |

## 4. Explicit non-goals

- Preventing a malicious operator from cheating; only making some cheating detectable.
- Anonymity from the operator or from colluding members in small groups.
- Censorship resistance; availability under DDoS; high availability.
- Protection of users' self-custodied keys (S2+) beyond address-registration safeguards.
- Legal compliance claims of any kind.

## 5. Guarantees the MVP cannot provide

- That resolutions are true, that rules are fair, or that the operator did not see private content.
- That every member's prediction was included, unless that member checks their own receipt.
- That logs shown to different members are identical, unless they compare heads (S0) or check anchors (S1+).
- That points have any value or will be converted (they will not, D4).
- That YAP held in YapBet (S2+) is safe from operator failure; the exit right (available from the start of S2) limits exposure, it does not
  remove it.
- Exactly-once on-chain execution independent of the operator running reconciliation (see
  [accounting §6](accounting-and-settlement.md#6-on-chain-operations-intents-outbox-and-reconciliation)).
