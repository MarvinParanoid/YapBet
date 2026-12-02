"""Deployment bootstrap of the chain network and the reserve set R (database design §10; M1.2 contract §2).

Owner-role admin steps (``yapbet_owner`` via ``yapbet_migrator``): only the owner inserts ``chain_network`` and
``reserve_address`` rows (no grant to the application or the gateway). Both are written once per deployment and
then changed only through their guarded columns (the gateway's cursor and nonce allocator, ``retired_at`` here).

Opening balances (accounting §9.2): an address is registered with on-chain balance 0, or with its funding
transaction **above** the watcher's starting cursor, so that it is ingested; ``nonce_baseline`` is the address's
on-chain nonce when YapBet took control. :func:`register_reserve_address` takes both from the caller, who reads them
from the own node; an opening balance never ingested would be a permanent ``SURPLUS``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, LiteralString, Protocol

from psycopg import Cursor
from psycopg.rows import TupleRow

from yapbet.errors import InvalidState, ValidationFailed

ADDRESS_RE = re.compile(r"^tyap1q[02-9ac-hj-np-z]{58}$")
CHAIN_ID_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,30}[a-z0-9])?$")
ROLES = ("HOT", "COLD", "ANCHOR")


class Executor(Protocol):
    def execute(self, query: LiteralString, params: Any = None) -> Cursor[TupleRow]: ...


@dataclass(frozen=True, slots=True)
class NetworkSpec:
    chain_id: str
    genesis_hash: bytes  # 32 bytes (the node's /chain genesis_hash, hex-decoded)
    protocol_version: int
    min_fee: int
    account_creation_fee: int
    max_memo_bytes: int
    max_tx_ttl_ms: int
    second_node_threshold: int  # DEP-4: deposits >= this need a second node
    start_height: int  # the watcher's starting cursor (last block NOT to scan)
    gateway_fee_ceiling: int | None = None  # default: min_fee + account_creation_fee (DDL default 1 001 000)


def register_network(owner: Executor, spec: NetworkSpec) -> bool:
    """Insert the ``chain_network`` singleton. Idempotent for the same identity; a different identity is refused
    (``chain_id``, ``genesis_hash`` and the HRP are immutable). Returns True if inserted."""
    if not CHAIN_ID_RE.fullmatch(spec.chain_id):
        raise ValidationFailed("chain_id: 1–32 lower-case letters, digits and inner hyphens")
    if len(spec.genesis_hash) != 32:
        raise ValidationFailed("genesis_hash is 32 bytes")
    if spec.start_height < 0 or spec.second_node_threshold < 0:
        raise ValidationFailed("start_height and second_node_threshold are non-negative")
    ceiling = spec.gateway_fee_ceiling
    if ceiling is None:
        ceiling = spec.min_fee + spec.account_creation_fee
    row = owner.execute(
        """INSERT INTO yapbet.chain_network (id, chain_id, genesis_hash, protocol_version, address_hrp, min_fee,
                  account_creation_fee, max_memo_bytes, max_tx_ttl_ms, second_node_threshold, gateway_fee_ceiling,
                  cursor_height)
           VALUES (1, %s, %s, %s, 'tyap', %s, %s, %s, %s, %s, %s, %s)
           ON CONFLICT (id) DO NOTHING RETURNING id""",
        (
            spec.chain_id,
            spec.genesis_hash,
            spec.protocol_version,
            spec.min_fee,
            spec.account_creation_fee,
            spec.max_memo_bytes,
            spec.max_tx_ttl_ms,
            spec.second_node_threshold,
            ceiling,
            spec.start_height,
        ),
    ).fetchone()
    if row is not None:
        return True
    existing = owner.execute("SELECT chain_id, genesis_hash FROM yapbet.chain_network WHERE id = 1").fetchone()
    assert existing is not None
    if existing[0] != spec.chain_id or bytes(existing[1]) != spec.genesis_hash:
        raise InvalidState("chain_network already holds another network identity")
    return False


def register_reserve_address(
    owner: Executor, address: str, role: str, *, nonce_baseline: int = 0, balance_cap: int | None = None
) -> bool:
    """Add an address to R (one active address per role). ``nonce_baseline`` = its on-chain nonce now; the
    allocator starts there. Idempotent for the same address and role; returns True if inserted."""
    if not ADDRESS_RE.fullmatch(address):
        raise ValidationFailed("not a tyap address")
    if role not in ROLES:
        raise ValidationFailed(f"role is one of {ROLES}")
    if nonce_baseline < 0:
        raise ValidationFailed("nonce_baseline is non-negative")
    row = owner.execute(
        """INSERT INTO yapbet.reserve_address (address, role, nonce_baseline, next_nonce, balance_cap)
           VALUES (%s, %s, %s, %s, %s) ON CONFLICT (address) DO NOTHING RETURNING address""",
        (address, role, nonce_baseline, nonce_baseline, balance_cap),
    ).fetchone()
    if row is not None:
        return True
    existing = owner.execute("SELECT role FROM yapbet.reserve_address WHERE address = %s", (address,)).fetchone()
    assert existing is not None
    if existing[0] != role:
        raise InvalidState(f"{address} is already registered as {existing[0]}")
    return False


def retire_reserve_address(owner: Executor, address: str) -> None:
    """Retire an address (key rotation): it stays in R for reconciliation, a new address may take its role."""
    owner.execute(
        "UPDATE yapbet.reserve_address SET retired_at = clock_timestamp() WHERE address = %s AND retired_at IS NULL",
        (address,),
    )
