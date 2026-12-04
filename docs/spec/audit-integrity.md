# Operator audit-log integrity in the Standalone alpha (M1.9 A3, SEC-AL4)

## What exists

The operator audit chain (`audit_event`, record `yapbet.audit-entry/1`) is hash-chained and append-only inside the
database. Since M1.9 the worker also produces a **signed head** of it: `yapbet.audit-head/1`
`{operator_id, seq, entry_hash, signed_at}` in the usual envelope `{record, key_id, signature}`, signed with the
application log-signing key (the same key as community heads and receipts; never a YapChain key). No new record type
and no canonical-format change: the schema `schemas/audit-head.schema.json` and canonical formats §5.10 already
define it.

| Piece | Where |
|---|---|
| Production and file targets | `backend/src/yapbet/evidence/audit_heads.py` |
| Worker step | `audit_head` in `yapbet.worker.main`: at start and every quarter interval (max hourly); at most one head per `YAPBET_AUDIT_HEAD_INTERVAL_SECONDS` (default 86400); written to `YAPBET_AUDIT_HEAD_DIR` (required in production) and optionally `YAPBET_AUDIT_HEAD_EXPORT_DIR` (a mounted off-host volume); atomic, never overwritten, `audit-head-<seq>-<signed_at>.json` |
| Alerts | ERROR log events `audit_head.missing` (newest head in the primary target is older than two intervals), `audit_head.write_failed`, `audit_head.no_key`; the monitoring rule `AuditHeadMissing` belongs to the observability work |
| Export | `yapbet-admin audit-head-export --out DIR [--no-community-heads]` signs the current head now into any path (pluggable "write to path" target: an object-locked bucket mount, a USB path, a synchronised folder); also writes the latest signed head of every community log under `DIR/community-heads/` (these are signed per entry already, `yapbet.head/1`) |
| Verification | `yapbet-admin audit-head-verify --path FILE_OR_DIR [--public-key HEX] [--chain]` and the stand-alone `tools/verify_audit_head.py --public-key HEX PATH...` (needs only `yapbet_canonical`; also detects a roll-back between preserved heads) |

`--chain` compares a preserved head with the live chain: the head's `seq` must still hold the same `entry_hash`
(rewrite), the chain must not be shorter than the head (truncation or roll-back), and a head inside a pruned prefix is
accepted only at the checkpoint (SEC-AL5).

## Trust statement (Standalone)

The operator still runs the host, the database and the signing key and is **still trusted**. A signed head proves
that, at `signed_at`, the operator attested to this chain state; a head preserved somewhere the operator can no longer
change turns a later rewrite, truncation or roll-back of the audit chain into something a third party can detect. It
does not prove that the events are complete or true, and it does not stop an operator who signs a fresh history and
withholds the old heads. Independence therefore comes from **where the copies are kept**, which is an owner decision
(D3 off-site storage: object-locked bucket, a second party, or the member-facing publication of heads); until it is
made, heads exist only on the operator's own volumes. The public key needed to verify is the registered `signing_key`
(published through `getVerificationKeys`).
