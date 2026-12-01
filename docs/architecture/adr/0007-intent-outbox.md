# ADR-0007: Intent/attempt outbox for on-chain operations

- Status: **Proposed** (clarified at M0.3 acceptance, 2026-12-01)
- Date: 2026-12-01 (M0.3)
- Details: [accounting §6](../accounting-and-settlement.md#6-on-chain-operations-intents-outbox-and-reconciliation)

## Context

Mempool is memory-only; non-execution is provable only by the protocol rule; signatures may be randomized on some platforms; a naive retry double-pays (M0.2 E10). The chain's nonce rule makes a *transaction* execute at most once, but does not stop a second transaction with a different nonce or sender from paying the same *obligation* again.

## Decision

Bind a nonce to each intent before signing; persist exact signed bytes before broadcast; resubmit identical bytes; re-sign only after protocol-proven non-execution with the same nonce; halt on a foreign tx at our nonce; reconcile continuously. The gateway refuses a second body per nonce without proof.

Obligation level: each economic obligation has one intent and one active (sender, nonce) binding; re-binding to a different nonce or sender only after every previous attempt is proven unable to execute; fulfilment is posted once by obligation key; reconciliation checks that every executed operator transaction maps to exactly one obligation and vice versa; withdrawal memos carry a random obligation reference.

## Consequences

Transaction-level at-most-once from the chain; obligation-level at-most-once from YapBet's records and rules; eventual execution under liveness and solvency; no exactly-once claim beyond the reconciliation protocol.
