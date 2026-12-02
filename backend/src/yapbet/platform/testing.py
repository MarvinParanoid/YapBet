"""Test-only effect used by the test endpoint and the test job kinds (enabled only with YAPBET_ENVIRONMENT=test).

``test_effect`` exists only in test databases: the test harness creates it as the owner (tests/support/testdb.py).
Production code paths never reference it.
"""

from __future__ import annotations

from uuid import UUID, uuid7

from psycopg_pool import ConnectionPool

from yapbet.db.tx import Tx


def record_effect(tx: Tx, *, source: str, label: str, principal: UUID) -> UUID:
    effect_id = uuid7()
    tx.execute(
        "INSERT INTO test_effect (id, source, label, principal, created_at) VALUES (%s, %s, %s, %s, yb_now())",
        (effect_id, source, label, principal),
    )
    return effect_id


def ensure_test_principal(pool: ConnectionPool, principal: UUID) -> None:
    """Make the test principal an ``app_user`` (idempotency records and outbox messages reference ``app_user``
    since revision 0003). Its own short transaction, before the idempotent request transaction; test mode only."""
    with pool.connection() as conn:
        conn.execute(
            """INSERT INTO app_user
                 (id, email, display_name, locale, age_confirmed_at, terms_version, terms_accepted_at)
               VALUES (%s, %s, 'Test principal', 'en', now(), 'test', now()) ON CONFLICT DO NOTHING""",
            (principal, f"{principal}@test.invalid"),
        )
