"""The deployment mode (docs/spec/standalone-contract.md §1; decisions D120, D121).

A deployment has exactly one mode, stored in ``deployment_mode_event`` (revision 0012), written once by the owner
(``yapbet-admin init-mode``) and never changed. Configuration (``YAPBET_DEPLOYMENT_MODE``) only **asserts** it. Code
asks this module; nothing else decides what a deployment can do. The database seal (``posting_check``, the
chain-identity guards) is the backstop and fails closed without a mode row; this module fails closed the same way
(:class:`ModeMissingError`).

The mode never changes while a process runs (the designed migration is a stop, migrate, restart procedure), so a process
may cache the :class:`ModeRecord` it read at start; request paths that gate an operation read the row (one primary-key
read) so a test database or a restarted deployment is never stale.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any, LiteralString, Protocol
from uuid import UUID

from psycopg import Cursor
from psycopg.rows import TupleRow

from yapbet.errors import InternalError, NotAvailableInMode


class Executor(Protocol):
    def execute(self, query: LiteralString, params: Any = None) -> Cursor[TupleRow]: ...


class Mode(StrEnum):
    STANDALONE = "STANDALONE"
    YAPCHAIN_BACKED = "YAPCHAIN_BACKED"


class ModeMissingError(InternalError):
    """No ``deployment_mode_event`` row: the deployment is not initialised (``yapbet-admin init-mode``). Fail closed."""


class Capability(StrEnum):
    """The names of ``x-capability`` in the OpenAPI document and ``params.capability`` of ``NOT_AVAILABLE_IN_MODE``."""

    DEPOSITS = "deposits"
    WITHDRAWALS = "withdrawals"
    CHAIN_STATUS = "chain_status"
    RESERVE_REPORTS = "reserve_reports"
    RESERVE_RECONCILIATION = "reserve_reconciliation"
    ISSUANCE = "issuance"


# Which mode provides a gated capability. ``issuance`` is the reverse of the others: Standalone only.
CAPABILITY_MODE: dict[Capability, Mode] = {
    Capability.DEPOSITS: Mode.YAPCHAIN_BACKED,
    Capability.WITHDRAWALS: Mode.YAPCHAIN_BACKED,
    Capability.CHAIN_STATUS: Mode.YAPCHAIN_BACKED,
    Capability.RESERVE_REPORTS: Mode.YAPCHAIN_BACKED,
    Capability.RESERVE_RECONCILIATION: Mode.YAPCHAIN_BACKED,
    Capability.ISSUANCE: Mode.STANDALONE,
}

# Chain-only singleton accounts: the kinds a STANDALONE deployment never has (SA-1).
CHAIN_ACCOUNT_KINDS = frozenset({"CHAIN_RESERVE", "NETWORK_FEES", "SUSPENSE_DEPOSIT"})


@dataclass(frozen=True, slots=True)
class ModeRecord:
    mode: Mode
    economy_id: UUID
    issuance_cap: int | None
    provenance: str
    created_at: datetime

    @property
    def backed(self) -> bool:
        return self.mode is Mode.YAPCHAIN_BACKED


def read(db: Executor) -> ModeRecord | None:
    """The latest ``deployment_mode_event`` row (the transaction-visible one), or ``None`` before initialisation."""
    row = db.execute(
        """SELECT mode, economy_id, issuance_cap, provenance, created_at
             FROM deployment_mode_event ORDER BY seq DESC LIMIT 1"""
    ).fetchone()
    if row is None:
        return None
    cap = None if row[2] is None else int(row[2])
    return ModeRecord(Mode(row[0]), UUID(str(row[1])), cap, str(row[3]), row[4])


def require(db: Executor) -> ModeRecord:
    """The mode record; :class:`ModeMissingError` when the deployment is not initialised (fail closed)."""
    record = read(db)
    if record is None:
        raise ModeMissingError("no deployment mode is recorded: run `yapbet-admin init-mode`")
    return record


def current(db: Executor) -> Mode:
    return require(db).mode


def is_standalone(db: Executor) -> bool:
    return current(db) is Mode.STANDALONE


def require_capability(db: Executor, capability: Capability) -> ModeRecord:
    """Refuse (``NOT_AVAILABLE_IN_MODE``, 404) when the deployment's mode does not provide ``capability``."""
    record = require(db)
    if CAPABILITY_MODE[Capability(capability)] is not record.mode:
        raise NotAvailableInMode(record.mode.value, Capability(capability).value)
    return record


def feature_flags(record: ModeRecord) -> dict[str, bool]:
    """The ``capabilities`` of ``getCapabilities`` (standalone-contract.md §6). ``reserve_reports`` and ``anchoring``
    are true only when their operations are mounted (not yet, in either mode)."""
    backed = record.backed
    return {
        "deposits": backed,
        "withdrawals": backed,
        "chain_status": backed,
        "reserve_reports": False,
        "welcome_grants": True,
        "account_receipts": backed,
        "community_log": True,
        "anchoring": False,
    }


def currency(record: ModeRecord) -> dict[str, Any]:
    """``economy.currency``: constants per mode (the display name is a naming question, contract §11 deviation 4)."""
    if record.backed:
        return {"code": "yip", "decimals": 6, "display_name": "YAP", "symbol": "YAP"}
    return {"code": "yip", "decimals": 6, "display_name": "YAP credits", "symbol": "YC"}
