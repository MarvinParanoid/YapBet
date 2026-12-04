"""Stream C (M1.6) leak-suite support: the route classification of every ``GET`` path, the viewer roles, the identity
and hidden-fact markers of the target member X, response normalisation for differential crawls, and cursor
decoding. Built on the frozen ``tests.support.leak_crawler`` (extended through markers and extra channels only)."""

from __future__ import annotations

import base64
import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

from fastapi.testclient import TestClient

from tests.markets.world import Member, World
from tests.privacy.scenario import Cast
from tests.support import factories as f
from tests.support import leak_crawler as lc
from tests.support.auth import login


class Kind(StrEnum):
    MARKET = "MARKET"  # names the protected market: no identity of X at all
    COMMUNITY = "COMMUNITY"  # community feeds, lists, logs: no identity of X linked to hidden facts (protected)
    MEMBERS = "MEMBERS"  # member list/profile: may name X, never X's hidden facts or pseudonym
    OWN = "OWN"  # the caller's own data: nothing of X
    OTHER_ITEM = "OTHER_ITEM"  # another item kind (challenge, evidence, receipt of someone else): nothing of X
    PUBLIC = "PUBLIC"  # no session needed: nothing of X
    STAFF = "STAFF"  # staff console: user data by design (audited), never a pseudonym mapping or hidden fact


P = "/api/v1"
# Every GET path of the OpenAPI document (and any mounted extra), classified. A mounted GET route missing here fails
# ``test_every_mounted_get_route_is_classified``: a new feed or list cannot slip past the suite.
ROUTES: dict[str, Kind] = {
    f"{P}/auth/passkeys": Kind.OWN,
    f"{P}/auth/session": Kind.OWN,
    f"{P}/auth/sessions": Kind.OWN,
    f"{P}/capabilities": Kind.PUBLIC,  # Standalone alpha: the mode and the feature flags, no issuance figure
    f"{P}/chain/status": Kind.OWN,
    f"{P}/challenges/{{challenge_id}}": Kind.OTHER_ITEM,
    f"{P}/challenges/{{challenge_id}}/quote": Kind.OTHER_ITEM,
    f"{P}/challenges/{{challenge_id}}/settlement": Kind.OTHER_ITEM,
    f"{P}/communities": Kind.OWN,
    f"{P}/communities/{{community_id}}": Kind.COMMUNITY,
    f"{P}/communities/{{community_id}}/activity": Kind.COMMUNITY,
    f"{P}/communities/{{community_id}}/challenges": Kind.COMMUNITY,
    f"{P}/communities/{{community_id}}/invitations": Kind.COMMUNITY,
    f"{P}/communities/{{community_id}}/leaderboards/forecasting": Kind.COMMUNITY,
    f"{P}/communities/{{community_id}}/leaderboards/results": Kind.COMMUNITY,
    f"{P}/communities/{{community_id}}/log/entries": Kind.COMMUNITY,
    f"{P}/communities/{{community_id}}/log/heads": Kind.COMMUNITY,
    f"{P}/communities/{{community_id}}/log/heads/latest": Kind.COMMUNITY,
    f"{P}/communities/{{community_id}}/markets": Kind.COMMUNITY,
    f"{P}/communities/{{community_id}}/me/challenge-preferences": Kind.OWN,
    f"{P}/communities/{{community_id}}/members": Kind.MEMBERS,
    f"{P}/communities/{{community_id}}/members/{{member_id}}": Kind.MEMBERS,
    f"{P}/communities/{{community_id}}/reports": Kind.COMMUNITY,
    f"{P}/markets/{{market_id}}/draft-revisions": Kind.MARKET,  # M1.9 D86: creator and subject only
    f"{P}/communities/{{community_id}}/seasons": Kind.COMMUNITY,
    f"{P}/evidence/{{evidence_id}}": Kind.OTHER_ITEM,
    f"{P}/evidence/{{evidence_id}}/content": Kind.OTHER_ITEM,
    f"{P}/invitations/{{code}}": Kind.PUBLIC,
    f"{P}/markets/{{market_id}}": Kind.MARKET,
    f"{P}/markets/{{market_id}}/comments": Kind.MARKET,
    f"{P}/markets/{{market_id}}/dispute": Kind.MARKET,
    f"{P}/markets/{{market_id}}/inclusion-proofs": Kind.MARKET,
    f"{P}/markets/{{market_id}}/my-influence-declaration": Kind.MARKET,  # stream A (D76), own declaration
    f"{P}/markets/{{market_id}}/predictions": Kind.MARKET,
    f"{P}/markets/{{market_id}}/quote": Kind.MARKET,
    f"{P}/markets/{{market_id}}/settlement": Kind.MARKET,
    f"{P}/public/reserve/reports": Kind.PUBLIC,
    f"{P}/public/reserve/reports/latest": Kind.PUBLIC,
    f"{P}/public/reserve/status": Kind.PUBLIC,
    f"{P}/receipts/{{receipt_id}}": Kind.OTHER_ITEM,  # X's receipt id: 404 for everyone else
    f"{P}/reserve/reports": Kind.OWN,
    f"{P}/reserve/reports/latest": Kind.OWN,
    f"{P}/staff/audit-events": Kind.STAFF,
    f"{P}/staff/communities/{{community_id}}/closure": Kind.STAFF,  # getCommunityClosure (D117)
    f"{P}/staff/reports": Kind.STAFF,
    f"{P}/staff/reports/{{report_id}}": Kind.STAFF,
    f"{P}/staff/review-requests": Kind.STAFF,
    f"{P}/staff/users/{{user_id}}": Kind.STAFF,
    f"{P}/staff/wallet/economy": Kind.STAFF,  # Standalone alpha: the cap and the issued total, OPERATOR only
    f"{P}/staff/wallet/grant-budget": Kind.STAFF,
    f"{P}/staff/wallet/reconciliation": Kind.STAFF,
    f"{P}/staff/wallet/suspense-deposits": Kind.STAFF,
    f"{P}/staff/wallet/withdrawal-reviews": Kind.STAFF,
    f"{P}/users/me": Kind.OWN,
    f"{P}/users/me/challenges": Kind.OWN,
    f"{P}/users/me/deletion": Kind.OWN,
    f"{P}/users/me/exports": Kind.OWN,
    f"{P}/users/me/exports/{{export_id}}": Kind.OWN,
    f"{P}/users/me/exports/{{export_id}}/download": Kind.OWN,
    f"{P}/users/me/notification-preferences": Kind.OWN,
    f"{P}/users/me/notifications": Kind.OWN,
    f"{P}/users/me/predictions": Kind.OWN,
    f"{P}/users/me/receipts": Kind.OWN,
    f"{P}/users/me/review-requests": Kind.OWN,
    f"{P}/users/me/tasks": Kind.OWN,
    f"{P}/users/me/wallet": Kind.OWN,
    f"{P}/users/me/wallet/addresses": Kind.OWN,
    f"{P}/users/me/wallet/balance-statement": Kind.OWN,
    f"{P}/users/me/wallet/deposit-instructions": Kind.OWN,
    f"{P}/users/me/wallet/history": Kind.OWN,
    f"{P}/users/me/wallet/receipts": Kind.OWN,
    f"{P}/users/me/wallet/withdrawal-quote": Kind.OWN,
    f"{P}/users/me/wallet/withdrawals": Kind.OWN,
    f"{P}/users/me/wallet/withdrawals/{{withdrawal_id}}": Kind.OWN,
    f"{P}/verification/addresses": Kind.PUBLIC,
    f"{P}/verification/keys": Kind.PUBLIC,
}

VIEWS = ("OPEN", "CLOSING_SOON", "BEING_RESOLVED", "RESOLVED", "MINE", "PENDING_CONSENT")
QUERIES: dict[str, list[dict[str, str]]] = {
    f"{P}/communities/{{community_id}}/markets": [{}] + [{"view": v, "limit": "1"} for v in VIEWS],
    f"{P}/communities/{{community_id}}/activity": [{}, {"limit": "1"}],
    f"{P}/communities/{{community_id}}/log/entries": [{}, {"limit": "1"}],
    f"{P}/markets/{{market_id}}/comments": [{}, {"limit": "1"}],
    f"{P}/markets/{{market_id}}/predictions": [{}, {"limit": "1"}],
    f"{P}/markets/{{market_id}}/quote": [{"side": "YES", "stake": "1000000"}, {"side": "NO", "stake": "3000000"}],
    f"{P}/users/me/receipts": [{}, {"limit": "1"}],
    f"{P}/users/me/predictions": [{}, {"limit": "1"}],
    # M1.7 (stream D): the challenge lists in every view and state, with a page size that forces a cursor
    f"{P}/communities/{{community_id}}/challenges": [{}]
    + [{"view": v, "limit": "1"} for v in ("ACTIVE", "ENDED", "MINE")],
    f"{P}/users/me/challenges": [{}] + [{"state": v, "limit": "1"} for v in ("ACTIVE", "ENDED", "ALL")],
}


def protected(template: str, _url: str = "") -> bool:
    """Scoped identity markers of X are forbidden outright on routes naming the market and on the caller's own and
    other items' routes. Community feeds and logs legitimately name X for public events (X joined), and member lists
    name X; there the linkage check of :func:`extra_findings` forbids X's identity next to the market."""
    return ROUTES.get(template, Kind.MARKET) not in (Kind.MEMBERS, Kind.STAFF, Kind.COMMUNITY)


# --- viewers ---------------------------------------------------------------------------------------------------------


@dataclass
class Viewer:
    role: str
    member: Member
    staff: bool = False


def staff_member(w: World, role: str) -> Member:
    with w.tx() as tx:
        uid = f.create_staff(tx, role=role)
    client = TestClient(w.app, raise_server_exceptions=False)
    return Member(f"staff-{role}", uid, client, login(client, w.pool, uid))


def viewers(c: Cast, *, include_subject: bool = True) -> list[Viewer]:
    """Every role of the matrix except the target X: owner/creator, admin, resolver, reviewer, a zero-stake forecaster,
    another staker, a plain member, the subject, a non-member, a former member, operator and moderator staff."""
    out = [
        Viewer("owner+creator", c.creator),
        Viewer("admin", c.admin),
        Viewer("resolver", c.resolver),
        Viewer("reviewer", c.reviewer),
        Viewer("zero-stake forecaster", c.y),
        Viewer("staker", c.z),
        Viewer("member", c.plain),
        Viewer("non-member", c.outsider),
        Viewer("former member", c.leaver),
        Viewer("staff OPERATOR", staff_member(c.w, "OPERATOR"), staff=True),
        Viewer("staff MODERATOR", staff_member(c.w, "MODERATOR"), staff=True),
    ]
    if include_subject:
        out.insert(6, Viewer("subject (of another market)", c.subject))
    return out


# --- markers -----------------------------------------------------------------------------------------------------------


@dataclass
class Target:
    """X's identity markers and hidden facts in the protected market."""

    identity: lc.Markers  # for member viewers
    staff: lc.Markers  # for staff viewers: hidden facts and the pseudonym mapping only
    label: int | None


def target(w: World, c: Cast, mid: UUID, *, extra: Iterable[tuple[str, str]] = ()) -> Target:
    x = c.x
    email, name = w.rows("SELECT email, display_name FROM app_user WHERE id = %s", x.user_id)[0]
    pseudo = w.rows("SELECT label, pmid FROM market_pseudonym WHERE market_id = %s AND user_id = %s", mid, x.user_id)
    label, pmid = (int(pseudo[0][0]), str(pseudo[0][1])) if pseudo else (None, None)
    identity = lc.Markers.member(
        user_id=x.user_id, email=email, display_name=name, cmid=w.cmid(c.cid, x), member_id=w.member_id(c.cid, x),
        pseudonym=label,
    )  # fmt: skip
    staff = lc.Markers(pseudonym=label)
    hidden: list[tuple[str, str]] = [("PMID", pmid or "")]
    for (pid,) in w.rows("SELECT id FROM prediction WHERE market_id = %s AND user_id = %s", mid, x.user_id):
        hidden.append(("PREDICTION_ID", str(pid)))
    for (rid,) in w.rows("SELECT id FROM forecast_revision WHERE market_id = %s AND user_id = %s", mid, x.user_id):
        hidden.append(("REVISION_ID", str(rid)))
    for (rid,) in w.rows(
        """SELECT r.id FROM receipt r WHERE r.user_id = %s AND r.source_id IN
             (SELECT id FROM prediction WHERE market_id = %s UNION SELECT id FROM forecast_revision WHERE market_id = %s)""",
        x.user_id, mid, mid,
    ):  # fmt: skip
        hidden.append(("RECEIPT_ID", str(rid)))
    total = w.scalar("SELECT sum(stake) FROM prediction WHERE market_id = %s AND user_id = %s", mid, x.user_id)
    if total is not None:
        hidden.append(("STAKE", str(int(total))))
    for (amount,) in w.rows(
        """SELECT l.amount FROM settlement_line l JOIN settlement s ON s.id = l.settlement_id
            WHERE s.market_id = %s AND l.user_id = %s""",
        mid, x.user_id,
    ):  # fmt: skip
        if int(amount) % 5_000_000:  # a payout equal to a rounded public figure would be no evidence
            hidden.append(("PAYOUT", str(int(amount))))
    hidden += list(extra)
    for kind, value in hidden:
        identity.add(kind, value, lc.Scope.GLOBAL)
        staff.add(kind, value, lc.Scope.GLOBAL)
    return Target(identity, staff, label)


def params(c: Cast, mid: UUID, w: World) -> dict[str, str]:
    receipt = w.scalar("SELECT id FROM receipt WHERE user_id = %s ORDER BY id LIMIT 1", c.x.user_id)
    return {
        "community_id": str(c.cid),
        "market_id": str(mid),
        "member_id": w.member_id(c.cid, c.x),
        "user_id": str(c.x.user_id),
        "receipt_id": str(receipt or uuid4()),
        "challenge_id": str(uuid4()),
        "evidence_id": str(uuid4()),
        "export_id": str(uuid4()),
        "report_id": str(uuid4()),
        "withdrawal_id": str(uuid4()),
        "code": "AAAAAAAAAAAAAAAAAAAAAAAAAA",
    }


# --- extra channels: cursors, declaration fields ------------------------------------------------------------------------


def decode_cursor(cursor: str) -> dict[str, Any] | None:
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        out = json.loads(raw[16:])
    except ValueError:
        return None
    return out if isinstance(out, dict) else None


def _walk(value: Any, path: str = "") -> Iterable[tuple[str, Any]]:
    yield path, value
    if isinstance(value, dict):
        for k, v in value.items():
            yield from _walk(v, f"{path}/{k}")
    elif isinstance(value, list):
        for i, v in enumerate(value):
            yield from _walk(v, f"{path}/{i}")


_DECLARATION = re.compile(r"declar|influence", re.IGNORECASE)


def extra_findings(
    where: str, status: int, text: str, markers: lc.Markers, *, market_id: str | None = None
) -> list[lc.Finding]:
    """Cursor contents (decoded), participant-declaration fields (D76) and X's identity in the same item as the
    protected market (any JSON object below the envelope) of one JSON response."""
    try:
        doc = json.loads(text)
    except ValueError:
        return []
    out: list[lc.Finding] = []
    scoped = [m.value for m in markers.markers if m.scope is lc.Scope.PROTECTED]
    for path, value in _walk(doc):
        if market_id and isinstance(value, dict) and path.count("/") >= 2:
            blob = json.dumps(value, ensure_ascii=False)
            if market_id in blob and any(v in blob for v in scoped):
                out.append(lc.Finding(where, status, "IDENTITY_LINKED_TO_MARKET", f"X next to the market at {path}"))
        key = path.rsplit("/", 1)[-1]
        if key == "next_cursor" and isinstance(value, str) and (decoded := decode_cursor(value)) is not None:
            out += lc.scan_text(json.dumps(decoded), markers, protected=True, where=f"{where} cursor", status=status)
        own = key.startswith("my") or "/my_" in path or "my-influence-declaration" in where
        if _DECLARATION.search(key) and not own and not key.startswith("creator") and "/creator" not in path:
            out.append(lc.Finding(where, status, "DECLARATION_FIELD", f"participant declaration field {path}"))
    return out


# --- crawling and normalisation ----------------------------------------------------------------------------------------


@dataclass
class Snapshot:
    responses: dict[str, tuple[int, Any]]


_VOLATILE = {"server_time", "request_id", "instance"}
_NOW_KEYS = {"checked_at", "as_of"}  # "as of now" stamps of wallet and chain reads; a batch boundary is kept


def _boundary(value: str) -> bool:
    return bool(re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:(00|30):00(\.0+)?Z", value))


def normalise(text: str) -> Any:
    try:
        doc = json.loads(text)
    except ValueError:
        return text

    def clean(v: Any) -> Any:
        if isinstance(v, dict):
            out: dict[str, Any] = {}
            for k, x in v.items():
                if k in _VOLATILE:
                    continue
                if k in _NOW_KEYS and isinstance(x, str) and not _boundary(x):
                    out[k] = "<now>"
                    continue
                if k == "next_cursor" and isinstance(x, str):
                    d = decode_cursor(x) or {}
                    out[k] = {kk: vv for kk, vv in d.items() if kk != "t"}
                    continue
                out[k] = clean(x)
            return out
        if isinstance(v, list):
            return [clean(x) for x in v]
        return v

    return clean(doc)


def crawl(w: World, viewer: Member, prm: dict[str, str], markers: lc.Markers, *,
          snapshot: dict[str, tuple[int, Any]] | None = None, link: bool = True) -> lc.CrawlReport:  # fmt: skip
    """The frozen crawler over every mounted GET plus the extra channels; optionally records normalised responses."""

    def get(url: str, query: Any) -> Any:
        resp = viewer.client.get(url, params=query)
        key = f"{url}?{json.dumps(query, sort_keys=True)}"
        extra = extra_findings(f"GET {key}", resp.status_code, resp.text, markers,
                               market_id=prm["market_id"] if link else None)  # fmt: skip
        found.extend(extra)
        if snapshot is not None:
            skip = ("x-request-id", "date", "content-length")
            headers = {k: v for k, v in resp.headers.items() if k.lower() not in skip}
            if "ratelimit" in {k.lower() for k in headers}:
                # RL-2 (M1.6 integration CR-C5): the caller's OWN user-keyed counter moves with every read the crawl
                # itself makes; its presence and policy are compared, the remaining count and reset are not (they
                # never depend on another member's facts: only user-keyed limits are advertised)
                headers = {k: ("<own counter>" if k.lower() == "ratelimit" else v) for k, v in headers.items()}
            snapshot[key] = (resp.status_code, {"headers": headers, "body": normalise(resp.text)})
        return resp

    found: list[lc.Finding] = []
    report = lc.crawl(w.app, get, params=prm, markers=markers, protected=protected, queries=QUERIES)
    report.findings += found
    return report


def describe(findings: list[tuple[str, lc.Finding]]) -> str:
    return "\n".join(f"[{who}] {f.route} [{f.status}] {f.kind}: {f.detail}" for who, f in findings)
