"""Stream C test helpers (M1.5): deposits through the real ingestion with the app's sealer and receipt issuer, staff
sessions, account-receipt verification with ``yapbet_canonical``, a gateway stand-in for signing and execution, and
an app with overridden rate limits. Built on the M1.3 ``World`` of ``tests.identity.flows`` (members through the
public sign-up flow, the test clock, the ledger invariants at teardown)."""

from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from yapbet_canonical import KeyTimeline, derive_account
from yapbet_canonical.verify.accounts import AccountReceiptVerification, verify_account_receipt

from tests.identity.flows import ORIGIN, Member, World
from tests.support import factories as f
from tests.transfers.withdrawals.standin import GatewayStandIn, Signed
from yapbet.api.app import create_app
from yapbet.config import load_settings
from yapbet.db.tx import transaction
from yapbet.evidence import account_receipts
from yapbet.evidence.log import format_timestamp
from yapbet.identity import staff
from yapbet.transfers.deposits import ingest
from yapbet.transfers.deposits.attribution import FundingConfig
from yapbet.transfers.deposits.sealing import DepositCodeSealer
from yapbet.transfers.receipts import ReceiptIssuer
from yapbet.transfers.withdrawals import worker

W = "/api/v1/users/me/wallet"
YAP = 1_000_000
FEE_NEW = f.MIN_FEE + f.ACCOUNT_CREATION_FEE


def sealer(world: World) -> DepositCodeSealer:
    s: DepositCodeSealer | None = world.app.state.deposit_code_sealer
    assert s is not None
    return s


def issuer(world: World) -> ReceiptIssuer:
    i = ReceiptIssuer.from_settings(world.settings, world.app.state.log_signer)
    assert i is not None
    return i


def ingest_all(world: World) -> ingest.IngestReport:
    """The worker's ``chain_ingest`` pass as stream C asks I to wire it: with the sealer and the receipt issuer."""
    return ingest.run_once(world.pool, FundingConfig(), strict_lock_order=True, sealer=sealer(world),
                           receipts=issuer(world))  # fmt: skip


def run_worker(world: World, *, auto_approve: bool = True) -> worker.RunReport:
    return worker.run_once(world.pool, strict=True, auto_approve=auto_approve, receipts=issuer(world))


def code_of(m: Member) -> str:
    r = m.get(f"{W}/deposit-instructions")
    assert r.status_code == 200, r.text
    return str(r.json()["data"]["deposit_code"])


def deposit(
    world: World, m: Member | None, amount: int, *, sender: str | None = None, memo: bytes | None = None
) -> bytes:
    """An executed inbound transfer to the hot reserve (with ``m``'s code unless ``memo`` is given), ingested."""
    if memo is None:
        memo = code_of(m).encode() if m is not None else b""
    tid = f.record_chain_tx(world.owner, sender=sender or f.tyap_address(), recipient=world.reserve.hot,
                            amount=amount, memo=memo)  # fmt: skip
    ingest_all(world)
    return tid


def staff_member(world: World, role: str = "OPERATOR") -> Member:
    email = f"{role.lower()}-{uuid4().hex[:6]}@staff.example.org"
    with transaction(world.pool, strict_lock_order=True) as tx:
        staff.create_staff(tx, email=email, display_name=role.title(), role=role, granted_by=world.operator)
    return world.log_in(email)


def timeline(world: World) -> KeyTimeline:
    signer = world.db.cluster.log_signer()
    activated = world.scalar("SELECT activated_at FROM signing_key WHERE key_id = %s", (signer.key_id,))
    return KeyTimeline(signer.key_id, signer.public_key.hex(), format_timestamp(activated))


def verify(
    world: World, user_id: UUID, envelope: Any, kind: str, *, chain_tx: Any = None
) -> AccountReceiptVerification:
    """``yapbet_canonical`` §10.10 verification of an account receipt for ``user_id``'s account."""
    key = world.settings.member_id_key
    assert key is not None
    return verify_account_receipt(account_receipts.SCHEMAS[kind], envelope, timeline(world),
                                  operator_id=world.settings.operator_id, chain_id=f.CHAIN_ID,
                                  account=derive_account(key, str(user_id)), chain_tx=chain_tx)  # fmt: skip


def receipts_of(world: World, user_id: UUID) -> list[tuple[str, str, UUID]]:
    """``(type, stage, source)`` of every stored receipt of the user, oldest first."""
    with world.pool.connection() as conn:
        rows = conn.execute(
            "SELECT receipt_type, stage, source_id FROM account_receipt WHERE user_id = %s ORDER BY created_at, id",
            (user_id,),
        ).fetchall()
    return [(str(t), str(s), UUID(str(i))) for t, s, i in rows]


def gateway(world: World) -> GatewayStandIn:
    return GatewayStandIn(world.owner)


def obligation_of(world: World, withdrawal_id: UUID | str) -> UUID:
    oid = world.scalar("SELECT id FROM chain_obligation WHERE withdrawal_id = %s", (str(withdrawal_id),))
    assert oid is not None
    return UUID(str(oid))


def sign(world: World, withdrawal_id: UUID | str) -> Signed:
    return gateway(world).sign(obligation_of(world, withdrawal_id))


def client_as(app: Any, m: Member) -> Member:
    """The same session on another app instance (e.g. with other rate limits)."""
    c = TestClient(app, base_url=ORIGIN)
    c.cookies.set("__Host-yb_session", str(m.client.cookies.get("__Host-yb_session")))
    return Member(c, m.user_id, m.email, m.csrf)


def app_with(world: World, **env: str) -> Any:
    """Another API instance on the same database with overridden configuration (``YAPBET_RATE_LIMITS``, …)."""
    return create_app(load_settings(world.db.env(**env)), pool=world.pool)
