# ADR-0008: Evidence log, receipts and commitments; periodic anchor

- Status: **Accepted direction (owner, 2026-12-01) — D23**; formats in M0.5; anchoring not implemented
- Date: 2026-12-01 (M0.3; clarified at M0.3 acceptance)
- Details: [verifiable markets](../verifiable-markets.md)

## Context

Members need tamper evidence for rules, predictions, resolutions and settlements; signed receipts alone do not prevent equivocation; YapChain memos ride only on transfers or burns. A periodic anchor does not order events inside its period.

## Decision

MVP: per-community hash-chained log, signed heads, operator-signed receipts, commitments C1–C5, member export and an open verification tool. S1: daily periodic anchor of all community heads as `Burn{1 yip}` with a 43-byte memo (1 001 yip per anchor on testnet-2). Critical market checkpoints (rules before predictions, prediction set before resolution, settlement before withdrawal) are a candidate for S3 or later YAP markets, decided then.

## Consequences

Detects edits, omissions of checked predictions and (with anchors) forks against a public reference, for members who check. Does not prove ordering of transitions within an anchor period, truth or completeness.
