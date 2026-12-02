# Legal Readiness Policy (closed alpha)

Status: **APPROVED by the owner (2026-12-02)** as stated in the M1.2 acceptance; parts marked **PROPOSED** below were
drafted afterwards to make the policy operational and need the owner's confirmation. This is a product-governance
policy, **not legal advice and not a legal exemption**.

The owner referred to a previously approved "proportionate legal readiness policy". Its text was not found in this
repository; this document records the policy as stated on 2026-12-02 and does not reconstruct any earlier wording.

## 1. Policy (owner, 2026-12-02)

- Comprehensive resolution of the legal questions L1–L17 is **no longer a prerequisite** for a **small experimental
  closed alpha among personally known adults**.
- The **legal risk register**, a **lightweight pre-alpha review** and **escalation triggers** are retained.
- The policy is **not** a legal exemption: the questions stay open, and the risks they describe remain.
- No separate legal research milestone is introduced.

Earlier statements in the specification that "no real users are admitted until L1–L3, L5, L6 and L12–L17 are
answered" are superseded for this closed alpha by this policy; they still apply to anything beyond it (§4).

## 2. Legal risk register

The questions are defined in [auth and security §13](../spec/auth-and-security.md#13-technical-requirements-vs-unresolved-legal-requirements)
and [MVP decisions §5](../spec/decisions.md). All stay **open**.

| # | Question | Treatment in the small closed alpha (mitigations already in the product) |
|---|---|---|
| L1 | Minimum age and verification | personally known adults only; adult confirmation at sign-up |
| L2 | Gambling, lottery or promotional-game classification | no fiat, no purchase, sale or redemption, no prizes; testnet YAP only; invitation only |
| L3 | GDPR / 152-FZ applicability, data localisation, hosting region | minimal personal data (email, display name); hosting region decided by the owner before the alpha (D39) |
| L4 | Legal bases | participants informed in writing what is processed and why |
| L5 | Terms and privacy notice | short written alpha terms and privacy notice (§3) |
| L6 | Processors and cross-border transfer | one email processor (D38) disclosed in the notice |
| L7 | Workplace communities | personally known adults; no employer-run communities in the alpha |
| L8 | Retention vs immutable logs | retention defaults (D9); on-chain data disclosed as non-erasable |
| L9 | Disclosure to authorities | owner handles any request; escalation trigger |
| L10 | Platform liability | invitation-only; moderation and reports available |
| L11 | Email and cookie rules | transactional email only; no tracking, no third-party scripts |
| L12 | Promotional game with transferable tokens; grant as inducement | small grant budget and caps (D35, D56); testnet YAP, no value; no advertising of grants |
| L13 | Custody of crypto-assets for others | custody statement shown; reserve reports; withdrawal at any time; small limits (D51) |
| L14 | AML/KYC and transfer information | personally known participants; daily withdrawal limits; staff review above thresholds |
| L15 | Non-erasable public on-chain data | disclosed before the first deposit; deposit codes random; memos empty for YapBet transfers |
| L16 | Terms and liability for custodial balances | stated in the alpha terms (testnet, no value, best effort) |
| L17 | Forfeiture, dormant and unclaimed balances | no forfeiture by default; claimable balances; nothing swept without an answer |

## 3. Lightweight pre-alpha review — PROPOSED

A short checklist completed and signed off by the owner before inviting the first participant:

1. Every participant is an adult the owner (or a team member) knows personally; the invitation list is recorded.
2. Participants receive the alpha terms and privacy notice: prototype, testnet YAP with no money value, custody
   statement, what data is processed, non-erasable on-chain data, how to withdraw, how to leave.
3. Testnet only; no fiat, purchases, redemption, prizes or exchange of YAP for anything of value inside YapBet.
4. Grant budget, daily caps and withdrawal limits set to the accepted values (D35, D51, D56).
5. The hosting region and the email processor are chosen (D39, D38).
6. The identity-disclosure policy (D42) and the prohibited-topic list (D6) are approved.
7. A way to stop the alpha (freeze, notice, withdrawal window) is tested.

## 4. Escalation triggers — PROPOSED

Any of these stops new invitations and returns the question to the owner (and, where needed, to legal advice):

- a participant who is not personally known, or any public sign-up, listing or advertising;
- the alpha growing beyond a small group (proposed: more than 30 participants or more than 3 communities);
- testnet YAP acquiring market value, being traded for money or goods, or a plan to carry balances to a mainnet;
- any participant who may be under age;
- a complaint, a request from an authority, or a data incident;
- participants or communities organised by an employer, or markets about colleagues' employment;
- operation outside the jurisdictions considered for the alpha.
