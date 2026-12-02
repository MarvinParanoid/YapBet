"""Member identifiers ``cmid`` and ``pmid`` (canonical formats §3.2) from ``k_member`` (``YAPBET_MEMBER_ID_KEY_FILE``),
and the API's ``MemberRef.member_id`` / ``avatar_hue`` derived from the ``cmid`` (api.md §8.7).

``member_id`` is the community-scoped opaque id of a member — never the user id, different in every community because
the ``cmid`` is: ``UUIDv8(SHA-256("yapbet/v1/member-id" ‖ cmid)[0..16))``; ``avatar_hue`` =
``uint16be(SHA-256("yapbet/v1/avatar-hue" ‖ cmid)[0..2]) mod 360``. (M1.3 integration: one definition for streams E
and F, replacing their two identical local copies.)

``membership_cmid`` rows are written by the communities module (stream E) at join time; every module that puts a
member into a log payload or receipt derives the same value here (one key version, ``k_member.v1``, SEC-K3).
"""

from __future__ import annotations

import hashlib
import hmac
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


def member_id_of(cmid_text: str) -> UUID:
    """The API ``member_id`` of a ``cmid``."""
    return UUID(bytes=hashlib.sha256(b"yapbet/v1/member-id" + cmid_text.encode("ascii")).digest()[:16], version=8)


def avatar_hue_of(cmid_text: str) -> int:
    return int.from_bytes(hashlib.sha256(b"yapbet/v1/avatar-hue" + cmid_text.encode("ascii")).digest()[:2]) % 360


def member_id(k_member: bytes | None, community_id: UUID, user_id: UUID) -> UUID:
    return member_id_of(cmid(k_member, community_id, user_id))


def grant_email_hash(k_member: bytes | None, normalized_email: str) -> bytes:
    """M1.5 (revision 0008 g, SEC-GR1): the key of ``grant_email_exclusion`` —
    ``HMAC-SHA-256(k_member, "yapbet/v1/grant-email" ‖ normalised address)``. Keyed with ``k_member`` (rotated only on
    compromise, SEC-K3) rather than ``k_session`` (rotated yearly), so the list survives session-key rotations. The
    address must already be normalised (``identity.emails.normalize``); compare case-insensitively like
    ``app_user_email_uq`` by lower-casing here."""
    return hmac.new(_key(k_member), b"yapbet/v1/grant-email" + normalized_email.lower().encode("utf-8"),
                    hashlib.sha256).digest()  # fmt: skip
