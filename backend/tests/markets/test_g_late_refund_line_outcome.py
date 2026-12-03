"""Regression (M1.8 acceptance finding): a member whose whole stake was refunded by the event-time cutoff has the
settlement-line outcome ``LATE_REFUNDED`` in every view, as ``listMyPredictions`` already said; the settlement line and
the market's ``my_position`` used to say ``WON`` or ``LOST`` for such a member although the stake came back at par.
Independent figures as in ``test_event_time_cutoff_settles_late_stakes_as_refunds_through_the_engine``."""

from __future__ import annotations

from typing import Any

import pytest

from tests.markets.a18_support import propose, vworld
from tests.markets.s0_support import YAP, advance_to, cast, refresh, status
from tests.markets.test_a_m18_resolution import _event_time_scenario
from tests.markets.world import World, iso

pytestmark = pytest.mark.db
world = vworld


def test_a_fully_late_refunded_member_is_late_refunded_in_every_settlement_view(world: World) -> None:
    w = world
    c = cast(w)
    m, event = _event_time_scenario(w, c)
    assert propose(c.alice, m, "YES", event_time=iso(event)).status_code == 201
    advance_to(w, refresh(w, m).next_due_at, 5)
    assert w.run_worker() == 1 and status(w, m) == "SETTLED"

    # Bob YES 30 and Dave NO 10 compete (Bob 40); Carol NO 20 was after the event time: refunded at par, unscored
    def own_line(member: Any) -> tuple[Any, ...]:
        rows = member.get(f"/api/v1/markets/{m.id}/settlement").json()["data"]["lines"]
        ln = next(x for x in rows if x["member"]["is_me"])
        return (ln["outcome"], int(ln["payout"]), int(ln["late_refund"]), int(ln["net"]))

    assert own_line(c.bob) == ("WON", 40 * YAP, 0, 10 * YAP)
    assert own_line(c.dave) == ("LOST", 0, 0, -10 * YAP)
    assert own_line(c.carol) == ("LATE_REFUNDED", 20 * YAP, 20 * YAP, 0)  # not LOST: the stake came back
    mine = c.carol.get(f"/api/v1/markets/{m.id}").json()["data"]["my_position"]
    assert (mine["outcome"], mine["payout"], mine["net"]) == ("LATE_REFUNDED", str(20 * YAP), "0")
    assert c.bob.get(f"/api/v1/markets/{m.id}").json()["data"]["my_position"]["outcome"] == "WON"
    listed = {x["market"]["market_id"]: x for x in c.carol.get("/api/v1/users/me/predictions").json()["data"]}
    assert listed[str(m.id)]["outcome"] == "LATE_REFUNDED"  # the same word in the list of the member's positions
