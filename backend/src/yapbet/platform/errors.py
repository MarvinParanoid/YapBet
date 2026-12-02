"""Errors with a stable API code (api.md §3). Raised anywhere below the API; rendered as RFC 9457 problems."""

from __future__ import annotations

from typing import Any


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
