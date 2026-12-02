"""Shared test factories (M1.2 contract §11): users, staff, accounts, the chain network and reserve, inbound transfers
and funded member balances. Shared file: extend by change request; agents keep flow-specific helpers in their tests.

Connections: ``app`` = a ``yapbet_app_login`` connection or ``Tx`` (rows the application writes); ``owner`` = a
``yapbet_migrator`` connection (``TestDatabase.owner()``) for rows the deployment bootstrap or the gateway writes
(``chain_network``, ``reserve_address``, ``chain_tx``) — tests stand in for the gateway with the owner, which bypasses
no trigger. Gateway-role behaviour itself is tested in ``gateway/tests``.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4, uuid7

from yapbet.db.tx import Tx
from yapbet.ledger import naming
from yapbet.ledger.contracts import AccountKind, DepositPurpose, DepositStatus, PostingKind, ReserveRole
from yapbet.ledger.posting import Entry, PostingResult, create_account, ensure_singleton_accounts, post

CHAIN_ID = "yapbet-localnet-1"
MIN_FEE = 1_000
ACCOUNT_CREATION_FEE = 1_000_000

_CHARSET = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"
_BECH32M_CONST = 0x2BC830A3


def _polymod(values: list[int]) -> int:
    gen = (0x3B6A57B2, 0x26508E6D, 0x1EA119FA, 0x3D4233DD, 0x2A1462B3)
    chk = 1
    for v in values:
        top = chk >> 25
        chk = (chk & 0x1FFFFFF) << 5 ^ v
        for i in range(5):
            chk ^= gen[i] if (top >> i) & 1 else 0
    return chk


def tyap_address(account_id: bytes | None = None) -> str:
    """A valid Bech32m testnet address (HRP ``tyap``, version 0, 32-byte account id; YapChain protocol §5.3)."""
    raw = account_id if account_id is not None else secrets.token_bytes(32)
    assert len(raw) == 32
    acc, bits, data = 0, 0, [0]  # version 0
    for byte in raw:
        acc = (acc << 8) | byte
        bits += 8
        while bits >= 5:
            bits -= 5
            data.append((acc >> bits) & 31)
    if bits:
        data.append((acc << (5 - bits)) & 31)
    hrp = "tyap"
    expanded = [ord(c) >> 5 for c in hrp] + [0] + [ord(c) & 31 for c in hrp]
    pm = _polymod([*expanded, *data, 0, 0, 0, 0, 0, 0]) ^ _BECH32M_CONST
    checksum = [(pm >> 5 * (5 - i)) & 31 for i in range(6)]
    return hrp + "1" + "".join(_CHARSET[d] for d in data + checksum)


def create_user(app: Any, *, user_id: UUID | None = None, status: str = "ACTIVE", with_account: bool = True) -> UUID:
    """An ``app_user`` that satisfies every CHECK (email, name, locale, age and terms set), plus its MEMBER account."""
    uid = user_id or uuid4()
    app.execute(
        """INSERT INTO app_user (id, email, display_name, locale, status, age_confirmed_at, age_threshold,
                                 terms_version, terms_accepted_at)
           VALUES (%s, %s, %s, 'en', %s, now(), 18, 'test-1', now())""",
        (uid, f"{uid}@test.invalid", f"user {str(uid)[:8]}", status),
    )
    if with_account:
        create_account(app, AccountKind.MEMBER, uid)
    return uid


def create_staff(app: Any, *, role: str = "OPERATOR") -> UUID:
    uid = create_user(app, with_account=False)
    app.execute("INSERT INTO staff_grant (user_id, role) VALUES (%s, %s)", (uid, role))
    return uid


@dataclass(frozen=True)
class Reserve:
    hot: str
    cold: str
    anchor: str


def setup_chain(owner: Any, *, second_node_threshold: int = 10**15) -> Reserve:
    """``chain_network`` (localnet identity and protocol v2 parameters) and the three reserve addresses (owner)."""
    owner.execute(
        """INSERT INTO yapbet.chain_network (chain_id, genesis_hash, protocol_version, address_hrp, min_fee,
                  account_creation_fee, max_memo_bytes, max_tx_ttl_ms, second_node_threshold, cursor_height)
           VALUES (%s, %s, 2, 'tyap', %s, %s, 128, 3600000, %s, 0)""",
        (CHAIN_ID, secrets.token_bytes(32), MIN_FEE, ACCOUNT_CREATION_FEE, second_node_threshold),
    )
    reserve = Reserve(hot=tyap_address(), cold=tyap_address(), anchor=tyap_address())
    for role, address in (
        (ReserveRole.HOT, reserve.hot),
        (ReserveRole.COLD, reserve.cold),
        (ReserveRole.ANCHOR, reserve.anchor),
    ):
        owner.execute(
            "INSERT INTO yapbet.reserve_address (address, role, next_nonce) VALUES (%s, %s, 0)", (address, role)
        )
    return reserve


def record_chain_tx(
    owner: Any,
    *,
    sender: str,
    recipient: str | None,
    amount: int,
    fee: int = MIN_FEE,
    nonce: int | None = None,
    memo: bytes = b"",
    height: int | None = None,
) -> bytes:
    """An executed transaction as the gateway's watcher records it (owner stands in for the gateway role)."""
    yap_tx_id = secrets.token_bytes(32)
    if height is None:
        row = owner.execute("SELECT coalesce(max(height), 0) + 1 FROM yapbet.chain_tx").fetchone()
        height = int(row[0])
    if nonce is None:
        row = owner.execute("SELECT coalesce(max(nonce) + 1, 0) FROM yapbet.chain_tx WHERE sender = %s", (sender,))
        nonce = int(row.fetchone()[0])
    owner.execute(
        """INSERT INTO yapbet.chain_tx (yap_tx_id, cometbft_tx_hash, height, tx_index, block_time_ms, op, sender,
                  recipient, amount, fee, nonce, memo)
           VALUES (%s, %s, %s, 0, %s, %s, %s, %s, %s, %s, %s, %s)""",
        (
            yap_tx_id,
            secrets.token_bytes(32),
            height,
            1_700_000_000_000 + height * 1000,
            "TRANSFER" if recipient is not None else "BURN",
            sender,
            recipient,
            amount,
            fee,
            nonce,
            memo,
        ),
    )
    return yap_tx_id


@dataclass(frozen=True)
class Deposit:
    deposit_id: UUID
    yap_tx_id: bytes
    posting: PostingResult


def credit_member_deposit(tx: Tx, owner: Any, reserve: Reserve, user_id: UUID, amount: int) -> Deposit:
    """An inbound transfer to the hot reserve credited to a member (posting P1, ``DEPOSIT_CREDIT`` on arrival).

    The chain fact is committed by ``owner`` first; the deposit row and posting are written in ``tx`` (app role)."""
    yap_tx_id = record_chain_tx(owner, sender=tyap_address(), recipient=reserve.hot, amount=amount)
    singletons = ensure_singleton_accounts(tx)
    member = create_account(tx, AccountKind.MEMBER, user_id)
    deposit_id = uuid7()
    tx.execute(
        "INSERT INTO deposit (id, yap_tx_id, purpose, status, user_id) VALUES (%s, %s, %s, %s, %s)",
        (deposit_id, yap_tx_id, DepositPurpose.MEMBER, DepositStatus.CREDITED, user_id),
    )
    result = post(
        tx,
        PostingKind.DEPOSIT_CREDIT,
        naming.deposit_arrival(yap_tx_id),
        [Entry(singletons[AccountKind.CHAIN_RESERVE], -amount), Entry(member, amount)],
        user_id=user_id,
        deposit_id=deposit_id,
        yap_tx_id=yap_tx_id,
    )
    return Deposit(deposit_id, yap_tx_id, result)
