"""Invitation retention with the D57 exception (privacy §5 row 10; M1.5 contracts §8 DEC-7, §9 defect D-7;
T-PRV-24).

Invitations and their uses are personal data of the joining process (who invited whom, when): they are deleted
**90 days after the invitation ended** (expiry or revocation, whichever came first) — **except** the minimum that D57
attribution and SEC-GR1 uniqueness need: a user's **first** ``invitation_use`` row (the one
:func:`yapbet.communities.service.first_join` reads; same ordering ``used_at, invitation_id``) and its ``invitation``
row stay until that user's welcome grant is ``CREDITED`` or **finally** refused (``INVITER_CAP``). Afterwards only
``welcome_grant`` (``invitation_id``, ``inviter_user_id``) keeps the attribution — it holds nothing else — so the
deletion loses nothing a later claim could need: a claim uses the grant row's attribution, and a credited grant is never
decided again (``accept`` treats a user with a grant row as not first).

A user without a grant row (grant eligibility not yet met, frozen, never claimed, or an excluded address) keeps the
first use, because a later claim reads exactly it. Every other use of an ended invitation, and every ended invitation
without a protected use, is deleted.

Runs as ``yapbet_maintenance`` (the only role allowed to delete ``invitation_use``, a retention-only fact table) in one
transaction; idempotent (a rerun deletes nothing new). The worker schedules it with the other retention steps
(integration: ``worker/main.py``).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

RETENTION_DAYS = 90  # privacy §5 row 10 (the SQL below spells it out: statements are literal)
FINAL_REFUSALS = ("INVITER_CAP",)  # ledger.grants.FINAL_REFUSALS


@dataclass(frozen=True, slots=True)
class InvitationPurge:
    uses_deleted: int
    invitations_deleted: int
    uses_protected: int


def purge_invitations(conn: Any) -> InvitationPurge:
    """Delete ended invitations and their uses past the retention period, keeping the D57 attribution (module
    docstring). ``conn`` is a maintenance-role connection; the caller commits (or runs it in autocommit)."""
    uses = conn.execute(
        """WITH protected AS (
             SELECT f.invitation_id, f.user_id
               FROM (SELECT DISTINCT ON (u.user_id) u.invitation_id, u.user_id
                       FROM invitation_use u ORDER BY u.user_id, u.used_at, u.invitation_id) AS f
              WHERE NOT EXISTS (SELECT 1 FROM welcome_grant g WHERE g.user_id = f.user_id
                                  AND (g.status = 'CREDITED' OR g.refusal_reason = 'INVITER_CAP'))),
           ended AS (
             SELECT i.id FROM invitation i
              WHERE least(i.expires_at, coalesce(i.revoked_at, i.expires_at)) < yb_now() - make_interval(days => 90))
           DELETE FROM invitation_use u
            WHERE u.invitation_id IN (SELECT id FROM ended)
              AND NOT EXISTS (SELECT 1 FROM protected p WHERE p.invitation_id = u.invitation_id
                                                          AND p.user_id = u.user_id)"""
    ).rowcount
    invitations = conn.execute(
        """DELETE FROM invitation i
            WHERE least(i.expires_at, coalesce(i.revoked_at, i.expires_at)) < yb_now() - make_interval(days => 90)
              AND NOT EXISTS (SELECT 1 FROM invitation_use u WHERE u.invitation_id = i.id)"""
    ).rowcount
    kept = conn.execute(
        """SELECT count(*) FROM invitation_use u JOIN invitation i ON i.id = u.invitation_id
            WHERE least(i.expires_at, coalesce(i.revoked_at, i.expires_at)) < yb_now() - make_interval(days => 90)"""
    ).fetchone()
    return InvitationPurge(int(uses), int(invitations), int(kept[0]) if kept else 0)
