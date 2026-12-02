"""The ``hidden_aggregates`` batch of names-hidden markets (stream C of M1.6; M1.6 integration contracts §2.1, §5.5;
privacy PRV-A2…A7, PRV-ZF2/ZF3, D64): at every ``:00``/``:30`` UTC boundary and at close, computed from the facts
with ``t <`` the boundary (never from "now"), rounded (PRV-A4) and stored replace-by-key in
``market_published_aggregate`` (revision 0009 d), which holds only showable values. Views read the stored batch only.

:func:`publish_batch` is a **frozen signature** called by ``core.close`` (final batch at close) and by the worker job.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from yapbet.db.tx import Tx
from yapbet.errors import InternalError

if TYPE_CHECKING:
    from yapbet.markets.core import Market


def publish_batch(tx: Tx, m: Market, *, as_of: datetime, final: bool) -> None:
    """Compute and store the batch of ``m`` as of the boundary ``as_of`` (``final`` from close through settlement:
    never recomputed afterwards, PRV-A6). **Stream C.** Unreachable until names-hidden markets exist."""
    del tx, as_of, final
    raise InternalError(f"market {m.id}: the names-hidden batch is not implemented yet (stream C)")
