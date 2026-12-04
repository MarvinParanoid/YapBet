"""Application rate limits on ``rate_counter`` (auth SEC-RL1–RL4, §6.2) — the shared primitive (M1.5 foundation;
moved here from ``identity/limits.py`` so identity, communities and transfers use one implementation; the old module
re-exports it).

Fixed windows: one row per ``(key, window_start)``, incremented with ``INSERT … ON CONFLICT DO UPDATE … RETURNING
count`` in the request transaction at lock level ``RATE_COUNTER`` (keys taken in ascending order). A request that
exceeds a limit raises :class:`RateLimited`; its transaction rolls back, so the refused attempt is not counted and
nothing else is applied (SEC-RL2; the idempotency record is not written either). Counters that must survive a refusal
of the *request* (wrong codes) are written with :func:`add` in a transaction that commits.

Keys never contain an email address or a raw IP: ``action:<scope>:<hex of a keyed hash or an id>`` (SEC-RL4). The
IP digest is ``HMAC(k_session, "yapbet/v1/rate-ip" ‖ ip)`` truncated to 128 bits and the IP is the client address
resolved by ``yapbet.api.client_ip`` (trusted proxies only); the monthly ``ip_hash_key`` of SEC-AL3 (stored
``ip_hash`` values in sessions and audit) is separate.

SEC-RL3 (limits are configuration): :data:`CATALOG` names every application limit of auth §6.2 with its default;
``YAPBET_RATE_LIMITS`` overrides them (``yapbet.config``), validated by :func:`from_settings` at process start.
Build a :class:`Limit` with ``rate_limits.limit("join.user_day", f"join:user:{user_id}")``.

Retention (privacy §5; M1.5 integration CR-A4): :func:`purge_expired` deletes counters whose window can no longer
count — older than the longest configured window plus 48 h (32 days with the defaults) — as the maintenance role.
"""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Mapping
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from psycopg import Connection

from yapbet.config import ConfigError, Settings
from yapbet.db.tx import LockLevel, Tx
from yapbet.errors import DomainError

MINUTE = timedelta(minutes=1)
HOUR = timedelta(hours=1)
DAY = timedelta(days=1)
_IP_TAG = b"yapbet/v1/rate-ip"


class RateLimited(DomainError):  # noqa: N818 - named after its API code
    """SEC-RL1: a limit is exhausted; nothing was applied. ``retry_after`` is the number of seconds until the window
    resets (rendered as ``Retry-After`` by the API; the body never says which key triggered it)."""

    code = "RATE_LIMITED"
    http_status = 429
    retryable = True

    def __init__(self, retry_after: int, *, params: dict[str, Any] | None = None) -> None:
        super().__init__("Too many requests.", params={"retry_after_seconds": max(int(retry_after), 1)})
        self.retry_after = max(int(retry_after), 1)


@dataclass(frozen=True, slots=True)
class Limit:
    key: str
    window: timedelta
    limit: int
    name: str | None = field(default=None, compare=False)  # the catalog rule (RL-2 advertises user-keyed ones only)


# --- RL-2: RateLimit / RateLimit-Policy (M1.6 integration CR-C5) ------------------------------------------------------
# Only **user-keyed** limits are advertised (api.md RL-2): the rule's scope names a user, a staff member or the
# user's session. Limits keyed by an address, an IP, a community or globally are never described (SEC-L12: no
# enumeration, and a community's join count is no business of the caller).
_ADVERTISED_SCOPES = ("user", "staff", "session")


def advertised(name: str | None) -> bool:
    if name is None or "." not in name:
        return False
    return name.split(".", 1)[1].split("_", 1)[0] in _ADVERTISED_SCOPES


@dataclass(frozen=True, slots=True)
class Usage:
    """One advertised limit as consumed by the current request: ``count`` includes this request's attempt."""

    policy: str
    quota: int
    window_seconds: int
    count: int
    reset_seconds: int


_usage: ContextVar[dict[str, Usage] | None] = ContextVar("yapbet_rate_limit_usage", default=None)


def track() -> Token[dict[str, Usage] | None]:
    """Start collecting the advertised limits that :func:`consume` counts in this request (the API middleware)."""
    return _usage.set({})


def tracked() -> dict[str, Usage]:
    return dict(_usage.get() or {})


def untrack(token: Token[dict[str, Usage] | None]) -> None:
    _usage.reset(token)


@dataclass(frozen=True, slots=True)
class Rule:
    """A configured limit: at most ``count`` per ``window`` (auth §6.2)."""

    count: int
    window: timedelta


# Every application-enforced limit of auth §6.2 that M1.5 and M1.6 use (name -> default). M1.5 owners: A
# auth/account, B communities/invitations, C wallet/staff wallet; M1.6 owners as marked. Proxy-enforced rows (any
# request, auth endpoints) are not here.
CATALOG: Mapping[str, Rule] = {
    # A — login, codes, links, step-up, email change, passkeys (SEC-L8, §6.2)
    "login.address_hour": Rule(5, HOUR),
    "login.address_day": Rule(10, DAY),
    "login.ip_hour": Rule(20, HOUR),
    "login.global_hour": Rule(300, HOUR),
    "code_wrong.address_hour": Rule(10, HOUR),
    "code_wrong.ip_hour": Rule(30, HOUR),
    "link.ip_hour": Rule(30, HOUR),
    "step_up.session_hour": Rule(5, HOUR),
    "email_change.user_30d": Rule(3, 30 * DAY),
    "passkey_register.user_day": Rule(10, DAY),
    # B — communities, invitations, joins
    "community_create.user_day": Rule(3, DAY),
    "invitation_create.user_community_day": Rule(20, DAY),
    "invitation_preview_failed.ip_hour": Rule(10, HOUR),
    "invitation_preview_ok.ip_hour": Rule(60, HOUR),
    "join.user_day": Rule(10, DAY),
    "join.community_day": Rule(30, DAY),
    # C — wallet and staff wallet
    "withdrawal_address_add.user_day": Rule(5, DAY),
    "withdrawal_request.user_day": Rule(10, DAY),
    "withdrawal_quote.user_hour": Rule(60, HOUR),
    "wallet_protective.user_day": Rule(30, DAY),  # cancellations and address revocations together
    "deposit_code_rotate.user_day": Rule(3, DAY),
    "wallet_read.user_minute": Rule(120, MINUTE),
    "grant_claim.user_day": Rule(5, DAY),
    "staff_wallet.staff_day": Rule(50, DAY),
    "issuance.staff_day": Rule(10, DAY),  # Stream B: staffIssueInternalCurrency (STANDALONE; contract §2)
    # M1.6 (foundation; M1.6 contracts §5.8): markets, predictions, forecasts, comments (auth §6.2, api.md §9).
    # Keys: user ids, user+community, user+market (the item); never a name or text.
    "market_create.user_community_day": Rule(10, DAY),  # A: createMarket (also counts held submissions)
    "market_create.user_day": Rule(20, DAY),  # A
    "prediction.user_minute": Rule(60, MINUTE),  # B: placePrediction
    "prediction.user_day": Rule(500, DAY),  # B
    "forecast_revision.user_market_hour": Rule(30, HOUR),  # B: reviseForecast, zero-stake forecasts included
    "comment.user_minute": Rule(10, MINUTE),  # C: postComment
    "comment.user_day": Rule(200, DAY),  # C
    "comment.user_item_hour": Rule(30, HOUR),  # C
    # M1.7 (foundation; M1.7 contracts §5.5): challenge creation, 10 per day per proposer (auth §6.2, SEC-CH5); held
    # submissions count. The pair cap (3 OPEN per pair) and the cooldown are transactional checks, not rate limits.
    "challenge_create.user_day": Rule(10, DAY),  # A: createChallenge
}


@dataclass(frozen=True, slots=True)
class RateLimits:
    """The catalog with the configured overrides applied (SEC-RL3)."""

    rules: Mapping[str, Rule]

    def rule(self, name: str) -> Rule:
        return self.rules[name]

    def limit(self, name: str, key: str) -> Limit:
        """A :class:`Limit` of the named rule on ``key`` (``action:scope:<id or keyed hash>``; never an address)."""
        rule = self.rules[name]
        return Limit(key, rule.window, rule.count, name)


DEFAULTS = RateLimits(dict(CATALOG))


def from_settings(settings: Settings) -> RateLimits:
    """The limits in force; :class:`ConfigError` for an override of an unknown limit (the process must not start)."""
    rules = dict(CATALOG)
    for name, count, seconds in settings.rate_limit_overrides:
        if name not in CATALOG:
            raise ConfigError(f"YAPBET_RATE_LIMITS names an unknown limit: {name}")
        rules[name] = Rule(count, timedelta(seconds=seconds))
    return RateLimits(rules)


def ip_digest(k_session: bytes, ip: str | None) -> str:
    return hmac.new(k_session, _IP_TAG + (ip or "unknown").encode("utf-8"), hashlib.sha256).digest()[:16].hex()


def _window_start(now: datetime, window: timedelta) -> datetime:
    epoch = datetime(1970, 1, 1, tzinfo=now.tzinfo)
    step = int(window.total_seconds())
    return epoch + timedelta(seconds=int((now - epoch).total_seconds()) // step * step)


def _retry_after(now: datetime, start: datetime, window: timedelta) -> int:
    return int((start + window - now).total_seconds()) + 1


def consume(tx: Tx, limits: list[Limit]) -> None:
    """Count one attempt against every limit; :class:`RateLimited` (the caller's transaction rolls back) if any is
    exceeded."""
    now = tx.now()
    worst: int | None = None
    for lim in sorted(limits, key=lambda x: x.key):
        start = _window_start(now, lim.window)
        row = tx.lock(
            LockLevel.RATE_COUNTER,
            """INSERT INTO rate_counter (key, window_start, count) VALUES (%s, %s, 1)
               ON CONFLICT (key, window_start) DO UPDATE SET count = rate_counter.count + 1 RETURNING count""",
            (lim.key, start),
            key=lim.key,
        ).fetchone()
        assert row is not None
        usage = _usage.get()
        if usage is not None and advertised(lim.name):
            assert lim.name is not None
            usage[lim.name] = Usage(lim.name, lim.limit, int(lim.window.total_seconds()), int(row[0]),
                                    _retry_after(now, start, lim.window))  # fmt: skip
        if int(row[0]) > lim.limit:
            after = _retry_after(now, start, lim.window)
            worst = after if worst is None else max(worst, after)
    if worst is not None:
        raise RateLimited(worst)


def exceeded(tx: Tx, limits: list[Limit]) -> None:
    """Read-only check: :class:`RateLimited` if a counter already reached its limit (wrong-code limits)."""
    now = tx.now()
    for lim in limits:
        start = _window_start(now, lim.window)
        row = tx.execute(
            "SELECT count FROM rate_counter WHERE key = %s AND window_start = %s", (lim.key, start)
        ).fetchone()
        if row is not None and int(row[0]) >= lim.limit:
            raise RateLimited(_retry_after(now, start, lim.window))


def add(tx: Tx, keys: list[Limit]) -> None:
    """Count one event (a wrong code) without checking; commits with the caller's transaction."""
    now = tx.now()
    for lim in sorted(keys, key=lambda x: x.key):
        tx.lock(
            LockLevel.RATE_COUNTER,
            """INSERT INTO rate_counter (key, window_start, count) VALUES (%s, %s, 1)
               ON CONFLICT (key, window_start) DO UPDATE SET count = rate_counter.count + 1""",
            (lim.key, _window_start(now, lim.window)),
            key=lim.key,
        )


RETENTION_GRACE = timedelta(hours=48)


def retention_period(rate_limits: RateLimits = DEFAULTS) -> timedelta:
    """How long a counter row is kept: the longest window in force (at least the 30-day catalogue maximum) + 48 h."""
    longest = max([rule.window for rule in rate_limits.rules.values()] + [30 * DAY])
    return longest + RETENTION_GRACE


def purge_expired(conn: Connection[Any], rate_limits: RateLimits = DEFAULTS) -> int:
    """Retention (maintenance role ``yapbet_maintenance``, which holds ``DELETE`` on ``rate_counter``): delete the
    counters whose window started before ``yb_now() − retention_period``; returns the count (idempotent)."""
    cur = conn.execute("DELETE FROM rate_counter WHERE window_start < yb_now() - %s", (retention_period(rate_limits),))
    return cur.rowcount
