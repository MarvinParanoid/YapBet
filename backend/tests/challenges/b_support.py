"""Helpers of the M1.7 stream B tests (exits, receipts, settlement views, crash tests, vectors): the exits router mounted
on the world's app (the integrator adds it to ``ROUTERS``), request helpers, receipt and ledger reads, and the
independent arithmetic. Expected figures are computed here or in the tests, never imported from production code."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any
from uuid import UUID, uuid5

import pytest
from yapbet_canonical import KeyTimeline, parse_canonical_value
from yapbet_canonical.verify import verify_receipt

from tests.challenges.support import Pair, accepted, closed, matched
from tests.markets.world import Member, World
from yapbet.api.routes import challenge_exits
from yapbet.db.tx import Tx

__all__ = [
    "Pair",
    "accepted",
    "bw",
    "cancel_consent",
    "closed",
    "decline",
    "freeze_error",
    "ledger",
    "log_entries",
    "matched",
    "problem",
    "receipt_source",
    "receipts_of",
    "status_of",
    "verified",
    "withdraw",
]  # fmt: skip


@pytest.fixture
def bw(world: World) -> World:
    """The world with the exits router mounted (stream B tests only)."""
    world.app.include_router(challenge_exits.router)
    return world


def decline(m: Member, chid: str, **kw: Any) -> Any:
    return m.post(f"/api/v1/challenges/{chid}/decline", **kw)


def withdraw(m: Member, chid: str, **kw: Any) -> Any:
    return m.post(f"/api/v1/challenges/{chid}/withdrawal", **kw)


def cancel_consent(m: Member, chid: str, **kw: Any) -> Any:
    return m.post(f"/api/v1/challenges/{chid}/cancel-consent", **kw)


def problem(resp: Any, status: int, code: str) -> None:
    assert resp.status_code == status and resp.json().get("code") == code, (resp.status_code, resp.text)


def freeze_error(resp: Any) -> None:
    problem(resp, 503, "SETTLEMENT_FROZEN")


def status_of(w: World, chid: str | UUID) -> str:
    return str(w.scalar("SELECT status FROM challenge WHERE id = %s", UUID(str(chid))))


def ledger(w: World, chid: str | UUID) -> list[tuple[str, dict[str, int]]]:
    """Postings of the challenge in order: ``(kind, {member name or 'escrow': amount})``."""
    return w.postings(challenge_id=UUID(str(chid)))


def log_entries(w: World, chid: str | UUID, entry_type: str | None = None) -> list[tuple[str, dict[str, Any]]]:
    """``(entry_type, payload)`` of the challenge's log entries (``CHALLENGE_*``) in log order."""
    rows = w.rows("SELECT entry_type, payload FROM log_entry ORDER BY idx")
    out = []
    for etype, payload in rows:
        if not str(etype).startswith("CHALLENGE_"):
            continue
        body = parse_canonical_value(bytes(payload))
        assert isinstance(body, dict)
        if body.get("challenge_id") == str(chid) and (entry_type is None or etype == entry_type):
            out.append((str(etype), body))
    return out


def receipt_source(chid: str | UUID, action: str) -> UUID:
    """The expected ``source_id`` of an action receipt (contracts §7.2), recomputed in the test."""
    return uuid5(UUID(str(chid)), action)


def receipts_of(w: World, chid: str | UUID) -> list[dict[str, Any]]:
    """Every CHALLENGE receipt of the challenge: ``{user_id, source_id, record}`` (the signed record decoded)."""
    rows = w.rows(
        "SELECT id, user_id, source_id, body FROM receipt WHERE receipt_type = 'CHALLENGE' ORDER BY created_at, id"
    )
    out = []
    for rid, user, source, body in rows:
        rec = parse_canonical_value(bytes(body))
        assert isinstance(rec, dict)
        if rec["item_id"] == str(chid):
            out.append({"id": rid, "user_id": UUID(str(user)), "source_id": UUID(str(source)), "record": rec})
    return out


def _timeline(member: Member) -> KeyTimeline:
    keys = member.get("/api/v1/verification/keys").json()["data"]["record"]["keys"][0]
    return KeyTimeline(keys["key_id"], keys["public_key"], keys["activated_at"])


def verified(w: World, member: Member, receipt_id: Any, cid: UUID, chid: str | UUID) -> dict[str, Any]:
    """``getReceipt`` of the member's own receipt verified with ``libs/canonical`` only (signature, key, context,
    recipient); returns the verified record."""
    member = w.second_client(member)  # a fresh session: tests move the clock by days (sessions expire)
    got = member.get(f"/api/v1/receipts/{receipt_id}")
    assert got.status_code == 200, got.text
    data = got.json()["data"]
    env = {"record": data["record"], "key_id": data["key_id"], "signature": data["signature"]}
    checked = verify_receipt(
        env, _timeline(member), community_id=str(cid), item_id=str(chid), recipient=w.cmid(cid, member)
    )
    return dict(checked.record)


def at(instant: datetime) -> Callable[[pytest.MonkeyPatch], None]:
    """Freeze ``Tx.now`` at ``instant`` for the exact-boundary unit tests (the comparison ``now ≥ deadline`` is exact
    to the microsecond there; end-to-end tests keep a margin of seconds, contracts §5.4)."""

    def apply(mp: pytest.MonkeyPatch) -> None:
        mp.setattr(Tx, "now", lambda _self: instant)

    return apply
