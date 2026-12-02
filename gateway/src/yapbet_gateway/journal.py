"""Append-only gateway journal (state machines §11.3 G4): JSON lines, hash-chained, fsync'd.

An attempt's exact signed bytes and both identifiers are appended and fsync'd BEFORE the first broadcast. Later
lines record observed states and sender halts; nothing is ever rewritten. On read, every attempt's identifiers are
recomputed from its bytes and the hash chain is verified. A torn final line (a crash during the append) belongs to
an entry whose append never returned, so it was never broadcast; it is reported and may be cut off explicitly.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .errors import JournalError
from .hashing import TxIdentifiers

GENESIS_PREV = "0" * 64
KINDS = ("attempt", "state", "halt", "unhalt")  # unhalt: an audited operator clearance of a sender halt


def _canon(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


@dataclass(frozen=True, slots=True)
class JournalEntry:
    seq: int
    kind: str
    data: dict[str, Any]
    line_sha256: str


class Journal:
    def __init__(self, path: Path, *, cut_torn_tail: bool = False) -> None:
        self.path = path
        self._entries: list[JournalEntry] = []
        self.torn_tail: bytes | None = None
        self._load(cut_torn_tail)

    # ------------------------------------------------------------------ read

    def _load(self, cut_torn_tail: bool) -> None:
        if not self.path.exists():
            return
        raw = self.path.read_bytes()
        lines = raw.split(b"\n")
        tail = lines.pop()  # b"" when the file ends with a newline
        if tail:
            if not cut_torn_tail:
                raise JournalError(f"{self.path}: torn final line ({len(tail)} bytes); open with cut_torn_tail=True")
            self.torn_tail = tail
            with self.path.open("r+b") as f:
                f.truncate(len(raw) - len(tail))
                f.flush()
                os.fsync(f.fileno())
        prev = GENESIS_PREV
        for i, line in enumerate(lines):
            try:
                rec = json.loads(line)
            except ValueError as e:
                raise JournalError(f"{self.path}:{i + 1}: not JSON") from e
            if rec.get("seq") != i or rec.get("prev") != prev or rec.get("kind") not in KINDS:
                raise JournalError(f"{self.path}:{i + 1}: broken sequence or hash chain")
            if rec["kind"] == "attempt":
                self._check_attempt(rec["data"], i + 1)
            digest = hashlib.sha256(line).hexdigest()
            self._entries.append(JournalEntry(i, rec["kind"], rec["data"], digest))
            prev = digest

    def _check_attempt(self, d: dict[str, Any], lineno: int) -> None:
        ids = TxIdentifiers.of(bytes.fromhex(d["tx_hex"]))
        if ids.yap_tx_id != d["yap_tx_id"] or ids.cometbft_tx_hash != d["cometbft_tx_hash"]:
            raise JournalError(f"{self.path}:{lineno}: identifiers do not match the stored bytes")

    def entries(self) -> list[JournalEntry]:
        return list(self._entries)

    def attempts(self) -> list[dict[str, Any]]:
        return [e.data for e in self._entries if e.kind == "attempt"]

    def attempt_bytes(self, yap_tx_id: str) -> bytes | None:
        for d in self.attempts():
            if d["yap_tx_id"] == yap_tx_id:
                return bytes.fromhex(d["tx_hex"])
        return None

    # ------------------------------------------------------------------ append

    def append(self, kind: str, data: dict[str, Any]) -> JournalEntry:
        if kind not in KINDS:
            raise JournalError(f"unknown journal kind {kind}")
        if kind == "attempt":
            self._check_attempt(data, len(self._entries) + 1)
        prev = self._entries[-1].line_sha256 if self._entries else GENESIS_PREV
        seq = len(self._entries)
        line = _canon({"seq": seq, "prev": prev, "kind": kind, "data": data})
        new = not self.path.exists()
        fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.write(fd, line + b"\n")
            os.fsync(fd)
        finally:
            os.close(fd)
        if new:  # the directory entry must be durable too
            dfd = os.open(self.path.parent, os.O_RDONLY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
        entry = JournalEntry(seq, kind, data, hashlib.sha256(line).hexdigest())
        self._entries.append(entry)
        return entry
