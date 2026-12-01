# ADR-0007: Intent/attempt outbox for on-chain operations

- Status: **Proposed**
- Date: 2026-12-01 (M0.3)
- Details: [accounting §6](../accounting-and-settlement.md#6-on-chain-operations-intents-outbox-and-reconciliation)

## Context

Mempool is memory-only; non-execution is provable only by the protocol rule; signatures may be randomized on some platforms; a naive retry double-pays (M0.2 E10).

## Decision

Bind a nonce to each intent before signing; persist exact signed bytes before broadcast; resubmit identical bytes; re-sign only after protocol-proven non-execution with the same nonce; halt on a foreign tx at our nonce; reconcile continuously. The gateway refuses a second body per nonce without proof.

## Consequences

At most one execution per intent; eventual execution under liveness and solvency; no exactly-once claim beyond the reconciliation protocol.
