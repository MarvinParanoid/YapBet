"""Email addresses for login and sign-up (auth SEC-L3, SEC-L12): normalisation, lookup hash and masking.

* :func:`normalize` — trimmed; the domain lower-cased and IDNA-encoded; the local part kept as entered (it is
  compared case-insensitively: ``app_user_email_uq`` is on ``lower(email)``). No provider-specific folding.
* :func:`email_hash` — ``HMAC(k_session, "yapbet/v1/email" ‖ lower(normalised))``: the only identifier of an address
  in ``login_request`` and in rate-limit keys (the address itself is kept only for a sign-up, revision 0006).
* :func:`mask` — ``m***@example.org`` for display.
"""

from __future__ import annotations

import hashlib
import hmac

_EMAIL_TAG = b"yapbet/v1/email"
MAX_LENGTH = 254


class InvalidEmail(ValueError):  # noqa: N818 - named after its API code
    pass


def normalize(raw: str) -> str:
    """The SEC-L3 form of ``raw``; :class:`InvalidEmail` if it is not an address."""
    text = raw.strip()
    if text.count("@") != 1:
        raise InvalidEmail("an address has exactly one @")
    local, domain = text.split("@")
    if not local or not domain or any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text):
        raise InvalidEmail("malformed address")
    try:
        ascii_domain = domain.encode("idna").decode("ascii").lower()
    except UnicodeError:
        raise InvalidEmail("the domain is not a valid host name") from None
    if "." not in ascii_domain.strip(".") or ascii_domain.startswith(".") or ascii_domain.endswith("."):
        raise InvalidEmail("the domain is not a valid host name")
    out = f"{local}@{ascii_domain}"
    if not 3 <= len(out) <= MAX_LENGTH:
        raise InvalidEmail("address too long")
    return out


def email_hash(k_session: bytes, normalized: str) -> bytes:
    return hmac.new(k_session, _EMAIL_TAG + normalized.lower().encode("utf-8"), hashlib.sha256).digest()


def mask(normalized: str) -> str:
    local, domain = normalized.split("@", 1)
    return f"{local[:1]}***@{domain}"
