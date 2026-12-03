# D42: Identity-Disclosure Policy (YapBet closed beta)

Status: core principles approved 2026-12-03 (D116); complete policy ACCEPTED PROVISIONALLY pending the pre-admission
decisions (see "Open decisions before admission"). Not closed. This is not legal advice and does not claim legal
compliance (L9, [legal readiness](legal-readiness.md)).

Basis: owner principle of 2026-12-03 ([F1-F4 document](legal-f1-f4-decision.md)) and decision D116: names-hidden
participation is concealment from other participants, not anonymity from the operator; identity disclosure is
exceptional, justified, minimized and audited. Related: PRV-G1, PRV-M1..M4, SEC-ST5..ST7, SEC-AL
([privacy requirements](../spec/privacy-requirements.md), [auth and security](../spec/auth-and-security.md)).

## 1. Scope

1.1 **Identities covered:** the real-world or account identity of a participant in a names-hidden market, in
particular: the link between a per-market pseudonym ("Participant n") and the member account; who placed a
prediction or zero-stake forecast, on which side, with what stake and when; the member's outcome-influence
declaration (D76); and the member's payout or refund line in a names-hidden settlement (D63). Also covered: the link
from an account to e-mail address, display name and registered YapChain addresses when released together with the above.

1.2 **Disclosure** means making any of the above known to a person or body other than the operator, or to a member
about another member. An exceptional reveal to the operator role through the application (the `IDENTITY_REVEALED`
event) is also governed by this policy.

## 2. Access and what is disclosed to members

2.1 Identities in names-hidden markets stay hidden from members, community administrators, creators, resolvers,
reviewers and ordinary moderators (PRV-G1, PRV-M1); moderators work with pseudonyms.

2.2 The operator can technically access identity mappings (the operator settles the ledger and runs the database).
Members are told this plainly (privacy notice: "YapBet can see who predicted"). The policy never promises anonymity.

2.3 Routine operational processing (settlement computation, ledger and reserve reconciliation, fraud checks, support
for a member about their own account) is kept separate from exceptional identity reveals. It is not disclosure and
does not need a ground, but it must not be used to reveal identities to anyone else.

## 3. Permitted grounds (exhaustive)

A disclosure or exceptional reveal is permitted only if it fits one of these grounds. Anything else is excluded.

- **G1 Authority request:** a legally binding request or order from a competent authority. Before any release the
  operator verifies the authority, its jurisdiction and the applicable legal basis (clause 6).
- **G2 Serious abuse:** a concrete case of threats, harassment, doxxing, a minor at risk, or fraud affecting other
  members. It permits a proportionate internal investigation by the operator. It does not by itself authorize
  disclosure to any external recipient; that needs clause 5.3.
- **G3 Own request:** a member asks for facts about their own participation, handled through the member's own data
  export where it exists. It never exposes another member's identity or identity mapping.
- **G4 Settlement or dispute integrity:** narrow. Ordinary settlement, moderation and dispute resolution operate
  without revealing identities. A reveal is considered only for the minimum needed to verify or correct a settlement,
  payout or dispute outcome when no pseudonym-level answer suffices.

## 4. Excluded grounds

Never a ground: curiosity, including the operator's own; requests from other members, communities, admins or
moderators; a market creator, subject, resolver or reviewer wanting to know who bet or how; commercial use, marketing,
analytics or sale; reputation, social or employment disputes; settling private disagreements; pressure by unverified
third parties. Losing a market or a dispute, holding a community role, or requesting an explanation is never a ground.

## 5. Decision authority and review

5.1 The decision boundary is the operator alone. No delegation to moderators, admins or community roles (PRV-M1).

5.2 A second reviewer is desirable for an exceptional external disclosure. No separate permanent reviewer account or
organization is required for the experimental deployment; where no second reviewer is used, the operator records that
fact in the case.

5.3 External disclosure requires an appropriate legal basis and documented necessity. If the legal basis is
uncertain, the disclosure is suspended and escalated (clause 10.1).

5.4 Every decision is tied to a case id, a permitted ground and a written justification recorded before data is
released.

## 6. Necessity and minimization test

Before disclosing, the operator records answers to: (a) which ground applies; (b) is disclosure necessary or would
less do; (c) least data: pseudonym-level information first, member identity second, wider account data only if
unavoidable; never a wider time range, market set or field set than the ground requires; (d) least recipients: one
named recipient; (e) is the request verified (for G1: genuine, specific, binding, authority and jurisdiction checked;
unclear or overbroad requests are narrowed or challenged). If any answer fails, no disclosure.

## 7. Technical implementation (M1.8)

7.1 The only application path is a case-scoped, re-authenticated (step-up), audited operator reveal that requires a
case identifier, a permitted ground and a written justification (`staffRevealIdentity`, event `IDENTITY_REVEALED`).

7.2 There are no bulk identity exports. Identities are never revealed through ordinary moderation, notification,
settlement or dispute endpoints.

7.3 Direct database access remains an explicitly documented operator capability and a residual risk. It is covered by
proportionate access restrictions and documented manual logging of each exceptional direct access (same fields as
clause 8). No elaborate privileged-access management system is built for the beta.

## 8. Procedure and audit record

8.1 Procedure: open a case with id, ground and requester; verify requester and, for G1, the request; apply clause 6
and record the decision; perform the reveal through the application operation (or manually logged under 7.3); release
only the decided data to the named recipient over a secure channel with a note limiting use and onward sharing; notify
the member (clause 9); close the case.

8.2 Each exceptional reveal, disclosure and refused request is recorded in the restricted operator audit log
(readable by the operator only; the affected member sees their own reveal event, SEC-AL6) with: actor, ground, case
id, legal basis or reference, recipient, timestamp, and notification status. The record holds references and field
categories, not copies of identity data, to avoid unnecessary duplication of sensitive data.

8.3 Retention of case files and audit entries is a pre-admission decision requiring a documented purpose and
applicable privacy review. No minimum period is set by this draft.

## 9. Notification of the affected member

9.1 Default: where applicable, the member is notified in-app that their identity in the market was revealed or
disclosed, to whom (as a category, where safe), why, and what data (SEC-ST7). E-mail notification is added only once
D38 (e-mail processor) is decided.

9.2 Exceptions are narrow, documented and justified (for example a legal prohibition on notice, or an imminent risk
to a person that notice would increase). Each is recorded in the audit entry with its reason and a review date. The
exceptional notification restrictions are an open decision.

9.3 An exception ends when the prohibition lifts or the risk passes; the member is then told without delay, unless
an authority still forbids it.

## 10. Escalation and incidents

10.1 Every authority request (G1), and every case where the legal basis is uncertain, is an F2 escalation trigger:
the owner decides, legal advice is sought where needed, and data is held back until then.

10.2 A suspected under-age participant, a complaint about a disclosure, or a disclosure beyond the decided scope is
handled as a complaint or data incident; an unauthorized or excessive disclosure is a data incident. The
data-incident procedure is an open decision.

## 11. Limits of this policy

11.1 Documented privacy residuals are not prevented by this policy: small-group inference, collusion, batch
differencing, timing correlation, season-board differencing, public chain data, direct database access by the operator,
and server compromise ([privacy requirements §9](../spec/privacy-requirements.md)). Members are told so.

11.2 It does not decide legal obligations of the operator, which remain with counsel (L9).

## 12. Review and change

12.1 The policy is versioned; each version has an owner approval date. Changes, including any new ground, need owner
approval and are never retroactive for past cases.

12.2 A lightweight quarterly review of actual disclosure activity (zero is a valid report) and a six-month policy
review (owner-accepted). Also reviewed at each F1/F2 escalation and after any disclosure incident. No automated
policy-management platform is used.

## Open decisions before admission

1. Applicable authority and jurisdiction verification.
2. Final retention schedule.
3. External disclosure review arrangements.
4. Data-incident response procedure.
5. Exceptional notification restrictions.
6. Final legal and privacy review.
