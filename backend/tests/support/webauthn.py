"""A software WebAuthn authenticator for tests (M1.5 foundation; T-SEC-46). TEST-ONLY: it lives under ``tests/`` and
is never packaged or imported by ``yapbet`` (checked by ``tests/test_m15_foundation.py``).

It produces exactly what a browser returns from ``navigator.credentials.create()`` / ``get()`` (the JSON form that
``py_webauthn`` and the SPA exchange): ``fmt: "none"`` attestation, ES256 (P-256) credentials generated per test, a
real ECDSA signature over ``authenticatorData ‖ SHA-256(clientDataJSON)``. Knobs let tests produce the negative
cases of T-SEC-46 and the stream A acceptance cases: another origin or RP ID, missing user verification, a
decreasing sign count, a forged signature, another credential id, a chosen (replayed or expired) challenge.

Usage::

    auth = SoftwareAuthenticator(rp_id="yapbet.test", origin="https://yapbet.test")
    reg = auth.register(challenge=options_challenge, user_handle=handle)          # -> dict for finishPasskeyRegistration
    cred = auth.credentials[0]
    assertion = auth.assert_(challenge=c, credential=cred)                         # -> dict for finishPasskeyAuthentication
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
from dataclasses import dataclass, field
from typing import Any

import cbor2
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec

FLAG_UP = 0x01
FLAG_UV = 0x04
FLAG_BE = 0x08
FLAG_BS = 0x10
FLAG_AT = 0x40


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64url_decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


@dataclass
class Credential:
    credential_id: bytes
    private_key: ec.EllipticCurvePrivateKey = field(repr=False)
    user_handle: bytes
    sign_count: int = 0

    def cose_public_key(self) -> bytes:
        numbers = self.private_key.public_key().public_numbers()
        return cbor2.dumps({1: 2, 3: -7, -1: 1, -2: numbers.x.to_bytes(32, "big"), -3: numbers.y.to_bytes(32, "big")})


@dataclass
class SoftwareAuthenticator:
    rp_id: str
    origin: str
    user_verification: bool = True
    backup_eligible: bool = False
    aaguid: bytes = b"\x00" * 16
    credentials: list[Credential] = field(default_factory=list)

    # --- helpers -------------------------------------------------------------------------------------------------

    def _flags(self, *, attested: bool, uv: bool | None) -> int:
        flags = FLAG_UP
        if self.user_verification if uv is None else uv:
            flags |= FLAG_UV
        if self.backup_eligible:
            flags |= FLAG_BE
        if attested:
            flags |= FLAG_AT
        return flags

    @staticmethod
    def _client_data(kind: str, challenge: bytes, origin: str) -> bytes:
        return json.dumps(
            {"type": kind, "challenge": b64url(challenge), "origin": origin, "crossOrigin": False},
            separators=(",", ":"),
        ).encode("utf-8")

    # --- ceremonies ----------------------------------------------------------------------------------------------

    def register(
        self,
        *,
        challenge: bytes,
        user_handle: bytes,
        origin: str | None = None,
        rp_id: str | None = None,
        uv: bool | None = None,
    ) -> dict[str, Any]:
        """A new ES256 credential and the ``RegistrationResponseJSON`` for ``challenge``."""
        cred = Credential(secrets.token_bytes(32), ec.generate_private_key(ec.SECP256R1()), user_handle)
        self.credentials.append(cred)
        rp_hash = hashlib.sha256((rp_id or self.rp_id).encode("ascii")).digest()
        auth_data = (
            rp_hash
            + bytes([self._flags(attested=True, uv=uv)])
            + cred.sign_count.to_bytes(4, "big")
            + self.aaguid
            + len(cred.credential_id).to_bytes(2, "big")
            + cred.credential_id
            + cred.cose_public_key()
        )
        attestation = cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": auth_data})
        client_data = self._client_data("webauthn.create", challenge, origin or self.origin)
        return {
            "id": b64url(cred.credential_id),
            "rawId": b64url(cred.credential_id),
            "type": "public-key",
            "response": {
                "clientDataJSON": b64url(client_data),
                "attestationObject": b64url(attestation),
                "transports": ["internal"],
            },
            "clientExtensionResults": {},
            "authenticatorAttachment": "platform",
        }

    def assert_(
        self,
        *,
        challenge: bytes,
        credential: Credential | None = None,
        origin: str | None = None,
        rp_id: str | None = None,
        uv: bool | None = None,
        sign_count: int | None = None,
        forge_signature: bool = False,
        credential_id: bytes | None = None,
    ) -> dict[str, Any]:
        """The ``AuthenticationResponseJSON`` for ``challenge`` (discoverable: carries the user handle). The sign
        count increments unless ``sign_count`` is given (a regression test passes a lower value)."""
        cred = credential or self.credentials[-1]
        cred.sign_count = cred.sign_count + 1 if sign_count is None else sign_count
        rp_hash = hashlib.sha256((rp_id or self.rp_id).encode("ascii")).digest()
        auth_data = rp_hash + bytes([self._flags(attested=False, uv=uv)]) + cred.sign_count.to_bytes(4, "big")
        client_data = self._client_data("webauthn.get", challenge, origin or self.origin)
        signature = cred.private_key.sign(auth_data + hashlib.sha256(client_data).digest(), ec.ECDSA(hashes.SHA256()))
        if forge_signature:
            signature = ec.generate_private_key(ec.SECP256R1()).sign(
                auth_data + hashlib.sha256(client_data).digest(), ec.ECDSA(hashes.SHA256())
            )
        cid = credential_id or cred.credential_id
        return {
            "id": b64url(cid),
            "rawId": b64url(cid),
            "type": "public-key",
            "response": {
                "clientDataJSON": b64url(client_data),
                "authenticatorData": b64url(auth_data),
                "signature": b64url(signature),
                "userHandle": b64url(cred.user_handle),
            },
            "clientExtensionResults": {},
            "authenticatorAttachment": "platform",
        }
