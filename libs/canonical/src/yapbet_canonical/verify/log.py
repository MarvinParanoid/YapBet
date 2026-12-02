"""Procedure (b): a log segment against signed heads, and head comparison (canonical formats §10.2)."""

from __future__ import annotations

from dataclasses import dataclass, field

from ..encoding import Record, check_profile
from ..errors import ErrorCode, fail
from ..hashing import ZERO_HASH, payload_hash, record_hash
from ..keys import KeyTimeline
from ..records import check_envelope, check_log_item


@dataclass(frozen=True, slots=True)
class LogVerification:
    """Result of :func:`verify_log`.

    ``verified_to`` is the highest index covered by a valid head (``None`` if no head was given); entries after
    it are unverified. ``entry_hashes`` maps every index of the segment to its computed ``entry_hash``.
    ``withheld`` lists indexes whose payload was absent (reported as unverified content, §6.5).
    """

    verified_to: int | None
    last_entry_hash: str
    entry_hashes: dict[int, str] = field(default_factory=dict)
    withheld: tuple[int, ...] = ()


def _walk_community(v: object, community_id: str, path: str) -> None:
    if isinstance(v, dict):
        if "community_id" in v and v["community_id"] != community_id:
            raise fail(ErrorCode.E_CONTEXT_MISMATCH, path)
        for k, x in v.items():
            _walk_community(x, community_id, f"{path}.{k}")
    elif isinstance(v, list):
        for i, x in enumerate(v):
            _walk_community(x, community_id, f"{path}[{i}]")


def log_core(
    entries: object,
    heads: object,
    *,
    community_id: str,
    start_index: int,
    start_prev_hash: str,
    timeline: KeyTimeline,
    operator_id: str,
) -> LogVerification:
    """Steps 1-6 of §10.2 on profile-checked inputs. ``KEY_ROTATED`` entries extend ``timeline`` in place."""
    if not isinstance(entries, list) or not isinstance(heads, list):
        raise fail(ErrorCode.E_BAD_VALUE, "entries/heads")
    prev, expect, last_t = start_prev_hash, start_index, None
    hashes: dict[int, str] = {}
    rotated_at: dict[str, int] = {}
    withheld: list[int] = []
    for i, it in enumerate(entries):
        path = f"$.entries[{i}]"
        item = check_log_item(it, path)
        e: Record = item["entry"]
        p = item["payload"]
        if e["community_id"] != community_id:
            raise fail(ErrorCode.E_CONTEXT_MISMATCH, path)
        if int(e["index"]) != expect:
            raise fail(ErrorCode.E_CHAIN_INDEX, f"{path}: expected {expect}")
        if e["prev_hash"] != prev:
            raise fail(ErrorCode.E_CHAIN_LINK, path)
        if last_t is not None and e["logged_at"] < last_t:
            raise fail(ErrorCode.E_TIME_ORDER, path)
        if p is None:
            if e["type"] == "KEY_ROTATED":
                raise fail(ErrorCode.E_BAD_VALUE, f"{path}: KEY_ROTATED payload cannot be withheld")
            withheld.append(expect)
        else:
            if payload_hash(p).hex() != e["payload_hash"]:
                raise fail(ErrorCode.E_HASH_MISMATCH, f"{path}.payload")
            _walk_community(p, community_id, f"{path}.payload")
            if e["type"] == "KEY_ROTATED":
                rot = p["rotation"]
                if rot["effective_at"] > e["logged_at"] or rot["operator_id"] != operator_id:
                    raise fail(ErrorCode.E_ROTATION_INVALID, path)
                timeline.apply_rotation(p, path)
                rotated_at.setdefault(rot["old_key_id"], expect)
        h = record_hash(e).hex()
        hashes[expect] = h
        prev, last_t, expect = h, e["logged_at"], expect + 1
    verified_to: int | None = None
    for i, env in enumerate(heads):
        path = f"$.heads[{i}]"
        check_envelope(env, "yapbet.head/1", path)
        r: Record = env["record"]
        if r["community_id"] != community_id:
            raise fail(ErrorCode.E_CONTEXT_MISMATCH, path)
        timeline.verify_signed(env, r["signed_at"])
        idx = int(r["index"])
        if env["key_id"] in rotated_at and idx >= rotated_at[env["key_id"]]:
            raise fail(ErrorCode.E_KEY_ROTATED_OUT, f"{path}: index after rotation")
        if hashes.get(idx) != r["entry_hash"]:
            raise fail(ErrorCode.E_HEAD_MISMATCH, path)
        verified_to = idx if verified_to is None else max(verified_to, idx)
    return LogVerification(verified_to=verified_to, last_entry_hash=prev, entry_hashes=hashes, withheld=tuple(withheld))


def verify_log(
    entries: object,
    heads: object,
    timeline: KeyTimeline,
    *,
    community_id: str,
    operator_id: str,
    start_index: int = 0,
    start_prev_hash: str = ZERO_HASH,
) -> LogVerification:
    """Verify log items ``start_index...`` against signed heads (§10.2 steps 1-6).

    ``start_prev_hash`` is 64 zeros for index 0, or the ``entry_hash`` of a trusted head at ``start_index - 1``.
    ``operator_id`` is the deployment every ``KEY_ROTATED`` statement must name.
    """
    check_profile(entries)
    check_profile(heads)
    return log_core(
        entries,
        heads,
        community_id=community_id,
        start_index=start_index,
        start_prev_hash=start_prev_hash,
        timeline=timeline,
        operator_id=operator_id,
    )


@dataclass(frozen=True, slots=True)
class HeadComparison:
    """``comparable`` is true iff both heads are for the same index (and then they agree)."""

    comparable: bool


def compare_heads(a: object, b: object, timeline: KeyTimeline) -> HeadComparison:
    """Equivocation check of §10.2 step 7: two valid heads of one index must carry the same ``entry_hash``."""
    check_profile(a)
    check_profile(b)
    for env in (a, b):
        e = check_envelope(env, "yapbet.head/1")
        timeline.verify_signed(e, e["record"]["signed_at"])
    assert isinstance(a, dict)
    assert isinstance(b, dict)
    ra, rb = a["record"], b["record"]
    if ra["community_id"] != rb["community_id"]:
        raise fail(ErrorCode.E_CONTEXT_MISMATCH)
    if ra["index"] == rb["index"] and ra["entry_hash"] != rb["entry_hash"]:
        raise fail(ErrorCode.E_EQUIVOCATION, f"index {ra['index']}")
    return HeadComparison(comparable=ra["index"] == rb["index"])
