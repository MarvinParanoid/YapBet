"""Stream C's ledger vectors replayed through chain_ingest and the suspense API on PostgreSQL (M1.2 contract §11):
LED-01…LED-04 (deposit and funding steps) and LED-24, compared posting by posting and entry by entry, with the
balances after each step and the ledger side of the reconciliation fields (mirror = Q20)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from tests.support import factories as f
from tests.transfers.deposits.conftest import (
    FAUCET,
    World,
    gateway_attempt,
    gateway_execute,
    gateway_prove_not_executed,
)
from yapbet.errors import InvalidState
from yapbet.ledger.accounts import mirror_at
from yapbet.transfers.deposits import suspense

pytestmark = pytest.mark.db
VECTORS = Path(__file__).resolve().parents[4] / "docs" / "spec" / "vectors" / "economics" / "ledger-flows.json"
ACCOUNTS = {
    "chain_reserve": "CHAIN_RESERVE",
    "suspense_deposit": "SUSPENSE_DEPOSIT",
    "network_fees": "NETWORK_FEES",
    "operator_fees": "OPERATOR_FEES",
    "operator_equity": "OPERATOR_EQUITY",
    "operator_equity:grant_budget": "GRANT_BUDGET",
}


def _case(cid: str) -> list[dict[str, Any]]:
    data = json.loads(VECTORS.read_text(encoding="utf-8"))
    return next(c for c in data["cases"] if c["id"] == cid)["steps"]


class Replay:
    def __init__(self, world: World) -> None:
        self.w = world
        self.tx: dict[str, bytes] = {}
        self.users: dict[str, UUID] = {}
        self.wallets = {"wallet": f.tyap_address(), "unknown-wallet": f.tyap_address(), "faucet": FAUCET}

    def user(self, name: str) -> UUID:
        if name not in self.users:
            self.users[name] = self.w.user()
        return self.users[name]

    def arrive(self, chain: dict[str, Any], memo: bytes) -> None:
        self.tx[chain["tx"]] = self.w.arrive(chain["amount"], memo=memo, sender=self.wallets[chain["from"]])

    def account(self, name: str) -> str:
        if name.startswith("member:"):
            return f"MEMBER:{self.user(name.split(':', 1)[1])}"
        return ACCOUNTS[name]

    def check(self, step: dict[str, Any]) -> None:
        for p in step["postings"]:
            key = p["key"]
            for name, hexid in ((n, t.hex()) for n, t in self.tx.items()):
                key = key.replace(f":{name}", f":{hexid}")
            assert self.w.scalar("SELECT kind FROM posting WHERE idempotency_key = %s", key) == p["kind"], step["title"]
            assert self.w.entries(key) == {self.account(e["account"]): e["amount"] for e in p["entries"]}, step["title"]
        for name, value in step["balances_after"].items():
            kind = self.account(name)
            if kind.startswith("MEMBER:"):
                got = self.w.balance("MEMBER", UUID(kind.split(":", 1)[1]))
            else:
                got = self.w.balance(kind)
            assert got == value, (step["title"], name)
        with self.w.pool.connection() as conn:
            assert mirror_at(conn, 10**9) == step["reserve_after"]["mirror"], step["title"]


def test_led01_deposit_with_code_once(world: World) -> None:
    r, s = Replay(world), _case("LED-01")
    r.check(s[0])
    r.arrive(s[1]["chain"][0], world.code(r.user("alice")).encode())
    world.ingest()
    r.check(s[1])
    world.ingest()  # the second observation: nothing
    r.check(s[2])


def test_led02_suspense_then_attribution_once(world: World) -> None:
    r, s = Replay(world), _case("LED-02")
    r.arrive(s[0]["chain"][0], b"")
    world.ingest()
    r.check(s[0])
    did = world.deposit(r.tx["tx-s1"])[0]  # type: ignore[index]
    suspense.attribute(world.pool, did, user_id=r.user("bob"), staff_user_id=world.operator)
    r.check(s[1])
    with pytest.raises(InvalidState):
        suspense.attribute(world.pool, did, user_id=r.user("bob"), staff_user_id=world.operator)
    r.check(s[2])


def test_led03_return_with_fee_and_dust(world: World) -> None:
    r, s = Replay(world), _case("LED-03")
    for c in s[0]["chain"]:
        r.arrive(c, b"")
    world.ingest()
    r.check(s[0])
    big = world.deposit(r.tx["tx-s2"])[0]  # type: ignore[index]
    dust = world.deposit(r.tx["tx-s3"])[0]  # type: ignore[index]
    oid = suspense.request_return(world.pool, big, staff_user_id=world.operator)
    with pytest.raises(InvalidState):
        suspense.request_return(world.pool, dust, staff_user_id=world.operator)
    intent, ret = gateway_attempt(world, oid)
    r.check(s[1])
    gateway_execute(world, intent, ret)
    world.ingest()
    r.tx["tx-r2"] = ret
    r.check(s[2])


def test_led04_funding_steps(world: World) -> None:
    r, s = Replay(world), _case("LED-04")
    memos = {"tx-fund-grants": b"yapbet-grant-budget", "tx-fund-fees": b"yapbet-fee-float", "tx-fx": b"unknown"}
    for step in s[:2]:
        for c in step["chain"]:
            r.arrive(c, memos[c["tx"]])
        world.ingest()
        r.check(step)


def test_led24_return_cancelled_pending_proof_then_attributed(world: World) -> None:
    r, s = Replay(world), _case("LED-24")
    r.arrive(s[0]["chain"][0], b"")
    world.ingest()
    r.check(s[0])
    did = world.deposit(r.tx["tx-s4"])[0]  # type: ignore[index]
    oid = suspense.request_return(world.pool, did, staff_user_id=world.operator)
    intent, _ = gateway_attempt(world, oid)
    assert suspense.cancel_return(world.pool, did, staff_user_id=world.operator).value == "CANCEL_REQUESTED"
    with pytest.raises(InvalidState):
        suspense.attribute(world.pool, did, user_id=r.user("bob"), staff_user_id=world.operator)
    r.check(s[1])
    gateway_prove_not_executed(world, intent)
    world.ingest()
    suspense.attribute(world.pool, did, user_id=r.user("bob"), staff_user_id=world.operator)
    r.check(s[2])
