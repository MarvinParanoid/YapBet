# ADR-0004: Production integration direction: H1 with staged path

- Status: **Proposed — owner decision D3**
- Date: 2026-12-01 (M0.3)
- Details: [chain integration](../chain-integration.md)

## Context

M0.1/M0.2 left the integration open among I1, I2, I4 (I3 excluded). YapChain v2 has no escrow; per-stake transfers are public and cost fees; no browser SDK exists.

## Decision

Adopt H1: reserve-backed internal ledger for play, self-custody exit (deposits from / withdrawals to user-controlled addresses), public reserve, daily public anchoring of the evidence log. Stages S0 (points) → S1 (anchoring) → S2 (YAP communities) → S3 (exit) → S4 (optional research). Points are never migrated or converted.

## Consequences

Good onboarding and privacy; low chain volume; honest custody during play, bounded by an exit right and hot-wallet caps. Per-stake public auditability (I1/I4) is given up.
