"""Deployment bootstrap of the network and the reserve set (yapbet.transfers.chain_setup, owner role)."""

from __future__ import annotations

import secrets

import psycopg
import pytest

from tests.support import factories as f
from tests.support.testdb import TestDatabase
from yapbet.errors import InvalidState, ValidationFailed
from yapbet.transfers.chain_setup import NetworkSpec, register_network, register_reserve_address, retire_reserve_address

pytestmark = pytest.mark.db


def _spec(genesis: bytes, **kw: object) -> NetworkSpec:
    base: dict[str, object] = {"chain_id": "yapbet-localnet-1", "genesis_hash": genesis, "protocol_version": 2,
                               "min_fee": 1000, "account_creation_fee": 1_000_000, "max_memo_bytes": 128,
                               "max_tx_ttl_ms": 3_600_000, "second_node_threshold": 10**12, "start_height": 42}  # fmt: skip
    base.update(kw)
    return NetworkSpec(**base)  # type: ignore[arg-type]


def test_network_and_reserve_bootstrap_is_idempotent_and_immutable(db: TestDatabase) -> None:
    genesis = secrets.token_bytes(32)
    hot, cold = f.tyap_address(), f.tyap_address()
    with db.owner() as owner:
        assert register_network(owner, _spec(genesis)) is True
        assert register_network(owner, _spec(genesis)) is False
        with pytest.raises(InvalidState):
            register_network(owner, _spec(secrets.token_bytes(32)))
        row = owner.execute("SELECT cursor_height, gateway_fee_ceiling FROM yapbet.chain_network").fetchone()
        assert row == (42, 1_001_000)
        assert register_reserve_address(owner, hot, "HOT", nonce_baseline=3) is True
        assert register_reserve_address(owner, hot, "HOT", nonce_baseline=3) is False
        with pytest.raises(InvalidState):
            register_reserve_address(owner, hot, "COLD")
        register_reserve_address(owner, cold, "COLD")
        assert owner.execute(
            "SELECT nonce_baseline, next_nonce FROM yapbet.reserve_address WHERE address = %s", (hot,)
        ).fetchone() == (3, 3)
        with pytest.raises(psycopg.errors.UniqueViolation):  # one active address per role
            register_reserve_address(owner, f.tyap_address(), "HOT")
        retire_reserve_address(owner, hot)
        assert register_reserve_address(owner, f.tyap_address(), "HOT") is True
    with pytest.raises(ValidationFailed):
        register_reserve_address(None, "not-an-address", "HOT")  # type: ignore[arg-type]
    with pytest.raises(ValidationFailed):
        register_network(None, _spec(b"short"))  # type: ignore[arg-type]
