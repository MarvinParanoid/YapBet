"""Translation of PostgreSQL errors into the service error taxonomy (``yapbet.errors``; contract §10).

Use :func:`translate_db_errors` around a whole transaction **including its commit**: deferred guards
(``posting_balanced``, ``entry_escrow_terminal``, the wallet status checks, ``chain_intent_has_attempt``) fire at
commit, after the service code returned::

    with translate_db_errors(), transaction(pool, strict_lock_order=...) as tx:
        ...

A service that expects a specific database error (a ``UniqueViolation`` that means "already applied") catches the
psycopg exception itself, inside the block, before it is translated.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
from psycopg import errors as pg

from yapbet.errors import (
    ExposureFrozen,
    GuardRejected,
    InsufficientBalance,
    InternalError,
    LedgerRejected,
    PrivilegeViolation,
    TransientError,
    WithdrawalsPaused,
    YapbetError,
)

TRANSIENT_SQLSTATES = frozenset({"40001", "40P01", "55P03", "57014"})
# messages raised by the ledger's own triggers (ddl.sql §11) and the ledger tables' constraints
_LEDGER_MESSAGE = re.compile(
    r"^(posting |ledger |entries must|only ledger_account|escrow of terminal|pending account of terminal)"
)
_LEDGER_TABLES = frozenset({"posting", "entry", "ledger_account"})


def classify(exc: psycopg.Error) -> YapbetError:  # noqa: PLR0911 - one return per class
    """The taxonomy error for a database error (the original stays available as ``__cause__``)."""
    state = exc.sqlstate or ""
    diag = exc.diag
    message = diag.message_primary or str(exc)
    constraint = diag.constraint_name
    table = diag.table_name
    params = {k: v for k, v in (("sqlstate", state), ("constraint", constraint), ("table", table)) if v}
    if state in TRANSIENT_SQLSTATES or state.startswith("08") or isinstance(exc, psycopg.OperationalError):
        return TransientError("database busy or unavailable; nothing was committed", params=params)
    if state == "42501":
        return PrivilegeViolation(message, params=params)
    if state == "23514":  # check_violation: CHECK constraints and the guards' RAISE ... ERRCODE = 'check_violation'
        if table == "ledger_account" and constraint == "ledger_account_check":
            return InsufficientBalance("an account balance would become negative", params=params)
        if "exposure_frozen" in message:
            return ExposureFrozen("new exposure is frozen (exposure_frozen)", params=params)
        if "withdrawals_frozen" in message:
            return WithdrawalsPaused("signing is frozen (withdrawals_frozen)", params={**params, "reason": "FROZEN"})
        if table in _LEDGER_TABLES or _LEDGER_MESSAGE.match(message):
            return LedgerRejected(message, params=params)
        return GuardRejected(message, params=params)
    if state.startswith("23"):  # unique, foreign key, not null, integrity (immutable columns)
        if table in _LEDGER_TABLES or _LEDGER_MESSAGE.match(message):
            return LedgerRejected(message, params=params)
        return GuardRejected(message, params=params)
    return InternalError(message, params=params)


@contextmanager
def translate_db_errors() -> Iterator[None]:
    """Re-raise any ``psycopg.Error`` raised inside the block as its taxonomy error."""
    try:
        yield
    except pg.Error as exc:
        raise classify(exc) from exc
