"""Outcome-influence declarations (D76, SEC-MA2/MA3; revision 0009 i) — **frozen interface, owned by stream A**.

Whether the creator (before publication) or a participant (before their first prediction or forecast, zero-stake
included) can **directly influence** the outcome: ``YES``, ``NO`` or ``UNSURE``, never a silent default. A
transparency signal only: no participation restriction, scoring modifier or financial rule (``YES``/``UNSURE`` never
block). Not part of the canonical rules hash (no canonical-format change).

Storage: ``market_influence_declaration``, append-only. A correction while the market is not terminal is a new row
with the next ``seq`` (the database guard keeps the rows contiguous, refuses terminal markets and pins
``role = CREATOR`` to the creator), so every earlier value and its time stay in the restricted history; the current
value is the row with the greatest ``seq``. Markets and positions created before 0009 have no row: nothing is
fabricated, :func:`current` returns ``None``.

Visibility (D76): an Open market may show a declaration next to an identity already visible there
(:func:`open_market_declarations`); a names-hidden market never exposes a participant's declaration to anyone but its
author — no individual, pseudonym-linked, counted or derived value (:func:`open_market_declarations` refuses names-
hidden markets); the creator's declaration is shown on both visibilities (:func:`creator_declaration`). A member reads
their own history (:func:`own_history`); staff read a market's history only through :func:`staff_history`, which
writes an audit event in the same transaction.

Callers hold the market row lock (``core.begin``/``core.lock_market``) when they write, which serialises the
``seq`` of one member; the primary key is the backstop. Times are ``yb_now()`` (``tx.now()``).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import UUID

from yapbet.audit import events as audit
from yapbet.db.tx import Tx
from yapbet.errors import DomainError, InvalidState, NotFound
from yapbet.markets.core import TERMINAL, Market, get
from yapbet.markets.visibility import require_open
from yapbet.resolution.common import Executor


class Value(StrEnum):
    YES = "YES"
    NO = "NO"
    UNSURE = "UNSURE"


class Role(StrEnum):
    CREATOR = "CREATOR"
    PARTICIPANT = "PARTICIPANT"


class InfluenceDeclarationRequired(DomainError):  # noqa: N818 - named after its API code
    """``422 INFLUENCE_DECLARATION_REQUIRED``: the action needs the caller's declaration (``influence_declaration``)
    and none is on record (D76). The error depends only on the caller's own facts (PE-1)."""

    code = "INFLUENCE_DECLARATION_REQUIRED"
    http_status = 422


class InfluenceDeclarationConflict(DomainError):  # noqa: N818 - named after its API code
    """``422 INFLUENCE_DECLARATION_CONFLICT`` (``params.reason = USE_DECLARATION_ENDPOINT``): the market's creator
    supplied, with a prediction or forecast, a value that differs from the creator declaration on record. The creator
    declaration is shown on the market in both visibilities, so it changes only through ``setMyInfluenceDeclaration``
    — never as a side effect of a (possibly hidden) prediction or forecast (M1.6 integration CR-C2, finding F-2). The
    same answer in both visibilities; it depends only on the caller's own facts (PE-1)."""

    code = "INFLUENCE_DECLARATION_CONFLICT"
    http_status = 422


@dataclass(frozen=True, slots=True)
class Declaration:
    seq: int
    role: Role
    value: Value
    declared_at: datetime


def parse(value: Any) -> Value | None:
    """``None`` for ``None``; the enum for ``"YES"``/``"NO"``/``"UNSURE"``; ``ValueError`` otherwise."""
    if value is None:
        return None
    if not isinstance(value, str) or value not in Value.__members__:
        raise ValueError("YES, NO or UNSURE")
    return Value(value)


def _rows(db: Executor, market_id: UUID, user_id: UUID) -> list[Declaration]:
    rows = db.execute(
        """SELECT seq, role, value, declared_at FROM market_influence_declaration
            WHERE market_id = %s AND user_id = %s ORDER BY seq""",
        (market_id, user_id),
    ).fetchall()
    return [Declaration(int(r[0]), Role(str(r[1])), Value(str(r[2])), r[3]) for r in rows]


def current(db: Executor, market_id: UUID, user_id: UUID) -> Value | None:
    """The member's current declaration in the market, ``None`` if none was ever made."""
    row = db.execute(
        """SELECT value FROM market_influence_declaration WHERE market_id = %s AND user_id = %s
            ORDER BY seq DESC LIMIT 1""",
        (market_id, user_id),
    ).fetchone()
    return None if row is None else Value(str(row[0]))


def role_of(m: Market, user_id: UUID) -> Role:
    return Role.CREATOR if user_id == m.creator_id else Role.PARTICIPANT


def record(tx: Tx, market_id: UUID, user_id: UUID, role: Role, value: Value) -> bool:
    """Record ``value`` (idempotent for the current value; otherwise a correction row). Only while the market is not
    terminal (``InvalidState`` otherwise). Returns whether a row was written. The caller holds the market lock."""
    m = get(tx, market_id)
    if m is None:
        raise NotFound("No such resource.")
    if role is not role_of(m, user_id):
        raise ValueError(f"declaration role {role} does not match the market's creator")
    if m.status in TERMINAL:
        raise InvalidState("The market is no longer active.", params={"reason": "MARKET_ENDED"})
    rows = _rows(tx, market_id, user_id)
    if rows and rows[-1].value is value:
        return False
    tx.execute(
        """INSERT INTO market_influence_declaration (market_id, user_id, seq, community_id, role, value, declared_at)
           VALUES (%s, %s, %s, %s, %s, %s, %s)""",
        (market_id, user_id, len(rows) + 1, m.community_id, role.value, value.value, tx.now()),
    )
    return True


def require_participant(tx: Tx, market_id: UUID, user_id: UUID, supplied: Value | None) -> None:
    """Before a participant's prediction or forecast (zero-stake included; B calls it under the market lock after its
    own state checks): with no declaration on record, ``supplied`` must be given and is recorded, else
    :class:`InfluenceDeclarationRequired`; with one on record, a different ``supplied`` value of a **participant** is
    recorded as a correction (own data only: never shown in a names-hidden market) and an equal or absent one changes
    nothing. The **creator**'s shown declaration never changes here: a different value is refused
    (:class:`InfluenceDeclarationConflict`, both visibilities), an equal one is a no-op (CR-C2). Never refuses because
    of the value itself (``YES``/``UNSURE`` never block)."""
    m = get(tx, market_id)
    if m is None:
        raise NotFound("No such resource.")
    on_record = current(tx, market_id, user_id)
    if supplied is None:
        if on_record is None:
            raise InfluenceDeclarationRequired(
                "Declare whether you can directly influence the outcome (YES, NO or UNSURE)."
            )
        return
    role = role_of(m, user_id)
    if role is Role.CREATOR and on_record is not None:
        if supplied is not on_record:
            raise InfluenceDeclarationConflict(
                "The creator declaration is changed with setMyInfluenceDeclaration, not with a prediction or forecast.",
                params={"reason": "USE_DECLARATION_ENDPOINT"},
            )
        return
    record(tx, market_id, user_id, role, supplied)


def own_history(db: Executor, market_id: UUID, user_id: UUID) -> list[Declaration]:
    """The member's own declarations, oldest first (their own data, any visibility)."""
    return _rows(db, market_id, user_id)


def creator_declaration(db: Executor, m: Market) -> Value | None:
    """The creator's current declaration, shown on the market in both visibilities (SEC-MA2); ``None`` for markets
    created before 0009."""
    return current(db, m.id, m.creator_id)


def open_market_declarations(db: Executor, m: Market) -> dict[UUID, Value]:
    """Current declarations of every declaring member of an **Open** market (to show next to an identity that the
    channel already shows). ``InternalError`` for a names-hidden market (no participant declaration ever leaves it,
    D76)."""
    require_open(m, "open_market_declarations")
    rows = db.execute(
        """SELECT DISTINCT ON (user_id) user_id, value FROM market_influence_declaration
            WHERE market_id = %s ORDER BY user_id, seq DESC""",
        (m.id,),
    ).fetchall()
    return {UUID(str(r[0])): Value(str(r[1])) for r in rows}


def staff_history(
    tx: Tx, market_id: UUID, *, staff_user_id: UUID, reason: str, case_id: str | None = None
) -> list[dict[str, Any]]:
    """The full declaration history of a market for staff (restricted; SEC-AL, D76): one audit event
    ``STAFF_INFLUENCE_DECLARATIONS_READ`` (reason, case id) in the caller's transaction. Rows carry user ids — never
    for a member-facing response."""
    m = get(tx, market_id)
    if m is None:
        raise NotFound("No such resource.")
    rows = tx.execute(
        """SELECT user_id, seq, role, value, declared_at FROM market_influence_declaration
            WHERE market_id = %s ORDER BY user_id, seq""",
        (market_id,),
    ).fetchall()
    audit.append(
        tx,
        actor_kind="STAFF",
        actor_id=staff_user_id,
        action="STAFF_INFLUENCE_DECLARATIONS_READ",
        target_type="market",
        target_id=market_id,
        community_id=m.community_id,
        reason=reason,
        case_id=case_id,
    )
    return [
        {"user_id": UUID(str(r[0])), "seq": int(r[1]), "role": str(r[2]), "value": str(r[3]), "declared_at": r[4]}
        for r in rows
    ]
