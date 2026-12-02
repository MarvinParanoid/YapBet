"""Ledger module (database-design.md §2): accounts, postings, entries, settlement, corrections.

Owner in M1.2: Agent A (docs/spec/m1.2-integration-contracts.md §12). Shared, frozen files of the M1.2 foundation:
``contracts.py`` (DDL enumerations), ``naming.py`` (posting and obligation keys) and ``posting.py`` (the posting
primitive); other modules write ledger rows only through ``posting.post`` / ``posting.create_account``.
"""
