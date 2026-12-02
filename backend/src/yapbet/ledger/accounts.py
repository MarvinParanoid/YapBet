"""Account bootstrap, member accounts, derived balances and the ledger side of the reserve identity.

* :func:`bootstrap_singletons` — the deployment step that creates the seven singleton accounts (accounting §2,
  contract §3.1); idempotent, safe to run at every deployment.
* :func:`open_member_account` — the member's one global account, created with the user (internal: called by the
  sign-up transaction in M1.3+, by test factories in M1.2; there is no public API).
* :func:`member_balances` — available, locked, withdrawals in progress, holdings (accounting §3.1, REQ-W1).
* :func:`ledger_totals` / :func:`mirror_at` — the ledger side of the reserve identity (accounting §9.1, §9.2):
  the asset mirror ``−(chain_reserve + network_fees)`` and the liabilities and operator funds that must equal it
  (double entry, ACC-1). :func:`mirror_at` is query Q20 (ACC-20, ledger side) that the gateway's
  ``reserve_reconcile`` (stream C) compares with the on-chain balance at a cut. The comparison itself — internal
  conservation vs. external coverage — is not done here: a ledger can balance perfectly and still not be covered
  by the chain (``tests/ledger/test_ledger_accounts.py`` shows it).
"""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from yapbet.ledger.contracts import AccountKind
from yapbet.ledger.posting import Executor, create_account, ensure_singleton_accounts


def bootstrap_singletons(db: Executor) -> dict[AccountKind, UUID]:
    """Deployment bootstrap step (contract §3.1): the singleton accounts, created at balance 0 if missing."""
    return ensure_singleton_accounts(db)


def open_member_account(db: Executor, user_id: UUID) -> UUID:
    """The ``MEMBER`` account of ``user_id`` (get-or-create, balance 0), in the user-creation transaction."""
    return create_account(db, AccountKind.MEMBER, user_id)


@dataclass(frozen=True, slots=True)
class MemberBalances:
    """REQ-W1 / accounting §3.1. ``holdings = available + locked + withdrawals_in_progress``."""

    available: int
    locked: int
    withdrawals_in_progress: int

    @property
    def holdings(self) -> int:
        return self.available + self.locked + self.withdrawals_in_progress


# accounting §3.1, verbatim (the locked share of escrows across all communities)
_LOCKED_SQL = """
SELECT coalesce((SELECT sum(p.stake) FROM prediction p JOIN market m ON m.id = p.market_id
                  WHERE p.user_id = %(user)s AND m.status <> 'SETTLED'), 0)
     + coalesce((SELECT sum(CASE WHEN c.status = 'OPEN' THEN (CASE WHEN c.proposer_user_id = %(user)s THEN c.a ELSE 0 END)
                                 WHEN c.proposer_user_id = %(user)s THEN c.a_matched ELSE c.f END)
                   FROM challenge c
                  WHERE %(user)s IN (c.proposer_user_id, c.opponent_user_id)
                    AND c.status IN ('OPEN','ACCEPTED','CLOSED','PROPOSED','DISPUTED')), 0) AS locked
"""


def member_balances(db: Executor, user_id: UUID) -> MemberBalances:
    row = db.execute(
        "SELECT coalesce((SELECT balance FROM ledger_account WHERE kind = 'MEMBER' AND user_id = %s), 0)", (user_id,)
    ).fetchone()
    assert row is not None
    locked = db.execute(_LOCKED_SQL, {"user": user_id}).fetchone()
    assert locked is not None
    pending = db.execute(
        """SELECT coalesce(sum(a.balance), 0) FROM ledger_account a JOIN withdrawal w ON w.id = a.withdrawal_id
            WHERE a.kind = 'PENDING_WITHDRAWAL' AND w.user_id = %s""",
        (user_id,),
    ).fetchone()
    assert pending is not None
    return MemberBalances(int(row[0]), int(locked[0]), int(pending[0]))


@dataclass(frozen=True, slots=True)
class LedgerTotals:
    """Balances by side of the reserve identity (accounting §9.1, §9.2), in yip.

    ``mirror = −(chain_reserve + network_fees)``; double entry (ACC-1) makes ``mirror == liabilities +
    operator_funds`` hold for every committed state. ``member_liabilities`` is what the reserve owes members
    (members + escrows + pending withdrawals); ``coverage_base`` adds suspense and unclaimed (§9.1).
    """

    chain_reserve: int
    network_fees: int
    members: int
    escrow: int
    pending_withdrawal: int
    suspense_deposit: int
    unclaimed: int
    operator_equity: int
    grant_budget: int
    operator_fees: int

    @property
    def mirror(self) -> int:
        return -(self.chain_reserve + self.network_fees)

    @property
    def member_liabilities(self) -> int:
        return self.members + self.escrow + self.pending_withdrawal

    @property
    def coverage_base(self) -> int:
        """Liabilities the reserve must cover: members, escrows, pending, suspense and unclaimed (§9.1)."""
        return self.member_liabilities + self.suspense_deposit + self.unclaimed

    @property
    def operator_funds(self) -> int:
        return self.operator_equity + self.grant_budget + self.operator_fees

    @property
    def liabilities_and_operator_funds(self) -> int:
        return self.coverage_base + self.operator_funds


def ledger_totals(db: Executor) -> LedgerTotals:
    """Current totals per kind (one statement, so one snapshot even under ``READ COMMITTED``)."""
    rows = db.execute("SELECT kind, coalesce(sum(balance), 0) FROM ledger_account GROUP BY kind").fetchall()
    by = {AccountKind(k): int(v) for k, v in rows}

    def get(kind: AccountKind) -> int:
        return by.get(kind, 0)

    return LedgerTotals(
        chain_reserve=get(AccountKind.CHAIN_RESERVE),
        network_fees=get(AccountKind.NETWORK_FEES),
        members=get(AccountKind.MEMBER),
        escrow=get(AccountKind.MARKET_ESCROW) + get(AccountKind.CHALLENGE_ESCROW),
        pending_withdrawal=get(AccountKind.PENDING_WITHDRAWAL),
        suspense_deposit=get(AccountKind.SUSPENSE_DEPOSIT),
        unclaimed=get(AccountKind.UNCLAIMED),
        operator_equity=get(AccountKind.OPERATOR_EQUITY),
        grant_budget=get(AccountKind.GRANT_BUDGET),
        operator_fees=get(AccountKind.OPERATOR_FEES),
    )


# Q20 (ACC-20, ledger side), accounting §7 verbatim with :h as a parameter
Q20_MIRROR_AT = """
SELECT -coalesce(sum(e.amount), 0) AS mirror_at_h
  FROM entry e JOIN ledger_account a ON a.id = e.account_id
  JOIN posting p ON p.id = e.posting_id JOIN chain_tx t ON t.yap_tx_id = p.yap_tx_id
 WHERE a.kind IN ('CHAIN_RESERVE','NETWORK_FEES') AND t.height <= %(h)s
"""

# Q21 (ACC-21, ledger side), accounting §7 verbatim with :h as a parameter
Q21_EXPECTED_NONCES = """
SELECT r.address, r.nonce_baseline + (SELECT count(*) FROM chain_tx t WHERE t.sender = r.address AND t.height <= %(h)s)
       AS expected_nonce
  FROM reserve_address r
"""


def mirror_at(db: Executor, height: int) -> int:
    """Q20: the asset mirror ``−(chain_reserve + network_fees)`` counting only postings of chain transactions with
    ``height ≤ H``. This is the ledger figure the reconciliation compares with ``Σ onchain_balance(a, H)``."""
    row = db.execute(Q20_MIRROR_AT, {"h": height}).fetchone()
    assert row is not None
    return int(row[0])


def expected_nonces(db: Executor, height: int) -> dict[str, int]:
    """Q21: ``nonce_baseline + #executed transactions from a with height ≤ H`` per reserve address."""
    return {str(a): int(n) for a, n in db.execute(Q21_EXPECTED_NONCES, {"h": height}).fetchall()}
