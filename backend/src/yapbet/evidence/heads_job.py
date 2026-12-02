"""The daily ``signed_heads`` job (J4; canonical formats §6.6, CF-8; state machines §10 job table; database design
§9): verify that every community-log entry has a valid signed head and fill any gap.

``evidence.log.append`` signs one head per appended entry in the same transaction, so in a healthy database the job
finds nothing to do. It exists for the cases the append cannot cover (canonical formats §3.4: communities without
activity get their head from this job; a head lost by a restore or a manual intervention). For each community it
checks, entry by entry:

* **missing** — an entry without any ``signed_head`` row → re-signed with the current application log-signing key
  (``yapbet.head/1`` with ``signed_at`` = now) through the ``sign_missing`` function (``evidence.log`` owns every
  write of ``signed_head``; M1.5 contracts §2.2 — change request **CR-B1** added ``log.sign_missing_head``, which the
  worker passes; without a filler the job only reports the gaps) and reported as an alert;
* **invalid** — a head whose signature does not verify against the registered ``signing_key`` of its ``key_id``, or
  whose ``entry_hash`` differs from the entry's (impossible while the foreign key holds; checked anyway) → alert, never
  "repaired" (re-signing would hide tampering; equivocation is ``E_EQUIVOCATION``, canonical formats §6.6).

Alerts are ERROR log events (``signed_heads.gap``, ``signed_heads.invalid``) with ids and counts only. The job only
reads the log and never changes an entry. One transaction per community, on the application role; the worker runs it
daily under its singleton advisory lock (integration wiring, M1.5 contracts §12).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from psycopg_pool import ConnectionPool
from yapbet_canonical import record_hash, verify_record_signature

from yapbet.db.tx import Tx, transaction
from yapbet.evidence.log import format_timestamp
from yapbet.evidence.log_signing import LogSigner
from yapbet.logging import log_event

logger = logging.getLogger(__name__)

SignMissing = Callable[[Tx, LogSigner, UUID, int], Any]
"""``(tx, signer, community_id, index)``: signs the head of the entry at ``index`` (CR-B1 ``log.sign_missing_head``)."""


@dataclass
class HeadsReport:
    communities: int = 0
    entries: int = 0
    signed: list[tuple[UUID, int]] = field(default_factory=list)
    missing: list[tuple[UUID, int]] = field(default_factory=list)  # gaps found (filled or not)
    invalid: list[tuple[UUID, int]] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.missing and not self.invalid


def _keys(db: Any) -> dict[str, bytes]:
    return {str(r[0]): bytes(r[1]) for r in db.execute("SELECT key_id, public_key FROM signing_key").fetchall()}


def check_community(tx: Tx, community_id: UUID, keys: dict[str, bytes]) -> tuple[int, list[int], list[int]]:
    """``(entries, indexes without a head, indexes with an invalid head)`` of one community's log."""
    rows = tx.execute(
        """SELECT e.idx, e.entry_hash, h.key_id, h.signature, h.signed_at, h.entry_hash
             FROM log_entry e LEFT JOIN signed_head h ON h.community_id = e.community_id AND h.idx = e.idx
            WHERE e.community_id = %s ORDER BY e.idx, h.key_id""",
        (community_id,),
    ).fetchall()
    entries: set[int] = set()
    missing: list[int] = []
    invalid: list[int] = []
    for idx, entry_hash, key_id, signature, signed_at, head_hash in rows:
        index = int(idx)
        entries.add(index)
        if key_id is None:
            missing.append(index)
            continue
        record = {
            "schema": "yapbet.head/1",
            "community_id": str(community_id),
            "index": str(index),
            "entry_hash": bytes(head_hash).hex(),
            "signed_at": format_timestamp(signed_at),
        }
        public = keys.get(str(key_id))
        good = (
            public is not None
            and bytes(head_hash) == bytes(entry_hash)
            and verify_record_signature(public, str(key_id), bytes(signature).hex(), record_hash(record))
        )
        if not good and index not in invalid:
            invalid.append(index)
    return len(entries), missing, invalid


def run(pool: ConnectionPool, signer: LogSigner | None, *, sign_missing: SignMissing | None = None,
        strict_lock_order: bool = True) -> HeadsReport:  # fmt: skip
    """One pass over every community log (see the module docstring)."""
    report = HeadsReport()
    with transaction(pool, strict_lock_order=strict_lock_order) as tx:
        communities = [UUID(str(r[0])) for r in tx.execute("SELECT community_id FROM log_head ORDER BY 1").fetchall()]
        keys = _keys(tx)
    for cid in communities:
        with transaction(pool, strict_lock_order=strict_lock_order) as tx:
            count, missing, invalid = check_community(tx, cid, keys)
            report.communities += 1
            report.entries += count
            report.missing.extend((cid, i) for i in missing)
            report.invalid.extend((cid, i) for i in invalid)
            if missing:  # ``check`` = community id and first index (only allow-listed log fields are kept)
                log_event(logger, logging.ERROR, "signed_heads.gap", count=len(missing), check=f"{cid}:{missing[0]}")
            if invalid:
                log_event(logger, logging.ERROR, "signed_heads.invalid", count=len(invalid),
                          check=f"{cid}:{invalid[0]}")  # fmt: skip
            if missing and sign_missing is not None and signer is not None:
                for index in missing:
                    sign_missing(tx, signer, cid, index)
                    report.signed.append((cid, index))
    log_event(logger, logging.INFO, "signed_heads.run", count=report.entries,
              check=f"communities={report.communities} gaps={len(report.missing)} invalid={len(report.invalid)} "
                    f"signed={len(report.signed)}")  # fmt: skip
    return report
