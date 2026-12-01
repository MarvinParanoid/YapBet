# ADR-0002: Modular monolith with one chain-gateway process

- Status: **Accepted (owner, 2026-12-01) — D16**
- Date: 2026-12-01 (M0.3)
- Details: [system design §2](../system-design.md#2-architecture-style)

## Context

One developer, small load, money consistency across ledger, markets, evidence log and outbox (M0.2 invariants).

## Decision

Build one application (API + worker from the same codebase) on PostgreSQL with enforced module boundaries. Add exactly one separate process at S1: the chain gateway that holds YapChain keys and links the C++23 SDK.

## Consequences

Single-transaction consistency for stakes and settlements; simple operations. A future split remains possible along module boundaries. The gateway boundary limits damage from a compromised web process.
