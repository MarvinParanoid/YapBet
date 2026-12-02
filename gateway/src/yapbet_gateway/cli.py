"""``yapbet-gateway`` console script (M1.1).

check        --config FILE                     start-up check of the own node against the pin
conformance  --localnet-config FILE [--journal F]  CLI-bridge smoke on the pinned localnet (dev wallet only)
serve        --config FILE                     placeholder: there is no production signing service in M1.1
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from dataclasses import asdict
from pathlib import Path

from .cli_bridge import CliBridge, CliBridgeConfig
from .config import DEV_SIGNING_ENV, SigningConfig, check_dev_signing, load_config
from .errors import GatewayError
from .fees import FeePolicy
from .journal import Journal
from .lifecycle import ExpectedNetwork, IntentState, TransferLifecycle, TransferObligation
from .localnet import LocalnetAdapter
from .pin import load_pin
from .startup import startup_check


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


def _serve(args: argparse.Namespace) -> int:
    cfg = load_config(Path(args.config))  # refuses non-test key paths
    if not cfg.signing_enabled:
        print("yapbet-gateway: refusing to start a signing service without explicit dev configuration "
              f'(signing.mode = "dev-test-wallet" and {DEV_SIGNING_ENV}=1)', file=sys.stderr)  # fmt: skip
        return 2
    print("yapbet-gateway: M1.1 has no signing service (the gateway service arrives in M1.2); "
          "use `check` or `conformance`", file=sys.stderr)  # fmt: skip
    return 3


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
    args = p.parse_args(argv)
    try:
        if args.cmd == "check":
            return _check(args)
        if args.cmd == "conformance":
            return _conformance(args)
        return _serve(args)
    except GatewayError as e:
        print(f"yapbet-gateway: {type(e).__name__}: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
