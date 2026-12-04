"""``yapbet-gateway`` console script (M1.1).

check            --config FILE                     start-up check of the own node against the pin
conformance      --localnet-config FILE [--journal F]  CLI-bridge smoke on the pinned localnet (dev wallet only)
serve            --config FILE [--once] [--max-ticks N] [--startup-timeout S]
                                                    the gateway: watcher, second node, service, reconciliation
                                                    (M1.2; dev/test wallet only). Own node or database unreachable
                                                    at start: retries with backoff, not ready, signs nothing
                                                    (service/supervisor.py); ``--once``: one attempt, exit 1 if down
restore-export   --config FILE --out F             restore step 1 of 3: the application records of journaled
                                                    attempts the database lacks (gateway role, read-only)
reimport-journal --config FILE                     restore step 3 of 3: re-import journaled attempts newer than the
                                                    database (owner role, ``[restore]``)
import-signed    --config FILE --obligation ID --tx-file F   import an offline-signed (cold) transaction
clear-halt       --config FILE --sender ADDR --operator NAME --reason TEXT
                                                    clear a journal HALT of a sender after its cause is resolved
                                                    (verification probe; audited in the journal)

``serve``, ``reimport-journal``, ``import-signed`` and ``clear-halt`` hold an exclusive lock on ``<journal>.lock``:
one process per journal.

The database connection comes from ``YAPBET_GATEWAY_DATABASE_URL`` / ``YAPBET_GATEWAY_DATABASE_PASSWORD_FILE``.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import logging
import os
import signal
import sys
import tempfile
import threading
import time
from dataclasses import asdict, replace
from pathlib import Path
from uuid import UUID

import psycopg

from . import db as gwdb
from .cli_bridge import CliBridge, CliBridgeConfig
from .config import DEV_SIGNING_ENV, SigningConfig, check_dev_signing, load_config
from .db import read_password
from .decoder import parse_tx_hex
from .errors import ConfigError, GatewayError
from .fees import FeePolicy
from .journal import Journal
from .lifecycle import ExpectedNetwork, IntentState, TransferLifecycle, TransferObligation
from .localnet import LocalnetAdapter
from .pin import load_pin
from .reconcile import Reconciler, ReconcileSettings
from .service import failpoints as fpts
from .service.config import ServiceConfig, load_service_config
from .service.engine import GatewayService
from .service.restore import export_missing, reimport_journal
from .service.runner import GatewayRunner
from .service.supervisor import Readiness, Started, StartupPolicy, serve
from .startup import startup_check
from .watcher import Watcher


def _check(args: argparse.Namespace) -> int:
    cfg = load_config(Path(args.config), validate_signing=False)  # read-only: signs nothing
    pin = load_pin(cfg.lock_path)
    adapter = LocalnetAdapter(cfg.rpc_url)
    binaries = None
    if cfg.image:
        bridge = CliBridge(
            CliBridgeConfig(cfg.image, cfg.rpc_url, cfg.chain_id), fee_policy=FeePolicy.from_params(pin.params)
        )
        binaries = bridge.image_binaries_sha256(list(pin.yapchain_image.binaries_sha256))
    rep = startup_check(adapter, ExpectedNetwork(cfg.chain_id, cfg.genesis_hash), pin, image_binaries=binaries,
                        node_network=adapter.node_network())  # fmt: skip
    print(json.dumps(asdict(rep), indent=2))
    return 0


def _conformance(args: argparse.Namespace) -> int:
    ln = json.loads(Path(args.localnet_config).read_text(encoding="utf-8"))
    pin = load_pin(Path(args.lock) if args.lock else None)
    signing = SigningConfig("dev-test-wallet", Path(ln["wallet"]), Path(ln["password_file"]), "alice")
    check_dev_signing(signing, ln["chain_id"], ln["genesis_hash"])
    own = ln["nodes"][ln["own_node"]]["rpc"]
    adapter = LocalnetAdapter(own)
    policy = FeePolicy.from_params(pin.params)
    bridge = CliBridge(
        CliBridgeConfig(pin.yapchain_image.image, own, ln["chain_id"], signing.wallet_dir, signing.password_file),
        fee_policy=policy,
    )
    expected = ExpectedNetwork(ln["chain_id"], ln["genesis_hash"])
    report: dict[str, object] = {
        "startup": asdict(
            startup_check(adapter, expected, pin, node_network=adapter.node_network(),
                          image_binaries=bridge.image_binaries_sha256(list(pin.yapchain_image.binaries_sha256)))
        )
    }  # fmt: skip
    with tempfile.TemporaryDirectory(prefix="yapbet-gw-") as work:
        jpath = Path(args.journal) if args.journal else Path(work) / "journal.jsonl"
        lc = TransferLifecycle(adapter=adapter, signer=bridge, broadcaster=bridge, journal=Journal(jpath),
                               pin_params=pin.params, expected=expected, fee_policy=policy, hrp=pin.address_hrp,
                               workdir=Path(work))  # fmt: skip
        ob = TransferObligation(f"smoke-{int(time.time())}", ln["addresses"]["alice"], "alice",
                                ln["addresses"]["bob"], 1000, b"yapbet m1.1 smoke")  # fmt: skip
        a = lc.prepare(ob)
        out = lc.broadcast(a)
        deadline = time.monotonic() + 60
        while lc.confirm(a) is not IntentState.FINAL and time.monotonic() < deadline:
            time.sleep(0.5)
        comet = adapter.tx_by_cometbft_hash(a.cometbft_tx_hash)
        inc = adapter.tx_inclusions(a.yap_tx_id)
        ex = adapter.executed(a.sender, a.nonce)
        report["smoke"] = {
            "yap_tx_id": a.yap_tx_id,
            "cometbft_tx_hash": a.cometbft_tx_hash,
            "nonce": a.nonce,
            "fee": a.fee,
            "expires_at_ms": a.expires_at_ms,
            "broadcast": str(out.kind),
            "state": str(a.state),
            "height": a.final_height,
            "lookup_by_cometbft_hash": None if comet is None else asdict(comet),
            "lookup_by_yap_tx_id": {"executed": inc.executed, "inclusions": len(inc.inclusions)},
            "executed_sender_nonce": ex.yap_tx_id,
            "journal": str(jpath),
        }
    print(json.dumps(report, indent=2))
    return 0 if a.state is IntentState.FINAL else 1


def _single_instance(journal_path: Path) -> int:
    """An exclusive, non-blocking lock on ``<journal>.lock`` held until the process exits (one writer per journal)."""
    lock = journal_path.with_name(journal_path.name + ".lock")
    fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        raise ConfigError(f"another gateway process holds {lock}: stop it first") from None
    return fd


def _service(
    args: argparse.Namespace, *, signing: bool = True, lock: bool = True
) -> tuple[GatewayService, ServiceConfig]:
    cfg = load_config(Path(args.config))  # refuses non-test key paths
    if signing and not cfg.signing_enabled:
        raise ConfigError(
            "refusing to start a signing service without explicit dev configuration "
            f'(signing.mode = "dev-test-wallet" and {DEV_SIGNING_ENV}=1)'
        )
    scfg = load_service_config(Path(args.config), cfg.journal_path, cfg.signing.key_name)
    if lock:
        _single_instance(cfg.journal_path)
    pin = load_pin(cfg.lock_path)
    adapter = LocalnetAdapter(cfg.rpc_url)
    policy = FeePolicy.from_params(pin.params, cfg.fee_ceiling)
    bridge = CliBridge(
        CliBridgeConfig(cfg.image or pin.yapchain_image.image, cfg.rpc_url, cfg.chain_id, cfg.signing.wallet_dir,
                        cfg.signing.password_file),
        fee_policy=policy,
    )  # fmt: skip
    reimporter = None
    if scfg.owner_url:
        owner_url, owner_pw = scfg.owner_url, scfg.owner_password_file

        def reimporter(journal: Journal) -> int:
            pw = read_password(owner_pw) if owner_pw else None
            with psycopg.connect(owner_url, password=pw, autocommit=True) as owner:
                return reimport_journal(owner, journal)

    fpts.configure_from_env()
    conn = gwdb.connect(gwdb.load_database_config())
    try:
        gwdb.verify_mode(conn)  # the gateway runs only in a YAPCHAIN_BACKED deployment (standalone-contract.md §4)
    except BaseException:
        conn.close()
        raise
    svc = GatewayService(
        conn=conn,
        adapter=adapter,
        signer=bridge,
        broadcaster=bridge,
        journal=Journal(cfg.journal_path, cut_torn_tail=True),
        pin_params=pin.params,
        expected=ExpectedNetwork(cfg.chain_id, cfg.genesis_hash),
        fee_policy=policy,
        hrp=pin.address_hrp,
        workdir=scfg.workdir,
        hot_key_name=scfg.hot_key_name,
        ttl_ms=scfg.ttl_ms,
        rebroadcast_s=scfg.rebroadcast_seconds,
        worker_id=scfg.worker_id,
        reimporter=reimporter,
    )
    return svc, scfg


def _runner(args: argparse.Namespace, svc: GatewayService) -> GatewayRunner:
    """The chain-facing loops around the service (``[watcher]``, ``[reconcile]``, ``[funding]``)."""
    cfg = load_config(Path(args.config), validate_signing=False)
    loops = cfg.loops
    dbcfg = gwdb.load_database_config()
    watcher = second = second_conn = scheduled = event = None
    if loops.watcher_enabled:
        watcher = Watcher(
            gwdb.connect(dbcfg, application_name="yapbet-gateway-watcher"),
            svc.adapter,
            funding_addresses=loops.funding_addresses,
            max_blocks_per_run=loops.max_blocks_per_run,
        )
        if loops.second_node_rpc_url:
            second = LocalnetAdapter(loops.second_node_rpc_url)
            second_conn = watcher.conn
    if loops.reconcile_enabled:
        rconn = gwdb.connect(dbcfg, application_name="yapbet-gateway-reconcile")
        base = ReconcileSettings(ingest_wait_s=loops.ingest_wait_s, stale_after_ms=loops.stale_after_ms)
        scheduled = Reconciler(rconn, svc.adapter, base)
        if loops.reconcile_event_runs:
            event = Reconciler(rconn, svc.adapter, replace(base, ingest_wait_s=loops.event_ingest_wait_s))
    return GatewayRunner(svc, watcher=watcher, second_node=second, second_conn=second_conn, scheduled=scheduled,
                         event=event, interval_s=loops.reconcile_interval_s)  # fmt: skip


def _serve(args: argparse.Namespace) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    cfg = load_config(Path(args.config))  # configuration errors: exit 2 at once, never retried
    if not cfg.signing_enabled:
        raise ConfigError(
            "refusing to start a signing service without explicit dev configuration "
            f'(signing.mode = "dev-test-wallet" and {DEV_SIGNING_ENV}=1)'
        )
    scfg = load_service_config(Path(args.config), cfg.journal_path, cfg.signing.key_name)
    _single_instance(cfg.journal_path)  # held for the life of the process, across start-up attempts
    stop = threading.Event()

    def _term(signum: int, frame: object) -> None:
        stop.set()

    signal.signal(signal.SIGTERM, _term)
    signal.signal(signal.SIGINT, _term)

    def emit(line: dict[str, object]) -> None:
        print(json.dumps(line, default=str), flush=True)

    def start() -> Started:
        """One start-up attempt: the service (database connection, then the network identity check FIRST in
        ``startup``), and only after it passed the chain-facing loops. A failure releases what was opened."""
        svc = runner = None
        try:
            svc, _ = _service(args, lock=False)
            svc.startup()
            runner = _runner(args, svc)
            return Started(runner, runner.close)
        except BaseException:
            if runner is not None:
                runner.close()
            elif svc is not None:
                svc.conn.close()
            raise

    timeout = scfg.startup_timeout_s if args.startup_timeout is None else args.startup_timeout
    if timeout < 0:
        raise ConfigError("--startup-timeout must be >= 0 (0 = retry until stopped)")
    policy = StartupPolicy(scfg.startup_backoff_initial_s, scfg.startup_backoff_max_s, timeout)
    return serve(start, policy=policy, readiness=Readiness(scfg.ready_file, emit=emit), stop=stop,
                 poll_s=scfg.poll_seconds, once=args.once, max_ticks=args.max_ticks, emit=emit)  # fmt: skip


def _restore_export(args: argparse.Namespace) -> int:
    cfg = load_config(Path(args.config), validate_signing=False)
    journal = Journal(cfg.journal_path, cut_torn_tail=True)
    with gwdb.connect(gwdb.load_database_config()) as conn:
        gwdb.verify_mode(conn)
        export = export_missing(conn, journal)
    Path(args.out).write_text(json.dumps(export, indent=2, sort_keys=True), encoding="utf-8")
    print(json.dumps({"missing_attempts": len(export["missing_attempts"]), "records": len(export["records"]),
                      "out": args.out}))  # fmt: skip
    return 0


def _clear_halt(args: argparse.Namespace) -> int:
    svc, _ = _service(args)
    try:
        entry = svc.clear_halt(args.sender, operator=args.operator, reason=args.reason)
    finally:
        svc.conn.close()
    print(json.dumps({"cleared": entry}))
    return 0


def _reimport(args: argparse.Namespace) -> int:
    cfg = load_config(Path(args.config), validate_signing=False)
    scfg = load_service_config(Path(args.config), cfg.journal_path, cfg.signing.key_name)
    if not scfg.owner_url:
        raise ConfigError("[restore] owner_url is required (the restore tool runs as the owner role)")
    _single_instance(cfg.journal_path)
    pw = read_password(scfg.owner_password_file) if scfg.owner_password_file else None
    with psycopg.connect(scfg.owner_url, password=pw, autocommit=True) as owner:
        gwdb.verify_mode(owner)  # a journal is re-imported only into a YAPCHAIN_BACKED deployment (§4)
        n = reimport_journal(owner, Journal(cfg.journal_path, cut_torn_tail=True))
    print(json.dumps({"reimported": n}))
    return 0


def _import_signed(args: argparse.Namespace) -> int:
    svc, _ = _service(args, signing=False)
    svc.startup()
    txid = svc.import_presigned(UUID(args.obligation), parse_tx_hex(Path(args.tx_file).read_text(encoding="ascii")))
    print(json.dumps({"yap_tx_id": txid}))
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="yapbet-gateway", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)  # fmt: skip
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("--config", required=True)
    k = sub.add_parser("conformance")
    k.add_argument("--localnet-config", required=True)
    k.add_argument("--journal")
    k.add_argument("--lock")
    s = sub.add_parser("serve")
    s.add_argument("--config", required=True)
    s.add_argument("--once", action="store_true", help="start up, run one tick and exit")
    s.add_argument("--max-ticks", type=int, default=0)
    s.add_argument(
        "--startup-timeout",
        type=float,
        default=None,
        help="seconds to keep retrying an unreachable node/database at start (0 = until stopped)",
    )
    r = sub.add_parser("reimport-journal")
    r.add_argument("--config", required=True)
    m = sub.add_parser("import-signed")
    m.add_argument("--config", required=True)
    m.add_argument("--obligation", required=True)
    m.add_argument("--tx-file", required=True)
    e = sub.add_parser("restore-export")
    e.add_argument("--config", required=True)
    e.add_argument("--out", required=True)
    h = sub.add_parser("clear-halt")
    h.add_argument("--config", required=True)
    h.add_argument("--sender", required=True)
    h.add_argument("--operator", required=True)
    h.add_argument("--reason", required=True)
    args = p.parse_args(argv)
    try:
        if args.cmd == "check":
            return _check(args)
        if args.cmd == "conformance":
            return _conformance(args)
        if args.cmd == "reimport-journal":
            return _reimport(args)
        if args.cmd == "import-signed":
            return _import_signed(args)
        if args.cmd == "restore-export":
            return _restore_export(args)
        if args.cmd == "clear-halt":
            return _clear_halt(args)
        return _serve(args)
    except ConfigError as e:  # refused to start: configuration missing, unsafe or not a dev/test wallet
        print(f"yapbet-gateway: {type(e).__name__}: {e}", file=sys.stderr)
        return 2
    except (GatewayError, psycopg.Error) as e:
        print(f"yapbet-gateway: {type(e).__name__}: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
