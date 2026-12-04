"""Standalone issuance: isolated internal game currency into the grant budget, within the immutable cap.

docs/spec/standalone-contract.md §2 (decisions D120, D121). :func:`issue_internal_currency` is the only writer of
``ISSUANCE_FUNDING`` (``ISSUANCE`` to ``GRANT_BUDGET``), by the same conventions as ``operator_transfer``: an active
``OPERATOR`` (``require_operator``), a reason of 20–2000 characters, a positive amount, an idempotency id and an audit
event in the same transaction after the ledger locks. It is refused

* outside a STANDALONE deployment (``NOT_AVAILABLE_IN_MODE``; ``posting_check`` refuses it in BACKED as the backstop);
* while ``settlement_frozen`` with cause ``INVARIANT`` (a ledger that fails its own checks issues nothing more; a manual
  freeze does not stop it: it is the owner's remedy);
* when ``-balance(ISSUANCE) + amount`` would exceed the cap recorded at initialisation (``InvalidState`` with
  ``params.reason = ISSUANCE_CAP_EXCEEDED``). The cap is checked under the account locks here and again by the database
  at commit (``posting_check``), so two operators racing past the cap cannot both succeed.
"""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID, uuid7

from yapbet.audit import events
from yapbet.db import deployment
from yapbet.db.tx import Tx
from yapbet.errors import InvalidState
from yapbet.freeze import flags as freeze
from yapbet.ledger import naming
from yapbet.ledger._support import account, require_amount, require_operator, require_reason
from yapbet.ledger.contracts import AccountKind, PostingKind
from yapbet.ledger.posting import Entry, lock_accounts, post


@dataclass(frozen=True, slots=True)
class IssuanceResult:
    posting_id: UUID
    created: bool
    issued: int
    issued_total: int
    remaining_cap: int
    grant_budget_balance: int
    audit_seq: int | None


def issue_internal_currency(
    tx: Tx, *, amount: int, actor_user_id: UUID, reason: str, issuance_id: UUID | None = None
) -> IssuanceResult:
    """Issue ``amount`` yip into the grant budget. ``issuance_id`` makes a retry idempotent (key ``issuance:{id}``)."""
    record = deployment.require_capability(tx, deployment.Capability.ISSUANCE)
    cap = record.issuance_cap
    assert cap is not None  # a STANDALONE row always has a cap (CHECK)
    require_amount(amount)
    require_reason(reason)
    require_operator(tx, actor_user_id)
    state = freeze.status(tx).get(freeze.FreezeFlag.SETTLEMENT_FROZEN)
    if state is not None and state.active and state.cause is freeze.FreezeCause.INVARIANT:
        raise freeze.refusal(freeze.Operation.SETTLEMENT, state)
    iid = issuance_id or uuid7()
    key = naming.issuance_funding(iid)
    source, budget = account(tx, AccountKind.ISSUANCE), account(tx, AccountKind.GRANT_BUDGET)
    locked = lock_accounts(tx, (source, budget))
    issued_before = -locked[source].balance
    replay = tx.execute("SELECT 1 FROM posting WHERE idempotency_key = %s", (key,)).fetchone() is not None
    if not replay and issued_before + amount > cap:
        raise InvalidState(
            f"issuing {amount} yip would exceed the issuance cap ({issued_before} of {cap} yip issued)",
            params={"reason": "ISSUANCE_CAP_EXCEEDED"},
        )
    result = post(
        tx,
        PostingKind.ISSUANCE_FUNDING,
        key,
        [Entry(source, -amount), Entry(budget, amount)],
        actor_user_id=actor_user_id,
        reason=reason,
    )
    audit_seq: int | None = None
    if result.created:
        audit_seq = events.append(
            tx,
            actor_kind="STAFF",
            actor_id=actor_user_id,
            action="LEDGER_ISSUANCE",
            target_type="posting",
            target_id=result.id,
            reason=reason,
            details={"amount": str(amount), "issued_total": str(issued_before + amount), "cap": str(cap)},
        )
    row = tx.execute(
        """SELECT (SELECT -balance FROM ledger_account WHERE id = %s),
                  (SELECT balance FROM ledger_account WHERE id = %s)""",
        (source, budget),
    ).fetchone()
    assert row is not None
    issued_total = int(row[0])
    return IssuanceResult(result.id, result.created, amount, issued_total, cap - issued_total, int(row[1]), audit_seq)
