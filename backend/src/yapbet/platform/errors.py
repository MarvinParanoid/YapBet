"""Errors with a stable API code (api.md §3). Raised anywhere below the API; rendered as RFC 9457 problems."""

from __future__ import annotations

from typing import Any

from yapbet.errors import DomainError, YapbetError


class ProblemError(Exception):
    """A client-visible error: HTTP status, stable ``code``, English ``detail`` and ``params``."""

    def __init__(
        self,
        status: int,
        code: str,
        detail: str,
        *,
        params: dict[str, Any] | None = None,
        errors: list[dict[str, str]] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(code)
        self.status = status
        self.code = code
        self.detail = detail
        self.params = params or {}
        self.errors = errors
        self.headers = headers or {}


def validation_failed(errors: list[dict[str, str]], detail: str = "The request is not valid.") -> ProblemError:
    return ProblemError(400, "VALIDATION_FAILED", detail, errors=errors)


def problem_from(error: YapbetError) -> ProblemError:
    """Render a service error (``yapbet.errors``) as a problem. Only domain errors expose their detail and params."""
    if isinstance(error, DomainError):
        return ProblemError(error.http_status, error.code, error.detail, params=error.params)
    detail = "Unexpected error; nothing was committed."
    if error.http_status == 503:
        detail = "Service unavailable; nothing was committed."
    return ProblemError(error.http_status, error.code, detail)
