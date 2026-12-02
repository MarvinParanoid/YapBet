"""Independent verification of account receipts (deposit, grant, withdrawal; canonical formats §5.11, §10.10) with
``libs/canonical`` only, for the M1.5 real-chain acceptance scenario (``gateway/tests/integration/test_m15_api_e2e.py``),
which runs in the gateway's environment (no ``yapbet_canonical``): ``python account_receipts_verify.py IN.json OUT.json``.
It imports nothing from ``yapbet`` (the application).

Input (JSON): ``operator_id``, ``chain_id``, ``key_set`` (``getVerificationKeys`` data), ``k_member`` (hex; the
test-generated application secret, used only to derive each member's expected ``account`` value
``HMAC(k_member, "yapbet/v1/acct" ‖ user)``) and ``receipts``: ``[{"type", "user_id", "envelope", "chain_tx"?}]`` where
``chain_tx`` is the YapChain transfer as observed on the own node (deposit and final withdrawal receipts are checked
against it field by field). Every failing check raises; the output lists what was verified.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from yapbet_canonical import KeyTimeline, derive_account
from yapbet_canonical.verify import verify_key_set
from yapbet_canonical.verify.accounts import verify_account_receipt

SCHEMAS = {
    "DEPOSIT": "yapbet.deposit-receipt/1",
    "GRANT": "yapbet.grant-receipt/1",
    "WITHDRAWAL": "yapbet.withdrawal-receipt/1",
}


def verify(inp: dict[str, Any]) -> list[dict[str, Any]]:
    root = inp["key_set"]["record"]["keys"][0]
    tl = KeyTimeline(root["key_id"], root["public_key"], root["activated_at"])
    verify_key_set(inp["key_set"], tl, operator_id=inp["operator_id"])
    key = bytes.fromhex(inp["k_member"])
    out = []
    for r in inp["receipts"]:
        checked = verify_account_receipt(SCHEMAS[r["type"]], r["envelope"], tl, operator_id=inp["operator_id"],
                                         chain_id=inp["chain_id"], account=derive_account(key, r["user_id"]),
                                         chain_tx=r.get("chain_tx"))  # fmt: skip
        out.append({"type": r["type"], "stage": checked.record.get("stage"), "receipt_id": checked.record["receipt_id"],
                    "record_hash": checked.record_hash, "on_chain": checked.on_chain})  # fmt: skip
    return out


def main(argv: list[str]) -> int:
    inp = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    out = verify(inp)
    Path(argv[2]).write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(json.dumps({"ok": True, "receipts": len(out)}))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
