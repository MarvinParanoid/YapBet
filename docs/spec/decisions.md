# MVP Decisions (M0.5.1, YapChain-first)

Status: **PROPOSED for owner decision (M0.5.1, 2026-12-02)**. Every decision the YapChain-first MVP still depends on,
written out in full. The specification follows the **recommended choice**; nothing is approved until the owner
says so. "Blocks implementation" = M1 work cannot start or finish the affected part without it; "blocks alpha" =
real users cannot be admitted without it. The canonical register is
[docs/product/decision-register.md](../product/decision-register.md). Architecture:
[YapChain-first](../architecture/yapchain-first.md); dependencies: [ecosystem dependencies](../plans/ecosystem-dependencies.md).

## 0. Already decided by the owner (2026-12-02), recorded here for completeness

YapChain is mandatory; native YAP is the only production currency; the first closed alpha uses real testnet YAP;
mock points only for demos, isolated development and tests; no points economy, no points-to-YAP migration, no YapBet
token, no community currencies; users can withdraw to independently controlled wallets; no fiat conversion,
purchases, redemption or real-value prizes; legal blockers stay open. This **supersedes** D2 (points-only MVP), D4
(prototype and alpha before the SDK on points), D27 (YAP vs points communities — obsolete), M0.5 D24/D35 and the S0
stage. D20 and D21 were deferred to blockchain integration; D20 now needs an alpha answer (below), D21 stays deferred.

## 1. Architecture and YAP economy

### D3′ — Integration model for the first testnet alpha
- **Question:** Which integration model does the first testnet alpha use: A (reserve-backed YAP ledger with
  self-custody exit), B (wallet-native stakes and payouts) or a hybrid?
- **Recommended:** **Model A** with user-signed deposits, withdrawals to user wallets at any time, faucet-funded
  grants, a public reserve, signed reserve reports and daily log anchors; auto-sweep of winnings (C2) later.
- **Alternatives:** B (every stake a user-signed transfer to an operator escrow address); C3 (B for challenges, A for
  pools); C1 (a deposit per stake).
- **Consequences:** YapBet is custodial for deposited YAP and open stakes (as B is for open stakes); names-hidden
  markets stay meaningful toward chain observers; stakes and settlement are instant and free; no browser signing is
  needed. B would publish every stake and needs a signer that does not exist.
- **Blocks implementation:** yes (ledger, gateway, API). **Blocks alpha:** yes.

### D20 — Source of YAP for grants and the operator fee float (alpha)
- **Question:** Where does the YAP for welcome grants, anchor fees and YapBet address creation come from in the
  testnet alpha?
- **Recommended:** the testnet faucet allocation (genesis faucet account now; YapLab faucet service later),
  transferred on chain into YapBet's reserve and booked as operator equity (`grant_budget`) and `operator_fees`.
  Mainnet sourcing stays open.
- **Alternatives:** owner's own testnet YAP; a YapChain Treasury grant (needs governance, YapChain M4); no grants
  (deposits only).
- **Consequences:** YapBet never issues YAP; grants are real reserve-backed testnet YAP; depends on the faucet holder
  (owner) moving funds.
- **Blocks implementation:** no (adapter/localnet). **Blocks alpha:** yes.

### D24 — Balance scope
- **Question:** Are YAP balances per user or per user per community?
- **Recommended:** **one YAP balance per user** across communities; community statistics and reputation stay per
  community.
- **Alternatives:** per-community sub-balances funded by explicit internal moves.
- **Consequences:** no cross-community double spending (one locked balance); joining a community never creates or
  moves YAP; a member's losses in one group reduce what they can stake in another.
- **Blocks implementation:** yes (ledger). **Blocks alpha:** yes.

### D35 — Welcome grants and replenishment
- **Question:** How do users with no YAP start, and is there any replenishment?
- **Recommended:** a **welcome grant of 100 YAP once per user** who joined by invitation (not per community);
  alpha grant budget 10 000 YAP; ≤ 20 grants per inviter; a daily grant cap; grants are ordinary withdrawable YAP;
  no further automatic replenishment (more YAP comes from the faucet to the user's wallet, then a deposit).
- **Alternatives:** grants per community; non-withdrawable grants (would create a second class of YAP); no grants;
  periodic top-ups.
- **Consequences:** members can play before owning a wallet; the grant budget is a sybil target (invite-only,
  email-verified, caps); transferable testnet YAP may matter legally (L2, L12).
- **Blocks implementation:** no. **Blocks alpha:** yes (amounts and caps).

### D47 — Zero-stake forecasts
- **Question:** May members record a probability forecast without staking YAP?
- **Recommended:** **yes**: a zero-stake forecast is scored on the forecasting board like any forecast; the
  forecaster is not a participant for disputes or votes and has no economic effect.
- **Alternatives:** forecasts only with a stake (M0.5).
- **Consequences:** members without YAP can take part; more scored forecasts; one more transition (P3) and leaf type.
  Changes reputation, not the M0.2 market mechanisms.
- **Blocks implementation:** no. **Blocks alpha:** no.

### D48 — Chain gateway implementation
- **Question:** How does YapBet sign and submit YapChain transactions without duplicating protocol code?
- **Recommended:** a separate gateway process; **phase 1 uses the YapChain CLI** (offline signing with explicit
  nonce/fee/expiry, `send`, `tx`, queries) as its signing and serialization bridge; phase 2 replaces it with a C++
  service on the M2.8.5 SDK; no Python re-implementation of YCS or signing.
- **Alternatives:** Python binding to the SDK (not planned in YapChain); Python re-implementation (rejected).
- **Consequences:** depends on a stable CLI `--json` contract (proposal X2); a subprocess per operation (fine at
  alpha volumes; measured in M1).
- **Blocks implementation:** yes (gateway). **Blocks alpha:** yes.

### D49 — Wallet required for the alpha
- **Question:** Which wallet must alpha members use to deposit and withdraw?
- **Recommended:** **a minimal YapWallet** (capability set in [dependencies §2](../plans/ecosystem-dependencies.md#2-minimum-wallet-and-explorer-capabilities-for-yapbet))
  for non-technical cohorts; the YapChain CLI is acceptable for the E2E slice and technical testers; members who
  never withdraw can play with the grant alone.
- **Alternatives:** CLI only; wait for a full YapWallet; browser wallet in YapBet (excluded: app-held keys).
- **Consequences:** alpha timing depends on YapWallet M2.10 (minimal scope) unless the owner accepts CLI-only.
- **Blocks implementation:** no. **Blocks alpha:** yes.

### D50 — Alpha network
- **Question:** Which YapChain network does the alpha run on?
- **Recommended:** a **closed testnet** with ≥ 4 validators (owner-operated acceptable), published chain_id and
  genesis, a wallet RPC endpoint and a stated reset policy (YapChain M5, proposal X3); YapBet runs its own full node
  on it.
- **Alternatives:** a single-host localnet exposed to users (not a real network for acceptance); waiting for a
  multi-operator testnet.
- **Consequences:** alpha acceptance waits for the network; a testnet reset would wipe on-chain balances — the reset
  policy must say how YapBet balances are handled (proposal: announce, pause, settle, let members withdraw first).
- **Blocks implementation:** no (localnet). **Blocks alpha:** yes.

### D51 — Reserve topology and limits
- **Question:** How is the reserve structured and limited?
- **Recommended:** hot reserve (cap 5 000 YAP), cold reserve (key offline, manual top-ups), anchor address (small
  float); withdrawal limits 1 000 YAP per user per day; auto-approval up to 100 YAP per withdrawal, staff review above;
  a second independent node confirms deposits above 500 YAP.
- **Alternatives:** single hot address; no staff review.
- **Consequences:** bounds theft of the hot key to the cap; large withdrawals wait for review or top-ups.
- **Blocks implementation:** no (configuration). **Blocks alpha:** yes.

### D25′ — Withdrawal fees
- **Question:** Who pays withdrawal network fees, including the 1 YAP account-creation surcharge?
- **Recommended:** deducted from the withdrawal (0.001 YAP, + 1 YAP if the address does not exist on chain at
  signing), shown before confirmation; rejected if the net would be < 1 yip.
- **Alternatives:** operator pays from `operator_fees`; operator pays only the ordinary fee.
- **Consequences:** a new wallet's first withdrawal is 1 YAP more expensive (members can avoid it by receiving faucet
  YAP first).
- **Blocks implementation:** no. **Blocks alpha:** yes.

### D53 — Withdrawal addresses
- **Question:** How do members prove a withdrawal address is theirs?
- **Recommended:** an address becomes **verified** when a deposit from it arrives; unverified addresses can be used
  after step-up re-authentication and a 24 h cooling-off; address changes notify the member by email.
- **Alternatives:** message signing (does not exist in YapChain); no verification.
- **Consequences:** protects against account takeover redirecting funds; first-time users wait 24 h unless they
  deposit first.
- **Blocks implementation:** no. **Blocks alpha:** yes.

### D54 — Deposit attribution
- **Question:** How are deposits attributed and what happens to unattributable ones?
- **Recommended:** a random, rotatable per-member deposit code in the memo; fallback: sender = the member's verified
  address (if unique); otherwise suspense, returned to the sender on request (fee deducted) or attributed by staff
  after proof of control.
- **Alternatives:** one deposit address per member (each costs 1 YAP to create and adds keys); invoices with exact
  amounts.
- **Consequences:** one reserve address; deposit codes are public on chain but unlinkable to identity without
  YapBet's data.
- **Blocks implementation:** no. **Blocks alpha:** yes.

### D26′ — Insolvency and shutdown (testnet)
- **Question:** What happens if reconciliation fails, and how does a testnet alpha end?
- **Recommended:** on any reserve-identity mismatch: freeze withdrawals and settlement, alert, publish a notice in
  every community log (`OPERATOR_NOTICE`), owner decides the remedy (top-up from operator equity first; never a
  silent haircut). Shutdown: ≥ 30 days' notice, settle or cancel open items, withdrawal window, unclaimed balances
  remain claimable while the testnet exists.
- **Alternatives:** pro-rata haircut; automatic resume after a timeout.
- **Consequences:** correctness over availability (REQ-N1).
- **Blocks implementation:** no. **Blocks alpha:** yes.

### D52 — Anchoring in the alpha
- **Question:** Which YapChain commitments does the alpha publish?
- **Recommended:** **daily periodic anchors** of all community-log heads (`Burn{1 yip}` + memo, ≈ 0.365 YAP/year +
  1 YAP once) as P1 in the alpha; critical per-market checkpoints deferred (stakes are internal, so checkpoints would
  protect ordering claims, not funds, at a per-market cost and with chain-stall coupling).
- **Alternatives:** no anchors in the alpha; checkpoints K1/K2 per market.
- **Consequences:** forks of community logs become detectable against a public reference by anyone who checks;
  nothing about truth, completeness or ordering within a day.
- **Blocks implementation:** no. **Blocks alpha:** no (P1, but planned for it).

### D55 — Reserve reports
- **Question:** What does YapBet publish about its reserve?
- **Recommended:** a daily signed report (reserve addresses and on-chain balances at a height, liability totals by
  category, a padded commitment to per-member balances; each member can fetch their own line with a proof),
  labelled "consistency report — not a proof of solvency".
- **Alternatives:** publish the reserve address only; full per-user list (privacy violation).
- **Consequences:** members can check their own inclusion; nobody can check completeness.
- **Blocks implementation:** no. **Blocks alpha:** no (P1).

### D46 — Names-hidden metadata after close (resolved proposal)
- **Question:** How are exact counts, proof depth, indices, sequence numbers and payout ordering hidden in
  names-hidden markets?
- **Recommended:** pad the prediction set to the next power of two (minimum 8) with dummy leaves; sort leaves and
  payout lines by hash; no `seq` in names-hidden leaves and receipts; the member's own payout line without
  `first_seq`; deterministic exports ([YapChain-first §6.1](../architecture/yapchain-first.md#61-d46-resolved-names-hidden-metadata)).
- **Alternatives:** accept and document the leak.
- **Consequences:** only the size bucket leaks; small-group collusion remains possible.
- **Blocks implementation:** no. **Blocks alpha:** yes (privacy).

## 2. Product rules carried over from M0.5 (still open)

### D5 — Login
- **Question:** How do members log in?
- **Recommended:** email one-time link + 8-digit code, optional passkeys, built into the app (py_webauthn); member
  sessions 14 d idle / 60 d absolute; staff 30 min / 12 h with passkey; no automated recovery. Passkeys authenticate
  to YapBet only; they never sign YapChain transactions.
- **Alternatives:** self-hosted Ory Kratos; Keycloak/Authentik/Zitadel; hosted providers; Telegram login.
- **Consequences:** login depends on email delivery (D38); withdrawals add step-up.
- **Blocks implementation:** yes (auth). **Blocks alpha:** yes.

### D6 (detail) — Prohibited categories
- **Question:** Which market and challenge topics are prohibited regardless of consent?
- **Recommended:** list X1–X16 ([auth §11](auth-and-security.md)); private non-members prohibited; public figures in
  their public role allowed.
- **Alternatives:** stricter (no markets about people); looser (only the M0.1 list).
- **Consequences:** some harmless questions are blocked or held.
- **Blocks implementation:** no. **Blocks alpha:** yes.

### D7 — Resolution and disputes
- **Question:** What are the default resolution and dispute rules?
- **Recommended:** resolver = creator; resolver positions **off** by default; dispute window 48 h (24–72);
  reviewer order named reviewer → eligible admin → eligible-member vote (tie → `INVALID`) → event void; grace
  resolve-by + 72 h (admin may propose), + 144 h → void; no appeals.
- **Alternatives:** resolver positions on by default; appeals to the operator.
- **Consequences:** every failure path ends in refunds.
- **Blocks implementation:** yes (state machine). **Blocks alpha:** yes.

### D8 — Visibility modes
- **Question:** Which visibility modes does the MVP offer?
- **Recommended:** Open and Names hidden (interface-level, server-enforced on every channel); Blind later.
- **Alternatives:** Open only.
- **Consequences:** not anonymity; the operator always knows; small-group inference remains; deposits and
  withdrawals are public on chain but not tied to markets.
- **Blocks implementation:** yes. **Blocks alpha:** yes.

### D9 — Retention and deletion
- **Question:** How long is personal data kept and how is it deleted?
- **Recommended:** the retention table in [privacy §5](privacy-requirements.md#5-data-inventory-and-retention) (raw IPs
  14 d; evidence 180 d after settlement; backups 35 d with a deletion journal; 7-day deletion grace; tombstones).
  **On-chain data (deposits, withdrawals, anchors, deposit codes in memos) cannot be deleted** and is disclosed
  before the first deposit.
- **Alternatives:** keep longer; shorter periods.
- **Consequences:** a deleted account's balance must be withdrawn or is held claimable for the retention period
  (proposal: 12 months) before the owner decides.
- **Blocks implementation:** no. **Blocks alpha:** yes (+ legal L8).

### D15 — Seasons
- **Question:** Are there leaderboard seasons, and do balances reset?
- **Recommended:** quarterly (UTC) leaderboard seasons; **balances never reset** (they are real YAP).
- **Alternatives:** monthly seasons.
- **Consequences:** none on balances.
- **Blocks implementation:** no. **Blocks alpha:** no.

### D22 — Challenge disagreements
- **Question:** How is a two-person challenge decided when the parties disagree?
- **Recommended:** arbiter (if accepted) → a member both accept within 48 h → event void; decider 72 h; no
  proposal within 14 days of close → void.
- **Alternatives:** operator decides; community vote.
- **Consequences:** a stubborn loser can force a refund (visible on profiles).
- **Blocks implementation:** yes (state machine). **Blocks alpha:** yes.

### D23 (formats) — Verification formats
- **Question:** Are the canonical formats accepted?
- **Recommended:** [canonical formats](canonical-formats.md): JCS with integer strings, tagged SHA-256, Ed25519,
  per-community hash-chained logs, RFC 9162-style sets with D46 padding, anchor, reserve-report and
  balance-statement records.
- **Alternatives:** COSE/CBOR; a Merkle-tree log with consistency proofs now.
- **Consequences:** proves what the operator signed; not truth, completeness, honesty or solvency.
- **Blocks implementation:** yes (receipts). **Blocks alpha:** yes.

### D36 — Scoring edge cases
- **Question:** Which forecasts are scored?
- **Recommended:** challenge probabilities recorded but **not scored**; a permitted resolver's forecast scored; a
  subject's forecast never scored; zero-stake forecasts scored (D47); no imputation.
- **Alternatives:** score challenges; exclude resolvers.
- **Consequences:** fewer scored forecasts from challenges.
- **Blocks implementation:** no. **Blocks alpha:** no.

### D37 — Names-hidden results on boards
- **Question:** Do names-hidden markets count on shared leaderboards?
- **Recommended:** excluded from live boards; included only in finalised season totals.
- **Alternatives:** never on shared boards.
- **Consequences:** comparing live and final boards reveals a member's season total from hidden markets (residual).
- **Blocks implementation:** no. **Blocks alpha:** no.

### D38 — Email delivery
- **Question:** How is email sent?
- **Recommended:** a transactional provider with an EU region, tracking off.
- **Alternatives:** own SMTP; a RU provider if 152-FZ requires it.
- **Consequences:** a personal-data processor (L6).
- **Blocks implementation:** no (dev sink). **Blocks alpha:** yes.

### D39 — Hosting region
- **Question:** Where are the servers (app, database, YapChain full node)?
- **Recommended:** decided after legal review (L3); EU by default.
- **Alternatives:** RU; both.
- **Consequences:** determines who may join.
- **Blocks implementation:** no. **Blocks alpha:** yes.

### D40 — Corrections
- **Question:** How are proven bugs or fraud corrected?
- **Recommended:** a correction only **credits** one member from operator equity, with a logged reason; never
  debits; never re-settles; never creates YAP.
- **Alternatives:** reversing settlements.
- **Consequences:** an overpayment caused by a bug stays with the member (paid from operator equity).
- **Blocks implementation:** no. **Blocks alpha:** no.

### D41 — Prototype after M1
- **Question:** What happens to the M0.4 prototype?
- **Recommended:** keep it as the visual baseline and demo (mock data, clearly labelled, points replaced by "YAP
  (demo)"); copy reusable code into the production frontend; retire at alpha readiness with a git tag.
- **Alternatives:** keep a permanent demo build.
- **Consequences:** README screenshots stay prototype screenshots until the alpha.
- **Blocks implementation:** no. **Blocks alpha:** no.

### D42 — Identity reveal in names-hidden markets
- **Question:** When may staff reveal who predicted in a names-hidden market?
- **Recommended:** only under a written abuse policy (to be written before the alpha), logged, the member told.
- **Alternatives:** never.
- **Consequences:** the mode is explicitly not anonymity.
- **Blocks implementation:** no. **Blocks alpha:** yes (policy text).

### D43 — Member-key rotation
- **Question:** Is the HMAC key behind community member ids rotated?
- **Recommended:** only on compromise (rotation changes every member id, announced in the logs).
- **Alternatives:** scheduled rotation.
- **Consequences:** a compromised key links members across communities until rotated.
- **Blocks implementation:** no. **Blocks alpha:** no.

### D44 — M1 milestone naming
- **Question:** How are implementation milestones named?
- **Recommended:** the YapChain-first [M1 roadmap](m1-roadmap.md): M1.1–M1.12 build and alpha readiness (P0 slices M1.1–M1.4
  first), M1.13 alpha run; the beta depends on "M1.13 go".
- **Alternatives:** keep M1.0/M1.1.
- **Consequences:** none beyond naming.
- **Blocks implementation:** no. **Blocks alpha:** no.

### D45 (= API-D10) — API deprecation notice
- **Question:** How long before an API change that breaks clients takes effect?
- **Recommended:** ≥ 30 days in the alpha, ≥ 90 days after.
- **Alternatives:** none in the alpha (one client).
- **Consequences:** none for the alpha's single frontend.
- **Blocks implementation:** no. **Blocks alpha:** no.

### API-D9 — Corrections in the staff API
- **Question:** Should operator corrections (D40) be an HTTP staff operation?
- **Recommended:** no in the MVP — a server-side procedure with a logged reason.
- **Alternatives:** a staff endpoint with two-person approval.
- **Consequences:** corrections need shell access to the server.
- **Blocks implementation:** no. **Blocks alpha:** no.

### API-D13 — Who may see reserve reports and chain status
- **Question:** Are reserve reports and chain status public or for signed-in members only?
- **Recommended:** signed-in members only in the alpha.
- **Alternatives:** public reports (more transparency; legal question L13/L16 on publishing).
- **Consequences:** outsiders cannot check reserve reports; members can.
- **Blocks implementation:** no. **Blocks alpha:** no.

### API-D14 — API shape of zero-stake forecasts
- **Question:** Is a zero-stake forecast a separate operation?
- **Recommended:** no — the existing `reviseForecast` handles it (action `FORECAST` when the caller has no position).
- **Alternatives:** a separate `createZeroStakeForecast`.
- **Blocks implementation:** no. **Blocks alpha:** no (follows D47).

### API-D15 — When the welcome grant is decided
- **Question:** When is the grant credited?
- **Recommended:** at the user's first invitation join (the invitation identifies the inviter for caps); a grant
  refused for a temporary reason can be claimed later (`claimWelcomeGrant`). The state machines follow this.
- **Alternatives:** at sign-up; no retry.
- **Blocks implementation:** no. **Blocks alpha:** yes (with D35).

### API-D17 — Withdrawals during a freeze
- **Question:** During a reconciliation freeze, are new withdrawal requests refused or queued?
- **Recommended:** refused (`WITHDRAWALS_PAUSED`); during a chain stall or a hot-reserve refill they are accepted and
  queued.
- **Alternatives:** queue in all cases (locks many members' funds in `pending` during an open-ended freeze).
- **Blocks implementation:** no. **Blocks alpha:** no.

### API-D19 — Member-cancelled withdrawals
- **Question:** Is a member cancellation a separate status?
- **Recommended:** `REJECTED` with `end_reason: MEMBER_CANCELLED` (keeps the closed enum).
- **Alternatives:** add `CANCELLED` to `withdrawal_status`.
- **Blocks implementation:** no. **Blocks alpha:** no.

### API-D20 — Account deletion with a YAP balance
- **Question:** Can a member delete their account while holding YAP?
- **Recommended:** only with an explicit acknowledgement that the remaining YAP is forfeited (held as unclaimed
  operator equity, claimable per D9/D26′); otherwise `BALANCE_NOT_EMPTY`.
- **Alternatives:** block deletion until the balance is zero.
- **Consequences:** depends on L17 (forfeiture and unclaimed balances).
- **Blocks implementation:** no. **Blocks alpha:** yes (legal).

### API-D21 — Gateway and reserve procedures in the API
- **Question:** Are gateway halt recovery, cold → hot top-ups, key rotation and corrections HTTP operations?
- **Recommended:** no — server-side runbook procedures, audit-logged (like API-D9).
- **Alternatives:** staff endpoints.
- **Blocks implementation:** no. **Blocks alpha:** no.

### OPS-D1 — Hosting provider and region
- **Question:** Which provider and region host the alpha?
- **Recommended:** an EU provider and region after legal review (same as D39); the YapChain full node may need a
  second small VPS (resources to be measured).
- **Alternatives:** RU provider.
- **Blocks implementation:** no. **Blocks alpha:** yes.

### OPS-D2 — Email provider
- Same as D38. **Blocks alpha:** yes.

### OPS-D3 — Off-site backups
- **Question:** Where are encrypted off-site backups kept?
- **Recommended:** S3-compatible storage at a different provider, object lock on.
- **Alternatives:** a second VPS.
- **Blocks implementation:** no. **Blocks alpha:** yes (restore drill).

### OPS-D4 — Critical-alert channel
- **Question:** How is the operator paged?
- **Recommended:** email + one push channel the operator already uses.
- **Blocks implementation:** no. **Blocks alpha:** yes.

### OPS-D5 — Staging
- **Question:** Is there a staging environment?
- **Recommended:** a second small VPS for upgrade rehearsals, restore drills and gateway tests against the testnet;
  destroyed between uses.
- **Blocks implementation:** no. **Blocks alpha:** no.

### RM-1 — What counts as a real testnet for the first testnet slice (M1.4)
- **Question:** Which network satisfies "real YapChain network" for the P0 testnet slice and the alpha?
- **Recommended:** YapChain M5 "closed testnet", or an interim network the owner approves with ≥ 4 validators,
  published chain id and genesis, a wallet RPC endpoint and a reset policy (same criteria as D50).
- **Alternatives:** a single-host localnet (development only, never acceptance).
- **Consequences:** M1.4 waits for the network; M1.1–M1.3 and M1.5–M1.10 do not.
- **Blocks implementation:** M1.4 only. **Blocks alpha:** yes.

### RM-2 — Pinned internal execution queries
- **Question:** If the YapChain M2.8.5 read contract is late, may YapBet use the internal `/tx` and `/executed`
  queries at a pinned YapChain commit?
- **Recommended:** yes for development and M1.4, with a version check at start-up; renewed or replaced by the
  contract before the alpha (M1.12).
- **Alternatives:** wait for M2.8.5.
- **Consequences:** a YapChain change could break the gateway; the pin and the conformance suite catch it.
- **Blocks implementation:** M1.4. **Blocks alpha:** yes (renewal or contract).

### RM-3 — How YapBet CI obtains YapChain
- **Question:** How does YapBet CI build or obtain the pinned YapChain node for localnet tests?
- **Recommended:** build from source at the pinned commit with read access to the YapChain repository (access
  token or mirror) until YapChain publishes images (proposal X7, a YapChain-side decision).
- **Alternatives:** published images; local-only localnet tests.
- **Consequences:** a CI secret with read access to another repository.
- **Blocks implementation:** M1.1 (CI localnet job). **Blocks alpha:** no.

### OPS-D7 — Node placement
- **Question:** Does the YapChain full node run on the application VPS?
- **Recommended:** decide after the M1.11 measurement: one VPS if it fits with headroom, otherwise a second small VPS
  for the node over WireGuard.
- **Blocks implementation:** no. **Blocks alpha:** yes.

### OPS-D8 — Second independent node (DEP-4)
- **Question:** Who runs the second node that confirms large deposits?
- **Recommended:** a node operated by someone other than YapBet (for example the network operator's public full node
  over TLS); until it exists, large deposits wait for staff review.
- **Blocks implementation:** no. **Blocks alpha:** no (fallback: review).

### OPS-D9 — Hot cap, hot floor and review threshold
- Same as D51 (initial values there; adjusted from observed withdrawals). **Blocks alpha:** yes.

### OPS-D10 — Grant budget alerts
- **Question:** When does the operator get warned about the grant budget?
- **Recommended:** at 10 % of the budget or 20 grants remaining.
- **Blocks implementation:** no. **Blocks alpha:** no.

### OPS-D11 — Testnet reset policy
- **Question:** What happens to YapBet balances if the alpha network is reset?
- **Recommended:** agree with the network operator before the alpha that the network is not reset while YapBet holds
  reserves, or that resets are announced with a migration window (settle, pause, members withdraw first); an
  unannounced reset is an owner-level incident and nothing is signed on a new network until the owner decides.
- **Consequences:** a reset destroys the YAP backing every balance; YapBet cannot recreate it without issuance.
- **Blocks implementation:** no. **Blocks alpha:** yes.

### OPS-D12 — Who signs cold transfers
- **Question:** Who may sign cold-reserve transfers?
- **Recommended:** the operator alone in the alpha, every signature audit-logged; a second person when staff exists.
- **Blocks implementation:** no. **Blocks alpha:** yes.

## 3. Resolved since M0.5 (no owner action needed)

| Item | Resolution |
|---|---|
| API-D11 creator cancellation in names-hidden markets | until the first aggregate batch, regardless of predictions (state machines M6) |
| OPS-D6 restore incident entry | `OPERATOR_NOTICE` log entry ([canonical formats](canonical-formats.md)) |
| D46 leak list | proposal above (owner confirms with D46) |

## 4. Implementation details resolved (reversible, no owner approval)

| Topic | Resolution |
|---|---|
| Unit | yip `BIGINT`; API decimal strings; UI YAP with ≤ 6 decimals |
| Probability and scores | integer percent 1–99; integer `brier_e4`; exact rational means |
| Clock | `yb_now()` read after the item lock; chain consensus time never used for market deadlines |
| Isolation | `READ COMMITTED` + fixed lock order; one item per transaction |
| Gateway contract | obligation → intent with persisted bytes; identical-byte resubmission; non-execution only by proof; foreign nonce halts |
| Trust | own full node is the authority; explorers are display aids only |
| API-D12, API-D16, API-D18 | yip as exact-`u64` decimal strings; withdrawal fee echoed with `FEE_CHANGED`, net fixed at request; cooling-off is a withdrawal state, not an error |
| Errors, idempotency, data layer, deployment, tests | as in M0.5 ([API](api.md), [frontend](frontend-integration.md), [operations](deployment-and-operations.md), [tests](test-strategy.md)) |

## 5. Legal questions (open; not decided by the specification)

L1 minimum age and verification · L2 gambling, lottery or promotional-game classification · L3 GDPR / 152-FZ, data
localisation, hosting region · L4 legal bases · L5 terms and privacy notice · L6 processors and cross-border transfer
· L7 workplace communities · L8 retention vs immutable logs · L9 disclosure to authorities · L10 platform
liability · L11 email and cookie rules · **L12 gambling or promotional game with transferable testnet YAP, and the
welcome grant as an inducement** · **L13 custody and safekeeping of crypto-assets held for members (e.g. MiCA,
Russian law)** · **L14 AML/KYC and transfer-information duties for deposits from and withdrawals to self-hosted
addresses** · **L15 privacy of public, non-erasable on-chain data linked to accounts** · **L16 terms and liability
for custodial balances** · **L17 forfeiture, dormant and unclaimed balances**. Also open: whether testnet YAP can
acquire value (for example by an expectation of a future mainnet transfer) and which disclaimers that requires
(part of L12/L16). Testnet status and the absence of fiat conversion do not by themselves resolve these questions.
**No real users are admitted until L1–L3, L5, L6 and L12–L17 are answered**; testnet use by the owner and the
development team only is not blocked. Details:
[auth §13](auth-and-security.md#13-technical-requirements-vs-unresolved-legal-requirements).
