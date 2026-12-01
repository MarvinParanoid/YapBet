# ADR-0006: Single-asset double-entry ledger; points never convertible

- Status: **Proposed**
- Date: 2026-12-01 (M0.3)
- Details: [domain model §1](../domain-model.md#1-principles), [accounting §1](../accounting-and-settlement.md#1-balances-and-accounts)

## Context

D4 forbids representing points as YAP or promising conversion; M0.2 requires one exact ledger for all options.

## Decision

Every account and posting has one asset (`POINTS` or `YAP`); communities fix their asset at creation; no posting spans assets; no conversion path exists. Points balances per community, YAP balances per user (D24).

## Consequences

The prototype runs the same engine as later YAP play; conversion is impossible by construction.
