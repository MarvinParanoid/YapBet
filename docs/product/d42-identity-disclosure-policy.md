# D42: Identity-Disclosure Policy (YapBet closed beta)

Status: **DRAFT, awaiting separate owner approval** before the first participant is admitted (decision register D42,
F3 checklist item). Not in force until approved. This is not legal advice and does not claim legal compliance;
items marked **[OPEN]** need owner or counsel input (L9, [legal readiness](legal-readiness.md)).

Basis: owner principle of 2026-12-03 ([F1-F4 document](legal-f1-f4-decision.md)): names-hidden participation is
concealment from other participants, not anonymity from the operator; identity disclosure is exceptional, justified,
minimized and audited. Related: PRV-G1, PRV-M1..M4, SEC-ST5..ST7, SEC-AL ([privacy requirements](../spec/privacy-requirements.md),
[auth and security](../spec/auth-and-security.md)).

## 1. Scope

1.1 **Identities covered:** the real-world or account identity of a participant in a names-hidden market, in
particular: the link between a per-market pseudonym ("Participant n") and the member account; who placed a
prediction or zero-stake forecast, on which side, with what stake and when; the member's outcome-influence
declaration (D76); and the member's payout or refund line in a names-hidden settlement (D63). Also covered: the link
from an account to e-mail address, display name and registered YapChain addresses when released together with the above.

1.2 **Disclosure** means making any of the above known to a person or body other than the operator, or to a member
about another member. Revealing it to the operator role through the application (the `IDENTITY_REVEALED` event) is
also governed by this policy even though the operator already has technical access (clause 2.3).

## 2. Current technical access

2.1 In the application, members, community admins, creators, resolvers, reviewers and moderators see no identities
in names-hidden markets (PRV-G1, PRV-M1); moderators work with pseudonyms.

2.2 The operator (owner) is the only role able to learn identities, because the operator settles the ledger and
runs the database. Staff accounts are separate, passkey-protected, step-up gated, case-scoped, and every staff action is
written to the restricted, hash-chained operator audit log (SEC-ST1..ST6, SEC-AL).

2.3 **State as of M1.6:** the application reveal operation (`staffRevealIdentity`, M1.8) is **not implemented**.
Today the only access path is direct server or database access by the operator, which sits outside application
audit (SEC-ST6, disclosed in the privacy notice as "YapBet can see who predicted"). This policy therefore also binds
that direct access: the operator looks up identities only for a ground in clause 3 or for operating the service
(clause 11.1), and records each lookup under clause 7 manually until M1.8 provides the logged operation. **[OPEN]**
whether to add a technical control for direct access before admission.

## 3. Permitted grounds (exhaustive)

A disclosure is permitted only if it fits one of these grounds. Anything else is excluded.

- **G1 Authority request:** a legally binding request or order from a competent authority, verified as genuine and
  within the operator's obligations (clause 6). **[OPEN]** which authorities and jurisdictions the beta recognizes
  and the exact verification routine (escalation trigger, F2).
- **G2 Serious abuse:** a concrete case of threats, harassment, doxxing, a minor at risk, or fraud affecting other
  members, where disclosure to a limited recipient is necessary to stop or prevent the harm (for example a
  safety service, or a platform-level action by the operator).
- **G3 Own request:** a member asks for facts about their own participation. Handled through the member's own data
  export where it exists; never covers another member's pseudonym.
- **G4 Settlement or dispute integrity:** strictly the minimum needed to verify or correct a settlement, payout or
  dispute outcome (for example a reviewer or auditor shown a proof, not names), when no pseudonym-level answer suffices.

## 4. Excluded grounds

Never a ground: curiosity, including the operator's own; requests from other members, communities, admins or
moderators; a market creator, subject, resolver or reviewer wanting to know who bet or how; commercial use, marketing,
analytics or sale; reputation, social or employment disputes; settling private disagreements; pressure by unverified
third parties. Winning or losing a market or a disagreement with the outcome is not a ground.

## 5. Decision authority

5.1 Only the operator (owner) may decide a disclosure. No delegation to moderators or admins (PRV-M1).

5.2 **Four-eyes where possible:** at beta size a second person (a named deputy or counsel) SHOULD concur in writing
before any disclosure to a third party (G1, G2); where no second person is available, the operator records that fact
and the decision is reviewed afterwards under clause 10. **[OPEN]** name the second reviewer.

5.3 Every decision is tied to a case id and a written justification recorded before the data is released.

## 6. Necessity and minimization test

Before disclosing, the operator records answers to: (a) which ground applies; (b) is disclosure necessary or would
less do; (c) least data: pseudonym-level or pseudonym-only information first, member identity second, wider account
data only if unavoidable; never a wider time range, market set or field set than the ground requires; (d) least
recipients: one named recipient; (e) is the request verified (for G1: genuine, specific, binding; unclear or overbroad
requests are narrowed or challenged, with counsel where available). If any answer fails, no disclosure.

## 7. Procedure

1. Open a case with id, ground and requester. 2. Verify requester and, for G1, the request. 3. Apply clause 6 and
record the decision. 4. Where the application operation exists, perform the reveal through it (`IDENTITY_REVEALED`,
step-up, mandatory reason); before M1.8, record manually in the same fields. 5. Release only the decided data, to the
named recipient, over a secure channel, with a written note limiting use and onward sharing. 6. Notify the member
(clause 9). 7. Close the case; the case file and audit entry are retained (clause 8).

## 8. Audit record

Each disclosure and each refused request writes an entry in the restricted operator audit log (readable by the
operator only; the affected member sees their own reveal event, SEC-AL6) with: actor, ground (G1..G4), case id,
legal basis or reference (for G1 the authority and reference), data disclosed (fields and scope), recipient,
timestamp, and the notification status. Retention: at least the audit log's 24 months for staff actions and reveals
(SEC-AL5). **[OPEN]** whether authority-request case files are kept longer; retention values need owner and counsel
approval (D9, L8).

## 9. Notification of the affected member

9.1 Default: the member is told, in-app and by e-mail, that their identity in the market was revealed or disclosed,
to whom (as a category, where safe), why, and what data (SEC-ST7).

9.2 Narrow exceptions: (a) a legal prohibition on notice **[OPEN]** counsel to confirm what the law allows in the
operator's jurisdiction; (b) an imminent risk to a person that notice would increase. An exception is recorded in the
audit entry with its reason and a review date.

9.3 The exception ends when the prohibition lifts or the risk passes; the member is then told without delay, unless
the authority still forbids it.

## 10. Interaction with escalation and incidents

10.1 Every authority request (G1) is an F2 escalation trigger: the owner decides, and legal advice is sought where
needed, before data is released. A pattern of requests or a request outside considered jurisdictions also escalates.

10.2 A suspected under-age participant, a complaint about a disclosure, or a disclosure that went beyond the decided
scope is handled as a complaint or data incident under the escalation and data-incident procedure; an unauthorized
or excessive disclosure is a data incident. **[OPEN]** the incident procedure and any regulator or member notice
duties are not yet written.

10.3 The operator reviews the audit log for disclosures at least quarterly during the beta and reports the count to
the owner (zero is a valid report).

## 11. What this policy does not cover

11.1 Internal processing the operator needs to run the service (settlement computation, ledger and reserve
reconciliation, fraud checks, support for a member about their own account) is not disclosure.

11.2 Documented privacy residuals are not prevented by this policy: small-group inference, collusion, batch
differencing, timing correlation, season-board differencing, public chain data, and server compromise
([privacy requirements §9](../spec/privacy-requirements.md)). Members are told so; the policy does not promise anonymity.

11.3 It does not decide legal obligations of the operator, which remain with counsel (L9).

## 12. Review and change

12.1 The policy is versioned; each version has an owner approval date. Changes, including any new ground, need
owner approval and are never retroactive for past cases.

12.2 Review before admission, at each F1/F2 escalation, after any disclosure incident, and at least every six months.

## Open items (summary)

1. Authority-request handling: which authorities, jurisdictions, verification routine (G1, clause 10.1).
2. Legal prohibition on notifying the member, and the lawful scope of notice exceptions (clause 9.2).
3. Named second reviewer for four-eyes (clause 5.2).
4. Retention values for case files and audit entries, and whether longer for authority requests (clause 8).
5. Control for direct database access until `staffRevealIdentity` exists (clause 2.3).
6. Data-incident procedure and regulator or member notice duties (clause 10.2).
7. Final owner approval of the whole text, required before admission.
