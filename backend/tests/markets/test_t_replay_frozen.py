"""Regression (M1.8 stream D, found by the T-PROP-03 property test): a retry of an *accepted* request is answered from its
idempotency record, also while ``settlement_frozen`` and a settling step that the request itself made due waits. Before the fix
the request's own ``advance`` (``Frozen.RAISE``) ran before the record was looked at, so the retry got ``503
SETTLEMENT_FROZEN`` although the first request had committed (nothing was ever applied twice; the client was told the opposite
of what happened). A *new* request keeps the 503 and commits nothing."""

from __future__ import annotations

from uuid import uuid4

import pytest

from tests.markets.a18_support import CLAIM, propose
from tests.markets.s0_support import YAP, Cast, close_market, make_market, place
from tests.markets.test_f_market_rules import _freeze, _lift
from tests.markets.world import World, code
from yapbet.freeze import flags

pytestmark = pytest.mark.db


def small_community(w: World) -> Cast:
    """Alice (owner, resolver), Bob and Carol only: a dispute has no eligible voter, so the market voids at once (M16)."""
    people = [w.member("Alice"), w.member("Bob", fund=100 * YAP), w.member("Carol", fund=100 * YAP)]
    cid = w.community(people[0], people[1:])
    return Cast(w, cid, *people, people[0], people[0], people[0])  # type: ignore[arg-type]


def test_a_retried_dispute_is_replayed_while_the_void_it_made_due_waits_for_the_lift(world: World) -> None:
    w = world
    c = small_community(w)
    m = make_market(w, c.alice, c.cid)
    place(m, c.bob, "YES", 30 * YAP)
    place(m, c.carol, "NO", 20 * YAP)
    m = close_market(w, m)
    assert propose(c.alice, m, "NO").status_code == 201
    key = uuid4()
    first = c.bob.post(f"/api/v1/markets/{m.id}/disputes", CLAIM, key=key)
    assert first.status_code == 201, first.text
    assert w.scalar("SELECT status FROM market WHERE id = %s", m.id) == "DISPUTED"  # no decider: M16 is due at once
    _freeze(w, flags.FreezeFlag.SETTLEMENT_FROZEN)
    again = c.bob.post(f"/api/v1/markets/{m.id}/disputes", CLAIM, key=key)  # the client retries after a lost response
    assert again.status_code == 201 and again.content == first.content, again.text
    assert again.headers.get("Idempotent-Replayed") == "true"
    # a new request is still refused by the freeze, and commits nothing
    new = c.carol.post(f"/api/v1/markets/{m.id}/disputes", CLAIM)
    assert new.status_code == 503 and code(new) == "SETTLEMENT_FROZEN", new.text
    assert w.scalar("SELECT count(*) FROM dispute_claim") == 1 and w.scalar("SELECT count(*) FROM settlement") == 0
    _lift(w, flags.FreezeFlag.SETTLEMENT_FROZEN)
    assert w.run_worker() == 1 and w.scalar("SELECT status FROM market WHERE id = %s", m.id) == "SETTLED"
    assert w.scalar("SELECT void_cause FROM settlement WHERE market_id = %s", m.id) == "NO_ELIGIBLE_REVIEWER"
