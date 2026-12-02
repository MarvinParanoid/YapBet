"""Restore tooling, gateway side: re-import journaled attempts newer than a restored database (accounting §9.6,
T-CRASH-16; M1.2 integration contracts §15 R).

The journal is the gateway's; the application's rows are the application's. A restore therefore runs three steps,
each by the owner of what it writes (``docs/spec/runbooks`` "Restore from backup"):

1. :func:`export_missing` (``yapbet-gateway restore-export``; gateway role, read-only): verifies the journal and
   writes, for every journaled attempt the database lacks, the application records its obligation needs — the
   obligation terms and, for a withdrawal, the withdrawal record — if the restored database lacks the obligation;
2. ``yapbet-admin restore-obligations`` (backend package, application role): re-creates the withdrawal, its request
   posting, review and approval, and the obligation with its journaled id, through the application's own code and
   guards;
3. :func:`reimport_journal` (``yapbet-gateway reimport-journal``, or the service at start with ``[restore]``): runs
   as the **owner** (``yapbet_migrator`` → ``yapbet_owner``) with ``SET LOCAL yapbet.journal_reimport = 'on'``, the
   only bypass of ``obligation_signing_guard`` (bytes that already exist are imported even if the obligation was
   cancelled or signing is frozen — forgetting them would be worse). It writes only gateway tables: the intent at the
   journaled nonce (``next_nonce`` raised past it, never lowered), the attempt with its number and decoded fields,
   then ``SIGNED → BROADCAST → UNKNOWN`` (**potentially executable**), or ``NOT_EXECUTED`` if the journal recorded
   its proof, or ``FINAL`` if the watcher already recorded its execution. It never writes an application table: an
   obligation the database lacks stops it (:class:`RestoreNeedsOwnerDecision`, "run step 2 first"); the backend's
   withdrawal worker moves an ``APPROVED`` withdrawal to ``SENT`` once its attempt is back.

Only then may the gateway allocate again; a re-imported obligation is released only after a proof, like any other.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg

from yapbet_gateway.db import Connection, transaction
from yapbet_gateway.errors import JournalError
from yapbet_gateway.journal import Journal
from yapbet_gateway.service.records import JournaledAttempt, journaled_attempts, journaled_proofs

EXPORT_VERSION = 1  # read by yapbet.transfers.withdrawals.restore (the backend)


class RestoreNeedsOwnerDecision(JournalError):
    """A journaled attempt cannot be re-imported automatically (e.g. the restored balance cannot cover the
    re-created request, or another intent holds its nonce). Signing stays stopped."""


def _one(conn: psycopg.Connection[Any], q: str, p: tuple[Any, ...]) -> tuple[Any, ...] | None:
    return conn.execute(q, p).fetchone()


def _obligation_exists(conn: psycopg.Connection[Any], j: JournaledAttempt) -> UUID:
    oid = UUID(j.obligation["id"])
    if _one(conn, "SELECT 1 FROM chain_obligation WHERE id = %s", (oid,)) is None:
        raise RestoreNeedsOwnerDecision(
            f"obligation {j.obligation['key']} ({oid}) is missing from the restored database: run "
            "`yapbet-gateway restore-export` and `yapbet-admin restore-obligations` first"
        )
    return oid


def export_missing(conn: Connection, journal: Journal) -> dict[str, Any]:
    """Step 1: the application records of every journaled attempt whose obligation the database lacks (one record
    per obligation, in journal order). ``conn`` is any role that may read ``chain_obligation`` and
    ``chain_intent_attempt`` (the gateway role)."""
    with transaction(conn):
        have = {bytes(r[0]).hex() for r in conn.execute("SELECT yap_tx_id FROM chain_intent_attempt").fetchall()}
        obligations = {str(r[0]) for r in conn.execute("SELECT id FROM chain_obligation").fetchall()}
    records: list[dict[str, Any]] = []
    seen: set[str] = set()
    missing = [j for j in journaled_attempts(journal) if j.yap_tx_id not in have]
    for j in missing:
        oid = str(j.obligation["id"])
        if oid in obligations or oid in seen:
            continue
        seen.add(oid)
        records.append({"obligation": j.obligation, "withdrawal": j.withdrawal, "yap_tx_id": j.yap_tx_id})
    return {"version": EXPORT_VERSION, "missing_attempts": [j.yap_tx_id for j in missing], "records": records}


def _ensure_intent(conn: psycopg.Connection[Any], j: JournaledAttempt, oid: UUID) -> tuple[UUID, str]:
    row = _one(conn, "SELECT id, status, nonce FROM chain_intent WHERE obligation_id = %s", (oid,))
    if row is not None:
        if int(row[2]) != j.nonce:
            raise RestoreNeedsOwnerDecision(f"obligation {oid} has nonce {row[2]}, the journal {j.nonce}")
        return UUID(str(row[0])), str(row[1])
    ra = _one(conn, "SELECT next_nonce FROM reserve_address WHERE address = %s FOR UPDATE", (j.sender,))
    if ra is None:
        raise RestoreNeedsOwnerDecision(f"{j.sender} is not a reserve address")
    if j.nonce > int(ra[0]):
        conn.execute("UPDATE reserve_address SET next_nonce = %s WHERE address = %s", (j.nonce, j.sender))
    elif j.nonce < int(ra[0]) and _one(
        conn, "SELECT 1 FROM chain_intent WHERE sender = %s AND nonce = %s AND status <> 'CANCELLED'",
        (j.sender, j.nonce),
    ) is not None:  # fmt: skip
        raise RestoreNeedsOwnerDecision(f"nonce {j.nonce} of {j.sender} is bound to another intent")
    conn.execute(
        "INSERT INTO chain_intent (id, obligation_id, sender, nonce) VALUES (%s, %s, %s, %s)",
        (j.intent_id, oid, j.sender, j.nonce),
    )
    conn.execute(
        "UPDATE reserve_address SET next_nonce = greatest(next_nonce, %s) WHERE address = %s", (j.nonce + 1, j.sender)
    )
    return j.intent_id, "PLANNED"


def _cas(conn: psycopg.Connection[Any], iid: UUID, old: str, new: str) -> None:
    cur = conn.execute(
        "UPDATE chain_intent SET status = %s, updated_at = clock_timestamp() WHERE id = %s AND status = %s",
        (new, iid, old),
    )
    if cur.rowcount != 1:
        raise RestoreNeedsOwnerDecision(f"intent {iid}: expected {old} on the way to {new}")


def reimport_journal(owner: psycopg.Connection[Any], journal: Journal) -> int:
    """Re-import every journaled attempt the database lacks; returns how many. ``owner`` is a connection of a
    member of ``yapbet_owner`` (not autocommit-dependent: one transaction per attempt)."""
    proofs = journaled_proofs(journal)
    done = 0
    for j in sorted(journaled_attempts(journal), key=lambda x: (x.sender, x.nonce, x.attempt_no)):
        with owner.transaction():
            owner.execute("SET LOCAL search_path = yapbet")
            owner.execute("SET LOCAL yapbet.journal_reimport = 'on'")
            if _one(owner, "SELECT 1 FROM chain_intent_attempt WHERE yap_tx_id = %s", (bytes.fromhex(j.yap_tx_id),)):
                continue
            oid = _obligation_exists(owner, j)
            iid, status = _ensure_intent(owner, j, oid)
            if status not in ("PLANNED", "NOT_EXECUTED"):
                raise RestoreNeedsOwnerDecision(f"intent {iid} is {status}; attempt {j.yap_tx_id} cannot follow it")
            d = j.decoded()
            owner.execute(
                """INSERT INTO chain_intent_attempt (id, intent_id, attempt_no, yap_tx_id, cometbft_tx_hash,
                          signed_bytes, chain_id, fee, expires_at_ms, tx_sender, tx_nonce, tx_op, tx_recipient,
                          tx_amount, tx_memo, verified_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, clock_timestamp())""",
                (j.attempt_id, iid, j.attempt_no, bytes.fromhex(j.yap_tx_id), bytes.fromhex(j.data["cometbft_tx_hash"]),
                 j.tx_bytes, d.chain_id, d.fee, d.expires_at_ms, d.sender, d.nonce, str(d.op), d.recipient, d.amount,
                 d.memo),
            )  # fmt: skip
            _cas(owner, iid, status, "SIGNED")
            _cas(owner, iid, "SIGNED", "BROADCAST")
            proof = proofs.get(j.yap_tx_id)
            executed = _one(owner, "SELECT 1 FROM chain_tx WHERE yap_tx_id = %s", (bytes.fromhex(j.yap_tx_id),))
            if executed is not None:
                owner.execute(
                    """UPDATE chain_intent SET status = 'FINAL', final_yap_tx_id = %s, updated_at = clock_timestamp()
                       WHERE id = %s AND status = 'BROADCAST'""",
                    (bytes.fromhex(j.yap_tx_id), iid),
                )
            elif proof is not None:
                owner.execute(
                    """UPDATE chain_intent_attempt SET proof_height = %s, proof_block_time_ms = %s, proof_nonce = %s,
                              proven_at = clock_timestamp() WHERE id = %s""",
                    (proof["height"], proof["block_time_ms"], proof["nonce"], j.attempt_id),
                )
                _cas(owner, iid, "BROADCAST", "NOT_EXECUTED")
            else:
                _cas(owner, iid, "BROADCAST", "UNKNOWN")  # potentially executable
        done += 1
    return done
