"""Stream A (M1.6) test helpers: communities with 4+ members, subject markets, staff sessions, lock-wait races and the
log/audit counters the lifecycle tests compare. Test-only; nothing here is production code."""

from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

from fastapi.testclient import TestClient

from tests.markets.world import Member, World, market_body
from tests.support.auth import TestSession, login
from tests.support.factories import create_staff

STRIP = ("request_id", "instance", "server_time")


def problem(resp: Any, status: int, code: str, reason: str | None = None) -> dict[str, Any]:
    assert resp.status_code == status, resp.text
    body: dict[str, Any] = resp.json()
    assert body["code"] == code, body
    if reason is not None:
        assert body.get("params", {}).get("reason") == reason, body
    return body


def same_404(a: Any, b: Any) -> None:
    assert a.status_code == b.status_code == 404, (a.text, b.text)
    assert {k: v for k, v in a.json().items() if k not in STRIP} == {
        k: v for k, v in b.json().items() if k not in STRIP
    }


def setup(w: World, n: int = 4, **policy: Any) -> tuple[list[Member], UUID]:
    names = ["Alice", "Bob", "Carol", "Dave", "Erin", "Frank"][:n]
    people = [w.member(name, fund=100 * 1_000_000) for name in names]
    return people, w.community(people[0], people[1:], **policy)


def set_policy(w: World, cid: UUID, **changes: Any) -> None:
    """A new policy version with ``changes`` (``default_visibility``, ``member_markets_allowed``, …) made current."""
    cols = ("min_stake", "stake_cap", "dispute_window_s", "resolver_may_predict", "subject_may_predict",
            "default_visibility", "members_may_invite", "challenges_enabled", "member_markets_allowed",
            "created_by_user_id")  # fmt: skip
    w.owner.execute(
        f"""INSERT INTO yapbet.community_policy (community_id, version, {", ".join(cols)})
            SELECT community_id, version + 1, {", ".join(f"%({c})s" if c in changes else c for c in cols)}
              FROM yapbet.community_policy WHERE community_id = %(cid)s
             ORDER BY version DESC LIMIT 1""",
        {**changes, "cid": cid},
    )
    w.owner.execute(
        "UPDATE yapbet.community SET current_policy_version = current_policy_version + 1 WHERE id = %s", (cid,)
    )


def create(m: Member, w: World, cid: UUID, **extra: Any) -> Any:
    return m.post(f"/api/v1/communities/{cid}/markets", market_body(w, cid, close_in=3 * 86400, **extra))


def subject_market(w: World, cid: UUID, creator: Member, subject: Member, **extra: Any) -> dict[str, Any]:
    r = create(creator, w, cid, subject_member_id=w.member_id(cid, subject), **extra)
    assert r.status_code == 201, r.text
    data: dict[str, Any] = r.json()["data"]
    assert data["status"] == "PENDING_CONSENT"
    return data


def draft_hash(w: World, market_id: str) -> str:
    """The hash the subject read: ``consent_draft.draft_hash`` once stream C shows it, else the latest draft row."""
    value = w.scalar("SELECT draft_hash FROM market_draft WHERE market_id = %s ORDER BY version DESC LIMIT 1",
                     UUID(market_id))  # fmt: skip
    return bytes(value).hex()


def consent(m: Member, market_id: str, h: str) -> Any:
    return m.post(f"/api/v1/markets/{market_id}/consent", {"draft_hash": h})


def log_count(w: World, cid: UUID) -> int:
    return int(w.scalar("SELECT count(*) FROM log_entry WHERE community_id = %s", cid))


def audit_rows(w: World, action: str) -> list[tuple[Any, ...]]:
    return w.rows(
        """SELECT actor_kind, actor_id, target_type, target_id, reason, details FROM audit_event
            WHERE action = %s ORDER BY seq""",
        action,
    )


class Staff:
    def __init__(self, w: World, role: str = "OPERATOR") -> None:
        with w.tx() as tx:
            self.user_id = create_staff(tx, role=role)
        self.client = TestClient(w.app, raise_server_exceptions=False)
        self.session: TestSession = login(self.client, w.pool, self.user_id)

    def post(self, path: str, body: Any, *, key: UUID | None = None) -> Any:
        return self.client.post(path, json=body, headers=self.session.write_headers(key=key or uuid4()))

    def get(self, path: str, **params: Any) -> Any:
        return self.client.get(path, params=params or None)


def decide(staff: Staff, rid: str, decision: str, staff_note: str = "reviewed", **extra: Any) -> Any:
    """``staffDecideReviewRequest``; ``extra`` carries the author-facing ``rejection_category`` / ``author_message``."""
    return staff.post(
        f"/api/v1/staff/review-requests/{rid}/decision", {"decision": decision, "staff_note": staff_note, **extra}
    )


def held(
    m: Member, w: World, cid: UUID, question: str = "Will Ivan be arrested this year?", **extra: Any
) -> dict[str, Any]:
    r = m.post(
        f"/api/v1/communities/{cid}/markets", market_body(w, cid, close_in=3 * 86400, question=question, **extra)
    )
    assert r.status_code == 202, r.text
    data: dict[str, Any] = r.json()["data"]
    return data


def hold_open(w: World, fn: Callable[[Any], Any]) -> tuple[threading.Event, threading.Thread, list[Any]]:
    """Run ``fn(tx)`` on a thread and keep its transaction (and locks) open until the returned event is set."""
    release, ready, out = threading.Event(), threading.Event(), []

    def run() -> None:
        try:
            with w.tx() as tx:
                out.append(fn(tx))
                ready.set()
                release.wait(20)
        except Exception as exc:  # reported to the test through ``out``
            out.append(exc)
            ready.set()

    t = threading.Thread(target=run)
    t.start()
    assert ready.wait(20)
    return release, t, out


def in_thread(fn: Callable[[], Any]) -> tuple[threading.Thread, list[Any]]:
    out: list[Any] = []

    def run() -> None:
        try:
            out.append(fn())
        except Exception as exc:  # reported to the test through ``out``
            out.append(exc)

    t = threading.Thread(target=run)
    t.start()
    return t, out


DAY = timedelta(days=1)
