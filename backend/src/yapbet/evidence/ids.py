"""Member identifiers ``cmid`` and ``pmid`` (canonical formats §3.2) from ``k_member`` (``YAPBET_MEMBER_ID_KEY_FILE``).

``membership_cmid`` rows are written by the communities module (stream E) at join time; every module that puts a
member into a log payload or receipt derives the same value here (one key version, ``k_member.v1``, SEC-K3).
"""

from __future__ import annotations

from uuid import UUID

from yapbet_canonical import derive_cmid, derive_pmid

from yapbet.errors import InternalError

KEY_VERSION = 1


def _key(k_member: bytes | None) -> bytes:
    if k_member is None or len(k_member) != 32:
        raise InternalError("k_member is not configured (YAPBET_MEMBER_ID_KEY_FILE)")
    return k_member


def cmid(k_member: bytes | None, community_id: UUID, user_id: UUID) -> str:
    return derive_cmid(_key(k_member), str(community_id), str(user_id))


def pmid(k_member: bytes | None, market_id: UUID, user_id: UUID) -> str:
    return derive_pmid(_key(k_member), str(market_id), str(user_id))
