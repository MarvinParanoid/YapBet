"""C1 model rules and fault injection that the conformance suite does not reach directly."""

from __future__ import annotations

from pathlib import Path

import pytest

from yapbet_gateway.fake_chain import FakeChain
from yapbet_gateway.model import CODE_BY_NAME, SubmitKind
from yapbet_gateway.pin import YapChainPin
from yapbet_gateway.signing import SignRequest
from yapbet_gateway.testing.fake_signer import FakeSigner


@pytest.fixture
def setup(pin: YapChainPin) -> tuple[FakeChain, FakeSigner]:
    s = FakeSigner(pin.address_hrp, ["alice", "bob"])
    c = FakeChain("yapbet-fake-1", pin.params, pin.address_hrp, {s.address("alice"): 10**12})
    return c, s


def _tx(c: FakeChain, s: FakeSigner, tmp: Path, **kw: object) -> bytes:
    f: dict[str, object] = {"key_name": "alice", "sender": s.address("alice"), "recipient": s.address("bob"),
                            "amount": 5, "fee": 1_001_000, "nonce": 0, "memo": b"", "chain_id": c.chain_id,
                            "expires_at_ms": c.last_block_time_ms + 60_000}  # fmt: skip
    f.update(kw)
    return s.sign_transfer(SignRequest(**f), tmp).tx_bytes  # type: ignore[arg-type]


def test_not_real(setup: tuple[FakeChain, FakeSigner]) -> None:
    c, _ = setup
    assert c.is_real is False
    assert c.name == "fake"


def test_duplicate_delivery_executes_once(setup: tuple[FakeChain, FakeSigner], tmp_path: Path) -> None:
    c, s = setup
    c.faults.duplicate_delivery = True
    tx = _tx(c, s, tmp_path)
    assert c.submit(tx).kind is SubmitKind.ACCEPTED
    assert c.submit(tx).kind is SubmitKind.ALREADY_KNOWN
    assert len(c.mempool()) == 1
    blk = c.produce_block()
    assert blk is not None
    assert len(blk.txs) == 1
    assert c.account(s.address("alice")).nonce == 1


def test_stall_and_heartbeat(setup: tuple[FakeChain, FakeSigner], tmp_path: Path) -> None:
    c, s = setup
    c.faults.stalled = True
    c.submit(_tx(c, s, tmp_path))
    assert c.produce_block() is None
    assert c.heartbeat() is None
    c.faults.stalled = False
    t0 = c.last_block_time_ms
    blk = c.heartbeat()
    assert blk is not None
    assert blk.time_ms == t0 + c.heartbeat_ms
    # the transaction waited in the mempool, but the heartbeat block is after its expiry: dropped, not executed
    assert blk.txs == ()
    assert c.mempool() == []  # recheck evicted it
    assert c.account(s.address("alice")).nonce == 0


def test_window_opens_later(setup: tuple[FakeChain, FakeSigner], tmp_path: Path) -> None:
    c, s = setup
    ttl = c.chain_params.max_tx_ttl_ms
    tx = _tx(c, s, tmp_path, expires_at_ms=c.last_block_time_ms + ttl + 5000)
    early = c.submit(tx)
    assert early.kind is SubmitKind.REJECTED
    assert early.code == CODE_BY_NAME["ERR_TTL_TOO_LONG"]
    c.produce_block(advance_ms=6000)
    assert c.submit(tx).kind is SubmitKind.ACCEPTED
    c.produce_block()
    assert c.executed(s.address("alice"), 0).exists


def test_checktx_clock_ahead_rejects_before_consensus_time(setup: tuple[FakeChain, FakeSigner], tmp_path: Path) -> None:
    c, s = setup
    expires = c.last_block_time_ms + 2000
    tx = _tx(c, s, tmp_path, expires_at_ms=expires)
    c.faults.checktx_clock_ahead_ms = 3000
    out = c.submit(tx)
    assert out.kind is SubmitKind.REJECTED
    assert out.code_name == "ERR_EXPIRED"
    assert c.network_identity().last_block_time_ms <= expires  # no final block past the expiry exists


def test_lost_response_and_restart(setup: tuple[FakeChain, FakeSigner], tmp_path: Path) -> None:
    c, s = setup
    tx = _tx(c, s, tmp_path)
    c.faults.drop_responses = 1
    assert c.submit(tx).kind is SubmitKind.UNKNOWN
    assert len(c.mempool()) == 1  # it did arrive
    c.restart(lose_mempool=True)
    assert c.mempool() == []
    assert c.submit(tx).kind is SubmitKind.ACCEPTED  # identical bytes again
    c.produce_block()
    assert c.tx_inclusions(c.block(c.height).txs[0].ids.yap_tx_id).executed  # type: ignore[union-attr]
    # after a restart the CometBFT cache is empty: a resend of executed bytes is a CheckTx ERR_NONCE
    c.restart()
    again = c.submit(tx)
    assert again.kind is SubmitKind.REJECTED
    assert again.code_name == "ERR_NONCE"


def test_refused_connection(setup: tuple[FakeChain, FakeSigner], tmp_path: Path) -> None:
    c, s = setup
    c.faults.refuse_connections = True
    assert c.submit(_tx(c, s, tmp_path)).kind is SubmitKind.DEFINITELY_NOT_SENT
    assert c.submissions == 0


def test_signature_is_checked(setup: tuple[FakeChain, FakeSigner], tmp_path: Path) -> None:
    c, s = setup
    tx = bytearray(_tx(c, s, tmp_path))
    tx[-1] ^= 1
    out = c.submit(bytes(tx))
    assert out.code_name == "ERR_SIGNATURE"
