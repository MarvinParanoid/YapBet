"""Stream E error classes (M1.3 contracts §2.4 additive exception: subclasses of the M1.2 taxonomy with the exact
code and status of api.md §3.3)."""

from __future__ import annotations

from typing import Any

from yapbet.errors import DomainError


class TokenInvalid(DomainError):  # noqa: N818 - named after its API code
    """A login, sign-up or step-up code or ticket is wrong, used, expired or unknown (indistinguishable)."""

    code = "TOKEN_INVALID"
    http_status = 400


class AccountSuspended(DomainError):  # noqa: N818 - named after its API code
    code = "ACCOUNT_SUSPENDED"
    http_status = 403


class RateLimited(DomainError):  # noqa: N818 - named after its API code
    """SEC-RL1: a limit is exhausted; nothing was applied. ``retry_after`` is the number of seconds until the window
    resets (rendered as ``Retry-After`` by the API; the body never says which key triggered it)."""

    code = "RATE_LIMITED"
    http_status = 429
    retryable = True

    def __init__(self, retry_after: int, *, params: dict[str, Any] | None = None) -> None:
        super().__init__("Too many requests.", params={"retry_after_seconds": max(int(retry_after), 1)})
        self.retry_after = max(int(retry_after), 1)
