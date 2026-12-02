"""Market-scoped pseudonyms (D70; privacy PRV-C1/C2, PRV-ZF6; revision 0009 a) — the only writer of
``market_pseudonym``. **Shared M1.6 primitive, frozen** (M1.6 integration contracts §5.2).

A member's pseudonym in one market is the pair (``label``, ``pmid``):

* ``label`` — the ``n`` of "Participant n": drawn uniformly at random from ``LABEL_MIN``…``LABEL_MAX`` (900 000 values,
  always six digits, so its length says nothing) with the operating system CSPRNG (``secrets``); never derived from
  the user id, never sequential, unique in the market, independent across markets; never reused (rows are facts and
  stay after the member leaves). It is a display value only and appears in no canonical record;
* ``pmid`` — the per-market member id of canonical formats §3.2 (``evidence.ids.pmid``), used in names-hidden leaves,
  payout lines and claimant fields.

:func:`assign` is called at the member's **first** prediction, zero-stake forecast or comment in the market,
whichever comes first (PRV-ZF6: one shared space, so the label does not reveal the kind of participation). It is
race-safe without the market row lock: ``INSERT … ON CONFLICT DO NOTHING`` on the two unique keys, then a read of the
committed row — so a commenter never waits behind a hidden prediction (gap analysis R6). Concurrent first actions of
one member converge on one row; a label collision with another member is retried with a fresh draw.

Who may read the label → user mapping: the server only (views render labels of *other* members without any user
reference; ``label_of``/``labels_of`` are never exposed through an API that returns user or member ids next to labels
of a names-hidden market). The operator's database access is the documented residual (PRV-G1).
"""

from __future__ import annotations

import secrets
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from yapbet.db.tx import Tx
from yapbet.errors import InternalError
from yapbet.evidence import ids
from yapbet.resolution.common import Executor

LABEL_MIN = 100_000
LABEL_MAX = 999_999
_ATTEMPTS = 64  # a collision needs the same 1-in-900 000 draw; 64 failures in a row means something else is wrong


@dataclass(frozen=True, slots=True)
class Pseudonym:
    market_id: UUID
    user_id: UUID
    label: int
    pmid: str
    created: bool  # True when this call inserted the row


def draw_label() -> int:
    """A fresh random label (CSPRNG, uniform over ``LABEL_MIN``…``LABEL_MAX``)."""
    return LABEL_MIN + secrets.randbelow(LABEL_MAX - LABEL_MIN + 1)


def get(db: Executor, market_id: UUID, user_id: UUID) -> Pseudonym | None:
    row = db.execute(
        "SELECT label, pmid FROM market_pseudonym WHERE market_id = %s AND user_id = %s", (market_id, user_id)
    ).fetchone()
    return None if row is None else Pseudonym(market_id, user_id, int(row[0]), str(row[1]), False)


def assign(
    tx: Tx, *, k_member: bytes | None, market_id: UUID, community_id: UUID, user_id: UUID, t: datetime
) -> Pseudonym:
    """The member's pseudonym in the market, inserted on first use (idempotent, race-safe; see the module doc).

    The caller has already checked that ``user_id`` is an active member allowed to act (the membership foreign key
    only proves that a membership row exists). Takes no lock of the §8.1 order: the unique indexes serialise only
    transactions inserting the same member or the same label in the same market."""
    pmid = ids.pmid(k_member, market_id, user_id)
    for _ in range(_ATTEMPTS):
        row = tx.execute(
            """INSERT INTO market_pseudonym (market_id, user_id, community_id, label, pmid, created_at)
               VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING RETURNING label""",
            (market_id, user_id, community_id, draw_label(), pmid, t),
        ).fetchone()
        if row is not None:
            return Pseudonym(market_id, user_id, int(row[0]), pmid, True)
        existing = get(tx, market_id, user_id)
        if existing is not None:
            return existing
        # the drawn label belongs to another member of this market: draw again
    raise InternalError(f"market {market_id}: no free pseudonym label after {_ATTEMPTS} draws")


def labels_of(db: Executor, market_id: UUID, user_ids: Iterable[UUID]) -> dict[UUID, int]:
    """Labels of the given members in the market (members without a pseudonym are absent). Server-side only."""
    wanted = sorted(set(user_ids))
    if not wanted:
        return {}
    rows = db.execute(
        "SELECT user_id, label FROM market_pseudonym WHERE market_id = %s AND user_id = ANY(%s)", (market_id, wanted)
    ).fetchall()
    return {UUID(str(r[0])): int(r[1]) for r in rows}
