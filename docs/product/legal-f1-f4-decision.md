# Owner Decision Document: Legal Proposals F1–F4 and D42

Status: **DECIDED by the owner on 2026-12-03** (recorded in the
[decision register](decision-register.md#m17-decisions-owner-2026-12-03)). The decisions are listed first; the
prepared material follows unchanged for the record. These decisions do **not** establish legal compliance or complete
legal readiness. This is not legal advice.

## Owner decisions (2026-12-03)

| Item | Decision |
|---|---|
| F1 | More than 30 participants or three communities triggers a **mandatory review before further expansion**. An internal escalation threshold, not a legal exemption. |
| F2 | **Accepted**: separate escalation triggers for possible under-age participation, complaints, authority requests, data incidents, employer-run communities and operation outside considered jurisdictions. |
| F3 | **Accepted**: D38, D39, D42 and D6 are explicit items of the admission checklist. |
| F4 | **Accepted**: a minimal, access-controlled invitation list; no identity documents or unnecessary personal information are collected. |
| D39 | EU hosting preferred; exact provider and region subject to owner approval. |
| D38 | E-mail processor still to be selected; appropriate data-processing terms required; unnecessary tracking disabled. |
| D42 | Principle accepted: names-hidden participation is concealment from other participants, not anonymity from the operator; identity disclosure is exceptional, justified, minimized and audited. The exact written policy is prepared for separate owner approval before participant admission. |

Implementation consequences (operator runbook and checklist; no product code is implied): F1 and F2 become runbook
entries of the escalation procedure; F3 four lines in the admission checklist; F4 an operator record that needs a
legal basis, a retention period and a line in the privacy notice before it is kept.

## Prepared material (2026-12-03, before the decision)

## F1–F4

For each item, the owner can **approve**, **change** or **drop** it.

### F1: numeric size limit

- **Exact item:** "A numeric size limit for the alpha (e.g. more than 30 participants or 3 communities as an
  escalation trigger)"
- **Exact note:** "the approved trigger is qualitative ("expansion beyond the personally known group")"
- **Rationale:** a number is easy to check and to audit. "Personally known" needs judgement.
- **Closed-beta impact if approved:**
  - An operator check against a participant and community count before invitations are sent.
  - The count is a governance trigger for an owner decision, not a product cap, unless the owner asks for one.
  - No code is needed for a manual check.
- **Impact if not approved:** none. The qualitative trigger in §3 applies.

### F2: separately named escalation triggers

- **Exact item:** "Separate triggers for a possibly under-age participant, a complaint or authority request, a data
  incident, employer-run communities, and operation outside considered jurisdictions"
- **Exact note:** "arguably covered by "material changes in regulatory exposure or participant risk" and by the
  suspension rule; listed so the owner can decide whether to name them"
- **Rationale:** naming the triggers removes judgement calls under pressure.
- **Closed-beta impact if approved:**
  - One runbook entry per trigger.
  - No product change: freezing, suspension and the withdrawal window already exist.
- **Impact if not approved:** none. The general trigger and the suspension rule cover these cases.

### F3: explicit checklist items for D39, D38, D42 and D6

- **Exact item:** "Making the choice of hosting region (D39) and email processor (D38), and approval of the
  identity-disclosure policy (D42) and prohibited-topic list (D6), explicit checklist items"
- **Exact note:** "these decisions are already required before the alpha by the decision register; repeating them
  here is optional"
- **Rationale:** one checklist to sign off instead of two places to check.
- **Closed-beta impact if approved:**
  - Four more lines in the §2 pre-alpha checklist.
  - The decisions themselves are already required before the alpha.
  - Current state:
    - D6: the draft RU/EN screening dictionaries are under owner review (D87).
    - D42: pending (see below).
    - D38 and D39: open.
- **Impact if not approved:** none. The decision register already requires these decisions before admission.

### F4: recorded invitation list

- **Exact item:** "A recorded invitation list"
- **Exact note:** "supports "personally known" but is an additional data record"
- **Rationale:** evidence that every participant was personally known to the inviter.
- **Closed-beta impact if approved:**
  - One more personal-data record.
  - It needs a legal basis, a retention period and a line in the privacy notice.
  - D57 invitation attribution (who invited whom) already exists inside the product. F4 would be a separate operator
    record of names.
- **Impact if not approved:** none. Attribution stays as implemented.

## D42: identity-disclosure policy

- **Status:** **ACCEPTED PROVISIONALLY** for implementation and experimental validation (D65). The written
  identity-disclosure (abuse) policy itself is **pending explicit owner approval before alpha admission**.
- **Mechanics already implemented** (names-hidden markets, M1.6):
  - members see no identities;
  - this is concealment from participants, **not anonymity from the operator**;
  - resolver and subject disclosure follow policy.
- **Missing:** the written policy text on when and how the operator may reveal an identity, for example in abuse
  cases or authority requests.
- **Needed from the owner:** approval of that policy text (to be drafted on request) before the first participant is
  admitted.
- **Draft:** [D42 identity-disclosure policy](d42-identity-disclosure-policy.md) (status: draft awaiting owner
  approval).
