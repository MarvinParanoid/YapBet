# ADR-0009: Open and Hidden Identity markets in the MVP

- Status: **Proposed — D8** (terminology revised at M0.3 acceptance, 2026-12-01)
- Date: 2026-12-01 (M0.3)
- Details: [privacy model](../privacy-model.md)

## Context

Owner asked for Open, Anonymous and Blind modes and a clear line between interface privacy and cryptographic anonymity. "Anonymous" over-promises for an interface rule in groups of 2–10.

## Decision

MVP: Open (default) and **Hidden Identity** (communities ≥ 4 members; aggregates only after ≥ 3 predictors; coarsened and batched). The threshold is a display rule, not an anonymity guarantee. Blind and cryptographic techniques deferred.

## Consequences

Useful privacy from other members at low cost; small-group inference, collusion and aggregate differencing remain (privacy model §3.1); the operator still sees everything and copy says so.
