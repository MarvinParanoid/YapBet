"""M1.8 integration wiring of the moderation package: the item removers stream B built are registered with the report
workflow of stream C, so actioning a ``MARKET`` or ``CHALLENGE`` report removes the item (void and hide) in the same
transaction as the report decision (contracts §2.2, §3.9). :func:`install` is idempotent and runs when the application
is created; the process holds the registration, the database holds nothing."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from yapbet.db.tx import Tx
from yapbet.moderation import removals, reports
from yapbet.resolution.common import Ctx


def _market(tx: Tx, ctx: Ctx, *, target_id: UUID, staff_user_id: UUID, reason: str, report_id: UUID | None,
            **_ignored: Any) -> reports.Removal:  # fmt: skip
    done = removals.remove_market(tx, ctx, market_id=target_id, staff_user_id=staff_user_id, reason=reason,
                                  report_id=report_id)  # fmt: skip
    return reports.Removal(log_index=done.log_index, audit_seq=done.audit_seq)


def _challenge(tx: Tx, ctx: Ctx, *, target_id: UUID, staff_user_id: UUID, reason: str, report_id: UUID | None,
               **_ignored: Any) -> reports.Removal:  # fmt: skip
    done = removals.remove_challenge(tx, ctx, challenge_id=target_id, staff_user_id=staff_user_id, reason=reason,
                                     report_id=report_id)  # fmt: skip
    return reports.Removal(log_index=done.log_index, audit_seq=done.audit_seq)


def install() -> None:
    reports.set_item_remover("MARKET", _market)
    reports.set_item_remover("CHALLENGE", _challenge)
