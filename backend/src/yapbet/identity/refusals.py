"""Stream E error classes (M1.3 contracts §2.4 additive exception: subclasses of the M1.2 taxonomy with the exact
code and status of api.md §3.3)."""

from __future__ import annotations

from yapbet.errors import DomainError
from yapbet.platform.limits import RateLimited

__all__ = ["AccountSuspended", "PasskeyVerificationFailed", "RateLimited", "StaffEnrolmentRequired", "TokenInvalid"]


class TokenInvalid(DomainError):  # noqa: N818 - named after its API code
    """A login, sign-up or step-up code or ticket is wrong, used, expired or unknown (indistinguishable)."""

    code = "TOKEN_INVALID"
    http_status = 400


class AccountSuspended(DomainError):  # noqa: N818 - named after its API code
    code = "ACCOUNT_SUSPENDED"
    http_status = 403


class PasskeyVerificationFailed(DomainError):  # noqa: N818 - named after its API code
    """A WebAuthn ceremony failed: unknown, used or expired ceremony, wrong origin or RP ID, bad signature, another
    user's credential, missing user verification where required (indistinguishable to the caller)."""

    code = "PASSKEY_VERIFICATION_FAILED"
    http_status = 400


class StaffEnrolmentRequired(DomainError):  # noqa: N818 - named after the refusal
    """DEC-4: a staff passkey registration needs a valid operator-issued enrolment code in ``X-Staff-Enrolment-Code``
    (missing, wrong, expired, used, revoked or superseded: one indistinguishable ``403 STAFF_ENROLMENT_CODE_INVALID``
    of ``beginPasskeyRegistration``; M1.5 integration change request CR-A2)."""

    code = "STAFF_ENROLMENT_CODE_INVALID"
    http_status = 403
