# Legal Readiness Policy (experimental closed alpha)

Status: **OWNER-APPROVED (2026-12-02)** for §1–§3 and §4. §5 lists additional items that were drafted earlier and are
**not approved** — they are flagged for the owner, not adopted. This is a product-governance policy, **not legal
advice and not a legal exemption**. No separate legal research milestone.

## 1. Policy (owner-approved)

The experimental closed alpha is:

- for **personally known adult participants, by invitation only**;
- a **small, non-commercial experimental project**;
- free of **token sales, fiat payments, monetary prizes, redemption promises and investment marketing**.

It keeps the YapChain-first product working as specified: **native YAP transfers and withdrawals to independently
controlled wallets remain supported**.

Participants receive **short participation rules, a privacy notice and experimental custody, loss and reset
disclosures**. Personal data collection is **minimal**.

A **proportionate review of applicable legal requirements** is done **before admitting participants**.
Participation, or the affected functionality, is **suspended if a material legal or safety concern emerges**.

**Comprehensive resolution of L1–L17 remains deferred** for this small experimental closed alpha — **not waived and
not declared resolved**. The questions stay open in the register below and apply in full to anything beyond the
alpha (§4).

## 2. Pre-alpha review checklist (aligned with the approved policy)

Completed and signed off by the owner before the first participant is admitted:

1. Every participant is a personally known adult, invited; no public registration.
2. The project is non-commercial: no operator revenue, no token sale, no fiat payment, no monetary prize, no
   redemption promise, no investment marketing — in the product, the invitations and any communication.
3. Participants have the short participation rules, the privacy notice and the experimental custody, loss and reset
   disclosures (testnet YAP; YapBet holds deposited YAP on their behalf; withdrawals to their own wallets; the
   network or the alpha may be reset or stopped).
4. Only minimal personal data is collected (email address and display name for the product; nothing else required).
5. The proportionate review of applicable legal requirements has been done for the participants and setting of this
   alpha, and its outcome is recorded.
6. A way to suspend participation or specific functionality (freeze, notice, withdrawal window) is available and
   tested.

## 3. Escalation triggers (owner-approved)

Any of these requires the owner's decision (and, where needed, legal advice) before continuing:

- public registration or expansion beyond the personally known group;
- commercialization or operator revenue;
- token sales, fiat integration or monetary prizes;
- meaningful external monetary value of YAP;
- material changes in regulatory exposure or participant risk.

## 4. Legal risk register (retained)

The questions are defined in [auth and security §13](../spec/auth-and-security.md#13-technical-requirements-vs-unresolved-legal-requirements)
and [MVP decisions §5](../spec/decisions.md). All stay **open**; the right-hand column records how the approved
policy and the product limit the risk in the alpha, not a resolution.

| # | Question | Treatment in the experimental closed alpha |
|---|---|---|
| L1 | Minimum age and verification | personally known adults; adult confirmation at sign-up |
| L2 | Gambling, lottery or promotional-game classification | non-commercial; no fiat, sale, redemption or monetary prizes |
| L3 | GDPR / 152-FZ applicability, data localisation, hosting region | minimal personal data; part of the proportionate review |
| L4 | Legal bases | privacy notice |
| L5 | Terms and privacy notice | participation rules and privacy notice (policy §1) |
| L6 | Processors and cross-border transfer | disclosed in the privacy notice |
| L7 | Workplace communities | part of the proportionate review |
| L8 | Retention vs immutable logs | retention defaults (D9); on-chain data disclosed as non-erasable |
| L9 | Disclosure to authorities | escalation (material change in regulatory exposure) |
| L10 | Platform liability | invitation only; moderation and reports |
| L11 | Email and cookie rules | transactional email only; no tracking |
| L12 | Promotional game with transferable tokens; grant as inducement | non-commercial; small capped grant budget (D35, D56); no investment marketing |
| L13 | Custody of crypto-assets for others | custody, loss and reset disclosures; withdrawals at any time; limits (D51) |
| L14 | AML/KYC and transfer information | personally known participants; withdrawal limits and review |
| L15 | Non-erasable public on-chain data | disclosed before the first deposit |
| L16 | Terms and liability for custodial balances | experimental custody/loss/reset disclosures |
| L17 | Forfeiture, dormant and unclaimed balances | no forfeiture by default; nothing swept without an answer |

## 5. Items drafted earlier that are **not** part of the approved policy (flagged for the owner)

These were proposed in an earlier draft of this document. They are **not adopted**; the owner may approve, change
or drop them. Exact wording, rationale and closed-beta impact for that decision: [owner decision document](legal-f1-f4-decision.md) (2026-12-03; **decided by the owner on 2026-12-03**, see that document — the items below are kept as drafted for the record):

| # | Item | Note |
|---|---|---|
| F1 | A numeric size limit for the alpha (e.g. more than 30 participants or 3 communities as an escalation trigger) | the approved trigger is qualitative ("expansion beyond the personally known group") |
| F2 | Separate triggers for a possibly under-age participant, a complaint or authority request, a data incident, employer-run communities, and operation outside considered jurisdictions | arguably covered by "material changes in regulatory exposure or participant risk" and by the suspension rule; listed so the owner can decide whether to name them |
| F3 | Making the choice of hosting region (D39) and email processor (D38), and approval of the identity-disclosure policy (D42) and prohibited-topic list (D6), explicit checklist items | these decisions are already required before the alpha by the decision register; repeating them here is optional |
| F4 | A recorded invitation list | supports "personally known" but is an additional data record |
