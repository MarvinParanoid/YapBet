"""Names-hidden commitments and settlement records (stream B of M1.6; M1.6 integration contracts §2.1, §5.1; D46,
D63): the padded prediction-set checkpoint C3 with its ``yapbet.set-totals/1`` commitment, the padded payout-line
tree C5 with ``yapbet.settlement-totals/1``, ``MARKET_SETTLED`` with ``lines = []``, the member's own payout line and
proof, and the void settlement of a creator cancel (both visibilities). Built on
:mod:`yapbet.evidence.private_leaves` (secrets in ``market_commitment_secret``; never returned, logged or exported).

The three functions below are **frozen signatures** called by ``core`` (:func:`close_names_hidden`,
:func:`settle_names_hidden`) and by stream A's creator cancel (:func:`void_settlement`). Until stream B implements them
they refuse with an internal error: no names-hidden market and no cancel exist before streams A and B land.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID

from yapbet.db.tx import Tx
from yapbet.errors import InternalError
from yapbet.resolution import proposals
from yapbet.resolution.common import Ctx

if TYPE_CHECKING:
    from yapbet.markets.core import Market


def close_names_hidden(tx: Tx, ctx: Ctx, m: Market, t: datetime) -> Market:
    """M5 for a ``NAMES_HIDDEN`` market, in ``core.advance``'s transaction under the market lock: build the padded
    C3 over the market's ``private_leaf`` hashes (``private_leaves.padded_tree`` with the ``PREDICTION_SET`` secret),
    set ``status = 'CLOSED'`` and append ``MARKET_CLOSED`` (``leaf_count``/``total_yes``/``total_no`` null,
    ``totals_commitment`` set). Returns the updated market. **Stream B.**"""
    del ctx, t
    raise InternalError(f"market {m.id}: names-hidden closure is not implemented yet (stream B)")


def settle_names_hidden(
    tx: Tx,
    ctx: Ctx,
    m: Market,
    *,
    outcome: str,
    basis: str,
    resolution: proposals.Resolution,
    dispute_id: UUID | None,
    decision_entry: dict[str, str] | None,
    t: datetime,
) -> Market:
    """M12/M14 for a ``NAMES_HIDDEN`` market (D63): C4, the canonical computation over the names-hidden leaves, one
    escrow posting, ``settlement_line`` rows with their salts (0009 c), the padded C5, the forecast scores
    (:func:`yapbet.markets.forecasts.record_scores`), ``SETTLED`` and ``MARKET_SETTLED`` with ``lines = []``. No
    participant identity or individual line in any member-visible surface. **Stream B.**"""
    del ctx, outcome, basis, resolution, dispute_id, decision_entry, t
    raise InternalError(f"market {m.id}: names-hidden settlement is not implemented yet (stream B)")


def void_settlement(tx: Tx, ctx: Ctx, m: Market, *, void_cause: str, t: datetime) -> Market:
    """Event void of an ``OPEN`` market without a resolution (creator cancel M6, ``void_cause = CREATOR_CANCELLED``):
    the C3 checkpoint inside ``MARKET_SETTLED`` (canonical formats §5.6), refunds through ``settle_market`` with
    outcome ``CANCELLED``, no scores. Both visibilities (names hidden: padded C3/C5, no lines). Called by stream A's
    ``cancelMarket`` after its own guards (M6; names hidden only before the first batch boundary). **Stream B.**"""
    del ctx, void_cause, t
    raise InternalError(f"market {m.id}: void settlement is not implemented yet (stream B)")
