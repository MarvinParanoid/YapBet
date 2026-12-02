"""chain_watcher on the C1 fake chain with a real database (T-CHAIN-08, -10, -11, -14; F5; restart safety).

The backend's chain_ingest runs as a subprocess (tests/watcher/harness.py)."""

from __future__ import annotations

import threading
import uuid
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest

from tests.pgharness import GatewayTestDb
from tests.watcher.harness import EQUITY_MEMO, GRANT_MEMO, FakeWorld, Stack, fake_settings, fake_stack
from yapbet_gateway.errors import ChainUnavailable, NetworkMismatch
from yapbet_gateway.fake_chain import FakeChain
from yapbet_gateway.hashing import TxIdentifiers
from yapbet_gateway.model import Block
from yapbet_gateway.pin import YapChainPin
from yapbet_gateway.reconcile import Reconciler
from yapbet_gateway.signing import SignRequest
from yapbet_gateway.watcher import Watcher, WatcherStop, confirm_large_deposits

pytestmark = pytest.mark.db
FEE = 1_001_000  # min_fee + creation surcharge: the sweep creates the cold address


@pytest.fixture
def fake(gateway_db: GatewayTestDb, pin: YapChainPin) -> Iterator[tuple[Stack, FakeWorld]]:
    with fake_stack(gateway_db, pin) as sw:
        yield sw


def _deposit(s: Stack, w: FakeWorld, key: str = "alice", amount: int = 25_000_000) -> tuple[uuid.UUID, str]:
    user = s.user()
    code = s.deposit_code(user)
    tx = w.send(key, w.addr["hot"], amount, memo=code.encode())
    return user, tx


def test_member_deposit_recorded_and_credited_exactly_once(fake: tuple[Stack, FakeWorld]) -> None:
    s, w = fake
    user, tx = _deposit(s, w)
    first = s.watch()
    assert [o.yap_tx_id for b in first.blocks for o in b.recorded] == [tx]
    again = Watcher(s.gateway(), w.chain).run_once()  # a restart re-reading: nothing new (cursor is past it)
    assert again.blocks == []
    # rewind is impossible (monotonic cursor); re-recording the same block through a second instance is a no-op
    s.ingest(repeat=2)
    s.ingest()
    row = s.one("SELECT status, purpose, user_id FROM deposit WHERE yap_tx_id = %s", bytes.fromhex(tx))
    assert row[0] == "CREDITED" and row[1] == "MEMBER" and row[2] == user
    assert s.one("SELECT count(*) FROM posting WHERE yap_tx_id = %s", bytes.fromhex(tx)) == 1
    assert s.one("SELECT idempotency_key FROM posting WHERE yap_tx_id = %s", bytes.fromhex(tx)) == f"deposit:{tx}"
    assert s.balance("MEMBER", user) == 25_000_000
    assert s.balance("CHAIN_RESERVE") == -25_000_000
    ct = s.one("SELECT cometbft_tx_hash, sender, recipient, amount, fee, memo FROM chain_tx")
    assert bytes(ct[0]).hex() == TxIdentifiers.of(w.chain.block(2).txs[0].tx_bytes).cometbft_tx_hash  # type: ignore[union-attr]
    assert (ct[1], ct[2], ct[3], ct[4]) == (w.addr["alice"], w.addr["hot"], 25_000_000, 1_001_000)  # created hot
    run = s.reconcile(**fake_settings(w))
    assert run.result == "PASS" and run.classification.chain_balance == 25_000_000


def test_two_watcher_instances_record_each_block_once(fake: tuple[Stack, FakeWorld]) -> None:
    s, w = fake
    txs = []
    for _ in range(12):
        txs.append(_deposit(s, w, amount=1_000_000 + len(txs))[1])
        w.chain.produce_block()  # interleave empty blocks
    errors: list[BaseException] = []

    def run() -> None:
        try:
            Watcher(s.gateway(), w.chain).run_once()
        except BaseException as e:  # pragma: no cover - reported below
            errors.append(e)

    threads = [threading.Thread(target=run) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert s.one("SELECT count(*) FROM chain_tx") == 12
    assert {bytes(r[0]).hex() for r in s.q("SELECT yap_tx_id FROM chain_tx")} == set(txs)
    assert s.one("SELECT cursor_height FROM chain_network") == w.chain.height
    s.ingest()
    assert s.one("SELECT count(*) FROM deposit WHERE status = 'CREDITED'") == 12
    assert s.one("SELECT count(*) FROM posting") == 12


def test_failed_inclusion_is_neither_recorded_nor_credited(fake: tuple[Stack, FakeWorld]) -> None:
    """F5 on the fake chain's byzantine proposer (an honest localnet drops failing transactions at proposal)."""
    s, w = fake
    user = s.user()
    code = s.deposit_code(user)
    raw = w.sign("alice", w.addr["hot"], 7_000_000, memo=code.encode(), expires_in_ms=500)
    assert w.chain.submit(raw).kind.value == "accepted"
    w.chain.faults.byzantine_include_failing = True
    block = w.chain.produce_block(advance_ms=1000)  # executes after the expiry: included with ERR_EXPIRED
    assert block is not None and block.txs[0].code_name == "ERR_EXPIRED"
    report = s.watch()
    assert report.blocks[0].recorded == []
    assert [(f.code_name, f.touches_reserve) for f in report.blocks[0].failed] == [("ERR_EXPIRED", True)]
    assert s.one("SELECT count(*) FROM chain_tx") == 0
    s.ingest()
    assert s.one("SELECT count(*) FROM deposit") == 0 and s.balance("MEMBER", user) == 0
    assert s.reconcile(**fake_settings(w)).result == "PASS"


def test_amount_beyond_bigint_stops_the_watcher_at_that_block(fake: tuple[Stack, FakeWorld]) -> None:
    """T-CHAIN-14: the cursor stays before the block, nothing is recorded or credited."""
    s, w = fake
    w.send("alice", w.addr["hot"], 5_000_000)
    w.chain.fund(w.addr["outsider"], 2**63 + 10**6)
    before = s.one("SELECT cursor_height FROM chain_network")
    w.send("outsider", w.addr["hot"], 2**63)
    with pytest.raises(WatcherStop) as e:
        s.watch()
    assert e.value.reason == "AMOUNT_BEYOND_BIGINT" and e.value.height == before + 2
    assert s.one("SELECT cursor_height FROM chain_network") == before + 1  # the earlier block was recorded
    assert s.one("SELECT count(*) FROM chain_tx") == 1
    with pytest.raises(WatcherStop):
        s.watch()  # stays stopped
    assert s.one("SELECT cursor_height FROM chain_network") == before + 1


def test_other_network_is_refused_before_anything_is_written(fake: tuple[Stack, FakeWorld], pin: YapChainPin) -> None:
    """T-CHAIN-10."""
    s, w = fake
    w.send("alice", w.addr["hot"], 5_000_000)
    other = FakeChain(chain_id="yapbet-other-1", chain_params=pin.params, hrp="tyap", genesis_accounts={})
    with pytest.raises(NetworkMismatch):
        Watcher(s.gateway(), other).run_once()
    same_id = FakeChain(chain_id=w.chain.chain_id, chain_params=pin.params, hrp="tyap", genesis_accounts={})
    with pytest.raises(NetworkMismatch):  # same chain id, another genesis
        Watcher(s.gateway(), same_id).run_once()
    assert s.one("SELECT count(*) FROM chain_tx") == 0
    with pytest.raises(NetworkMismatch):
        Reconciler(s.gateway(), other).run()
    assert s.one("SELECT count(*) FROM invariant_check_run") == 0


class _FlakyAdapter:
    """The own node stops answering block queries above ``fail_from`` (a watcher crash mid-run)."""

    def __init__(self, inner: FakeChain, fail_from: int) -> None:
        self.inner = inner
        self.fail_from = fail_from

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)

    def block(self, height: int) -> Block | None:
        if height >= self.fail_from:
            raise ChainUnavailable("injected: node gone")
        return self.inner.block(height)


def test_watcher_restart_resumes_from_the_durable_cursor(fake: tuple[Stack, FakeWorld]) -> None:
    s, w = fake
    start = s.one("SELECT cursor_height FROM chain_network")
    txs = [_deposit(s, w, amount=2_000_000 + i)[1] for i in range(5)]
    with pytest.raises(ChainUnavailable):
        Watcher(s.gateway(), _FlakyAdapter(w.chain, start + 3)).run_once()  # type: ignore[arg-type]
    assert s.one("SELECT cursor_height FROM chain_network") == start + 2
    assert s.one("SELECT count(*) FROM chain_tx") == 2
    s.watch()  # restarted process
    assert s.one("SELECT cursor_height FROM chain_network") == start + 5
    assert {bytes(r[0]).hex() for r in s.q("SELECT yap_tx_id FROM chain_tx")} == set(txs)
    s.ingest()
    assert s.reconcile(**fake_settings(w)).result == "PASS"


def test_database_connection_loss_mid_block_rolls_back_and_resumes(
    fake: tuple[Stack, FakeWorld], gateway_db: GatewayTestDb
) -> None:
    """The database session dies inside the block transaction: nothing of the block is kept; a new session
    (process or database restart) records it once."""
    s, w = fake
    _deposit(s, w)
    conn = s.gateway()
    pid = conn.info.backend_pid
    watcher = Watcher(conn, w.chain)
    original = watcher._insert

    def die(o: Any) -> bool:
        with gateway_db.admin() as admin:
            admin.execute("SELECT pg_terminate_backend(%s)", (pid,))
        return original(o)

    watcher._insert = die  # type: ignore[method-assign]
    with pytest.raises(psycopg.OperationalError):
        watcher.run_once()
    assert s.one("SELECT count(*) FROM chain_tx") == 0
    assert s.one("SELECT cursor_height FROM chain_network") == 1
    s.watch()
    assert s.one("SELECT count(*) FROM chain_tx") == 1


def test_funding_and_unknown_senders_are_classified(fake: tuple[Stack, FakeWorld]) -> None:
    s, w = fake
    g = w.send("faucet", w.addr["hot"], 150_000_000, memo=GRANT_MEMO.encode())
    e = w.send("faucet", w.addr["hot"], 5_000_000, memo=EQUITY_MEMO.encode())
    x = w.send("faucet", w.addr["hot"], 3_000_000, memo=b"something else")
    u = w.send("outsider", w.addr["hot"], 4_000_000, memo=b"no code")
    c = w.send("outsider", w.addr["cold"], 6_000_000)
    report = s.watch()
    funding = {o.yap_tx_id for b in report.blocks for o in b.recorded if o.funding_source}
    assert funding == {g, e, x}
    s.ingest()
    kinds = dict(s.q("SELECT encode(yap_tx_id, 'hex'), kind FROM posting"))
    assert kinds == {g: "GRANT_BUDGET_FUNDING", e: "OPERATOR_FUNDING", x: "DEPOSIT_SUSPENSE",
                     u: "DEPOSIT_SUSPENSE", c: "DEPOSIT_SUSPENSE"}  # fmt: skip
    assert s.balance("GRANT_BUDGET") == 150_000_000 and s.balance("OPERATOR_EQUITY") == 5_000_000
    assert s.balance("SUSPENSE_DEPOSIT") == 13_000_000
    assert s.reconcile(**fake_settings(w)).result == "PASS"


def test_large_deposit_waits_for_the_second_node(gateway_db: GatewayTestDb, pin: YapChainPin) -> None:
    """T-CHAIN-11 / DEP-4: SEEN without posting until a second node of the same network confirms it."""
    with fake_stack(gateway_db, pin) as (s, w):
        with s.db.connect("yapbet_migrator") as owner:
            owner.execute("UPDATE yapbet.chain_network SET second_node_threshold = 10000000")
        user, tx = _deposit(s, w, amount=50_000_000)
        small_user, small = _deposit(s, w, amount=9_999_999)
        s.watch()
        s.ingest()
        assert s.one("SELECT status FROM deposit WHERE yap_tx_id = %s", bytes.fromhex(tx)) == "SEEN"
        assert s.one("SELECT status FROM deposit WHERE yap_tx_id = %s", bytes.fromhex(small)) == "CREDITED"
        run = s.reconcile(**fake_settings(w))
        assert run.result == "INCONCLUSIVE"
        assert [f["tx_id"] for f in run.classification.failures if f["type"] == "unposted"] == [tx]
        # second node unavailable, then of another network: nothing confirmed
        down = FakeChain(chain_id=w.chain.chain_id, chain_params=pin.params, hrp="tyap", genesis_accounts={})
        down.faults.refuse_connections = True
        assert confirm_large_deposits(s.gateway(), down).unavailable
        assert confirm_large_deposits(s.gateway(), down.__class__("x-1", pin.params, "tyap", {})).confirmed == []
        s.ingest()
        assert s.one("SELECT status FROM deposit WHERE yap_tx_id = %s", bytes.fromhex(tx)) == "SEEN"
        # the second node agrees (here: the same fake network)
        assert confirm_large_deposits(s.gateway(), w.chain).confirmed == [tx]
        s.ingest()
        assert s.one("SELECT status FROM deposit WHERE yap_tx_id = %s", bytes.fromhex(tx)) == "CREDITED"
        assert s.balance("MEMBER", user) == 50_000_000 and s.balance("MEMBER", small_user) == 9_999_999
        assert s.reconcile(**fake_settings(w)).result == "PASS"


# ---------------------------------------------------------------------- intents: FINAL from executed facts


def _sweep_intent(s: Stack, w: FakeWorld, amount: int) -> tuple[str, bytes]:
    """A SWEEP_TO_COLD obligation (app) with its intent and first attempt (gateway), as stream B's service writes
    them in G1–G3. Returns (intent id, signed bytes)."""
    staff = s.user(staff=True)
    oid = uuid.uuid4()
    memo = b""  # YapBet-signed transfers carry an empty memo (canonical formats §5.11)
    with s.db.connect("yapbet_app_login") as app:
        app.execute(
            """INSERT INTO chain_obligation (id, key, kind, sender, op, recipient, amount, max_fee, memo,
                      transfer_purpose, created_by_user_id)
               VALUES (%s, %s, 'RESERVE_TRANSFER', %s, 'TRANSFER', %s, %s, 1001000, %s, 'SWEEP_TO_COLD', %s)""",
            (oid, f"obligation:RESERVE_TRANSFER:{uuid.uuid4()}", w.addr["hot"], w.addr["cold"], amount, memo, staff),
        )
    nonce = w.chain.account(w.addr["hot"]).nonce
    req = SignRequest("hot", w.addr["hot"], w.addr["cold"], amount, FEE, nonce,
                      w.chain.last_block_time_ms + 600_000, memo, w.chain.chain_id)  # fmt: skip
    raw = w.signer.encode_signed(req)
    ids = TxIdentifiers.of(raw)
    iid = uuid.uuid4()
    gw = s.gateway()
    with gw.transaction():
        gw.execute("INSERT INTO chain_intent (id, obligation_id, sender, nonce) VALUES (%s, %s, %s, %s)",
                   (iid, oid, w.addr["hot"], nonce))  # fmt: skip
        gw.execute(
            """INSERT INTO chain_intent_attempt (id, intent_id, attempt_no, yap_tx_id, cometbft_tx_hash, signed_bytes,
                      chain_id, fee, expires_at_ms, tx_sender, tx_nonce, tx_op, tx_recipient, tx_amount, tx_memo,
                      verified_at)
               VALUES (%s, %s, 1, %s, %s, %s, %s, 1001000, %s, %s, %s, 'TRANSFER', %s, %s, %s, clock_timestamp())""",
            (uuid.uuid4(), iid, bytes.fromhex(ids.yap_tx_id), bytes.fromhex(ids.cometbft_tx_hash), raw,
             w.chain.chain_id, req.expires_at_ms, w.addr["hot"], nonce, w.addr["cold"], amount, memo),
        )  # fmt: skip
        gw.execute("UPDATE chain_intent SET status = 'SIGNED' WHERE id = %s", (iid,))
        gw.execute("UPDATE reserve_address SET next_nonce = %s WHERE address = %s", (nonce + 1, w.addr["hot"]))
    return str(iid), raw


def test_executed_own_attempt_sets_the_intent_final_and_posts_after_ingestion(fake: tuple[Stack, FakeWorld]) -> None:
    s, w = fake
    w.send("faucet", w.addr["hot"], 10_000_000, memo=b"yapbet-fee-float")
    _deposit(s, w, amount=50_000_000)
    s.watch()
    s.ingest()
    iid, raw = _sweep_intent(s, w, 20_000_000)
    assert w.chain.submit(raw).kind.value == "accepted"
    w.chain.produce_block()
    report = s.watch()
    assert report.blocks[0].finalised == [iid] and report.foreign == []
    tx = TxIdentifiers.of(raw).yap_tx_id
    assert s.one("SELECT status, encode(final_yap_tx_id, 'hex') FROM chain_intent WHERE id = %s", uuid.UUID(iid)) == (
        "FINAL",
        tx,
    )
    run = s.reconcile(**fake_settings(w))  # the internal transfer's fee is not posted yet
    assert run.result == "INCONCLUSIVE"
    assert run.classification.explained_low == run.classification.chain_balance == 60_000_000 - FEE
    # stream B's finalisation posts the fee (A's boundary posting); then the identity holds
    obligation = s.one("SELECT obligation_id FROM chain_intent WHERE id = %s", uuid.UUID(iid))
    s.backend(
        "from yapbet.db.tx import transaction\nfrom yapbet.ledger.boundary import post_obligation_fee\n"
        f"with transaction(pool, strict_lock_order=True) as tx:\n    post_obligation_fee(tx, '{obligation}')\n"
    )
    assert s.reconcile(**fake_settings(w)).result == "PASS"
    assert s.balance("NETWORK_FEES") == FEE and s.balance("OPERATOR_FEES") == 10_000_000 - FEE


def test_restore_from_backup_rescans_and_ingests_later_deposits_once(
    gateway_db: GatewayTestDb, pin: YapChainPin
) -> None:
    """T-CHAIN-09 (deposit part; the journal re-import of withdrawals is stream B's): the database is restored to a
    backup taken at cursor B; the watcher re-scans from the restored cursor; the deposits after B are recorded and
    credited once; reconciliation passes."""
    with fake_stack(gateway_db, pin) as (s, w):
        before = _deposit(s, w)[0]
        s.watch()
        s.ingest()
        members = [(u, s.deposit_code(u)) for u in (s.user(), s.user())]  # signed up before the backup
        s.close()
        backup = f"{gateway_db.name}_bak"
        gateway_db.cluster.create_database(backup, template=gateway_db.name)  # the backup at cursor B
        try:
            for i, (_, code) in enumerate(members):
                w.send("alice", w.addr["hot"], 3_000_000 + i, memo=code.encode())
            s.watch()
            s.ingest()
            restored = Stack(GatewayTestDb(gateway_db.cluster, backup), w.chain, s.funding)
            try:
                assert restored.one("SELECT count(*) FROM deposit") == 1
                restored.watch()
                restored.ingest(repeat=2)
                assert restored.one("SELECT count(*) FROM deposit WHERE status = 'CREDITED'") == 3
                assert restored.one("SELECT count(*) FROM posting") == 3
                for i, (user, _) in enumerate(members):
                    assert restored.balance("MEMBER", user) == 3_000_000 + i
                assert restored.balance("MEMBER", before) == 25_000_000
                assert restored.reconcile(**fake_settings(w)).result == "PASS"
            finally:
                restored.close()
        finally:
            gateway_db.cluster.drop_database(backup)
