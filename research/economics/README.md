# research/economics — M0.2 market-economics simulator

Research code for **M0.2 — market economics & simulation**. It is not a production implementation.
Findings: [`docs/research/m0.2-*.md`](../../docs/research/), starting with the
[recommendation](../../docs/research/m0.2-recommendation.md).

> **Synthetic behaviour is not evidence of real user behaviour.** Agents here are stress tests for the
> mechanisms, built from a simple Bayesian signal model. Nothing in the results predicts what YapBet
> communities will actually do, and no result here (calibration, void rates, transfers) is evidence of
> user retention.

## Inputs from M0.1 (kept from the M0.1 placeholder)

- Candidate mechanisms to compare (not exhaustive): parimutuel pools; peer-to-peer fixed odds
  ("I give you 3:1"); automated market makers (CPMM as used by Manifold, LMSR); probability-only
  forecasts scored with a proper scoring rule and no stake.
- Constraints: thin markets (3–20 participants), play money with no cash value, solo operation, no
  on-chain market logic (YapChain v2 has no contracts), the product must remain understandable to people
  who never traded.
- Questions listed in [`docs/architecture/chain-integration-concepts.md` §4](../../docs/architecture/chain-integration-concepts.md#4-questions-handed-to-m02-economics-and-later-milestones)
  and in `docs/product/feature-inventory.md`.
- Avoid mechanisms whose main effect is to encourage more frequent or larger bets.

## Requirements

- CPython ≥ 3.11 (results were produced with **3.14.10**).
- **No third-party dependencies.** Standard library only: `fractions` and `decimal` for exact and
  high-precision reference arithmetic, `unittest` for tests. There is nothing to pin or install.

## Reproduce

Run from this directory (`research/economics/`):

```sh
python3 -m unittest discover -s tests -t .        # unit and property tests, ~1 s
python3 -m yapbet_sim.experiments --quick         # smoke run of every experiment -> out/quick/
python3 -m yapbet_sim.experiments                 # full run (~6 min on one core) -> results/, out/raw/
python3 -m yapbet_sim.experiments --only E1b,E10  # selected experiments
python3 -m yapbet_sim.report                      # results/E*.json -> results/summary.md
```

Root seed `20261201`. Every random stream is derived from `(seed, labels…)` with SHA-256
(`yapbet_sim/rng.py`), so results do not depend on experiment order. Each market's event and population
depend only on the market index and population settings, not on the mechanism, so mechanisms are compared on
identical events and identical agents.

## Layout

| Path | Content |
|---|---|
| `yapbet_sim/chain.py` | Confirmed YapChain v2 testnet-2 constants; minimal Transfer execution model (nonce, window, fees, creation surcharge, `executed` history) |
| `yapbet_sim/mechanisms/parimutuel.py` | Pari-mutuel pool: exact integer settlement, void rules, largest-remainder residuals |
| `yapbet_sim/mechanisms/lmsr.py` | LMSR with 60-digit `decimal` reference arithmetic; charges rounded up, proceeds down |
| `yapbet_sim/mechanisms/cpmm.py` | Fixed-product (FPMM) AMM; integer-only, fully collateralised by complete sets |
| `yapbet_sim/mechanisms/clob.py` | Binary order book with complete-set matching |
| `yapbet_sim/mechanisms/fixed_odds.py` | Bookmaker model with optional liability cap |
| `yapbet_sim/mechanisms/wagering.py` | Proper scores; weighted-score wagering mechanism (exact rationals) |
| `yapbet_sim/mechanisms/challenge.py` | Multi-taker challenge (simulation) and `TwoPersonChallenge` lifecycle state machine (MVP specification model) |
| `yapbet_sim/integration.py` | Per-market chain cost for I0, I1 (shared / per-market escrow), I2, I4 — none selected; fee planner for on-chain payouts and I2 withdrawals |
| `yapbet_sim/model.py` | Event/signal model and the ten participant behaviours |
| `yapbet_sim/runner.py` | One market under one mechanism → metrics; asserts trader net + operator net = 0 |
| `yapbet_sim/settlement.py` | Double-entry ledger; nonce-bound payout outbox; naive outbox; fault-injecting network; shared vs per-market escrow queues |
| `yapbet_sim/reputation.py` | Season leaderboards (profit, Brier, log, peer, skill-vs-prior), farming, sample size |
| `yapbet_sim/experiments.py` | Experiments E1–E18b (definitions and parameters); E14–E18b focus on 2–10 participants and on-chain settlement |
| `yapbet_sim/report.py` | Renders `results/summary.md` |
| `tests/` | Unit and property tests |
| `results/` | **Tracked** compact aggregates (`E*.json`, `summary.md`) |
| `out/` | **Ignored** raw per-market records (`out/raw/*.jsonl`, >100 MB) and quick runs |

## Model in one paragraph

Each market has K outcomes, a public prior and a true outcome drawn from it. Eight signals arrive at random
times during the market; a signal shows the true outcome with probability 0.65. Each agent sees each signal
with its own probability (informed and late 0.5, overconfident 0.25 with log-likelihoods ×3, crowd and
contrarian 0.1, random 0). Calibrated agents hold the exact Bayes posterior. Behaviours: informed, random,
overconfident, crowd follower, contrarian, late entrant (acts only in the last 10 % of the market),
whale (20× bankroll, stakes 50 %), coordinated ring (several accounts stake on the least-likely outcome
early), inactive. Bankrolls are 100 YAP, equal or Pareto(1.5). Default stake is 10 % of bankroll. Money is
integer yip everywhere; beliefs are floats (behaviour only).

## Rounding rules (explicit)

| Mechanism | Rule |
|---|---|
| Pari-mutuel | `floor(D·S_i/W)`; residual (< #winners yip) by largest remainder, ties by earliest stake then id |
| WSWM | exact `Fraction` payouts, floored; residual by largest remainder, ties by submission order |
| LMSR | buyer pays `ceil(ΔC)`, seller receives `floor(ΔC)`; shares are integers |
| CPMM | new pool balance `ceil(Π_old / Π_others)`; fee `floor(x·bps/10⁴)` |
| CLOB | prices on a 10 000-yip tick; execution at the resting price |
| Fixed odds | odds in floor basis points; payout `floor(s·odds/10⁴)` |

## Limitations

- Synthetic agents with hand-chosen parameters. No learning, no strategic waiting, no social effects
  (friendship, rivalry, reputation concerns) and no real disagreement structure.
- One signal model (conditionally independent signals). Real information is correlated.
- The aggregate forecast for scoring and WSWM is a plain (wager-weighted) mean of reports. Better pooling
  (e.g. log-odds pooling with extremising) would likely do better at large n; it is not explored.
- The chain model covers only the Transfer semantics needed for settlement: no signatures, blocks, issuance
  or real latency.
- The LMSR uses Python `decimal`. A production implementation would need its own deterministic
  fixed-point `exp`/`ln`, which is not provided here.
