"""Changing an account's address (shared by the self-service email change and the operator reassignment, SEC-E4,
SEC-R3): the SEC-W8 security hold and the grant e-mail identifiers of the old address (SEC-GR1 as amended by D75,
"first successful issuance wins"; M1.5 carry-over 5, applied at the M1.6 integration).

D75 at an address change (M1.6 contracts §7.3 O5): the old address's hash becomes

* GRANTED to the account (``grant_email_exclusion``) if the account's welcome grant was **credited** — it can never
  fund another grant;
* PROVISIONAL (``grant_email_provisional``) otherwise — it excludes nobody (a temporary refusal or a pending decision
  is never an issuance); if the account is credited later, the credit promotes it to GRANTED in the crediting
  transaction (``communities.service.record_credited_identifiers``), unless another account was credited with it
  first (then this account is refused ``NOT_ELIGIBLE``).

No raw historical address is stored, only ``k_member``-keyed hashes. The change takes the advisory locks of the old
and the new hash (``evidence.grant_email.lock``, ascending, ``LockLevel.GRANT_EMAIL``) **before** it updates the
address, so it serialises with any crediting transaction that holds one of them: a credit either sees the change
committed (and then the new identifiers) or runs to completion before the change records the old hash.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import timedelta
from uuid import UUID

import psycopg

from yapbet.db.tx import Tx
from yapbet.evidence import grant_email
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


def lock_addresses(tx: Tx, k_member: bytes | None, emails: Iterable[str]) -> None:
    """D75: the grant e-mail locks of ``emails`` (old and new addresses of every change in the transaction), taken once
    and in ascending order before any address is updated."""
    grant_email.lock(tx, [grant_email_hash(k_member, e) for e in emails])


def exclude_old_address_from_grants(tx: Tx, k_member: bytes | None, user_id: UUID, old_email: str) -> None:
    """Record the old address's hash (module docstring); the caller holds its lock (:func:`lock_addresses`)."""
    digest = grant_email_hash(k_member, old_email)
    credited = tx.execute(
        "SELECT 1 FROM welcome_grant WHERE user_id = %s AND status = 'CREDITED'", (user_id,)
    ).fetchone()
    if credited is None:
        grant_email.record_provisional(tx, user_id, digest)
        return
    # GRANTED to this account; if another account already holds it (it was credited with it first) nothing changes
    tx.execute(
        "INSERT INTO grant_email_exclusion (email_hash, user_id) VALUES (%s, %s) ON CONFLICT (email_hash) DO NOTHING",
        (digest, user_id),
    )
