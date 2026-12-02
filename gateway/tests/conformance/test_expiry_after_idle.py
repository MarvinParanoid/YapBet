"""Expiry windows after an idle period on the pinned localnet (real chain only; T-CHAIN-CONF follow-up, M1.5).

Pinned YapChain (CometBFT v0.40.0, BFT time without PBTS; hybrid block production with ``create_empty_blocks_interval``
= the heartbeat): a block's consensus time is the median of the precommit times of its predecessor, i.e. the moment
the predecessor was committed. On an idle chain the latest block is a heartbeat block whose time is the commit time of
the block before it, so the NEXT block's time is about one heartbeat later than ``last_block_time_ms``. CheckTx judges
the window at the latest block's time (YapChain ``Engine::check_tx``), but inclusion (``prepare_proposal``) judges it
at the new block's time. An expiry of ``last_block_time_ms + w`` with ``w`` below the heartbeat can therefore be
admitted and still never execute. The tests derive short windows from a fresh block instead, and a deliberately
expired transaction still ends ``NOT_EXECUTED`` only through a full F3 proof.
"""

from __future__ import annotations

import time
import uuid
from pathlib import Path

import pytest

from tests.conformance.envs import ChainEnv, LocalnetEnv
from yapbet_gateway.lifecycle import IntentState, TransferObligation
from yapbet_gateway.model import NetworkIdentity, SubmitKind

pytestmark = [pytest.mark.localnet, pytest.mark.internal_interface]


def _ob(env: ChainEnv, sender: str, recipient: str, amount: int) -> TransferObligation:
    return TransferObligation(f"ob-{uuid.uuid4().hex[:12]}", env.accounts[sender], sender, recipient, amount, b"")


def _wait_for_heartbeat_block(env: LocalnetEnv) -> NetworkIdentity:
    """Idle until the own node shows a NEW block whose time is at least 0.8 heartbeat behind the wall clock: a
    heartbeat block after an idle interval (only detects the state; every assertion uses consensus times)."""
    hb = env.heartbeat_ms
    deadline = time.monotonic() + 2 * hb / 1000 + 120
    seen = env.adapter.network_identity().height
    while time.monotonic() < deadline:
        ident = env.adapter.network_identity()
        if ident.height > seen:
            if time.time() * 1000 - ident.last_block_time_ms >= 0.8 * hb:
                return ident
            seen = ident.height
        time.sleep(0.5)
    raise AssertionError("no heartbeat block after an idle interval")


@pytest.mark.parametrize("env", ["localnet"], indirect=True)
def test_short_window_after_idle_is_derived_from_a_fresh_block(env: ChainEnv, tmp_path: Path) -> None:
    assert isinstance(env, LocalnetEnv)
    hb = env.heartbeat_ms
    stale = _wait_for_heartbeat_block(env)

    # 1. a deliberately expired transaction: its window ends 1 ms after the stale latest block. CheckTx (judged at
    #    that block's time) admits it, but no block can include it: the next block's time is about a heartbeat later.
    lc = env.lifecycle(tmp_path)
    late = lc.prepare(_ob(env, "dave", env.accounts["bob"], 53), expires_at_ms=stale.last_block_time_ms + 1)
    out = lc.broadcast(late)
    assert out.kind in (SubmitKind.ACCEPTED, SubmitKind.ALREADY_KNOWN), out
    assert lc.proof(late) is None  # no final block past the expiry yet: no proof, whatever the wall clock says

    # 2. the corrected derivation: a fresh block first, then a bounded 300 s window from its time
    fresh = env.fresh_identity(tmp_path)
    nxt = env.adapter.block(stale.height + 1)
    assert nxt is not None
    gap = nxt.time_ms - stale.last_block_time_ms
    print(f"idle: block {stale.height} time {stale.last_block_time_ms}, next block {nxt.height} time {nxt.time_ms} "
          f"(+{gap} ms; heartbeat {hb} ms); fresh block {fresh.height} time {fresh.last_block_time_ms}")  # fmt: skip
    assert gap >= 0.8 * hb  # the hazard is real: `latest + w` with w < 0.8 heartbeat was past at the next block
    expires = fresh.last_block_time_ms + 300_000
    assert expires - fresh.last_block_time_ms <= env.pin.params.max_tx_ttl_ms  # bounded TTL
    a = lc.prepare(_ob(env, "alice", env.accounts["bob"], 59), expires_at_ms=expires)
    assert lc.broadcast(a).kind in (SubmitKind.ACCEPTED, SubmitKind.ALREADY_KNOWN)
    assert env.settle(lc, a) is IntentState.FINAL
    assert a.final_height is not None
    blk = env.adapter.block(a.final_height)
    assert blk is not None and blk.time_ms <= expires

    # 3. the expired one: NOT_EXECUTED only by a full F3 proof (final block past the expiry, nonce unused, the id
    #    never executed), with nothing weakened
    assert env.settle(lc, late) is IntentState.NOT_EXECUTED
    proof = lc.proof(late)
    assert proof is not None
    assert proof.block_time_ms > late.expires_at_ms and proof.sender_nonce <= late.nonce
    assert proof.account_height >= proof.block_height and proof.executed_answer_height >= proof.block_height
    inc = env.adapter.tx_inclusions(late.yap_tx_id)
    assert not inc.executed and not inc.inclusions
    assert not env.adapter.executed(env.accounts["dave"], late.nonce).exists
