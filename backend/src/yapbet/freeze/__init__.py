"""Freezes (``system_flag``, accounting §7 and §9.5) on the application side: read, raise and operator lift.

Owner in M1.2: Agent C (docs/spec/m1.2-integration-contracts.md §8, §12). Sits in the platform layer so the ledger
(invariant check) and the wallet can both read and raise freezes. This file is shared; do not edit it.
"""
