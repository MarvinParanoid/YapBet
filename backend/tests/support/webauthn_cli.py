"""Command-line front of the TEST-ONLY software authenticator (``tests/support/webauthn.py``) for the real-chain
acceptance scenario (``gateway/tests/integration/test_m15_api_e2e.py``), which runs in the gateway's environment
(no ``cbor2``, no ``cryptography`` application code) and therefore calls this file with the backend's interpreter.

    python webauthn_cli.py STATE.json register RP_ID ORIGIN CHALLENGE USER_HANDLE [--no-uv]
    python webauthn_cli.py STATE.json assert RP_ID ORIGIN CHALLENGE [--no-uv]

``CHALLENGE`` and ``USER_HANDLE`` are base64url (as the API's ``PublicKeyCredential*Options`` carry them). The output
(stdout) is the ``RegistrationResponseJSON`` / ``AuthenticationResponseJSON`` of the browser API. ``STATE.json`` holds
the one credential of this authenticator — generated at test time in the test's own temporary directory (mode 0600):
its id, its PKCS#8 private key, the user handle and the sign count. Nothing here is a YapChain key; passkeys never
sign or authorize chain transactions (SEC-PK7).
"""

from __future__ import annotations

import base64
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # the backend directory: ``tests.support``

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from tests.support.webauthn import Credential, SoftwareAuthenticator, b64url_decode


def _save(path: Path, cred: Credential) -> None:
    pem = cred.private_key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    state = {
        "credential_id": base64.b64encode(cred.credential_id).decode(),
        "private_key_pem": pem.decode(),
        "user_handle": base64.b64encode(cred.user_handle).decode(),
        "sign_count": cred.sign_count,
    }
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(state, fh)


def _load(path: Path) -> Credential:
    state = json.loads(path.read_text(encoding="utf-8"))
    key = serialization.load_pem_private_key(state["private_key_pem"].encode(), password=None)
    assert isinstance(key, ec.EllipticCurvePrivateKey)
    return Credential(base64.b64decode(state["credential_id"]), key, base64.b64decode(state["user_handle"]),
                      int(state["sign_count"]))  # fmt: skip


def main(argv: list[str]) -> int:
    state, command, rp_id, origin, challenge = Path(argv[1]), argv[2], argv[3], argv[4], b64url_decode(argv[5])
    uv = "--no-uv" not in argv
    auth = SoftwareAuthenticator(rp_id=rp_id, origin=origin, user_verification=uv)
    if command == "register":
        out = auth.register(challenge=challenge, user_handle=b64url_decode(argv[6]))
        _save(state, auth.credentials[-1])
    elif command == "assert":
        cred = _load(state)
        auth.credentials.append(cred)
        out = auth.assert_(challenge=challenge, credential=cred)
        _save(state, cred)  # the sign count moved on
    else:
        raise SystemExit(f"unknown command {command!r}")
    sys.stdout.write(json.dumps(out) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
