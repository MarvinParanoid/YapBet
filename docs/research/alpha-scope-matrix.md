# Closed STANDALONE alpha: scope matrix and milestone re-cut

Status: **RESEARCH / PLANNING PROPOSAL (2026-12-04) for owner review.** No code, test, schema or other document is
changed by it. Nothing here is decided: every classification is a recommendation until the owner accepts it, and any
change to an accepted decision (D-numbers) is marked "needs owner decision". Companion document:
[frontend alpha plan](frontend-alpha-plan.md).

Basis: branch `research/alpha-scope` from `5f9de1a` (M1.8 complete locally, not yet accepted or published).

Labels used throughout: **[F]** verified fact (read in the cited document or code at `5f9de1a`), **[A]** assumption
(not verified, stated so it can be checked), **[R]** recommendation.

## 1. New goal and what it changes

**Goal (owner, 2026-12-04) [F, from the task statement].** A closed alpha for about 10 to 20 known adult participants in
two modes:

- **STANDALONE**: a permanent, supported mode. Persistent internal currency (YAP) on the existing PostgreSQL ledger and
  settlement engine. No deposits or withdrawals. No blockchain infrastructure, keys or gateway. No fabricated chain
  artefacts. Bounded internal issuance.
- **YAPCHAIN_BACKED**: the existing real-chain architecture, used for a later beta after a one-way, operator-funded
  migration (designed separately).

Keyword screening stays best-effort (D102, D105).

**What the M1 roadmap assumed [F].** [M1 roadmap](../spec/m1-roadmap.md) makes the real chain mandatory for the alpha
(REQ-B1, D3', D50): M1.4 (testnet slice), M1.11 (node, gateway, testnet deployment) and M1.12 (testnet readiness) are
**blocked on a reachable YapChain testnet** and on the M2.8.5 interface; M1.9 contains daily on-chain anchors and
signed reserve reports. The accounting model has **no way to create YAP**: "Nothing in the ledger can mint YAP"
([accounting invariants §2](../spec/accounting-invariants.md)); the grant budget is funded by an on-chain transfer
(ACC-2, ACC-25); the reserve identity ACC-20 ties the ledger to the chain.

**Consequence [F + R].** The chain-blocked milestones leave the alpha critical path. In exchange, STANDALONE needs
**one genuinely new backend piece** (bounded internal issuance with its own conservation invariant) and a small amount
of re-scoping in the wallet API and operations. Everything else the alpha needs is either already implemented
(M1.1 to M1.8) or is a bounded remainder of M1.9, M1.10, M1.11 and M1.12.

**What is already in place [F]** (routes checked by comparing `docs/spec/openapi/yapbet-api.yaml` with the FastAPI
decorators in `backend/src/yapbet/api/routes/`): 138 of the 170 OpenAPI operations have a route. The 32 without one are
listed in §6.

## 2. Classes

| Class | Meaning | Test of the class |
|---|---|---|
| **P0** | Mandatory before the first participant is admitted | a failure blocks admission |
| **P1** | May be delivered while the alpha runs | alpha operation is safe without it, for 10 to 20 known adults and one operator, for the stated reason |
| **P2** | Mandatory before the YAPCHAIN_BACKED beta | chain-specific, or only matters with external value, custody or a larger or unknown population |
| **P3** | Later (wider beta, M2.x) or never | nonessential for either alpha or backed beta |

"Not waived": deferral is never a waiver. Items marked **P2** that come from the legal register stay open there.

## 3. Hard rules kept at P0 (not waivable)

Each is represented by rows in §5, marked **(keep)** where the requirement already exists.

1. Correct accounting and settlement (M1.8 accepted; conservation invariant; settlement freeze).
2. Authentication and authorization (M1.5 surface, staff step-up D62, D58 CSRF).
3. Hidden-market privacy (T-PRV suite, D46, D63, D76, D81).
4. Moderation and abuse reporting (reports, staff queue, review holds, removal, suspension).
5. Grant limits and duplicate prevention (D35, D56, D57, D75, D85).
6. Audit integrity appropriate to STANDALONE (signed daily audit heads preserved off host; AUD rows).
7. Backup and tested restoration.
8. Essential operational monitoring.
9. Participant rules and privacy disclosures (rewritten for STANDALONE).
10. Migration feasibility demonstrated against a real localnet.
11. Existing admission gates and the D42/D116 requirements.

## 4. Reading guide for the external-chain gates

For every gate that exists only because of the chain, §5 says **inapplicable to STANDALONE** and why. A gate moves to
the beta (P2) only if it is genuinely inapplicable. Gates that look chain-related but still bite in STANDALONE are kept
(for example D39 hosting, D38 e-mail, L1 to L3, L5 to L11).

## 5. The matrix

Columns: **Source** points to the document or decision. **Return** is where a deferred item comes back. "B-" milestones
are on the beta path (§7). "A-" milestones are the alpha cut (§7).

### 5.1 STANDALONE mode (new work)

| ID | Requirement | Source | Class | Rationale | Dependency | Return |
|---|---|---|---|---|---|---|
| SA-01 | Deployment mode setting (STANDALONE or YAPCHAIN_BACKED). In STANDALONE the gateway, watcher, node and key stores are not deployed and nothing at startup requires them. `/readyz` has no chain checks. | owner goal; [deployment §3b](../spec/deployment-and-operations.md) | **P0** | Without it the stack cannot start without a chain. Today `getChainStatus` and the wallet routes presuppose one [F: `api/routes/yap.py`]. | none | A-M1.9-S |
| SA-02 | Bounded internal issuance: a dedicated issuance account (contra, like `chain_reserve`), a hard cap enforced in the database, only named posting kinds may draw on it (grants, an operator-equity top-up for corrections), every draw audited. Replaces "grant budget funded on chain". | [accounting invariants §2, §4.6](../spec/accounting-invariants.md) (ACC-2, ACC-25) | **P0** | Needed so that grants and corrections can exist at all. The cap is the "bounded" in the owner's definition. This amends an accepted invariant ("nothing can mint YAP"), so it **needs owner decision** (stop condition 3 of the M1 roadmap). | SA-01 | A-M1.9-S |
| SA-03 | Conservation invariant for STANDALONE: sum of member, escrow, operator and unclaimed accounts equals cumulative issuance (the issuance contra account). Runs inside `invariant_check`; failure freezes settlement as today. Replaces ACC-20 in this mode. | [accounting invariants §7, §9](../spec/accounting-invariants.md) | **P0** | Correct accounting is non-waivable; ACC-20 cannot be evaluated without a chain, so something must replace it. | SA-02 | A-M1.9-S |
| SA-04 | No fabricated chain artefacts: no `chain_tx`, no `tx_id`, no addresses, no deposit codes, no "network" fields, no mock hashes in any API response, receipt, log or export in STANDALONE. A grant is a ledger posting with a receipt of the existing grant kind, nothing more. | owner goal; [yapchain-first](../architecture/yapchain-first.md) | **P0** | Honesty rule from the owner. Also what keeps later migration clean (rows stay identical; chain data is added, never rewritten). | SA-01 | A-M1.9-S |
| SA-05 | API surface by mode: in STANDALONE the operations `getDepositInstructions`, `rotateDepositCode`, address and withdrawal operations, reserve reports, `getPublishedAddresses`, `getChainStatus` answer a stable, documented refusal (or are absent from the mode's OpenAPI view); balance, history, grant claim and account receipts stay. | [OpenAPI](../spec/openapi/yapbet-api.yaml) | **P0** | A UI needs a stable contract. Chain-shaped endpoints returning fake data would breach SA-04. | SA-01 | A-M1.9-S |
| SA-06 | History rows are mode-neutral: the same row kinds, identifiers and timestamps whatever the mode. After migration only new kinds (deposit, withdrawal) appear. | owner goal | **P0** | Allows one-way migration without rewriting history; the frontend must not encode mode into ordinary rows. | SA-04 | A-M1.9-S, B-MIG |
| SA-07 | Operator-equity budget split: separate, capped budgets for welcome grants and for REQ-R8 corrections, both drawn from the issuance cap. Alert at 10 percent (OPS-D10). | [accounting invariants §8](../spec/accounting-invariants.md), D40 | **P0** | Corrections "credited from operator equity, never debited" (REQ-R8) need equity to exist. | SA-02 | A-M1.9-S |
| SA-08 | Non-regression of YAPCHAIN_BACKED: the existing chain code, the `localnet` CI job and the M1.2/M1.3/M1.5 to M1.8 real-localnet acceptances keep running green on every alpha commit. | [M1 roadmap §4](../spec/m1-roadmap.md) | **P0** | STANDALONE is a mode, not a fork. Losing the backed path would defeat the migration plan. | SA-01 | continuous |
| SA-09 | Migration feasibility, demonstrated on a real localnet (not a fake chain, test strategy TS-8): take a STANDALONE database (fixture with grants, markets, challenges, disputes), fund a reserve from an operator key to the total liability, run a prototype conversion, enable the gateway and watcher, and obtain reconciliation `PASS` with every historical identifier and timestamp unchanged. A written contract for the real one-way tool is part of the result. | owner goal | **P0** | The owner requires feasibility before admission, so that STANDALONE data is never a dead end. A spike plus contract, not the production tool. | SA-02, SA-06; existing localnet harness | A-M1.9-M (spike); B-MIG (tool) |
| SA-10 | Productised one-way migration tool (dry run, operator-funded reserve, opening postings that name the funding transaction, idempotent, refuses to run twice, freeze during the cut, rehearsal on the testnet). | owner goal | **P2** | Only needed when the beta exists. The P0 spike already shows it can be done. | SA-09, M1.4 testnet | B-MIG |
| SA-11 | Public supply statement (issued, in circulation, held by operator) for participants. | new | **P3** | Participants see their own balance and history. A staff view of the same figures is P0 (OPS-04, SA-03). A public statement matters when external value or strangers exist. | SA-03 | B-M1.9 (as the reserve report) |

### 5.2 Accounting, settlement and the M1.5 to M1.8 backlog

| ID | Requirement | Source | Class | Rationale | Dependency | Return |
|---|---|---|---|---|---|---|
| AC-01 | **(keep)** M1.8 accepted, remotely CI-green and published: resolution, disputes (decider chain D107), votes, challenge H13, removals, community closure cascade, reports, notifications N1, time exits (D114). | [M1 roadmap §M1.8](../spec/m1-roadmap.md); register D107 to D119 | **P0** | Correct settlement is the product. Complete locally, awaiting acceptance [F: git history, owner memory]. | owner acceptance | A-M1.8 |
| AC-02 | **(keep)** All economic, reputation and canonical vectors reproduce through the database path; randomised and crash/concurrency suites stay in CI. | [test strategy](../spec/test-strategy.md) | **P0** | Existing gate; no relaxation proposed. | none | continuous |
| AC-03 | **(keep)** Settlement freeze on invariant failure; `invariant_check` scheduled; corrections only as credits (REQ-R8). | [accounting §7, §8](../spec/accounting-invariants.md) | **P0** | As above. | SA-03 | A-M1.9-S |
| AC-04 | Operator correction procedure is a runbook entry with an audited command (credit from operator equity, logged reason, public correction entry). | REQ-R8, D40 | **P0** | Needed the first time a restore or a defect harms a participant. | SA-07 | A-M1.12 |
| AC-05 | Image evidence upload (`createEvidenceUpload`, `getEvidenceContent`, re-encoding sandbox, blob store, restic backup of evidence). | D112; [M1.8 plan Q5](m1.8-resolution-disputes-plan.md) | **P3** | Links and text notes are enough for 10 to 20 people; images are the largest new attack and operations surface. Removing it also removes `EvidenceBackupStale` and the 180-day deletion job. | none | M2.3 |
| AC-06 | `addEvidence` after the proposal, `claimDispute` (admin round). | D112, D107 | **P3** | Both decided out by the owner. | none | not planned |
| AC-07 | Community-admin report routing (`listCommunityReports`, `handleCommunityReport`, `IN_REVIEW`). | D113 | **P3** | One staff queue decided (D113); with 10 to 20 people one operator handles it. | none | M2.3 |
| AC-08 | `editComment`, `renamePasskey`, `getNotificationPreferences`/`updateNotificationPreferences`, `liftMemberRemoval`, `staffLiftRemoval`, `staffTransferOwnership`. | OpenAPI | **P1** | Convenience operations with an operator or CLI workaround (a member can delete and repost; removal lifts and ownership transfers are rare and can be done by the operator by command). | none | A-M1.13 |

### 5.3 Grants and anti-abuse

| ID | Requirement | Source | Class | Rationale | Dependency | Return |
|---|---|---|---|---|---|---|
| GR-01 | **(keep)** Welcome grant: once per user, invited users only, per-inviter cap and daily cap enforced in the database, budget never overdrawn, `claimWelcomeGrant` for deferred grants (D56, D57, D60, D75). | D35, [accounting §4.6](../spec/accounting-invariants.md) | **P0** | Grant limits and duplicate prevention are non-waivable. In STANDALONE the budget comes from SA-02, the rest is unchanged. | SA-02 | A-M1.9-S |
| GR-02 | **(keep)** One grant per e-mail exclusion identifier; first issuance wins (D75). | D75 | **P0** | As above. | none | done in M1.6 |
| GR-03 | D85 legacy exclusion backfill: run `backfill-grant-email-exclusions --dry-run` on the alpha database. Inapplicable as a run if the production database is created fresh at or after M1.9 (no account credited before M1.6 exists). | D85, [operations §11a.9](../spec/deployment-and-operations.md) | **P0** (verify) | Procedure ready [F]. On a fresh database the dry run reports zero rows, which is the evidence. If any pre-M1.6 data is carried over, the full procedure applies. | fresh-DB decision | A-M1.12 |
| GR-04 | Grant defaults for STANDALONE: re-confirm 100 YAP, 20 per inviter, 20 per day for a population of 10 to 20; set the issuance cap and the budgets. | D35, F1 | **P0** (owner decision) | Defaults were sized for a funded testnet budget of 10 000 YAP; the numbers are owner choices but must be set before the first grant. | SA-02 | A-M1.9-S |
| GR-05 | Anomaly review of grants for the alpha (inviter farming). | [accounting §4.6](../spec/accounting-invariants.md) | **P1** | In STANDALONE the YAP cannot leave; farming only distorts boards. Caps stay. | SA-02 | A-M1.13 |

### 5.4 Authentication, authorization and privacy of hidden markets

| ID | Requirement | Source | Class | Rationale | Dependency | Return |
|---|---|---|---|---|---|---|
| AU-01 | **(keep)** E-mail login (link plus code), sessions, CSRF (D58), rate limits, step-up for sensitive actions, sign-up with age confirmation (L1). | M1.5; [auth §2 to §6](../spec/auth-and-security.md) | **P0** | Implemented and accepted. Alpha adds only the frontend and the e-mail provider. | LEG-04 | done |
| AU-02 | **(keep)** Staff accounts with passkey enrolment by one-time CLI code (D62) and step-up; role and cross-community isolation tests. | D62; [auth §7](../spec/auth-and-security.md) | **P0** | The operator console must not rely on ordinary login. | none | done |
| AU-03 | Passkey login for members in the UI. | D5 | **P1** | The backend works; e-mail login is enough. | frontend | A-M1.13 |
| AU-04 | **(keep)** Names-hidden privacy on every channel (comments, feeds, receipts, settlement, cancellation, votes, aggregates, errors, timing), the leakage suite and the wire-level assertion in the frontend E2E. | [privacy §2](../spec/privacy-requirements.md); D63 to D70, D81, D97 | **P0** | Hidden-market privacy is non-waivable. Residual risks (small cohorts, collusion, timing, operator DB access) stay documented. | none | continuous |
| AU-05 | **(keep)** D86 consent-draft revision API (authenticated, ownership, history, consent bound to normalized content, earlier consent invalidated, race-safe). | D86; [M1.10 gate](../spec/m1-roadmap.md) | **P0** | Owner-set gate before the production frontend. **Not in the OpenAPI document or the routes** [F]. Needed for markets about a member. | none | A-M1.9-A |
| AU-06 | Participant disclosure of privacy residuals (what the operator can see, small-group inference, timing). | [privacy §9](../spec/privacy-requirements.md) | **P0** | Disclosure is non-waivable; wording is part of LEG-03. | LEG-03 | A-M1.12 |
| AU-07 | Client-side verification of receipts in the browser (signature check against published keys). | [FE plan §4](../spec/frontend-integration.md) | **P1** | Server-side verification and the export are the evidence; browser verification is a trust bonus. | frontend | A-M1.13 |

### 5.5 Audit integrity and verification

| ID | Requirement | Source | Class | Rationale | Dependency | Return |
|---|---|---|---|---|---|---|
| AUD-01 | **(keep)** Community log with signed heads, member-visible (`listLogEntries`, `listSignedHeads`), receipts and inclusion proofs. | M1.3 to M1.8 | **P0** | Implemented; participants can check history and compare heads. | none | done |
| AUD-02 | **Signed daily audit-log heads with independent preservation** (SEC-AL4), STANDALONE form: a daily signed head of the operator audit log written to a location the application cannot rewrite (the existing off-site backup bucket with object lock, plus a copy to the operator by e-mail or a second host). Chain anchoring is not used. | register "audit truncation"; [auth §8.3](../spec/auth-and-security.md); M1.9 | **P0** | The owner marked this a mandatory beta-readiness item; the non-waivable rule here is "audit integrity appropriate to STANDALONE". Without a chain, detection of suffix truncation relies on an independently preserved head. **Disclose** that a determined operator is still trusted. Needs owner acceptance of the STANDALONE form. | OPS-02 | A-M1.9-A |
| AUD-03 | Daily on-chain anchors of community-log heads (`Burn{1 yip}` plus memo), anchor verification in the verification CLI. | D52; [M1.9](../spec/m1-roadmap.md) | **P2** | **Inapplicable to STANDALONE**: needs a chain. Members still compare signed heads (AUD-01). | gateway, testnet | B-M1.9 |
| AUD-04 | Signed reserve reports, per-member inclusion proofs in balance statements, public reserve status (`getMyBalanceStatement`, `listReserveReports`, `getPublicReserveStatus` and siblings). | D55, REQ-W8 | **P2** | **Inapplicable to STANDALONE**: there is no reserve. The staff conservation view (OPS-04) covers the operator's need. | SA-09 | B-M1.9 |
| AUD-05 | Community-log export and a standalone verification CLI that checks receipts and heads offline. | REQ-V1; M1.9 | **P1** | The API already returns entries, proofs and keys. A CLI is useful for the keen few. | none | A-M1.13 |
| AUD-06 | Public verification portal, explorer-style pages, explorer links. | M1.10 (YapScan links), P2 list | **P3** | Explicitly preferred deferrals. Receipts and the technical detail view suffice. | none | M2.x |
| AUD-07 | `restore` incident entry type in community logs (OPS-D6). | [operations §7.3](../spec/deployment-and-operations.md) | **P1** | Needs a canonical-formats addition; at 10 to 20 people an in-app notice and the operator correction cover it. | none | before beta |

### 5.6 Moderation, abuse, identity disclosure and legal readiness

| ID | Requirement | Source | Class | Rationale | Dependency | Return |
|---|---|---|---|---|---|---|
| MOD-01 | **(keep)** Reporting (`reportContent`), one staff queue (D113), review holds with author-facing reasons (D79, D84), staff removals, suspension, community closure cascade (D110, D117). | M1.6, M1.8 | **P0** | Non-waivable. The staff console covers these (FE-08). | none | done |
| MOD-02 | **(keep)** D6 prohibited-topic list and the RU/EN dictionaries: final owner review of the term lists (D87); no new research, no expansion. | D6, D87, D105; F3 | **P0** (owner review only) | F3 puts D6 on the admission checklist. D105 forbids further screening work, so the only remaining step is the owner's yes. | none | A-M1.12 |
| MOD-03 | **(keep)** D42 identity-disclosure policy approved as a complete written policy, **and** the six pre-admission decisions of D116: (1) authority and jurisdiction verification, (2) final retention schedule for case files and audit entries, (3) external-disclosure review arrangements, (4) data-incident procedure, (5) exceptional notification restrictions, (6) final legal and privacy review. | D116; [D42 policy](../product/d42-identity-disclosure-policy.md) | **P0** | Existing admission gate; nothing in it is chain-specific, so nothing moves. Sized for one operator, no policy platform (as D116 says). | counsel input | A-M1.12 |
| MOD-04 | D42 implementation: case-scoped, re-authenticated, audited `staffRevealIdentity`; no bulk export; direct DB access documented as an operator capability. | D116 | **P0** | Implemented in M1.8 [F: `staff_reveal.py`]. A UI for it is **P1**: the operator can call the API or CLI. | none | done; UI A-M1.13 |
| MOD-05 | Quarterly disclosure review and six-month policy review. | D42 §12 | **P1** | Calendar items after admission. | MOD-03 | A-M1.13 |
| LEG-01 | **(keep)** Pre-admission checklist of the legal readiness policy: invited known adults, non-commercial, rules and notices shown, minimal data, proportionate legal review recorded, **a tested way to suspend participation or functionality**. | [legal readiness §2](../product/legal-readiness.md) | **P0** | Owner-approved policy. Item 3 text must be rewritten for STANDALONE (LEG-03). Item 6 is met by the existing freeze, suspension and closure operations plus a drill. | LEG-03 | A-M1.12 |
| LEG-02 | **(keep)** F1 to F4 as decided on 2026-12-03: F1 review above 30 participants or three communities (alpha target 10 to 20 sits below it); F2 named escalation triggers as runbook entries; F3 D38, D39, D42 and D6 on the checklist; F4 minimal access-controlled invitation list with legal basis, retention and privacy-notice line. | [F1 to F4 decision](../product/legal-f1-f4-decision.md) | **P0** | Decided, so mandatory. The invitation list is the only new data record. | none | A-M1.12 |
| LEG-03 | Participation rules, privacy notice and the **STANDALONE disclosures**, RU and EN: the currency is internal, has no external value, cannot be withdrawn or sent, is not redeemable, may be reset, paused or ended by the operator with at least 30 days' notice (D26' adapted), and may later be converted in a one-way migration to a chain-backed form; names-hidden is concealment from members, not from the operator; what staff can see; retention. Replaces the custody, loss and testnet reset wording. | [legal readiness §2 item 3](../product/legal-readiness.md); [frontend §7.1](../spec/frontend-integration.md) | **P0** | Disclosure is non-waivable; the old text describes custody of testnet YAP and a wallet that do not exist in this mode. **Never claim chain backing.** Needs owner approval and a native RU read. | SA-04 | A-M1.12 |
| LEG-04 | D38 e-mail processor chosen, data-processing terms in place, tracking off. | D38; F3 | **P0** | Login links need e-mail; an admission-checklist item. Not chain-related. | owner | A-M1.12 |
| LEG-05 | D39 hosting provider and region (EU preferred). | D39; F3 | **P0** | Same. STANDALONE makes this easier (one small VPS). | owner | A-M1.12 |
| LEG-06 | D9 retention periods (raw IPs, login tokens, reports, audit, closed communities) approved; retention jobs exist or are performed by runbook. | D9; [privacy §5](../spec/privacy-requirements.md) | **P0** | Minimal data collection needs defined retention. **[A]** that retention jobs exist for IPs and tokens: not verified here; confirm in A-M1.9-A. | owner | A-M1.9-A |
| LEG-07 | Proportionate legal review recorded, covering L1 (age), L2 (gambling or promotional-game classification of an internal currency), L3 (GDPR/152-FZ, hosting), L4, L5, L6, L7, L8 (retention vs immutable logs, **minus** non-erasable chain data), L9, L10, L11, L17 (no forfeiture, no sweep of balances). | [legal readiness §4](../product/legal-readiness.md) | **P0** | These apply to STANDALONE. L2 changes in character (no transferable token) but still needs a recorded view. | counsel input | A-M1.12 |
| LEG-08 | L12 (promotional game with transferable tokens), L13 (custody of crypto-assets), L14 (AML/KYC), L15 (permanence of public on-chain data), L16 (terms for custodial balances). | auth §13; legal readiness §4 | **P2** | **Inapplicable to STANDALONE**: the currency is not transferable out, is not a crypto-asset, and nothing is public on a chain. They become live at migration and are **not resolved**, only moved. L12's inducement aspect (grants) stays inside LEG-07 under L2. | SA-10 | B-M1.12 |
| LEG-09 | Escalation triggers as live runbook entries (public registration, commercialisation, external value, growth beyond F1, under-age, complaint, authority request, data incident, employer community, outside jurisdictions). | legal readiness §3; F2 | **P0** | Owner-approved; cheap; part of LEG-02. | none | A-M1.12 |

### 5.7 Participant data rights

| ID | Requirement | Source | Class | Rationale | Dependency | Return |
|---|---|---|---|---|---|---|
| DR-01 | Data export and account deletion, **operator-run procedure**: runbook with a tested command (export of a person's data; closing and erasure with the deletion journal re-applied after any restore, SEC-B4). | REQ-V2, V3, V4; D61 | **P0** (needs owner decision) | D61 keeps deletion a beta-readiness item. For 10 to 20 known people a tested manual procedure answers any right-of-access or erasure request in time and is honest in the privacy notice. Automating it is not required for admission. | DR-03 | A-M1.12 |
| DR-02 | Self-service export (`requestDataExport`, `listExports`, `getExport`, `downloadExport`) and account closing/deletion (`requestAccountDeletion` and its three siblings), with the cascade for the remaining balance. | M1.9; [privacy §6, §7](../spec/privacy-requirements.md) | **P1** | None of the 8 operations exists [F]. Self-service matters at scale. **Design note:** in STANDALONE there is no withdrawal, so the "remainder" options differ (keep claimable, or convert at migration); that choice belongs in the same spec as SA-02. | SA-02 | A-M1.13; before beta |
| DR-03 | Deletion remainder policy for a STANDALONE balance (never swept to operator equity; L17). | [privacy §7a](../spec/privacy-requirements.md) | **P0** (decision) | One sentence in the participant rules and the runbook. | none | A-M1.12 |

### 5.8 Operations, deployment, backup and monitoring

| ID | Requirement | Source | Class | Rationale | Dependency | Return |
|---|---|---|---|---|---|---|
| OPS-01 | **(keep)** Production deployment on one VPS: Compose with api, worker, PostgreSQL, Caddy; TLS, HSTS, CSP, secrets handling; **no node, gateway or key stores**. Image built from the lockfile without the `dev` group. | [operations §2, §9](../spec/deployment-and-operations.md); M1.5 dependency note | **P0** | M1.11 minus chain. | SA-01 | A-M1.11 |
| OPS-02 | **(keep)** Backups: pgBackRest with WAL archive, daily full, two repositories (local and off-site, client-side encrypted), 35-day retention; deletion journal exported; backup key escrow. Evidence-file restic job **dropped** (no uploads, AC-05). | [operations §7.1](../spec/deployment-and-operations.md); SEC-B1 to B4 | **P0** | Non-waivable. | OPS-01; OPS-13 | A-M1.11 |
| OPS-03 | **(keep)** Tested restoration: automated weekly drill into a scratch database with `verify-restore` (migrations at head, invariant check, log hash chains and signatures, audit chain); **one manual full drill on a separate machine from the escrowed key and off-site credentials before admission** (T-BAK-05), RTO recorded. Chain reconciliation step omitted. | [operations §7.2](../spec/deployment-and-operations.md) | **P0** | Non-waivable. The reconciliation half returns for the beta. | OPS-02 | A-M1.11 |
| OPS-04 | Monitoring **essentials** (Prometheus plus Alertmanager, rules as code, e-mail, external dead-man's switch): `InvariantCheckFailed`, `SettlementOverdue`, `SettlementFrozen`, `WorkerDown`, `ApiNotReady`, `ErrorRate`, `BackupStale`, `RestoreDrillStale`, `DiskSpace`, `CertExpiry`, `EmailDeliveryFailures`, `ClockStep`, `SignedHeadMissing`, `GrantBudgetLow`, `ExternalHeartbeatMissed`, plus a new `AuditHeadMissing` (AUD-02) and a staff conservation view (SA-03). A runbook per alert. | [operations §6](../spec/deployment-and-operations.md) | **P0** | Essential monitoring is non-waivable; this is the chain-free subset of the existing table. | OPS-01 | A-M1.11 |
| OPS-05 | Chain alerts: `GatewayNotReady`, `GatewayRestarting`, `GatewayDown`, `ChainStall`, `NodeLagging`, `IntentUnknownTooLong`, `GatewayHalted`, `ReconciliationFailed`, `NetworkIdentityMismatch`, `HotReserveLow`, `HotReserveAboveCap`, `AnchorOverdue`, `SuspenseGrowing`, `NodeDisk`. | operations §6 | **P2** | **Inapplicable**: the components do not exist in STANDALONE. | SA-10 | B-M1.11 |
| OPS-06 | Chain runbooks (stall, foreign nonce, cold top-up, key compromise, restore plus reconcile, network identity change, node unhealthy, gateway halt, grant-budget exhaustion via faucet). | operations §11a.1 to 11a.8 | **P2** | **Inapplicable**. Grant-budget exhaustion gets a STANDALONE version (raise the cap by owner decision) under OPS-07. | SA-10 | B-M1.11 |
| OPS-07 | Operator handbook, STANDALONE subset, rehearsed once: freeze and unfreeze, restore, correction (AC-04), moderation case, D42 reveal case, grant pause and cap change, user suspension and reinstatement, community closure, upgrade and rollback (§8.1, §8.3), incident procedure (§11), secrets rotation for session and signing keys. | [operations §8, §11](../spec/deployment-and-operations.md) | **P0** | Non-waivable operations readiness; stripped of chain steps. | OPS-01 | A-M1.12 |
| OPS-08 | Plaintext `deposit_code.code` column dropped after verifying every row is sealed; dropped before any production deployment. | M1.5 carry-over; [roadmap §M1.11](../spec/m1-roadmap.md) | **P0** | Schema is shared by both modes; on a fresh database there are no rows, so it is cheap and removes an owner-assigned risk. | none | A-M1.9-A |
| OPS-09 | Staging machine (OPS-D5) used for the manual restore drill and upgrade rehearsal; may be a short-lived second machine. | [operations §13](../spec/deployment-and-operations.md) | **P0** (as a drill machine only) | Needed only to satisfy OPS-03; a permanent staging environment is **P1**. | OPS-02 | A-M1.11 |
| OPS-10 | Resource measurements: whether node plus application fit on one VPS; chain timings; node disk growth. | [operations §12](../spec/deployment-and-operations.md) | **P2** | **Inapplicable** (no node). | none | B-M1.11 |
| OPS-11 | Smoke load check: 20 simulated participants, bursts near market close, one 20-predictor settlement; record latencies; no targets. | operations §12 (subset) | **P1** | Premature scaling is a stated deferral; a one-hour smoke test shows nothing is broken at alpha size. | OPS-01 | A-M1.13 |
| OPS-12 | OPS-D7 node placement, D8 second independent observer, OPS-D9 hot cap, D11 testnet reset policy, D12 cold-signing roles, RM-1, RM-2, RM-3, the single-VPS "admission decision with conservative limits". | register; operations §13; M1.4 | **P2** | **Inapplicable to STANDALONE**: they govern a chain, its custody and its resets. Not waived for the beta. | testnet | B-M1.4/B-M1.11 |
| OPS-13 | OPS-D1 hosting, D2 e-mail, D3 off-site storage, D4 critical-alert channel, D10 grant-budget alert thresholds (rebased on SA-07). | operations §13 | **P0** | Needed to run at all (LEG-04/05 overlap). | owner | A-M1.11 |
| OPS-14 | Security review of the deployed alpha: dependency and image scans, ZAP baseline against staging, header/CSP check, review of the threat model for what remains (T1 to T12; T13 to T15 reserve and nonce threats inapplicable). | [auth §14](../spec/auth-and-security.md); [threat model](../architecture/threat-model.md) | **P0** (reduced) | Authentication and authorization must be reviewed in the real deployment; chain threats T13 to T15 are inapplicable. Scope kept light (no external penetration test). | OPS-01 | A-M1.11 |
| OPS-17 | **E-mail delivery adapter** for the outbox: a transport to the processor chosen under D38 (SMTP or provider API), with bounce and permanent-failure handling into the existing `dead` state, locale templates (exist), no tracking. **Backend gap: only the `log` and `file` development sinks exist; the module states "M1.1 has no email provider"** [F: `notifications/sinks.py`, `config.py`]. | D38; [operations §10](../spec/deployment-and-operations.md); M1.5 | **P0** | Login (AU-01) is e-mail only, so without a real transport nobody can sign in. Small (one adapter behind the existing outbox interface) but not yet built. | LEG-04 | A-M1.9-A |
| OPS-15 | Retire `prototype/` after `web/` replaces it (FE-1); keep the public demo with its simulation strip. | FE-1; D41 | **P1** | No effect on admission. | none | A-M1.13 |
| OPS-16 | Alpha measurement plan (counts and timings only, weekly check-ins). | [roadmap §3](../plans/roadmap.md) | **P1** | Starts with the run. Deposit and withdrawal observations dropped. | none | A-M1.13 |

### 5.9 Reputation, verification and the rest of M1.9

| ID | Requirement | Source | Class | Rationale | Dependency | Return |
|---|---|---|---|---|---|---|
| RP-01 | Basic Results and Forecasting boards for the current period (two read endpoints `getResultsBoard`, `getForecastingBoard`; names-hidden contributions **excluded** until a season is finalised, which is stricter than D37). **Backend gap: neither route exists** [F]. | M1.9; [reputation](../spec/reputation.md); D34, D37 | **P1** | Forecast scores are already written at settlement (D73), so the data exists. A leaderboard is retention, not safety. **Owner may promote it to P0** if the retention hypothesis H9 must be observed from day one; the frontend plan builds the screen behind the capability. | none | A-M1.13 |
| RP-02 | Seasons, `season_finalise`, season selector, season badges. | D15; reputation | **P3** | A 6 to 8 week alpha does not need a season close; the roadmap places seasons with the wider beta. | RP-01 | M2.3 |
| RP-03 | Member profile (`getMemberProfile`): display name, role, counts, stake-free count. | reputation §7 | **P1** | Gap [F]. Minimal profile only; no analytics. | RP-01 | A-M1.13 |
| RP-04 | Advanced reputation analytics (relative Brier, time-weighted scores, tiers, per-category views). | M0.2; R-1 to R-8 | **P3** | Explicit deferral. | none | M2.3+ |
| RP-05 | Reputation vectors `v2` reproduced by the backend. | M1.9 | **P1** | Only needed once boards exist (RP-01). | RP-01 | A-M1.13 |

### 5.10 Frontend and product feedback

| ID | Requirement | Source | Class | Rationale | Dependency | Return |
|---|---|---|---|---|---|---|
| FE-01 | Production frontend `web/` (see [frontend plan](frontend-alpha-plan.md)): login and sign-up, invitations, communities, market feed, creation, predictions and stakes, challenges, resolution and disputes with votes, comments, tasks and notifications, balance and history, receipts, minimal staff console, RU/EN, mobile. | [M1.10](../spec/m1-roadmap.md); [frontend integration](../spec/frontend-integration.md) | **P0** | Participants need a UI; the API alone is not an alpha. | SA-05, AU-05 | A-M1.10 |
| FE-02 | Wallet screens: Add YAP, addresses, withdrawal and status, reserve report, public Reserve page, chain-delay banners. | [frontend §4.3, §4.6](../spec/frontend-integration.md) | **P2** | **Inapplicable** (no deposits, withdrawals, chain). Replaced by Balance and History (FE-01). | SA-10 | B-M1.10 |
| FE-03 | Accessibility: axe suites blocking in CI (light, dark, EN, RU, 360/390/430 px), keyboard pass on all screens. | [frontend §7](../spec/frontend-integration.md); T-A11Y | **P0** | Existing quality gate. | FE-01 | A-M1.10 |
| FE-04 | Manual screen-reader passes (NVDA, VoiceOver), real iOS and Android device check, Firefox in the E2E matrix. | frontend §7 | **P1** | A small known group; findings recorded as known issues (REQ-N5). | FE-01 | A-M1.13 |
| FE-05 | RU native copy review of all participant-facing text including rules (REQ-B7). | frontend §7 | **P0** | Disclosure quality; part of LEG-03. | FE-01 | A-M1.12 |
| FE-06 | **PF-05** probability input optional and collapsed; **PF-06** challenges prominent; **PF-07** visible resolver. | [Feedback #001](../product/product-feedback-2026-12-03.md), D106 | **P0** | Frontend-only, no backend change; D106 says no later than M1.10. | FE-01 | A-M1.10 |
| FE-07 | **PF-01** creator can exclude selected community members from a market; **PF-02** server-side rule covering stakes and zero-stake forecasts; PF-03 influence declarations unchanged; PF-04 hiding existence **not** done. Needs a short specification first (eligibility rule, API field, privacy of the exclusion list, effect on existing positions). | D106 | **P1 (needs owner decision)** | D106 schedules it "no later than M1.10", so deferring changes an accepted schedule. Recommended because it is a new eligibility rule with privacy questions, and nothing about admission depends on it. The UI field is built in advance behind the API capability. | spec | A-M1.13 (spec in A-M1.9-A) |
| FE-08 | Staff console, minimal: report queue and decision, review requests, member removal and suspension, community closure, audit-event list, wallet freeze/unfreeze (settlement freeze), grant budget view. Suspense deposits and withdrawal reviews dropped (chain). | [frontend §4.1](../spec/frontend-integration.md) | **P0** | Moderation must be operable. The identity-reveal and corrections tools stay CLI/API-only in the alpha (P1 UI). | FE-01 | A-M1.10 |
| FE-09 | Notification e-mails for tasks (D111). In-app notifications and tasks only until D38 lands. | D111 | **P1** | In-app is decided and implemented; e-mail adds reach. Login e-mail (AU-01) is separate and P0. | LEG-04 | A-M1.13 |
| FE-10 | Native apps, push, Telegram, SSE/real-time, generic theming or plugin layers, extra locales. | M1 non-goals | **P3** | Not needed; polling and refetch on focus (FE-5) are decided. | none | M2.x |

### 5.11 Items for the YAPCHAIN_BACKED beta (the deferred milestones)

| ID | Requirement | Source | Class | Rationale | Dependency | Return |
|---|---|---|---|---|---|---|
| BK-01 | **M1.4** first end-to-end slice on a real testnet (T-NET-01, 02, 03, 06; E2E-T). | [M1 roadmap §M1.4](../spec/m1-roadmap.md) | **P2** | **Inapplicable to STANDALONE**; blocked on a reachable testnet, the M2.8.4e pin and the M2.8.5 contract (or RM-2 acceptance). It is also the natural place to run the SA-10 rehearsal. | testnet, M2.8.5 | B-M1.4 |
| BK-02 | M1.9 chain parts: anchors, signed reserve reports, member balance statements, T-GW-14, T-BAK-03 at scale. | M1.9 | **P2** | See AUD-03, AUD-04. | BK-01 | B-M1.9 |
| BK-03 | M1.11 chain parts: own node, gateway container with keys, chain alerts, reconciliation drills, T-NET-04/05, measurements. | M1.11 | **P2** | See OPS-05, OPS-06, OPS-10. | BK-01 | B-M1.11 |
| BK-04 | M1.12 chain parts: wallet decision D49 (CLI vs minimal YapWallet), faucet path for members, testnet reset policy OPS-D11, published interface contract or renewed RM-2, L12 to L16 resolution. | M1.12 | **P2** | See OPS-12, LEG-08. | BK-01 | B-M1.12 |
| BK-05 | `getChainStatus` freshness, reachability and progress semantics. | M1.5 review assignment | **P2** | **Inapplicable** until a chain exists. | BK-01 | B-M1.11 |
| BK-06 | Pinned YapChain interface renewal, re-pin after M2.8.4e/M2.8.5, SDK gateway, payment-request deposits, YapScan links, faucet integration, auto-sweep, critical checkpoints, Model B. | [M1 roadmap §6](../spec/m1-roadmap.md) | **P2** to **P3** | Roadmap P2 list unchanged. | ecosystem | B- / M2.x |
| BK-07 | Second independent financial observation node; the single-VPS admission decision with conservative limits. | register (deployment context) | **P2** | **Inapplicable**; STANDALONE has no external observation to make. Stays prepared for the beta. | BK-01 | B-M1.12 |

### 5.12 Small leftovers from reports and carry-over lists

| ID | Requirement | Source | Class | Rationale | Dependency | Return |
|---|---|---|---|---|---|---|
| CO-01 | M1.5 carry-overs 1 to 7 (revoke unused invitations on leave/remove, removal reasons in audit, wallet freeze events in staff audit, passkey challenge consumption, grant exclusion review, `LoginLinkPreview.this_device`, error-code counts). | M1 roadmap M1.5 list | **P0** (confirm) | Assigned to M1.6 and reported integrated there [A]: not re-verified item by item. A short checklist in A-M1.9-A confirms each with its test. | none | A-M1.9-A |
| CO-02 | M1.6 accepted residuals: lock-timing channel F-1 (documented), small cohort and collusion limits, five screening misses. | M1.6 report §17.8 | **P0** (disclose only) | Accepted by the owner; they are disclosed (AU-06). | none | A-M1.12 |
| CO-03 | M1.7 minor deviations (D104) and the O3 behaviour (D103) shown in the participant rules. | D103, D104 | **P0** (copy) | The rules text exists in [frontend integration §4.9](../spec/frontend-integration.md). | none | A-M1.10 |
| CO-04 | GitHub Social Preview upload. | M1.6/M1.7 reports | **P3** | Nonessential polish. | none | any |
| CO-05 | Hypothesis hash pins, dependency provenance rule, `cbor2` runtime pin. | register | **P0** (existing) | No work; verify the lock in CI. | none | continuous |
| CO-06 | Register hygiene: D22 is approved (D115) but older notes still say it "blocks the alpha". Mark closed. | register | **P1** | Documentation; avoids a stale gate. | none | A-M1.12 |

## 6. Operations that exist in OpenAPI but have no route [F]

Compared on 2026-12-04 by method and path (static, so a multi-line decorator could be missed; **[A]** small risk).

| Group | Operations | Class (row) |
|---|---|---|
| Boards and profile | `getMemberProfile`, `listSeasons`, `getResultsBoard`, `getForecastingBoard` | P1/P3 (RP-01 to RP-03) |
| Data rights | `requestDataExport`, `listExports`, `getExport`, `downloadExport`, `requestAccountDeletion`, `getAccountDeletion`, `cancelAccountDeletion`, `updateAccountDeletion` | P1 (DR-02) |
| Chain and reserve (inapplicable) | `getMyBalanceStatement`, `listReserveReports`, `getLatestReserveReport`, `getPublicReserveStatus`, `listPublicReserveReports`, `getLatestPublicReserveReport`, `getPublishedAddresses` | P2 |
| Decided out | `createEvidenceUpload`, `addEvidence`, `getEvidenceContent` (D112), `claimDispute` (D107), `listCommunityReports`, `handleCommunityReport` (D113) | P3 |
| Convenience | `editComment`, `renamePasskey`, `getNotificationPreferences`, `updateNotificationPreferences`, `liftMemberRemoval`, `staffLiftRemoval`, `staffTransferOwnership` | P1 |

Not in OpenAPI at all: the D86 consent-draft revision API (AU-05, P0), the PF-01/PF-02 exclusion field (FE-07), any
STANDALONE mode indicator (SA-05).

## 7. Proposed milestone re-cut for the alpha path [R]

Numbering keeps the M1.x names with an **A-** prefix for the alpha cut and **B-** for the backed beta. Effort uses
focused agent-assisted working days, calibrated on M1.5 to M1.8 having landed within about two calendar days with
parallel streams (git history, 2026-12-02 and 2026-12-03). Owner review and external dependencies (legal, hosting,
e-mail provider) are **calendar items outside these estimates**. Ranges are guesses, not promises.

| Milestone | Scope | Rows | Depends on | Effort | Acceptance gate |
|---|---|---|---|---|---|
| **A-M1.8** | Accept and publish M1.8 as built. | AC-01, AC-02 | owner review, remote CI | 0.5 to 1 day (review and publication) | CI green incl. real localnet |
| **A-M1.9-S** STANDALONE core | Short spec first (accounting amendment, API by mode, disclosures, migration contract), then mode setting, issuance account and cap, conservation invariant, budgets, mode-neutral history, API refusals, grants on issuance, chain-free readiness, OpenAPI per mode, regression of backed mode. | SA-01 to SA-08, GR-01, GR-04, AC-03 | A-M1.8; **owner decision O-1** | 4 to 8 days | invariants (property tests), grants, no-chain-artefact scan, both modes' CI green |
| **A-M1.9-A** alpha essentials (backend) | D86 consent-draft API; e-mail delivery adapter (OPS-17); signed audit heads preserved off host; `deposit_code` column drop; retention jobs check; M1.5 carry-over checklist; export and deletion **runbook commands**; PF-01/02 spec; D85 dry-run verification. | AU-05, AUD-02, OPS-08, OPS-17, LEG-06, CO-01, DR-01 (tooling), GR-03 | A-M1.9-S | 5 to 9 days | tests for each, runbook rehearsed |
| **A-M1.9-M** migration spike | Real-localnet rehearsal: STANDALONE fixture to backed state, reconciliation `PASS`, identifiers and timestamps unchanged; written contract for B-MIG. | SA-09 | A-M1.9-S; existing localnet harness | 3 to 6 days | evidence file plus contract document |
| **A-M1.10** alpha frontend | `web/` per the [frontend plan](frontend-alpha-plan.md). | FE-01, FE-03, FE-05 (draft), FE-06, FE-08 | A-M1.9-S (API surface), AU-05 | 33 to 54 days (single developer, agent-assisted; bottom-up in the frontend plan §11); 22 to 36 with two parallel streams | E2E flows and axe green against the Compose stack |
| **A-M1.11** deployment and safety | Single-VPS deployment without chain, TLS and headers, backups, drills (including the manual drill on a separate machine), essential monitoring, light security review. | OPS-01 to OPS-04, OPS-09, OPS-13, OPS-14, AC-04 | A-M1.9-A; hosting and e-mail decisions | 5 to 9 days | alerts fired once, restore drill passed, scans clean |
| **A-M1.12** alpha readiness | Legal checklist, rules and notices (RU/EN), D42 and D116 closure, D38/D39, invitation list, runbooks, dry run with test accounts, go/no-go. | MOD-02, MOD-03, LEG-01 to LEG-09, DR-01, DR-03, OPS-07, FE-05, CO-02, CO-03 | A-M1.10, A-M1.11, owner and counsel | 4 to 7 days of work plus owner and counsel time | owner signs go/no-go |
| **A-M1.13** alpha run (6 to 8 weeks) | Run, and deliver P1 items in order: boards (RP-01), exclusions (FE-07), export/deletion API (DR-02), task e-mails, passkey UI, verification CLI, SR/device checks, smoke load. | P1 rows | A-M1.12 | 10 to 20 days spread over the run | alpha report |
| **B-M1.4 to B-M1.12** | The deferred chain work: testnet slice, anchors and reserve reports, node and gateway deployment, wallet screens, migration tool and its rehearsal, L12 to L16, D49, OPS-D11. | all P2 | alpha report go; testnet; M2.8.5 | not estimated (depends on the YapChain side) | beta go/no-go |

**Critical path [R].** A-M1.8, then A-M1.9-S, then A-M1.9-A and A-M1.9-M in parallel, then A-M1.10 (which can start on
existing endpoints as soon as the A-M1.9-S API surface is frozen), A-M1.11 in parallel with the later frontend work,
then A-M1.12 and A-M1.13. Calendar total from acceptance of the re-cut to first admission: about **8 to 14 working
weeks** (shorter with two frontend streams) if owner decisions arrive promptly; the single largest item is the frontend. **[A]** assumes one developer
with agent streams.

## 8. Decisions the owner must take

| # | Decision | Why now |
|---|---|---|
| O-1 | Accept the amendment "bounded internal issuance exists in STANDALONE" (SA-02, SA-03), including the cap value and budget split (GR-04, SA-07). | It changes an accepted invariant; the M1 roadmap makes this a stop condition. |
| O-2 | Accept the STANDALONE form of audit integrity (AUD-02) and its disclosure that the operator is still trusted. | Replaces the chain-anchored form of SEC-AL4. |
| O-3 | Accept manual export and deletion as the alpha form of D61 (DR-01) and choose the remainder policy (DR-03). | D61 called deletion a beta-readiness item. |
| O-4 | Confirm PF-01/PF-02 as P1 (FE-07), or keep them P0. | D106 said "no later than M1.10". |
| O-5 | Confirm boards as P1 (RP-01), or promote to P0. | Listed as required gameplay; safe to follow the data. |
| O-6 | D38, D39, D6 list (D87), D42 plus the six pre-admission decisions, D9 retention. | All are existing admission gates (F3, D116). |
| O-7 | Confirm that the production database starts fresh (GR-03). | Removes the D85 run. |

## 9. Risks of the re-cut [R]

- **STANDALONE accounting is new money logic.** Mitigated by P0 property tests on the conservation invariant (SA-03),
  by reusing the posting and freeze machinery, and by the migration spike (SA-09), which exercises the same ledger
  against a real chain.
- **Two modes double the test matrix.** Keep one shared engine and only mode-specific edges (SA-01, SA-05); keep SA-08
  in CI on every change.
- **"No fabricated chain artefacts" is easy to violate by reusing demo code.** The demo simulates addresses, tx ids
  and deposit codes; the frontend plan removes them. A CI scan for chain vocabulary outside the P2 wallet code
  protects both sides.
- **Honest disclosure is the real legal exposure** (LEG-03, LEG-07). An internal currency without transfers is simpler
  than a custodial token, but its classification under L2 is still open and needs the recorded review.
- **Operator trust is higher in STANDALONE** (no chain to anchor or reconcile against): disclosed (AU-06, AUD-02),
  bounded by the cap and by the small invited population.
