"""DEP-4: large deposits need a second, independent node (state machines §11.1, accounting §4.4, T-CHAIN-11).

For every recorded **inbound** ``chain_tx`` with ``amount ≥ chain_network.second_node_threshold`` and no
confirmation yet, ask the second node (another full node or validator of the same network, never an explorer)
whether the same ``tx_id`` executed at the same height and index with code 0. On agreement the gateway sets
``chain_tx.second_node_confirmed_at`` (its only writable column, set once by the trigger); ``chain_ingest`` then
credits the deposit. Anything else — node unreachable, another network, a different inclusion — leaves it
unconfirmed (the deposit stays ``SEEN``; reconciliation counts it as unposted).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from yapbet_gateway.adapter import ChainAdapter
from yapbet_gateway.db import Connection, transaction
from yapbet_gateway.errors import ChainUnavailable

from .core import read_network

log = logging.getLogger("yapbet_gateway.watcher.second_node")


@dataclass
class SecondNodeReport:
    confirmed: list[str] = field(default_factory=list)
    unconfirmed: list[str] = field(default_factory=list)
    unavailable: bool = False


def confirm_large_deposits(conn: Connection, second: ChainAdapter, *, limit: int = 100) -> SecondNodeReport:
    report = SecondNodeReport()
    network = read_network(conn)
    with transaction(conn):
        rows = conn.execute(
            """SELECT t.yap_tx_id, t.height, t.tx_index FROM chain_tx t CROSS JOIN chain_network n
                WHERE t.second_node_confirmed_at IS NULL AND t.amount >= n.second_node_threshold
                  AND t.recipient IN (SELECT address FROM reserve_address)
                  AND t.sender NOT IN (SELECT address FROM reserve_address)
                ORDER BY t.height, t.tx_index LIMIT %s""",
            (limit,),
        ).fetchall()
    if not rows:
        return report
    try:
        ident = second.network_identity()
    except ChainUnavailable:
        report.unavailable = True
        report.unconfirmed = [bytes(r[0]).hex() for r in rows]
        return report
    if ident.chain_id != network.chain_id or bytes.fromhex(ident.genesis_hash) != network.genesis_hash:
        log.error("second node %s is on another network: no DEP-4 confirmation", second.name)
        report.unconfirmed = [bytes(r[0]).hex() for r in rows]
        return report
    for tid, height, index in rows:
        hexid = bytes(tid).hex()
        try:
            inc = second.tx_inclusions(hexid)
        except ChainUnavailable:
            report.unavailable = True
            report.unconfirmed.append(hexid)
            continue
        ok = inc.executed and any(i.height == height and i.index == index and i.code == 0 for i in inc.inclusions)
        if not ok:
            report.unconfirmed.append(hexid)
            continue
        with transaction(conn):
            conn.execute(
                """UPDATE chain_tx SET second_node_confirmed_at = clock_timestamp()
                    WHERE yap_tx_id = %s AND second_node_confirmed_at IS NULL""",
                (bytes(tid),),
            )
        report.confirmed.append(hexid)
    return report
