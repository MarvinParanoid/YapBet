"""Key timeline: pinned root key, rotation chain and key validity (canonical formats §3.4-§3.7, §10.5)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from .encoding import Record, check_profile
from .errors import ErrorCode, fail
from .hashing import record_hash
from .ids import key_id as derive_key_id
from .records import OBJECTS, PAYLOAD_FIELDS, check_envelope, check_fields
from .signing import verify_record_signature


@dataclass(slots=True)
class TimelineKey:
    """One key of the timeline. ``retired_at``/``compromised_since`` are set when a rotation replaces it."""

    key_id: str
    public_key: str
    activated_at: str
    retired_at: str | None = None
    compromised_since: str | None = None
    introduced_by: str | None = None

    def may_sign_at(self, t: str) -> ErrorCode | None:
        """``None`` if the key may sign an object stamped ``t`` (§3.4), else the error code."""
        if t < self.activated_at:
            return ErrorCode.E_KEY_NOT_ACTIVE
        if self.compromised_since is not None and t >= self.compromised_since:
            return ErrorCode.E_KEY_COMPROMISED
        if self.retired_at is not None and t >= self.retired_at:
            return ErrorCode.E_KEY_ROTATED_OUT
        return None


class KeyTimeline:
    """Keys derived from a pinned root key plus verified rotations (procedure (e), §10.5).

    Timestamps compare as strings: the fixed-width timestamp format makes string order equal time order.
    """

    def __init__(self, root_key_id: str, root_public_key: str, root_activated_at: str) -> None:
        check_fields(
            {"key_id": root_key_id, "public_key": root_public_key, "activated_at": root_activated_at},
            OBJECTS["trust_root"],
            "$.trust.root_key",
        )
        if derive_key_id(bytes.fromhex(root_public_key)) != root_key_id:
            raise fail(ErrorCode.E_ROTATION_INVALID, "root key id")
        self.keys: list[TimelineKey] = [TimelineKey(root_key_id, root_public_key, root_activated_at)]
        self._applied: set[str] = set()

    @classmethod
    def from_trust(cls, trust: object) -> KeyTimeline:
        """Build from ``{root_key: {key_id, public_key, activated_at}, rotations: [KEY_ROTATED payloads]}``."""
        check_profile(trust, "$.trust")
        if not isinstance(trust, dict) or "root_key" not in trust:
            raise fail(ErrorCode.E_BAD_VALUE, "$.trust")
        root = trust["root_key"]
        check_fields(root, OBJECTS["trust_root"], "$.trust.root_key")
        assert isinstance(root, dict)
        tl = cls(root["key_id"], root["public_key"], root["activated_at"])
        rotations = trust.get("rotations", [])
        if not isinstance(rotations, list):
            raise fail(ErrorCode.E_BAD_VALUE, "$.trust.rotations")
        for i, payload in enumerate(rotations):
            tl.apply_rotation(payload, f"$.trust.rotations[{i}]")
        return tl

    def get(self, key_id: str) -> TimelineKey | None:
        """The key with this id, or ``None``."""
        for k in self.keys:
            if k.key_id == key_id:
                return k
        return None

    @property
    def current(self) -> TimelineKey:
        """The last key of the timeline."""
        return self.keys[-1]

    def apply_rotation(self, payload: object, path: str = "$") -> str:
        """Apply a ``KEY_ROTATED`` payload ``{rotation, old_key_signature, new_key_signature}`` (§10.5 steps 2-3).

        A statement already applied (same record hash) is skipped. Returns the rotation's record hash (hex).
        Any failed rule raises ``E_ROTATION_INVALID`` (structure errors keep their own codes).
        """
        check_fields(payload, PAYLOAD_FIELDS["KEY_ROTATED"], path)
        assert isinstance(payload, dict)
        rot: Record = payload["rotation"]
        rh = record_hash(rot)
        if rh.hex() in self._applied:
            return rh.hex()
        cur = self.current
        new_pub = rot["new_public_key"]
        ok = (
            rot["old_key_id"] == cur.key_id
            and derive_key_id(bytes.fromhex(new_pub)) == rot["new_key_id"]
            and self.get(rot["new_key_id"]) is None
            and rot["effective_at"] > cur.activated_at
            and (
                rot["compromised_since"] is None or cur.activated_at <= rot["compromised_since"] <= rot["effective_at"]
            )
            and verify_record_signature(bytes.fromhex(cur.public_key), cur.key_id, payload["old_key_signature"], rh)
            and verify_record_signature(bytes.fromhex(new_pub), rot["new_key_id"], payload["new_key_signature"], rh)
        )
        if not ok:
            raise fail(ErrorCode.E_ROTATION_INVALID, path)
        cur.retired_at = rot["effective_at"]
        cur.compromised_since = rot["compromised_since"]
        self.keys.append(TimelineKey(rot["new_key_id"], new_pub, rot["effective_at"], introduced_by=rh.hex()))
        self._applied.add(rh.hex())
        return rh.hex()

    def verify_signed(self, envelope: Mapping[str, object], at: str) -> TimelineKey:
        """Signature of a structurally valid envelope, then key validity at time ``at`` (§4.4, §3.4).

        Order: ``E_UNKNOWN_KEY``, ``E_SIGNATURE_INVALID``, ``E_KEY_NOT_ACTIVE``, ``E_KEY_COMPROMISED``,
        ``E_KEY_ROTATED_OUT``.
        """
        kid = envelope["key_id"]
        sig = envelope["signature"]
        rec = envelope["record"]
        assert isinstance(kid, str)
        assert isinstance(sig, str)
        assert isinstance(rec, dict)
        k = self.get(kid)
        if k is None:
            raise fail(ErrorCode.E_UNKNOWN_KEY, kid)
        if not verify_record_signature(bytes.fromhex(k.public_key), k.key_id, sig, record_hash(rec)):
            raise fail(ErrorCode.E_SIGNATURE_INVALID)
        code = k.may_sign_at(at)
        if code is not None:
            raise fail(code, f"key {kid[:16]} at {at}")
        return k

    def expected_key_set(self, issued_at: str) -> list[Record]:
        """The ``keys`` array a key set issued at ``issued_at`` must carry (§3.7)."""
        want: list[Record] = []
        for k in self.keys:
            if k.activated_at > issued_at:
                continue
            retired = k.retired_at if k.retired_at is not None and k.retired_at <= issued_at else None
            if k.compromised_since is not None and retired:
                status = "COMPROMISED"
            else:
                status = "RETIRED" if retired else "ACTIVE"
            want.append(
                {
                    "key_id": k.key_id,
                    "algorithm": "ED25519",
                    "public_key": k.public_key,
                    "purpose": "LOG_SIGNING",
                    "status": status,
                    "activated_at": k.activated_at,
                    "retired_at": retired,
                    "compromised_since": k.compromised_since if retired else None,
                    "introduced_by": k.introduced_by,
                }
            )
        return want


@dataclass(frozen=True, slots=True)
class KeySetVerification:
    """Result of :func:`verify_key_set`."""

    active_key_id: str
    keys: tuple[Record, ...]


def verify_key_chain(trust: object) -> KeyTimeline:
    """Procedure (e) steps 1-3 (§10.5): the timeline from a pinned root key and rotation payloads."""
    return KeyTimeline.from_trust(trust)


def key_set_core(envelope: object, timeline: KeyTimeline, operator_id: str) -> KeySetVerification:
    """Procedure (e) step 4 on a parsed, profile-checked key-set envelope."""
    env = check_envelope(envelope, "yapbet.key-set/1", "$.key_set")
    rec = env["record"]
    if rec["operator_id"] != operator_id:
        raise fail(ErrorCode.E_CONTEXT_MISMATCH, "operator_id")
    timeline.verify_signed(env, rec["issued_at"])
    want = timeline.expected_key_set(rec["issued_at"])
    if rec["keys"] != want:
        raise fail(ErrorCode.E_KEYSET_MISMATCH)
    active = [k["key_id"] for k in want if k["status"] == "ACTIVE"]
    return KeySetVerification(active_key_id=active[0], keys=tuple(want))


def verify_key_set(envelope: object, timeline: KeyTimeline, *, operator_id: str) -> KeySetVerification:
    """Procedure (e) step 4: a published key set (§3.7) against the timeline (``E_KEYSET_MISMATCH``)."""
    check_profile(envelope)
    return key_set_core(envelope, timeline, operator_id)
