"""Stream C (M1.5): account receipts are idempotent under racing transactions — two workers finalising the same
executed withdrawal, two members' tabs cancelling the same withdrawal, two ingestion workers crediting the same
deposit: one balance change, one receipt (canonical formats §5.11, M1.5 contracts §5.3)."""

from __future__ import annotations

import threading
from uuid import UUID, uuid4

import pytest

from tests.identity.flows import *  # noqa: F403
from tests.identity.flows import DAY, World
from tests.support import factories as f
from tests.transfers import c_support as c
from tests.transfers.c_support import YAP, W
from yapbet.transfers.withdrawals import worker

pytestmark = pytest.mark.db


def _race(n: int, fn: object) -> None:
    barrier = threading.Barrier(n)

    def run() -> None:
        barrier.wait()
        fn()  # type: ignore[operator]

    threads = [threading.Thread(target=run) for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()


def _count(world: World, user: UUID, stage: str) -> int:
    return int(world.scalar("SELECT count(*) FROM account_receipt WHERE user_id = %s AND stage = %s", (user, stage)))


def test_racing_finalisation_cancellation_and_ingestion_issue_one_receipt_each(world: World) -> None:
    m = world.sign_up("Racer")
    tid = f.record_chain_tx(world.owner, sender=f.tyap_address(), recipient=world.reserve.hot, amount=100 * YAP,
                            memo=c.code_of(m).encode())  # fmt: skip
    _race(4, lambda: c.ingest_all(world))
    assert _count(world, m.user_id, "CREDITED") == 1 and world.balance(m.user_id) == 100 * YAP
    assert world.scalar("SELECT count(*) FROM posting WHERE yap_tx_id = %s", (tid,)) == 1
    world.clock.advance(8 * DAY)
    world.step_up(m)
    aid = world.add_address(m)
    body = {"address_id": str(aid), "amount": str(10 * YAP), "fee": str(c.FEE_NEW)}
    wids = [m.post(f"{W}/withdrawals", body).json()["data"]["withdrawal_id"] for _ in range(2)]
    codes: list[int] = []
    _race(3, lambda: codes.append(m.post(f"{W}/withdrawals/{wids[0]}/cancellation", key=uuid4()).status_code))
    assert sorted(codes) == [200, 409, 409] and _count(world, m.user_id, "REJECTED") == 1
    world.clock.advance(DAY + 1)
    c.run_worker(world)
    s = c.sign(world, wids[1])
    c.gateway(world).execute(s)
    issuer = c.issuer(world)
    _race(4, lambda: worker.finalize(world.pool, UUID(wids[1]), strict=True, receipts=issuer))
    assert _count(world, m.user_id, "FINAL") == 1
    assert world.scalar("SELECT count(*) FROM posting WHERE withdrawal_id = %s AND kind = 'WITHDRAWAL_FINAL'",
                        (wids[1],)) == 1  # fmt: skip
    assert world.balance(m.user_id) == 90 * YAP + f.ACCOUNT_CREATION_FEE  # the unused surcharge returns (WD-2)
