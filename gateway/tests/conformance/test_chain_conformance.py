"""T-CHAIN-CONF: one suite, run against C1 (FakeChain) and C2 (the pinned localnet).

A pass on ``[fake]`` is a pass of the model only; real-chain conformance is the ``[localnet]`` column.
"""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest

from tests.conformance.envs import ChainEnv, CountingSigner, LocalnetEnv, RecordingBroadcaster
from yapbet_gateway.errors import (
    BroadcastRefused,
    FeeRejected,
    NetworkMismatch,
    ObligationRejected,
    SenderHalted,
    SignedTxMismatch,
)
from yapbet_gateway.lifecycle import ExpectedNetwork, IntentState, TransferObligation
from yapbet_gateway.model import CODE_BY_NAME, SubmitKind
from yapbet_gateway.signing import SignedArtifact, Signer, SignRequest
from yapbet_gateway.startup import startup_check


def ob(env: ChainEnv, sender: str, recipient: str, amount: int, memo: bytes = b"") -> TransferObligation:
    return TransferObligation(f"ob-{uuid.uuid4().hex[:12]}", env.accounts[sender], sender, recipient, amount, memo)


# ---------------------------------------------------------------- identity, parameters, start-up


def test_identity_and_params_match_the_pin(env: ChainEnv) -> None:
    ident = env.adapter.network_identity()
    assert ident.chain_id == env.chain_id
    assert len(ident.genesis_hash) == 64 and ident.genesis_hash == env.genesis_hash
    assert ident.height >= 1 and ident.last_block_time_ms > 1_700_000_000_000
    assert env.adapter.params() == env.pin.params  # the same pin file drives C1 and C2
    node_network = env.adapter.node_network() if isinstance(env, LocalnetEnv) else None
    binaries = (
        env.bridge.image_binaries_sha256(list(env.pin.yapchain_image.binaries_sha256))
        if isinstance(env, LocalnetEnv)
        else None
    )
    rep = startup_check(env.adapter, env.expected, env.pin, image_binaries=binaries, node_network=node_network)
    assert rep.real_chain is (env.kind == "localnet")
    assert rep.params_match_pin


@pytest.mark.parametrize("which", ["chain_id", "genesis_hash"])
def test_wrong_network_refused_before_signing(env: ChainEnv, tmp_path: Path, which: str) -> None:
    signer = CountingSigner(env.signer())
    wrong = ExpectedNetwork(
        "yapbet-other-1" if which == "chain_id" else env.chain_id,
        "00" * 32 if which == "genesis_hash" else env.genesis_hash,
    )
    lc = env.lifecycle(tmp_path, signer=signer, expected=wrong)
    with pytest.raises(NetworkMismatch):
        lc.prepare(ob(env, "alice", env.accounts["bob"], 1000))
    with pytest.raises(NetworkMismatch):
        startup_check(env.adapter, wrong, env.pin)
    assert signer.calls == 0
    assert not lc.journal.path.exists()


def test_bytes_for_another_network_are_not_accepted(env: ChainEnv, tmp_path: Path) -> None:
    tx = env.raw_sign(tmp_path, chain_id="yapbet-other-1")
    out = env.adapter.submit(tx)
    assert out.kind is SubmitKind.REJECTED and out.code == CODE_BY_NAME["ERR_CHAIN_ID"]
    if isinstance(env, LocalnetEnv):
        # the CLI refuses to send bytes signed for another chain than expected: exit 10, nothing sent
        sent = env.bridge.send(tx)
        assert sent.kind is SubmitKind.DEFINITELY_NOT_SENT and sent.chain_mismatch
        good = env.raw_sign(tmp_path)
        other = env.bridge.send_to(good, env.own_rpc, chain_id="yapbet-other-1")
        assert other.kind is SubmitKind.DEFINITELY_NOT_SENT and other.chain_mismatch


# ---------------------------------------------------------------- signing, persistence, send, execution


def test_offline_signing_send_and_execution(env: ChainEnv, tmp_path: Path) -> None:
    """Explicit nonce/fee/expiry; bytes journaled (fsync) before the first broadcast; executed and verified.

    The 300 s window is derived from a FRESH block (``fresh_identity``), not from whatever the latest block is: after
    an idle period the latest block time can be about one heartbeat (5 min) older than the next block's consensus
    time, and ``latest + 300 s`` would then already be in the past at inclusion (pinned interface F3)."""
    a_addr, b_addr = env.accounts["alice"], env.accounts["bob"]
    ident = env.fresh_identity(tmp_path)  # before the balances: the localnet tick moves 1 yip carol → bob
    before_a, before_b = env.adapter.account(a_addr), env.adapter.account(b_addr)
    lc = env.lifecycle(tmp_path)
    rec = RecordingBroadcaster(env.broadcaster(), lc.journal)
    lc.broadcaster = rec
    nonce = before_a.nonce
    expires = ident.last_block_time_ms + 300_000
    a = lc.prepare(ob(env, "alice", b_addr, 12_345, b"yapbet conformance"), nonce=nonce, fee=env.pin.params.min_fee,
                   expires_at_ms=expires)  # fmt: skip
    assert (a.nonce, a.fee, a.expires_at_ms) == (nonce, env.pin.params.min_fee, expires)
    assert a.state is IntentState.SIGNED and not a.creates_account
    assert len(a.yap_tx_id) == 64 and len(a.cometbft_tx_hash) == 64 and a.yap_tx_id != a.cometbft_tx_hash
    assert not list((tmp_path / "work").iterdir())  # transient signed file removed; the journal holds the bytes
    if isinstance(env, LocalnetEnv):
        argv = env.bridge.calls[-1]
        assert "--network" in argv and argv[argv.index("--network") + 1] == "none"  # signed offline
        for flag in ("--nonce", "--fee", "--expires", "--chain-id", "--memo", "--out", "--yes"):
            assert flag in argv
    out = lc.broadcast(a)
    assert out.kind in (SubmitKind.ACCEPTED, SubmitKind.ALREADY_KNOWN)
    assert rec.sent == [a.tx_bytes] and rec.journaled_at_send == [True]
    assert env.settle(lc, a) is IntentState.FINAL
    ex = env.adapter.executed(a_addr, nonce)
    assert ex.exists and ex.yap_tx_id == a.yap_tx_id and ex.height == a.final_height
    inc = env.adapter.tx_inclusions(a.yap_tx_id)
    assert inc.executed and [i.code for i in inc.inclusions] == [0]
    comet = env.adapter.tx_by_cometbft_hash(a.cometbft_tx_hash)
    assert comet is not None and comet.height == a.final_height and comet.code == 0
    assert a.final_height is not None
    blk = env.adapter.block(a.final_height)
    assert blk is not None
    ours = [t for t in blk.txs if t.ids.yap_tx_id == a.yap_tx_id]
    assert len(ours) == 1 and ours[0].tx_bytes == a.tx_bytes and ours[0].code == 0
    assert ours[0].ids.cometbft_tx_hash == a.cometbft_tx_hash
    after_a, after_b = env.adapter.account(a_addr), env.adapter.account(b_addr)
    assert after_a.nonce == nonce + 1
    assert after_a.balance == before_a.balance - 12_345 - env.pin.params.min_fee
    assert after_b.balance == before_b.balance + 12_345
    assert after_a.height >= a.final_height


def test_account_queries(env: ChainEnv) -> None:
    s = env.adapter.account(env.accounts["alice"])
    assert s.exists and s.balance > 0 and s.nonce >= 0 and s.height >= 1
    fresh = env.adapter.account(env.fresh_address())
    assert (fresh.exists, fresh.balance, fresh.nonce) == (False, 0, 0)


def test_lookup_by_both_identifiers_r6a(env: ChainEnv, tmp_path: Path) -> None:
    """R-6 (a): CometBFT lookups key on cometbft_tx_hash, YapChain lookups on yap_tx_id; never interchanged."""
    lc = env.lifecycle(tmp_path)
    a = lc.prepare(ob(env, "alice", env.accounts["bob"], 1))
    lc.broadcast(a)
    assert env.settle(lc, a) is IntentState.FINAL
    assert env.adapter.tx_by_cometbft_hash(a.cometbft_tx_hash) is not None
    assert env.adapter.tx_by_cometbft_hash(a.ids.cometbft_tx_hash_upper) is not None  # case-insensitive
    assert env.adapter.tx_by_cometbft_hash(a.yap_tx_id) is None  # the YapChain id is not a CometBFT hash
    assert env.adapter.tx_inclusions(a.yap_tx_id).executed
    wrong = env.adapter.tx_inclusions(a.cometbft_tx_hash)
    assert not wrong.executed and not wrong.inclusions
    if isinstance(env, LocalnetEnv):
        by_id = env.bridge.network_tx(a.yap_tx_id)
        by_hash = env.bridge.network_tx(a.ids.cometbft_tx_hash_upper)
        wait_id = env.bridge.network_wait(a.yap_tx_id, timeout_s=2)
        print(f"R-6a: `network tx <yap_tx_id>` exit {by_id.exit_code}; `network wait <yap_tx_id>` exit "
              f"{wait_id.exit_code}; `network tx <cometbft_tx_hash>` exit {by_hash.exit_code} "
              f"status {by_hash.json.get('status')}")  # fmt: skip
        assert by_id.exit_code in (7, 8) and by_id.json.get("status") != "finalized"
        assert wait_id.exit_code in (7, 8) and wait_id.json.get("status") != "finalized"
        assert by_hash.exit_code == 0 and by_hash.json["status"] == "finalized"
        assert int(by_hash.json["height"]) == a.final_height
        assert by_hash.json["tx_id"] == a.yap_tx_id  # the CLI reports both: they agree with our derivation


def test_identical_byte_resubmission_is_safe(env: ChainEnv, tmp_path: Path) -> None:
    lc = env.lifecycle(tmp_path)
    rec = RecordingBroadcaster(env.broadcaster())
    lc.broadcaster = rec
    before = env.adapter.account(env.accounts["alice"])
    a = lc.prepare(ob(env, "alice", env.accounts["bob"], 7))
    first = lc.broadcast(a)
    second = lc.broadcast(a)  # while pending (or just executed)
    assert first.kind is SubmitKind.ACCEPTED
    assert second.kind in (SubmitKind.ALREADY_KNOWN, SubmitKind.REJECTED, SubmitKind.UNKNOWN)
    assert env.settle(lc, a) is IntentState.FINAL
    with pytest.raises(BroadcastRefused):
        lc.broadcast(a)  # FINAL: the lifecycle does not send again
    third = env.broadcaster().send(a.tx_bytes)  # an operator resending the stored file after execution
    assert third.kind in (SubmitKind.ALREADY_KNOWN, SubmitKind.REJECTED)
    assert third.kind is not SubmitKind.ACCEPTED
    assert all(b == a.tx_bytes for b in rec.sent)
    inc = env.adapter.tx_inclusions(a.yap_tx_id)
    assert [i.code for i in inc.inclusions] == [0]
    after = env.adapter.account(env.accounts["alice"])
    assert after.nonce == before.nonce + 1
    assert after.balance == before.balance - 7 - env.pin.params.min_fee


# ---------------------------------------------------------------- fees (R-3, R-6 b) and account creation (F11)


@pytest.mark.parametrize("fee_kind", ["above_ceiling", "not_policy", "creation_on_existing", "far_above"])
def test_excessive_fee_rejected_before_signing_r6b(env: ChainEnv, tmp_path: Path, fee_kind: str) -> None:
    p = env.pin.params
    fee = {
        "above_ceiling": env.policy.ceiling + 1,
        "not_policy": p.min_fee + 1,
        "creation_on_existing": p.min_fee + p.account_creation_fee,
        "far_above": 200_000,
    }[fee_kind]
    signer = CountingSigner(env.signer())
    lc = env.lifecycle(tmp_path, signer=signer)
    with pytest.raises(FeeRejected):
        lc.prepare(ob(env, "alice", env.accounts["bob"], 1000), fee=fee)
    assert signer.calls == 0
    assert not lc.journal.path.exists()
    assert not list((tmp_path / "work").iterdir())


def test_yapchain_itself_signs_and_accepts_any_fee_f10(env: ChainEnv, tmp_path: Path) -> None:
    """R-6 (b) upstream half: offline signing and send accept 0.2 YAP (> the CLI's 0.1 YAP --max-fee default).
    If this ever fails, YapChain added a limit: re-pin and update the pinned interface (F10)."""
    if not isinstance(env, LocalnetEnv):
        pytest.skip("CLI behaviour: real chain only")
    tx = env.raw_sign(tmp_path, fee=200_000)
    out = env.bridge.send(tx)
    assert out.kind in (SubmitKind.ACCEPTED, SubmitKind.ALREADY_KNOWN), out


def test_account_creation_fee(env: ChainEnv, tmp_path: Path) -> None:
    p = env.pin.params
    lc = env.lifecycle(tmp_path)
    fresh = env.fresh_address()
    with pytest.raises(FeeRejected):
        lc.prepare(ob(env, "alice", fresh, 5000), fee=p.min_fee)  # a creating transfer needs the surcharge
    before = env.adapter.account(env.accounts["alice"])
    a = lc.prepare(ob(env, "alice", fresh, 5000))
    assert a.creates_account and a.fee == p.min_fee + p.account_creation_fee
    lc.broadcast(a)
    assert env.settle(lc, a) is IntentState.FINAL
    r = env.adapter.account(fresh)
    assert r.exists and r.balance == 5000 and r.nonce == 0
    after = env.adapter.account(env.accounts["alice"])
    assert after.balance == before.balance - 5000 - p.min_fee - p.account_creation_fee
    # without the surcharge: CheckTx ERR_CREATION_FEE (T8)
    other = env.fresh_address()
    tx = env.raw_sign(tmp_path, recipient=other, fee=p.min_fee, amount=10)
    out = env.adapter.submit(tx)
    assert out.kind is SubmitKind.REJECTED and out.code == CODE_BY_NAME["ERR_CREATION_FEE"]
    assert not env.adapter.account(other).exists


def test_stale_absent_recipient_pays_the_whole_signed_fee(env: ChainEnv, tmp_path: Path) -> None:
    """F11: signed with the surcharge, recipient created meanwhile -> the whole signed fee is charged, no refund."""
    p = env.pin.params
    lc = env.lifecycle(tmp_path)
    fresh = env.fresh_address()
    a = lc.prepare(ob(env, "alice", fresh, 3000))
    assert a.fee == p.min_fee + p.account_creation_fee
    create = env.raw_sign(tmp_path, recipient=fresh, amount=1, fee=p.min_fee + p.account_creation_fee)
    assert env.adapter.submit(create).kind is SubmitKind.ACCEPTED
    env.include(create)
    assert env.adapter.account(fresh).exists
    before = env.adapter.account(env.accounts["alice"])
    lc.broadcast(a)
    assert env.settle(lc, a) is IntentState.FINAL
    after = env.adapter.account(env.accounts["alice"])
    assert after.balance == before.balance - 3000 - a.fee
    assert env.adapter.account(fresh).balance >= 3001


# ---------------------------------------------------------------- protocol rules seen at admission


def test_admission_rules(env: ChainEnv, tmp_path: Path) -> None:
    p = env.pin.params
    ident = env.adapter.network_identity()
    n = env.adapter.account(env.accounts["carol"]).nonce
    gap = env.adapter.submit(env.raw_sign(tmp_path, nonce=n + 1))
    assert gap.kind is SubmitKind.REJECTED and gap.code == CODE_BY_NAME["ERR_NONCE"]
    early = env.adapter.submit(
        env.raw_sign(tmp_path, expires_at_ms=ident.last_block_time_ms + p.max_tx_ttl_ms + 60_000)
    )
    assert early.kind is SubmitKind.REJECTED and early.code == CODE_BY_NAME["ERR_TTL_TOO_LONG"]
    low = env.adapter.submit(env.raw_sign(tmp_path, fee=p.min_fee - 1))
    assert low.kind is SubmitKind.REJECTED and low.code == CODE_BY_NAME["ERR_FEE"]
    memo128 = env.raw_sign(tmp_path, memo=b"m" * p.max_memo_bytes)
    ok = env.adapter.submit(memo128)
    assert ok.kind is SubmitKind.ACCEPTED
    env.include(memo128)
    lc = env.lifecycle(tmp_path)
    with pytest.raises(ObligationRejected, match="memo"):
        lc.prepare(ob(env, "alice", env.accounts["bob"], 1, b"m" * (p.max_memo_bytes + 1)))
    with pytest.raises(ObligationRejected, match="expiry window"):
        lc.prepare(ob(env, "alice", env.accounts["bob"], 1),
                   expires_at_ms=ident.last_block_time_ms + p.max_tx_ttl_ms + 60_000)  # fmt: skip
    try:
        long_memo = env.raw_sign(tmp_path, memo=b"m" * (p.max_memo_bytes + 1), nonce=n + 1)
    except Exception as e:  # the CLI may refuse locally; then nothing exists to send
        print(f"129-byte memo refused by the signer: {e}")
    else:
        out = env.adapter.submit(long_memo)
        assert out.kind is SubmitKind.REJECTED and out.code == CODE_BY_NAME["ERR_MEMO"]


def test_admission_window_by_block_time(env: ChainEnv, tmp_path: Path) -> None:
    """O1: admissible exactly while the block time is in [expires_at_ms - max_tx_ttl_ms, expires_at_ms]: too early
    is rejected (ERR_TTL_TOO_LONG) and the same bytes become admissible once consensus time has moved."""
    ttl = env.pin.params.max_tx_ttl_ms
    t0 = env.fresh_identity(tmp_path)  # CheckTx judges at the latest block: no proof block may follow unseen
    expires = t0.last_block_time_ms + ttl + 2000
    tx = env.raw_sign(tmp_path, key_name="dave", sender=env.accounts["dave"], expires_at_ms=expires)
    early = env.adapter.submit(tx)
    assert early.kind is SubmitKind.REJECTED
    assert early.code == CODE_BY_NAME["ERR_TTL_TOO_LONG"]
    t = t0
    for _ in range(20):
        if t.last_block_time_ms >= expires - ttl:
            break
        t = env.tick(tmp_path)
    assert t.last_block_time_ms >= expires - ttl
    assert env.adapter.submit(tx).kind is SubmitKind.ACCEPTED
    env.include(tx)


def test_failed_inclusion_does_not_consume_the_nonce(env: ChainEnv, tmp_path: Path) -> None:
    """F5. Needs a proposer that includes a failing transaction; honest YapChain proposers filter them out
    (PrepareProposal), so only the fake can reproduce it."""
    if env.kind != "fake":
        pytest.skip("not reproducible on an honest localnet: PrepareProposal drops failing transactions")
    from tests.conformance.envs import FakeEnv

    assert isinstance(env, FakeEnv)
    lc = env.lifecycle(tmp_path)
    poor = ob(env, "dave", env.accounts["bob"], 10**8)  # more than dave owns
    a = lc.prepare(poor)
    env.chain.faults.byzantine_include_failing = True
    env.chain._mempool.append(a.tx_bytes)  # admitted by a faulty node
    env.chain.produce_block()
    env.chain.faults.byzantine_include_failing = False
    inc = env.adapter.tx_inclusions(a.yap_tx_id)
    assert [i.code_name for i in inc.inclusions] == ["ERR_INSUFFICIENT_FUNDS"] and not inc.executed
    assert env.adapter.account(env.accounts["dave"]).nonce == a.nonce  # nonce not consumed
    assert lc.confirm(a) is IntentState.SIGNED  # a failed inclusion is not final while the window is open
    env.chain.fund(env.accounts["dave"], 10**9)
    env.chain._mempool.append(a.tx_bytes)
    env.chain.produce_block()
    assert lc.confirm(a) is IntentState.FINAL  # the same bytes executed later


# ---------------------------------------------------------------- ambiguous outcomes (F12, F13)


def test_definitely_not_sent_exit6(env: ChainEnv, tmp_path: Path) -> None:
    lc = env.lifecycle(tmp_path)
    a = lc.prepare(ob(env, "alice", env.accounts["bob"], 11))
    out = lc.broadcast(a, via=env.unreachable())
    assert out.kind is SubmitKind.DEFINITELY_NOT_SENT
    assert a.state is IntentState.SIGNED  # nothing left; never "failed", never NOT_EXECUTED
    assert not env.adapter.tx_inclusions(a.yap_tx_id).inclusions
    assert env.adapter.tx_by_cometbft_hash(a.cometbft_tx_hash) is None
    lc.broadcast(a)  # identical bytes through the own node
    assert env.settle(lc, a) is IntentState.FINAL


def test_lost_response_is_unknown_exit8(env: ChainEnv, tmp_path: Path) -> None:
    lc = env.lifecycle(tmp_path)
    a = lc.prepare(ob(env, "alice", env.accounts["bob"], 13))
    with env.response_lost() as lost:
        out = lc.broadcast(a, via=lost)
    assert out.kind is SubmitKind.UNKNOWN, out
    assert a.state is IntentState.UNKNOWN
    if isinstance(env, LocalnetEnv):
        assert out.detail.startswith("exit 8"), out  # the CLI's "unknown"
    # the request did arrive: it executes, and we find it by our identifiers without re-signing
    assert env.settle(lc, a) is IntentState.FINAL
    assert a.broadcasts == 1


@pytest.mark.slow_localnet
def test_own_node_restart_recovery_f13(env: ChainEnv, tmp_path: Path) -> None:
    lc = env.lifecycle(tmp_path)
    a = lc.prepare(ob(env, "alice", env.accounts["bob"], 17))
    env.own_node_down()
    try:
        out = lc.broadcast(a)
        assert out.kind is SubmitKind.DEFINITELY_NOT_SENT  # exit 6: the transaction was not sent
        assert lc.confirm(a) is IntentState.SIGNED  # no answer, no information
    finally:
        env.own_node_up()
    lc.broadcast(a)  # identical bytes
    assert env.settle(lc, a) is IntentState.FINAL


@pytest.mark.slow_localnet
def test_mempool_lost_on_restart_resubmit_identical_bytes(env: ChainEnv, tmp_path: Path) -> None:
    """T-GW-06: no quorum keeps the transaction unconfirmed; every node restarts (mempools lost); the identical
    persisted bytes are sent again and execute once.

    On the real localnet the transaction may survive the restart anyway: a validator that already PROPOSED a block
    with it keeps that proposal in its consensus WAL and re-proposes it once quorum returns. Either way the gateway
    only resends identical bytes, and exactly one execution results."""
    lc = env.lifecycle(tmp_path)
    env.stall()
    try:
        a = lc.prepare(ob(env, "alice", env.accounts["bob"], 19))
        assert lc.broadcast(a).kind is SubmitKind.ACCEPTED
        assert lc.confirm(a) is IntentState.BROADCAST  # stalled: no block, no proof, nothing final
    finally:
        env.restart_all_losing_mempool()
    survived = bool(env.adapter.tx_inclusions(a.yap_tx_id).inclusions)
    print(f"T-GW-06 [{env.kind}]: transaction {'survived the restart (consensus WAL)' if survived else 'was lost'}")
    if env.kind == "fake":
        assert not survived  # C1 models the plain mempool loss
    if not survived:
        assert lc.confirm(a) is IntentState.BROADCAST
    if lc.confirm(a) is not IntentState.FINAL:
        out = lc.broadcast(a)  # identical bytes
        assert out.kind is not SubmitKind.DEFINITELY_NOT_SENT
    assert env.settle(lc, a) is IntentState.FINAL
    assert [i.code for i in env.adapter.tx_inclusions(a.yap_tx_id).inclusions] == [0]


# ---------------------------------------------------------------- application restart (journal recovery)


def test_application_restart_before_first_broadcast(env: ChainEnv, tmp_path: Path) -> None:
    lc1 = env.lifecycle(tmp_path)
    a = lc1.prepare(ob(env, "alice", env.accounts["bob"], 23))
    del lc1  # crash after the journal append (G4), before broadcast (G5)
    rec = RecordingBroadcaster(env.broadcaster())
    lc2 = env.lifecycle(tmp_path, broadcaster=rec)
    assert list(lc2.attempts) == [a.yap_tx_id]
    actions = lc2.recover()
    assert next(x for _, x in actions).startswith("resubmitted identical bytes")
    assert rec.sent == [a.tx_bytes]
    b = lc2.attempts[a.yap_tx_id]
    assert env.settle(lc2, b) is IntentState.FINAL
    lc3 = env.lifecycle(tmp_path)
    assert lc3.attempts[a.yap_tx_id].state is IntentState.FINAL
    assert lc3.recover() == [(lc3.attempts[a.yap_tx_id], "FINAL->FINAL")]


def test_application_restart_after_ambiguous_broadcast(env: ChainEnv, tmp_path: Path) -> None:
    lc1 = env.lifecycle(tmp_path)
    a = lc1.prepare(ob(env, "alice", env.accounts["bob"], 29))
    with env.response_lost() as lost:
        assert lc1.broadcast(a, via=lost).kind is SubmitKind.UNKNOWN
    del lc1
    rec = RecordingBroadcaster(env.broadcaster())
    lc2 = env.lifecycle(tmp_path, broadcaster=rec)
    assert lc2.attempts[a.yap_tx_id].state is IntentState.UNKNOWN
    lc2.recover()
    b = lc2.attempts[a.yap_tx_id]
    assert env.settle(lc2, b) is IntentState.FINAL
    assert all(x == a.tx_bytes for x in rec.sent)  # at most identical bytes, never a re-signature
    assert [i.code for i in env.adapter.tx_inclusions(a.yap_tx_id).inclusions] == [0]


# ---------------------------------------------------------------- non-execution: only by proof (F2, F3, R-4)


def test_non_execution_proof_end_to_end(env: ChainEnv, tmp_path: Path) -> None:
    """T-GW-03: bytes withheld past expiry; NOT_EXECUTED only after a final block with T > expiry and
    nonce(sender) <= n; then re-signed with the SAME nonce and a fresh window; one execution."""
    # a fresh block AND the proof block CometBFT proposes at once after it (fresh_identity): the chain then idles, so
    # neither that proof block nor a heartbeat can interfere with the negative checks (a plain tick's identity can be
    # one block behind: its proof block, about 1 s later, would already be past t0 + 1)
    t0 = env.fresh_identity(tmp_path)
    lc = env.lifecycle(tmp_path)
    a = lc.prepare(ob(env, "dave", env.accounts["bob"], 31), expires_at_ms=t0.last_block_time_ms + 1)
    assert lc.proof(a) is None  # last final block T <= expiry: no proof, whatever the wall clock says
    assert a.state is IntentState.SIGNED
    t1 = env.tick(tmp_path)
    assert t1.last_block_time_ms > a.expires_at_ms
    proof = lc.proof(a)
    assert proof is not None and a.state is IntentState.NOT_EXECUTED
    assert proof.block_time_ms > a.expires_at_ms and proof.sender_nonce <= a.nonce
    assert proof.account_height >= proof.block_height and proof.executed_answer_height >= proof.block_height
    with pytest.raises(BroadcastRefused):
        lc.broadcast(a)
    b = lc.replace(a)
    assert b.nonce == a.nonce and b.expires_at_ms > a.expires_at_ms and b.yap_tx_id != a.yap_tx_id
    lc.broadcast(b)
    assert env.settle(lc, b) is IntentState.FINAL
    assert env.adapter.executed(env.accounts["dave"], a.nonce).yap_tx_id == b.yap_tx_id
    assert not env.adapter.tx_inclusions(a.yap_tx_id).inclusions


def test_checktx_expired_is_not_a_proof_r6c(env: ChainEnv, tmp_path: Path) -> None:
    """R-6 (c) / F2 / R-4: a CheckTx ERR_EXPIRED arrives while the own node has no final block past the expiry;
    it is recorded as UNKNOWN, never NOT_EXECUTED; the proof exists only after the own node has a later block."""
    t0 = env.fresh_identity(tmp_path)  # as in test_non_execution_proof_end_to_end: no later block yet
    lc = env.lifecycle(tmp_path)
    a = lc.prepare(ob(env, "dave", env.accounts["bob"], 37), expires_at_ms=t0.last_block_time_ms + 1)
    assert lc.proof(a) is None
    env.own_node_pause()
    try:
        via, admitting_height = env.expired_at_admission_elsewhere(tmp_path, a.expires_at_ms)
        out = lc.broadcast(a, via=via)
        assert out.kind is SubmitKind.REJECTED and out.code_name == "ERR_EXPIRED", out
        assert a.state is IntentState.UNKNOWN
        assert lc.proof(a) is None  # the rejection is not a proof; the own node shows nothing past expiry
        assert a.state is IntentState.UNKNOWN
    finally:
        env.own_node_resume()
    if env.kind == "fake":
        assert env.adapter.network_identity().last_block_time_ms <= a.expires_at_ms
        assert lc.proof(a) is None
        env.tick(tmp_path)
    else:
        env.wait_own_height(admitting_height)
    proof = lc.proof(a)
    assert proof is not None and proof.block_time_ms > a.expires_at_ms
    assert a.state is IntentState.NOT_EXECUTED


def test_superseded_nonce_halts_the_sender_f6(env: ChainEnv, tmp_path: Path) -> None:
    lc = env.lifecycle(tmp_path)
    a = lc.prepare(ob(env, "bob", env.accounts["carol"], 41))
    foreign = env.raw_sign(tmp_path, key_name="bob", sender=env.accounts["bob"], recipient=env.accounts["carol"],
                           amount=42, nonce=a.nonce)  # fmt: skip
    assert env.adapter.submit(foreign).kind is SubmitKind.ACCEPTED  # out-of-band signing on our nonce
    st = env.settle(lc, a)
    assert st is IntentState.HALTED
    assert env.adapter.tx_inclusions(a.yap_tx_id).inclusions == ()
    assert not env.adapter.tx_inclusions(a.yap_tx_id).executed
    assert env.accounts["bob"] in lc.halted
    with pytest.raises(SenderHalted):
        lc.prepare(ob(env, "bob", env.accounts["carol"], 1))
    with pytest.raises(BroadcastRefused):
        lc.broadcast(a)
    lc2 = env.lifecycle(tmp_path)  # a restart does not clear HALTED
    assert env.accounts["bob"] in lc2.halted
    assert lc2.attempts[a.yap_tx_id].state is IntentState.HALTED


# ---------------------------------------------------------------- the signed file is authoritative (R-5, R-6 d)


class _StdoutLies:
    """Wraps a signer and replaces what it printed with misleading text (and a parse of it)."""

    def __init__(self, inner: Signer) -> None:
        self.inner = inner

    @property
    def offline(self) -> bool:
        return True

    def sign_transfer(self, req: SignRequest, out_dir: Path) -> SignedArtifact:
        art = self.inner.sign_transfer(req, out_dir)
        lie = "nonce: 999\nfee: 1\nto: tyap1nobody\namount: 0\ntx_id: " + "f" * 64 + "\n"
        return SignedArtifact(art.path, art.tx_bytes, lie, {"nonce": "999", "fee": "1"})


def test_result_independent_of_stdout_r6d(env: ChainEnv, tmp_path: Path) -> None:
    n = env.adapter.account(env.accounts["alice"]).nonce
    exp = env.adapter.network_identity().last_block_time_ms + 400_000
    o = ob(env, "alice", env.accounts["bob"], 43, b"r6d")
    records = []
    signers: list[Signer] = [env.signer(), _StdoutLies(env.signer())]
    if isinstance(env, LocalnetEnv):
        signers.insert(1, env.bridge_with(parse_stdout=True))
    for i, s in enumerate(signers):
        d = tmp_path / f"r{i}"
        d.mkdir()
        lc = env.lifecycle(d, signer=s)
        a = lc.prepare(o, nonce=n, expires_at_ms=exp)
        rec = a.record()
        rec.pop("verified_at_ms")
        records.append(rec)
    assert all(r == records[0] for r in records)  # identical bytes, identifiers and decoded fields
    lc = env.lifecycle(tmp_path / "r0")
    a = next(iter(lc.attempts.values()))
    lc.broadcast(a)
    assert env.settle(lc, a) is IntentState.FINAL


def test_tampered_signature_destroyed_before_broadcast(env: ChainEnv, tmp_path: Path) -> None:
    """R-3: any decoded field differing from the obligation destroys the attempt and halts that sender."""

    class WrongAmount:
        def __init__(self, inner: Signer) -> None:
            self.inner = inner

        @property
        def offline(self) -> bool:
            return True

        def sign_transfer(self, req: SignRequest, out_dir: Path) -> SignedArtifact:
            from dataclasses import replace

            return self.inner.sign_transfer(replace(req, amount=req.amount + 1), out_dir)

    rec = RecordingBroadcaster(env.broadcaster())
    lc = env.lifecycle(tmp_path, signer=WrongAmount(env.raw_signer()), broadcaster=rec)
    with pytest.raises(SignedTxMismatch, match="amount"):
        lc.prepare(ob(env, "carol", env.accounts["bob"], 47))
    assert rec.sent == []
    assert not lc.attempts and not list((tmp_path / "work").iterdir())
    assert env.accounts["carol"] in lc.halted
