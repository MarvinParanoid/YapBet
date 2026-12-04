# YapBet alpha: participation rules (DRAFT, version alpha-1)

Status: **DRAFT for owner review; proposed values are the owner's proposals, not final admission approval.** Not legal advice; not reviewed by counsel. Places that need an owner decision carry ids from the [decision sheet](alpha-admission-decisions.md).
A Russian draft (needs a native Russian read): [alpha-participant-rules.ru.md](alpha-participant-rules.ru.md).
Sources: [decision register](decision-register.md) (D6, D86, D115, D120-D122), `docs/spec/frontend-integration.md` 4.9 and 4.10, the in-app rules and disclosure texts.

## 1. What YapBet is

YapBet is a small, invitation-only, **noncommercial experiment**: a game where members of a community make predictions about
things that will become clear, and challenge each other. It is an alpha: it can have bugs, change, pause or stop.
The operator is **[E1]** (contact: **[M1]**).

## 2. Who may join

Only **adults you were invited by**. At sign-up you confirm that **you are at least 18 years old** (or older, if the age of majority where you live is higher; **[M4]**, **[E7]**) and accept these rules. Do not share invitation links with people the inviter does not personally know.
Do not create more than one account.

## 3. YAP is a game currency, nothing more

* YAP in this deployment is an **internal game currency of this YapBet deployment only**. It exists only inside it.
* It is **not** native YapChain YAP. The same name does not mean the same asset.
* There are **no deposits, no withdrawals, no conversion, no redemption, no prizes and no monetary value**. YAP cannot be bought, sold,
  transferred outside the app or exchanged for money, goods or anything else.
* **Nothing promises** that YAP will ever be converted, honoured or carried over to anything else.
* The operator keeps the balances in its own ledger and can issue more YAP up to a fixed limit (10,000 YAP in total for this alpha). That limit
  cannot be checked independently by participants. Your history can be checked through signed log heads and receipts issued by YapBet; there is no blockchain record.
* **Welcome grant:** each person who joins through an invitation can receive 100 YAP once, subject to daily and per-inviter limits and to the
  operator not having paused grants. It is a free game allowance, not a payment.
* Do not offer money, goods, favours or off-app YAP deals tied to outcomes (that is prohibited, section 7).

## 4. How the game works

* **Markets and predictions.** A market asks a question about a future outcome. You may put YAP on a side (a stake) or give a
  zero-stake forecast. Settlement returns stakes as the rules of the market say. YapBet takes no fee.
* **Exclusions.** A market's creator may exclude named members from taking part. An excluded member can still see the market and comment, but
  cannot stake or forecast. The exclusion list is private to the creator and staff.
* **Resolving.** The market names a resolver, who proposes the outcome (YES, NO or INVALID) with evidence. YapBet never fetches your links; open them at your own risk.
  If the resolver does not act, an administrator of the community may after a grace period; if nobody proposes within 144 hours after the "resolve by" time, the market is void and everyone gets exactly their stake back.
* **Disputes.** Anyone holding a position can dispute a proposal within the dispute window. A named, eligible reviewer decides within 72 hours; otherwise members with
  **no stake and no forecast** in that market vote for 48 hours (a tie or no votes means INVALID; fewer than two eligible voters means void).
  INVALID or void returns every stake exactly. There are no appeals in the alpha.
* **Challenges** are agreed between two members. If you disagree about the outcome, an **arbiter** agreed in advance decides within 72 hours (the arbiter may decline), or, with no arbiter,
  both sides have 48 hours to name the **same** eligible member (the **decider**), who then decides within 72 hours. If no decision is reached in time, the challenge is void and stakes are returned.
* **The operator and moderators never pick a winner.** Moderation or closing a community can only **void and refund** exactly what was locked.
* **Pauses.** If YapBet pauses settlements for a ledger check, deadlines keep running but no YAP moves until the pause ends.
* **Names-hidden markets** hide who predicted what **from other participants** (you see "Participant n"). This is concealment from other members, **not anonymity from the operator**: the
  operator can technically see it, and may reveal an identity only in the exceptional, justified and audited cases described in the [privacy notice](alpha-privacy-notice.md) and the provisional [identity-disclosure policy](d42-identity-disclosure-policy.md).
  Small groups make guessing easier; hidden markets do not protect against that.

## 5. Conduct

Be respectful. No harassment, threats, doxxing or sharing other people's personal data, no pressure to bet, no cheating (multiple accounts, collusion on outcomes, influencing an outcome you hold a position in
without declaring it).

## 6. Markets about people

A market about a particular member needs that member's consent. Sensitive, humiliating or harmful personal topics are not allowed **even with consent**, and questions about private people who are not members of the community are not allowed.

## 7. Prohibited topics

Not allowed in markets, challenges, comments, evidence or community descriptions: health or medical conditions, pregnancy, sexual life or orientation, death, serious harm, self-harm,
romantic relationships, religion, politics, ethnicity, nationality or migration status of specific people, firing, pay or discipline of named colleagues, criminal accusations about private people, appearance or body, personal finances of
private people, anything about minors, illegal activity or incitement, **money, prizes, or side deals tied to outcomes**, ridicule or doxxing, insider information from your employer.
The full list is **maintained by the operator** (the D6 list, `docs/spec/auth-and-security.md` 11.1; final owner review of the category list and RU/EN screening terms is pending, **[M9]**) and is shown when you create a market.
Automatic screening is a best-effort aid, not a guarantee; reports and manual moderation do the rest.

## 8. Reporting and moderation

Use "Report" on any market, challenge, comment or evidence. The operator aims to respond within 24 hours and decide within 72 hours (a target, not a promise). Moderators can hide content, void and refund a market or challenge, remove a member
from a community, suspend an account, or close a community. You are told what was removed and why; the reporter's identity is not shown to the reported person. There are no formal appeals in the alpha; you can write to the operator, who may reverse a hide or suspension (not a void).

## 9. Your account and data

Your e-mail and display name are processed as described in the [privacy notice](alpha-privacy-notice.md). To get a copy of your data or to have your account erased, write to the operator **[M1]**; there is no self-service button in this alpha.
Content you created stays as a community record attributed to "Deleted member".
**Deletion with open obligations (proposal, [M6]).** Deletion waits until your open positions, challenges and disputes are settled or voided under the rules above (a void returns stakes exactly); the operator does not cancel them for you. YAP still left on your account at that point is **forfeited to an internal account and has no value**; it is not paid out or converted. This applies only to this standalone alpha, **never to any future YapChain-backed balance**.

## 10. Experimental status

Expect bugs. Backups are daily; a failure can lose up to 24 hours of activity. The operator may **pause, reset or end the alpha** (proposal, [M5]):
* **Notice:** announced in the app and by e-mail at least **30 days** before a reset or end (shorter only for security or legal reasons); a short pause (for example a ledger check or an incident) needs no notice period.
* **Export:** during the notice period you can ask the operator for a copy of your data (see section 9).
* **Balances and history:** internal YAP has no value and is **not converted, paid out or carried over**. A reset or end may set balances and history to zero; the operator may keep records as the privacy notice says. Balances are kept in normal operation, but no balance is guaranteed.
* **Scope:** this applies only to this standalone alpha, **never to any future YapChain-backed balance**.

## 11. Changes to these rules

The rules are versioned. A new version is shown to you and you must accept it to continue; **[E3]**. The operator may stop participation of anyone who breaks the rules.

## 12. Contact

**[M1]**.
