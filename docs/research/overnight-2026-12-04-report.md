# Overnight report — M1.8 completion and Standalone alpha preparation (2026-12-04)

Status: **review gate** — nothing below is approved production work. Nothing was pushed, deployed or merged into `main`
except the M1.8 acceptance documentation; YapChain, its pin, the real VPS, the public demo and the ecosystem page were not
touched. Labels: **[V]** verified fact (code, test or run), **[E]** experimental finding (isolated branch, disposable
infrastructure), **[A]** assumption, **[R]** recommendation.

## 1. M1.8 acceptance status

**[V] Complete locally at `4b229cf` on `main`** (67 commits above `origin/main` `13932f8`), awaiting owner acceptance.
Report: [m1.8-resolution-disputes-report.md](m1.8-resolution-disputes-report.md). All 17 acceptance criteria PASS.

## 2. Final regression (fresh infrastructure, merged `main`)

| Run | Result [V] |
|---|---|
| Backend full suite ×2 (PostgreSQL 18.1 by digest) | **1 977 passed** each, 0 failed, 0 skipped; 53 888 / 53 987 OpenAPI responses validated |
| Lint, mypy strict, import contracts (5), generators 0005–0011 | clean |
| Gateway (fake chain C1, not real-chain evidence) | 302 passed, 2 environment skips; lint failure on one long line from the D118 test update fixed in `fe51d97` (assertion split, no check removed) |
| Spec, vectors, independent Node verifier (133/187, 0 failures), schemas, `libs/canonical` (422), links (1 375, 0 broken) | pass |
| **Real localnet, fresh and funded, M1.2–M1.8** | **50 passed, 1 skipped (F5, by design)**; reconciliation **PASS** at height 169, chain = mirror = 2 020 000 000 yip; leak crawl 882 requests, 0 findings |

**Remaining blockers for M1.8: none.** Owner acceptance and the publication gate remain.

## 3. Standalone architecture proposal

[standalone-architecture.md](standalone-architecture.md) (revised after an independent review that found citation
errors, missed chain touchpoints, a tautological invariant, seal-bypass and fail-open gaps and an underestimated effort;
all adopted).

- **[V] Coupling is small:** the backend never imports the gateway; API and worker start without a chain process or chain
  key; community log, signed heads, market/challenge receipts, proofs and audit chain are chain-free. The fake-chain stack
  is test-only and must not ship.
- **[V] Three blockers:** issuance has no source (only `CHAIN_RESERVE` may go negative; `posting_check` refuses unknown
  kinds); grant receipts require a `chain_network` row; freezes can only be lifted after a RESERVE PASS.
- **[R] Proposal:** an append-only, owner-written `deployment_mode_event` row (exactly one INIT, fail-closed: no row ⇒ no
  posting; `init-mode` only on a zero ledger; no downgrade below 0012 once a row exists); the environment variable only
  *asserts* the DB mode, so a flag can never convert currency; an `ISSUANCE` contra account and `ISSUANCE_FUNDING` posting
  kind into the grant budget only, with an immutable cap in the INIT row (raise by reviewed revision); Standalone
  invariants (`SA-*`) replace the reserve identity; YAPCHAIN_BACKED proven unchanged by a golden hash of the old
  `posting_check` body plus a differential test of every existing posting kind; chain-only endpoints answer 404
  `NOT_AVAILABLE_IN_MODE`; a public `/capabilities`; no account receipts in Standalone v0.1; optional signed
  `economy-statement/1` as the only external check on issuance. Threat model stated: the seal protects against app roles
  and bugs, not the database owner.

## 4. Implementation gap analysis

[alpha-scope-matrix.md](alpha-scope-matrix.md) and the architecture change list. **[V]** gaps for a real alpha beyond
Standalone itself: **no real e-mail transport** (only log/file sinks — nobody can log in in production); the **D86
consent-draft revision API** is absent; no daily signed audit-head job; 138 of 170 OpenAPI operations have routes (missing:
boards/seasons, profile, export/deletion, notification preferences, a few edits); no PF-01/02 exclusion rule.
**[R] Effort:** Standalone core 36–50 person-days (independent review: realistic 40–55), equal to about 4–8 engineering
calendar days at this project's measured pace (see §9).

## 5. Migration design and experimental evidence

[standalone-migration-design.md](standalone-migration-design.md) and
[standalone-migration-poc.md](standalone-migration-poc.md) (EXPERIMENTAL; code on `experiment/standalone-migration`,
`64922f9`, never merged).

- **[R] Design:** journalled steps S0–S13 in a short maintenance window; reversible until one atomic owner cut
  transaction; operator funds exactly N real YAP from its own address; gateway-grade funding verification; closing posting
  `CHAIN_RESERVE(−N)/ISSUANCE(+N)`; the mode row, chain rows and closing posting in the same transaction with a deferred
  check (ISSUANCE = 0, funded total = manifest, freezes active, verified-funding journal row); no member-level reposting,
  identifiers and timestamps untouched; anchoring of historical commitments later, never presented as proof of earlier
  on-chain occurrence; deposits and withdrawals activated separately.
- **[E] PoC on a disposable real localnet (pinned images):** full migration 8.1 s (cut transaction 8 ms) at toy scale (14
  users); reconciliation PASS, chain = mirror = N; **82 tables byte-identical** before/after; crash injected at 19 points
  resumes to the same result with exactly one funding tx and one closing posting; under/over-funding and six crafted bad
  cuts refused; abort before the cut restores the economy; amended ACC-2 equals the original on BACKED data and still
  flags bad debits. **Found:** without a marker predicate the funding tx stalls deposit ingestion (unique index prevents a
  double credit); the pinned CLI signs text memos only (memo `YM1:<manifest hash>`). **Unproven:** the real Standalone
  mode, operator key separation, live traffic during the window, seasons, account receipts, anchoring, independent
  manifest verification, scale.

## 6. P0/P1/P2/P3 requirement matrix

[alpha-scope-matrix.md](alpha-scope-matrix.md): **99 requirements — 57 P0, 18 P1, 16 P2, 1 P2/P3, 9 P3** [R]. P0 keeps
every existing admission gate and D42 requirement (no silent waiver); external-chain gates move to P2 only where genuinely
inapplicable to Standalone (M1.4, chain parts of M1.9/M1.11/M1.12, reserve reports, anchors, wallet screens, second
observer, L12–L16). P1 during the alpha: boards/profiles, self-service export/deletion (operator runbook is the P0 form),
PF-01/02, passkey UI, task e-mails, verification CLI.

## 7. Minimal frontend scope

[frontend-alpha-plan.md](frontend-alpha-plan.md): 28 screens (26 needed at admission), based on `demo/` (~5 400 of 11 700
lines reused with edits, ~2 000 lines of CSS re-tokened), YapChain-Ecosystem graphite + `#c8ff3c`, IBM Plex; generated
OpenAPI client; Playwright against the real API without a node. Copy rules: YAP shown normally, no simulation banners,
internal nature disclosed only in onboarding, rules and technical views; no mode encoded in history rows. PF-05/06/07 need
no backend; PF-01/02 does.

## 8. Preliminary resource measurements

[standalone-benchmark.md](standalone-benchmark.md) — **PRELIMINARY PROXY** [E] (no Standalone mode, test-funded
balances, 720× test clock; harness on `experiment/standalone-benchmark`, `72e7643`; raw results in `/tmp/bres`, not
committed). API + worker + PostgreSQL + Caddy under one shared limit, 1 pinned core:

| Profile | idle | 20 VUs | burst | stress | OOM | correctness |
|---|---|---|---|---|---|---|
| 1024 MiB | 177 MiB | 343 MiB | 401 MiB | 526 MiB | 0 | verify PASS |
| 768 MiB | 177 MiB | 337 MiB | 404 MiB | 522 MiB | 0 | verify PASS |
| 512 MiB | 177 MiB | 311 MiB | 367 MiB | 474 MiB (92 %) | 0 | verify PASS |

CPU 9 % at the alpha's load, knee 40–60 VUs (≈ 90–125 req/s); baseline p95 under 50 ms for reads; restarts recover in
1–3 s with no duplicate settlement. Under a CFS quota (time-shared vCPU) p95 at 60 VUs rose from 181 ms to 557 ms — busy
neighbours are the main risk. **[R]** On the 1 vCPU / 2 GiB / 30 GB candidate: budget 768 MiB (1024 if possible) for the
stack beside 650–700 MiB of other apps; 512 MiB has no margin for backups, monitoring and a later gateway. The 24-hour
soak procedure is written and not run.

## 9. Revised roadmap and critical path

[alpha-roadmap.md](alpha-roadmap.md). One effort scale: engineering calendar days (ECD), calibrated from this repository
(M1.5–M1.8 each about half a calendar day from plan to gate with parallel streams). **Critical path [R]:** owner gate G0
→ Standalone spec and contract freeze CF1 → frontend foundation → screens → full-stack check; the legal/owner chain (D42's
six items, counsel, D38/D39, rules text with a native RU read) runs in parallel and is about as long.

## 10. Recommended parallel streams

| Stream | Content | Realistic ECD [R] |
|---|---|---|
| A | M1.9 alpha essentials: e-mail transport, D86, Standalone audit heads, deposit-code column drop, export/deletion runbook, carry-over checks | 6–9 |
| B | Standalone backend (mode, issuance, invariants, API) + migration spike; production migration later | 5–9 + 3–6 |
| C | Production frontend (two to three streams) | 22–36 |
| D | Benchmark and deployment preparation (Compose, backups/restore drill, monitoring) | 5–9 |

Contract freezes CF1 (mode/capabilities), CF2 (D86), CF3 (staff economy ops), CF4 (mode-neutral history); only B touches
`posting_check`, posting kinds, invariants and freeze code; revisions 0012–0013 B, 0014–0015 A.

## 11. Estimated time to alpha (first admission, from 2026-12-04)

| Case | First admission [A on counsel duration] |
|---|---|
| Optimistic | 2026-12-31 to 2027-01-04 (lower bound) |
| Realistic | **2027-02-03 to 2027-02-10** |
| Pessimistic | 2027-03-22 to 2027-04-10 |

The calendar chain (counsel and owner decisions), not the code, is the more likely cause of a miss.

## 12. Decisions requiring owner approval

Consolidated in [alpha-roadmap.md §5](alpha-roadmap.md) (25 rows). **Blocking engineering start:** (1) accept bounded
internal issuance in Standalone (amends the accepted "nothing can mint YAP" invariant); (3) issuance into the grant budget
only; (15) frontend theme — dark only saves 3–5 days; (25) one blanket authorization of the alpha milestones; plus scope
confirmations (13: PF-01/02 and boards as P1; 16: frontend capacity) and (11) production database starts fresh.
**Blocking admission, calendar-bound — start now:** e-mail processor (D38), hosting and region (D39), off-site backup and
alert channel, retention (D9), the alpha legal set (D42 complete policy + six D116 items, proportionate legal review,
rules/privacy text with native RU read, D87 list). **Migration (D1–D10):** defaults sufficed for the spike; needed before
the beta. Plus M1.8 acceptance and its publication.

## 13. Commits, branches and artifacts

| Where | What |
|---|---|
| `main` (local) `4b229cf` | M1.8 complete: report, evidence, final regression (`fe51d97` lint fix) |
| `research/overnight-2026-12-04` (this branch) | all overnight documents for review, docs only |
| `research/standalone-arch` `99ca39c` | architecture (revised) |
| `research/alpha-scope` `dec0f34`, `f679249` | scope matrix, frontend plan |
| `research/alpha-roadmap` `86cb401` | roadmap |
| `experiment/standalone-migration` `64922f9` | migration design + **experimental** PoC code (revision 0099 stand-in, `poc/`), never to be merged |
| `experiment/standalone-benchmark` `72e7643` | benchmark harness (`tools/benchmark/`) and results doc, never to be merged |
| `/tmp/bres` | raw benchmark results (not committed) |

## 14. Cleanup

Working trees clean; no YapBet containers, localnets or volumes running; worktrees kept for review:
`~/Projects/YapBet-{standalone-arch,alpha-scope,roadmap,migration-poc,benchmark,overnight}` (removable after review).
Nothing pushed.
