# YapBet: one-way migration STANDALONE to YAPCHAIN_BACKED (design and proof-of-concept plan)

Status: research and design only. No production code, test, schema or other document is changed by this document.
Baseline: branch `experiment/standalone-migration` from `5f9de1a` (M1.8 complete locally). Date: 2026-12-04.
Input: the proposed Standalone architecture (`YapBet-standalone-arch/docs/research/standalone-architecture.md`, read-only,
being revised after an independent review) and the code and specifications at this commit.

## 0. How to read this document

Every statement carries one label.

- **[V] Verified fact**: read in code, schema or spec at this commit; cited as `path:line`. `ddl` = `docs/spec/schema/ddl.sql`;
  `inv` = `backend/src/yapbet/ledger/invariants.py`; `flags` = `backend/src/yapbet/freeze/flags.py`; `cf` = `docs/spec/canonical-formats.md`;
  `arch` = the Standalone architecture document (its section numbers).
- **[A] Assumption**: not verified in code, or about code that does not exist yet (the whole Standalone mode, see below).
- **[R] Recommendation**: a design choice proposed here.
- **[D] Owner decision**: needs an explicit owner choice (section 15).

**Premise [A].** Standalone does not exist in code. This design assumes the revised architecture: the mode in an append-only
`deployment_mode_event` table with a fail-closed seal; singleton contra account `ISSUANCE` (balance <= 0); posting kind
`ISSUANCE_FUNDING`; a bounded cap; Standalone invariants `SA-*`; chain tables empty and sealed while STANDALONE; the owner role
trusted. Where the revision may differ, the dependency is named in section 14.

## 1. Summary of the design

One owner-run, resumable procedure of about a dozen journalled steps inside a short maintenance window. Nothing is recreated or
replayed. Existing rows, identifiers and timestamps are not touched; the only writes are additive (a mode row, chain
registration, the funding chain facts, closing postings, a manifest, audit events).

1. **Preflight** (read-only, repeatable) proves the deployment can be migrated and prints the exact liability and the deadline census.
2. **Freeze**: three `MANUAL` freezes plus api and worker stopped; a consistent snapshot, a final signed head per community, and a
   backup are hashed.
3. **Liability** `N` = `-balance(ISSUANCE)` at the snapshot (equal, by double entry, to every other account). Member-liability accounts
   (members, escrows, unclaimed; pending withdrawal and suspense are 0 in Standalone) must be backed. Operator accounts are not liabilities
   to members but are part of `N` unless the operator retires them first (a new, small posting kind `ISSUANCE_RETIREMENT`): `ISSUANCE` must end at exactly 0.
4. **Funding** by the operator, in real YAP, from an operator-held address to the reserve address, exact amount, observed and confirmed
   by the pinned gateway code through two nodes. No YapChain treasury, faucet or mint is involved at any point.
5. **One atomic owner transaction (the point of no return)**: insert the `MIGRATION` mode row, register network and reserve addresses,
   insert the verified funding `chain_tx` facts, post `MIGRATION_FUNDING` (`CHAIN_RESERVE(-a)` / `ISSUANCE(+a)` per funding transaction),
   write the audit event. A deferred constraint trigger refuses the commit unless `ISSUANCE` is exactly 0 and the funded total
   equals the signed manifest. No member-level entry is posted.
6. **Gateway in reconcile mode** (no signing) produces a `RESERVE` PASS (chain balance = mirror = `N`). Only then are freezes lifted in order.
7. **Deposits and withdrawals** are switched on separately and later; historical commitments are anchored once, after activation, by the
   unchanged anchor format, with the label carried by the manifest and the provenance view, never by the anchor.

Cross-cutting findings that change the architecture document's seams (details in the sections named):

- F-M1 (section 5.3): the existing deposit-ingest query would pick up the funding transaction as an ordinary inbound deposit and attribute
  it a second time. It must be excluded by a marker table. This is the double-credit risk of the migration.
- F-M2 (section 7.2): ACC-2's text must change (it flags every `CHAIN_RESERVE` debit whose kind is not in a closed list). ACC-15's query text
  needs no change [V by reading, A until the PoC runs it].
- F-M3 (section 8.2): the audit log stores "ids and enumerations only", so the manifest cannot live in an audit row; a signed manifest is a new
  canonical record unless the owner accepts the hash-in-audit alternative.
- F-M4 (section 9): the anchor record cannot be produced "at migration time": `as_of` must be the end of a UTC period and the anchor job is not implemented.
- F-M5 (section 4.1): there is no maintenance mode in the API; deadlines are absolute, so the window cannot extend them, but it can shorten
  what members can still do before they lapse. Needs a policy.
- F-M6 (section 6): production signing in the gateway is not implemented (`dev-test-wallet` only). Funding needs no gateway signature
  (inbound transfer), but withdrawals and anchors do; step 12 and step 13 are gated on it.

## 2. Verified starting facts

| # | Fact | Cite |
|---|---|---|
| V1 | `ledger_account`: no account may be negative except `CHAIN_RESERVE` (<= 0). Standalone needs `ISSUANCE` as a second contra account. | `ddl:1792-1793`; `arch` F3 |
| V2 | Reserve identity: `mirror = -(chain_reserve + network_fees)`; `coverage_base = members + escrow + pending_withdrawal + suspense_deposit + unclaimed`; `operator_funds = operator_equity + grant_budget + operator_fees`; mirror = coverage_base + operator_funds. | `backend/src/yapbet/ledger/accounts.py:77-137` |
| V3 | ACC-2 flags every `CHAIN_RESERVE` debit unless the kind is one of four and a `deposit` row ties it to a `chain_tx` of equal amount, recipient in R, sender not in R. | `inv:72-83` |
| V4 | ACC-15: every `chain_tx` more than 2 blocks below the cursor has a posting or a `SEEN` deposit; every `CHAIN_RESERVE`/`NETWORK_FEES` entry belongs to a posting with a `yap_tx_id`. | `inv:196-206` |
| V5 | A posting has `UNIQUE (yap_tx_id)`, a `created_txid xid8` default `pg_current_xact_id()`, and CHECKs that list the kinds allowed to carry `yap_tx_id`, `deposit_id`, `actor_user_id`/`reason`. | `ddl:1895-1920`, `ddl:1898` |
| V6 | `posting_check` rejects any kind it does not list (`ELSE false`). | `ddl:2021-2046` (branch list), `arch` 1.3 |
| V7 | `pending_arrivals` selects every inbound `TRANSFER` to R from a sender not in R that has no `deposit` row; `chain_ingest` then attributes it (member by deposit code, grant budget, operator funding, or suspense). | `backend/src/yapbet/transfers/deposits/ingest.py:102-118`; `transfers/deposits/attribution.py:7` |
| V8 | `chain_network` and `reserve_address` are written only by owner-role admin steps; `chain_tx` rows are normally written by the gateway watcher; `chain_tx_guard` requires the transaction to touch a reserve address. `register_network` is idempotent for the same identity. | `backend/src/yapbet/transfers/chain_setup.py:47-110`; `ddl:1003-1018`, `ddl:1031-1052`, `ddl:1081-1087` |
| V9 | The watcher inserts `chain_tx` with `ON CONFLICT DO NOTHING` and requires an existing row to be the same fact; the cursor is `chain_network.cursor_height`, monotonic. | `gateway/src/yapbet_gateway/watcher/core.py:1-40`; `ddl:1015`, `ddl:1021-1029` |
| V10 | `reserve_reconcile`: `PASS` only if everything up to the cut `H` is posted, cursor >= `H`, on-chain total `B` = mirror `M`, and every address nonce = expected. `SURPLUS` (B above the explained range) raises freezes after escalation. | `gateway/src/yapbet_gateway/reconcile/classify.py:1-25`; `reconcile/job.py:1-25` |
| V11 | Freeze lift: operator action; the latest `RESERVE` run must be `PASS` and start after the freeze. The gateway lifts only `RECONCILE_STALLED`. | `flags:253-266`, `ddl:2721-2745` |
| V12 | Deadlines are absolute `timestamptz`, never recomputed (TIME-4); actions end at `t >= deadline` (TIME-3); a settling step under `settlement_frozen` stays due and runs unchanged after the lift; a worker outage replays due transitions in order. | `docs/spec/domain-state-machines.md:32-33`, `:199-203`; `docs/spec/m1.8-integration-contracts.md:569` |
| V13 | The worker's `advance_due` moves markets, challenges, review expiry, hidden aggregates, reminders. | `backend/src/yapbet/worker/main.py:244-261` |
| V14 | The audit log stores "ids and enumerations only, no numbers" and is hash-chained; `audit-head` is the signed daily head. | `backend/src/yapbet/audit/events.py:1-12`; `cf:579-594` |
| V15 | Anchor record: one per UTC period, `as_of` = exactly period end, `signed_at >= as_of`, leaves = heads with `signed_at < as_of`; memo 43 bytes starting `"YB"`; anchor Burn from the ANCHOR address; the anchor job is not implemented at this commit. | `cf:650-704`; `ddl:1417-1424`; `arch` F10 |
| V16 | Log entry types, including `OPERATOR_NOTICE` kinds, are a closed enumeration; a new kind is a canonical-format change. | `cf:806-850`, `cf:894-909` |
| V17 | Gateway "reconcile mode" exists: watcher and reconciliation run, no signing, `withdrawals_frozen` stays set until reconciliation is clean. | `docs/spec/deployment-and-operations.md:135` |
| V18 | Production signing is not implemented; only `disabled` and `dev-test-wallet` exist. | `arch` 1.8 (`gateway/src/yapbet_gateway/config.py:37-39`) |
| V19 | `chain_network.chain_id`/`genesis_hash` are immutable once inserted; `reserve_address` has `nonce_baseline`, `balance_cap`, one active address per role. | `ddl:1020`, `ddl:1031-1041` |
| V20 | There is no maintenance mode or read-only switch in the API; `/readyz` does not consider chain state. | grep over `backend/src` (only DB-role "maintenance" hits); `arch` 1.2 |
| V21 | Pinned chain: commit `093927a`, images `yapbet-pin/yapchain:093927a`; `yapchain:local` forbidden. | `ops/yapchain.lock:1-40` |
| V22 | Welcome-grant rows `REFUSED` for `BUDGET_EXHAUSTED` remain claimable; credited grants are one per user. | `ddl:1332-1346`; `arch` 1.6 |
| V23 | Receipts are signed by the application log key and carry no chain data, except account receipts (`grant-receipt/1` has `chain_id`); the standalone revision proposes `grant-receipt/2`. | `arch` 1.9, 2.7 |

## 3. Preflight (design section 1)

A read-only command `migrate preflight` (same checks are re-run at every later step as a guard). All must pass; each result goes into the
journal and the manifest. [R]

| # | Check | Why |
|---|---|---|
| P1 | Application image and schema revision equal the migration-capable build (`alembic_version` = the migration revision; one image for both modes, arch 2.10). | version skew breaks the guards |
| P2 | Mode row says STANDALONE; no `MIGRATION` row; `YAPBET_DEPLOYMENT_MODE=STANDALONE` asserted in the migrating process. | one-way, no second run |
| P3 | Full `invariant_check` (`full=True`) on one snapshot: all Standalone checks `SA-*`, ACC-1, 3..14, 19, 22, 25, AUDIT, LOG pass, and the latest run is younger than the window start. | start from a proven state |
| P4 | Chain tables empty; no `CHAIN_RESERVE`/`NETWORK_FEES` entries; `balance(ISSUANCE) = -(sum of all other balances)`; no account negative; `PENDING_WITHDRAWAL`, `SUSPENSE_DEPOSIT`, `NETWORK_FEES` balances = 0. | Standalone cannot hold chain-shaped state (SA-1) |
| P5 | "No pending chain-free obligations that cannot be funded": every open grant refusal, open market, open challenge, dispute and unclaimed balance has its funds in an account counted in `N` (this is ACC-5..8, 11..14 plus the census in 4.1); no claim exists outside the ledger (an unposted promise would be an unfunded obligation): refused grants (`REFUSED`) are claims on future budget only, not on funds (V22), and stay refused until the budget is funded. | nothing owed that `N` does not contain |
| P6 | Issuance cap bookkeeping consistent (`SA-3`); `ISSUANCE_FUNDING` and `ISSUANCE_RETIREMENT` postings sum to the balance. | exact `N` |
| P7 | Gateway and chain identity: pinned images by digest (`yapbet-pin/yapchain:093927a`, `ops/yapchain.lock`), `yapbet-gateway check` passes against the own node (network id and genesis hash equal the manifest's declared target), second node reachable and agreeing, chain not stale (`stale_after_ms`). Target `chain_id`/`genesis_hash` are read from the node and written into the manifest before signing. | gateway safety, V10, V19 |
| P8 | Key separation: (a) the operator funding address is not in `reserve_address` (and will not be), (b) the funding key is not on any YapBet host and not readable by the migration tool, which receives only the address, (c) the reserve keystores are mounted only into the gateway container, (d) the application log-signing key is not a chain key, (e) the migration tool holds no chain key. | deployment spec Keys-mounted row `docs/spec/deployment-and-operations.md:130`; funding sender must not be in R (V3) |
| P9 | The funding address on chain holds at least `N + chain fee + account-creation surcharge` (the surcharge is paid by the sender on top of the amount, `ddl:1010`) and the destination address is unused or its on-chain balance is known (see 5.4). | no surprise at funding time |
| P10 | Backups: a restorable logical backup (`pg_dump -Fc`) and a WAL/PITR position taken at the window start; restore of the backup verified into a scratch database for the PoC and the first production rehearsal. Backup of the application keys (never in the dump). | rollback before the point of no return |
| P11 | Deadline census (section 4.1) computed and the owner policy (D3) satisfied. | deadlines not lost or extended |
| P12 | The log-signing key is loaded and registered; the manifest signer is the registered key; a second person (D6) has the operator role for the cut approval (four-eyes at S9). | accountability |
| P13 | Staff `OPERATOR` role exists with passkey step-up (the lift of freezes is an operator action, `flags:253`). | resumption |
| P14 | Free capacity: database disk, no long-running transactions, no concurrent `invariant_check` (advisory lock), no pending `outbox` backlog beyond a limit. | short window |

## 4. Write freeze, consistent snapshot, deadlines (design section 2)

### 4.1 Deadline census and policy

[V] No API maintenance mode exists (V20). Deadlines are absolute and a worker outage cannot extend them (V12). So a window **cannot extend**
a deadline, but anything a member could still do before a deadline lapses inside the window is lost. The silent harm would be a market
closing or a dispute window ending while members cannot act, with no trace in the system.

Census [R]: a read-only query over `market.next_due_at`, `challenge.next_due_at` (`ddl:425`, `ddl:781`), `dispute` deadlines, consent and
review expiries, hidden-aggregate boundaries, `welcome_grant`/invitation expiries, in the planned interval `[T_freeze, T_resume_max + margin]`
(`T_resume_max` = a hard window ceiling, recommended 60 minutes, `margin` 15 minutes). Output: counts and ids per kind with the deadline,
the earliest and the latest. Stored in the journal and attached to the manifest.

Policy options [D3]:

- **T1 (recommended)**: no member-actionable deadline may fall in the window. If the census is not empty the operator moves the window
  (the cut is scheduled, not urgent). Purely automatic transitions (for example a hidden-aggregate batch or a reminder) may fall inside:
  they are applied after the lift, in order, at their absolute times as for any worker outage (V12).
- T2: lapse accepted with a published notice and a list of affected items; only for an emergency.
- T3 (rejected): shifting deadlines by the window length. It rewrites TIME-4 facts and the "original timestamps" requirement, and silently
  extends other members' commitments in markets.

Members are notified in advance through the existing in-app notification and email outbox (announced window, no money action needed).
Notifications are an operational notice, not part of the ledger. [R]

### 4.2 What is frozen, and how

Order (each step a journal step; all re-runnable): [R]

1. **Raise `exposure_frozen`, `settlement_frozen`, `withdrawals_frozen` with cause `MANUAL`** and reason text `MIGRATION <manifest-id>`
   (`yapbet-admin raise-freeze`, `backend/src/yapbet/cli/admin.py:184`; the application refuses reserve causes, `flags:210-211`). These are
   the database-level safety net: exposure postings are refused by `posting_check`, settling steps wait (V12).
2. **Put the reverse proxy into a 503 maintenance response** for the API (there is no in-app mode, V20) and **stop `yapbet-api`** after in-flight
   requests drain (graceful). Reads are also unavailable in the window; acceptable for a window of tens of minutes. A read-only API mode
   is not required.
3. **Drain the worker, then stop it**: run `advance_due` and `outbox` to idle (no item due <= now except settling steps held by the freeze,
   which are recorded as held in the census), run one final `signed_heads` pass, then stop `yapbet-worker`. A stopped worker cannot add rows
   after the snapshot. The freezes make a stray process harmless for money.
4. **Snapshot** (S2): with api and worker stopped and the three freezes active, one `REPEATABLE READ` transaction (the same snapshot the invariant
   job uses, `inv:511-525`) computes and records: (a) ledger totals per kind, member/escrow/operator breakdown, `balance(ISSUANCE)`; (b) per
   table row counts and an order-independent digest for the tables the owner requires to be unchanged (identity, membership,
   market, prediction, challenge, dispute, comment, notification, receipt, account_receipt, forecast_score, log_entry, signed_head,
   audit_event, ledger postings and entries); (c) per community the last `log_entry` (`idx`, `entry_hash`) and the latest `signed_head`;
   (d) the audit head (`seq`, `entry_hash`); (e) the highest `posting` and `entry` ids. All hashed into one `snapshot_hash` = SHA-256 over
   the canonical JSON of (a)-(e). The same procedure is re-run after the cut (S11) and must reproduce every Standalone-era part; only the
   explicitly additive tables differ. This is the "identifiers/timestamps unchanged" proof (PoC criterion C1).
5. A **logical backup** at that point (`pg_dump -Fc`, plus WAL position) whose SHA-256 goes into the manifest.

Resumption of the worker after a crash in the window is blocked: the freezes stay (`MANUAL`) until the migration completes or aborts;
`lift_blockers` needs a `RESERVE` PASS in BACKED anyway (V11).

## 5. Exact liability calculation (design section 3)

All amounts in yip, integers (`bigint`).

### 5.1 Account classes at the snapshot

| Account kind | Standalone content | Member liability? | Treatment at migration |
|---|---|---|---|
| `MEMBER` | available balances | **yes** | backed |
| `MARKET_ESCROW`, `CHALLENGE_ESCROW` | stakes and locks of open markets and challenges, including markets/challenges under dispute, `PROPOSED`, `DISPUTED`, matched and unmatched amounts | **yes** (settle to members by ACC-5..8) | backed; the escrow accounts keep their ids and balances |
| `UNCLAIMED` | forfeited or deleted-account remainder, claimable by owner grant (D26') | **yes** (`coverage_base` includes it) | backed |
| `PENDING_WITHDRAWAL`, `SUSPENSE_DEPOSIT` | none in Standalone (no deposits or withdrawals) | would be yes | must be 0 (P4) |
| `OPERATOR_EQUITY` | corrections draw on it; unclaimed grants | no | see 5.2 |
| `GRANT_BUDGET` | the remaining welcome-grant budget | no (not a debt to any member; refused grants are claims on budget, not funds, V22) | see 5.2 |
| `OPERATOR_FEES` | fees collected | no | see 5.2 |
| `NETWORK_FEES`, `CHAIN_RESERVE` | none (sealed) | n/a | must be 0 |
| `ISSUANCE` | `-(sum of all other accounts)` | contra | closes to 0 |

[V] by V2, `coverage_base` is already the code definition of "what the reserve must cover". Disputes hold no separate balance: their funds
are in the challenge/market escrow (V2, ACC-5..8 per `inv`), so they are covered automatically; the disputes' deadlines are untouched.

### 5.2 Definition of `N`, and operator-held accounts

- `L` = `members + market_escrow + challenge_escrow + pending_withdrawal + suspense_deposit + unclaimed` (`coverage_base`; the last two are 0).
- `O` = `operator_equity + grant_budget + operator_fees`.
- Double entry (ACC-1) gives `-balance(ISSUANCE) = L + O`. This is exact, verified by `SA-2`.

**Rule [R]**: `ISSUANCE` must end at 0 (otherwise Standalone-era claims would persist in a chain-backed ledger, and the BACKED identity
`mirror = L + O` could not hold). Hence **every yip of `L + O` that remains at the cut is funded 1:1 with real YAP**. Two ways, owner choice [D1]:

- **D1-a (recommended): retire operator accounts first.** A small, operator-only, Standalone-only posting kind `ISSUANCE_RETIREMENT`
  (`operator_equity | grant_budget | operator_fees -> ISSUANCE`, actor, reason, audit; the inverse of `ISSUANCE_FUNDING`; useful on its own
  for shrinking an economy) returns operator-held balances to `ISSUANCE` before the window (or as the first step of S3). Then `N = L`. After the
  cut the operator funds the grant budget, fee float and equity with real YAP through the existing, unchanged operator-funding path
  (deposit with the funding memo, `ledger/boundary.py:30-59`). The welcome-grant budget therefore restarts at 0: refused grants stay
  claimable (V22) until it is funded, and D35 (no automatic replenishment) is respected.
- D1-b: fund everything, `N = L + O`. Simplest, no new posting kind, but the operator pays real YAP for balances that are operator-internal
  (collected fees are not value; unspent grant budget is a plan).

Under either option `N` is whatever `-balance(ISSUANCE)` is at the snapshot after any retirements; the manifest records `L`, `O_retired`,
`O_funded` separately so the composition is auditable.

**Pending grant budget [V]**: `GRANT_BUDGET` is operator money. Under D1-a it is retired, under D1-b funded. Welcome grants not yet credited are
not liabilities at the cut. **Fees**: `OPERATOR_FEES` likewise.

### 5.3 Funded amount and the exclusion of the funding transaction from ingest (F-M1)

The reserve must hold `N` exactly. Funding transaction(s): one or more executed `TRANSFER` operations `F_i` (recommended at most 8) from
the operator funding address (not in R) to the HOT reserve address, `sum(amount_i) = N`. The chain fee and the account-creation surcharge are
paid by the sender on top of `amount` and are not part of `N` (`ddl:1010`, `ddl:1066-1069`).

**[V] Danger.** Once the funding `chain_tx` row exists, `pending_arrivals` would select it (V7): an inbound transfer to R from a foreign sender
with no `deposit` row. `chain_ingest` would attribute it (to suspense, grant budget or operator equity by memo and sender) and post a second credit
for the same transaction. `UNIQUE(posting.yap_tx_id)` (V5) would turn this into an exception in the ingest transaction on every pass, a
poison pill at the head of the ordered queue, but not a second credit. Either outcome is unacceptable.

**[R] Fix**: a new owner-written marker table `migration_funding_tx (yap_tx_id sha256 PRIMARY KEY REFERENCES chain_tx, mode_event_seq,
amount)` and one additive predicate in `pending_arrivals`: `AND NOT EXISTS (SELECT 1 FROM migration_funding_tx m WHERE m.yap_tx_id = t.yap_tx_id)`.
For every existing transaction the predicate is true, so BACKED behaviour is unchanged (golden test). The PoC includes the negative test:
without the predicate the funding is picked up (this is the experiment that justifies it).

### 5.4 Over- and under-funding

The funding set is verified against the manifest before the cut; the cut transaction itself enforces equality in the database (section 7.3).

| Situation | Rule |
|---|---|
| Sum of verified funding transactions < `N` (underfunded) | the cut is refused; the operator tops up (another transaction, listed in a manifest revision) or aborts. The window has a hard ceiling; on expiry the migration aborts (section 13). No member is affected; no partial posting is ever made. |
| Sum > `N` (overfunded) and the surplus is declared in the manifest as an equity top-up `T` | allowed only through the manifest: the manifest declares `total = N + T`; the closing postings credit `T` to `OPERATOR_EQUITY` (same effect as an `OPERATOR_FUNDING` deposit, a declared and signed operator intent). Recommended off: top-ups after the cut use the existing deposit path. [D2] |
| Sum > `N` and not declared, or the reserve address holds more than the listed funding transactions at the cut height | the cut is refused. The operator returns the surplus from the funding side by agreement of the keys (the reserve key signs a transfer outside the ledger; recorded in the journal as `ABORT_REFUND`), or selects a fresh reserve address. The ledger never records an unexplained surplus. |
| Wrong recipient, wrong sender (in R), wrong memo, `BURN`, failed or non-final transaction, a transaction at a height below the recorded `start_height` | not funding; ignored by the tool and reported. |
| Transaction already seen in a previous attempt | idempotent: matched by `yap_tx_id`; never counted twice. |

The reserve address is not registered until the cut, so the watcher cannot observe early arrivals into the ledger; the tool inspects the chain
directly with the gateway's own adapter (read-only).

## 6. Real reserve funding and verification (design section 4)

[R] Procedure (S4 to S6; all verification code is the gateway's own, not new trust):

1. **Destination.** The operator creates the reserve key material in the gateway's keystore as today (HOT; COLD and ANCHOR addresses as the
   deployment policy says, `ddl:1031-1033`); the addresses and `nonce_baseline` (the on-chain nonce now, 0 for a new account) are written into
   the manifest. The cold key is never on a host (`docs/spec/deployment-and-operations.md:130`). [A] key generation uses the existing
   gateway keystore tooling; production signing is not implemented (V18), so a production migration is gated on it only for step 12 and 13.
2. **Instruction.** The tool prints: network id, destination, exact amount `N` (yip and in YAP decimal), memo (see below), the manifest hash. The
   operator signs and sends from the funding key on a machine of their own (the tool never holds that key, P8).
3. **Observe.** With the pinned gateway code (`ChainAdapter`, `decoder`, `watcher` read path) against the own node: block, execution result code 0,
   confirmed by ABCI `/tx/<yap_tx_id>` and, for the sender side, `/executed/<sender>/<nonce>` (as the watcher requires, V9). Second-node
   confirmation is **always** required for the funding (stronger than DEP-4's threshold). Finality: the block is final (CometBFT; the watcher
   follows final blocks only) and `latest_final_height - height >= 2` (the same two-block margin as ACC-15).
4. **Verify against the manifest**: sender = declared funding address, recipient = HOT, op = `TRANSFER`, amount exact, memo equals the
   declared memo, `chain_id`/`genesis_hash` equal, `cometbft_tx_hash` and `yap_tx_id` recorded both (never interchanged, `ddl:1058`).
5. **Balance check at one cut height `H`**: on-chain balance of every reserve address at `H` = the sum of the verified funding amounts (and the
   nonces as expected). This is the gateway's `take_cut` (`reconcile/cut.py`) used read-only, because the reserve is not yet in the ledger.

**Memo [D5, new format flagged]**: recommended to bind the transaction to the manifest with a 35-byte memo `"YM" 0x01 ‖ first-32-bytes-of(manifest_hash)`
(prefix `YM`, deliberately not `YB`, which is the anchor memo prefix, `cf:650-704`: an anchor verifier must never mistake a funding memo
for an anchor). Alternative: no memo; the manifest alone names the transaction. A memo format is a new on-chain convention; flagged.

**Funding source separation [V/R]**: the sender is an address the operator controls; it is not any YapChain treasury or faucet. Nothing in the
procedure reads a treasury, and the manifest states: "funded by operator address X; no claim of the operator or of any member exists
against YapChain or its treasury". The migration code has no mint or issue path for the chain.

## 7. Accounting transition (design section 5)

### 7.1 The closing postings

New posting kind **`MIGRATION_FUNDING`** (one posting per funding transaction `F_i`):

```
entries: CHAIN_RESERVE  -a_i      (a_i = chain_tx.amount of F_i, exactly)
         ISSUANCE       +a_i
columns: yap_tx_id = F_i, deposit_id NULL, actor_user_id/reason: operator actor and reason (>= 20 chars)
key:     migration:<economy_id>:fund:<yap_tx_id hex>
```

(with an optional declared equity top-up: a third entry `OPERATOR_EQUITY +T` on the last posting, [D2].) After all postings: `balance(ISSUANCE) = 0`,
`balance(CHAIN_RESERVE) = -sum(a_i)`, `mirror = sum(a_i) = N`, and the BACKED identity `mirror = coverage_base + operator_funds` holds,
because ACC-1 holds and nothing else moved. Identifiers of every earlier posting, entry, receipt and log entry are untouched; no member
account receives or loses a unit.

Schema changes (all additive, one revision after the Standalone one; each behaves identically for every existing kind): the `posting_kind` domain and
the three CHECKs that enumerate kinds (`ddl:1909-1920`); a `posting_check` branch (`n = 2 AND cr_neg = 1 AND iss_pos = 1`, plus the top-up
variant); the database re-check of the amount against `chain_tx` as for `DEPOSIT_CREDIT` (`ddl:2051`); the seal (below).

### 7.2 Invariants: ACC-2 and ACC-15 clauses (F-M2)

**ACC-2** (`inv:72-83`) as written flags a `MIGRATION_FUNDING` debit (kind not in the closed list). Proposed amended predicate, otherwise
unchanged, [R, to be validated by the PoC]:

```
... WHERE a.kind = 'CHAIN_RESERVE' AND e.amount < 0
  AND ( (p.kind NOT IN ('DEPOSIT_CREDIT','DEPOSIT_SUSPENSE','GRANT_BUDGET_FUNDING','OPERATOR_FUNDING','MIGRATION_FUNDING')
         OR (p.kind <> 'MIGRATION_FUNDING' AND NOT EXISTS (<existing deposit-backed branch>)))
     OR (p.kind = 'MIGRATION_FUNDING'
         AND NOT EXISTS (SELECT 1 FROM chain_tx t JOIN migration_funding_tx m ON m.yap_tx_id = t.yap_tx_id
                          WHERE t.yap_tx_id = p.yap_tx_id AND -e.amount = t.amount
                            AND t.recipient IN (SELECT address FROM reserve_address)
                            AND t.sender NOT IN (SELECT address FROM reserve_address))) )
```

For every kind other than `MIGRATION_FUNDING` the predicate is logically identical to the existing one (an equivalence test over generated BACKED
data pins this, replacing the byte-for-byte hash pin of arch 2.3 for this one query with a reviewed edit). The architecture document's
"BACKED queries not edited" rule must therefore be relaxed for ACC-2 only; this is the one BACKED-visible text change.

**ACC-15** (`inv:196-206`): first branch (every `chain_tx` below `cursor - 2` has a posting) is satisfied because each funding tx has its
posting; second branch (every reserve entry has a `yap_tx_id`) is satisfied. [V by reading; A until run] No text change; a test asserts it.
A *new* check set `MIG-*` runs in BACKED after a migration (and is vacuous without a `MIGRATION` row):

- `MIG-1` exactly one `MIGRATION` mode row; `balance(ISSUANCE) = 0`; every entry on `ISSUANCE` belongs to a posting of kind `ISSUANCE_FUNDING`,
  `ISSUANCE_RETIREMENT` or `MIGRATION_FUNDING`.
- `MIG-2` `sum(amount of MIGRATION_FUNDING postings) = -(sum of ISSUANCE entries of the other two kinds)` = the mode row's `funded_total`.
- `MIG-3` every `MIGRATION_FUNDING` posting has a `migration_funding_tx` row and vice versa; each marker's `chain_tx` has no `deposit` row.
- `MIG-4` no posting of kind `ISSUANCE_FUNDING` or `ISSUANCE_RETIREMENT` has `created_txid` later than the mode row's (the seal's
  backstop, section 10).

ACC-4 (non-negative balances) needs its Standalone variant to stay; in BACKED `ISSUANCE` is allowed only at exactly 0 (MIG-1).
The Standalone invariants `SA-1..4` retire at the cut: `SA-1` (no chain rows) is false by design, `SA-2/3/4` are replaced by `MIG-1/2`.
The invariant selection becomes mode-aware per the architecture (`BACKED_QUERIES` plus the amended ACC-2 plus `MIG-*`), selected by the latest mode row.

### 7.3 The seal: mode row, chain tables, kinds (design section 10 enters here)

- `deployment_mode_event` gains `kind = 'MIGRATION'` rows (`from_mode = STANDALONE`, `to_mode = YAPCHAIN_BACKED`; a CHECK forbids the reverse and a
  second row). Columns added: `manifest_hash`, `snapshot_hash`, `funded_total`, `cut_txid xid8 DEFAULT pg_current_xact_id()`, `invariant_run_id`.
- Chain-table seal: `assert_mode('YAPCHAIN_BACKED')` is evaluated against the latest row **as seen inside the transaction**, so inserting the
  `MIGRATION` row first in the cut transaction legitimises the chain inserts that follow it in the same transaction, and nothing before.
- `MIGRATION_FUNDING` postings are accepted only while `balance(ISSUANCE) < 0`, in a transaction that has inserted the `MIGRATION` row
  (`mode.cut_txid = pg_current_xact_id()`; `posting.created_txid` exists for the same comparison, `ddl:1898`), and only for a `chain_tx` that is
  in `migration_funding_tx`. After commit, no further `MIGRATION_FUNDING` is possible (it would credit `ISSUANCE` above 0, forbidden by the
  CHECK), and `ISSUANCE_FUNDING`/`ISSUANCE_RETIREMENT` are refused by the mode seal.
- A **deferred constraint trigger** on the `MIGRATION` row fires at commit and refuses it unless: `balance(ISSUANCE) = 0`; `sum(MIGRATION_FUNDING) =
  funded_total`; every funded `chain_tx` exists with the manifest's amounts, sender, recipient; `chain_network` and the HOT address exist with the
  manifest's `chain_id`/`genesis_hash`; the three freezes are active with cause `MANUAL`; the journal row `FUNDING_VERIFIED` exists with the same
  `manifest_hash`; the actor is the owner role. A flag, an environment variable or a stray `INSERT` of the mode row alone fails these conditions.
  [R; the owner role is trusted (premise), the trigger defends against mistakes and replays, not against a malicious owner.]

## 8. Signed migration manifest (design section 6)

### 8.1 Contents (the data, independent of the format) [R]

Operator, `economy_id` (from the INIT row), deployment mode transition (STANDALONE to YAPCHAIN_BACKED), time of the cut (database clock),
tool version and git commit, image digests, schema revision, `snapshot_hash` and its components, per-community last `log_entry` index/hash and last signed head,
audit head, ledger totals and the composition of `N` (`L`, `O_retired`, `O_funded`, `T`), per-kind account sums, counts (users, memberships,
markets, challenges, disputes, receipts, postings), issuance history (`ISSUANCE_FUNDING`/`RETIREMENT` totals, cap versions), target chain id and
genesis hash, the reserve addresses with `nonce_baseline`, funding transactions (`yap_tx_id`, `cometbft_tx_hash`, height, block time, sender, amount, memo),
the invariant-run ids that passed before and (as a revision) after, the deadline census result and the chosen policy, the backup hash, the anchoring plan
(section 11), the statements (no treasury claim; history is internal-currency history), signer key id and signature.

### 8.2 Format options (F-M3) [D4]

- **M-A (prefer existing formats): hash-in-audit.** The manifest is a JCS document built with the canonical library (`yapbet_canonical`,
  `cf:34-110`) and hashed with a new tag; it is stored as a file and in `migration_journal`; the audit chain carries only ids, enumerations and
  its `manifest_hash` (`DEPLOYMENT_MODE_MIGRATED`, SEC-AL1 forbids numbers, V14); the existing signed `yapbet.audit-head/1` is signed once more
  at the cut and includes the audit row. No new canonical record; the manifest's own signature is a detached Ed25519 signature by the registered
  log-signing key over the hash (same key and envelope code as other records). A verifier needs the manifest file and the audit head.
- **M-B (cleaner, new format): `yapbet.migration-manifest/1`** as a signed record in the canonical library (`records.py` schema list,
  tags `cf:257-300`, vectors, section in `cf` 5.x, verifier support). Self-describing and publishable.

Recommendation [R]: M-A for the proof of concept and as the first production migration if the owner prefers no canonical-format change;
M-B if the manifest is to be a public, independently verifiable record. **Not silently invented here:** no format is added by this document, and the PoC
uses M-A with a documented, experimental JSON layout.

No `OPERATOR_NOTICE` kind and no community-log entry is added for the migration [R]: it would append a new entry to every community log, change heads,
and add an enum value (V16). Provenance is in the mode row, the manifest and the audit chain. [D7: owner may choose an in-log marker.]

## 9. Historical commitment anchoring (design section 7)

Facts: the anchor format commits one root of the latest head of every community for one UTC period, signed `>= as_of` (V15); the anchor job is not
implemented; anchoring costs fee float from `OPERATOR_FEES` through an ANCHOR address funded by a reserve transfer (existing machinery).

Design [R]:

1. **Before the cut**: a final `signed_heads` pass is run (section 4.2 step 3) so every community has a head at its last entry; the heads are listed in
   the manifest (community ids are not public: the published form lists anchor keys `H("YAPBET/v1/anchor-key", uuid16(community_id))`, `cf:657-660`).
2. **After the cut, after fee float exists**: the (unchanged) anchor machinery commits the first anchor whose period ends after the cut. Its leaves are,
   by construction, the heads that existed at the cut. The manifest declares `anchoring.first_period` and the expected leaf set; the anchor
   record is not modified and carries no migration field. [A: the anchor job exists by then; until it does, the same effect is achieved by a
   one-off script in the PoC (section 16), clearly marked experimental.]
3. **What anchoring means [V of the existing formal statement, `cf:18-19`]**: a commitment reached YapChain no later than the anchor block time. The
   provenance view and the manifest state: "heads covering entries up to {cut} were first anchored at {anchor block time}; entries before {cut}
   were recorded before this deployment was chain-backed". The tool never writes an anchor with a period earlier than the cut period and never
   claims an earlier on-chain occurrence. Verifier text for any log entry with `logged_at < cut_at` shows the pre-chain label; the labelling is derived
   from the mode row, not from the anchor.
4. Anchoring is **not** required for activation or for resuming gameplay; it is an independent later step (13) so that its dependency on the
   unbuilt anchor job and on ANCHOR address funding cannot hold the window open.

## 10. Idempotent execution and recovery (design section 8)

### 10.1 The step journal

Owner-only append-only table `migration_journal (id, migration_id uuid, step text, state text CHECK IN ('STARTED','DONE','FAILED','ABORTED'),
inputs_hash sha256, outputs jsonb, operator text, at timestamptz)`, plus a one-row `migration_run` (`migration_id`, `manifest_hash` once fixed,
`aborted_at`, ceiling time). A step is run as: read journal; if `DONE` with the same `inputs_hash`, skip; else journal `STARTED`, do it, journal `DONE`.
`inputs_hash` binds a step to the preceding manifest hash, so a changed economy invalidates later steps. The journal is not an authority for money:
all money facts are verified from ledger and chain at the step, never from the journal.

### 10.2 Steps, re-run behaviour, crash points

| Step | Content | Re-run / resume | Never double |
|---|---|---|---|
| S0 | preflight | pure read | n/a |
| S1 | raise freezes, 503 at proxy, drain worker, stop api and worker, final signed heads | raising an active freeze is a no-op (`flags` raise upsert never weakens); heads pass idempotent | n/a |
| S2 | snapshot, `snapshot_hash`, backup | re-run recomputes; `snapshot_hash` must equal the recorded one or the step fails closed (something wrote) | n/a |
| S3 | liability, optional `ISSUANCE_RETIREMENT` postings, manifest draft | retirements keyed `migration:<id>:retire:<account>`; posting key unique; recomputation shows `N` | retirement keyed |
| S4 | chain bring-up, reserve addresses declared (not registered), identity check | pure | n/a |
| S5 | operator funds (outside the tool) | the tool only waits | funding keyed by manifest total: observation counts transactions by `yap_tx_id` |
| S6 | observe, verify finality, second node, cut-height balance | pure read, repeatable | listed by id |
| S7 | manifest finalised and signed; `FUNDING_VERIFIED` journalled | signing the same canonical bytes yields the same hash; a changed input needs a new manifest id | n/a |
| S8 | four-eyes approval (second operator) | journal row | n/a |
| **S9** | **the cut transaction** (below) | one database transaction: either committed (journal `DONE` is derived from the committed mode row, not the other way round) or nothing happened | mode row `UNIQUE`; posting keys; `migration_funding_tx` PK; `UNIQUE(posting.yap_tx_id)` |
| S10 | start gateway in reconcile mode, wait for a `RESERVE` PASS after the cut | repeatable | n/a |
| S11 | post-cut verification: invariants (BACKED + `MIG-*`), snapshot comparison, receipts/log verification | pure | n/a |
| S12 | lift `settlement_frozen`, then `exposure_frozen`; start worker and api | each lift is an operator action after the PASS; a lift of an inactive flag is a no-op | n/a |
| S13+ | later, separately: deposits, withdrawals (section 12), anchoring (section 9) | independent | n/a |

**S9 sequence (single owner transaction) [R]:**

1. `INSERT deployment_mode_event (kind 'MIGRATION', ...)` (BEFORE trigger: journal `FUNDING_VERIFIED` with the same manifest hash; three freezes active; no earlier MIGRATION row).
2. `register_network(...)` with `start_height = height(first funding tx) - 1` (so the watcher re-reads the funding block and cross-checks the
   row, V9) and `register_reserve_address(...)` for HOT/COLD/ANCHOR with `nonce_baseline` (idempotent, V8).
3. Insert each funding `chain_tx` row exactly as the tool verified it (owner insert; the watcher's later read must equal it, `ON CONFLICT DO NOTHING`
   with same-fact check, V9) and the `migration_funding_tx` marker.
4. Post `MIGRATION_FUNDING` per funding transaction (`ledger/posting.post`, keys as above).
5. Write the audit event `DEPLOYMENT_MODE_MIGRATED` (ids and enumerations only, plus `manifest_hash`; V14), and the journal row.
6. COMMIT: the deferred trigger of 7.3 validates. Any failure rolls back **everything**, including the mode row; the system is exactly STANDALONE,
   frozen.

Crash cases: before commit, nothing is visible (transaction), so resume = re-run S9 (idempotent by keys; if the commit had in fact succeeded the
re-run finds the mode row and reports `DONE`). After commit and before S10..S12: the system is BACKED, frozen (`MANUAL` freezes remain), api and worker
down; resume continues at S10. A crash during S12 leaves some freezes lifted and others not; each lift is individually safe because the PASS already exists.
A crash of the funding side (operator's machine) is not a system state: the chain either has the transaction or not; observation is by id.

## 11. Final reconciliation and activation (design sections 9 and 10)

After S9:

- **Gateway RESERVE PASS** (S10): the gateway starts in reconcile mode (V17): watcher from `start_height`, reconciliation every 10 minutes plus an
  event run; classification requires everything up to `H` posted (yes: the funding postings), cursor >= `H`, on-chain `B` = mirror `M` = `N` (plus declared
  top-up), nonces equal (`reconcile/classify.py`, V10). Result recorded as a `RESERVE` run `PASS`. Over/under shows as `SURPLUS`/`SHORTFALL`, raising
  the reserve freezes with the reserve causes (they replace nothing: the `MANUAL` ones stay until an operator lifts).
- **Invariant check** (BACKED set with the amended ACC-2, plus `MIG-1..4`, AUDIT, LOG): full run after the cut, recorded.
- **Re-snapshot**: the Standalone-era components of `snapshot_hash` reproduced unchanged (C1).
- **Verification of historical artefacts**: for a random and an exhaustive sample, every old `signed_head`, `receipt`, `account_receipt`, inclusion proof and an
  export bundle verifies with the unchanged verifier (C3).
- **Standalone invariants retired**: `SA-*` are no longer scheduled; the architecture's startup refusal of chain configuration inverts
  (a migrated deployment requires it; the `YAPBET_DEPLOYMENT_MODE` assertion changes to `YAPCHAIN_BACKED` in the deployment configuration after S9, and the
  process refuses to start if it disagrees with the row, both directions).
- **Activation of the mode**: the mode row from S9 is the activation, in the same transaction as the closing postings. Before S9 the system is
  fail-closed STANDALONE by construction; the environment variable alone cannot activate (7.3).

## 12. Safe resumption and separate activation (design sections 11 and 12)

**Resumption order [R]** (each step after the one before; operator actions with audit events):

1. RESERVE `PASS` and S11 verification done.
2. Start `worker` (BACKED job selection incl. `chain_ingest`, which processes only transactions outside `migration_funding_tx`) while `settlement_frozen`
   and `exposure_frozen` still hold; confirm `chain_ingest` reports nothing for the funding transaction (C5).
3. Lift **`settlement_frozen`** (`yapbet-admin lift-freeze`): held settling steps resume; due transitions are applied in deadline order at their
   absolute deadlines (V12); a read-only observation period (the backlog size is known from the census).
4. Lift **`exposure_frozen`**: stakes, challenge locks, grants resume. Welcome grants resume only if the grant budget has been funded (D1-a: after a real
   `GRANT_BUDGET_FUNDING` deposit); otherwise refusals say budget exhausted and stay claimable.
5. Start `api`; remove the proxy 503.
6. `withdrawals_frozen` **stays** `MANUAL` and deposits stay unavailable.

**Separate activation of deposits and withdrawals (later)** [R, D8]: a distinct owner switch per capability (new append-only `capability_event`
rows read by the `requires_capability` dependency, as the architecture's gating proposes; and `withdrawals_frozen` lifted by the operator), each
with prerequisites: production signing implemented and accepted (V18), reserve funded and passing for N consecutive scheduled runs, hot cap and cold
sweep configured (`ddl:1036`), deposit-code key provisioned (`YAPBET_DEPOSIT_CODE_KEY_FILE`, arch 1.2), review thresholds set, a rehearsed
withdrawal on the localnet. Deposits before withdrawals is an option, but withdrawals are the stronger promise and need the stronger gate. A
configuration flag alone never opens either: the capability rows are owner-written events with reason.

## 13. Provenance model visible to members, abort and rollback, runbook, risks

### 13.1 Provenance

- **Appearance unchanged**: balances, history rows, receipts, market and challenge pages, comments, notifications, reputation (`forecast_score` rows keep
  their `season` strings, `ddl:2353`) and ids, timestamps and log indexes are the same rows and render the same way. Account history shows entries
  before the cut exactly as before; nothing is re-dated.
- **Technical view**: an additive read (extension of `getCapabilities`, arch 2.8, or an authenticated "economy history" page): an ordered list of
  epochs `[{mode: STANDALONE, from: INIT time, to: cut time}, {mode: YAPCHAIN_BACKED, from: cut time}]`, the cut summary (date, funded total in YAP, number
  of funding transactions with ids, `manifest_hash`, the manifest itself or its public subset), and the statement: "Until {cut} balances were internal
  credits with no external value. At {cut} the operator backed every member balance with real YAP held in the reserve; the reserve address, balance and
  funding transactions are public. Earlier records are not on-chain events."
- **Per-record labelling** is derived: `entry.created_at < cut_at` (posting `created_txid` order) = "internal epoch". Grant receipts of the
  Standalone revision (`grant-receipt/2`, `economy: STANDALONE`) stay valid and truthful as written; a verifier names them historical, not chain proofs.
  Market and challenge receipts carry no economy flag and need none (arch 2.7).
- Prevented misrepresentation: no anchor or proof is produced for pre-cut time; the anchor record is unchanged and shows its own block time (section 9).
- Member consent and notice: the terms and legal readiness for turning internal credits into redeemable claims is an owner and legal decision [D9].

### 13.2 Abort and rollback

| When | What happens |
|---|---|
| Before S9 (any step S0 to S8) | **abort is complete and free**: journal `ABORTED`; lift the three `MANUAL` freezes (Standalone lift needs only an `INVARIANT` pass, arch 2.5); restart api and worker; the economy is as before (only journal/manifest rows exist, and `ISSUANCE_RETIREMENT` postings if D1-a was used, which are valid ordinary Standalone operations and keep ACC-1; if undesired they can be reversed by new `ISSUANCE_FUNDING` under the cap). Funds the operator already sent sit on the reserve address (the operator's own key): left for a later attempt or returned by a transfer signed by the reserve key (`ABORT_REFUND`, outside the ledger because nothing was recorded). The window ceiling makes the abort the default. |
| During S9 | atomic: committed or not. |
| After S9 (point of no return) | **no rollback to STANDALONE** (the trigger forbids a second mode row; the postings have real chain facts). Faults are handled forward: reconcile fails: the BACKED reserve freezes apply and the operator resolves via the existing runbooks (`docs/spec/deployment-and-operations.md` 11a); a database restore is the existing 3-step restore with a gateway journal reimport. The pre-cut backup is an emergency copy only, and restoring it after members acted in BACKED would void their actions (an `OPERATOR_NOTICE RESTORE_FROM_BACKUP`, `cf:896-899`): never recommended once gameplay resumed. |

### 13.3 Operator runbook (summary)

1. Plan the window; run `preflight` and the census; announce.
2. Prepare funding host and key; agree manifest inputs (D1, D2, D5).
3. T0: S1 (freezes, 503, drain, stop), S2, S3, S4.
4. Fund (S5); S6; sign and approve (S7, S8); wait until the funding is final and verified.
5. S9; confirm journal and mode row; update the deployment configuration to `YAPCHAIN_BACKED` and start the gateway in reconcile mode (S10).
6. Wait for `RESERVE` PASS; S11; S12 in order; announce.
7. Later: fee float and grant budget funding by ordinary deposits; anchoring; deposits and withdrawals activation by separate decisions.
8. Failure at any step: stop, read the journal, resume or abort per 13.2; never edit ledger rows by hand.

### 13.4 Risks

| Risk | Mitigation |
|---|---|
| Double credit of the funding tx by `chain_ingest` (F-M1) | marker table and predicate; PoC negative test; `MIG-3`; `UNIQUE(posting.yap_tx_id)` |
| ACC-2 edit weakens BACKED | equivalence test over generated BACKED data; explicit migration branch; `MIG-*` |
| Deadlines lapse for members during the window | census, T1 policy, short ceiling, advance notice |
| Window overruns | hard ceiling and default abort; everything before S9 is reversible |
| Underfunded or mistyped funding | exact equality in the DB; manifest binding; no partial posting |
| Funding key or reserve key handling | separation (P8); the tool never holds keys; reserve keys in the gateway only |
| Manifest format (M-A) less verifiable than a record (M-B) | D4; either way the hash is in the audit chain |
| Production gateway signing missing | gate steps 12/13, not the cut |
| Cut transaction too large or long | tens of rows only; lock only the accounts it posts to; no member-level rows |
| Real value legal exposure | D9; this design gives no claim against YapChain and requires real funding |
| Anchor unbuilt | anchoring is a later independent step |
| Revised Standalone architecture differs | section 14 lists the dependencies |

## 14. Dependencies on the Standalone architecture (to be confirmed after its revision)

1. `deployment_mode_event` append-only with `kind`; the seal evaluated against the transaction-visible latest row; relaxation of `seq = 1` for the migration revision.
2. `ISSUANCE` contra account and `ISSUANCE_FUNDING`; its `-balance` equals the exact sum of all other balances (`SA-2`).
3. The 0012 seal must allow, inside the migration transaction only, chain-table inserts after the `MIGRATION` row (7.3).
4. The architecture's rule "BACKED `QUERIES` byte-for-byte unchanged" must admit the one ACC-2 edit (7.2) and the additive `pending_arrivals` predicate (5.3).
5. The BACKED startup check "no `ISSUANCE` account in BACKED" must read "absent, or present with balance 0 after a `MIGRATION` row" (arch 2.9).
6. Mode-aware freeze lift (arch 2.5): Standalone lift (`INVARIANT` pass) is what makes pre-cut abort possible; after the cut the BACKED lift (RESERVE pass) is used.
7. `grant-receipt/2` and the capabilities document gain the provenance epochs (13.1).

## 15. Owner decisions needed

| # | Decision | Options | Recommendation |
|---|---|---|---|
| D1 | Operator-held accounts at the cut | retire them first (`ISSUANCE_RETIREMENT`) and fund `N = L`; or fund `L + O` | retire first; fund budget, fees, equity afterwards with real YAP |
| D2 | Declared equity top-up inside the funding | allowed via manifest; or never (use the deposit path) | never; one rule, one path |
| D3 | Deadline policy in the window | T1 no deadline inside; T2 accept lapse with notice; T3 shift (rejected) | T1, window ceiling 60 minutes |
| D4 | Manifest format | M-A hash in audit plus detached signature; M-B new canonical record | M-A first; M-B if the manifest is public evidence |
| D5 | Funding memo | `YM`-prefixed memo binding the manifest hash; or none | memo, prefix `YM` |
| D6 | Approval | single operator; two operators (four-eyes) at S8 | two |
| D7 | In-log marker | none; or `OPERATOR_NOTICE` kind `MODE_MIGRATED` per community | none |
| D8 | Activation order of deposits and withdrawals | deposits first; both together; withdrawals first | separate switches; deposits only after the reserve has run clean, withdrawals after signing is built and rehearsed |
| D9 | Legal readiness and member terms for redeemable balances | proceed; or require a terms acceptance before withdrawals are available | at least a notice; acceptance gate before withdrawals |
| D10 | Whether one funding transaction is required | single; up to 8 | up to 8 |

## 16. Proof-of-concept plan (a later step, only when the coordinator says so)

Not run in this step. No containers, no localnet and no code are started or written now.

### 16.1 Environment

A **disposable real localnet** only: `gateway/localnet/yapchain_localnet.py` (4 validators plus 1 full node) with the pinned images
`yapbet-pin/yapchain:093927a` and `yapbet-pin/yapchain-cometbft:093927a`; **never build or tag `yapchain:local`** (`ops/yapchain.lock`,
`forbidden_tags`); it must `verify` the pinned binary hashes; `destroy` removes it. A disposable PostgreSQL of the same major version as CI
(scratch database, own roles via `yapbet-migrate bootstrap`). No push, no CI.

### 16.2 Experimental stand-in for the missing Standalone mode

On the experimental branch only (never merged), an **experimental migration revision** (`0099_experiment_standalone.up.sql`, not on any trunk) that
stands in for the Standalone architecture:

1. `account_kind` += `ISSUANCE`; `ledger_account` CHECKs widened for the contra account; singleton index; `posting_kind` += `ISSUANCE_FUNDING`,
   `ISSUANCE_RETIREMENT` (optional), `MIGRATION_FUNDING`; `posting_check` branches (`ISSUANCE_FUNDING`: `iss_neg=1`, one of `gb|oe` pos; the
   rest as in 7.1); the kind CHECKs (`ddl:1909-1920`) widened.
2. `deployment_mode_event`, `migration_journal`, `migration_run`, `migration_funding_tx` tables, the deferred cut trigger, and the seal reduced to
   what the PoC proves (seal of chain tables in STANDALONE, ISSUANCE kinds refused after the MIGRATION row).
3. An **experimental issuance function** (Python test helper, not a feature): `experimental_issue(tx, target, amount, reason)` = `ISSUANCE_FUNDING`
   posting; used to create the representative dataset. No cap, no API.
4. The amended Q2 (7.2) and `MIG-1..4` as extra checks inside a PoC copy of `QUERIES` (the repository's `QUERIES` is not edited on trunk), and the
   one-predicate change in `pending_arrivals` guarded by a switch so the negative test can disable it.
5. A **migration driver** `poc/migrate.py` (stand-alone script under an `experiments/` directory on the branch): preflight, freeze, snapshot, manifest
   (M-A, experimental JSON layout), funding observation through the gateway package's adapter (read-only), the S9 transaction, reconcile, verification,
   and the journal with crash injection hooks.

The prototype must **minimally** do: S0, S1 (flags only, process stops simulated by not starting api/worker), S2, S3, S6, S9, S10 (one gateway run in reconcile
mode or `serve --once` with the dev-test wallet), S11, S12 (lift in order), plus fault injection at each step boundary (kill the driver) and re-run.
Deliberately left out: UI, proxy, real operator funding host (the funding is sent by `yap` CLI from a dev-test wallet account on the localnet, which
stands in for the operator's funding key), email, production keys.

### 16.3 Representative STANDALONE dataset

Built by running the real service code (not SQL inserts) against the experimental schema with `experimental_issue` as the only currency source:
at least 12 members in 3 communities with different roles; non-zero balances (including values at both extremes: 1 yip and a large amount near 10^12);
credited and refused welcome grants (`BUDGET_EXHAUSTED` refusal remaining claimable); open markets with positions, `CLOSED` and `PROPOSED` markets, one
with an active dispute and a vote in progress; completed and voided settlements (including names-hidden); open, accepted, closed, proposed and disputed challenges
(open and matched escrow); an `UNCLAIMED` balance (a forfeit sweep); operator equity, grant budget and fees non-zero (to test D1-a and D1-b); comments,
notifications, reputation rows across two seasons; account receipts (grant) and market/challenge receipts; signed heads for every community; an audit chain of a
few hundred events. Items with deadlines are placed both outside and inside the planned window to exercise the census (T1 refuses; moving the window
passes).

### 16.4 Experiments

| E | Experiment | Expected |
|---|---|---|
| E1 | Full migration, D1-a (retire), exact single funding | all steps; PASS |
| E2 | Full migration, D1-b (fund all), two funding transactions | PASS; two closing postings |
| E3 | Underfunding by 1 yip; overfunding by 1 yip; wrong sender in R; wrong memo; non-final block | cut refused each time; no row written |
| E4 | Crash injection before and after each step and inside S9 | resume or abort per 10.2; state always STANDALONE-frozen or BACKED-frozen |
| E5 | Negative test: `pending_arrivals` without the marker predicate | the funding is picked up (documented failure); with the predicate: ignored |
| E6 | Run the worker's `chain_ingest` after the cut | nothing for the funding transaction; later an unrelated deposit is processed normally |
| E7 | Try to flip the mode by only changing the environment variable, or inserting the mode row alone | refused (startup assertion; deferred trigger) |
| E8 | Post-cut `ISSUANCE_FUNDING`, a second `MIGRATION` row, `MIGRATION_FUNDING` with a replayed tx | all refused |
| E9 | Abort before S9, restart in Standalone; abort after funding, funds on the reserve address | economy unchanged; reuse or `ABORT_REFUND` |
| E10 | Deadline census and T1 refusal; resumption order and due transitions after the lift | census lists exact items; transitions apply with original deadlines |
| E11 | Restore the pre-cut backup into a scratch database and re-run S0 | succeeds (pre-cut rollback viability) |

### 16.5 Measurable success criteria

- **C1 identifiers and timestamps unchanged**: after S11 the Standalone-era components of `snapshot_hash` equal those of S2 (every user, membership,
  community, market, prediction, challenge, dispute, comment, notification, receipt, log entry, signed head, audit event, posting and entry row
  digest; counts equal; ids and `created_at` columns byte-identical); the only differences are the declared additive rows (mode row, journal, marker, chain
  rows, the closing postings and entries, one audit event). Count of rewritten historical rows = 0.
- **C2 reconciliation PASS**: a `RESERVE` run `PASS` with `chain_balance = mirror_balance = N` and nonces equal; `explained_low = explained_high = N`.
- **C3 receipts and commitments verify**: 100 percent of old receipts, signed heads, inclusion proofs and an export bundle verify with the unchanged verifier and
  keys; a recomputed audit-chain and log-chain pass in `invariant_check` (AUDIT, LOG).
- **C4 no double credit**: exactly one posting per funding `yap_tx_id`; `balance(ISSUANCE) = 0`; `sum(MIGRATION_FUNDING) = N`; `mirror = L + O` (BACKED identity)
  after the cut; zero member balance deltas (every `MEMBER` balance equals its snapshot value); `chain_ingest` produced no deposit row for the funding.
- **C5 invariants**: full BACKED set plus `MIG-1..4` pass; Standalone `SA-*` not scheduled; the amended ACC-2 flags a crafted bad `CHAIN_RESERVE` debit
  (negative test) and equals the old predicate on generated BACKED data (equivalence test).
- **C6 fail-closed**: E3, E7 and E8 all refused; E4 shows no state other than the two safe ones.
- **C7 window**: wall-clock of S1..S12 on the dataset and the number of statements/locks in S9 recorded (target: S9 under a few seconds; whole procedure
  under the ceiling excluding the human-paced funding wait).
- **C8 provenance**: the technical view data (epochs, cut summary) generated from the mode row and manifest reproduces the manifest values.

### 16.6 Outputs of the PoC

A report in `docs/research/` on the branch, the dataset generator, the driver and the experimental revision on the experimental branch (not merged),
and a list of findings against this design (especially the ACC-2 equivalence result, the ACC-15 no-change result and the `pending_arrivals` experiment).
