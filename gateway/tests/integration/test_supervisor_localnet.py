"""``yapbet-gateway serve`` started while its own node is DOWN, on the REAL pinned localnet (C2; M1.3 integration
contracts §11.4 item 2): the process keeps running, reports not ready, signs/broadcasts/records nothing and retries
with backoff; once the own node is back it passes the start-up check, becomes ready and processes the waiting
withdrawal (executed once).

Reuses the M1.2 integrated harness (``test_m12_e2e.py``: deployment bootstrap, real worker and gateway processes, node
control). The fake-chain and process-level variants (no localnet) are ``tests/service/test_supervisor.py``.
"""

from __future__ import annotations

import json
import signal
import subprocess
import uuid
from pathlib import Path
from typing import Any

import pytest

from tests.integration.test_m12_e2e import E2E, GATEWAY_BIN, YAP, bootstrap, wait
from tests.integration.test_m12_e2e import e2e as e2e  # noqa: PLC0414 - the fixture

pytestmark = [pytest.mark.db, pytest.mark.localnet, pytest.mark.internal_interface, pytest.mark.slow_localnet]


def _ready(path: Path) -> dict[str, Any]:
    try:
        data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return {}
    return data


def test_gateway_waits_for_its_own_node_then_starts_and_processes(e2e: E2E) -> None:
    w = e2e
    bootstrap(w)
    member = w.people["member"]
    own = w.cfg["own_node"]
    w.start_worker()
    w.start_gateway()
    # a member balance and a verified address: bob's own wallet deposits with the member's code
    bob_aid = str(w.wd({"op": "register_address", "user_id": member, "address": w.addr["bob"]})[0]["address_id"])
    dep = w.send("bob", w.hot, 20 * YAP, memo=w.people["code"])
    w.executed(dep)
    wait(lambda: w.q("SELECT status FROM deposit WHERE yap_tx_id = %s", bytes.fromhex(dep)) == [("CREDITED",)], 120,
         "bob's deposit credited")  # fmt: skip
    wait(lambda: w.one("SELECT status FROM withdrawal_address WHERE id = %s", uuid.UUID(bob_aid)) == "VERIFIED", 60,
         "bob's address verified")  # fmt: skip
    w.stop_gateway()

    # the own node stops; the gateway is started anyway (a supervisor would do the same)
    w.nodes("stop", own)
    ready = w.tmp / "run" / "gateway-ready.json"
    toml = w.gw_toml()
    extra = f'[service]\nready_file = "{ready}"\nstartup_backoff_max_seconds = 4\n'
    toml.write_text(toml.read_text(encoding="utf-8").replace("[service]\n", extra, 1), encoding="utf-8")
    log = w.tmp / "gateway-supervised.log"
    out = w.tmp / "gateway-supervised.out"
    with log.open("ab") as err_f, out.open("ab") as out_f:
        argv = [str(GATEWAY_BIN / "yapbet-gateway"), "serve", "--config", str(toml)]
        gw = subprocess.Popen(argv, env=w.gateway_env(), stdout=out_f, stderr=err_f)
    try:
        wid = w.withdrawal(5 * YAP, bob_aid)  # the worker approves it: an obligation the gateway could sign
        wait(lambda: w.q("SELECT 1 FROM chain_obligation WHERE withdrawal_id = %s", uuid.UUID(wid)), 60,
             "the obligation")  # fmt: skip
        wait(lambda: _ready(ready).get("attempt", 0) >= 4, 120, "four start-up attempts while the own node is down")
        state = _ready(ready)
        assert gw.poll() is None, "the gateway exited instead of waiting"
        assert state["ready"] is False and state["phase"] in ("waiting", "starting"), state
        journal = w.tmp / "journal.jsonl"
        journaled_before = journal.read_text(encoding="utf-8") if journal.exists() else ""
        down = {
            "ready_file": state,
            "intents_for_withdrawal": w.q("""SELECT count(*) FROM chain_intent i JOIN chain_obligation o
                                              ON o.id = i.obligation_id WHERE o.withdrawal_id = %s""", uuid.UUID(wid)),
            "withdrawal_status": w.withdrawal_row(wid)[0],
        }  # fmt: skip
        assert down["intents_for_withdrawal"] == [(0,)] and down["withdrawal_status"] == "APPROVED", down

        w.nodes("start", own)
        w.localnet("wait", "--dir", w.cfg["dir"], "--timeout", "180")
        wait(lambda: _ready(ready).get("ready") is True, 120, "the gateway ready after the own node returned")
        w.wait_status(wid, "FINAL", 180)
        attempts = w.attempts(wid)
        assert len(attempts) == 1
        facts = w.final_facts(wid)
        journal_after = journal.read_text(encoding="utf-8")
        assert attempts[0]["yap_tx_id"] in journal_after and attempts[0]["yap_tx_id"] not in journaled_before
    finally:
        if gw.poll() is None:
            gw.send_signal(signal.SIGTERM)
        rc = gw.wait(timeout=60)
    assert rc == 0
    lines = [json.loads(x) for x in out.read_text(encoding="utf-8").splitlines() if x.startswith("{")]
    waiting = [x for x in lines if x.get("phase") == "waiting"]
    ticks = [x for x in lines if "tick" in x]
    assert len(waiting) >= 4 and all(x["ready"] is False and x["error_type"] == "ChainUnavailable" for x in waiting)
    assert [x["retry_in_s"] for x in waiting[:4]] == [1, 2, 4, 4]
    assert ticks and ticks[0]["ready"] is True and lines.index(waiting[-1]) < lines.index(ticks[0])
    assert _ready(ready)["phase"] == "stopped" and _ready(ready)["ready"] is False
    w.evidence["supervisor_own_node_down_at_start"] = {
        "while_down": down,
        "retries": [{"attempt": x["attempt"], "retry_in_s": x["retry_in_s"]} for x in waiting],
        "first_tick": {k: ticks[0][k] for k in ("tick", "ready")},
        "final": facts,
        "exit_rc": rc,
    }
