"""Names-hidden leaves, receipts and padded commitments (state machines §8.4; canonical formats §5.2–§5.7, §7.1;
privacy PRV-H1…H7, PRV-T; D46, D63; revision 0009 b) — **shared M1.6 primitive, frozen** (M1.6 integration contracts
§5.3). The writer of ``private_leaf`` and ``market_commitment_secret``. Built only on ``yapbet_canonical`` (records,
record hashes, padded trees, inclusion paths): no new cryptography and no canonical-format change.

* :func:`names_hidden_leaf` — a ``yapbet.prediction-leaf/1`` with ``visibility = NAMES_HIDDEN``, ``seq = null``
  (PRV-H5), ``participant`` = the member's ``pmid`` and a fresh 32-byte salt;
* :func:`record_leaf` — the ``private_leaf`` row (hash only; the full leaf lives in the member's receipt). **No log
  entry, no head, and the log head is not locked** (PRV-T);
* :func:`existing_head` / :func:`issue_receipt` — the member's signed receipt whose ``head`` is the latest head that
  already exists (``log_entry`` null), never a new one;
* :func:`commitment_secret` — the pad salt and totals salt of a market's ``PREDICTION_SET`` or ``PAYOUT_LINES``
  tree, created once (race-safe) and read back; **never returned by an API, logged, audited or exported**;
* :func:`padded_tree`, :func:`set_totals`, :func:`settlement_totals`, :func:`inclusion_proof` — the padded C3/C5
  (``P = max(8, 2^k)``, items sorted by hash, dummies from the pad salt), the salted totals records and a member's
  ``yapbet.inclusion-proof/1`` (verifiable with ``yapbet_canonical.verify.verify_inclusion``).
"""

from __future__ import annotations

import secrets
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID, uuid7

from yapbet_canonical import PaddedTree, Record, build_padded_tree, build_record, record_hash

from yapbet.db.tx import Tx
from yapbet.errors import InternalError
from yapbet.evidence import receipts
from yapbet.evidence.log import Executor, format_timestamp
from yapbet.evidence.log_signing import LogSigner

TREES = ("PREDICTION_SET", "PAYOUT_LINES")
LEAF_KINDS = ("PREDICTION", "FORECAST_REVISION")


@dataclass(frozen=True, slots=True)
class CommitmentSecret:
    """The secrets of one padded tree. Never serialised into a response, log line, audit detail or export."""

    pad_salt: bytes
    totals_salt: bytes

    def __repr__(self) -> str:  # keeps the salts out of tracebacks and log formatting
        return "CommitmentSecret(<redacted>)"


def names_hidden_leaf(
    *,
    community_id: UUID,
    market_id: UUID,
    kind: str,
    pmid: str,
    side: str | None,
    stake: int | None,
    probability: int | None,
    accepted_at: datetime,
    rules_hash: str,
) -> Record:
    """A names-hidden prediction or forecast-revision leaf (canonical formats §5.2) with a fresh salt."""
    if kind not in LEAF_KINDS:
        raise InternalError(f"unknown leaf kind {kind}")
    return build_record(
        "yapbet.prediction-leaf/1",
        community_id=str(community_id),
        market_id=str(market_id),
        seq=None,
        kind=kind,
        visibility="NAMES_HIDDEN",
        participant=pmid,
        side=side,
        stake=None if stake is None else str(stake),
        probability=None if probability is None else str(probability),
        accepted_at=format_timestamp(accepted_at),
        rules_hash=rules_hash,
        salt=secrets.token_bytes(32).hex(),
    )


def record_leaf(
    tx: Tx, *, market_id: UUID, community_id: UUID, seq: int, kind: str, source_id: UUID, leaf: Record, t: datetime
) -> bytes:
    """Store the leaf's hash under the operator-internal ``seq`` (never part of the leaf); returns the hash."""
    if leaf.get("visibility") != "NAMES_HIDDEN" or leaf.get("seq") is not None:
        raise InternalError("record_leaf takes names-hidden leaves only")
    leaf_hash = record_hash(leaf)
    tx.execute(
        """INSERT INTO private_leaf (market_id, seq, leaf_kind, source_id, community_id, leaf_hash, t)
           VALUES (%s, %s, %s, %s, %s, %s, %s)""",
        (market_id, seq, kind, source_id, community_id, leaf_hash, t),
    )
    return leaf_hash


def market_leaf_hashes(db: Executor, market_id: UUID) -> list[bytes]:
    """Every ``private_leaf`` hash of the market (predictions and revisions), the real items of its C3."""
    rows = db.execute("SELECT leaf_hash FROM private_leaf WHERE market_id = %s ORDER BY leaf_hash", (market_id,))
    return [bytes(r[0]) for r in rows.fetchall()]


def existing_head(db: Executor, community_id: UUID) -> dict[str, str]:
    """``{index, entry_hash}`` of the community's latest **existing** entry (read without locking the log head)."""
    row = db.execute(
        """SELECT e.idx, e.entry_hash FROM log_head h
             JOIN log_entry e ON e.community_id = h.community_id AND e.idx = h.next_idx - 1
            WHERE h.community_id = %s""",
        (community_id,),
    ).fetchone()
    if row is None:
        raise InternalError(f"community {community_id} has no log entry to reference")
    return {"index": str(row[0]), "entry_hash": bytes(row[1]).hex()}


def issue_receipt(
    tx: Tx,
    signer: LogSigner,
    *,
    community_id: UUID,
    user_id: UUID,
    recipient_cmid: str,
    market_id: UUID,
    source_id: UUID,
    leaf: Record,
    t: datetime,
) -> dict[str, Any]:
    """The member's signed names-hidden receipt (canonical formats §5.3): ``log_entry`` null, ``head`` = the latest
    existing head, ``issued_at`` = the leaf's ``accepted_at``. Returns the summary ``{receipt_id, kind, issued_at}``
    of the API (``ReceiptSummary``)."""
    receipt_id = uuid7()
    stamp = format_timestamp(t)
    if leaf.get("accepted_at") != stamp:
        raise InternalError("a receipt is issued at its leaf's accepted_at")
    receipts.issue(
        tx,
        signer,
        community_id=community_id,
        user_id=user_id,
        source_id=source_id,
        created_at=t,
        record={
            "community_id": str(community_id),
            "receipt_id": str(receipt_id),
            "kind": leaf["kind"],
            "item_type": "MARKET",
            "item_id": str(market_id),
            "recipient": recipient_cmid,
            "issued_at": stamp,
            "leaf": leaf,
            "leaf_hash": record_hash(leaf).hex(),
            "log_entry": None,
            "head": existing_head(tx, community_id),
            "party_probability": None,
        },
    )
    return {"receipt_id": str(receipt_id), "kind": leaf["kind"], "issued_at": stamp}


def commitment_secret(tx: Tx, *, market_id: UUID, community_id: UUID, tree: str, t: datetime) -> CommitmentSecret:
    """The tree's secrets, created on first use with fresh 32-byte salts (idempotent; racing callers converge)."""
    if tree not in TREES:
        raise InternalError(f"unknown tree {tree}")
    tx.execute(
        """INSERT INTO market_commitment_secret (market_id, community_id, tree, pad_salt, totals_salt, created_at)
           VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (market_id, tree) DO NOTHING""",
        (market_id, community_id, tree, secrets.token_bytes(32), secrets.token_bytes(32), t),
    )
    found = read_secret(tx, market_id, tree)
    if found is None:
        raise InternalError(f"market {market_id}: commitment secret {tree} missing after insert")
    return found


def read_secret(db: Executor, market_id: UUID, tree: str) -> CommitmentSecret | None:
    row = db.execute(
        "SELECT pad_salt, totals_salt FROM market_commitment_secret WHERE market_id = %s AND tree = %s",
        (market_id, tree),
    ).fetchone()
    return None if row is None else CommitmentSecret(bytes(row[0]), bytes(row[1]))


def padded_tree(item_hashes: Sequence[bytes], secret: CommitmentSecret) -> PaddedTree:
    """The padded, hash-sorted tree over the real item hashes (canonical formats §7.1)."""
    return build_padded_tree(list(item_hashes), secret.pad_salt)


def set_totals(
    *, community_id: UUID, market_id: UUID, leaf_count: int, total_yes: int, total_no: int, secret: CommitmentSecret
) -> Record:
    """``yapbet.set-totals/1`` (C3 ``totals_commitment`` = its record hash), salted with the tree's totals salt."""
    return build_record(
        "yapbet.set-totals/1",
        community_id=str(community_id),
        market_id=str(market_id),
        leaf_count=str(leaf_count),
        total_yes=str(total_yes),
        total_no=str(total_no),
        salt=secret.totals_salt.hex(),
    )


def settlement_totals(
    *, community_id: UUID, market_id: UUID, summary: dict[str, Any], line_count: int, secret: CommitmentSecret
) -> Record:
    """``yapbet.settlement-totals/1`` (C5 ``totals_commitment``) from a ``compute_settlement`` summary."""
    return build_record(
        "yapbet.settlement-totals/1",
        community_id=str(community_id),
        market_id=str(market_id),
        total=str(summary["total"]),
        eligible_total=str(summary["eligible_total"]),
        late_refund_total=str(summary["late_refund_total"]),
        winning_pool=None if summary.get("winning_pool") is None else str(summary["winning_pool"]),
        losing_pool=None if summary.get("losing_pool") is None else str(summary["losing_pool"]),
        residual=str(summary["residual"]),
        line_count=str(line_count),
        salt=secret.totals_salt.hex(),
    )


def inclusion_proof(*, tree: str, community_id: UUID, market_id: UUID, padded: PaddedTree, item: Record) -> Record:
    """The member's ``yapbet.inclusion-proof/1`` for an own item (leaf or payout line) of a padded tree."""
    index, path = padded.proof(record_hash(item))
    return build_record(
        "yapbet.inclusion-proof/1",
        tree=tree,
        community_id=str(community_id),
        market_id=str(market_id),
        leaf_index=str(index),
        tree_size=str(padded.tree_size),
        path=[p.hex() for p in path],
        item=item,
    )
