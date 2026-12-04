"""``yapbet-admin``: deployment bootstrap and operator steps (database design §10; M1.2 integration contracts §15).

Deployment bootstrap (once per deployment, idempotent):

yapbet-admin init-mode --mode STANDALONE --issuance-cap YIP | --mode YAPCHAIN_BACKED
                                         stamp a zero ledger with its deployment mode, once (owner role; writes the
                                         singleton accounts of the mode; refused on a database with data or a recorded
                                         mode; the mode is then never changed). Run before every other step
yapbet-admin issue-internal-currency --operator UUID --amount YIP --confirm-amount YIP --reason TEXT
                                         [--issuance-id UUID]
                                         STANDALONE only: internal currency into the grant budget within the cap
                                         (``ledger.issuance``; audit ``LEDGER_ISSUANCE``; app role)
yapbet-admin bootstrap-ledger            the singleton ledger accounts (``accounts.bootstrap_singletons``; app role)
yapbet-admin register-network ...        the ``chain_network`` singleton (owner role, ``YAPBET_MIGRATE_DATABASE_URL``)
yapbet-admin register-reserve ...        one reserve address of R (owner role)
yapbet-admin generate-log-key --out FILE a new application log-signing key file (0600; refuses to overwrite); prints
                                         only its key id. Not a YapChain key (M1.3 contracts §5)
yapbet-admin register-log-key [--key-file FILE]
                                         the ``signing_key`` row of the log-signing key (owner role; default file:
                                         ``YAPBET_LOG_SIGNING_KEY_FILE``)

Operator steps:

yapbet-admin invariant-check             one ``invariant_check`` run now (``run_trigger = MANUAL``; app role)
yapbet-admin lift-freeze --flag F --operator UUID --reason TEXT
                                         operator lift after a passing run (``freeze.lift`` + audit event; app role)
yapbet-admin raise-freeze --flag F --operator UUID --reason TEXT
                                         an operator freeze (cause ``MANUAL``; ``freeze.raise_freeze`` + audit event
                                         ``FREEZE_RAISED``; app role); lifted with ``lift-freeze``
yapbet-admin publish-grant-policy --operator UUID [--grant-amount YIP] [--daily-cap N] [--per-inviter-cap N] [--paused]
                                         the next welcome-grant policy version (GR-1: pausing or a cap change is a new
                                         version; ``ledger.grants.publish_grant_policy`` + audit
                                         ``GRANT_POLICY_PUBLISHED``; app role)
yapbet-admin create-staff --email ADDR --display-name NAME --role OPERATOR|MODERATOR [--granted-by UUID]
                                         a dedicated staff account (SEC-ST1/ST2; app role; audit ``STAFF_GRANTED``);
                                         ``--granted-by`` = an active OPERATOR, omitted only for the first operator
yapbet-admin restore-obligations --input FILE
                                         restore step 2 of 3 (accounting §9.6): re-create the application rows of a
                                         ``yapbet-gateway restore-export`` file (app role)

M1.5 account and wallet procedures (app role; M1.5 integration contracts §12):

yapbet-admin staff-passkey-enrolment --operator UUID --staff-user UUID [--recovery-ticket REF]
                                         a one-time staff passkey enrolment code (DEC-4; printed once, never logged
                                         or audited; audit ``STAFF_PASSKEY_ENROLMENT_ISSUED``)
yapbet-admin staff-passkey-enrolment-revoke --operator UUID --staff-user UUID
                                         kill an outstanding enrolment code (audit ``STAFF_PASSKEY_ENROLMENT_REVOKED``)
yapbet-admin reassign-email --operator UUID --user UUID --new-email ADDR --ticket REF
                                         SEC-R3 step 1: operator-assisted email reassignment (code to the new address;
                                         audit ``STAFF_EMAIL_REASSIGNED``); the member confirms in the app
yapbet-admin reassign-email-cancel --operator UUID --user UUID
                                         SEC-R3 step 3 by the operator (members cancel with ``cancelEmailChange``)
yapbet-admin seal-deposit-codes          SEC-DC2 migration: seal every plaintext deposit code (batches until none is
                                         left; idempotent; needs ``YAPBET_DEPOSIT_CODE_KEY_FILE``); prints counts only

M1.6 one-off procedure (app role; owner decision 6 of the M1.6 acceptance; docs/spec/
deployment-and-operations.md §11a.9 — never run by an agent against an external or production database):

yapbet-admin backfill-grant-email-exclusions --operator UUID [--dry-run]
                                         GRANTED grant e-mail identifiers for accounts credited before M1.6 that still
                                         hold the address they were credited with (D75; one transaction, ascending
                                         ``GRANT_EMAIL`` locks, idempotent; needs ``YAPBET_MEMBER_ID_KEY_FILE``);
                                         prints counts and account ids of conflicts and ambiguities, never an
                                         address or a hash; no grant, posting or balance change; audit
                                         ``GRANT_EMAIL_EXCLUSIONS_BACKFILLED`` (not for ``--dry-run``)

M1.9 audit-log heads (SEC-AL4; docs/spec/audit-integrity.md; app role):

yapbet-admin audit-head-export --out DIR [--no-community-heads]
                                         sign the current head of the operator audit chain now and write it to DIR
                                         (the pluggable "write to path" target: an off-host or object-locked mount;
                                         never overwrites) together with the latest signed head of every community
                                         log under DIR/community-heads/; prints the file names and the head's seq
yapbet-admin audit-head-verify --path FILE_OR_DIR [--public-key HEX] [--chain]
                                         verify preserved head files: the signature under the public key (default:
                                         the registered ``signing_key`` of the head's key id) and, with ``--chain``,
                                         that the live chain still holds the head's entry; exit 3 on any failure

M1.9 member data (DR-01; operator-run, audited; docs/spec/m1.9-integration-contracts.md §6; app role, and the
maintenance role for the sweep of ``erase-member``):

yapbet-admin export-member --user UUID --out DIR --operator UUID --reason TEXT
                                         the member's own data as a deterministic ZIP plus its files (never other
                                         members' data, keys or hashes); audit ``STAFF_MEMBER_EXPORT``
yapbet-admin erase-member --user UUID --operator UUID --reason TEXT [--erase-comment-text] [--dry-run]
                                         PRV-DL4 for one account: refused while the account holds YAP, is staff or
                                         owns an open community; leaves communities, revokes codes and sessions,
                                         tombstones the account, journal entry, audit ``STAFF_MEMBER_ERASED``;
                                         then the maintenance sweep; a re-run on an erased account only sweeps
yapbet-admin export-deletion-journal --out FILE [--since TIMESTAMP]
                                         the deletion journal for off-database preservation (SEC-B4)
yapbet-admin reapply-deletions --journal FILE
                                         after a restore and before reopening: re-apply the journal's account erasures

Every command prints one JSON object on stdout; a refusal exits 2 (configuration) or 3 (refused by a rule).
"""

from __future__ import annotations

import argparse
import contextlib
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg

from yapbet.audit import events as audit
from yapbet.cli.common import ConfigError, assert_deployment_mode, refuse, start
from yapbet.communities import member_data
from yapbet.db import deployment
from yapbet.db.pool import open_pool
from yapbet.db.tx import transaction
from yapbet.errors import YapbetError
from yapbet.evidence import audit_heads, log_signing
from yapbet.freeze import flags as freeze
from yapbet.identity import admin_commands, grant_email_backfill, staff
from yapbet.ledger import accounts, grants, invariants, issuance, mode_init
from yapbet.ledger._support import require_operator, require_reason
from yapbet.transfers import chain_setup
from yapbet.transfers.deposits import sealing
from yapbet.transfers.withdrawals import restore


def _out(obj: dict[str, Any]) -> int:
    sys.stdout.write(json.dumps(obj, default=str, sort_keys=True) + "\n")
    return 0


def _owner(settings: Any) -> psycopg.Connection[Any]:
    target = settings.migrate_db
    if target is None:
        raise ConfigError("missing configuration: YAPBET_MIGRATE_DATABASE_URL (owner role)")
    conn = psycopg.connect(target.conninfo(connect_timeout="5"), autocommit=True)
    conn.execute("SET ROLE yapbet_owner")
    conn.execute("SET search_path = yapbet")
    return conn


def _app_pool(settings: Any) -> Any:
    if settings.app_db is None:
        raise ConfigError("missing configuration: YAPBET_APP_DATABASE_URL")
    return open_pool(settings.app_db, max_size=2, statement_timeout="60s", wait=True)


def _bootstrap_ledger(settings: Any, _args: argparse.Namespace) -> int:
    pool = _app_pool(settings)
    try:
        with transaction(pool, strict_lock_order=not settings.is_production) as tx:
            ids = accounts.bootstrap_singletons(tx)
    finally:
        pool.close()
    return _out({"singleton_accounts": {str(k): str(v) for k, v in sorted(ids.items())}})


def _init_mode(settings: Any, args: argparse.Namespace) -> int:
    mode = deployment.Mode(args.mode)
    if settings.deployment_mode is not None and settings.deployment_mode != mode.value:
        raise ConfigError(f"YAPBET_DEPLOYMENT_MODE={settings.deployment_mode} but --mode {mode.value} was given")
    if mode is deployment.Mode.STANDALONE and settings.chain_env_set:
        raise ConfigError("a STANDALONE deployment has no chain: unset " + ", ".join(settings.chain_env_set))
    with _owner(settings) as conn:
        record = mode_init.init_mode(
            conn,
            mode=mode,
            operator_id=settings.operator_id,
            issuance_cap=args.issuance_cap,
            tool_version=settings.service_version,
        )
    return _out(
        {
            "mode": record.mode.value,
            "economy_id": str(record.economy_id),
            "issuance_cap": None if record.issuance_cap is None else str(record.issuance_cap),
            "provenance": record.provenance,
        }
    )


def _issue_internal_currency(settings: Any, args: argparse.Namespace) -> int:
    if settings.is_production:
        raise YapbetError(
            "issue-internal-currency is refused in production: issue through the step-up API "
            "(staffIssueInternalCurrency: operator, fresh authentication, confirmation, audit)"
        )
    if args.confirm_amount != args.amount:
        raise YapbetError("--confirm-amount must equal --amount (explicit operator confirmation)")
    pool = _app_pool(settings)
    operator = UUID(args.operator)
    try:
        with transaction(pool, strict_lock_order=not settings.is_production) as tx:
            done = issuance.issue_internal_currency(
                tx, amount=args.amount, actor_user_id=operator, reason=args.reason,
                issuance_id=UUID(args.issuance_id) if args.issuance_id else None,
            )  # fmt: skip
    finally:
        pool.close()
    return _out(
        {
            "posting": str(done.posting_id),
            "created": done.created,
            "issued": str(done.issued),
            "issued_total": str(done.issued_total),
            "remaining_cap": str(done.remaining_cap),
            "grant_budget_balance": str(done.grant_budget_balance),
        }
    )


def _register_network(settings: Any, args: argparse.Namespace) -> int:
    spec = chain_setup.NetworkSpec(
        chain_id=args.chain_id,
        genesis_hash=bytes.fromhex(args.genesis_hash),
        protocol_version=args.protocol_version,
        min_fee=args.min_fee,
        account_creation_fee=args.account_creation_fee,
        max_memo_bytes=args.max_memo_bytes,
        max_tx_ttl_ms=args.max_tx_ttl_ms,
        second_node_threshold=args.second_node_threshold,
        start_height=args.start_height,
        gateway_fee_ceiling=args.gateway_fee_ceiling,
    )
    with _owner(settings) as conn:
        inserted = chain_setup.register_network(conn, spec)
    return _out({"chain_network": spec.chain_id, "inserted": inserted, "start_height": spec.start_height})


def _generate_log_key(_settings: Any, args: argparse.Namespace) -> int:
    signer = log_signing.generate_key_file(Path(args.out))
    return _out({"key_id": signer.key_id, "file": args.out})


def _register_log_key(settings: Any, args: argparse.Namespace) -> int:
    path = Path(args.key_file) if args.key_file else settings.log_signing_key_file
    if path is None:
        raise ConfigError("no key file: pass --key-file or set YAPBET_LOG_SIGNING_KEY_FILE")
    signer = log_signing.load_signer(path, strict=settings.is_production)
    with _owner(settings) as conn:
        inserted = log_signing.register_public_key(conn, signer)
    return _out({"key_id": signer.key_id, "inserted": inserted})


def _register_reserve(settings: Any, args: argparse.Namespace) -> int:
    with _owner(settings) as conn:
        inserted = chain_setup.register_reserve_address(
            conn, args.address, args.role, nonce_baseline=args.nonce_baseline, balance_cap=args.balance_cap
        )
    return _out({"reserve_address": args.address, "role": args.role, "inserted": inserted})


def _invariant_check(settings: Any, args: argparse.Namespace) -> int:
    pool = _app_pool(settings)
    try:
        rep = invariants.run_invariant_check(
            pool, strict_lock_order=not settings.is_production, full=args.full, run_trigger="MANUAL"
        )
    finally:
        pool.close()
    return _out({"run": str(rep.run_id), "ok": rep.ok, "failures": [f.as_json() for f in rep.failures]})


def _lift_freeze(settings: Any, args: argparse.Namespace) -> int:
    pool = _app_pool(settings)
    operator = UUID(args.operator)
    try:
        with transaction(pool, strict_lock_order=not settings.is_production) as tx:
            state = freeze.lift(tx, freeze.FreezeFlag(args.flag), actor_user_id=operator, reason=args.reason)
            audit.append(tx, actor_kind="STAFF", actor_id=operator, action="FREEZE_LIFTED", target_type="system_flag",
                         reason=args.reason, details={"flag": state.name.value})  # fmt: skip
    finally:
        pool.close()
    return _out({"flag": state.name.value, "active": state.active, "set_by": state.set_by})


def _raise_freeze(settings: Any, args: argparse.Namespace) -> int:
    pool = _app_pool(settings)
    operator = UUID(args.operator)
    try:
        with transaction(pool, strict_lock_order=not settings.is_production) as tx:
            require_operator(tx, operator)
            flag = freeze.FreezeFlag(args.flag)
            state = freeze.raise_freeze(tx, {flag}, cause=freeze.FreezeCause.MANUAL, reason=args.reason,
                                        set_by=str(operator))[flag]  # fmt: skip
            audit.append(tx, actor_kind="STAFF", actor_id=operator, action="FREEZE_RAISED", target_type="system_flag",
                         reason=args.reason, details={"flag": flag.value})  # fmt: skip
    finally:
        pool.close()
    return _out({"flag": state.name.value, "active": state.active, "cause": state.cause.value})


def _publish_grant_policy(settings: Any, args: argparse.Namespace) -> int:
    pool = _app_pool(settings)
    operator = UUID(args.operator)
    try:
        with transaction(pool, strict_lock_order=not settings.is_production) as tx:
            require_operator(tx, operator)
            policy = grants.publish_grant_policy(
                tx, created_by_user_id=operator, grant_amount=args.grant_amount, daily_cap=args.daily_cap,
                per_inviter_cap=args.per_inviter_cap, paused=args.paused,
            )  # fmt: skip
            details = {
                "version": str(policy.version),
                "grant_amount": str(policy.grant_amount),
                "daily_cap": str(policy.daily_cap),
                "per_inviter_cap": str(policy.per_inviter_cap),
                "paused": policy.paused,
            }  # fmt: skip (the audit profile has no JSON numbers)
            audit.append(tx, actor_kind="STAFF", actor_id=operator, action="GRANT_POLICY_PUBLISHED",
                         target_type="grant_policy", details=details)  # fmt: skip
    finally:
        pool.close()
    return _out(details)


def _create_staff(settings: Any, args: argparse.Namespace) -> int:
    pool = _app_pool(settings)
    try:
        with transaction(pool, strict_lock_order=not settings.is_production) as tx:
            account = staff.create_staff(tx, email=args.email, display_name=args.display_name, role=args.role,
                                         granted_by=UUID(args.granted_by) if args.granted_by else None)  # fmt: skip
    finally:
        pool.close()
    return _out({"user_id": str(account.user_id), "role": account.role, "created": account.created})


def _restore_obligations(settings: Any, args: argparse.Namespace) -> int:
    export = json.loads(Path(args.input).read_text(encoding="utf-8"))
    pool = _app_pool(settings)
    try:
        rep = restore.restore_obligations(pool, export, strict=not settings.is_production)
    finally:
        pool.close()
    return _out(
        {
            "obligations_created": rep.obligations_created,
            "withdrawals_created": rep.withdrawals_created,
            "withdrawals_approved": rep.withdrawals_approved,
            "already_present": rep.already_present,
        }
    )


def _staff_passkey_enrolment(settings: Any, args: argparse.Namespace) -> int:
    pool = _app_pool(settings)
    try:
        out = admin_commands.staff_passkey_enrolment(pool, settings, operator=UUID(args.operator),
                                                     staff_user=UUID(args.staff_user),
                                                     recovery_ticket=args.recovery_ticket)  # fmt: skip
    finally:
        pool.close()
    return _out(out)


def _staff_passkey_enrolment_revoke(settings: Any, args: argparse.Namespace) -> int:
    pool = _app_pool(settings)
    try:
        out = admin_commands.revoke_staff_passkey_enrolment(pool, settings, operator=UUID(args.operator),
                                                            staff_user=UUID(args.staff_user))  # fmt: skip
    finally:
        pool.close()
    return _out(out)


def _reassign_email(settings: Any, args: argparse.Namespace) -> int:
    pool = _app_pool(settings)
    try:
        out = admin_commands.reassign_email(pool, settings, operator=UUID(args.operator), user=UUID(args.user),
                                            new_email=args.new_email, ticket=args.ticket)  # fmt: skip
    finally:
        pool.close()
    return _out(out)


def _reassign_email_cancel(settings: Any, args: argparse.Namespace) -> int:
    pool = _app_pool(settings)
    try:
        out = admin_commands.cancel_email_reassignment(pool, settings, operator=UUID(args.operator),
                                                       user=UUID(args.user))  # fmt: skip
    finally:
        pool.close()
    return _out(out)


def _seal_deposit_codes(settings: Any, args: argparse.Namespace) -> int:
    """SEC-DC2 migration path (M1.5 contracts §5.4): one transaction per batch until a batch seals nothing."""
    sealer = sealing.from_settings(settings)
    if sealer is None:
        raise ConfigError("missing configuration: YAPBET_DEPOSIT_CODE_KEY_FILE")
    pool = _app_pool(settings)
    total = batches = 0
    try:
        while True:
            with transaction(pool, strict_lock_order=not settings.is_production) as tx:
                sealed = sealing.seal_plaintext_codes(tx, sealer, limit=args.batch)
            if sealed == 0:
                break
            total, batches = total + sealed, batches + 1
        with pool.connection() as conn:
            row = conn.execute("SELECT count(*) FROM deposit_code WHERE code IS NOT NULL").fetchone()
            remaining = 0 if row is None else int(row[0])
    finally:
        pool.close()
    return _out({"sealed": total, "batches": batches, "plaintext_remaining": remaining})


def _backfill_grant_email_exclusions(settings: Any, args: argparse.Namespace) -> int:
    """Owner decision 6 (M1.6 acceptance): one transaction; ``--dry-run`` writes nothing."""
    if settings.member_id_key is None:
        raise ConfigError("missing configuration: YAPBET_MEMBER_ID_KEY_FILE (k_member)")
    pool = _app_pool(settings)
    operator = UUID(args.operator)
    try:
        with transaction(pool, strict_lock_order=not settings.is_production) as tx:
            require_operator(tx, operator)
            report = grant_email_backfill.backfill(tx, settings.member_id_key, dry_run=args.dry_run,
                                                   operator=operator)  # fmt: skip
    finally:
        pool.close()
    return _out(report.as_json())


def _audit_head_export(settings: Any, args: argparse.Namespace) -> int:
    if settings.log_signing_key_file is None:
        raise ConfigError("missing configuration: YAPBET_LOG_SIGNING_KEY_FILE")
    signer = log_signing.load_signer(settings.log_signing_key_file, strict=settings.is_production)
    target = audit_heads.PathTarget(Path(args.out))
    pool = _app_pool(settings)
    try:
        with pool.connection() as conn:
            envelope = audit_heads.produce(conn, signer, settings.operator_id)
            if envelope is None:
                return _out({"seq": None, "written": [], "note": "the audit chain is empty"})
            community = [] if args.no_community_heads else audit_heads.community_heads(conn)
    finally:
        pool.close()
    written = []
    name = audit_heads.file_name(envelope)
    target.write(name, envelope)
    written.append(name)
    sub = audit_heads.PathTarget(Path(args.out) / "community-heads")
    for head in community:
        rec = head["record"]
        cname = f"head-{rec['community_id']}-{int(rec['index']):012d}.json"
        sub.write(cname, head)
        written.append(f"community-heads/{cname}")
    return _out({"seq": int(envelope["record"]["seq"]), "key_id": envelope["key_id"], "written": written})


def _audit_head_verify(settings: Any, args: argparse.Namespace) -> int:
    root = Path(args.path)
    files = sorted(root.glob("audit-head-*.json")) if root.is_dir() else [root]
    if not files:
        raise ConfigError(f"no audit-head files under {root}")
    explicit = bytes.fromhex(args.public_key) if args.public_key else None
    pool = _app_pool(settings) if (args.chain or explicit is None) else None
    results: list[dict[str, Any]] = []
    try:
        with pool.connection() if pool is not None else contextlib.nullcontext(None) as conn:
            for path in files:
                envelope = json.loads(path.read_text(encoding="utf-8"))
                public = explicit
                if public is None and conn is not None:
                    row = conn.execute(
                        "SELECT public_key FROM signing_key WHERE key_id = %s", (str(envelope.get("key_id")),)
                    ).fetchone()
                    public = None if row is None else bytes(row[0])
                if public is None:
                    reason: str | None = "the key id is not a registered signing key"
                else:
                    reason = audit_heads.verify_envelope(envelope, public)
                if reason is None and args.chain and conn is not None:
                    reason = audit_heads.check_against_chain(conn, envelope)
                results.append({"file": path.name, "ok": reason is None, "reason": reason})
    finally:
        if pool is not None:
            pool.close()
    failed = [r for r in results if not r["ok"]]
    _out({"verified": len(results) - len(failed), "failed": len(failed), "results": results})
    return 3 if failed else 0


def _log_context(settings: Any) -> Any:
    from yapbet.communities.service import LogContext  # noqa: PLC0415 - only these commands need the log context

    if settings.log_signing_key_file is None or settings.member_id_key is None:
        raise ConfigError("missing configuration: YAPBET_LOG_SIGNING_KEY_FILE and YAPBET_MEMBER_ID_KEY_FILE")
    signer = log_signing.load_signer(settings.log_signing_key_file, strict=settings.is_production)
    return LogContext(signer, settings.member_id_key, settings.operator_id)


def _export_member(settings: Any, args: argparse.Namespace) -> int:
    user, operator = UUID(args.user), UUID(args.operator)
    pool = _app_pool(settings)
    try:
        with transaction(pool, strict_lock_order=not settings.is_production) as tx:
            require_operator(tx, operator)
            require_reason(args.reason)
            report = member_data.export_member(tx, settings.member_id_key, user_id=user)
            member_data.audit_export(tx, operator=operator, user_id=user, reason=args.reason, report=report)
    finally:
        pool.close()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"member-export-{user}.zip"
    path.write_bytes(report.zip_bytes)
    path.chmod(0o600)
    return _out({"file": str(path), **report.summary()})


def _erase_member(settings: Any, args: argparse.Namespace) -> int:
    user, operator = UUID(args.user), UUID(args.operator)
    ctx = _log_context(settings)
    pool = _app_pool(settings)
    try:
        with transaction(pool, strict_lock_order=not settings.is_production) as tx:
            report = member_data.erase_member(
                tx, ctx, user_id=user, operator=operator, reason=args.reason,
                erase_comment_text=args.erase_comment_text, dry_run=args.dry_run,
            )  # fmt: skip
    finally:
        pool.close()
    out: dict[str, Any] = report.as_json()
    if not args.dry_run:
        target = settings.maintenance_db
        if target is None:
            out["sweep"] = "pending: YAPBET_MAINTENANCE_DATABASE_URL is not set; re-run this command with it"
        else:
            with psycopg.connect(target.conninfo(connect_timeout="5")) as conn:
                conn.execute("SET search_path = yapbet")
                out["sweep"] = member_data.sweep(conn, user_id=user, erase_comment_text=args.erase_comment_text)
    return _out(out)


def _export_deletion_journal(settings: Any, args: argparse.Namespace) -> int:
    since = datetime.fromisoformat(args.since) if args.since else None
    pool = _app_pool(settings)
    try:
        with pool.connection() as conn:
            entries = member_data.export_journal(conn, since=since)
    finally:
        pool.close()
    path = Path(args.out)
    path.write_text(json.dumps(entries, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    path.chmod(0o600)
    return _out({"file": str(path), "entries": len(entries)})


def _reapply_deletions(settings: Any, args: argparse.Namespace) -> int:
    entries = json.loads(Path(args.journal).read_text(encoding="utf-8"))
    pool = _app_pool(settings)
    try:
        with transaction(pool, strict_lock_order=not settings.is_production) as tx:
            done = member_data.reapply_journal(tx, entries)
    finally:
        pool.close()
    return _out(done)


COMMANDS = {
    "init-mode": (_init_mode, ("migrate",)),
    "issue-internal-currency": (_issue_internal_currency, ("app",)),
    "bootstrap-ledger": (_bootstrap_ledger, ("app",)),
    "register-network": (_register_network, ("migrate",)),
    "register-reserve": (_register_reserve, ("migrate",)),
    "generate-log-key": (_generate_log_key, ()),
    "register-log-key": (_register_log_key, ("migrate",)),
    "invariant-check": (_invariant_check, ("app",)),
    "lift-freeze": (_lift_freeze, ("app",)),
    "raise-freeze": (_raise_freeze, ("app",)),
    "publish-grant-policy": (_publish_grant_policy, ("app",)),
    "create-staff": (_create_staff, ("app",)),
    "restore-obligations": (_restore_obligations, ("app",)),
    "staff-passkey-enrolment": (_staff_passkey_enrolment, ("app",)),
    "staff-passkey-enrolment-revoke": (_staff_passkey_enrolment_revoke, ("app",)),
    "reassign-email": (_reassign_email, ("app",)),
    "reassign-email-cancel": (_reassign_email_cancel, ("app",)),
    "seal-deposit-codes": (_seal_deposit_codes, ("app",)),
    "backfill-grant-email-exclusions": (_backfill_grant_email_exclusions, ("app",)),
    "export-member": (_export_member, ("app",)),
    "erase-member": (_erase_member, ("app",)),
    "export-deletion-journal": (_export_deletion_journal, ("app",)),
    "reapply-deletions": (_reapply_deletions, ("app",)),
    "audit-head-export": (_audit_head_export, ("app",)),
    "audit-head-verify": (_audit_head_verify, ()),
}


# Commands that exist in one mode only (docs/spec/standalone-contract.md §4): refused in the other with exit code 3.
CHAIN_ONLY_COMMANDS = frozenset({"register-network", "register-reserve", "seal-deposit-codes", "restore-obligations"})
STANDALONE_ONLY_COMMANDS = frozenset({"issue-internal-currency"})
# Commands that run before a mode exists (init-mode writes it; the key generator touches no database)
NO_MODE_COMMANDS = frozenset({"init-mode", "generate-log-key", "audit-head-verify"})  # verify may run offline


def _refuse_by_mode(command: str, mode: deployment.Mode) -> None:
    if command in CHAIN_ONLY_COMMANDS and mode is not deployment.Mode.YAPCHAIN_BACKED:
        raise YapbetError(f"{command} is refused: a {mode.value} deployment has no chain")
    if command in STANDALONE_ONLY_COMMANDS and mode is not deployment.Mode.STANDALONE:
        raise YapbetError(f"{command} is refused: only a STANDALONE deployment issues currency")


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="yapbet-admin", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)  # fmt: skip
    sub = p.add_subparsers(dest="command", required=True)
    _mode_parsers(sub)
    sub.add_parser("bootstrap-ledger")
    n = sub.add_parser("register-network")
    n.add_argument("--chain-id", required=True)
    n.add_argument("--genesis-hash", required=True, help="64 hex digits (the node's /chain genesis_hash)")
    n.add_argument("--protocol-version", type=int, default=2)
    n.add_argument("--min-fee", type=int, required=True)
    n.add_argument("--account-creation-fee", type=int, required=True)
    n.add_argument("--max-memo-bytes", type=int, required=True)
    n.add_argument("--max-tx-ttl-ms", type=int, required=True)
    n.add_argument("--second-node-threshold", type=int, required=True)
    n.add_argument("--start-height", type=int, required=True, help="the watcher's starting cursor")
    n.add_argument("--gateway-fee-ceiling", type=int)
    r = sub.add_parser("register-reserve")
    r.add_argument("--address", required=True)
    r.add_argument("--role", required=True, choices=chain_setup.ROLES)
    r.add_argument("--nonce-baseline", type=int, default=0)
    r.add_argument("--balance-cap", type=int)
    g = sub.add_parser("generate-log-key")
    g.add_argument("--out", required=True, help="new key file (created 0600; an existing file is never overwritten)")
    k = sub.add_parser("register-log-key")
    k.add_argument("--key-file", help="default: YAPBET_LOG_SIGNING_KEY_FILE")
    i = sub.add_parser("invariant-check")
    i.add_argument("--full", action="store_true", help="re-run settle() for every settlement (restore drill)")
    f = sub.add_parser("lift-freeze")
    f.add_argument("--flag", required=True, choices=[x.value for x in freeze.FreezeFlag])
    f.add_argument("--operator", required=True, help="user id of an active OPERATOR staff member")
    f.add_argument("--reason", required=True)
    rf = sub.add_parser("raise-freeze")
    rf.add_argument("--flag", required=True, choices=[x.value for x in freeze.FreezeFlag])
    rf.add_argument("--operator", required=True, help="user id of an active OPERATOR staff member")
    rf.add_argument("--reason", required=True)
    gp = sub.add_parser("publish-grant-policy")
    gp.add_argument("--operator", required=True, help="user id of an active OPERATOR staff member")
    gp.add_argument("--grant-amount", type=int, default=grants.DEFAULT_GRANT_AMOUNT, help="yip")
    gp.add_argument("--daily-cap", type=int, default=grants.DEFAULT_DAILY_CAP)
    gp.add_argument("--per-inviter-cap", type=int, default=grants.DEFAULT_PER_INVITER_CAP)
    gp.add_argument("--paused", action="store_true")
    s = sub.add_parser("create-staff")
    s.add_argument("--email", required=True)
    s.add_argument("--display-name", required=True)
    s.add_argument("--role", required=True, choices=staff.ROLES)
    s.add_argument("--granted-by", help="user id of an active OPERATOR (omit only for the first operator)")
    o = sub.add_parser("restore-obligations")
    o.add_argument("--input", required=True, help="the JSON file written by yapbet-gateway restore-export")
    _m15_parsers(sub)
    return p


def _mode_parsers(sub: Any) -> None:
    """The deployment-mode commands (docs/spec/standalone-contract.md)."""
    im = sub.add_parser("init-mode")
    im.add_argument("--mode", required=True, choices=[m.value for m in deployment.Mode])
    im.add_argument(
        "--issuance-cap", type=int, help="STANDALONE: the lifetime issuance cap in yip (required, immutable)"
    )
    ic = sub.add_parser("issue-internal-currency")
    ic.add_argument("--operator", required=True, help="user id of an active OPERATOR staff member")
    ic.add_argument("--amount", required=True, type=int, help="yip, into the grant budget (STANDALONE only)")
    ic.add_argument("--confirm-amount", required=True, type=int, help="must repeat --amount (explicit confirmation)")
    ic.add_argument("--reason", required=True, help="20-2000 characters (audited)")
    ic.add_argument("--issuance-id", help="UUID that makes a retry idempotent")


def _m15_parsers(sub: Any) -> None:
    """The M1.5 account and wallet procedures (module docstring)."""
    pe = sub.add_parser("staff-passkey-enrolment")
    pe.add_argument("--operator", required=True, help="user id of an active OPERATOR staff member")
    pe.add_argument("--staff-user", required=True, help="user id of the staff account that enrols a passkey")
    pe.add_argument("--recovery-ticket", help="recovery of a staff account that already holds a passkey (audited)")
    pr = sub.add_parser("staff-passkey-enrolment-revoke")
    pr.add_argument("--operator", required=True, help="user id of an active OPERATOR staff member")
    pr.add_argument("--staff-user", required=True)
    re_ = sub.add_parser("reassign-email")
    re_.add_argument("--operator", required=True, help="user id of an active OPERATOR staff member")
    re_.add_argument("--user", required=True, help="user id of the member account")
    re_.add_argument("--new-email", required=True, help="the address the person wrote from (SEC-R3)")
    re_.add_argument("--ticket", required=True, help="support ticket reference (audited as the case id)")
    rc = sub.add_parser("reassign-email-cancel")
    rc.add_argument("--operator", required=True, help="user id of an active OPERATOR staff member")
    rc.add_argument("--user", required=True, help="user id of the member account")
    sd = sub.add_parser("seal-deposit-codes")
    sd.add_argument("--batch", type=int, default=1000, help="codes per transaction")
    bf = sub.add_parser("backfill-grant-email-exclusions")
    bf.add_argument("--operator", required=True, help="user id of an active OPERATOR staff member")
    bf.add_argument("--dry-run", action="store_true", help="report what a run would insert; write nothing")
    em = sub.add_parser("export-member")
    em.add_argument("--user", required=True)
    em.add_argument("--out", required=True)
    em.add_argument("--operator", required=True, help="user id of an active OPERATOR staff member")
    em.add_argument("--reason", required=True)
    er = sub.add_parser("erase-member")
    er.add_argument("--user", required=True)
    er.add_argument("--operator", required=True, help="user id of an active OPERATOR staff member")
    er.add_argument("--reason", required=True)
    er.add_argument("--erase-comment-text", action="store_true", help="also blank the member's comment texts")
    er.add_argument("--dry-run", action="store_true", help="check the refusals and report counts; change nothing")
    dj = sub.add_parser("export-deletion-journal")
    dj.add_argument("--out", required=True)
    dj.add_argument("--since", help="ISO timestamp")
    ra = sub.add_parser("reapply-deletions")
    ra.add_argument("--journal", required=True, help="file written by export-deletion-journal")
    ex = sub.add_parser("audit-head-export")
    ex.add_argument("--out", required=True, help="target directory (off-host or object-locked mount)")
    ex.add_argument("--no-community-heads", action="store_true", help="only the operator audit head")
    vf = sub.add_parser("audit-head-verify")
    vf.add_argument("--path", required=True, help="a head file or a directory of audit-head-*.json")
    vf.add_argument("--public-key", help="hex Ed25519 public key (default: the registered signing_key)")
    vf.add_argument("--chain", action="store_true", help="also compare with the live audit chain (app role)")


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    fn, databases = COMMANDS[args.command]
    try:
        settings = start("admin", *databases)
        if args.command not in NO_MODE_COMMANDS:
            record = assert_deployment_mode(settings, databases=("app", "migrate", "maintenance"))
            if record is not None:  # None: the database is unreachable or not migrated; the command fails by itself
                _refuse_by_mode(args.command, record.mode)
        return fn(settings, args)
    except ConfigError as exc:
        return refuse("admin", str(exc))
    except YapbetError as exc:
        sys.stderr.write(json.dumps({"error": type(exc).__name__, "message": str(exc)}) + "\n")
        return 3


if __name__ == "__main__":
    sys.exit(main())
