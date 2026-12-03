"""Regression test of the fix "challenge reads are one snapshot" (found by the leak suite's concurrency test, stream D of
M1.7): the ``Challenge`` read model, the lists and the settlement view are assembled from several statements, so under
``READ COMMITTED`` a transition committed between two of them showed a reader a torn state."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest

from tests.challenges.support import closed, pair
from tests.markets.world import World
from yapbet.challenges import outcome
from yapbet.resolution import proposals

pytestmark = pytest.mark.db

A, C, F = 1_000_000, 600_000, 250_000


def _note() -> list[proposals.EvidenceIn]:
    return [proposals.EvidenceIn("NOTE", "The record shows it.")]


@pytest.mark.parametrize("read", ["challenge", "list", "mine"])
def test_a_read_of_a_challenge_is_one_snapshot_never_a_torn_state(
    world: World, read: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect found by the leak suite's concurrency test: the read model is assembled from several statements and the
    reads ran ``READ COMMITTED``, so a proposal committed between the statements showed a ``CLOSED`` challenge *with* its
    proposal. The transition commits in the middle of the read here (at its first proposal lookup); the reader must see
    the state as of its snapshot — ``CLOSED``, no proposal — and the next read the new state."""
    w = world
    p = pair(w)
    chid = closed(p, a=A, c=C, f=F).chid
    real = proposals.resolution_of
    fired: list[int] = []

    def racing(db: Any, **kw: Any) -> Any:
        if not fired:
            fired.append(1)
            with w.tx() as tx:  # a concurrent transaction commits the proposal between two statements of the read
                outcome.propose(tx, w.ctx, challenge_id=UUID(chid), user_id=p.proposer.user_id, outcome="YES",
                                evidence=_note())  # fmt: skip
        return real(db, **kw)

    url = {"challenge": f"/api/v1/challenges/{chid}", "list": f"/api/v1/communities/{p.cid}/challenges?view=ACTIVE",
           "mine": "/api/v1/users/me/challenges"}[read]  # fmt: skip
    monkeypatch.setattr(proposals, "resolution_of", racing)
    first = p.opponent.get(url)
    monkeypatch.undo()
    assert fired and first.status_code == 200, first.text
    data = first.json()["data"]
    item = data if read == "challenge" else next(x for x in data if x["challenge_id"] == chid)
    assert (item["status"], item["proposal"]) == ("CLOSED", None)  # the snapshot before the proposal, consistently
    again = p.opponent.get(url).json()["data"]
    item = again if read == "challenge" else next(x for x in again if x["challenge_id"] == chid)
    assert item["status"] == "PROPOSED" and item["proposal"] is not None
