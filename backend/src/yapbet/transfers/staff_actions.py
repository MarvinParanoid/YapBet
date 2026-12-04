"""Staff wallet actions that are not withdrawal or deposit transitions (stream C; auth SEC-W9, SEC-W10, SEC-ST9,
SEC-GR4; accounting §7, §9.5): the manual freeze and unfreeze, and the grant-budget view.

* :func:`freeze_tx` (``staffFreezeWallet``, OPERATOR or MODERATOR, protective): raises the chosen flags with cause
  ``MANUAL`` through the frozen ``freeze.raise_freeze`` (an upsert that never weakens an active freeze) and writes
  ``STAFF_WALLET_FROZEN`` with the staff reason in the same transaction. It takes effect for every later request,
  approval and signing decision (the gateway reads the same flags).
* :func:`unfreeze_tx` (``staffUnfreezeWallet``, OPERATOR only): every active flag of the scope is lifted only if a
  reconciliation run that **started after the freeze** passed (``freeze.lift``; for an ``INVARIANT`` freeze also a
  later passing invariant run), no gateway sender is ``HALTED``, and the cause is not ``RECONCILE_STALLED`` (only the
  gateway's later ``PASS`` lifts that one). One refusal refuses the whole request (``INVALID_STATE``; nothing is
  lifted). ``STAFF_WALLET_UNFROZEN`` is audited and every unfreeze raises the ``WalletUnfrozen`` alert (a warning log
  event; SEC-W10, auth §6.2). The gateway never lifts anything here (``system_flag_guard``).
* :func:`grant_budget` (``staffGetGrantBudget``): funding, credits, remaining budget, the current policy's caps and
  the last 24 h of grants and refusals (SEC-GR4 anomaly signals are the staff's to read from these).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid7

from yapbet.audit import events as audit
from yapbet.db import deployment
from yapbet.db.tx import Tx
from yapbet.errors import InvalidState
from yapbet.freeze import flags as freeze
from yapbet.ledger.contracts import AccountKind
from yapbet.ledger.grants import current_policy
from yapbet.ledger.posting import find_account
from yapbet.logging import log_event
from yapbet.transfers.withdrawals import views

logger = logging.getLogger(__name__)

SCOPES: dict[str, freeze.FreezeFlag] = {
    "WITHDRAWALS": freeze.FreezeFlag.WITHDRAWALS_FROZEN,
    "SETTLEMENT": freeze.FreezeFlag.SETTLEMENT_FROZEN,
    "EXPOSURE": freeze.FreezeFlag.EXPOSURE_FROZEN,
}


@dataclass(frozen=True, slots=True)
class FreezeAction:
    audit_seq: int
    flags: frozenset[freeze.FreezeFlag]  # the flags this action changed


def _flags(scope: list[str]) -> frozenset[freeze.FreezeFlag]:
    return frozenset(SCOPES[s] for s in scope)


def freeze_tx(tx: Tx, *, staff_user_id: UUID, scope: list[str], reason: str) -> FreezeAction:
    """Raise the scoped freezes (cause ``MANUAL``) and audit ``STAFF_WALLET_FROZEN``."""
    flags = _flags(scope)
    before = freeze.status(tx)
    freeze.raise_freeze(tx, flags, cause=freeze.FreezeCause.MANUAL, reason=reason, set_by=f"staff:{staff_user_id}")
    changed = frozenset(f for f in flags if not (before.get(f) and before[f].active))
    seq = audit.append(
        tx, actor_kind="STAFF", actor_id=staff_user_id, action="STAFF_WALLET_FROZEN", target_type="wallet_freeze",
        target_id=uuid7(), reason=reason, details={"scope": sorted(scope), "raised": sorted(f.value for f in changed)},
    )  # fmt: skip
    return FreezeAction(seq, changed)


def _halted_senders(tx: Tx) -> int:
    row = tx.execute("SELECT count(*) FROM chain_intent WHERE status = 'HALTED'").fetchone()
    return 0 if row is None else int(row[0])


def unfreeze_tx(tx: Tx, *, staff_user_id: UUID, scope: list[str], reason: str) -> FreezeAction:
    """Lift every active flag of the scope after a later passing run; ``INVALID_STATE`` (nothing lifted) otherwise.
    A flag of the scope that is not active is left as it is."""
    flags = _flags(scope)
    states = freeze.status(tx)
    active = sorted(f for f in flags if states.get(f) is not None and states[f].active)
    for flag in active:
        if states[flag].cause is freeze.FreezeCause.RECONCILE_STALLED:
            raise InvalidState(f"{flag} (RECONCILE_STALLED) is lifted only by a later passing reconciliation",
                               params={"flag": flag.value, "cause": "RECONCILE_STALLED"})  # fmt: skip
    if active and _halted_senders(tx):
        raise InvalidState(
            "a gateway sender is HALTED: resolve the incident first", params={"reason": "SIGNING_HALTED"}
        )
    for flag in active:
        freeze.lift(tx, flag, actor_user_id=staff_user_id, reason=reason)
    seq = audit.append(
        tx, actor_kind="STAFF", actor_id=staff_user_id, action="STAFF_WALLET_UNFROZEN", target_type="wallet_freeze",
        target_id=uuid7(), reason=reason, details={"scope": sorted(scope), "lifted": [f.value for f in active]},
    )  # fmt: skip
    if active:
        log_event(logger, logging.WARNING, "WalletUnfrozen", check=",".join(f.value for f in active))
    return FreezeAction(seq, frozenset(active))


def grant_budget(tx: Tx) -> dict[str, Any]:
    """``GrantBudget``: all amounts in yip from the ledger; caps from the current grant policy (no per-community
    cap: M1.5 DEC-8, reported as 0)."""
    budget = find_account(tx, AccountKind.GRANT_BUDGET)
    remaining = 0
    if budget is not None:
        row = tx.execute("SELECT balance FROM ledger_account WHERE id = %s", (budget,)).fetchone()
        remaining = 0 if row is None else int(row[0])
    # STANDALONE: the budget is funded by ISSUANCE_FUNDING (no such posting exists in a BACKED deployment)
    totals = tx.execute(
        """SELECT coalesce(sum(e.amount) FILTER (WHERE p.kind IN ('GRANT_BUDGET_FUNDING','ISSUANCE_FUNDING')), 0),
                  coalesce(-sum(e.amount) FILTER (WHERE p.kind = 'GRANT'), 0)
             FROM entry e JOIN posting p ON p.id = e.posting_id JOIN ledger_account a ON a.id = e.account_id
            WHERE a.kind = 'GRANT_BUDGET'"""
    ).fetchone()
    recent = tx.execute(
        """SELECT count(*) FILTER (WHERE status = 'CREDITED' AND credited_at > yb_now() - interval '24 hours'),
                  count(*) FILTER (WHERE status = 'REFUSED' AND t > yb_now() - interval '24 hours')
             FROM welcome_grant"""
    ).fetchone()
    assert totals is not None and recent is not None
    policy = current_policy(tx)
    amount = policy.grant_amount if policy is not None else 100_000_000
    return {
        "funded_total": str(int(totals[0])),
        "credited_total": str(int(totals[1])),
        "remaining": str(remaining),
        "paused": remaining < amount or (policy is not None and policy.paused),
        "grant_amount": str(amount),
        "caps": {
            "per_inviter": 0 if policy is None else policy.per_inviter_cap,
            "per_community": 0,
            "per_day": 0 if policy is None else policy.daily_cap,
        },
        "grants_last_24h": int(recent[0]),
        "refusals_last_24h": int(recent[1]),
    }


def economy(tx: Tx) -> dict[str, Any]:
    """``StaffEconomy`` without the freeze states (the route adds them): the immutable cap, the issued total, the grant
    budget, the liabilities and the last invariant run. STANDALONE only (docs/spec/standalone-contract.md §8)."""
    record = deployment.require_capability(tx, deployment.Capability.ISSUANCE)
    assert record.issuance_cap is not None
    row = tx.execute(
        """SELECT coalesce(-(SELECT balance FROM ledger_account WHERE kind = 'ISSUANCE'), 0),
                  coalesce((SELECT balance FROM ledger_account WHERE kind = 'GRANT_BUDGET'), 0),
                  coalesce((SELECT sum(balance) FROM ledger_account
                             WHERE kind IN ('MEMBER','MARKET_ESCROW','CHALLENGE_ESCROW','UNCLAIMED')), 0),
                  (SELECT max(t) FROM posting WHERE kind = 'ISSUANCE_FUNDING')"""
    ).fetchone()
    run = tx.execute(
        """SELECT id, finished_at, ok FROM invariant_check_run WHERE kind = 'INVARIANT'
            ORDER BY finished_at DESC, id DESC LIMIT 1"""
    ).fetchone()
    assert row is not None
    issued = int(row[0])
    return {
        "mode_since": views.ts(record.created_at),
        "economy_id": str(record.economy_id),
        "issuance": {
            "cap": str(record.issuance_cap),
            "issued_total": str(issued),
            "remaining_cap": str(max(record.issuance_cap - issued, 0)),
            "last_issued_at": None if row[3] is None else views.ts(row[3]),
        },
        "grant_budget": {"balance": str(int(row[1]))},
        "liabilities_total": str(int(row[2])),
        "last_invariant_run": (
            None
            if run is None
            else {"run_id": str(run[0]), "finished_at": views.ts(run[1]), "status": "PASS" if run[2] else "FAIL"}
        ),
    }
