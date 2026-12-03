"""Test-mode driver of the real-chain acceptance (``YAPBET_ENVIRONMENT=test`` only; M1.2 integration).

The gateway's integrated end-to-end tests run the backend's REAL code in subprocesses (the gateway never imports
the application). Identity, communities, markets and challenges have no services before M1.3+, so this driver
creates the minimal rows the scenario needs as the application role — a member with an account and a deposit code,
an operator, a community with a market and a challenge — and drives A's escrow primitives on them::

    python -m yapbet.cli.e2e_driver '[{"op": "people"}, {"op": "balances", "user_id": "..."}]'

prints one JSON line ``{"results": [...]}``; an error ends the batch with ``{"error": {...}}`` (exit 3). It refuses
to run in any other environment (exit 2).
"""

from __future__ import annotations

import json
import secrets
import sys
from typing import Any
from uuid import UUID, uuid7

import psycopg
from psycopg_pool import ConnectionPool

from yapbet.config import ConfigError, load_settings, require
from yapbet.db.pool import open_pool
from yapbet.db.tx import Tx, transaction
from yapbet.errors import YapbetError
from yapbet.ledger import accounts, escrow, invariants
from yapbet.ledger.contracts import AccountKind
from yapbet.transfers.deposits import codes, sealing

STRICT = True


def _user(tx: Tx, *, staff: bool) -> UUID:
    uid = uuid7()
    tx.execute(
        """INSERT INTO app_user (id, email, display_name, locale, status, age_confirmed_at, age_threshold,
                                 terms_version, terms_accepted_at)
           VALUES (%s, %s, %s, 'en', 'ACTIVE', yb_now(), 18, 'e2e-1', yb_now())""",
        (uid, f"{uid}@e2e.invalid", ("operator " if staff else "member ") + str(uid)[-6:]),
    )
    if staff:
        tx.execute("INSERT INTO staff_grant (user_id, role) VALUES (%s, 'OPERATOR')", (uid,))
    else:
        accounts.open_member_account(tx, uid)
    return uid


def people(pool: ConnectionPool) -> dict[str, Any]:
    with transaction(pool, strict_lock_order=STRICT) as tx:
        member = _user(tx, staff=False)
        opponent = _user(tx, staff=False)
        staff = _user(tx, staff=True)
    sealer = sealing.from_settings(load_settings())  # M1.5 stream C: deposit codes are sealed (SEC-DC2)
    with transaction(pool, strict_lock_order=STRICT) as tx:
        code = codes.ensure_code(tx, member, sealer=sealer)
    return {"member": str(member), "opponent": str(opponent), "staff": str(staff), "code": code.code}


def _balances(tx: Tx, user: UUID) -> dict[str, Any]:
    b = accounts.member_balances(tx, user)
    rows = tx.execute(
        "SELECT kind, balance FROM ledger_account WHERE user_id IS NULL AND market_id IS NULL "
        "AND challenge_id IS NULL AND withdrawal_id IS NULL ORDER BY kind"
    ).fetchall()
    t = accounts.ledger_totals(tx)
    return {
        "member": {"available": b.available, "locked": b.locked, "withdrawals_in_progress": b.withdrawals_in_progress,
                   "holdings": b.holdings},
        "singletons": {str(k): int(v) for k, v in rows},
        "mirror": t.mirror,
        "liabilities_and_operator_funds": t.liabilities_and_operator_funds,
    }  # fmt: skip


def balances(pool: ConnectionPool, user: UUID) -> dict[str, Any]:
    with transaction(pool, strict_lock_order=STRICT) as tx:
        return _balances(tx, user)


def escrow_demo(pool: ConnectionPool, member: UUID, opponent: UUID, *, stake: int, lock: int) -> dict[str, Any]:
    """A's escrow primitives on minimal rows: a market STAKE (P4: available → market escrow, stays locked while the
    market is open), and a challenge LOCK then RELEASE (P5, H4 withdraw: available → challenge escrow → back)."""
    before = balances(pool, member)
    cid, mid, pid, chid = uuid7(), uuid7(), uuid7(), uuid7()
    with transaction(pool, strict_lock_order=STRICT) as tx:
        tx.execute("INSERT INTO community (id, name, language, created_by_user_id) VALUES (%s, %s, 'en', %s)",
                   (cid, f"e2e {str(cid)[-6:]}", member))  # fmt: skip
        tx.execute(
            """INSERT INTO community_policy (community_id, version, min_stake, stake_cap, dispute_window_s,
                                             created_by_user_id) VALUES (%s, 1, 10000, 10000000000, 86400, %s)""",
            (cid, member),
        )
        tx.execute("INSERT INTO membership (community_id, user_id, role) VALUES (%s, %s, 'OWNER')", (cid, member))
        tx.execute("INSERT INTO membership (community_id, user_id) VALUES (%s, %s)", (cid, opponent))
        tx.execute(
            """INSERT INTO market (id, community_id, policy_version, created_by_user_id, resolver_user_id, visibility,
                                   ambiguity_rule, status, close_at, resolve_by, opened_at, last_event_at, created_at,
                                   next_due_at)
               VALUES (%s, %s, 1, %s, %s, 'OPEN', 'INVALID', 'OPEN', yb_now() + interval '1 day',
                       yb_now() + interval '2 days', yb_now(), yb_now(), yb_now(), yb_now() + interval '1 day')""",
            (mid, cid, member, member),
        )
        escrow.open_market_escrow(tx, mid, cid)
        tx.execute(
            """INSERT INTO market_pseudonym (market_id, user_id, community_id, label, pmid, created_at)
               VALUES (%s, %s, %s, %s, %s, yb_now())""",
            (mid, member, cid, 100_000 + secrets.randbelow(900_000), secrets.token_hex(8)),
        )
        tx.execute(
            """INSERT INTO market_position (market_id, user_id, community_id, side, first_seq, created_at)
               VALUES (%s, %s, %s, 'YES', 1, yb_now())""",
            (mid, member, cid),
        )
        tx.execute(
            """INSERT INTO prediction (id, market_id, community_id, user_id, seq, t, side, stake)
               VALUES (%s, %s, %s, %s, 1, yb_now(), 'YES', %s)""",
            (pid, mid, cid, member, stake),
        )
        tx.execute("UPDATE market SET last_seq = 1, last_event_at = yb_now() WHERE id = %s", (mid,))
        staked = escrow.stake(tx, market_id=mid, community_id=cid, user_id=member, prediction_id=pid, amount=stake)
    with transaction(pool, strict_lock_order=STRICT) as tx:
        tx.execute(
            """INSERT INTO challenge (id, community_id, policy_version, proposer_user_id, opponent_user_id, claim,
                                      yes_means, source_text, proposer_side, a, c, accept_deadline, close_at,
                                      last_event_at, created_at, next_due_at)
               VALUES (%s, %s, 1, %s, %s, 'e2e claim', 'yes means yes', 'source', 'YES', %s, %s,
                       yb_now() + interval '1 day', yb_now() + interval '2 days', yb_now(), yb_now(),
                       yb_now() + interval '1 day')""",
            (chid, cid, member, opponent, lock, lock),
        )
        escrow.open_challenge_escrow(tx, chid, cid)
        locked = escrow.challenge_lock(tx, challenge_id=chid, community_id=cid, proposer_id=member, a=lock)
    during = balances(pool, member)
    with transaction(pool, strict_lock_order=STRICT) as tx:
        tx.execute(
            "UPDATE challenge SET status = 'WITHDRAWN', ended_at = yb_now(), next_due_at = NULL WHERE id = %s", (chid,)
        )
        released = escrow.challenge_release(tx, challenge_id=chid, community_id=cid, proposer_id=member, amount=lock)
    after = balances(pool, member)
    with transaction(pool, strict_lock_order=STRICT) as tx:
        escrows = {
            "market_escrow": int(tx.execute("SELECT balance FROM ledger_account WHERE market_id = %s", (mid,))
                                 .fetchone()[0]),  # type: ignore[index]
            "challenge_escrow": int(tx.execute("SELECT balance FROM ledger_account WHERE challenge_id = %s", (chid,))
                                    .fetchone()[0]),  # type: ignore[index]
        }  # fmt: skip
    return {
        "market": str(mid),
        "challenge": str(chid),
        "postings": {"stake": str(staked.id), "challenge_lock": str(locked.id), "challenge_release": str(released.id)},
        "before": before["member"],
        "during": during["member"],
        "after": after["member"],
        "escrows_after": escrows,
    }


def invariant_check(pool: ConnectionPool) -> dict[str, Any]:
    rep = invariants.run_invariant_check(pool, strict_lock_order=STRICT, run_trigger="MANUAL")
    return {"run": str(rep.run_id), "ok": rep.ok, "failures": [f.as_json() for f in rep.failures]}


def _op(pool: ConnectionPool, a: dict[str, Any]) -> Any:
    op = a["op"]
    if op == "people":
        return people(pool)
    if op == "balances":
        return balances(pool, UUID(a["user_id"]))
    if op == "escrow_demo":
        return escrow_demo(pool, UUID(a["member"]), UUID(a["opponent"]), stake=int(a["stake"]), lock=int(a["lock"]))
    if op == "invariant_check":
        return invariant_check(pool)
    if op == "singleton":
        with transaction(pool, strict_lock_order=STRICT) as tx:
            row = tx.execute("SELECT balance FROM ledger_account WHERE kind = %s", (AccountKind(a["kind"]),)).fetchone()
            return 0 if row is None else int(row[0])
    raise ValueError(f"unknown op {op!r}")


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    try:
        settings = load_settings()
        require(settings, "app")
    except ConfigError as e:
        print(json.dumps({"error": {"class": "ConfigError", "detail": str(e)}}))
        return 2
    if not settings.is_test:
        print(json.dumps({"error": {"class": "ConfigError", "detail": "test environment only"}}))
        return 2
    assert settings.app_db is not None
    pool = open_pool(settings.app_db, max_size=2, statement_timeout="60s", wait=True)
    results: list[Any] = []
    try:
        for a in json.loads(args[0]):
            results.append(_op(pool, a))
    except (YapbetError, ValueError, psycopg.Error) as e:
        print(json.dumps({"results": results, "error": {"class": type(e).__name__, "detail": str(e)}}, default=str))
        return 3
    finally:
        pool.close()
    print(json.dumps({"results": results}, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
