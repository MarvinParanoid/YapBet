"""A gateway service process for crash tests: ``python -m tests.service.child '<json>'`` (see harness.run_child).

Runs ``startup()`` and N ticks against the fake chain hosted by the test process; failpoints come from
``YAPBET_GATEWAY_FAILPOINTS`` (``…=kill`` ends it with SIGKILL at that point)."""

from __future__ import annotations

import json
import sys
from dataclasses import asdict
from pathlib import Path

from tests.service.harness import RemoteChain
from yapbet_gateway import db as gwdb
from yapbet_gateway.fees import FeePolicy
from yapbet_gateway.journal import Journal
from yapbet_gateway.lifecycle import ExpectedNetwork
from yapbet_gateway.pin import load_pin
from yapbet_gateway.service import failpoints
from yapbet_gateway.service.engine import GatewayService
from yapbet_gateway.signing import AdapterBroadcaster
from yapbet_gateway.testing.fake_signer import FakeSigner


def main() -> int:
    cfg = json.loads(sys.argv[1])
    failpoints.configure_from_env()
    pin = load_pin()
    chain = RemoteChain((cfg["address"][0], int(cfg["address"][1])), bytes.fromhex(cfg["authkey"]))
    svc = GatewayService(
        conn=gwdb.connect(gwdb.DatabaseConfig(cfg["db_url"], Path(cfg["db_password_file"]))),
        adapter=chain,
        signer=FakeSigner(pin.address_hrp, ["hot", "cold", "mallory"]),
        broadcaster=AdapterBroadcaster(chain),
        journal=Journal(Path(cfg["journal"]), cut_torn_tail=True),
        pin_params=pin.params,
        expected=ExpectedNetwork("yapbet-localnet-1", cfg["genesis_hash"]),
        fee_policy=FeePolicy.from_params(pin.params),
        hrp=pin.address_hrp,
        workdir=Path(cfg["workdir"]),
        hot_key_name="hot",
        ttl_ms=int(cfg["ttl_ms"]),
        rebroadcast_s=0.0,
    )
    svc.startup()
    reports = [asdict(svc.tick()) for _ in range(int(cfg["ticks"]))]
    print(json.dumps({"reports": reports, "halted": svc.halted}))
    svc.conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
