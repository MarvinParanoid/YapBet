"""Who may be challenged, and when (M1.7 integration contracts §3.2 H1, §5.1, §7.6, §8.2; auth SEC-CH3, SEC-CH4,
SEC-CH5; decisions D93, D98, D100).

* :func:`check_creation` — **one statement** answers the four conditions that all raise the *same*
  ``403 NOT_ELIGIBLE`` (coordinator decision O2): a block by the opponent (SEC-CH3), the opponent's "accept
  challenges" switch off (SEC-CH3), the repeat-challenge cooldown (SEC-CH4) and the pair cap (SEC-CH5). The refusal
  is built from one constant and carries no parameter, so the three causes (and the pair cap) are indistinguishable by
  status, code, body and headers (T-SEC-26). Timing is not normalised (documented residual).
* The caller holds the proposer's, the opponent's and the arbiter's membership rows ``FOR NO KEY UPDATE`` (one
  acquisition, D100: :func:`yapbet.resolution.common.lock_members` with ``exclusive``), so two creations of one
  proposer serialise before the pair's ``OPEN`` challenges are counted: at most 3 ``OPEN`` per directional pair.
* Blocks and the switch only ever stop a **new** challenge (D93). Nothing here is consulted by acceptance, decline,
  withdrawal, expiry, proposal, confirmation, dispute, decision or any refund.
* :func:`validate_times` — ``accept_deadline ≥ now + 15 min`` (D98: exactly 15 minutes is valid),
  ``accept_deadline ≤ close_at ≤ now + 365 d``.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from uuid import UUID

from yapbet.challenges.core import MAX_AHEAD, MIN_ACCEPT_WINDOW
from yapbet.platform.errors import validation_failed
from yapbet.resolution.common import Executor
from yapbet.resolution.errors import NotEligible

PAIR_CAP = 3  # SEC-CH5: OPEN challenges from one proposer to one opponent
COOLDOWN_EVENTS = 2  # SEC-CH4: declined or expired challenges of one pair ...
COOLDOWN = timedelta(days=7)  # ... within 7 days refuse new ones for 7 days after the second

NOT_ELIGIBLE_MESSAGE = "This member is not accepting challenges right now."

# One statement, no early difference between the causes. ``ended_at`` of a DECLINED or EXPIRED challenge counts for the
# cooldown (WITHDRAWN and CANCELLED_MUTUAL do not): the pair (i, j) with ``e_j − e_i ≤ 7 d`` refuses until
# ``e_j + 7 d`` — equivalently, ``e_j > now − 7 d`` with an earlier event at most 7 d before it. An ``OPEN`` challenge
# whose accept_deadline has passed (not yet expired by the worker) no longer counts against the cap.
_REFUSED = """
SELECT (
  EXISTS (SELECT 1 FROM challenge_block WHERE blocker_user_id = %(o)s AND blocked_user_id = %(p)s)
  OR NOT coalesce((SELECT accepts_challenges FROM app_user WHERE id = %(o)s), true)
  OR EXISTS (
       SELECT 1 FROM challenge j
        WHERE j.proposer_user_id = %(p)s AND j.opponent_user_id = %(o)s AND j.status IN ('DECLINED', 'EXPIRED')
          AND j.ended_at > %(now)s - %(cooldown)s
          AND EXISTS (SELECT 1 FROM challenge i
                       WHERE i.proposer_user_id = %(p)s AND i.opponent_user_id = %(o)s
                         AND i.status IN ('DECLINED', 'EXPIRED')
                         AND (i.ended_at, i.id) < (j.ended_at, j.id)
                         AND i.ended_at >= j.ended_at - %(cooldown)s))
  OR (SELECT count(*) FROM challenge
       WHERE proposer_user_id = %(p)s AND opponent_user_id = %(o)s AND status = 'OPEN'
         AND accept_deadline > %(now)s) >= %(cap)s
)
"""


def refused(db: Executor, *, proposer: UUID, opponent: UUID, now: datetime) -> bool:
    row = db.execute(
        _REFUSED, {"p": proposer, "o": opponent, "now": now, "cooldown": COOLDOWN, "cap": PAIR_CAP}
    ).fetchone()
    return bool(row and row[0])


def check_creation(db: Executor, *, proposer: UUID, opponent: UUID, now: datetime) -> None:
    """``403 NOT_ELIGIBLE`` (one byte-identical refusal) for a block, the switch, the cooldown or the pair cap. Call
    after the membership rows are locked ``FOR NO KEY UPDATE``."""
    if refused(db, proposer=proposer, opponent=opponent, now=now):
        raise NotEligible(NOT_ELIGIBLE_MESSAGE)


def validate_times(now: datetime, accept_deadline: datetime, close_at: datetime) -> None:
    """D98 and REQ-H1: the dates a challenge may be created (or approved, with the approval's ``now``) with."""
    if accept_deadline < now + MIN_ACCEPT_WINDOW:
        raise validation_failed(
            [{"pointer": "/accept_deadline", "code": "TOO_EARLY",
              "message": "accept_deadline must be at least 15 minutes ahead"}]
        )  # fmt: skip
    if close_at < accept_deadline:
        raise validation_failed(
            [{"pointer": "/close_at", "code": "TOO_EARLY", "message": "close_at must not be before accept_deadline"}]
        )
    if close_at > now + MAX_AHEAD:
        raise validation_failed(
            [{"pointer": "/close_at", "code": "TOO_LATE", "message": "close_at must be at most 365 days ahead"}]
        )
