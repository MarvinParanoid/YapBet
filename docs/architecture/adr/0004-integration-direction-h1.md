# ADR-0004: Production integration direction: H1 with staged path

> **Superseded in part by the [YapChain-first architecture](../yapchain-first.md) (M0.5.1, 2026-12-02):** for the first alpha the owner made YapChain mandatory; the model is re-evaluated as Model A (reserve-backed YAP ledger with self-custody exit), proposed as D3′.

- Status: **Accepted (owner, 2026-12-01) — D3, with constraints**
- Date: 2026-12-01 (M0.3; revised at M0.3 acceptance)
- Details: [chain integration](../chain-integration.md)

## Context

M0.1/M0.2 left the integration open among I1, I2, I4 (I3 excluded). YapChain v2 has no escrow; per-stake transfers are public and cost fees; no browser SDK exists.

## Decision

Adopt H1 as the planned integration direction: reserve-backed internal ledger for play, self-custody exit (deposits from / withdrawals to user-controlled addresses), public reserve, periodic public anchoring of the evidence log. Stages: S0 non-convertible points → S1 anchoring → S2 reserve-backed YAP ledger with deposits and withdrawals introduced together → S3 improved wallet UX and integration automation → S4 optional research into more decentralized mechanisms.

Constraints (owner): no user-facing YAP liability before a working withdrawal mechanism exists; points are never migrated or converted; wallet-native integration remains a possible future alternative, not a rejected long-term direction.

## Consequences

Good onboarding and privacy; low chain volume; honest custody during play, bounded by an exit right that exists from the first day of YAP and by hot-wallet caps. Per-stake public auditability (I1/I4) is not provided by H1; it can return as a wallet-native mode if the conditions in chain integration §5.3 are met.
