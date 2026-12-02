"""Changing an account's address (shared by the self-service email change and the operator reassignment, SEC-E4,
SEC-R3): the SEC-W8 security hold and the SEC-GR1 grant exclusion of the old address."""

from __future__ import annotations

from datetime import timedelta
from uuid import UUID

import psycopg

from yapbet.db.tx import Tx
from yapbet.evidence.ids import grant_email_hash

SECURITY_HOLD = timedelta(hours=24)


def set_address(tx: Tx, user_id: UUID, new_email: str) -> bool:
    """Change the address and start the SEC-W8 hold; ``False`` if another account holds it (unique index race)."""
    try:
        with tx.conn.transaction():  # a savepoint: the unique violation must not abort the whole transaction
            tx.execute(
                """UPDATE app_user SET email = %s, security_hold_until = yb_now() + %s
                    WHERE id = %s AND status IN ('ACTIVE', 'SUSPENDED')""",
                (new_email, SECURITY_HOLD, user_id),
            )
    except psycopg.errors.UniqueViolation:
        return False
    return True


def exclude_old_address_from_grants(tx: Tx, k_member: bytes | None, user_id: UUID, old_email: str) -> None:
    """SEC-GR1 (0008 g): an account with a welcome-grant record keeps its old address out of a second grant."""
    if tx.execute("SELECT 1 FROM welcome_grant WHERE user_id = %s", (user_id,)).fetchone() is None:
        return
    tx.execute(
        "INSERT INTO grant_email_exclusion (email_hash, user_id) VALUES (%s, %s) ON CONFLICT (email_hash) DO NOTHING",
        (grant_email_hash(k_member, old_email), user_id),
    )
