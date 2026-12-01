# Privacy Model

Status: **PROPOSED (M0.3)**. Three market visibility modes (D8). **Open** and **interface-level Anonymous** are
MVP candidates; **Blind** and any cryptographic privacy are future candidates. None of the MVP modes is
cryptographic anonymity: the operator always knows who predicted what.

## 1. Baseline facts

- The operator runs the ledger and settlement and must credit the right account; it therefore knows every
  prediction's owner in every mode.
- Under the recommended H1 path nothing per prediction touches YapChain. Under I1/I4 every stake is a public,
  linkable transfer ([chain integration §3](chain-integration.md#3-evaluation)) and Anonymous mode would be
  meaningless toward chain observers.
- Communities are small (2–10). Aggregates over 2–3 people reveal individuals by subtraction.
- Nothing private is published on chain: no market text, member names, identities or personal topics — only
  salted hashes and roots ([verifiable markets](verifiable-markets.md)).

## 2. Modes

| | **Open** (MVP) | **Anonymous** (MVP candidate, interface-level) | **Blind** (future) |
|---|---|---|---|
| Before close, members see | who predicted, side, stake, probability (if shared), reasons | aggregates only: pool % per side, number of predictors (rounded), community probability; no names, no per-person rows | that a market exists; own prediction; at most the count of predictors |
| After close / at settlement | everything | aggregates; own result; per-market pseudonyms on comments | per-mode reveal at close (Open-Blind: names; Anonymous-Blind: aggregates) |
| Comments | named | per-market pseudonym ("Participant 3") | hidden until close |
| Mechanism compatibility | pool, challenge | pool only, with rules below | pool (totals hidden until close; D-M2 default is visible totals, so Blind is an explicit option) |
| Two-person challenges | always named between the two parties (a challenge *is* a named counterparty); visible to the community as Open or as "a challenge between two members" | — | — |

### 2.1 Rules for interface-level Anonymous markets

1. **Eligibility:** only in communities with ≥ 4 members, so that at least 3 people could be predictors other than the
   viewer.
2. **Minimum set before showing aggregates:** pool percentages and community probability are shown only once ≥ 3
   distinct members have predicted; before that "too few predictions to show".
3. **Coarsening:** counts shown as ranges (3–4, 5–9, 10+); percentages rounded to 5 %.
4. **Batching against timing attacks:** aggregates update at most every 30 minutes (and at close), not per
   prediction, so "Dmitri just told us he bet; the pool moved by 50" is harder.
5. **No per-market reputation leaks:** the economic leaderboard shows season totals only; per-market results from
   Anonymous markets are visible only to the participant. Brier scores count toward the skill board only as part
   of season averages over ≥ 10 forecasts (P-4).
6. **Resolver and conflicts:** eligibility checks (the resolver may not predict) are done by the system without
   showing the resolver who predicted.
7. **Moderation:** admins see reported content and a per-market pseudonym. Identity reveal is an operator action
   under a written abuse policy, logged as an audit event, and the user is told. This is a deliberate limit of
   interface-level anonymity.
8. **Settlement output** shows each member only their own payout plus aggregates.

## 3. Who can learn what

Legend: ● learns · ◐ can infer with effort or collusion · ○ cannot (by design, not cryptography, unless noted).

| Observer | Open | Anonymous (interface) | Blind (operator-hidden) | Notes |
|---|---|---|---|---|
| Other members | ● identities, sides, stakes | ◐ by subtraction when few predict, by timing, by writing style in comments | ○ until close | rules 2–4 reduce, not remove, inference |
| Community admins | ● | ◐ same as members; ● identity only via operator reveal under abuse policy | ○ until close | admins are not trusted to be impartial |
| Market creator | ● | ◐ as members | ○ until close | — |
| Resolver | ● | ○ identities of predictors (system-enforced) | ○ | evidence and outcome only |
| YapBet operator | ● | ● | ● | interface privacy only |
| Blockchain observers (H1) | ○ predictions; ● deposits/withdrawals between a user address and the reserve; ● daily anchor txs | same | same | under I1/I4: ● every stake, amount, time and address |
| Colluding participants | ● | ◐ k−1 colluders learn the remaining member's prediction exactly when only k predicted; partial otherwise | ○ until close, then as the reveal mode | the fundamental small-set limit |
| Server compromise | ● all | ● all | ● all | see [threat model](threat-model.md) |

## 4. Identifiers

| Identifier | Construction (conceptual) | Purpose |
|---|---|---|
| `user_id` | random UUID, internal only | everything server-side |
| Community-scoped member id | `HMAC(server_key, community_id ‖ user_id)` | used in exports and the evidence log instead of user_id, so logs of two communities cannot be joined by members |
| Per-market pseudonym | `HMAC(server_key, market_id ‖ user_id)` → "Participant n" | Anonymous-market comments and receipts |
| Commitment leaf id | per-market pseudonym + random salt | lets a member prove inclusion of their own prediction without revealing others' |

HMAC with a server key is a standard construction, not new cryptography; it hides linkage from *members*, not
from the operator.

## 5. Research candidates (not MVP)

| Technique | What it would add | Why not now | Reference |
|---|---|---|---|
| Commit–reveal predictions | Blind markets where even the operator cannot read predictions until reveal | The operator must still escrow stakes per person; non-revealers need a rule; adds UX steps | standard salted hash commitments |
| Blind signatures (RSA blind signatures) | Unlinkable one-time tokens ("this member may predict once") | Does not hide stake ownership in a ledger the operator settles | RFC 9474 |
| Privacy Pass | Standardised anonymous rate-limit/eligibility tokens | Same: eligibility, not settlement | RFC 9576, RFC 9577, RFC 9578 |
| Anonymous credentials (e.g. BBS signatures) | Prove membership attributes selectively | Library maturity, key management, still needs anonymous settlement | IRTF CFRG BBS signatures draft |
| ZK membership proofs + nullifiers (e.g. Semaphore) | Prove "a member of group G, once per market" without identity | Payouts must reach the right person without linking; anonymous payout is unsolved for a custodial ledger; heavy client cryptography | Semaphore protocol documentation (PSE) |
| Mixing/anonymous payouts on chain | Hide stake ownership from chain observers under I1/I4 | Not supported by YapChain; would need new operations | — |

Reliable conclusion: in a custodial, operator-settled design the operator can always link predictions to
payouts. Cryptographic anonymity **from the operator** would require anonymous settlement, which is a research
problem out of proportion to a play-money product. Cryptographic anonymity **from other members** is already
mostly achieved by interface rules plus a trustworthy operator; the residual risk is inference in small sets,
which no cryptography fixes (§3, colluding participants).

## 6. Metadata and timing

- Notification timing ("X predicted") is never sent in Anonymous/Blind markets.
- Digest emails summarise per mode; Anonymous markets appear as aggregates.
- Server logs retain IP addresses for ≤ 14 days, hashed thereafter (proposal); no third-party analytics.
- Anchors are daily batches of all communities, so a chain observer cannot see per-market activity timing.

## 7. MVP recommendation

- Ship **Open** as the default and **Anonymous (interface-level)** as a per-market option in communities with ≥ 4
  members, with rules §2.1. Copy says "names hidden from other members; YapBet can see them".
- Defer **Blind**; it can be added without cryptography as operator-hidden totals when users ask for it.
- Never use the words "anonymous" or "private" for anything visible on chain.
