#!/usr/bin/env python3
"""Stand-alone verifier of preserved operator audit-log heads (M1.9 A3; docs/spec/audit-integrity.md).

Needs only the head file(s) and the operator's published log-signing public key (hex); no database, no application
code. Run with the backend interpreter (it imports ``yapbet_canonical`` only):

    python tools/verify_audit_head.py --public-key HEX FILE_OR_DIR [...]

Checks per file: record is exactly ``yapbet.audit-head/1``, the key id is the one derived from the public key, the
Ed25519 signature verifies, and ``seq`` never goes backwards when sorted by ``signed_at`` (a later head with a lower
seq or a different hash at an equal seq is a roll-back or fork). Exit 0 = all good, 1 = any failure.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from yapbet_canonical import key_id, record_hash, verify_record_signature

FIELDS = {"schema", "operator_id", "seq", "entry_hash", "signed_at"}


def check(doc: dict, public: bytes) -> str | None:  # type: ignore[type-arg]
    try:
        rec = doc["record"]
        if rec["schema"] != "yapbet.audit-head/1" or set(rec) != FIELDS:
            return "not a yapbet.audit-head/1 record"
        if key_id(public) != doc["key_id"]:
            return "key id does not match the public key"
        if not verify_record_signature(public, doc["key_id"], doc["signature"], record_hash(rec)):
            return "signature does not verify"
    except (KeyError, TypeError, ValueError) as exc:
        return f"malformed ({type(exc).__name__})"
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--public-key", required=True)
    ap.add_argument("paths", nargs="+")
    args = ap.parse_args()
    public = bytes.fromhex(args.public_key)
    files: list[Path] = []
    for p in map(Path, args.paths):
        files += sorted(p.glob("audit-head-*.json")) if p.is_dir() else [p]
    ok = bool(files)
    good: list[dict] = []  # type: ignore[type-arg]
    for f in files:
        doc = json.loads(f.read_text(encoding="utf-8"))
        reason = check(doc, public)
        print(f"{'ok  ' if reason is None else 'FAIL'} {f.name}" + ("" if reason is None else f": {reason}"))
        if reason is None:
            good.append(doc["record"])
        else:
            ok = False
    good.sort(key=lambda r: r["signed_at"])
    for a, b in zip(good, good[1:], strict=False):
        if int(b["seq"]) < int(a["seq"]) or (b["seq"] == a["seq"] and b["entry_hash"] != a["entry_hash"]):
            print(f"FAIL roll-back or fork between heads signed {a['signed_at']} and {b['signed_at']}")
            ok = False
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
