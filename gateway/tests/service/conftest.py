from __future__ import annotations

import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from tests.pgharness import GatewayTestDb
from tests.service.harness import (
    YAP,
    Backend,
    ChainWatcher,
    Seeded,
    ServiceParts,
    create_user,
    fake_world_chain,
    fund_member,
    random_address,
    seed,
    verify_address,
)
from yapbet_gateway.fake_chain import FakeChain
from yapbet_gateway.lifecycle import ExpectedNetwork
from yapbet_gateway.pin import YapChainPin
from yapbet_gateway.service import failpoints
from yapbet_gateway.service.engine import GatewayService
from yapbet_gateway.testing.fake_signer import FakeSigner


@dataclass
class FakeWorld:
    db: GatewayTestDb
    pin: YapChainPin
    chain: FakeChain
    signer: FakeSigner
    seeded: Seeded
    backend: Backend
    watcher: ChainWatcher
    member: uuid.UUID
    staff: uuid.UUID
    address: str
    address_id: str
    tmp: Path
    services: list[GatewayService] = field(default_factory=list)

    @property
    def hot(self) -> str:
        return self.seeded.hot

    def parts(self, **over: Any) -> ServiceParts:
        base: dict[str, Any] = {
            "db": self.db, "adapter": self.chain, "signer": self.signer, "journal_path": self.tmp / "journal.jsonl",
            "workdir": self.tmp / "signing-tmp",
            "expected": ExpectedNetwork(self.chain.chain_id, self.chain.genesis_hash),
            "pin": self.pin, "hot_key": "hot",
        }  # fmt: skip
        base.update(over)
        return ServiceParts(**base)

    def service(self, **over: Any) -> GatewayService:
        svc = self.parts(**over).build()
        self.services.append(svc)
        return svc

    def withdrawal(self, gross: int = 10 * YAP, *, exists: bool = True, approve: bool = True, **kw: Any) -> str:
        w = self.backend.request(self.member, self.address_id, gross, exists=exists, **kw)
        if approve:
            self.backend.approve(w["id"])
        return str(w["id"])

    def new_address(self, *, on_chain: bool) -> tuple[str, str]:
        addr = random_address()
        if on_chain:
            self.chain.fund(addr, 1)
        aid = self.backend.one("register_address", user_id=str(self.member), address=addr)["address_id"]
        return addr, str(aid)


@pytest.fixture
def fw(gateway_db: GatewayTestDb, pin: YapChainPin, tmp_path: Path) -> Iterator[FakeWorld]:
    signer = FakeSigner(pin.address_hrp, ["hot", "cold", "mallory"])
    chain = fake_world_chain(pin, signer, {"hot": 10_000 * YAP, "cold": 10_000 * YAP})
    s = seed(gateway_db, genesis_hash=chain.genesis_hash, hot=signer.address("hot"), cold=signer.address("cold"),
             params=pin.params)  # fmt: skip
    member = create_user(s)
    staff = create_user(s, staff=True)
    txid = fund_member(s, member, 100 * YAP)
    backend = Backend(gateway_db)
    address = random_address()
    chain.fund(address, 1)  # the recipient exists on chain (no account-creation surcharge)
    aid = str(backend.one("register_address", user_id=str(member), address=address)["address_id"])
    verify_address(s, aid, txid)
    world = FakeWorld(gateway_db, pin, chain, signer, s, backend, ChainWatcher(gateway_db, chain), member, staff,
                      address, aid, tmp_path)  # fmt: skip
    try:
        yield world
    finally:
        failpoints.clear()
        for svc in world.services:
            svc.conn.close()
