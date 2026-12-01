# Privacy Model

Status: **PROPOSED (M0.3; terminology revised at M0.3 acceptance, 2026-12-01)**. Three market visibility modes
(D8). **Open** and **Hidden Identity** (interface-level identity hiding) are MVP candidates; **Blind** and any
cryptographic privacy are future candidates. None of the MVP modes is anonymity: the operator always knows who
predicted what, and other members can often infer it in small groups (§3.1).

**Terminology.** M0.1–M0.3 called the second mode "Anonymous". That word over-promises: the mode hides names in
the interface; it does not make predictions unattributable. It is renamed **Hidden Identity** in all user-facing
copy and in living documents. "Anonymous" is reserved for properties that actually hold against a stated
adversary, and is never used for anything visible on chain.

## 1. Baseline facts

- The operator runs the ledger and settlement and must credit the right account; it therefore knows every
  prediction's owner in every mode.
- Under the recommended H1 path nothing per prediction touches YapChain. Under I1/I4 every stake is a public,
  linkable transfer ([chain integration §3](chain-integration.md#3-evaluation)) and Hidden Identity mode would be
  meaningless toward chain observers.
- Communities are small (2–10). Aggregates over 2–3 people reveal individuals by subtraction.
- Nothing private is published on chain: no market text, member names, identities or personal topics — only
  salted hashes and roots ([verifiable markets](verifiable-markets.md)).

## 2. Modes

| | **Open** (MVP) | **Hidden Identity** (MVP candidate, interface-level) | **Blind** (future) |
|---|---|---|---|
| Before close, members see | who predicted, side, stake, probability (if shared), reasons | aggregates only: pool % per side, number of predictors (rounded), community probability; no names, no per-person rows | that a market exists; own prediction; at most the count of predictors |
| After close / at settlement | everything | aggregates; own result; per-market pseudonyms on comments | per-mode reveal at close (Open-Blind: names; Hidden-Identity-Blind: aggregates) |
| Comments | named | per-market pseudonym ("Participant 3") | hidden until close |
| Mechanism compatibility | pool, challenge | pool only, with rules below | pool (totals hidden until close; D-M2 default is visible totals, so Blind is an explicit option) |
| Two-person challenges | always named between the two parties (a challenge *is* a named counterparty); visible to the community as Open or as "a challenge between two members" | — | — |

### 2.1 Rules for Hidden Identity markets

1. **Eligibility:** only in communities with ≥ 4 members, so that at least 3 people could be predictors other than the
   viewer.
2. **Minimum set before showing aggregates:** pool percentages and community probability are shown only once ≥ 3
   distinct members have predicted; before that "too few predictions to show". This is a display threshold,
   **not** an anonymity guarantee (§3.1).
3. **Coarsening:** counts shown as ranges (3–4, 5–9, 10+); percentages rounded to 5 %.
4. **Batching against timing attacks:** aggregates update at most every 30 minutes (and at close), not per
   prediction, so "Dmitri just told us he bet; the pool moved by 50" is harder.
5. **No per-market reputation leaks:** the economic leaderboard shows season totals only; per-market results from
   Hidden Identity markets are visible only to the participant. Brier scores count toward the skill board only as part
   of season averages over ≥ 10 forecasts (P-4).
6. **Resolver and conflicts:** eligibility checks (the resolver may not predict) are done by the system without
   showing the resolver who predicted.
7. **Moderation:** admins see reported content and a per-market pseudonym. Identity reveal is an operator action
   under a written abuse policy, logged as an audit event, and the user is told. This is a deliberate limit of
   interface-level anonymity.
8. **Settlement output** shows each member only their own payout plus aggregates.

## 3. Who can learn what

Legend: ● learns · ◐ can infer with effort or collusion · ○ cannot (by design, not cryptography, unless noted).

| Observer | Open | Hidden Identity (interface) | Blind (operator-hidden) | Notes |
|---|---|---|---|---|
| Other members | ● identities, sides, stakes | ◐ by subtraction when few predict, by timing, by writing style in comments | ○ until close | rules 2–4 reduce, not remove, inference |
| Community admins | ● | ◐ same as members; ● identity only via operator reveal under abuse policy | ○ until close | admins are not trusted to be impartial |
| Market creator | ● | ◐ as members | ○ until close | — |
| Resolver | ● | ○ identities of predictors (system-enforced) | ○ | evidence and outcome only |
| YapBet operator | ● | ● | ● | interface privacy only |
| Blockchain observers (H1) | ○ predictions; ● deposits/withdrawals between a user address and the reserve; ● daily anchor txs | same | same | under I1/I4: ● every stake, amount, time and address |
| Colluding participants | ● | ◐ k−1 colluders learn the remaining member's prediction exactly when only k predicted; partial otherwise | ○ until close, then as the reveal mode | the fundamental small-set limit |
| Server compromise | ● all | ● all | ● all | see [threat model](threat-model.md) |

### 3.1 Inference risks in Hidden Identity mode

Hidden Identity is a **display rule**, not anonymity. A minimum of three predictors before aggregates are shown
does **not** guarantee that any prediction stays unattributable. Known ways members can still learn who
predicted what:

| Risk | Example | What the rules do | What remains |
|---|---|---|---|
| **Small-group inference** | 4 members, 3 predicted; the viewer is one of them and knows a second; the third member's side follows from the pool split | thresholds, coarsening, batching | in groups of 4–6 most aggregates narrow identities to one or two people; members who did *not* predict are visible by elimination when the count equals "everyone else" |
| **Collusion** | k − 1 of k predictors share their own predictions with each other | none can stop it | the remaining predictor's side and stake are learned **exactly**; with rounding, approximately |
| **Aggregate differencing over time** | the viewer notes the pool at 12:00 and 12:30 and knows only Dmitri was online | 30-minute batching; no "X predicted" notifications | one-person changes within a batch are still exposed when activity is low; batching reduces resolution, not exposure |
| **Differencing across markets** | the same few people predict in similar markets; rounded totals across markets reveal a consistent pattern | per-market pseudonyms; no per-market results on boards | patterns across many markets accumulate |
| **Membership changes** | aggregates before and after a member joins or leaves | none specific (proposal: freeze displayed aggregates at close) | the difference reveals that member's position if they predicted around the change |
| **Settlement and balances** | a member's community balance changes after a Hidden Identity market settles; leaderboards update | season-total boards only; per-market results private | totals over a few markets still narrow outcomes for active members |
| **Behaviour and side channels** | writing style in pseudonymous comments; talking about it in the group chat; "I'm in" reactions | per-market pseudonyms | social disclosure is outside the product's control |
| **Admins and the operator** | an admin receives an abuse report; the operator reads the database | identity reveal only under the abuse policy, logged | the operator always knows (§1) |

Consequences for the product:
- The mode's name and copy never promise anonymity. Approved wording direction: **"Hidden Identity — other
  members see totals, not names. In small groups people may still guess. YapBet can see who predicted."**
- Thresholds are tuned for *plausible deniability in typical cases*, not for a guarantee; they are UX
  parameters, validated in M0.4/M1.1, not privacy proofs.
- Formal techniques (k-anonymity thresholds, differential-privacy noise on aggregates) were considered; at 2–10
  people any noise large enough to hide one person makes the pool display useless, and collusion defeats them
  anyway. Not proposed.

## 4. Identifiers

| Identifier | Construction (conceptual) | Purpose |
|---|---|---|
| `user_id` | random UUID, internal only | everything server-side |
| Community-scoped member id | `HMAC(server_key, community_id ‖ user_id)` | used in exports and the evidence log instead of user_id, so logs of two communities cannot be joined by members |
| Per-market pseudonym | `HMAC(server_key, market_id ‖ user_id)` → "Participant n" | Hidden Identity comments and receipts |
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
problem out of proportion to a play-money product. Cryptographic anonymity **from other members** would not
add much over interface rules plus a trustworthy operator; the residual risk is inference in small sets,
which no cryptography fixes (§3, colluding participants).

## 6. Metadata and timing

- Notification timing ("X predicted") is never sent in Hidden Identity/Blind markets.
- Digest emails summarise per mode; Hidden Identity markets appear as aggregates.
- Server logs retain IP addresses for ≤ 14 days, hashed thereafter (proposal); no third-party analytics.
- Anchors are daily batches of all communities, so a chain observer cannot see per-market activity timing.

## 7. MVP recommendation

- Ship **Open** as the default and **Hidden Identity** as a per-market option in communities with ≥ 4 members,
  with rules §2.1. Copy says "names hidden from other members; in small groups people may still guess; YapBet can
  see them" (§3.1).
- Defer **Blind**; it can be added without cryptography as operator-hidden totals when users ask for it.
- Never use the words "anonymous" or "private" for anything visible on chain.
