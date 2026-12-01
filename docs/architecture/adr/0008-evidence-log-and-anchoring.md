# ADR-0008: Evidence log, receipts and commitments; daily anchor

- Status: **Proposed — D23**
- Date: 2026-12-01 (M0.3)
- Details: [verifiable markets](../verifiable-markets.md)

## Context

Members need tamper evidence for rules, predictions, resolutions and settlements; signed receipts alone do not prevent equivocation; YapChain memos ride only on transfers or burns.

## Decision

MVP: per-community hash-chained log, signed heads, operator-signed receipts, commitments C1–C5, member export and an open verification tool. S1: daily anchor of all community heads as `Burn{1 yip}` with a 43-byte memo.

## Consequences

Detects edits, omissions of checked predictions and (with anchors) forks against a public reference, for members who check. No proof of truth or completeness.
