# Resolution, Disputes and Moderation

Status: **PROPOSED (M0.3)** — refines D7 for communities of 2–10 people. Outcome types follow M0.2: a valid
outcome (settled or economic void, forecasts scored) or an event void (`CANCELLED` / `INVALID`, refunds, no
scores). **Safe fallback everywhere: when no trustworthy resolution is possible, the market becomes an event void
— everyone gets their stake back and nobody is scored.**

## 1. Principles

1. Fixed before the first prediction (rules commitment C1): resolver, criteria, source of truth, ambiguity rule,
   resolve-by date, dispute window.
2. Nobody decides a dispute about a market in which they hold a position, proposed the outcome or are the subject.
3. Community admins are not presumed impartial; they are eligible reviewers only when they meet rule 2.
4. The operator does not decide outcomes. It enforces the procedure, the prohibited-topics rule (D6) and corrections
   for proven bugs or fraud (logged).
5. Every step is a log entry with evidence hashes ([verifiable markets](verifiable-markets.md)).

## 2. Roles

| Role | Who | Constraints |
|---|---|---|
| Resolver | named at creation; default = creator | If the resolver predicts or is the market subject, this is disclosed on the market and every participant may dispute; communities may forbid resolver positions (policy) |
| Reviewer | decides disputes | no position, not the resolver, not a subject; chosen in order: (1) a reviewer named in the rules, (2) an eligible admin, (3) a vote of eligible members |
| Eligible member | any member without a position, not resolver/subject | — |
| Arbiter (challenges) | optional third member both parties accept at challenge creation/acceptance | must have no position in the challenge |

## 3. Pool market procedure

```mermaid
flowchart TD
  A[Market CLOSED] --> B{Resolver proposes by resolve_by?}
  B -- no --> B2[Reminder; after grace, any eligible admin may propose]
  B2 -- still none --> V[EVENT VOID: CANCELLED, refunds, no scores]
  B -- yes --> C[PROPOSED: outcome or INVALID, evidence required, event time]
  C --> D{Dispute within window? 48 h default}
  D -- no --> F[FINAL → settle]
  D -- yes --> E{Eligible reviewer exists?}
  E -- named reviewer / eligible admin --> R[Reviewer decides: confirm / change / INVALID]
  E -- none, but ≥ 2 eligible members --> M[Vote of eligible members, simple majority, 48 h; tie → INVALID]
  E -- nobody eligible --> V
  R --> F
  M --> F
```

Details:
- **Evidence** is mandatory for every proposal (link, screenshot, note); evidence files are private to the community.
- **Ambiguous outcome:** the rules' ambiguity rule applies (resolver decides, disputable; or `INVALID` → event void).
- **Who may dispute:** any participant (has a position or a scored forecast). One open dispute per person per
  resolution; reason must cite a criterion. Disputes cost nothing (no pay-to-win) but frequent overturned disputes
  and overturned resolutions are shown on profiles.
- **Dispute window:** 48 h default (community policy 24–72 h). Settlement waits for the window.
- **One level of review.** No appeals in the MVP; the operator correction procedure exists only for bugs and proven
  fraud.
- **Resolver with a stake:** allowed only if disclosed at creation and the community policy permits it; their
  proposal is automatically flagged for confirmation by all participants (no dispute needed to require a reviewer
  if any participant objects).
- **Unavailable resolver:** reminders at resolve-by; after a grace period (proposal: 72 h) an eligible admin may
  propose; after a second grace period the market is voided.

## 4. Two-person challenges

Neither party is neutral and there may be no third person (minimum community size two, D-M8). Procedure:

1. **Mutual confirmation.** After close, either party proposes the outcome with evidence. The other party
   **confirms** or **disagrees** within the window (48 h). Silence counts as confirmation (the proposer must show
   the evidence; the UI warns the other party twice).
2. **Disagreement** →
   - if an **arbiter** was agreed when the challenge was accepted, the arbiter decides (confirm / change / INVALID);
   - otherwise, if the community has an eligible member *and both parties agree to them within 48 h*, that member
     decides;
   - otherwise → **event void** (both stakes refunded, nothing scored).
3. **Ambiguity rule** for challenges is always "INVALID → refund" unless an arbiter was named.
4. **Mutual cancellation** before close (P-2) remains available.

This makes a two-person challenge between dishonest parties end in refunds rather than in a forced outcome, which
is the safe failure mode for play money. The cost — a stubborn loser can force a void — is visible on profiles
(count of voided disagreements) and is a validation question for the alpha.

## 5. Conflicts of interest

| Situation | Rule |
|---|---|
| Creator can influence the outcome | declared at creation; shown on the market |
| Market subject (a member, D6) | must consent; may not resolve or review; may predict only if the community allows and it is labelled |
| Resolver predicts | disclosed; community may forbid; triggers confirmation rule (§3) |
| Admin is a participant | ineligible as reviewer for that market |
| Insider knowledge | disclosure toggle ("I have inside knowledge"), shown on the prediction in Open markets; not enforced |
| Personal challenges (self as subject) | allowed as challenges with an accepted arbiter, or as markets excluded from the skill board (M0.1) |

## 6. Moderation and prohibited content

- **Prohibited regardless of consent (D6):** sensitive, humiliating and harmful personal topics (proposed list in
  [product risks §8](../product/product-risks.md#8-harassment-and-sensitive-personal-markets)). Creation-time checks
  block the obvious cases; reports catch the rest.
- **Removal of a prohibited market:** operator or admin action → market cancelled as an event void (refunds, no
  scores), content hidden, the log keeps only the hashes and a moderation entry.
- **Reports:** any member; admins handle community rules; the operator handles prohibited topics and abuse.
  Target handling time in the alpha: < 24 h.
- **Admins misusing power** (e.g. cancelling markets they are losing): admins with a position cannot cancel or
  review that market; every admin action is in the log and visible to members.

## 7. Defaults proposed for the MVP (D7)

| Parameter | Default |
|---|---|
| Resolver | creator, disclosed if predicting; community may forbid resolver positions |
| Dispute window | 48 h (community range 24–72 h) |
| Reviewer order | named reviewer → eligible admin → eligible-member vote → event void |
| Challenge disagreement | arbiter if agreed → jointly accepted member → event void |
| Unavailable resolver | grace 72 h → eligible admin proposes → grace 72 h → event void |
| Appeals | none (operator correction only for bugs or proven fraud) |
