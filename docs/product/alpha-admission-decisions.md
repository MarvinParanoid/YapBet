# YapBet alpha: participant-admission decision sheet

Status: **DRAFT for owner review (2026-12-04). The "proposed" values below are OWNER'S PROPOSALS for review, not final admission approval.** Not legal advice; nothing here claims legal compliance.
It lists what must be decided or explicitly deferred before the first participant is admitted to the closed Standalone alpha (about 10-20 known adults, internal YAP with no deposits,
withdrawals, conversion, redemption, prizes or monetary value). **No existing gate is waived and no legal timeline is assumed.** Publishing code and deploying are separate approvals
([deploy checklist](alpha-deploy-today.md)). Sources: [legal readiness](legal-readiness.md), [F1-F4 decision](legal-f1-f4-decision.md), [D42 draft](d42-identity-disclosure-policy.md),
the register (D6, D9, D38, D39, D42, D87, D116, D123), and the re-scope questions Q1-Q17 / O1-O13 (`research/alpha-rescope`, a proposal, not decided).

The scattered **[OWNER]** markers in the drafts are consolidated here into **13 mandatory decisions (M1-M13), 7 editorial choices (E1-E7) and 7 optional improvements (O1-O7)**.
The drafts now point to these ids (`[M3]`, `[E2]`, ...). A marker still in a draft means the decision has not been taken.

## Proposed defaults (owner's proposals, applied to the drafts for review)

| Topic | Proposal |
|---|---|
| Age | Participants confirm they are **at least 18** (`YAPBET_MIN_AGE=18`). The in-app sign-up checkbox and rules say so explicitly. |
| Backups | **35 days** local; off-site immutable copies proposed at 35 days as well; separate clocks listed in one table in [RUNBOOK 3](../../deploy/RUNBOOK.md#3-backup-retention-off-site). |
| End of alpha / reset | Announced, at least **30 days** notice (shorter only for security or legal reasons), export opportunity, balances and history may be zeroed, internal YAP has no value and is not converted. **Never applies to future YapChain-backed balances.** |
| Account deletion | Waits until open positions, challenges and disputes settle or are voided under the rules; a remaining internal YAP balance is forfeited to an internal account (`operator_equity:unclaimed`) and has no value. **Does not apply to YapChain-backed balances.** |

## Mandatory decisions (each blocks admission until decided or explicitly deferred)

| Id | Decision | Resolves markers in | Proposal / note | Old items |
|---|---|---|---|---|
| M1 | **Operator, controller, contact, jurisdiction.** One fact sheet: who operates, where, where participants live and data sits; the applicable-law position; supervisory authority; DPO "none"; transfers per provider | rules s1, s12; privacy s1 (controller, hosting, DPO, jurisdiction), s3 transfers, s6 contact and authority, s9 contact; both RU | Owner facts; counsel useful on the applicability reading | 1 |
| M2 | **Processors named with terms:** e-mail relay (D38), hosting (D39), off-site storage, alert channel | privacy s3 table (4 rows); deploy A3, A4, A6; both RU | EU region preferred; fill the table when each external service is configured (see M12) | 4, 5, 6 |
| M3 | **Retention schedule final:** approve D9 defaults; age confirmation record; ledger and community records at the end; D42 case files (12 or 24 months); backup periods per the reconciled table; fix proxy log retention to 14 days (`Caddyfile` `roll_keep_for` is 720h today) | privacy s4 (5 markers); both RU | 35 / 35 days for backups; case files 12 months after closure (proposal) | 2b, 3 |
| M4 | **Age: 18+ confirmation** | rules s2; sign-up copy | Applied in the app and rules (proposal). Keep or drop the "or the local age of majority if higher" clause (see E7) | 10 |
| M5 | **End-of-alpha and reset policy** | rules s10; privacy s4 (ledger at end) | As in the defaults table; in-app section "Ending the alpha" | 12 |
| M6 | **Account deletion with obligations and balances** | rules s9; privacy s6 | As in the defaults table. **Engineering gap:** today `yapbet-admin erase-member` **refuses** any account that holds YAP (available, locked or in a withdrawal) and never forfeits it (DR-03); the ledger has the primitive `sweep_forfeit` (`UNCLAIMED_SWEEP`, member to `operator_equity:unclaimed`) but only for an acknowledged FORFEIT in a deletion request grace period, and no command exposes it. Until that is wired, the operator process is: wait for settlement, then handle the remainder under the owner's written decision, or refuse deletion | 12 |
| M7 | **D42 closure (six items):** authority and jurisdiction verification, case-file retention, external-disclosure review, data-incident procedure, notification restrictions, final privacy review | privacy s5 marker | Items 2a-2f below; D42 stays provisional until all six | 2a-2f |
| M8 | **Gambling-characterization position (no-value game) and F1-F4 handling** | (decisions only) | Written guardrails checked at each release; runbook entries for F1/F2; minimal F4 invitation list. Counsel opinion most valuable here | 8, 9 |
| M9 | **Prohibited-topic list (D6/D87) final review**, screening accepted as best-effort | rules s7; both RU | A yes only | 7 |
| M10 | **Direct database access policy and suspension drill** | privacy s5 (residual risk) | One operator, MFA, manual log per exceptional access; rehearse stop api/worker, freeze, notice | 13, 14 |
| M11 | **Approve rules and privacy texts** (EN), native RU read of both RU drafts, set `YAPBET_TERMS_VERSION` | all draft headers; deploy A11 | Owner approves after all markers are resolved | 11 |
| M12 | **Private deployment becomes admissible:** external SMTP, off-site storage with Object Lock and its verification, alert channel, issuance (first tranche from the 10,000 YAP cap), grant policy published and grants unpaused, owner-only basic auth removed | deploy A3-A6, A8, A10 | See the status table in [alpha-deploy-today.md](alpha-deploy-today.md) and the deferred-services section below | 4, 5, 6 |
| M13 | **Proportionate review recorded and go/no-go** | (decisions only) | Package = M1-M12; owner signs after the deployment smoke test; invitations after | 16, 17 |

D42 sub-items under M7: 2a authority verified through an independently obtained official contact, anything oral, foreign or unverifiable held; 2b case files 12 months after closure (or 24, owner chooses); 2c operator decides alone, optional named second reviewer or "none used"; 2d one-page incident runbook; 2e two exceptional grounds for withholding notice, logged and reviewed; 2f counsel review or owner checklist sign-off, recorded.

## Editorial choices (wording and naming; do not block on legal content)

| Id | Choice | Resolves markers in |
|---|---|---|
| E1 | Operator name or handle as shown to participants | rules s1, s12 |
| E2 | Committed response time for data requests (rules proposal: 30 days) | privacy s6 |
| E3 | Notice period before a rules or notice change takes effect | rules s11; privacy s9 |
| E4 | Wording of the legal-basis column ("legitimate interest" placeholders) | privacy s2 (about 10 cells) |
| E5 | Deployment names: host name and `API_PORT` (A2), operator e-mail and display name (A9), operator id (A11), recorded memory margin (A1), escrow copies (A5) | deploy A1, A2, A5, A9, A11 |
| E6 | Confirm the "no analytics or third-party resources" statement by checking a build before admission | privacy s8 |
| E7 | Whether the "or the local age of majority if higher" clause stays beside the 18+ confirmation | rules s2 |

## Optional improvements

| Id | Improvement | Note |
|---|---|---|
| O1 | Formal impact assessment | Deferral allowed with written reason (about 20 known adults, no special-category data) and trigger (growth beyond F1, new fields, counsel's view) |
| O2 | A trusted second reviewer for D42 disclosures | "None used" is acceptable |
| O3 | Counsel review of the whole package | Optional by choice; most valuable on M8 |
| O4 | ID or age verification beyond confirmation | Deferral: members are personally known; trigger: doubt, public sign-up, growth |
| O5 | Self-service export and deletion in the app | Not in the alpha |
| O6 | E-mail from the owner's own domain with SPF/DKIM instead of a consumer account | Preferable beyond a small closed alpha |
| O7 | Parallelize backend CI | Recorded in [m1-roadmap](../spec/m1-roadmap.md) section 6, not blocking |

## Background: previous item list (kept for traceability; the tables above supersede it)

Legend: **Who** = Owner decides / Counsel useful (optional unless stated). **Blocks** = blocks admission; **Deferral** = may be deferred only by an explicit, written, owner-reviewed deferral with reason and trigger.

| # | Item | Why it matters | Proposed proportionate resolution | Who | Blocks / deferral |
|---|---|---|---|---|---|
| 1 | **Jurisdiction fact sheet and controller** (Q1, Q17, O1; L3) | The repo records no jurisdiction; every later reading (privacy law, gambling, platform duties) follows from the facts | One page: who operates (person or entity), where, where participants live, where data sits. Record the owner's stated position on which regimes apply. Controller named in the privacy notice | Owner facts; counsel useful for the applicability reading | **Blocks** |
| 2a | D42 (1): authority and jurisdiction verification | A wrong disclosure to a fake or foreign requester harms a member | Written request from an identifiable authority, verified through an independently obtained official contact, binding in the operator's jurisdiction (item 1); anything oral, foreign, overbroad or unverifiable is held and escalated (F2) | Owner accepts; counsel for a specific request | **Blocks** (D42 stays provisional until all six) |
| 2b | D42 (2): retention of case files and audit entries | D116 did not approve the 24-month minimum | Choose 12 months after case closure, or the D9 staff-action default of 24 months; store references, not identity copies | Owner | **Blocks** |
| 2c | D42 (3): external-disclosure review | Second pair of eyes for the riskiest action | Operator decides alone; name one optional trusted second reviewer or record "none used" in each case; uncertain basis means suspend and escalate | Owner | **Blocks** (the decision; "none" is acceptable) |
| 2d | D42 (4): data-incident procedure | Needed for any leak, wrong disclosure or compromise | One runbook page: detect, contain, assess, record, restore, notify members in-app and, if applicable per item 1, the authority within the applicable deadline, post-incident note | Owner approves; counsel useful on thresholds | **Blocks** |
| 2e | D42 (5): exceptional notification restrictions | Members are told of reveals unless an exception applies | Closed list of two grounds (legal prohibition on notice; imminent risk to a person), each logged with reason and review date, ended when the ground lapses | Owner; counsel useful on the legal ground | **Blocks** |
| 2f | D42 (6): final legal and privacy review | Closes D42 | Choose the form and record it: (i) counsel reviews the package, or (ii) owner reviews against a checklist and records residual risks and sign-off in the register | Owner chooses | **Blocks** (the gate is closed by recording either form) |
| 3 | **Retention schedule** (D9, Q5; L8) | Notice and jobs need final numbers; D9 is only PROPOSED | Approve the D9 defaults as the Standalone schedule (raw IP at most 14 days, audit 12/24 months, deletion journal 60 days); decide: ledger and community records at alpha end, backup retention (35 days local, proposed 35 days off-site; see RUNBOOK 3), D42 case files (2b) | Owner; counsel optional on statutory minimums | **Blocks** |
| 4 | **E-mail processor (D38) and hosting (D39) terms** (L6) | Both see personal data; terms and region must be known to name them in the notice | Pick providers (EU region preferred), accept data-processing terms, tracking off, no message-body logging beyond need; fill the processor table | Owner; counsel optional on terms | **Blocks** |
| 5 | **Off-site backup storage** (OPS-D3) | Holds every personal record, encrypted; needed for recovery and audit heads | Independent provider/region, Object Lock, least-privilege key, age key off-host; fill in the notice | Owner | **Blocks** (the restore drill needs it; WARN `offsite` otherwise) |
| 6 | **Alert channel** (OPS-D4) | A single operator must learn of failures and freezes | Pick `MONITOR_NOTIFIER` and optionally an external heartbeat carrying no personal data | Owner | **Blocks** deployment; low legal weight |
| 7 | **D6/D87 prohibited-topic list final review** | Participants are told the list; D87 dictionaries are pending a yes | Owner confirms the D6 category list (X1-X16) and accepts RU/EN screening as best-effort (D102/D105); no further screening research | Owner | **Blocks** (a yes only) |
| 8 | **F1-F4 handling** (decided 2026-12-03) | F1: more than 30 participants or three communities triggers review before expansion; F2: named escalation triggers; F4: invitation list | Turn F1/F2 into runbook entries (under-age doubt, complaint, authority request, data incident, employer-run community, outside considered jurisdictions); F4: a minimal access-controlled list (name or handle, how known, date) with basis, retention and a notice line, no documents | Owner | **Blocks** (runbook entries and the F4 line in the notice) |
| 9 | **Gambling characterization position for a no-value game** (Q7, L2, L12) | The central legal question for a prediction game | Written guardrails checked at every release: no purchase, sale, deposit, withdrawal, transfer out or redemption; free grants; no prizes, boards rewards or sponsor value; no paid advantages. Record an owner position that, without a stake of value or a prize, the usual elements are absent, **to be confirmed for the jurisdiction in item 1**; any change touching a guardrail is an F2 escalation | Owner; **counsel opinion is most valuable here** | **Blocks** (position recorded; counsel optional by choice) |
| 10 | **Adults-only confirmation** (Q6, L1) | Minors must not be admitted | Rules say 18 or local majority if higher; the in-app sign-up checkbox now reads "at least 18 years old" (proposal, [M4]); inviter personally knows each participant | Owner | Wording **blocks**; **deferral** acceptable for ID/age verification beyond confirmation (reason: no documents collected, personally known; trigger: any doubt, public registration, growth beyond F1) |
| 11 | **Rules and privacy texts approval, native RU read** (O6, FE-05) | Participants must have them; RU drafts are machine-assisted | Owner approves the EN texts after filling every [OWNER]; a native Russian speaker reads both RU drafts; set `YAPBET_TERMS_VERSION` to the approved version | Owner; counsel optional on liability wording | **Blocks** |
| 12 | **Reset, end-of-alpha and deletion policy** (DR-03, Q8) | No reset policy exists; in-app text only says the operator may reset, pause or end "with notice" | Decide notice period (30 days was proposed, not decided), whether balances survive a reset, what happens to a remaining balance on deletion, and data at the end | Owner | **Blocks** (texts cite it) |
| 13 | **Direct database access policy** (Q11, D116 residual) | The operator can bypass the app | One operator, MFA, manual log entry per exceptional access (same fields as D42 clause 8), no copies; disclosed in the notice | Owner | **Blocks** (short text) |
| 14 | **Suspension drill and escalation runbook** (legal readiness 2.6, LEG-01) | A way to pause participation must be tested | Rehearse: stop api/worker, freeze, notice to participants; record the result | Owner/operator | **Blocks** |
| 15 | **Formal impact assessment** (Q14) | Records of processing and a measures summary exist in the notice and inventory | Skip a formal assessment for now: reason: about 20 known participants, no special-category data collected, hidden-market residuals disclosed; trigger: growth beyond F1, new data fields, or counsel's view | Owner | **Deferral** allowed (explicit, written) |
| 16 | **Proportionate review recorded** (legal readiness 2.5, O10) | Policy requires a review before admission | Items 1-15 form the package; record the outcome and residual risks | Owner | **Blocks** |
| 17 | **Go / no-go** (O13) | Final signature; admission is a separate approval from deployment | Owner signs after deployment smoke test (B12-B15 of the deploy checklist) and items above; invitations sent only after | Owner | **Blocks** |

## Deferred at the private technical deployment (owner decision, 2026-12-04)

The first deployment to the alpha VPS is a **private technical deployment**: owner-only access, a private Mailpit instead of an external
e-mail relay, encrypted backups copied to the owner's laptop instead of off-host object storage, local monitoring only. The three external
services below were **explicitly deferred**. They are **participant-admission requirements**: none of them may be skipped by admitting
participants first, and each blocks admission until done and verified (items 4, 5 and 6 above).

| Requirement | Prepared configuration | Verification before admission |
|---|---|---|
| **External SMTP** (item 4, D38) | dedicated Gmail account with 2-Step Verification and an App Password; `smtp.gmail.com:587` STARTTLS; sender = that address. A provider with the owner's own domain (SPF/DKIM) is preferable beyond a small closed alpha. Consumer Gmail sends about 500 messages/day (published figure, not a contract). | sign-up code delivered to an external mailbox; processor named in the privacy notice |
| **Off-host backups, Backblaze B2 with Object Lock** (item 5, OPS-D3) | private bucket, Object Lock (compliance, 30 days default retention), lifecycle only on `backups/`, none on `audit-heads/`; a VPS key restricted to the bucket without `deleteFiles`, retention or governance-bypass capabilities; account-wide $0 daily caps (usage beyond the free allowance is billed, not blocked). Free storage allowance per the pricing page on 2026-12-04: 10 GB; terms can change. | on the real bucket: original object version still readable after a hide and an overwrite; deleting a specific version and shortening retention both **denied** for the VPS key; encrypted set restored on another machine with the off-host key. Versioning alone is not accepted as proof |
| **Alert channel, Telegram** (item 6, OPS-D4) | dedicated bot (not reused from another app), token in a 0400 file, form-encoded `sendMessage`, notifier compatible with `deploy/monitor` | a forced monitor failure fires and resolves on the phone |

Credentials are supplied through a local 0600 file and pushed over ssh stdin, never through chat, argv, git or evidence files. The
deployment plan, owner instructions and helper scripts are kept outside git with the handover evidence (`deploy-prep-2026-12-04/`:
`DEPLOY-PLAN.md`, `OWNER-CREDENTIALS.md`, `ops/`). Switching from the private deployment is a configuration change of the running
install (relay, rclone remote, notifier), not a re-installation.

## Not decided here

Deferred already by the owner and unchanged: 24 h soak (not a pass), D124 migration demonstration (required before a YapChain-backed beta), signed economy statement, second-operator approval.
Chain-related questions L12-L16 are inapplicable to Standalone and stay open for the beta, not resolved.
