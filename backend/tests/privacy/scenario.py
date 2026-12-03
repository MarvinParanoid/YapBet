"""Stream C test support (M1.6): names-hidden scenarios driven through the API only.

* :func:`names_hidden_market` — ``createMarket`` with ``visibility = NAMES_HIDDEN`` (stream A);
* :func:`pending_consent_market` — ``createMarket`` with a subject (stream A);
* predictions, zero-stake forecasts and revisions through stream B's API only (``placePrediction``,
  ``reviseForecast``), with the D76 declaration on the first participation.

The database stand-ins used before streams A and B landed were removed at the integration (no fallback can hide a
regression). Nothing here is production code; it lives in C's own test tree (contracts §2.4, "helpers in the stream's own test
files").
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid7

from tests.markets.world import YAP, Member, World, iso, market_body

__all__ = ["YAP", "iso"]

STAKES = {"x": 7_777_777, "z": 5_300_000, "v": 4_100_000}  # distinctive own amounts (leak markers)


def _declared(body: dict[str, Any], value: str = "NO") -> dict[str, Any]:
    return {**body, "influence_declaration": value}


def names_hidden_market(
    w: World,
    creator: Member,
    cid: UUID,
    *,
    close_in: float = 3 * 3600,
    resolver: Member | None = None,
    reviewer: Member | None = None,
    question: str = "Will the hidden test pass?",
) -> tuple[UUID, bool]:
    """A names-hidden market through stream A's ``createMarket`` (``(market_id, seeded)``; ``seeded`` is always
    ``False`` since the integration: the pre-integration database stand-in was removed)."""
    body = market_body(w, cid, close_in=close_in, reviewer=reviewer, resolver=resolver, question=question)
    resp = creator.post(f"/api/v1/communities/{cid}/markets", _declared({**body, "visibility": "NAMES_HIDDEN"}))
    assert resp.status_code == 201, resp.text
    return UUID(resp.json()["data"]["market_id"]), False


def pending_consent_market(
    w: World, creator: Member, subject: Member, cid: UUID, *, question: str
) -> tuple[UUID, bool]:
    """A market awaiting the subject's consent through ``createMarket`` (``(market_id, seeded)``; never seeded)."""
    body = market_body(w, cid, close_in=3 * 3600, question=question)
    body["subject_member_id"] = w.member_id(cid, subject)
    resp = creator.post(f"/api/v1/communities/{cid}/markets", _declared(body))
    assert resp.status_code in (201, 202) and resp.json()["data"].get("status") == "PENDING_CONSENT", resp.text
    return UUID(resp.json()["data"]["market_id"]), False


def held_submission(
    w: World, submitter: Member, cid: UUID, *, question: str, status: str = "PENDING", staff: UUID | None = None
) -> UUID:
    """A review request as stream A's held ``createMarket`` leaves it (D67, D79): no market, no log entry, nothing
    member-visible. ``status``: ``PENDING``, ``REJECTED`` (by ``staff``) or ``EXPIRED``."""
    rid = uuid7()
    with w.tx() as tx:
        now = tx.now()
        tx.execute(
            """INSERT INTO review_request (id, community_id, submitter_user_id, item_type, payload, matched_categories,
                      status, created_at, expires_at, decided_at, decided_by_user_id, decision_reason,
                      screening_version)
               VALUES (%s, %s, %s, 'MARKET', jsonb_build_object('question', %s::text), ARRAY['X3'], %s, %s, %s, %s,
                       %s, %s, 'screening-2026.12-1')""",
            (rid, cid, submitter.user_id, question, status, now, now + timedelta(days=7),
             None if status == "PENDING" else now, staff if status == "REJECTED" else None,
             "Not allowed here." if status == "REJECTED" else None),
        )  # fmt: skip
    return rid


# --- participation through stream B's API -----------------------------------------------------------------------------


def predict(m: Member, mid: UUID, side: str, stake: int, *, probability: int | None = None, declare: str = "NO") -> Any:
    body: dict[str, Any] = {"side": side, "stake": str(stake), "influence_declaration": declare}
    if probability is not None:
        body["probability"] = probability
    return m.post(f"/api/v1/markets/{mid}/predictions", body)


def forecast(m: Member, mid: UUID, probability: int | None, *, declare: str | None = "NO") -> Any:
    body: dict[str, Any] = {"probability": probability}
    if declare is not None:
        body["influence_declaration"] = declare
    return m.post(f"/api/v1/markets/{mid}/forecast-revisions", body)


def comment(m: Member, mid: UUID, text: str) -> Any:
    return m.post(f"/api/v1/markets/{mid}/comments", {"text": text})


def propose(m: Member, mid: UUID, outcome: str) -> Any:
    body = {"outcome": outcome, "evidence": [{"kind": "NOTE", "text": "The result was announced."}]}
    return m.post(f"/api/v1/markets/{mid}/resolution", body)


def to_next_boundary(w: World, extra: float = 1.0) -> None:
    """Move the test clock just past the next ``:00``/``:30`` boundary."""
    now = w.now()
    nxt = now.replace(minute=0 if now.minute < 30 else 30, second=0, microsecond=0) + timedelta(minutes=30)
    w.advance_clock((nxt - now).total_seconds() + extra)


def run_aggregates(w: World) -> int:
    from yapbet.markets import aggregates  # noqa: PLC0415

    return aggregates.run_once(w.pool, w.ctx, strict_lock_order=True)


# --- the 9-member community of the leak suite -------------------------------------------------------------------------


@dataclass
class Cast:
    w: World
    cid: UUID
    creator: Member  # owner of the community, creator of the market
    admin: Member
    resolver: Member
    reviewer: Member
    x: Member  # the target: predicts, revises, comments
    y: Member  # zero-stake forecaster
    z: Member
    v: Member
    plain: Member  # a member who does nothing
    subject: Member
    outsider: Member  # never a member
    leaver: Member  # was a member, left
    seeded: set[str] = field(default_factory=set)

    def members(self) -> list[Member]:
        return [self.creator, self.admin, self.resolver, self.reviewer, self.x, self.y, self.z, self.v, self.plain,
                self.subject]  # fmt: skip


def cast(w: World, **policy: Any) -> Cast:
    names = ["creator", "admin", "resolver", "reviewer", "x", "y", "z", "v", "plain", "subject", "outsider", "leaver"]
    people = {n: w.member(f"{n}-{secrets.token_hex(3)}", fund=500 * YAP) for n in names}
    cid = w.community(people["creator"], [people[n] for n in names[1:10]] + [people["leaver"]], **policy)
    w.owner.execute(
        "UPDATE yapbet.membership SET role = 'ADMIN' WHERE community_id = %s AND user_id = %s",
        (cid, people["admin"].user_id),
    )
    return Cast(w, cid, *[people[n] for n in names])  # type: ignore[arg-type]


def leave(c: Cast) -> None:
    """The leaver leaves (``leaveCommunity``; the membership row stays, ``LEFT``)."""
    resp = c.leaver.post(f"/api/v1/communities/{c.cid}/leave", {})
    assert resp.status_code in (200, 204), resp.text


def now_iso(w: World) -> str:
    return iso(w.now())


def open_market(w: World, creator: Member, cid: UUID, **kw: Any) -> UUID:
    """An ``OPEN``-visibility market through ``createMarket`` (with the creator's D76 declaration when required)."""
    body = market_body(w, cid, **kw)
    resp = creator.post(f"/api/v1/communities/{cid}/markets", _declared(body))
    assert resp.status_code == 201, resp.text
    return UUID(resp.json()["data"]["market_id"])
