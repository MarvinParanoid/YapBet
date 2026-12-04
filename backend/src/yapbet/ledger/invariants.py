"""The ``invariant_check`` job (accounting §7, state machines §10; contract §5): ACC-1…ACC-26 on one snapshot.

:func:`run_invariant_check` (hourly, at worker start and in test teardown):

1. one ``REPEATABLE READ READ ONLY`` transaction as ``yapbet_app``: every query of accounting §7 that returns
   **violating rows** (Q1–Q9, Q11–Q19, Q22–Q26, :data:`QUERIES`, copied verbatim) plus the ACC-10 application step
   (:func:`check_settlement_determinism`: re-run ``settle()`` — ``yapbet_canonical.compute_settlement``, the
   reference port — on the stored predictions, outcome and event time of every market settlement since the last
   passing run and compare kind, reason, totals, residual and every line). Q20/Q21 are not checks: they are the
   ledger side of the reserve identity used by the gateway's reconciliation (``accounts.mirror_at``,
   ``accounts.expected_nonces``);
2. a separate write transaction: ``invariant_check_run (kind = INVARIANT, ok, failures)`` — on failure (a query
   returned a row, ACC-10 differs, or the check itself errored) together with ``settlement_frozen`` and
   ``withdrawals_frozen`` (cause ``INVARIANT``) and an audit event, and an ``InvariantCheckFailed`` critical log
   line. Freezes are lifted only by an operator after a passing run (never here).

``failures`` lists, per failed check, ``{"id": "ACC-n", "query": "Qn", "count": n, "sample": [≤ 20 rows]}``.

M1.5 K5 (defect D-6; stream C's granted edit; auth SEC-AL4, T-SEC-18, T-SEC-56): the same snapshot also verifies

* the **audit chain** (``AUDIT``, :func:`check_audit_chain`): every ``entry_hash`` recomputed with
  ``audit.events.entry_hash``, every ``prev_hash`` link, gap-free ``seq`` (a deleted row breaks it), and a chain that
  does not start at ``seq = 1`` only behind an ``audit_checkpoint`` naming exactly its ``prev_hash`` (SEC-AL5) — so an
  altered, inserted or deleted row (also the first one) is detected;
* every **community log** (``LOG``, :func:`check_community_logs`): the items rebuilt from ``log_entry`` verified with
  ``yapbet_canonical.verify_log`` against all ``signed_head`` rows (index continuity, ``prev_hash`` links, payload
  hashes, Ed25519 signatures of the application log-signing key from ``signing_key``, ``KEY_ROTATED`` handling), the
  stored ``entry_hash`` equal to the recomputed one, one signed head for every index (CF-8), and ``log_head``
  (``next_idx``, ``head_hash``) equal to the last entry.

A failure of either is a failed run like any ACC check: the run row, ``settlement_frozen`` + ``withdrawals_frozen``
(cause ``INVARIANT``), the audit event and the critical ``InvariantCheckFailed`` alert (accounting §7). Samples name
sequence numbers, community ids and verification error codes only, never row contents.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID, uuid7

import psycopg
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool
from yapbet_canonical import KeyTimeline, VerificationError, compute_settlement
from yapbet_canonical.verify.log import verify_log

from yapbet.audit import events
from yapbet.db import deployment
from yapbet.db.tx import Tx, transaction
from yapbet.evidence import log as community_log
from yapbet.freeze import flags as freeze
from yapbet.logging import log_event

logger = logging.getLogger(__name__)

SAMPLE_ROWS = 20


@dataclass(frozen=True, slots=True)
class Check:
    acc: str  # ACC-n
    query: str  # Qn
    sql: str


# accounting §7, verbatim (only the comment lines are dropped). Each returns the violating rows.
QUERIES: tuple[Check, ...] = (
    Check("ACC-1", "Q1", "SELECT sum(balance) FROM ledger_account HAVING sum(balance) <> 0"),
    Check(
        "ACC-2",
        "Q2",
        """SELECT p.id, p.kind FROM posting p JOIN entry e ON e.posting_id = p.id JOIN ledger_account a ON a.id = e.account_id
 WHERE a.kind = 'CHAIN_RESERVE' AND e.amount < 0
   AND (p.kind NOT IN ('DEPOSIT_CREDIT','DEPOSIT_SUSPENSE','GRANT_BUDGET_FUNDING','OPERATOR_FUNDING')
        OR NOT EXISTS (SELECT 1 FROM chain_tx t JOIN deposit d ON d.yap_tx_id = t.yap_tx_id
                        WHERE t.yap_tx_id = p.yap_tx_id AND d.id = p.deposit_id AND -e.amount = t.amount
                          AND t.recipient IN (SELECT address FROM reserve_address)
                          AND t.sender NOT IN (SELECT address FROM reserve_address)))""",
    ),
    Check(
        "ACC-3",
        "Q3",
        """SELECT p.id FROM posting p LEFT JOIN entry e ON e.posting_id = p.id
 GROUP BY p.id HAVING count(e.account_id) < 2 OR coalesce(sum(e.amount), 0) <> 0""",
    ),
    Check(
        "ACC-4",
        "Q4",
        """SELECT id, kind, balance FROM ledger_account
 WHERE (kind <> 'CHAIN_RESERVE' AND balance < 0) OR (kind = 'CHAIN_RESERVE' AND balance > 0)""",
    ),
    Check(
        "ACC-5",
        "Q5",
        """SELECT m.id FROM market m JOIN ledger_account a ON a.market_id = m.id AND a.kind = 'MARKET_ESCROW'
 WHERE m.status NOT IN ('SETTLED','REJECTED')
   AND a.balance <> (SELECT coalesce(sum(p.stake), 0) FROM prediction p WHERE p.market_id = m.id)
UNION ALL
SELECT c.id FROM challenge c JOIN ledger_account a ON a.challenge_id = c.id AND a.kind = 'CHALLENGE_ESCROW'
 WHERE c.status IN ('OPEN','ACCEPTED','CLOSED','PROPOSED','DISPUTED')
   AND a.balance <> CASE WHEN c.status = 'OPEN' THEN c.a ELSE c.a_matched + c.f END
UNION ALL
SELECT m.id FROM market m WHERE NOT EXISTS (SELECT 1 FROM ledger_account a WHERE a.market_id = m.id AND a.kind = 'MARKET_ESCROW')
UNION ALL
SELECT c.id FROM challenge c WHERE NOT EXISTS (SELECT 1 FROM ledger_account a WHERE a.challenge_id = c.id AND a.kind = 'CHALLENGE_ESCROW')""",
    ),
    Check(
        "ACC-6",
        "Q6",
        """SELECT m.id FROM market m JOIN ledger_account a ON a.market_id = m.id AND a.kind = 'MARKET_ESCROW'
 WHERE (m.status IN ('SETTLED','REJECTED') AND a.balance <> 0)
    OR ((m.status = 'SETTLED') <> EXISTS (SELECT 1 FROM settlement s WHERE s.market_id = m.id))
UNION ALL
SELECT c.id FROM challenge c JOIN ledger_account a ON a.challenge_id = c.id AND a.kind = 'CHALLENGE_ESCROW'
 WHERE (c.status IN ('SETTLED','DECLINED','WITHDRAWN','EXPIRED','CANCELLED_MUTUAL') AND a.balance <> 0)
    OR ((c.status = 'SETTLED') <> EXISTS (SELECT 1 FROM settlement s WHERE s.challenge_id = c.id))""",
    ),
    Check(
        "ACC-7",
        "Q7",
        """SELECT market_id FROM settlement WHERE market_id IS NOT NULL GROUP BY market_id HAVING count(*) > 1
UNION ALL
SELECT challenge_id FROM settlement WHERE challenge_id IS NOT NULL GROUP BY challenge_id HAVING count(*) > 1
UNION ALL
SELECT p.market_id FROM posting p WHERE p.kind IN ('SETTLEMENT','REFUND') AND p.market_id IS NOT NULL
 GROUP BY p.market_id HAVING count(*) > 1
UNION ALL
SELECT p.challenge_id FROM posting p WHERE p.kind IN ('SETTLEMENT','REFUND') AND p.challenge_id IS NOT NULL
 GROUP BY p.challenge_id HAVING count(*) > 1""",
    ),
    Check(
        "ACC-8",
        "Q8",
        """SELECT s.id FROM settlement s
 WHERE s.total <> (SELECT coalesce(sum(l.amount), 0) FROM settlement_line l WHERE l.settlement_id = s.id)
    OR s.residual <> (SELECT coalesce(sum(l.residual_share), 0) FROM settlement_line l WHERE l.settlement_id = s.id)
    OR (s.settlement_kind = 'WINNER' AND s.residual >=
        (SELECT count(*) FROM settlement_line l WHERE l.settlement_id = s.id AND l.payout > 0))
    OR (s.posting_id IS NOT NULL AND s.total <>
        (SELECT sum(e.amount) FROM entry e JOIN ledger_account a ON a.id = e.account_id
          WHERE e.posting_id = s.posting_id AND a.kind = 'MEMBER'))
    OR EXISTS (SELECT 1 FROM settlement_line l JOIN ledger_account a ON a.kind = 'MEMBER' AND a.user_id = l.user_id
                LEFT JOIN entry e ON e.posting_id = s.posting_id AND e.account_id = a.id
               WHERE l.settlement_id = s.id AND coalesce(e.amount, 0) <> l.amount)""",
    ),
    Check(
        "ACC-9",
        "Q9",
        """SELECT a.id FROM ledger_account a
 WHERE a.balance <> (SELECT coalesce(sum(e.amount), 0) FROM entry e WHERE e.account_id = a.id)""",
    ),
    Check(
        "ACC-11",
        "Q11",
        """SELECT p.id FROM prediction p JOIN market m ON m.id = p.market_id WHERE p.t >= m.close_at
UNION ALL
SELECT m.id FROM market m
 WHERE m.last_seq <> (SELECT count(DISTINCT seq) FROM (SELECT seq FROM prediction WHERE market_id = m.id
                                                       UNION SELECT seq FROM forecast_revision WHERE market_id = m.id) s)
    OR m.last_seq <> coalesce((SELECT max(seq) FROM (SELECT seq FROM prediction WHERE market_id = m.id
                                                     UNION SELECT seq FROM forecast_revision WHERE market_id = m.id) s), 0)""",
    ),
    Check(
        "ACC-12",
        "Q12",
        """SELECT table_name, column_name, data_type FROM information_schema.columns
 WHERE table_schema = 'yapbet' AND data_type IN ('real','double precision','numeric','money')""",
    ),
    Check(
        "ACC-13",
        "Q13",
        """SELECT p.id FROM posting p JOIN correction c ON c.id = p.correction_id
 WHERE c.community_id IS NOT NULL
   AND NOT EXISTS (SELECT 1 FROM log_entry l WHERE l.community_id = c.community_id AND l.source_id = c.id)
UNION ALL
SELECT p.id FROM posting p
 WHERE p.kind IN ('OPERATOR_TRANSFER','RESERVE_LOSS','UNCLAIMED_CLAIM')
   AND (p.actor_user_id IS NULL OR p.reason IS NULL
        OR NOT EXISTS (SELECT 1 FROM staff_grant g WHERE g.user_id = p.actor_user_id AND g.role = 'OPERATOR'))""",
    ),
    Check(
        "ACC-14",
        "Q14",
        """SELECT c.id FROM challenge c
 WHERE c.f IS NOT NULL AND (
       c.a_matched <> div(c.a::numeric * c.f, c.c)
    OR c.f <> (SELECT -e.amount FROM posting p JOIN entry e ON e.posting_id = p.id JOIN ledger_account a ON a.id = e.account_id
                WHERE p.idempotency_key = 'challenge:' || c.id || ':accept' AND a.kind = 'MEMBER')
    OR (c.a > c.a_matched AND c.a - c.a_matched <>
        (SELECT e.amount FROM posting p JOIN entry e ON e.posting_id = p.id JOIN ledger_account a ON a.id = e.account_id
          WHERE p.idempotency_key = 'challenge:' || c.id || ':release' AND a.kind = 'MEMBER')))""",
    ),
    Check(
        "ACC-15",
        "Q15",
        """SELECT encode(t.yap_tx_id, 'hex') FROM chain_tx t
 WHERE t.height <= (SELECT cursor_height FROM chain_network) - 2
   AND NOT EXISTS (SELECT 1 FROM posting p WHERE p.yap_tx_id = t.yap_tx_id)
   AND NOT EXISTS (SELECT 1 FROM deposit d WHERE d.yap_tx_id = t.yap_tx_id AND d.status = 'SEEN')
UNION ALL
SELECT p.id::text FROM posting p JOIN entry e ON e.posting_id = p.id JOIN ledger_account a ON a.id = e.account_id
 WHERE a.kind IN ('CHAIN_RESERVE','NETWORK_FEES') AND p.yap_tx_id IS NULL""",
    ),
    Check(
        "ACC-16",
        "Q16",
        """SELECT d.id FROM deposit d
 WHERE (SELECT count(*) FROM posting p WHERE p.deposit_id = d.id AND p.kind = 'DEPOSIT_CREDIT') > 1
    OR (d.status = 'CREDITED' AND d.purpose = 'MEMBER'
        AND NOT EXISTS (SELECT 1 FROM posting p JOIN entry e ON e.posting_id = p.id JOIN ledger_account a ON a.id = e.account_id
                         JOIN chain_tx t ON t.yap_tx_id = d.yap_tx_id
                        WHERE p.deposit_id = d.id AND p.kind = 'DEPOSIT_CREDIT' AND a.kind = 'MEMBER'
                          AND a.user_id = d.user_id AND e.amount = t.amount))
    OR (d.status IN ('SUSPENSE','RETURNED')
        AND NOT EXISTS (SELECT 1 FROM posting p WHERE p.deposit_id = d.id AND p.kind = 'DEPOSIT_SUSPENSE'))
    OR (d.status = 'RETURNED' AND NOT EXISTS (SELECT 1 FROM posting p WHERE p.deposit_id = d.id AND p.kind = 'DEPOSIT_RETURN'))
    OR (d.status = 'SEEN' AND EXISTS (SELECT 1 FROM posting p WHERE p.deposit_id = d.id))""",
    ),
    Check(
        "ACC-17",
        "Q17",
        """SELECT w.id FROM withdrawal w JOIN ledger_account a ON a.withdrawal_id = w.id AND a.kind = 'PENDING_WITHDRAWAL'
 WHERE (w.status NOT IN ('FINAL','REJECTED') AND a.balance <> w.gross + CASE WHEN w.fee_waived THEN w.fee_reserved ELSE 0 END)
    OR (w.status IN ('FINAL','REJECTED') AND a.balance <> 0)
    OR ((w.status = 'FINAL') <> EXISTS (SELECT 1 FROM posting p WHERE p.withdrawal_id = w.id AND p.kind = 'WITHDRAWAL_FINAL'))
    OR (w.status = 'FINAL' AND NOT EXISTS (
          SELECT 1 FROM posting p JOIN chain_tx t ON t.yap_tx_id = p.yap_tx_id
           WHERE p.withdrawal_id = w.id AND p.kind = 'WITHDRAWAL_FINAL' AND t.amount = w.net AND t.recipient = w.address
             AND t.fee <= w.fee_reserved))
    OR (SELECT count(*) FROM chain_obligation o WHERE o.withdrawal_id = w.id) > 1
UNION ALL
SELECT w.id FROM withdrawal w
 WHERE NOT EXISTS (SELECT 1 FROM ledger_account a WHERE a.withdrawal_id = w.id AND a.kind = 'PENDING_WITHDRAWAL')""",
    ),
    Check(
        "ACC-18",
        "Q18",
        """SELECT i.id::text FROM chain_intent i JOIN chain_tx t ON t.yap_tx_id = i.final_yap_tx_id
 WHERE t.sender <> i.sender OR t.nonce <> i.nonce
    OR NOT EXISTS (SELECT 1 FROM chain_intent_attempt x WHERE x.intent_id = i.id AND x.yap_tx_id = i.final_yap_tx_id)
UNION ALL
SELECT encode(t.yap_tx_id, 'hex') FROM chain_tx t
 WHERE t.sender IN (SELECT address FROM reserve_address)
   AND (SELECT count(*) FROM chain_intent i WHERE i.final_yap_tx_id = t.yap_tx_id)
     + (SELECT count(*) FROM posting p WHERE p.yap_tx_id = t.yap_tx_id AND p.kind = 'RESERVE_LOSS') <> 1""",
    ),
    Check(
        "ACC-19",
        "Q19",
        """SELECT g.id FROM welcome_grant g
 WHERE (g.status = 'CREDITED') <> EXISTS (SELECT 1 FROM posting p WHERE p.grant_id = g.id)
    OR EXISTS (SELECT 1 FROM posting p JOIN entry e ON e.posting_id = p.id JOIN ledger_account a ON a.id = e.account_id
                WHERE p.grant_id = g.id AND a.kind = 'MEMBER' AND (a.user_id <> g.user_id OR e.amount <> g.amount))""",
    ),
    Check(
        "ACC-22",
        "Q22",
        """SELECT p.id, p.kind FROM posting p JOIN entry e ON e.posting_id = p.id JOIN ledger_account a ON a.id = e.account_id
 WHERE a.kind = 'MEMBER' AND e.amount < 0
   AND (p.kind NOT IN ('STAKE','CHALLENGE_LOCK','CHALLENGE_ACCEPT','WITHDRAWAL_REQUEST','UNCLAIMED_SWEEP')
        OR a.user_id <> p.user_id
        OR (p.kind = 'UNCLAIMED_SWEEP'
            AND NOT EXISTS (SELECT 1 FROM app_user u WHERE u.id = p.user_id AND u.status IN ('DELETION_PENDING','DELETED'))))""",
    ),
    Check(
        "ACC-23",
        "Q23",
        """SELECT o.id::text FROM chain_obligation o
 WHERE o.cancel_state = 'CANCELLED' AND obligation_exec_state_of(o.id) NOT IN ('NEVER_SIGNED','PROVEN_NOT_EXECUTED')
UNION ALL
SELECT p.id::text FROM posting p JOIN chain_obligation o ON o.withdrawal_id = p.withdrawal_id
 WHERE p.kind = 'WITHDRAWAL_REJECT' AND o.cancel_state <> 'CANCELLED'
UNION ALL
SELECT p.id::text FROM posting p JOIN chain_obligation o ON o.deposit_id = p.deposit_id
 WHERE p.kind = 'DEPOSIT_CREDIT' AND p.yap_tx_id IS NULL AND o.cancel_state <> 'CANCELLED'
UNION ALL
SELECT x.id::text FROM chain_intent_attempt x JOIN chain_intent i ON i.id = x.intent_id
  JOIN chain_obligation o ON o.id = i.obligation_id
 WHERE o.cancel_requested_at IS NOT NULL AND x.signed_at > o.cancel_requested_at
UNION ALL
SELECT i.id::text FROM chain_intent i WHERE NOT EXISTS (SELECT 1 FROM chain_intent_attempt x WHERE x.intent_id = i.id)""",
    ),
    Check(
        "ACC-24",
        "Q24",
        """SELECT encode(t.yap_tx_id, 'hex') FROM chain_tx t JOIN posting p ON p.yap_tx_id = t.yap_tx_id
 WHERE t.sender IN (SELECT address FROM reserve_address) AND t.recipient IN (SELECT address FROM reserve_address)
   AND (p.kind <> 'RESERVE_TRANSFER_FEE'
        OR EXISTS (SELECT 1 FROM entry e JOIN ledger_account a ON a.id = e.account_id
                    WHERE e.posting_id = p.id AND a.kind NOT IN ('OPERATOR_FEES','NETWORK_FEES'))
        OR (SELECT sum(e.amount) FROM entry e JOIN ledger_account a ON a.id = e.account_id
             WHERE e.posting_id = p.id AND a.kind = 'NETWORK_FEES') <> t.fee)""",
    ),
    Check(
        "ACC-25",
        "Q25",
        """SELECT 'day ' || (g.credited_at AT TIME ZONE 'UTC')::date FROM welcome_grant g JOIN grant_policy pol ON pol.version = g.policy_version
 WHERE g.status = 'CREDITED' GROUP BY (g.credited_at AT TIME ZONE 'UTC')::date HAVING count(*) > max(pol.daily_cap)
UNION ALL
SELECT 'inviter ' || g.inviter_user_id FROM welcome_grant g JOIN grant_policy pol ON pol.version = g.policy_version
 WHERE g.status = 'CREDITED' GROUP BY g.inviter_user_id HAVING count(*) > max(pol.per_inviter_cap)
UNION ALL
SELECT 'budget' FROM ledger_account WHERE kind = 'GRANT_BUDGET' AND balance < 0""",
    ),
    Check(
        "ACC-26",
        "Q26",
        """SELECT p.id::text FROM posting p JOIN withdrawal w ON w.id = p.withdrawal_id
 WHERE p.kind = 'FEE_WAIVER'
   AND (NOT w.fee_waived OR NOT EXISTS (SELECT 1 FROM deletion_request r WHERE r.user_id = w.user_id AND r.requested_at <= w.requested_at))
UNION ALL
SELECT w.user_id::text FROM withdrawal w JOIN deletion_request r ON r.user_id = w.user_id
 WHERE w.fee_waived AND w.status <> 'REJECTED' AND w.requested_at >= r.requested_at
   AND w.fee_reserved > (SELECT min_fee FROM chain_network)
 GROUP BY w.user_id HAVING count(*) > 1""",
    ),
)

# --- mode-specific checks (docs/spec/standalone-contract.md §3) -------------------------------------------------------
# The BACKED text above is never edited. YAPCHAIN_BACKED runs QUERIES plus BK-1; STANDALONE runs QUERIES without the
# chain checks (subsumed by SA-1), with the ACC-4 variant that admits the ISSUANCE contra balance, plus SA-1..SA-4.
STANDALONE_SKIPPED = frozenset({"ACC-2", "ACC-15", "ACC-16", "ACC-17", "ACC-18", "ACC-23", "ACC-24", "ACC-26"})
ACC4_STANDALONE = Check(
    "ACC-4",
    "Q4",
    """SELECT id, kind, balance FROM ledger_account
 WHERE (kind <> 'ISSUANCE' AND balance < 0) OR (kind = 'ISSUANCE' AND balance > 0)""",
)
SA_CHECKS: tuple[Check, ...] = (
    Check(
        "SA-1",
        "SA1",
        """SELECT a.id::text, 'chain account' FROM ledger_account a
 WHERE a.kind IN ('CHAIN_RESERVE','NETWORK_FEES','SUSPENSE_DEPOSIT')
UNION ALL
SELECT p.id::text, 'chain posting' FROM posting p
 WHERE p.yap_tx_id IS NOT NULL OR p.deposit_id IS NOT NULL OR p.withdrawal_id IS NOT NULL OR p.obligation_id IS NOT NULL
UNION ALL SELECT 'chain_network', 'row' WHERE EXISTS (SELECT 1 FROM chain_network)
UNION ALL SELECT 'reserve_address', 'row' WHERE EXISTS (SELECT 1 FROM reserve_address)
UNION ALL SELECT 'chain_tx', 'row' WHERE EXISTS (SELECT 1 FROM chain_tx)
UNION ALL SELECT 'deposit', 'row' WHERE EXISTS (SELECT 1 FROM deposit)
UNION ALL SELECT 'withdrawal', 'row' WHERE EXISTS (SELECT 1 FROM withdrawal)
UNION ALL SELECT 'chain_obligation', 'row' WHERE EXISTS (SELECT 1 FROM chain_obligation)
UNION ALL SELECT 'chain_intent', 'row' WHERE EXISTS (SELECT 1 FROM chain_intent)
UNION ALL SELECT 'chain_intent_attempt', 'row' WHERE EXISTS (SELECT 1 FROM chain_intent_attempt)""",
    ),
    Check(
        "SA-2",
        "SA2",
        """SELECT p.id::text, 'issuance entry outside an operator ISSUANCE_FUNDING' FROM posting p
  JOIN entry e ON e.posting_id = p.id JOIN ledger_account a ON a.id = e.account_id
 WHERE a.kind = 'ISSUANCE'
   AND (p.kind <> 'ISSUANCE_FUNDING' OR p.actor_user_id IS NULL OR p.reason IS NULL
        OR NOT EXISTS (SELECT 1 FROM staff_grant g WHERE g.user_id = p.actor_user_id AND g.role = 'OPERATOR'
                        AND g.granted_at <= p.t AND (g.revoked_at IS NULL OR g.revoked_at > p.t)))
UNION ALL
SELECT p.id::text, 'ISSUANCE_FUNDING shape' FROM posting p
 WHERE p.kind = 'ISSUANCE_FUNDING'
   AND ((SELECT count(*) FROM entry e WHERE e.posting_id = p.id) <> 2
        OR NOT EXISTS (SELECT 1 FROM entry e JOIN ledger_account a ON a.id = e.account_id
                        WHERE e.posting_id = p.id AND a.kind = 'ISSUANCE' AND e.amount < 0)
        OR NOT EXISTS (SELECT 1 FROM entry e JOIN ledger_account a ON a.id = e.account_id
                        WHERE e.posting_id = p.id AND a.kind = 'GRANT_BUDGET' AND e.amount > 0))""",
    ),
    Check(
        "SA-3",
        "SA3",
        """SELECT (-a.balance)::text, c.issuance_cap::text FROM ledger_account a, deployment_mode_event c
 WHERE a.kind = 'ISSUANCE' AND c.kind = 'INIT' AND -a.balance > c.issuance_cap""",
    ),
    Check(
        "SA-4",
        "SA4",
        """SELECT 'issuance accounts', count(*)::text FROM ledger_account WHERE kind = 'ISSUANCE' HAVING count(*) <> 1
UNION ALL
SELECT 'mode record', 'no STANDALONE row with a cap'
 WHERE NOT EXISTS (SELECT 1 FROM deployment_mode_event WHERE mode = 'STANDALONE' AND issuance_cap IS NOT NULL)""",
    ),
)
BK1 = Check(
    "BK-1",
    "BK1",
    """SELECT a.id::text FROM ledger_account a WHERE a.kind = 'ISSUANCE'
UNION ALL
SELECT p.id::text FROM posting p WHERE p.kind = 'ISSUANCE_FUNDING'""",
)


def checks_for(mode: deployment.Mode) -> tuple[Check, ...]:
    """The accounting queries that run in a deployment of ``mode`` (BACKED: ``QUERIES`` unchanged, plus BK-1)."""
    if mode is deployment.Mode.YAPCHAIN_BACKED:
        return (*QUERIES, BK1)
    base = tuple(ACC4_STANDALONE if c.acc == "ACC-4" else c for c in QUERIES if c.acc not in STANDALONE_SKIPPED)
    return (*base, *SA_CHECKS)


CHECKS_BY_ACC = {c.acc: c for c in (*QUERIES, BK1, *SA_CHECKS)}


def _jsonable(value: Any) -> Any:
    if value is None or isinstance(value, bool | int | str):
        return value
    if isinstance(value, bytes | memoryview):
        return bytes(value).hex()
    return str(value)  # UUID, Decimal, date


@dataclass(frozen=True, slots=True)
class Failure:
    acc: str
    query: str
    count: int
    sample: list[list[Any]] = field(default_factory=list)

    def as_json(self) -> dict[str, Any]:
        return {"id": self.acc, "query": self.query, "count": self.count, "sample": self.sample}


def run_query(conn: psycopg.Connection[Any], check: Check) -> Failure | None:
    """Run one check; a :class:`Failure` with up to 20 sample rows if it returns any row."""
    rows = conn.execute(check.sql).fetchall()
    if not rows:
        return None
    sample = [[_jsonable(v) for v in row] for row in rows[:SAMPLE_ROWS]]
    return Failure(check.acc, check.query, len(rows), sample)


def check_settlement_determinism(conn: psycopg.Connection[Any], since: datetime | None) -> Failure | None:
    """ACC-10: re-run ``settle()`` for every market settlement committed since ``since`` (all if ``None``) and
    compare kind, reason, scored, totals, pools, residual and every line with the stored rows. Challenge settlements
    have no ``settle()`` re-run (accounting §6: the winner takes the whole escrow, checked by Q8/Q14)."""
    settlements = conn.execute(
        """SELECT s.id, s.market_id, s.outcome, s.event_time, s.settlement_kind, s.settlement_reason, s.scored,
                  s.total, s.eligible_total, s.late_refund_total, s.winning_pool, s.losing_pool, s.residual
             FROM settlement s WHERE s.market_id IS NOT NULL AND (%s::timestamptz IS NULL OR s.t >= %s::timestamptz)
            ORDER BY s.t, s.id""",
        (since, since),
    ).fetchall()
    bad: list[list[Any]] = []
    for s in settlements:
        sid, market_id, outcome, event_time = s[0], s[1], s[2], s[3]
        leaves = [
            {"seq": int(seq), "kind": "PREDICTION", "participant": str(user), "side": side, "stake": int(stake),
             "accepted_at": t}
            for seq, user, side, stake, t in conn.execute(
                "SELECT seq, user_id, side, stake, t FROM prediction WHERE market_id = %s ORDER BY seq", (market_id,)
            ).fetchall()
        ]  # fmt: skip
        summary, lines = compute_settlement(leaves, outcome, event_time)
        stored = (s[4], s[5], s[6], *(None if v is None else str(v) for v in s[7:13]))
        computed = (summary.kind, summary.reason, summary.scored, summary.total, summary.eligible_total,
                    summary.late_refund_total, summary.winning_pool, summary.losing_pool, summary.residual)  # fmt: skip
        stored_lines = {
            str(u): tuple(str(v) for v in rest)
            for u, *rest in conn.execute(
                """SELECT user_id, stake_total, eligible_stake, payout, residual_share, late_refund, amount
                     FROM settlement_line WHERE settlement_id = %s""",
                (sid,),
            ).fetchall()
        }
        computed_lines = {
            ln["participant"]: (ln["stake_total"], ln["eligible_stake"], ln["payout"], ln["residual_share"],
                                ln["late_refund"], ln["amount"])
            for ln in lines
        }  # fmt: skip
        if stored != computed or stored_lines != computed_lines:
            bad.append([str(sid)])
    if not bad:
        return None
    return Failure("ACC-10", "settle()", len(bad), bad[:SAMPLE_ROWS])


def check_audit_chain(conn: psycopg.Connection[Any]) -> Failure | None:
    """K5: the audit hash chain (SEC-AL4), including its start (genesis or a matching SEC-AL5 checkpoint)."""
    problems: list[list[Any]] = []
    bad = events.verify(conn)
    if bad is not None:
        problems.append([str(bad), "CHAIN_BROKEN"])
    first = conn.execute("SELECT seq, prev_hash FROM audit_event ORDER BY seq LIMIT 1").fetchone()
    if first is not None and int(first[0]) > 1:
        anchored = conn.execute(
            "SELECT 1 FROM audit_checkpoint WHERE pruned_until_seq = %s AND entry_hash = %s",
            (int(first[0]) - 1, bytes(first[1])),
        ).fetchone()
        if anchored is None:
            problems.append([str(first[0]), "START_WITHOUT_CHECKPOINT"])
    if not problems:
        return None
    return Failure("AUDIT", "audit-chain", len(problems), problems)


_LOG_PAGE = 500


def _timeline(conn: psycopg.Connection[Any]) -> KeyTimeline | None:
    """The application log-signing key timeline from its root key (later keys come from ``KEY_ROTATED`` entries)."""
    row = conn.execute(
        """SELECT key_id, public_key, activated_at FROM signing_key WHERE purpose = 'LOG_SIGNING'
            ORDER BY introduced_by IS NOT NULL, activated_at LIMIT 1"""
    ).fetchone()
    if row is None:
        return None
    return KeyTimeline(str(row[0]), bytes(row[1]).hex(), community_log.format_timestamp(row[2]))


def _verify_one_log(conn: psycopg.Connection[Any], community_id: UUID, next_idx: int,
                    head_hash: bytes | None) -> list[Any] | None:  # fmt: skip
    """The first problem of one community's log, or ``None``."""
    entries: list[dict[str, Any]] = []
    try:
        while True:
            page = community_log.items(conn, community_id, from_index=len(entries), limit=_LOG_PAGE)
            entries.extend(page)
            if len(page) < _LOG_PAGE:
                break
    except VerificationError as exc:  # a stored payload that is not canonical JSON any more
        return [str(community_id), exc.code.value]
    heads: list[dict[str, Any]] = [
        {
            "record": {
                "schema": "yapbet.head/1",
                "community_id": str(community_id),
                "index": str(idx),
                "entry_hash": bytes(entry_hash).hex(),
                "signed_at": community_log.format_timestamp(signed_at),
            },
            "key_id": str(key_id),
            "signature": bytes(signature).hex(),
        }
        for idx, entry_hash, key_id, signature, signed_at in conn.execute(
            """SELECT idx, entry_hash, key_id, signature, signed_at FROM signed_head WHERE community_id = %s
                ORDER BY idx, signed_at""",
            (community_id,),
        ).fetchall()
    ]
    timeline = _timeline(conn)
    if timeline is None:
        return [str(community_id), "NO_SIGNING_KEY"]
    rotations = [e["payload"]["rotation"]["operator_id"] for e in entries if e["entry"]["type"] == "KEY_ROTATED"]
    try:
        result = verify_log(entries, heads, timeline, community_id=str(community_id),
                            operator_id=rotations[0] if rotations else "")  # fmt: skip
    except VerificationError as exc:
        return [str(community_id), exc.code.value]
    return _log_consistency(conn, community_id, computed=result.entry_hashes, heads=heads, next_idx=next_idx,
                            head_hash=head_hash,
                            last=bytes.fromhex(result.last_entry_hash) if entries else None)  # fmt: skip


def _log_consistency(conn: psycopg.Connection[Any], community_id: UUID, *, computed: dict[int, str],
                     heads: list[dict[str, Any]], next_idx: int, head_hash: bytes | None,
                     last: bytes | None) -> list[Any] | None:  # fmt: skip
    """The stored hashes, one signed head per index (CF-8) and ``log_head`` against the verified chain."""
    stored = {
        int(idx): bytes(h).hex()
        for idx, h in conn.execute(
            "SELECT idx, entry_hash FROM log_entry WHERE community_id = %s", (community_id,)
        ).fetchall()
    }
    if stored != computed:
        return [str(community_id), "ENTRY_HASH_MISMATCH"]
    if {int(h["record"]["index"]) for h in heads} != set(range(len(computed))):
        return [str(community_id), "HEAD_MISSING"]
    if next_idx != len(computed) or head_hash != last:
        return [str(community_id), "LOG_HEAD_MISMATCH"]
    return None


def check_community_logs(conn: psycopg.Connection[Any]) -> Failure | None:
    """K5: every community log against its signed heads and its ``log_head`` (canonical formats §6, §10.2)."""
    bad: list[list[Any]] = []
    heads = conn.execute("SELECT community_id, next_idx, head_hash FROM log_head ORDER BY community_id").fetchall()
    known = {UUID(str(r[0])) for r in heads}
    for community_id, next_idx, head_hash in heads:
        problem = _verify_one_log(conn, UUID(str(community_id)), int(next_idx),
                                  None if head_hash is None else bytes(head_hash))  # fmt: skip
        if problem is not None:
            bad.append(problem)
    for (orphan,) in conn.execute("SELECT DISTINCT community_id FROM log_entry").fetchall():
        if UUID(str(orphan)) not in known:
            bad.append([str(orphan), "LOG_HEAD_MISSING"])
    if not bad:
        return None
    return Failure("LOG", "community-log", len(bad), bad[:SAMPLE_ROWS])


def check_snapshot(conn: psycopg.Connection[Any], *, since: datetime | None = None) -> list[Failure]:
    """Every check on the connection's current transaction (call inside one ``REPEATABLE READ`` snapshot): the
    accounting queries, ACC-10 and the K5 chain verifications."""
    record = deployment.read(conn)
    if (
        record is None
    ):  # fail closed: a database without a mode is not a valid ledger (docs/spec/standalone-contract.md §1)
        return [Failure("MODE", "mode", 1, [["no deployment mode is recorded"]])]
    failures = [f for f in (run_query(conn, c) for c in checks_for(record.mode)) if f is not None]
    acc10 = check_settlement_determinism(conn, since)
    if acc10 is not None:
        failures.append(acc10)
    for chain in (check_audit_chain, check_community_logs):
        found = chain(conn)
        if found is not None:
            failures.append(found)
    return failures


@dataclass(frozen=True, slots=True)
class RunReport:
    run_id: UUID
    ok: bool
    failures: list[Failure]
    started_at: datetime
    finished_at: datetime


FreezeRaiser = Callable[[Tx, str], None]


def raise_invariant_freeze(tx: Tx, reason: str) -> None:
    """Accounting §7 "On failure" step 1: ``settlement_frozen`` + ``withdrawals_frozen``, cause ``INVARIANT``, through
    stream C's freeze API (``yapbet.freeze.flags.raise_freeze``: an upsert that never weakens an active freeze)."""
    freeze.raise_freeze(
        tx, freeze.INVARIANT_FLAGS, cause=freeze.FreezeCause.INVARIANT, reason=reason[:2000], set_by="invariant_check"
    )


def _last_passing_start(conn: psycopg.Connection[Any]) -> datetime | None:
    row = conn.execute("SELECT max(started_at) FROM invariant_check_run WHERE kind = 'INVARIANT' AND ok").fetchone()
    return None if row is None else row[0]


def run_invariant_check(
    pool: ConnectionPool,
    *,
    strict_lock_order: bool,
    raise_freeze: FreezeRaiser = raise_invariant_freeze,
    full: bool = False,
    run_trigger: str = "MANUAL",
) -> RunReport:
    """One run: snapshot checks, then the run row (and on failure the freezes and the audit event).

    ``full`` re-runs ``settle()`` for every settlement (restore drill) instead of those since the last passing run.
    ``run_trigger`` is recorded in the run row (revision 0005): ``SCHEDULED`` (the worker, at start and hourly),
    ``EVENT`` or ``MANUAL`` (operator, restore drill, test teardown; the default).
    """
    if run_trigger not in ("SCHEDULED", "EVENT", "MANUAL"):
        raise ValueError(f"run_trigger {run_trigger!r}")
    failures: list[Failure]
    with pool.connection() as conn, conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        row = conn.execute("SELECT yb_now()").fetchone()
        assert row is not None
        started_at: datetime = row[0]
        try:
            failures = check_snapshot(conn, since=None if full else _last_passing_start(conn))
        except psycopg.Error as exc:  # the job itself errored: that is a failed run (accounting §7)
            failures = [Failure("JOB", "error", 1, [[type(exc).__name__, exc.sqlstate]])]
    ok = not failures
    run_id = uuid7()
    with transaction(pool, strict_lock_order=strict_lock_order) as tx:
        finished_at = tx.now()
        tx.execute(
            """INSERT INTO invariant_check_run (id, kind, started_at, finished_at, ok, failures, run_trigger)
               VALUES (%s, 'INVARIANT', %s, %s, %s, %s, %s)""",
            (run_id, started_at, finished_at, ok, Jsonb([f.as_json() for f in failures]), run_trigger),
        )
        if not ok:
            summary = ", ".join(f"{f.acc}×{f.count}" for f in failures)
            raise_freeze(tx, f"invariant check {run_id} failed: {summary}")
            if any(f.acc.startswith("SA-") or f.acc == "MODE" for f in failures):
                # STANDALONE: the standalone analogue of a reserve shortfall also pauses new exposure (contract §3)
                freeze.raise_freeze(
                    tx,
                    freeze.ALL_FLAGS,
                    cause=freeze.FreezeCause.INVARIANT,
                    reason=f"invariant check {run_id} failed: {summary}"[:2000],
                    set_by="invariant_check",
                )
            events.append(
                tx,
                actor_kind="SYSTEM",
                action="INVARIANT_CHECK_FAILED",
                target_type="invariant_check_run",
                target_id=run_id,
                details={"failed": [f.acc for f in failures]},
            )
    if ok:
        log_event(logger, logging.INFO, "invariant_check.passed", check="invariant_check", count=len(QUERIES) + 3)
    else:
        log_event(
            logger,
            logging.CRITICAL,
            "InvariantCheckFailed",
            check=",".join(f.acc for f in failures),
            count=sum(f.count for f in failures),
        )
    return RunReport(run_id, ok, failures, started_at, finished_at)


def violations(conn: psycopg.Connection[Any], accs: Sequence[str] | None = None) -> dict[str, Failure]:
    """Test and support helper: the failing checks (by ACC id, ``AUDIT``, ``LOG``) on the connection's current
    state."""
    if accs is None:
        record = deployment.read(conn)
        chosen = QUERIES if record is None else checks_for(record.mode)
    else:
        mode = deployment.read(conn)
        chosen = tuple(
            ACC4_STANDALONE
            if a == "ACC-4" and mode is not None and mode.mode is deployment.Mode.STANDALONE
            else CHECKS_BY_ACC[a]
            for a in accs
            if a in CHECKS_BY_ACC
        )
    out = {f.acc: f for f in (run_query(conn, c) for c in chosen) if f is not None}
    if accs is None or "ACC-10" in accs:
        acc10 = check_settlement_determinism(conn, None)
        if acc10 is not None:
            out["ACC-10"] = acc10
    for name, chain in (("AUDIT", check_audit_chain), ("LOG", check_community_logs)):
        if accs is None or name in accs:
            found = chain(conn)
            if found is not None:
                out[name] = found
    return out
