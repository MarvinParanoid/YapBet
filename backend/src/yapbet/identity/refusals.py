"""Stream E error classes (M1.3 contracts §2.4 additive exception: subclasses of the M1.2 taxonomy with the exact
code and status of api.md §3.3)."""

from __future__ import annotations

from yapbet.errors import DomainError
from yapbet.platform.limits import RateLimited

__all__ = ["AccountSuspended", "RateLimited", "TokenInvalid"]


class TokenInvalid(DomainError):  # noqa: N818 - named after its API code
    """A login, sign-up or step-up code or ticket is wrong, used, expired or unknown (indistinguishable)."""

    code = "TOKEN_INVALID"
    http_status = 400


class AccountSuspended(DomainError):  # noqa: N818 - named after its API code
    code = "ACCOUNT_SUSPENDED"
    http_status = 403
