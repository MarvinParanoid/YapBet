# Closed Standalone alpha: re-review of scope and schedule (D123)

Status: **RESEARCH / PLANNING PROPOSAL (2026-12-04) for owner review.** Docs only; no code, schema, test or other
document is changed. Nothing here is decided: every classification and date is a recommendation until the owner accepts
it. Baseline: branch `research/alpha-rescope` from `e1b43e2` (`main`, M1.8 accepted and published, D120-D126 recorded).
This is not legal advice and does not claim legal compliance.

Labels: **[V]** verified in code, tests or git history at `e1b43e2` (cited); **[I]** taken from the overnight research
without re-verification; **[A]** assumption; **[R]** recommendation; **[O]** needs an owner decision; **[C]** counsel
input would be useful or may be required (not a dependency of engineering, see section 6).

Inputs read: D120-D126 (binding); `YapBet-overnight/docs/research/` `alpha-scope-matrix.md` (100 table rows, 57 of them
P0), `frontend-alpha-plan.md` (28 screens), `alpha-roadmap.md`, `standalone-architecture.md` (headings and change list),
the migration and benchmark summaries via `overnight-2026-12-04-report.md`; the M1.8 report; legal-readiness, F1-F4,
the D42 draft, privacy requirements; and the code under `backend/src/yapbet`.

## 1. Summary

1. **The 57 P0 rows were already a tight list.** Re-reviewed one by one, only one row is chain-only (d), one can wait
   for the alpha (e), and 13 are already satisfied by M1.2-M1.8. The remaining 42 are real work, but **28 of those
   are small increments (15) or owner/counsel items (13) rather than engineering**; what really remains is 14
   engineering rows plus the two rows D122 promoted to P0 (leaderboard, PF-01/02) (section 3).
2. **The February date came from three assumptions, not from the code:** a 28-screen light-and-dark frontend costed at
   three to four times the project's measured pace, an invented counsel duration (6-8 weeks) treated as a dependency,
   and the year-end calendar. Consolidating to **12 screens, dark only**, and separating engineering from admission
   moves engineering-ready to **late December to early January (realistic), with a lower bound around 12-21 and an
   upper bound around mid-January** (section 5). Before the end of December is **supported but not secure**.
3. **Admission-ready cannot honestly be dated.** It is engineering-ready plus 3-4 working days of real-host steps plus
   the owner-side items in section 6.3. No counsel duration is assumed anywhere; where counsel may help, an owner-reviewed
   alternative is proposed.
4. **Legal/privacy:** 17 real questions for a closed, noncommercial, internal-currency game (section 4), each with a
   proportionate closure; engineering can draft most of the text, the owner must decide or approve every one, and only
   a few genuinely benefit from counsel. Nothing is waived: three items get an explicit owner-reviewed deferral with a
   stated reason and trigger.

## 2. What the code already provides [V]

Checked against `e1b43e2` (routes vs `docs/spec/openapi/yapbet-api.yaml`: 170 operations, 31 without a route).

| Fact | Evidence |
|---|---|
| No e-mail provider: only `log` and `file` sinks; the `file` sink is refused in production | `notifications/sinks.py:1`; `config.py:186`, `:401-410` |
| No D86 draft-revision API. Draft versions and `draft_hash` consent binding exist; there is no operation to revise a draft | `markets/drafts.py`, `markets/lifecycle.py`; OpenAPI mentions `consent_draft` only |
| No daily audit-head job. The community signed-head job exists (`run_signed_heads`); `audit_event` has a hash chain verified hourly by `invariant_check` but nothing signs or preserves its head | `worker/main.py:210`; `audit/events.py`; `ledger/invariants.py:397` |
| No boards or seasons routes, but the data exists: `forecast_score` is written at settlement; the board operations are specified in OpenAPI; live boards exclude names-hidden items, so no season finalisation is needed | `ddl.sql:2342`; OpenAPI `getResultsBoard`, `getForecastingBoard`; `reputation.md` REP-H2 |
| No export or deletion operations (8 missing); no `verify-restore`; `ops/` holds only `yapchain.lock`; no Compose file | route diff; `ls ops`; `cli/admin.py` command list |
| Retention jobs exist for auth, invitations, rate counters, outbox, markets, grant identifiers | `worker/main.py:167-174` |
| Operator correction exists as a ledger function with audit and a second-operator option, but has no CLI | `ledger/corrections.py`; `cli/admin.py` |
| `operator_transfer` already moves between `operator_equity`, `grant_budget` and `operator_fees` with audit | `ledger/operator.py` |
| `deposit_code.code` is plaintext only until sealed; a seal guard trigger exists; `seal-deposit-codes` command exists | `ddl.sql:1104-1138`; `cli/admin.py:421` |

## 3. The 57 P0 rows reclassified

Classes: **(a)** genuine prerequisite still to be done; **(b)** already satisfied by M1.2-M1.8; **(c)** small increment
to existing functionality (hours are focused agent-assisted hours, ranges are guesses); **(d)** only for an external
blockchain-backed currency (to P2); **(e)** product enhancement that can arrive during the alpha (to P1). For (a) the
tag says who has to act: **E** engineering, **O** owner (and counsel where noted).

**Result: (a) 27 = 14 E + 13 O; (b) 13; (c) 15; (d) 1; (e) 1; total 57.** D122 additionally makes two P1 rows P0:
RP-01 (basic leaderboard) and FE-07 (PF-01/PF-02), both engineering (a): **effective P0 = 59.**

### 3.1 Satisfied: (b), 13 rows

| Row | Evidence |
|---|---|
| AC-01 M1.8 accepted | `4b229cf`; published `e1b43e2`; 1 977 backend tests, real localnet 50 passed (M1.8 report) |
| AC-02 vectors through the database path | `tests/ledger/test_ledger_vectors.py`; 68+24+17 M1.8 cases (report §3); `fbd27b1` |
| AC-03 freeze on invariant failure, scheduled `invariant_check` (the Standalone `SA-*` set belongs to SA-03) | `tests/freeze/`, `tests/ledger/test_c_invariants.py`; `worker/main.py:263` |
| GR-01 welcome grant limits | `tests/ledger/test_grants_d56.py`; M1.5 `8817883`, M1.6 `b0eff81` (budget source is SA-02) |
| GR-02 one grant per e-mail identifier | D75, M1.6 `b0eff81`; `tests/test_m16_grant_email_backfill.py` |
| AU-01 e-mail login, sessions, CSRF, rate limits, step-up, age confirmation | `tests/api/test_a_auth.py`, `test_e_auth.py`; `6c69e16` (D58). Transport is OPS-17 |
| AU-02 staff accounts, passkeys, step-up, isolation | `tests/api/test_c_staff.py`, `test_e_staff.py`, `test_b_isolation.py`; `8817883` |
| AU-04 names-hidden privacy on every channel | leak suites `74654ab` (M1.7), `ff22da5` (M1.8); `tests/privacy/` |
| AUD-01 community log, signed heads, proofs | `run_signed_heads`; M1.3-M1.8 receipts and `libs/canonical` vectors |
| MOD-01 reports, one staff queue, holds, removals, suspension, closure | M1.6 `b0eff81`, M1.8 `b6b4193`, `96c7588`; `tests/moderation/` |
| MOD-04 D42 case-scoped audited reveal | `942f06b`, `461d8ca` (no identity in idempotency records), `a668be4` |
| CO-01 M1.5 carry-overs 1-7 | `f4eacd7`; `tests/test_m16_carryovers.py` (checklist, not re-run item by item here) |
| CO-05 hash pins, provenance, `cbor2` pin | existing CI; no work |

### 3.2 Small increments: (c), 15 rows

| Row | Change | Hours |
|---|---|---|
| SA-04 no chain artefacts | scan test over every response, receipt, log and export in Standalone; follows from SA-01/05 | 6 |
| SA-05 API by mode | one `requires_capability` dependency on the ~12 chain-shaped operations (deposit, address, withdrawal, reserve, chain status) returning 404 `NOT_AVAILABLE_IN_MODE`; one read-only descriptor; mode-aware staff economy view | 12 |
| SA-06 mode-neutral history | golden test: no Standalone-only kind reaches member history | 4 |
| SA-07 budget split | **reduced by D120**: issuance goes into the grant budget only; corrections use the existing `operator_transfer` (grant budget to operator equity) and `create_correction`; one cap, one alert. Spec confirmation in B0 | 3 |
| SA-08 backed-mode non-regression | existing `localnet` CI job stays green; the differential test is part of SA-02 | 4 |
| AC-04 correction procedure | audited CLI wrapper over `create_correction`, runbook entry | 6 |
| GR-03 D85 dry run | fresh production database (D122): run `backfill-grant-email-exclusions --dry-run`, record zero rows | 0.5 |
| AUD-02 signed audit head | daily job beside `run_signed_heads`: sign the `audit_event` head, write it to the off-site object-locked location, e-mail a copy to the operator, `AuditHeadMissing` alert, independent verify script. Needs the off-site account (O) | 8 |
| LEG-06 retention | confirm IP and token periods against D9 with tests; 14-day proxy-log rotation in the deployment config; owner approves D9 (O) | 5 |
| LEG-09 escalation triggers | F2 triggers as runbook entries (text, engineering drafts) | 3 |
| OPS-09 drill machine | a throwaway second machine for the manual restore drill; permanent staging is P1 | 1 |
| OPS-14 light security review | dependency and image scans, header and CSP check, threat-model delta (T1-T12); ZAP baseline moves to P1 | 6 |
| FE-06 PF-05/06/07 | frontend only, inside the Market, Challenge and Community screens | 6 |
| CO-02 accepted M1.6 residuals | disclosure sentences inside the privacy notice (LEG-03) | 2 |
| CO-03 D103/D104 copy | rules text exists (`frontend-integration.md` §4.9); wire it into the Rules screen | 2 |

### 3.3 The true remaining engineering P0 list: (a)-E, 14 rows plus 2 promoted

Effort in engineering calendar days (ECD = days of one agent-assisted stream); the calibration is in section 5.

| Row | Work | ECD (O / R / P) |
|---|---|---|
| SA-01 | B0 spec and contract freeze CF1 (accounting amended by mode, capabilities, API by mode); B1 `deployment_mode_event` revision 0012, `init-mode` on a zero ledger, env assertion, readiness | 1.5 / 2.5 / 4 |
| SA-02 | B2 `ISSUANCE` contra account into the grant budget only, immutable cap, `posting_check` replaced with golden hash and differential test over all existing kinds | 1.2 / 2.2 / 4 |
| SA-03 | B3 `SA-*` conservation invariants, freeze and lift rules, BACKED differential matrix | 0.5 / 0.9 / 1.5 |
| SA-09 | migration demonstration on the **real Standalone mode** and a representative dataset on a real localnet (D124): reserve funding, accounting transition, provenance, reconciliation, marker kept; reuses the experimental PoC harness, never its code | 2 / 4 / 7 |
| AU-05 | D86 consent-draft revision API: ownership, history, consent bound to normalised content, invalidation, race-safe, new revision | 0.8 / 1.6 / 2.5 |
| DR-01 | operator export and erasure as audited admin commands (account-level steps of PRV-DL4, deletion journal re-applied after restore); no self-service | 0.6 / 1.2 / 2 |
| OPS-17 | SMTP transport (stdlib) behind the existing outbox, permanent failure into `dead`, tracking off; proven against a local SMTP sink, real provider smoke after D38 | 0.5 / 1 / 1.5 |
| OPS-01 | production Compose and image: api, worker, PostgreSQL, Caddy; no gateway, node or chain keys; secrets as files; TLS, headers | 0.8 / 1.7 / 3 |
| OPS-02 | pgBackRest with WAL archive, daily full, encrypted off-site repository plus local, key escrow, deletion journal export | 0.7 / 1.3 / 2.2 |
| OPS-03 | `verify-restore` (migrations at head, invariants incl. `SA-*`, log and audit chains) and the restore drill procedure | 0.6 / 1.2 / 2 |
| OPS-04 | essential alerts only: `InvariantCheckFailed`, `SettlementFrozen/Overdue`, `WorkerDown`, `ApiNotReady`, `BackupStale`, `DiskSpace`, `CertExpiry`, `EmailDeliveryFailures`, `AuditHeadMissing`, `GrantBudgetLow`, external heartbeat; `ClockStep`, `ErrorRate`, `RestoreDrillStale` to P1; a lighter stack than Prometheus plus Alertmanager is acceptable if it fits the 768 MiB budget | 0.6 / 1.2 / 2 |
| OPS-07 | operator handbook, rehearsed once, including the suspension drill (LEG-01 item 6) and an export-and-erase drill on a restored copy | 0.4 / 0.8 / 1.4 |
| FE-01, FE-08 | frontend (12 screens, section 7), with PF-05/06/07 and the staff console | 12 / 18 / 30 (three streams) |
| **RP-01 (promoted)** | basic leaderboard: `getResultsBoard` (net YAP, challenges count) and `getForecastingBoard` (Brier) for the current quarter, live boards only, names-hidden excluded, no seasons table, no finalisation; the board tab in Community | 0.8 / 1.5 / 2.5 |
| **FE-07 (promoted)** | PF-01/PF-02: short spec first (exclusion set fixed at creation, private to creator and staff, excluded members see the market (PF-04), server-side refusal for stakes **and** zero-stake forecasts with a stable code, no effect on existing positions); backend field and rule; picker in Create | 1 / 1.8 / 3 |

Owner-side (a)-O rows (13): GR-04, AU-06, MOD-02, MOD-03, LEG-01, LEG-02, LEG-03, LEG-04, LEG-05, LEG-07, DR-03,
OPS-13, FE-05; see sections 4 and 6.

### 3.4 Chain-only and deferred: (d) 1 row, (e) 1 row, plus carved-out parts

| Row | Class | Reason |
|---|---|---|
| OPS-08 drop `deposit_code.code` | (d) to P2 | Standalone never creates a deposit code (SA-05 refuses the operations), so the table stays empty on the fresh database and the plaintext column cannot hold a secret. The drop comes with the YapChain-backed beta. Admission check: row count zero, asserted by the SA-04 scan (1 h) |
| FE-03 axe matrix | (e) to P1 | dark only removes the light runs; at admission axe is blocking on the Auth, Home, Community, Market, Balance screens at 390 px EN and RU, and a keyboard pass covers every screen; the full 3-width matrix extends during the alpha |

Carved out of otherwise kept rows (explicit, not silent): OPS-04 `ClockStep`, `ErrorRate`, `RestoreDrillStale`;
OPS-14 ZAP baseline; OPS-09 permanent staging; FE-05 native-RU review of non-legal UI copy (rules, privacy notice
and onboarding stay P0); AU-03 passkey UI for members (staff passkeys stay).

**Honest reading.** Reclassifying rows saves little by itself because the P0 list had already been cut once (chain items
to P2 in the matrix). The real saving is in three places: the frontend consolidation (section 7), the removal of
duplicated and already-delivered work from the estimates, and decoupling the owner-side chain from engineering.

## 4. Legal and privacy: the real questions for this alpha

Scope: closed, noncommercial, about 10-20 personally known adults, internal currency only (no purchase, deposit,
withdrawal, transfer out, fiat, prize or redemption), one operator, hosted in the EU if D39 holds, invitation only,
RU and EN. The repository does **not record the operator's or the participants' jurisdiction**; Q1 is therefore the
first decision. Chain-related questions L12-L16 are inapplicable to Standalone and stay open for the beta; they are
moved, not resolved.

Legend: **Eng** = engineering can draft; **Own** = owner must decide or approve; **Csl** = counsel input useful,
with the owner-reviewed alternative that is acceptable if no counsel is engaged. No duration is assumed.

| # | Question | Proposed closure (what exactly is written or decided) | Who |
|---|---|---|---|
| Q1 | Which regimes apply: operator establishment, participant residence, hosting region (GDPR, 152-FZ or other; L3) | A one-page **fact sheet**: who operates (person or entity), where, where participants live, where data sits. Applicability follows from the facts | Own decides facts; Csl for the applicability reading, or the owner records a stated position |
| Q2 | Processing purposes and legal basis, privacy notice (L4, L5) | Engineering derives the notice from the existing 44-row inventory (`privacy-requirements.md` §5): controller and contact, purposes, basis per purpose (account and service: contract or consent; security logs: legitimate interest), recipients, processors, transfers, retention, rights, complaint route, no automated decisions, **operator can see names-hidden identities** (D42), no tracking | Eng drafts; Own approves; Csl optional for the basis wording |
| Q3 | Processors and transfers: e-mail provider (D38), hosting (D39), off-site backup storage, alert/heartbeat service, DNS and certificate authority (L6) | A **processor register** (service, data it sees, region, terms) and selection criteria: EU region, data-processing terms, tracking off, no log of message bodies longer than needed. The heartbeat service receives no personal data | Own picks providers; Eng prepares register and criteria; Csl optional for terms |
| Q4 | Data-subject rights: access, rectification, erasure, restriction, portability, objection; time limit (L8, D61) | The privacy notice states the route (write to the operator) and the response time the owner commits to; DR-01 commands implement access/export and erasure; logs and receipts hold pseudonymous ids, erasure is the tombstone model (PRV-DL); DR-03 decides the balance on deletion | Eng drafts and builds; Own decides the committed time and DR-03 |
| Q5 | Retention schedule, including the D9 defaults, ledger and logs, backups (35 days) vs deletion journal (60), D42 case files (L8) | Approve D9 as the Standalone schedule with these specifics: raw IP at most 14 days in proxy logs; ledger and community records kept for the life of the community and deleted at alpha end plus an owner-chosen period (ledger has no external reporting duty to justify a long period, to be confirmed in Q1); audit 12 months (auth) and 24 months (staff, reveal) as D9 row 19 | Own approves; Eng aligns jobs; Csl optional on any statutory minimum |
| Q6 | Adults only (L1) | Rules and sign-up state "18 or the local age of majority, if higher"; existing adult confirmation (M1.5) stays; the inviter personally knows each participant; F2 under-age trigger. **Deferral:** no identity or age verification beyond confirmation, reason: no identity documents are collected (F4) and invitees are personally known; trigger: any doubt, public registration or growth beyond F1 | Own approves deferral |
| Q7 | Gambling, lottery or promotional-game characterisation of a play-money prediction game (L2, L12 inducement) | A written **guardrail list** that makes the facts true and is checked at every release: YAP cannot be bought, sold, withdrawn, transferred out or redeemed; grants are free; no prizes, rewards or sponsor value attached to boards; no paid advantages. A recorded position: with no stake of value and no prize, the usual elements of gambling are absent, **to be confirmed for the jurisdiction in Q1**; anything touching these guardrails is an F2 escalation | Eng drafts guardrails; Own approves; **Csl is the one item where an actual opinion is most valuable**; the alternative is an owner-reviewed position with the escalation trigger |
| Q8 | Terms and participation rules; consumer-law position of a free service (L5, L16 adapted, D26') | One versioned rules page (RU/EN): internal currency, no value, no promise of conversion (D124), operator may reset, pause or end with at least 30 days' notice, no warranty, conduct and prohibited topics (D6), content licence, how disputes are decided (the operator never picks a challenge winner, D115), complaint contact, change procedure, governing law | Eng drafts from the spec; Own approves; Csl optional for liability and governing law |
| Q9 | Moderation and platform duties: notice and action, illegal content, statements of reasons (L10) | Runbook: report intake (exists), takedown, author-facing reason (exists, D79/D84), complaint contact, preservation and authority reporting for illegal content. Whether any platform-intermediary regime applies to a tiny closed free service is an applicability question for Q1; the record states the owner's reading | Eng drafts runbook; Own approves; Csl optional for applicability |
| Q10 | D42 identity-disclosure: six open pre-admission items | See section 4.1 | Own decides each; Eng drafts |
| Q11 | Direct database access by the operator (D116 residual risk) | A short access policy: one operator, MFA, manual log entry per exceptional access (same fields as D42 clause 8), no copies; disclosed in the notice | Own approves; Eng drafts |
| Q12 | E-mail and cookie rules (L11) | Transactional e-mail only, no tracking pixels, no marketing; only strictly necessary session cookies (`__Host-`); fonts and assets self-hosted, strict CSP, so no consent banner is designed; the wire test asserts no third-party request. Applicability reading belongs to Q1 | Eng verifies and drafts; Own approves |
| Q13 | Workplace and third-party data (L7); content about non-participants | Rules: no employer-run communities (F2 trigger); markets about a member need that member's consent (D86); no markets about non-members (D6); report route for personal data of others | Eng drafts; Own approves |
| Q14 | Security measures statement and records of processing; need for a formal impact assessment | Engineering produces a one-page measures summary (TLS, encryption of backups, access control, audit chain) and a records-of-processing table from the inventory. **Deferral of a formal impact assessment:** reason: about 20 known participants, no special-category data collected, hidden-market inference residuals disclosed; trigger: growth beyond F1, new data fields, or a counsel view that one is needed | Eng drafts; Own approves deferral |
| Q15 | Data incidents: detection, assessment, notification (D116 item 4) | See section 4.1 | Own; Csl optional on thresholds |
| Q16 | Invitation list F4 and the participant list | A minimal access-controlled record (name or handle, how known, date) with legal basis, retention (alpha end plus the Q5 period) and a notice line; no documents | Own decides; Eng drafts |
| Q17 | Controller identity and liability: a natural person operating personally versus an entity | A recorded owner decision and the contact line in the notice; any change of controller or commercialisation is an F2 trigger | Own; Csl if an entity is considered |

### 4.1 D42 and the six pre-admission decisions (preserved, not waived)

D42 stays **ACCEPTED PROVISIONALLY** until all six are decided. Proposed closure, with the decision the owner takes:

| # | Open item | Proposed text or arrangement | Owner decides | Counsel |
|---|---|---|---|---|
| 1 | Authority and jurisdiction verification | G1 handling: request in writing from an identifiable authority; verify through an independently obtained official contact (never the contact in the request); check that it binds the operator's jurisdiction (Q1); any foreign, oral, overbroad or unverifiable request is held and escalated, as D116 already says | accept the procedure | useful for a specific G1 request; the standing procedure does not need it |
| 2 | Final retention schedule for case files and audit entries | Options: 12 months after case closure, or the D9 staff-action default of 24 months; engineering records purpose (accountability, complaints) and that references, not identity copies, are stored | choose 12 or 24 months (the 24-month minimum is not approved by D116) | optional, only for limitation periods |
| 3 | External-disclosure review arrangement | Operator decides alone; **name one optional second reviewer** (a trusted person, no organisation) or record "none used" in each case; uncertain basis means suspend and escalate | name the reviewer or accept "none" | no |
| 4 | Data-incident procedure | One runbook page: detect, contain, assess, record, restore, notify members in-app and (if applicable per Q1) the authority within the applicable deadline, post-incident note | approve | useful to confirm notification thresholds |
| 5 | Exceptional notification restrictions | A closed list of two grounds only (legal prohibition on notice; imminent risk to a person), each logged with reason and review date, ended when the ground lapses | approve the list | useful for the legal-prohibition ground |
| 6 | Final legal and privacy review | The package is Q1-Q9, Q11, Q14-Q16 and D42. **Form of review is the decision:** (i) counsel reviews the package, or (ii) the owner reviews it against a checklist and records residual risks and the sign-off in the register. Engineering does not decide which | choose the form; the gate is closed by recording either | optional by choice (i) |

## 5. Schedule

### 5.1 Calibration [V from git timestamps]

M1.1-M1.8 took about 53 hours from the first commit (`bada1a7`, 12-01 18:53) to M1.8 complete (12-04). M1.5 to M1.8 each
took about 0.4-0.5 calendar days from plan to gate with three parallel streams and owner review within hours. The UI
prototype and the 11 700-line demo were built in roughly one calendar day each (`ec52ac6` 12-01 22:01; demo
`a2ebe18` 12-02 12:16). Not yet measured: a frontend integrated with a real API and end-to-end tests; a ledger
change that replaces `posting_check`; a 24-hour soak.

Basis for the three cases: Optimistic = 40 percent of Realistic (the M1.5-M1.8 pace, every gate answered within a day);
Realistic = the ECD figures in section 3.3 and 7; Pessimistic = 1.75 times Realistic (a failed differential test, slow
reviews, one lost stream). Streams run in parallel as in D125: **A** M1.9 essentials, **B** Standalone core then
migration demonstration, **C** frontend, **D** deployment, benchmark and soak. Weekends are worked (as 12-01 to 12-04
show); owner-gate latency is the variable.

### 5.2 Dependencies

- **CF1 mode and capabilities contract freeze** (B0, owner review) gates stream B and the frontend foundation. D125
  authorises the streams only after this freeze.
- B2 (`posting_check` with the differential test) is the only item that can stretch the plan; it gates B9, the
  Standalone benchmark repeat and the soak.
- A items other than the audit head and e-mail credentials are independent of B; revision numbers are pre-allocated
  (0012-0013 B, 0014 A) so streams do not collide.
- Frontend screens that need new operations (Create for D86 and PF-01, Community board tab, Staff economy view) can
  be built against the OpenAPI additions frozen at CF1.
- **Engineering-ready is defined to need no external account:** the soak and the restore drill run on a local
  container host limited to 1 vCPU / 768 MiB (D126) with co-hosting load and a local SMTP sink; the same steps are
  repeated on the real host in section 6.3, which needs provider accounts and so is owner-gated by D125.

### 5.3 Engineering-ready

Definition: all P0 engineering rows merged on `main`, both modes green in CI, migration demonstration on a real
localnet accepted, benchmark repeated on the real Standalone mode, 24-hour soak passed with restart recovery,
settlement and invariant check, frontend end-to-end flows and wire assertions green, operator handbook rehearsed
locally. Evidence preserved outside temporary storage (D126). Nothing deployed, no admission.

| Event | Optimistic | Realistic | Pessimistic |
|---|---|---|---|
| Owner accepts this re-scope; B0 spec and CF1 freeze | 12-06 | 12-07 | 12-11 |
| B core (B1-B3, B5) merged | 12-10 | 12-12 | 12-19 |
| A merged (e-mail, D86, audit head, export/erase, leaderboard, PF-01/02) | 12-11 | 12-15 | 12-21 |
| Migration demonstration on real mode accepted | 12-14 | 12-19 | 12-27 |
| Frontend built (3 streams after foundation) | 12-16 | 12-22 | 01-04 |
| D: Compose, backups, monitoring, local restore drill, benchmark repeat | 12-16 | 12-21 | 12-30 |
| Full-stack end-to-end, fixes, owner screen review | 12-18 | 12-24 | 01-08 |
| Release candidate and 24-hour soak | 12-20 | 12-27 | 01-12 |
| **Engineering-ready** (gates passed, owner acceptance one to three days later) | **12-21** | **12-28 to 01-02** | **01-14 to 01-20** |

**Is "before the end of December" supported?** Partly. It holds in the optimistic case and the lower half of the
realistic case; it fails if the `posting_check` differential test needs rework, if CF1 is not frozen by about 12-08,
or if owner review gates stretch over 12-25 to 01-01 (the holiday period affects owner review latency, not agent
work). The overnight roadmap's 01-24 was driven by 28 screens, a light theme and a deliberately 3-4x slower factor;
12 screens, dark only, and no duplicated work remove most of that, but the frontend against a real API is the
unmeasured piece, so the realistic window straddles the year end. The earliest the owner can responsibly plan on is the
window in the table, not a promise of 12-31.

### 5.4 Admission-ready (not dated)

Admission-ready = engineering-ready, plus the real-host steps below (about 3-4 working days after the owner has
opened the accounts), plus every owner-side item in section 6.3 closed. **No counsel duration is assumed and no
calendar assumption about counsel is an engineering dependency.** Earliest possible: if the owner-side items are all
closed by date X and the accounts exist by X - 4 days, then admission = max(engineering-ready + 4 working days, X + 1 day
for the go/no-go). Example: items closed by 12-31 and realistic engineering-ready gives about 01-04 to 01-07.

## 6. Admission prerequisites

### 6.1 Engineering items still needed after engineering-ready (need owner-opened accounts)

1. Provision the host with `init-mode STANDALONE`; fresh production database; set the cap and budgets (GR-04).
2. Real login through the chosen e-mail processor from the production domain, with a bounce test.
3. Off-site backup running; **manual full restore on a separate machine from the escrowed key and off-site credentials**
   with the RTO recorded (OPS-03); first off-site audit head verified independently.
4. Every essential alert fired once; external heartbeat arrives.
5. Soak confirmation on the real host (one repeat of the shorter co-hosting profile).
6. Dry run with test accounts by the owner; accounts deleted afterwards; export-and-erase drill on a restored copy.
7. D85 dry run (zero rows) and the SA-04 scan evidence (no deposit-code rows).

### 6.2 Existing gates preserved (unchanged)

D42 complete policy and its six items (section 4.1); D38 e-mail processor with data-processing terms and tracking off;
D39 hosting provider and region; D6 prohibited-topic lists and D87 dictionary review (D105: no further screening
research, only the owner's yes); LEG-01 checklist with the tested suspension (suspension drill); F1-F4 (below 30
participants and three communities); D9 retention approved.

### 6.3 Owner-side items, undated

| # | Item | Needs counsel? |
|---|---|---|
| O1 | Q1 jurisdiction fact sheet and Q17 controller decision | reading of applicability: useful |
| O2 | D38 e-mail processor chosen, terms accepted, account opened | optional on terms |
| O3 | D39 hosting provider and region chosen, account opened; off-site storage and alert channel (OPS-D3, D4) | optional |
| O4 | GR-04 values: issuance cap, welcome grant, per-inviter and daily limits for 10-20 people (a cap of a few thousand YAP, set before the first grant) | no |
| O5 | DR-03 balance on deletion and at alpha end; Q5 retention schedule and D9 | optional |
| O6 | LEG-03: rules, privacy notice, STANDALONE disclosures, AU-06 residuals approved in RU and EN with a native read (FE-05) | optional on liability and basis wording |
| O7 | Q7 gambling guardrails and recorded position | **most useful**; otherwise an owner-reviewed position |
| O8 | D42 items 1-6 (section 4.1) | useful for items 1, 4, 5 |
| O9 | MOD-02 D6/D87 lists accepted as best-effort | no |
| O10 | LEG-07 proportionate review: choose the form (counsel or owner checklist), record the outcome | by choice |
| O11 | Deferrals to approve: no age verification beyond confirmation (Q6); no formal impact assessment (Q14); AU-03 member passkey UI and the P1 carve-outs | no |
| O12 | F4 invitation list and F2 escalation triggers accepted as runbook entries | no |
| O13 | Go/no-go signature | no |

Decisions already taken and not repeated: D120-D126, fresh production database, dark only.

## 7. Frontend: 28 screens consolidated to 12

Base stays `demo/` (about 5 400 reusable lines, `demo/src/screens` 2 879 lines) re-tokened to the Ecosystem graphite
and acid-lime identity, dark only (saves the derived light theme, the light axe runs and 1-2 days of the plan's 3-5
days of re-theming). Principles of `frontend-alpha-plan.md` §1 and §7 are kept (no chain vocabulary, mode never leaks
into history rows, honesty in onboarding, rules and the technical view). Merging is by **tabs, dialogs and route
variants of one component**, which cuts routing, chrome and tests rather than functionality. Effort is single-stream
ECD; three streams after the foundation give the schedule above.

| # | Screen (merges) | API operations | ECD |
|---|---|---|---|
| 1 | **Auth** (S01-S04 and staff entry T01): e-mail request, code, link confirmation, sign-up with age and rules version | `getSession`; `requestEmailLogin`, `verifyLoginCode`, `previewLoginLink`, `consumeLoginLink`, `completeSignup`; staff: `beginPasskeyAuthentication`, `finishPasskeyAuthentication`, `requestStepUpCode`, `verifyStepUpCode` | 1.5 |
| 2 | **Invitation** (S06), with the one-time welcome card | `getInvitationPreview`; `acceptInvitation`, `claimWelcomeGrant` | 0.5 |
| 3 | **Home** (S05, S13, S14 as tabs: Waiting for you, My activity, Notifications) | `listMyCommunities`, `listMyTasks`, `getYapBalance`, `listMyPredictions`, `listMyChallenges`, `listNotifications`; `markNotificationsRead`, `createCommunity` (dialog) | 1.5 |
| 4 | **Community** (S07 as a dialog, S08, S18, S19 as tabs: Markets, Challenges, Activity, Members, Board, Settings) | `getCommunity`, `listMarkets`, `listChallenges`, `listCommunityActivity`, `listMembers`, `listInvitations`, `getChallengePreferences`, `getResultsBoard`, `getForecastingBoard`; `updateCommunity`, `createInvitation`, `revokeInvitation`, `changeMemberRole`, `removeMember`, `transferOwnership`, `closeCommunity`, `leaveCommunity`, `updateChallengePreferences` | 3 |
| 5 | **Create** (S09, S11: a market/challenge switch) with D86 revision and the PF-01 exclusion picker | `getCommunity`, `listMembers`, `getChallengePreferences`; `createMarket`, `createChallenge`, the D86 revise-draft operation (new), exclusion field (new) | 1.5 |
| 6 | **Market** (S10) with PF-05/06/07 | `getMarket`, `quotePrediction`, `listComments`, `getMyInfluenceDeclaration`, `getDispute`, `getMarketSettlement`, `listLogEntries`, `listMarketPredictions`; `placePrediction`, `reviseForecast`, `setMyInfluenceDeclaration`, `postComment`, `deleteComment`, `hideComment`, `addClarification`, `reportContent`, `cancelMarket`, `withdrawMarket`, `consentToMarket`, `declineMarketConsent`, `proposeResolution`, `openDispute`, `decideDispute`, `castDisputeVote` | 4 |
| 7 | **Challenge** (S12) | `getChallenge`, `quoteChallengeAcceptance`, `getChallengeSettlement`; `acceptChallenge`, `declineChallenge`, `withdrawChallenge`, `consentToCancelChallenge`, `proposeChallengeOutcome`, `confirmChallengeOutcome`, `disputeChallengeOutcome`, `nominateChallengeDecider`, `decideChallenge`, `declineChallengeArbitration`, `reportContent` | 2 |
| 8 | **Balance and receipts** (S15, S16, S17 as a drawer; no in-browser verification, per D122) | `getYapBalance`, `listYapHistory`, `listMyAccountReceipts`, `listMyReceipts`, `getReceipt`, `getLatestSignedHead`, `listSignedHeads`, `listMyInclusionProofs`, `getVerificationKeys`; `claimWelcomeGrant` | 1.5 |
| 9 | **Account** (S21, S22; passkey enrolment shown to staff only; export and erasure are a message to the operator) | `getMe`, `listSessions`, `listMyReviewRequests`, `listPasskeys`; `updateMe`, `requestEmailChange`, `confirmEmailChange`, `cancelEmailChange`, `revokeSession`, `logoutEverywhere`, `logout`, `requestStepUpCode`, `verifyStepUpCode`, `beginPasskeyRegistration`, `finishPasskeyRegistration`, `deletePasskey` | 1 |
| 10 | **Rules, privacy and About YAP** (S23, one static page with sections; versioned, RU/EN) | none | 0.5 |
| 11 | **System states** (S24: not found, maintenance, session expired, suspended, settlement paused) | `getSession` | 0.5 |
| 12 | **Staff console** (T02-T04 as tabs: Queue, People and content, Operations) | `staffListReports`, `staffGetReport`, `staffListReviewRequests`, `staffGetUser`, `getCommunityClosure`, `staffListAuditEvents`, `staffGetGrantBudget`, `staffGetReconciliation` (conservation view); `staffDecideReport`, `staffDecideReviewRequest`, `staffSuspendUser`, `staffReinstateUser`, `staffRemoveMarket`, `staffRemoveChallenge`, `staffRemoveComment`, `staffRemoveEvidence`, `staffRemoveMember`, `staffRevokeInvitation`, `staffCloseCommunity`, `staffFreezeWallet`, `staffUnfreezeWallet` | 2.5 |
| | Foundation (generated client from OpenAPI, TanStack Query, `bigint` money module, dark theme, RU/EN, CI, chain-vocabulary lint) | | 3 |
| | Quality (axe on the key screens, Playwright flows, wire-level leak and no-chain assertions, owner screen review) | | 3 |
| | **Total** | | **26 single-stream; about 12 calendar days with three streams** |

Not built (P1): member profile S20, passkey sign-in for members, notification preferences, export and deletion forms,
verification UI beyond the receipt drawer, `staffRevealIdentity` UI (API/CLI only). Required gameplay is all
covered: registration and login (1, 2), invitations and communities (2, 3, 4), market feed (3, 4), creation (5),
predictions and stakes (6), challenges (7), resolution, disputes, votes, H13 (6, 7), comments (6), tasks and
notifications (3), balance and history (8), basic leaderboard (4), essential moderation (6, 7, 12), mobile (all).

## 8. Risks and what this document does not change

| Risk | Effect | Mitigation |
|---|---|---|
| `posting_check` differential test fails | B and the migration demonstration slip 1-2 weeks | B2 starts right after B1; frontend and A proceed against CF1 |
| Frontend against a real API is unmeasured | engineering-ready moves 1:1 | three streams, dark only, demo components reused, early vertical slice (Auth, Home, Market) in the first week |
| Owner review latency over the year end | gates slip | one blanket acceptance per stream (D125), batched reviews |
| Soak on a local proxy host differs from the real VPS | a finding after provisioning | repeat the co-hosting profile on the real host (6.1 item 5) |
| Q7 left without an opinion | admission risk, not engineering | recorded owner position plus escalation trigger |

Unchanged: all accepted decisions D1-D126; the existing admission gates; the YAPCHAIN_BACKED path and its CI; the
experimental migration and benchmark branches stay unmerged (D124, D126). Not added: generic plugin framework, image
evidence, self-service export or deletion, productised migration, a new canonical record (the optional signed economy
statement is deferred to P1 unless the owner wants it earlier).
