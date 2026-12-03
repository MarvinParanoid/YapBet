"""Outcome proposals, evidence, disputes, claims and verdicts (state machines M9, M11, M14, H8; canonical formats
§5.7) — the writer of ``resolution``, ``evidence_item``, ``dispute``, ``dispute_claim`` and ``dispute_verdict``.

Everything runs in the caller's transaction after its item lock; the callers (``markets``, ``challenges``) own the
status transitions and the log entries.

Evidence in M1.3 is ``LINK`` (http/https URL) or ``NOTE`` (text ≤ 2000); each item is stored with
``content_hash = SHA-256(NFC UTF-8 content)`` and described by a salted ``yapbet.evidence/1`` record whose record
hash is what the log commits to (``evidence_hashes``, ``claim_hash``). The record's salt is stored with the row
(``evidence_item.descriptor_salt``, ``dispute_claim.claim_salt``; revision 0007, contracts §13 G-10) so the descriptor
can be re-presented to members later; it is never logged.
"""

from __future__ import annotations

import hashlib
import secrets
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid7

from yapbet_canonical import build_record, record_hash

from yapbet.db.tx import Tx
from yapbet.errors import InternalError
from yapbet.resolution.common import Executor, fmt

DECIDER_HOURS = 72


@dataclass(frozen=True, slots=True)
class EvidenceIn:
    kind: str  # LINK | NOTE
    content: str  # the URL or the note text


def nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


def new_salt() -> bytes:
    """32 bytes from the OS CSPRNG (canonical formats §8.1)."""
    return secrets.token_bytes(32)


def descriptor_hash(
    *,
    community_id: UUID,
    item_type: str,
    item_id: UUID,
    kind: str,
    content: str,
    added_by: str,
    added_at: datetime,
    salt: bytes,
) -> str:
    """``record_hash`` of the ``yapbet.evidence/1`` descriptor with ``salt`` (hex)."""
    record = build_record(
        "yapbet.evidence/1",
        community_id=str(community_id),
        item_type=item_type,
        item_id=str(item_id),
        kind=kind,
        content_sha256=hashlib.sha256(nfc(content).encode("utf-8")).hexdigest(),
        media_type=None,
        added_by=added_by,
        added_at=fmt(added_at),
        salt=salt.hex(),
    )
    return record_hash(record).hex()


def add_evidence(
    tx: Tx,
    items: list[EvidenceIn],
    *,
    community_id: UUID,
    item_type: str,
    item_id: UUID,
    user_id: UUID,
    added_by: str,
    t: datetime,
    resolution_id: UUID | None = None,
    claim_id: UUID | None = None,
) -> list[str]:
    """Insert the evidence items (in order) and return their descriptor hashes in the same order."""
    hashes: list[str] = []
    for ev in items:
        content = nfc(ev.content)
        salt = new_salt()
        tx.execute(
            """INSERT INTO evidence_item (id, community_id, resolution_id, dispute_claim_id, added_by_user_id, kind,
                                          url, note, content_hash, created_at, descriptor_salt)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
            (
                uuid7(),
                community_id,
                resolution_id,
                claim_id,
                user_id,
                ev.kind,
                content if ev.kind == "LINK" else None,
                content if ev.kind == "NOTE" else None,
                hashlib.sha256(content.encode("utf-8")).digest(),
                t,
                salt,
            ),
        )
        hashes.append(
            descriptor_hash(
                community_id=community_id,
                item_type=item_type,
                item_id=item_id,
                kind=ev.kind,
                content=content,
                added_by=added_by,
                added_at=t,
                salt=salt,
            )
        )
    return hashes


def insert_resolution(
    tx: Tx,
    *,
    community_id: UUID,
    proposer_id: UUID,
    outcome: str,
    t: datetime,
    window_ends_at: datetime,
    market_id: UUID | None = None,
    challenge_id: UUID | None = None,
    event_time: datetime | None = None,
) -> UUID:
    resolution_id = uuid7()
    tx.execute(
        """INSERT INTO resolution (id, community_id, market_id, challenge_id, proposer_user_id, outcome, event_time,
                                   t, window_ends_at)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
        (resolution_id, community_id, market_id, challenge_id, proposer_id, outcome, event_time, t, window_ends_at),
    )
    return resolution_id


@dataclass(frozen=True, slots=True)
class Resolution:
    id: UUID
    proposer_id: UUID
    outcome: str
    t: datetime
    window_ends_at: datetime
    event_time: datetime | None = None  # M1.8 (A5): the proposal's optional event time (markets only, never INVALID)


def resolution_of(
    db: Executor, *, market_id: UUID | None = None, challenge_id: UUID | None = None
) -> Resolution | None:
    row = db.execute(
        """SELECT id, proposer_user_id, outcome, t, window_ends_at, event_time FROM resolution
            WHERE (market_id = %s AND %s::uuid IS NOT NULL) OR (challenge_id = %s AND %s::uuid IS NOT NULL)""",
        (market_id, market_id, challenge_id, challenge_id),
    ).fetchone()
    if row is None:
        return None
    return Resolution(UUID(str(row[0])), UUID(str(row[1])), str(row[2]), row[3], row[4], row[5])


def open_market_dispute(
    tx: Tx,
    *,
    community_id: UUID,
    market_id: UUID,
    resolution_id: UUID,
    reviewer_id: UUID | None,
    claimant_id: UUID,
    ground: str,
    reason: str,
    t: datetime,
    claim_salt: bytes,
) -> tuple[UUID, UUID, datetime | None]:
    """M11 (M1.3 contracts §8.3; M1.8 D107): the dispute and its first claim. With an eligible named reviewer the
    step is ``NAMED_REVIEWER`` with ``decider_deadline = t + 72 h``; without one (``reviewer_id is None``) the
    dispute has no decider step yet — the caller opens the vote in the same transaction (:func:`open_vote`) or leaves
    the dispute for the time engine to void (``NO_ELIGIBLE_REVIEWER``). Returns ``(dispute_id, claim_id,
    decider_deadline or None)``."""
    dispute_id, claim_id = uuid7(), uuid7()
    deadline = None if reviewer_id is None else t + timedelta(hours=DECIDER_HOURS)
    tx.execute(
        """INSERT INTO dispute (id, community_id, resolution_id, market_id, status, opened_at, decider_step,
                                decider_user_id, decider_deadline)
           VALUES (%s, %s, %s, %s, 'OPEN', %s, %s, %s, %s)""",
        (
            dispute_id,
            community_id,
            resolution_id,
            market_id,
            t,
            None if reviewer_id is None else "NAMED_REVIEWER",
            reviewer_id,
            deadline,
        ),
    )
    tx.execute(
        """INSERT INTO dispute_claim (id, dispute_id, community_id, user_id, criterion, reason, t, claim_salt)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
        (claim_id, dispute_id, community_id, claimant_id, ground, nfc(reason), t, claim_salt),
    )
    return dispute_id, claim_id, deadline


@dataclass(frozen=True, slots=True)
class Dispute:
    id: UUID
    status: str
    opened_at: datetime
    decider_step: str | None
    decider_id: UUID | None
    decider_deadline: datetime | None
    decided_at: datetime | None
    vote_ends_at: datetime | None = None  # M1.8: set exactly while the dispute is VOTING (DDL check)
    resolution_id: UUID | None = None


def dispute_of_market(db: Executor, market_id: UUID) -> Dispute | None:
    row = db.execute(
        """SELECT id, status, opened_at, decider_step, decider_user_id, decider_deadline, decided_at, vote_ends_at,
                  resolution_id
             FROM dispute WHERE market_id = %s""",
        (market_id,),
    ).fetchone()
    if row is None:
        return None
    return Dispute(
        UUID(str(row[0])),
        str(row[1]),
        row[2],
        row[3],
        None if row[4] is None else UUID(str(row[4])),
        row[5],
        row[6],
        row[7],
        UUID(str(row[8])),
    )


def claimants(db: Executor, dispute_id: UUID) -> list[UUID]:
    rows = db.execute("SELECT user_id FROM dispute_claim WHERE dispute_id = %s ORDER BY t, id", (dispute_id,))
    return [UUID(str(r[0])) for r in rows.fetchall()]


def decide(
    tx: Tx,
    *,
    community_id: UUID,
    dispute_id: UUID,
    decider_id: UUID | None,
    decision: str,
    outcome: str,
    reason: str | None,
    t: datetime,
) -> None:
    """M14/M15: the verdict row (``decider_id`` is ``None`` when a vote decided) and the dispute ``DECIDED``."""
    tx.execute(
        """INSERT INTO dispute_verdict (dispute_id, community_id, decided_by_user_id, decision, outcome, event_time,
                                        reason, t)
           VALUES (%s, %s, %s, %s, %s, NULL, %s, %s)""",
        (dispute_id, community_id, decider_id, decision, outcome, None if reason is None else nfc(reason), t),
    )
    tx.execute(
        "UPDATE dispute SET status = 'DECIDED', decided_at = %s, vote_ends_at = NULL WHERE id = %s", (t, dispute_id)
    )  # a vote's deadline stays in the log: the DDL ties vote_ends_at to VOTING (dispute_check2)


def close_without_verdict(tx: Tx, dispute_id: UUID, t: datetime) -> None:
    """An event void (M16, M7, M8, closure) ends a dispute ``DECIDED`` without a verdict row (as H15 does for
    challenges). ``vote_ends_at`` is cleared: the DDL ties it to the ``VOTING`` status (``dispute_check2``); the vote's
    deadline stays in the log (``DISPUTE_DECIDER_ASSIGNED.deadline``)."""
    tx.execute(
        "UPDATE dispute SET status = 'DECIDED', decided_at = %s, vote_ends_at = NULL WHERE id = %s", (t, dispute_id)
    )


def open_vote(tx: Tx, *, dispute_id: UUID, vote_ends_at: datetime) -> None:
    """Move a dispute to its vote stage (D107; DDL: ``VOTING`` iff ``vote_ends_at`` set and step ``VOTE``). The named
    reviewer, if any, stays recorded in the log only; the row no longer names a decider."""
    tx.execute(
        """UPDATE dispute SET status = 'VOTING', decider_step = 'VOTE', decider_user_id = NULL, decider_deadline = NULL,
                  vote_ends_at = %s WHERE id = %s""",
        (vote_ends_at, dispute_id),
    )


@dataclass(frozen=True, slots=True)
class Vote:
    user_id: UUID
    vote: str
    t: datetime
    salt: bytes


def insert_vote(
    tx: Tx, *, dispute_id: UUID, community_id: UUID, user_id: UUID, vote: str, t: datetime, salt: bytes
) -> None:
    """One final vote per member (``PRIMARY KEY (dispute_id, user_id)``). Eligibility and the deadline are the caller's
    (stream A's ``castDisputeVote``); the row is a fact and is never updated."""
    tx.execute(
        """INSERT INTO dispute_vote (dispute_id, community_id, user_id, vote, t, salt)
           VALUES (%s, %s, %s, %s, %s, %s)""",
        (dispute_id, community_id, user_id, vote, t, salt),
    )


def votes_of(db: Executor, dispute_id: UUID) -> list[Vote]:
    """The recorded votes in ``(t, user_id)`` order; the canonical order (``cast_at``, voter cmid) is the caller's."""
    rows = db.execute(
        "SELECT user_id, vote, t, salt FROM dispute_vote WHERE dispute_id = %s ORDER BY t, user_id", (dispute_id,)
    ).fetchall()
    return [Vote(UUID(str(r[0])), str(r[1]), r[2], bytes(r[3])) for r in rows]


def nominate(
    tx: Tx, *, dispute_id: UUID, community_id: UUID, by_user_id: UUID, nominee_user_id: UUID, t: datetime
) -> UUID:
    """H13 (M1.8 granted helper, writer of ``challenge_decider_nomination``): append one party's nomination. Rows are
    facts and never updated; a party's **latest** row counts (:func:`latest_nominations`). Eligibility, the deadline and
    the assignment are the caller's (``challenges/disputes.py``)."""
    nomination_id = uuid7()
    tx.execute(
        """INSERT INTO challenge_decider_nomination (id, dispute_id, community_id, by_user_id, nominee_user_id, t)
           VALUES (%s, %s, %s, %s, %s, %s)""",
        (nomination_id, dispute_id, community_id, by_user_id, nominee_user_id, t),
    )
    return nomination_id


def latest_nominations(db: Executor, dispute_id: UUID) -> dict[UUID, UUID]:
    """``{party: nominee}`` — each party's most recent nomination of the dispute."""
    rows = db.execute(
        """SELECT DISTINCT ON (by_user_id) by_user_id, nominee_user_id FROM challenge_decider_nomination
            WHERE dispute_id = %s ORDER BY by_user_id, t DESC, id DESC""",
        (dispute_id,),
    ).fetchall()
    return {UUID(str(r[0])): UUID(str(r[1])) for r in rows}


def verdict(db: Executor, dispute_id: UUID) -> dict[str, Any] | None:
    row = db.execute(
        "SELECT decided_by_user_id, decision, outcome, reason, t FROM dispute_verdict WHERE dispute_id = %s",
        (dispute_id,),
    ).fetchone()
    if row is None:
        return None
    return {
        "decider": None if row[0] is None else UUID(str(row[0])),
        "decision": str(row[1]),
        "outcome": str(row[2]),
        "reason": row[3],
        "t": row[4],
    }


def evidence_rows(
    db: Executor, *, resolution_id: UUID | None = None, claim_id: UUID | None = None
) -> list[dict[str, Any]]:
    """Evidence items in insertion order (uuid7 ids): ``{id, kind, url, note, user_id, t, content_hash}``."""
    rows = db.execute(
        """SELECT id, kind, url, note, added_by_user_id, created_at, content_hash FROM evidence_item
            WHERE (resolution_id = %s AND %s::uuid IS NOT NULL) OR (dispute_claim_id = %s AND %s::uuid IS NOT NULL)
            ORDER BY id""",
        (resolution_id, resolution_id, claim_id, claim_id),
    ).fetchall()
    return [
        {
            "id": UUID(str(r[0])),
            "kind": str(r[1]),
            "url": r[2],
            "note": r[3],
            "user_id": UUID(str(r[4])),
            "t": r[5],
            "content_hash": bytes(r[6]).hex(),
        }
        for r in rows
    ]


def evidence_view(
    rows: list[dict[str, Any]],
    refs: dict[UUID, dict[str, Any]],
    attached_to: str,
    logged: list[str] | None,
    *,
    pseudonyms: dict[UUID, int] | None = None,
) -> list[dict[str, Any]]:
    """``Evidence`` objects; ``content_hash`` is the descriptor hash committed in the log where the log lists the
    items (``logged``, same order), else the SHA-256 of the content.

    ``pseudonyms`` (names-hidden markets, M1.6 integration CR-B5): every item is attributed by its author's market
    pseudonym (``{"author_kind": "PSEUDONYM", "pseudonym": n}``) and ``refs`` is not consulted — an author without a
    label is an ``InternalError`` rather than a member reference (no identity leaves a names-hidden market)."""
    out = []
    for i, r in enumerate(rows):
        if pseudonyms is not None:
            label = pseudonyms.get(r["user_id"])
            if label is None:
                raise InternalError("names-hidden evidence author without a pseudonym")
            added_by: dict[str, Any] = {"author_kind": "PSEUDONYM", "pseudonym": label}
        else:
            added_by = {"author_kind": "MEMBER", "member": refs[r["user_id"]]}
        item: dict[str, Any] = {
            "evidence_id": str(r["id"]),
            "kind": r["kind"],
            "state": "VISIBLE",
            "added_by": added_by,
            "added_at": fmt(r["t"]),
            "attached_to": attached_to,
            "content_hash": logged[i] if logged is not None and i < len(logged) else r["content_hash"],
        }
        if r["kind"] == "LINK" and r["url"] is not None:
            item["url"] = r["url"]
        if r["kind"] == "NOTE" and r["note"] is not None:
            item["text"] = r["note"]
        out.append(item)
    return out
