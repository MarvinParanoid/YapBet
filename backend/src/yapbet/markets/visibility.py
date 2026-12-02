"""The market visibility guard (M1.6 integration contracts §5.1) — **shared M1.6 primitive, frozen**. Every channel
that shows anything about a market (views, lists, feeds, comments, receipts, settlement and dispute reads, activity,
aggregates, notifications, exports) goes through it, so names-hidden rules are decided in one place.

* :func:`member_access` — the read guard of api.md §8.2: the market exists and the caller is an **active** member of
  its community, else the byte-identical ``404``. A ``PENDING_CONSENT`` or ``REJECTED`` market is visible to its
  creator and its subject only (api.md §8.2, D69); everyone else gets the same ``404`` as for an unknown id.
* :func:`shows_identities` — whether a channel may name *other* participants of the market (``OPEN``: yes;
  ``NAMES_HIDDEN``: never — D8, D63, PRV-T/PRV-API/PRV-F). The caller's own data is always allowed.
* :func:`require_open` — an assertion for Open-only code (gap analysis R2): a names-hidden market reaching it is an
  internal error, never a leak.
* :func:`participant_ref` — how a channel refers to another participant: the member reference (Open) or the
  pseudonym label (names hidden; never together with any member id).
"""

from __future__ import annotations

from enum import StrEnum
from uuid import UUID

from yapbet.errors import InternalError, NotFound
from yapbet.markets.core import Market, get
from yapbet.resolution.common import Executor

HIDDEN_UNTIL_OPEN = ("PENDING_CONSENT", "REJECTED")


class Channel(StrEnum):
    """The channels of the names-hidden leak suite (T-PRV-01; contracts §8)."""

    MARKET_VIEW = "MARKET_VIEW"
    MARKET_LIST = "MARKET_LIST"
    PREDICTION_LIST = "PREDICTION_LIST"
    SETTLEMENT = "SETTLEMENT"
    DISPUTE = "DISPUTE"
    COMMENTS = "COMMENTS"
    ACTIVITY = "ACTIVITY"
    RECEIPTS = "RECEIPTS"
    LOG = "LOG"
    AGGREGATES = "AGGREGATES"
    NOTIFICATIONS = "NOTIFICATIONS"
    EXPORT = "EXPORT"


def member_access(db: Executor, market_id: UUID, user_id: UUID) -> Market:
    """The market if ``user_id`` may see it (module doc), else ``NotFound`` with the generic text."""
    m = get(db, market_id)
    if m is None:
        raise NotFound("No such resource.")
    if m.status in HIDDEN_UNTIL_OPEN and user_id not in (m.creator_id, m.subject_id):
        raise NotFound("No such resource.")
    row = db.execute(
        "SELECT 1 FROM membership WHERE community_id = %s AND user_id = %s AND status = 'ACTIVE'",
        (m.community_id, user_id),
    ).fetchone()
    if row is None:
        raise NotFound("No such resource.")
    return m


def shows_identities(m: Market, channel: Channel) -> bool:
    """Whether ``channel`` may name other participants of ``m`` (their member reference, side, stake, forecast,
    payout line, claim or comment authorship). Names-hidden markets: never, on every channel."""
    del channel  # one rule for every channel today; the parameter keeps the call sites explicit and searchable
    return not m.names_hidden


def require_open(m: Market, what: str) -> None:
    """Open-only code path guard: ``InternalError`` (500, nothing committed) if a names-hidden market reaches it."""
    if m.names_hidden:
        raise InternalError(f"{what}: Open-only path reached by names-hidden market {m.id}")


def participant_ref(m: Market, *, member_ref: dict[str, object] | None, label: int | None) -> dict[str, object]:
    """``{"author_kind": "MEMBER", "member": …}`` for Open markets, ``{"author_kind": "PSEUDONYM", "pseudonym": n}``
    for names-hidden markets (never both, never a member id next to a label)."""
    if m.names_hidden:
        if label is None:
            raise InternalError(f"market {m.id}: a names-hidden participant without a pseudonym")
        return {"author_kind": "PSEUDONYM", "pseudonym": label}
    if member_ref is None:
        raise InternalError(f"market {m.id}: an Open participant without a member reference")
    return {"author_kind": "MEMBER", "member": member_ref}
