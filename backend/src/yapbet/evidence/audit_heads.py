"""Essential signed audit-log head (M1.9 A3; SEC-AL4, AUD-02; canonical formats §5.10, no format change).

The operator audit chain (``audit_event``, ``yapbet.audit-entry/1``) is tamper-evident only against someone who
cannot rewrite the whole table. A **signed head** — ``yapbet.audit-head/1`` ``{operator_id, seq, entry_hash,
signed_at}`` in the usual envelope ``{record, key_id, signature}``, signed with the application log-signing key —
copied **off the host** lets a third party detect a truncation, a rewrite or a roll-back of the chain later: a head
that was preserved elsewhere either still appears in the chain (same ``seq``, same ``entry_hash``) or the chain was
changed after it was signed.

Standalone trust statement (see ``docs/spec/audit-integrity.md``): the operator still runs the host, the database and
the signing key. A hostile operator can sign a new history and withhold the old heads. What the preserved heads add is
that this has to happen *against copies the operator no longer controls*; independence comes from where the copies
are kept (the storage target is an owner decision, D3), not from this code.

The module has three parts:

* :func:`produce` — the head of the current chain (read-only; the latest ``audit_event`` row);
* :class:`PathTarget` — the pluggable "write to path" target: one file per head, written atomically
  (temporary file, ``fsync``, rename), never overwritten, named ``audit-head-<seq>-<signed_at>.json``; a directory
  on the host, a mounted off-host volume or an object-locked bucket mount all look the same to the job;
* :func:`run` — the worker step: at most one head per interval across restarts (the newest head in the primary target
  decides), written to every configured target; alerts (ERROR ``audit_head.missing`` when the primary target's
  newest head is older than two intervals at the start of a step, ``audit_head.write_failed`` per failing target).

Verification (:func:`verify_envelope`, :func:`check_against_chain`) needs only the public key and, for the chain
comparison, read access to ``audit_event``; the stand-alone script ``tools/verify_audit_head.py`` needs neither the
application nor the database.
"""

from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from psycopg import Connection
from yapbet_canonical import key_id as derive_key_id
from yapbet_canonical import record_hash, verify_record_signature

from yapbet.evidence.log import format_timestamp
from yapbet.evidence.log_signing import Executor, LogSigner
from yapbet.logging import log_event

logger = logging.getLogger(__name__)

SCHEMA = "yapbet.audit-head/1"
_NAME = re.compile(r"^audit-head-(\d{12})-(\d{8}T\d{12}Z)\.json$")


# --- producing ------------------------------------------------------------------------------------------------------


def produce(db: Executor, signer: LogSigner, operator_id: str) -> dict[str, Any] | None:
    """The signed head of the chain's latest entry; ``None`` for an empty chain (nothing to attest)."""
    last = db.execute("SELECT seq, entry_hash FROM audit_event ORDER BY seq DESC LIMIT 1").fetchone()
    if last is None:
        return None
    now = db.execute("SELECT yb_now()").fetchone()
    assert now is not None
    record = {
        "schema": SCHEMA,
        "operator_id": operator_id,
        "seq": str(int(last[0])),
        "entry_hash": bytes(last[1]).hex(),
        "signed_at": format_timestamp(now[0]),
    }
    return signer.envelope(record)


def file_name(envelope: dict[str, Any]) -> str:
    record = envelope["record"]
    stamp = re.sub(r"[-:.]", "", str(record["signed_at"]))  # 20261204T061226123456Z
    return f"audit-head-{int(record['seq']):012d}-{stamp}.json"


def community_heads(db: Executor) -> list[dict[str, Any]]:
    """The latest signed head of every non-empty community log (export companions of the audit head)."""
    from uuid import UUID  # noqa: PLC0415

    from yapbet.evidence import log as community_log  # noqa: PLC0415 - keep the import graph of this module small

    rows = db.execute("SELECT community_id FROM log_head WHERE next_idx > 0 ORDER BY community_id").fetchall()
    out = []
    for (cid,) in rows:
        head = community_log.latest_head(db, UUID(str(cid)))
        if head is not None:
            out.append(head)
    return out


# --- the pluggable target -------------------------------------------------------------------------------------------


@dataclass
class PathTarget:
    """A directory receiving one JSON file per head. Writing is atomic and idempotent; an existing file is never
    replaced (a different content under an existing name is an error, not an overwrite)."""

    directory: Path

    def write(self, name: str, document: dict[str, Any]) -> bool:
        """``True`` if the file was created, ``False`` if an identical one already existed."""
        data = (json.dumps(document, sort_keys=True, indent=2, ensure_ascii=False) + "\n").encode()
        self.directory.mkdir(parents=True, exist_ok=True)
        final = self.directory / name
        if final.exists():
            if final.read_bytes() == data:
                return False
            raise FileExistsError(f"{name} exists with different content")
        tmp = self.directory / f".{name}.tmp-{os.getpid()}"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
            os.link(tmp, final)  # fails if it appeared meanwhile: never overwrites
        finally:
            tmp.unlink(missing_ok=True)
        dir_fd = os.open(self.directory, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
        return True

    def heads(self) -> list[tuple[int, str, Path]]:
        """``(seq, signed_at stamp, path)`` of every head file, oldest first."""
        if not self.directory.is_dir():
            return []
        found = []
        for path in self.directory.iterdir():
            m = _NAME.fullmatch(path.name)
            if m:
                found.append((int(m[1]), m[2], path))
        return sorted(found, key=lambda t: (t[1], t[0]))

    def newest_signed_at(self) -> datetime | None:
        heads = self.heads()
        if not heads:
            return None
        return datetime.strptime(heads[-1][1], "%Y%m%dT%H%M%S%fZ").replace(tzinfo=UTC)


# --- the worker step ------------------------------------------------------------------------------------------------


@dataclass
class RunReport:
    produced: bool = False
    skipped_fresh: bool = False
    missing_alert: bool = False
    seq: int | None = None
    written: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)


def run(
    db: Executor,
    signer: LogSigner | None,
    operator_id: str,
    targets: list[PathTarget],
    *,
    interval: timedelta,
    now: datetime | None = None,
) -> RunReport:
    """One pass: alert if the primary target (``targets[0]``) has no head newer than two intervals, then, unless it
    has one newer than one interval, sign the current head and write it to every target."""
    report = RunReport()
    if not targets:
        return report
    now = now or datetime.now(UTC)
    newest = targets[0].newest_signed_at()
    if newest is not None and now - newest > 2 * interval:  # a first start has nothing to be late with
        report.missing_alert = True
        log_event(logger, logging.ERROR, "audit_head.missing", check="no signed audit head within two intervals")
    if newest is not None and now - newest < interval * 0.9:
        report.skipped_fresh = True
        return report
    if signer is None:
        log_event(logger, logging.ERROR, "audit_head.no_key", check="the log-signing key is not configured")
        return report
    envelope = produce(db, signer, operator_id)
    if envelope is None:
        return report
    report.produced, report.seq = True, int(envelope["record"]["seq"])
    for target in targets:
        try:
            target.write(file_name(envelope), envelope)
            report.written.append(str(target.directory))
        except OSError as exc:
            report.failed.append(str(target.directory))
            log_event(logger, logging.ERROR, "audit_head.write_failed", check=type(exc).__name__)
    log_event(logger, logging.INFO, "audit_head.run", count=report.seq, check=f"written={len(report.written)}")
    return report


# --- verifying ------------------------------------------------------------------------------------------------------


def verify_envelope(envelope: dict[str, Any], public_key: bytes) -> str | None:
    """``None`` when the head is well formed and its signature verifies under ``public_key`` (whose derived key id
    must equal the envelope's); otherwise the reason."""
    try:
        record, key_id, signature = envelope["record"], envelope["key_id"], envelope["signature"]
        if record["schema"] != SCHEMA or set(record) != {"schema", "operator_id", "seq", "entry_hash", "signed_at"}:
            return "not a yapbet.audit-head/1 record"
        if derive_key_id(public_key) != key_id:
            return "the public key is not the key that signed the head"
        if not verify_record_signature(public_key, key_id, signature, record_hash(record)):
            return "the signature does not verify"
    except (KeyError, TypeError, ValueError) as exc:
        return f"malformed head ({type(exc).__name__})"
    return None


def check_against_chain(conn: Connection[Any], envelope: dict[str, Any]) -> str | None:
    """Compare a preserved head with the live chain: ``None`` if the chain still contains the head's entry (the
    chain was not rewritten, truncated or rolled back since the head was signed); otherwise the reason. A head
    inside a pruned prefix (SEC-AL5) is accepted only at the checkpoint's own ``seq``."""
    record = envelope["record"]
    seq, want = int(record["seq"]), record["entry_hash"]
    row = conn.execute("SELECT entry_hash FROM audit_event WHERE seq = %s", (seq,)).fetchone()
    if row is not None:
        return None if bytes(row[0]).hex() == want else "the chain has a different entry at the head's seq"
    last = conn.execute("SELECT max(seq) FROM audit_event").fetchone()
    top = 0 if last is None or last[0] is None else int(last[0])
    if seq > top:
        return "the chain is shorter than the head (truncated or rolled back)"
    cp = conn.execute("SELECT entry_hash FROM audit_checkpoint WHERE pruned_until_seq = %s", (seq,)).fetchone()
    if cp is not None:
        return None if bytes(cp[0]).hex() == want else "the checkpoint has a different entry at the head's seq"
    return "the head's entry was pruned (retention); it cannot be compared"
