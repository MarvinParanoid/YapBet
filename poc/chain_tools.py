"""EXPERIMENTAL (standalone migration PoC): chain-side helper run in the GATEWAY virtualenv.

Everything chain related of the PoC goes through the gateway package (adapter, decoder, watcher, reconciler); this
script only glues it to JSON on stdout. It never holds a reserve key: it signs the operator's funding transfer with
the localnet dev wallet (the operator's funding key stand-in) through the pinned `yap` CLI image.
"""

from __future__ import annotations

import argparse
import json
import secrets
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from yapbet_gateway import db as gwdb
from yapbet_gateway.cli_bridge import CliBridge, CliBridgeConfig
from yapbet_gateway.errors import ChainUnavailable
from yapbet_gateway.hashing import TxIdentifiers
from yapbet_gateway.localnet import LocalnetAdapter
from yapbet_gateway.model import SubmitKind
from yapbet_gateway.pin import YapChainPin, load_pin
from yapbet_gateway.reconcile import Reconciler, ReconcileSettings, Trigger
from yapbet_gateway.signing import SignRequest
from yapbet_gateway.watcher import Watcher

REPO = Path(__file__).resolve().parents[1]
MIN_FEE, CREATION_FEE = 1_000, 1_000_000


def cfg_of(path: str) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def node(cfg: dict[str, Any], name: str | None = None) -> LocalnetAdapter:
    return LocalnetAdapter(cfg["nodes"][name or cfg["own_node"]]["rpc"])


def pin() -> YapChainPin:
    return load_pin(REPO / "ops" / "yapchain.lock")


def out(obj: Any) -> None:
    print(json.dumps(obj, default=str))


def new_key(cfg: dict[str, Any], name: str) -> str:
    image = pin().yapchain_image.image
    base = ["docker", "run", "--rm", "--network", "none", "-u", f"{cfg['uid']}:{cfg['gid']}",
            "-v", f"{cfg['wallet']}:/wallet:rw", "-v", f"{cfg['password_file']}:/wallet.password:ro",
            "--entrypoint", "/usr/local/bin/yap", image, "--home", "/wallet", "--password-file", "/wallet.password"]  # fmt: skip
    listed = subprocess.run([*base, "keys", "list"], capture_output=True, text=True, timeout=60, check=True).stdout
    for line in listed.splitlines():  # idempotent: a re-run step after a crash finds its key again
        parts = line.split()
        if len(parts) == 2 and parts[0] == name:
            return parts[1]
    r = subprocess.run(
        [*base, "keys", "create", name],
        capture_output=True, text=True, timeout=60, check=True,
    )  # fmt: skip
    return next(line.split(":", 1)[1].strip() for line in r.stdout.splitlines() if line.startswith("address:"))


def bridge(cfg: dict[str, Any]) -> CliBridge:
    p = pin()
    own = cfg["nodes"][cfg["own_node"]]["rpc"]
    return CliBridge(CliBridgeConfig(p.yapchain_image.image, own, cfg["chain_id"], Path(cfg["wallet"]),
                                     Path(cfg["password_file"])), fee_policy=None, unchecked_fees_for_tests=True)  # fmt: skip


def send(cfg: dict[str, Any], key: str, to: str, amount: int, memo: bytes, tmp: Path) -> str:
    adapter, br = node(cfg), bridge(cfg)
    sender = cfg["addresses"][key]
    tmp.mkdir(parents=True, exist_ok=True)
    tmp.chmod(0o777)
    for _ in range(80):
        try:
            nonce = adapter.account(sender).nonce
            fee = MIN_FEE if adapter.account(to).exists else MIN_FEE + CREATION_FEE
            ident = adapter.network_identity()
        except ChainUnavailable:
            time.sleep(0.5)
            continue
        req = SignRequest(key, sender, to, amount, fee, nonce, ident.last_block_time_ms + 600_000, memo, cfg["chain_id"])
        art = br.sign_transfer(req, tmp)
        art.path.unlink(missing_ok=True)
        res = adapter.submit(art.tx_bytes)
        if res.kind in (SubmitKind.ACCEPTED, SubmitKind.ALREADY_KNOWN):
            return TxIdentifiers.of(art.tx_bytes).yap_tx_id
        if res.code_name not in ("ERR_NONCE", None):
            raise SystemExit(f"not admitted: {res}")
        time.sleep(0.5)
    raise SystemExit("nonce busy")


def wait_executed(adapter: LocalnetAdapter, tx: str, timeout: float = 90) -> int:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            inc = adapter.tx_inclusions(tx)
            h = next((i.height for i in inc.inclusions if i.code == 0), None) if inc.executed else None
            if h is not None:
                return int(h)
        except ChainUnavailable:
            pass
        time.sleep(0.4)
    raise SystemExit(f"{tx} not executed in {timeout}s")


def tick(cfg: dict[str, Any], tmp: Path) -> None:
    sink = cfg["addresses"].get("sink") or "tyap1" + "q" * 10
    del sink
    from yapbet_gateway.bech32m import encode_address

    wait_executed(node(cfg), send(cfg, "alice", encode_address("tyap", secrets.token_bytes(32)), 1, b"", tmp))


def observe(cfg: dict[str, Any], tx: str, hot: str, tmp: Path) -> dict[str, Any]:
    """Gateway-grade verification of one inbound transfer: execution on the own node, the same facts on a second
    node, the decoded transaction, finality margin and the account balance at one height."""
    own, second = node(cfg), node(cfg, "validator0")
    inc = own.tx_inclusions(tx)
    ok = [i for i in inc.inclusions if i.code == 0]
    if not inc.executed or not ok:
        return {"verified": False, "why": "not executed on the own node"}
    h = ok[0].height
    # a final block on top (finality margin of two, the ACC-15 margin): make blocks if the chain is idle
    for _ in range(6):
        if own.network_identity().height >= h + 2:
            break
        tick(cfg, tmp)
        time.sleep(1.1)
    block = own.block(h)
    assert block is not None
    w = Watcher(None, own)  # type: ignore[arg-type]  # classification only, no database
    report = w.classify_block(block, {hot: "HOT"}, "tyap")
    rec = next((o for o in report.recorded if o.yap_tx_id == tx), None)
    if rec is None:
        return {"verified": False, "why": "not an inbound reserve transaction in its block"}
    inc2 = second.tx_inclusions(tx)
    second_ok = inc2.executed and any(i.code == 0 and i.height == h for i in inc2.inclusions)
    ident = own.network_identity()
    acct = own.account(hot)
    return {"verified": True, "second_node_confirmed": bool(second_ok), "finality_margin": ident.height - h,
            "tx": {"yap_tx_id": rec.yap_tx_id, "cometbft_tx_hash": rec.cometbft_tx_hash, "height": rec.height,
                   "index": rec.index, "block_time_ms": rec.block_time_ms, "op": rec.op, "sender": rec.sender,
                   "recipient": rec.recipient, "amount": rec.amount, "fee": rec.fee, "nonce": rec.nonce,
                   "memo": rec.memo.hex()},
            "chain_id": ident.chain_id, "genesis_hash": ident.genesis_hash, "head_height": ident.height,
            "hot_balance_at_head": acct.balance, "hot_nonce": acct.nonce, "hot_account_height": acct.height}  # fmt: skip


def scan(cfg: dict[str, Any], hot: str, from_height: int) -> dict[str, Any]:
    """Inbound transfers to ``hot`` found in final blocks (classification against the node, no database)."""
    own = node(cfg)
    w = Watcher(None, own)  # type: ignore[arg-type]
    head = own.network_identity().height
    txs = []
    for h in range(max(1, from_height), head + 1):
        block = own.block(h)
        if block is None:
            continue
        for o in w.classify_block(block, {hot: "HOT"}, "tyap").recorded:
            txs.append({"yap_tx_id": o.yap_tx_id, "height": o.height, "sender": o.sender, "amount": o.amount, "memo": o.memo.hex()})
    return {"txs": txs, "head": head}


def gw_conn(args: argparse.Namespace) -> Any:
    return gwdb.connect(gwdb.DatabaseConfig(url=args.db_url, password_file=Path(args.pw_file)))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd")
    ap.add_argument("--cfg", required=True)
    ap.add_argument("--name")
    ap.add_argument("--sender", default="carol")
    ap.add_argument("--to")
    ap.add_argument("--amount", type=int)
    ap.add_argument("--memo", default="")
    ap.add_argument("--tx")
    ap.add_argument("--hot")
    ap.add_argument("--from-height", type=int, default=1)
    ap.add_argument("--db-url")
    ap.add_argument("--pw-file")
    ap.add_argument("--tmp", default="/tmp/poc-chain-sign")
    args = ap.parse_args()
    cfg = cfg_of(args.cfg)
    tmp = Path(args.tmp)
    if args.cmd == "ident":
        i = node(cfg).network_identity()
        p = pin().params
        out({"chain_id": i.chain_id, "genesis_hash": i.genesis_hash, "height": i.height, "min_fee": p.min_fee,
             "account_creation_fee": p.account_creation_fee, "max_memo_bytes": p.max_memo_bytes,
             "max_tx_ttl_ms": p.max_tx_ttl_ms, "protocol_version": 2, "addresses": cfg["addresses"]})  # fmt: skip
    elif args.cmd == "newkey":
        out({"address": new_key(cfg, args.name)})
    elif args.cmd == "send":
        tx = send(cfg, args.sender, args.to, args.amount, bytes.fromhex(args.memo), tmp)
        h = wait_executed(node(cfg), tx)
        out({"yap_tx_id": tx, "height": h})
    elif args.cmd == "observe":
        out(observe(cfg, args.tx, args.hot, tmp))
    elif args.cmd == "balance":
        a = node(cfg).account(args.to)
        out({"address": a.address, "balance": a.balance, "nonce": a.nonce, "exists": a.exists, "height": a.height})
    elif args.cmd == "scan":
        out(scan(cfg, args.hot, args.from_height))
    elif args.cmd == "tick":
        tick(cfg, tmp)
        out({"ok": True})
    elif args.cmd == "watch":
        with gw_conn(args) as conn:
            w = Watcher(conn, node(cfg))
            rep = w.run_once()
            out({"from": rep.from_height, "to": rep.to_height, "blocks": len(rep.blocks),
                 "recorded": [o.yap_tx_id for b in rep.blocks for o in b.recorded],
                 "already": [x for b in rep.blocks for x in b.already]})  # fmt: skip
    elif args.cmd == "reconcile":
        with gw_conn(args) as conn:
            r = Reconciler(conn, node(cfg), ReconcileSettings(ingest_wait_s=60, poll_s=0.5, stale_after_ms=600_000))
            run = r.run(Trigger.MANUAL)
        c = run.classification
        out({"run": run.id, "result": c.result.value, "cut_height": c.cut_height, "chain_balance": c.chain_balance,
             "mirror_balance": c.mirror_balance, "explained": [c.explained_low, c.explained_high],
             "causes": [str(x) for x in c.causes], "raised": run.raised})  # fmt: skip
    else:
        sys.exit(f"unknown command {args.cmd}")


if __name__ == "__main__":
    main()
