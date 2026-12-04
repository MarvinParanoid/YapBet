# STANDALONE to YAPCHAIN_BACKED migration: proof of concept results (EXPERIMENTAL)

**EXPERIMENTAL. Never merged.** Branch `experiment/standalone-migration` (from `5f9de1a`). Design: `standalone-migration-design.md`
(section 16 is the plan executed here). Date: 2026-12-04. Raw results: `poc/results/results.json`. Code: `poc/` (driver, dataset,
invariants, chain tools, runner), revision `backend/migrations/versions/0099_experiment_standalone.py` and its SQL, and three small
experimental edits to `backend/src` (`ledger/contracts.py`, `ledger/posting.py`, `transfers/deposits/ingest.py`).

Labels: **[V]** verified by an experiment in this run; **[A]** assumption or stand-in; **[U]** unproven.

## 1. Setup

- Disposable real localnet: `gateway/localnet/yapchain_localnet.py` project `yapbetmig`, ports from 44657, subnet `172.31.252`, pinned images
  `yapbet-pin/yapchain:093927a` and `yapbet-pin/yapchain-cometbft:093927a` (4 validators + own full node), source fetched by SHA into the
  scratchpad. No image built or tagged; `yapchain:local` untouched. Own PostgreSQL container `postgres:18.1@sha256:1090bc3a...`
  (port 55433). Both torn down at the end.
- Stand-in for the missing Standalone mode (design 16.2): `ISSUANCE` contra account, kinds `ISSUANCE_FUNDING`, `ISSUANCE_RETIREMENT`,
  `MIGRATION_FUNDING`, `deployment_mode_event`, `migration_journal`, `migration_funding_tx`, chain-table seal, mode-row guard and
  deferred cut trigger, `posting_check` extended by one additive `WHEN`. **[A]** no issuance cap, no mode-row backfill (no row = BACKED), no
  startup assertion of `YAPBET_DEPLOYMENT_MODE`.
- Defaults used for D1 to D10 (assumptions): D1 retire operator accounts first (E2 uses fund-all), D2 no equity top-up, D3 T1 with a
  60-minute ceiling plus 15 minutes margin, D4 manifest M-A (JCS-style JSON, hash, detached signature by the log-signing key, hash in the
  audit event; **not** a canonical record), D5 funding memo bound to the manifest hash, D6 second operator approval (journal row only),
  D7 no in-log marker, D8 withdrawals stay frozen (not activated), D9 not exercised, D10 up to several funding transactions (E2 uses two).
- Dataset (built through the API and ledger services; money only from `experimental_issue`): 14 users, 15 memberships, 3 communities,
  markets settled 3 / closed 1 / proposed 1 / disputed 1 / open 1, challenges settled 1 / open 1 / accepted 1 / disputed 1, 16 predictions,
  4 settlements, 3 disputes, 2 comments, 82 notifications, 30 market and challenge receipts, 73 log entries and signed heads, 43 postings,
  12 audit events, welcome grants credited 2 / refused 1 (`BUDGET_EXHAUSTED`), an `UNCLAIMED` balance (forfeit sweep), all operator
  accounts non-zero, a member with 1 yip. Scale is one tenth of a YAP-sized figure: `L` = 64.323464 YAP, `O` = 50.676553 YAP.
  Build time 0.7 s. **[U]** `forecast_score` has no rows (no scored settlement was produced), `account_receipt` has none (the grant claim
  was made at the ledger layer, no chain-free grant receipt exists, design F4): reputation, season history and account receipts are not
  exercised by data.

## 2. Experiments and results

| E | What | Result |
|---|---|---|
| E1 | full migration, D1-a retire, one funding tx (alice) | **[V]** completed S0 to S12 in 8.1 s wall; RESERVE `PASS` (`chain_balance` = `mirror_balance` = `explained_low` = `explained_high` = 64 323 464 yip); BACKED invariants (incl. ACC-2 amended, ACC-15 unchanged, `MIG-1..4`, ACC-10, AUDIT, LOG) empty; a prediction by an existing member works after resumption (201) |
| E2 | D1-b fund-all, two funding txs (alice, carol) | **[V]** 2 `MIGRATION_FUNDING` postings, `N` = 115 000 017 yip, ISSUANCE 0, PASS, identity holds |
| E3 | funding faults | **[V]** real underfunding by 1 yip refused at S6, nothing written; crafted cuts refused by the database: chain tx 1 yip short (`ISSUANCE balance is -1`), 1 yip over (refused by the `ledger_account` contra CHECK, ISSUANCE cannot become positive), manifest total differs, sender inside the reserve, no `FUNDING_VERIFIED` journal row, freezes not active; each left the state exactly STANDALONE |
| E4 | crash at 19 points and resume | **[V]** every crash point resumed to the same final state: one funding tx on chain (no double send, recovery by memo/sender/amount scan), one `MIGRATION_FUNDING`, one mode row; before commit nothing visible, after commit BACKED; PASS and C1 hold. Found and fixed: key creation in S4 was not re-runnable |
| E5 | marker predicate | **[V]** without the predicate `pending_arrivals` returns the funding tx and `chain_ingest` raises `duplicate key value violates unique constraint "posting_yap_tx_id_key"` (no second credit, no deposit row; the exception stops the ordered pass: head-of-line blocking); with the predicate the funding tx is invisible |
| E6 | `chain_ingest` after the cut | **[V]** an unrelated 3 YAP transfer was recorded by the watcher and ingested as an ordinary `SUSPENSE` deposit; the funding tx got no deposit; reconciliation after it `PASS` (67 323 464 = mirror); BACKED invariants empty |
| E7 | flip attempts | **[V]** mode row alone refused (journal), `chain_network` insert while STANDALONE refused (seal), mode row with journal and freezes but no ledger facts refused at commit (`ISSUANCE balance is -115000017`). **[U]** the environment-variable-only flip: the startup assertion is not built |
| E8 | after the cut | **[V]** `ISSUANCE_FUNDING` refused (mode), a second `MIGRATION` row refused, `MIGRATION_FUNDING` replay refused (`UNIQUE(yap_tx_id)`), direct balance update refused |
| E9 | abort before S9 | **[V]** after a verified funding, abort restored STANDALONE; the snapshot components equal S2; gameplay works (prediction 201); the funds stay on the reserve address (64 323 464 yip on chain, not in the ledger); a cut after abort is refused (no freezes). **[A]** the abort lifts MANUAL freezes as owner; the Standalone lift rule (architecture 2.5) is not built |
| E10 | deadline census (T1) | **[V]** a market closing in 20 minutes makes the preflight refuse (census lists it); nothing frozen |
| E11 | restore pre-cut backup | **[V]** `pg_dump -Fc` of S2 restored into a scratch database; preflight passes (revision, STANDALONE, invariants, `L`) |
| E12 | ACC-2 amendment | **[V]** on BACKED data (3 deposits) original and amended results are equal (empty); crafted `RESERVE_LOSS` debit and an unmarked `MIGRATION_FUNDING` are flagged by both; a marked `MIGRATION_FUNDING` is flagged by the original and accepted by the amended query |

## 3. Success criteria

- **C1 identifiers and timestamps unchanged [V]**: 82 tables compared (every table except the operational and additive ones listed in
  `poc/migrate.py` `EXCLUDED`; posting, entry and audit_event restricted to the S2 row set; ledger accounts of members and escrows,
  unclaimed included, with balances). `tables_differing = []`, `snapshot_hash` before = after (E1, E2, E4), per-community heads and log tails
  equal, audit prefix hash equal. The migration adds only: mode row, journal rows, marker row, chain rows, the closing posting(s) and
  entries, one audit event. Excluded by definition and checked by totals instead: operator accounts, `ISSUANCE`, `CHAIN_RESERVE`.
- **C2 reconciliation PASS [V]** (gateway `Reconciler`, MANUAL run, real localnet): E1, E2, E4, E6.
- **C3 receipts and commitments verify [V, partly]**: all 30 market and challenge receipts verify by signature with the registered key;
  community logs against signed heads (LOG), audit chain (AUDIT), settlement determinism (ACC-10) pass after the cut. **[U]** inclusion
  proofs, export bundles and the standalone verifier tool were not run; no account receipts exist in the dataset.
- **C4 no double credit [V]**: one posting per funding `yap_tx_id`, `balance(ISSUANCE)` 0, `sum(MIGRATION_FUNDING)` = `N`, mirror = `coverage_base` +
  operator funds, member balances equal the snapshot, no deposit row for the funding (E1, E2, E4, E5, E6).
- **C5 invariants [V]**: BACKED set plus `MIG-1..4` empty after every migration; ACC-15 passed with no text change; ACC-2 amendment
  equivalent (E12).
- **C6 fail-closed [V]**: E3, E7, E8, E9 as above. **[U]** startup assertion.
- **C7 window [V at this scale]**: E1 S1 to S12 = 8.1 s wall. S9 (the cut transaction) = 8 ms; S2 snapshot incl. `pg_dump` = 0.10 s; S4 1.8 s and S6 2.5 s
  and S10 2.5 s are chain waits (key creation through the CLI container, finality blocks, watcher and reconcile). The human-paced funding is excluded.
  **[U]** behaviour at production data volume, lock contention with live traffic and a longer snapshot are not measured.
- **C8 provenance view [U]**: the data exists (mode rows, manifest file, journal) and the manifest values were produced, but no technical-view
  endpoint was built or compared.

## 4. Defects and design changes found

1. **Memo format**: the pinned `yap` CLI signs text memos only (`SigningFailed: the CLI takes the memo as text`). Design D5 changes from a binary
   `YM 0x01 || hash` to the text memo `YM1:<64 hex digits of the manifest hash>` (68 bytes, within the 128-byte limit). Still a new convention (owner decision D5).
2. **S4 was not re-runnable** (E4): `yap keys create` fails when the name exists. Fixed by listing first; the design's "each step re-runnable" needs this per step.
3. **E5 refines F-M1**: without the marker the result is not a second credit but an exception from `UNIQUE(posting.yap_tx_id)` on every ingest pass,
   which stalls the ordered arrival queue (poison pill). The marker predicate is still required; the unique index is the backstop.
4. **Retirement order**: the retirement postings are made before the snapshot (S1b before S2), not after, so the snapshot and manifest describe
   the state that is funded. Operator accounts, `ISSUANCE` and `CHAIN_RESERVE` are excluded from the unchanged-digest by definition.
5. **Overfunding by one yip** is refused by the contra-account CHECK before any posting check: the defence is in depth, not only the cut trigger.
6. **Cut trigger confirmed workable**: mode row first, chain registration and chain rows next, closing posting, deferred check. The watcher re-reads the
   funding block from `start_height = height - 1` and reports it as `already` recorded (the owner-inserted row equals the chain fact).
7. **Existing BACKED suites**: `tests/ledger`, `test_ledger_posting`, `freeze`, `transfers/deposits` = 202 pass, 5 fail. The five enumerate the posting-kind and
   account-kind catalog (`test_one_account_per_owner_and_per_singleton`, `test_a_wrong_shape_is_refused_at_commit_for_every_kind` for the three new kinds,
   `test_every_vector_case_is_replayed`): expected, they need cases for the new kinds. No behavioural BACKED regression was found.
8. The `ISSUANCE` singleton had to be special-cased in `ledger/posting._owner`; adding it to `SINGLETON_ACCOUNT_KINDS` changes every singleton bootstrap
   (seven becomes eight) and breaks the fixtures that assume seven.

## 5. Unproven or stand-in

- The funding key is a localnet dev-wallet key signed through the pinned CLI inside `chain_tools.py`: operator key separation (P8) is not demonstrated;
  production signing in the gateway does not exist.
- Standalone itself is a stand-in (no cap, no mode backfill, no `SA-3`, no startup assertion, no API gating, no `grant-receipt/2`).
- api and worker were not run as processes; the freeze and drain are DB-level (flags raised, final signed heads), the 503 at the proxy and process stops are not exercised.
  No live traffic or concurrency during the window was tested.
- The T1 census was tested for a market closing inside the window only; due transitions after the lift were not exercised beyond a prediction (E1) and
  the worker replay guarantee is taken from the existing spec (V12 of the design).
- Anchoring (design 9) was not run: no anchor job exists. Deposits and withdrawals activation (design 12) was not run.
- Manifest M-A was signed but not verified by an independent verifier; no canonical record exists for it.
- Reputation, seasons and account receipts: no data in the dataset (section 1).
- Scale: 14 users, tens of rows per table.
- Four-eyes approval is a journal row, not an enforced second identity.

## 6. Reproduce

`cd backend && export YAPBET_TEST_PG_URL=postgresql://postgres:<pw>@127.0.0.1:55433/postgres PYTHONPATH=..:. && uv run python -m poc.run_poc [E1 E2 ...]`
with the localnet configuration path in `poc/run_poc.py` (`CFG`). The gateway virtualenv (`cd gateway && uv sync`) is needed by `poc/chain_tools.py`.
