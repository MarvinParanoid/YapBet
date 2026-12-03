"""Hidden-content lookups (M1.8 contracts §7.5): the readers of markets and challenges ask whether moderation removed an
item. They live below the item layers so both can import them; :mod:`yapbet.moderation.removals` re-exports them."""

from __future__ import annotations

from collections.abc import Iterable
from uuid import UUID

from yapbet.resolution.common import Executor


def is_hidden(db: Executor, target_type: str, target_id: UUID) -> bool:
    return (
        db.execute(
            "SELECT 1 FROM hidden_content WHERE target_type = %s AND target_id = %s", (target_type, target_id)
        ).fetchone()
        is not None
    )


def hidden_ids(db: Executor, target_type: str, ids: Iterable[UUID]) -> set[UUID]:
    """The ids among ``ids`` that moderation hid (one statement, for lists)."""
    wanted = list(ids)
    if not wanted:
        return set()
    rows = db.execute(
        "SELECT target_id FROM hidden_content WHERE target_type = %s AND target_id = ANY(%s)", (target_type, wanted)
    ).fetchall()
    return {UUID(str(r[0])) for r in rows}
