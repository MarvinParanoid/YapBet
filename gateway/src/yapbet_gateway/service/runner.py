"""One process, every chain-facing loop of the gateway (``yapbet-gateway serve``; M1.2 integration contracts §15 W).

Order of a :meth:`GatewayRunner.step` (one per ``[service] poll_seconds``):

1. **watcher** (Agent C, :class:`~yapbet_gateway.watcher.Watcher`): records the final blocks of the own node after
   the cursor — executed reserve transactions as ``chain_tx``, own attempts ``FINAL`` — so the service's confirmation
   in step 3 already sees what executed. A :class:`~yapbet_gateway.watcher.WatcherStop` (fail closed: the cursor does
   not move) is alerted and the other loops go on; reconciliation then reports the cursor behind and escalates;
2. **second node** (DEP-4, :func:`~yapbet_gateway.watcher.confirm_large_deposits`) when ``[watcher]
   second_node_rpc_url`` is configured;
3. **service** (Agent B, :class:`~yapbet_gateway.service.engine.GatewayService`): confirm, cancel, re-sign, sign,
   broadcast; heartbeat;
4. **reconciliation** (Agent C, :class:`~yapbet_gateway.reconcile.Reconciler`): a ``SCHEDULED`` run every
   ``[reconcile] interval_seconds`` (at start too), and an ``EVENT`` run after reserve activity or a foreign
   transaction — deferred until the application has ingested up to the cursor (it never blocks the loop longer than
   ``event_ingest_wait_seconds``); a scheduled run that is due replaces a pending event run.

Every database step uses its own connection (service, watcher, reconciliation); no lock is held across a node call.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Any

from yapbet_gateway.adapter import ChainAdapter
from yapbet_gateway.db import Connection
from yapbet_gateway.errors import ChainUnavailable, NetworkMismatch
from yapbet_gateway.reconcile import Reconciler, Trigger
from yapbet_gateway.reconcile.snapshot import cursor_height, ingested_up_to
from yapbet_gateway.service.engine import GatewayService
from yapbet_gateway.watcher import Watcher, WatcherStop, confirm_large_deposits

logger = logging.getLogger("yapbet_gateway.runner")


@dataclass
class StepReport:
    blocks: int = 0
    recorded: int = 0
    finalised: int = 0
    foreign: list[str] = field(default_factory=list)
    watcher: str = "ok"
    second_node: dict[str, Any] | None = None
    service: dict[str, Any] = field(default_factory=dict)
    reconcile: dict[str, Any] | None = None

    def as_json(self) -> dict[str, Any]:
        return asdict(self)


class GatewayRunner:
    def __init__(
        self,
        service: GatewayService,
        *,
        watcher: Watcher | None = None,
        second_node: ChainAdapter | None = None,
        second_conn: Connection | None = None,
        scheduled: Reconciler | None = None,
        event: Reconciler | None = None,
        interval_s: float = 600.0,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self.service = service
        self.watcher = watcher
        self.second_node = second_node
        self.second_conn = second_conn
        self.scheduled = scheduled
        self.event = event
        self.interval_s = interval_s
        self.monotonic = monotonic
        self.next_scheduled = monotonic()  # a scheduled run at start
        self.event_pending = False

    def _watch(self, rep: StepReport) -> None:
        if self.watcher is None:
            return
        try:
            wr = self.watcher.run_once()
        except WatcherStop as e:  # fail closed: the cursor stays; a person must look at the block
            rep.watcher = f"stopped: {e}"
            logger.critical("ALERT watcher stopped: %s", e)
            return
        except ChainUnavailable as e:
            rep.watcher = f"own node unavailable: {e}"
            return
        rep.blocks = len(wr.blocks)
        rep.recorded = sum(len(b.recorded) for b in wr.blocks)
        rep.finalised = sum(len(b.finalised) for b in wr.blocks)
        rep.foreign = [o.yap_tx_id for o in wr.foreign]
        if wr.reserve_activity or wr.foreign:
            self.event_pending = True

    def _second(self, rep: StepReport) -> None:
        if self.second_node is None or self.second_conn is None:
            return
        try:
            r = confirm_large_deposits(self.second_conn, self.second_node)
        except (ChainUnavailable, NetworkMismatch) as e:
            rep.second_node = {"error": str(e)}
            return
        rep.second_node = {"confirmed": r.confirmed, "unconfirmed": r.unconfirmed, "unavailable": r.unavailable}

    def _reconcile(self, rep: StepReport) -> None:
        now = self.monotonic()
        if self.scheduled is not None and now >= self.next_scheduled:
            run = self.scheduled.run(Trigger.SCHEDULED)
            self.next_scheduled = now + self.interval_s
            self.event_pending = False
        elif self.event is not None and self.event_pending:
            conn = self.event.conn
            if not ingested_up_to(conn, cursor_height_now(conn)):
                return  # the application has not ingested up to the cursor yet: try again next step
            run = self.event.run(Trigger.EVENT)
            self.event_pending = False
        else:
            return
        rep.reconcile = {
            "run": run.id,
            "trigger": run.trigger.value,
            "result": run.result.value,
            "cut_height": run.classification.cut_height,
            "raised": run.raised,
            "lifted": run.lifted,
        }

    def close(self) -> None:
        """Close every database connection of the loops (the service's too)."""
        conns = [self.service.conn, self.second_conn]
        conns += [x.conn for x in (self.watcher, self.scheduled, self.event) if x is not None]
        seen: set[int] = set()
        for c in conns:
            if c is not None and id(c) not in seen:
                seen.add(id(c))
                c.close()

    def step(self) -> StepReport:
        rep = StepReport()
        self._watch(rep)
        self._second(rep)
        tick = self.service.tick()
        rep.service = asdict(tick)
        self._reconcile(rep)
        return rep


def cursor_height_now(conn: Connection) -> int:
    from yapbet_gateway.db import transaction  # noqa: PLC0415

    with transaction(conn):
        return cursor_height(conn)


__all__ = ["GatewayRunner", "StepReport"]
