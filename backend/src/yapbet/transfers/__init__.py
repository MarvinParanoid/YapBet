"""Transfers: the "wallet" module of database-design.md §2 — deposit codes, withdrawal addresses, deposits,
withdrawals, grants, chain obligations, anchors and reserve reports; the application side of the chain (role
``yapbet_app``). Named ``transfers`` because the backend never has a module named like key or wallet code
(tests/test_boundaries.py, D16).

Owners in M1.2 (docs/spec/m1.2-integration-contracts.md §12): withdrawals, withdrawal addresses, obligations and
finalisation — Agent B; deposits (ingestion, attribution, suspense, returns) and the chain/reserve bootstrap —
Agent C. This file is shared; do not edit it.
"""
