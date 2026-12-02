"""Withdrawals (state machines §11.2, accounting §4.5, WD-1…WD-6; owner in M1.2: Agent B).

Internal services only (no public API in M1.2): register an address, request, staff review, approval (creates the
obligation), cancellation (member, staff, address revocation), and the worker steps that mark ``SENT``, finalise
executed withdrawals (``WITHDRAWAL_FINAL``) and complete cancellations after a non-execution proof
(``WITHDRAWAL_REJECT``). Signing, broadcasting and chain facts belong to the gateway process.
"""
