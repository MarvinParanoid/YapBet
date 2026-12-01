# User Journeys (conceptual)

Status: **DRAFT (M0.1, revised after review)**. Conceptual flows, not specifications.

- **Currency.** The journeys say "YAP" for the eventual product. In the prototype and closed alpha (D4,
  approved) every YAP amount reads **points**: points are not YAP, and the product never promises conversion,
  redemption or future value.
- **Chain integration is undecided** (D3, deferred to M0.3; see
  [chain integration concepts](../architecture/chain-integration-concepts.md)). Each journey's **Chain** row
  describes the alpha (I0: no chain, operator-signed receipts and an append-only signed log) and notes how I2
  (backed custodial ledger) or I4 (embedded wallet with user-held keys) would differ.
- Where a step depends on the undecided economic mechanism (M0.2), the journey says "stake" and "payout"
  without fixing how prices or pools work.

Personas from [vision §6](vision.md#6-who-it-is-for): **Olya** (organiser), **Dmitri** (sceptic, no
crypto experience), **Sam** (forecaster), **Kim** (lurker).

Every journey lists a **Chain** row: what, if anything, touches YapChain. The goal is that the user never
has to think about it; under I4 that requires a one-time recovery setup (J1).

---

## J1. First-time user invited into a private community

**Trigger.** Olya posts an invite link in the team chat: "Bet on whether the Q3 release ships on time".
Dmitri clicks it on his phone.

1. **Landing (no account).** The link opens a preview of the *specific market* that was shared, not a
   generic homepage: the question, the current split ("Olya 70 % yes · 4 people predicted"), close time,
   resolver. One button: **Join "Platform Team" to predict**.
2. **Identity.** Sign in with a method the community allows (proposed: email magic link, or Telegram/Discord
   login when the invite came from there). No password, no wallet, no seed phrase.
3. **Display name and visibility.** Prefilled from the login; the user can change it. One plain sentence:
   "Members of Platform Team will see your name and your predictions."
4. **House rules (one screen).** The community's 3–5 rules, written by the organiser, plus YapBet's fixed
   rules: *play money, no cash value, no prizes; no markets about members' health, private life or
   employment without their consent*. Checkbox: "I understand".
5. **Starting balance.** Alpha wording: "You have 1 000 points to predict with. Points are play money: they
   cannot be bought, sold or exchanged for anything." Later, with YAP: "You have 1 000 YAP to predict with.
   YAP here is play money; it cannot be bought or sold." (Amount and source are M0.2 decisions.) A small "What is YAP?" link explains YapChain in three
   sentences and is skippable.
6. **Back to the market** that brought them, with the prediction flow open (→ J3).

**Chain.** Alpha (I0): none; the starting points are a ledger entry. I2: an internal entry backed by the
reserve; no address for Dmitri. I4: the app creates a key on Dmitri's device; before his balance passes a
threshold he is asked to set up recovery (e.g. an encrypted backup), with a plain warning that a lost,
unbacked key means a lost balance. The operator must fund his new on-chain account (≥ 1.001 YAP in fees and
surcharge).

**Edge cases.** Expired or revoked invite → "Ask Olya for a new link"; the market preview is still not
shown to non-members of a private community. User already belongs to another community → same account,
community switcher. User declines house rules → can read nothing, account not created.

**Design notes.** Target: shared link → first prediction in **under 60 seconds and ≤ 5 taps** after login.
The words *wallet, address, gas, token, blockchain* do not appear in this journey.

---

## J2. Creating a market from a disagreement in a chat

**Trigger.** In the team chat Sam says "No way the migration is done before the 15th." Olya replies
"Bet?".

1. **Entry points.** (a) "New market" in the app; (b) later, a chat command such as `/yapbet` in
   Telegram/Discord (see feature inventory); (c) "Turn into a market" from a template.
2. **The claim.** One field: *What will happen?* Placeholder: "The DB migration is complete before
   15 Dec 23:59 (Europe/Berlin)". Under it, an assistant checklist highlights vague words ("soon",
   "done", "a lot") and missing pieces (date, time zone, source).
3. **Type.** Yes/No by default; multiple choice and number/date are secondary options.
4. **Resolution criteria.** *How will we know?* — source of truth (e.g. "status of ticket OPS-123 is
   Done"), what counts as YES, what counts as NO, and **what happens if it is ambiguous** (default:
   resolver decides, disputable; or cancel and refund).
5. **Resolver.** Defaults to the creator. The form warns when the creator is also likely to predict and
   suggests choosing another member or "community vote". Conflict-of-interest declaration: "I can
   influence this outcome" (yes/no) — shown on the market.
6. **Timing.** Close time (no more predictions) and resolve-by date. Validation: close ≤ event time.
7. **About a person?** If the claim falls into a prohibited personal category (health, relationships,
   humiliation, …) the form blocks it — consent cannot unlock it. Otherwise, if the claim names a member,
   the market is held pending until that member approves or declines (D6, approved; risks §8).
8. **Preview** exactly as others will see it, including "Rules locked when the first prediction is
   placed". **Publish.**
9. **Share.** Copy link / share card for the chat the disagreement came from. Sam and Olya are prompted
   to place their own predictions first (they started it).

**Chain.** Alpha: the rules are added to the signed, append-only log; the market page shows "Rules
recorded 14:02" with a verify link. If D3 adds public anchoring, a salted hash of the log head is anchored
periodically. Either way this shows the rules were not edited later — not that they are clear or fair.

**Edge cases.** Rule edits after the first prediction → only clarifications that are appended and
timestamped, never silent rewrites; material changes require cancel-and-recreate. Duplicate market already
exists → suggest joining it. Market that cannot resolve before the community's maximum horizon → blocked.

---

## J3. Placing a prediction

1. **Market page.** Question, criteria (collapsed but one tap away), current community estimate, who
   predicted what (if the community shows names), close time, resolver.
2. **Choose a side.** Two large buttons: **Yes** / **No** (or the outcome list).
3. **Amount.** Preset chips (e.g. 10 / 50 / 100 YAP) and a field. Upper limit per market set by the
   community (default proposal: ≤ 10 % of the user's balance, to protect the game, not to encourage it).
4. **Clear consequences, in plain words.** "If YES: you get about 160 YAP back. If NO: you lose 100 YAP."
   (Exact wording depends on M0.2 mechanism; the principle is outcome-in-YAP, not odds notation.)
5. **Optional reason.** "Why?" free text, public in the community; encouraged, not required.
6. **Optional probability.** Forecasters can record "I think 65 %" for calibration, independent of stake
   (feature: reputation and calibration).
7. **Confirm.** Single confirm; the prediction is instant.
8. **Receipt** (→ J8): an operator-signed receipt is available immediately.

**Chain.** Alpha and I2: none per prediction. I4: the stake is a `Transfer` signed on the device to the
operator escrow and is public (address, amount, time); the prediction shows "pending" until executed —
usually seconds on a healthy network, but with no guaranteed time — and the stake can expire if not
executed within the validity window.

**Edge cases.** Market closed between opening the page and confirming → clear message, nothing charged.
Insufficient balance → show balance, no "top up" upsell. Resolver or a member who declared they can
influence the outcome tries to predict → blocked or labelled, by community policy (risks §6).

---

## J4. Following a market

1. **Follow** is automatic for markets the user predicted on or created; manual for others.
2. **Notifications** (all off-switchable, digest-first by default): market closes in 24 h (only if the user
   follows it and has not predicted), market resolved, dispute opened, resolver asked a clarification,
   someone replied to your comment.
3. **Market timeline.** Creation, rule clarifications, notable shifts in the community estimate, comments,
   close, resolution, dispute, payouts — one ordered list.
4. **Updating a position.** Allowed until close (mechanism-dependent: sell back, add, or "change my
   forecast" for probability-only markets).

**Design notes.** No price-movement push alerts ("YES jumped 20 %!") — they encourage compulsive checking
and add little for a 10-person market.

---

## J5. Resolving a market

1. **Reminder.** At the event time the resolver gets a notification: "Time to resolve: *Migration done
   before 15 Dec?*", with the written criteria and the source of truth.
2. **Resolve screen.** Outcome buttons, a required **evidence** field (link, screenshot, short note),
   and an explicit "Ambiguous → cancel and refund" option.
3. **Proposed resolution.** The outcome is published as *proposed*; a **dispute window** opens (proposal:
   48 h, community-configurable). Payouts are pending.
4. **No dispute** → resolution becomes final, payouts are credited (→ J7).
5. **Resolver missing.** If the resolver does nothing by resolve-by + grace period, community admins are
   asked; if still nothing, the market is cancelled and stakes refunded (default, configurable).

**Chain.** Alpha: the final resolution, evidence digest and settlement are appended to the signed log;
members can recompute the settlement from the published mechanism. I2: optionally anchored. I4: payouts
and refunds are operator `Transfer`s, one per recipient, processed in nonce order.

---

## J6. Disputing an ambiguous outcome

**Trigger.** The migration finished at 23:30 on the 15th, but one table was migrated on the 16th. The
resolver says YES; Dmitri thinks NO.

1. **Dispute** button visible during the window to anyone who predicted on the market (proposal). Requires
   a reason and points to the specific criterion.
2. **Effect.** Resolution stays *proposed*; payouts stay pending; the market shows "Disputed".
3. **Who decides** (community setting; proposal for the MVP):
   - default: community admins other than the resolver; if the resolver is the only admin, a vote of
     members who did **not** predict on the market;
   - possible outcomes: confirm, change outcome, or cancel and refund.
4. **Record.** The decision, who made it and the reason are added to the market timeline and anchored.
5. **Learning.** The original criteria remain visible next to the final ruling; the creator is offered to
   save a clarified version as a template.

**Abuse limits.** A dispute costs nothing in YAP (to avoid pay-to-win) but each member has a limited number
of open disputes; repeated frivolous disputes are visible on the profile (reputation, not punishment).

---

## J7. Receiving a payout

1. **Notification** (or weekly digest line): "Migration market resolved YES. You won 160 YAP."
2. **Balance** updates in the app immediately after finalisation.
3. **Result card** shows stake, outcome, payout, and the calibration effect if a probability was recorded.
4. **Optional withdrawal** (I2 only, after SDK and YapWallet exist; not in the alpha — points cannot be
   withdrawn): "Move YAP to my YapWallet" → paste or scan a `tyap1…` address → confirm. Shows: network fee,
   first-time account surcharge (1 YAP), *pending* until executed, then a YapScan link. Explains that
   transfers are public and that the address can be linked to the user by anyone who knows both.

**Chain.** Alpha: none. I2: only on withdrawal (a `Transfer` from the reserve); payouts are ledger
entries. I4: the payout is itself an on-chain `Transfer` into the user's own account.

---

## J8. Sharing a prediction receipt

1. **Receipt** from the prediction or the result card: question, side, stake, time, (optional) the user's
   probability, and — after resolution — the outcome.
2. **Audience control.** "Share inside Platform Team" (default) vs "Public image" (redacted by default:
   community name, other members and amounts hidden unless the user opts in).
3. **Formats.** Image card for chats; a link that shows the same receipt to community members only; a
   "verify" view that shows the anchor transaction and the inclusion check result.
4. **Wording.** Receipts brag about being *right early*, not about winning money: "Called it on 2 Dec at
   40 %."

**Privacy note.** A public receipt reveals that the user belongs to the community and what they believed.
The share sheet says so before export.

---

## J9. Returning to check weekly results

1. **Weekly digest** (email or chat bot, opt-in per channel): markets resolved this week and who called
   them; markets closing next week; one "most contested" market; the user's own week (predictions, net YAP,
   calibration trend). No red badges or countdowns.
2. **In-app week view.** Same content, plus season standings.
3. **Season end** (proposal: quarter). Standings frozen and archived; balances are *not* reset unless the
   community chooses so (M0.2 decides how seasons interact with balances).

**Design notes.** The digest is the primary retention mechanism. It must be readable without opening the
app and must never use loss-chasing language ("win it back!").

---

## J10. Creating a new community

1. **Start.** "Create a community" → name, short description, avatar.
2. **Kind.** *Private* (invite only; default) or *Listed* (visible in a directory, join on request) — the
   latter is a later-stage feature.
3. **Rules.** Choose from a short template set (work team, friends, hobby), then edit. YapBet's fixed rules
   are always appended and cannot be removed.
4. **Policies (with safe defaults).** Who can create markets (all members / admins); default dispute window;
   whether members' names are shown on predictions; maximum stake per market; maximum market horizon;
   whether markets about members are allowed at all.
5. **Invite.** Link with expiry and max uses; optional Telegram/Discord/Teams connection.
6. **First market.** A guided "starter market" from a template so the feed is not empty on day one
   (cold-start, risks §1).

**Chain.** None in the alpha (the community rules go into the signed log). Later, at most a salted hash.

**Edge cases.** Community admin leaves → transfer ownership required; community deletion → open markets
cancelled and refunded, history retained for members for a fixed period (decision D9).
