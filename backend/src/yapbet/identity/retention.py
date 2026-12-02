"""Retention of the authentication tables (privacy §5 rows 4, 5, 8; auth SEC-L6, SEC-PK5, SEC-AL3; M1.5 defect D-7,
stream A part). Run by the worker's ``retention`` step as the maintenance role (``yapbet_maintenance`` has the
``DELETE`` grants; the step is wired by the integration).

=====================  ==========================================================================================
``login_request``      deleted 24 h after expiry (a confirmed operator reassignment extends its own expiry to its
                       application time + 7 days, so it survives until applied)
``user_session``       deleted 30 days after revocation or expiry (its challenges cascade)
``webauthn_challenge`` deleted 24 h after expiry (5-minute TTL; the rows only serve single use)
``ip_hash_key``        keys older than the previous month destroyed (``key = NULL``), SEC-AL3
=====================  ==========================================================================================

Idempotent (a rerun deletes nothing more) and reported as counts only (PRV-D3). ``rate_counter`` (longest window
+ 48 h) and ``outbox_message`` (30 days after sending) belong to ``platform/limits.py`` (``purge_expired``) and
``notifications/outbox.py`` (``purge_finished``), added at the M1.5 integration (CR-A4); the worker's retention step
runs all of them.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from psycopg import Connection

from yapbet.identity import ip_hashing


@dataclass(frozen=True, slots=True)
class Report:
    login_requests: int
    sessions: int
    challenges: int
    ip_hash_keys_destroyed: int


def run(conn: Connection[Any]) -> Report:
    """One retention pass in the caller's transaction (maintenance role)."""
    lr = conn.execute("DELETE FROM login_request WHERE expires_at < yb_now() - interval '24 hours'").rowcount
    us = conn.execute(
        """DELETE FROM user_session
            WHERE coalesce(revoked_at, least(idle_expires_at, absolute_expires_at)) < yb_now() - interval '30 days'"""
    ).rowcount
    wc = conn.execute("DELETE FROM webauthn_challenge WHERE expires_at < yb_now() - interval '24 hours'").rowcount
    return Report(lr, us, wc, ip_hashing.destroy_expired(conn))
