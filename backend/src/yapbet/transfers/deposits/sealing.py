"""Sealed deposit-code storage (auth SEC-DC2; M1.5 foundation, decision DEC-3; revision 0008 h).

A deposit code is stored as

* ``code_hmac = HMAC-SHA-256(k_deposit_v, "yapbet/v1/deposit-code" ‖ code)`` — the unique lookup value the deposit
  ingestion matches memos through, and
* ``code_ciphertext = nonce ‖ AES-256-GCM(enc_key_v, nonce, code, aad = uuid16(code id))`` with
  ``enc_key_v = HMAC-SHA-256(k_deposit_v, "yapbet/v1/deposit-code-enc")`` — shown only to the code's owner,
* ``key_version = v`` — the ``k_deposit`` version both were made with (SEC-K2).

A leak of the ``deposit_code`` table alone therefore does not map future memos to accounts. ``k_deposit`` is a
symmetric application secret (``YAPBET_DEPOSIT_CODE_KEY_FILE``, ``yapbet.config``); it is not a YapChain key and
signs nothing. After a compromise a new version is added: new codes use it, and revoked codes stay attributable for
30 days through the old version (lookups try every configured version).

:func:`seal_plaintext_codes` is the migration path for rows written before 0008 (plaintext ``code``): it seals each
row and then clears the plaintext (``deposit_code_seal_guard`` allows exactly that order). Codes are never logged and
never appear in an exception message.

Owner: foundation (frozen for the streams). Stream C switches ``transfers/deposits/codes.py`` (issue, rotate,
resolve) and the deposit instructions to this storage (M1.5 contracts §5.4).
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass, field
from uuid import UUID

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from yapbet.config import Settings
from yapbet.db.tx import LockLevel, Tx
from yapbet.errors import InternalError

_LOOKUP_TAG = b"yapbet/v1/deposit-code"
_ENC_TAG = b"yapbet/v1/deposit-code-enc"
_NONCE_BYTES = 12


@dataclass(frozen=True, slots=True)
class Sealed:
    code_hmac: bytes
    code_ciphertext: bytes
    key_version: int


@dataclass(frozen=True, slots=True)
class DepositCodeSealer:
    """The configured ``k_deposit`` versions (ascending; the last is current)."""

    keys: tuple[tuple[int, bytes], ...] = field(repr=False)

    def __post_init__(self) -> None:
        if not self.keys or any(len(k) != 32 for _, k in self.keys):
            raise InternalError("k_deposit is not configured (YAPBET_DEPOSIT_CODE_KEY_FILE)")
        versions = [v for v, _ in self.keys]
        if versions != sorted(set(versions)):
            raise InternalError("k_deposit versions must be distinct and ascending")

    @property
    def current_version(self) -> int:
        return self.keys[-1][0]

    def _key(self, version: int) -> bytes:
        for v, k in self.keys:
            if v == version:
                return k
        raise InternalError(f"k_deposit version {version} is not configured")

    def lookup_hmac(self, code: str, version: int) -> bytes:
        return hmac.new(self._key(version), _LOOKUP_TAG + code.encode("ascii"), hashlib.sha256).digest()

    def lookup_hmacs(self, code: str) -> list[bytes]:
        """The lookup value of ``code`` under every configured version, current first (DEP-5 grace after a
        rotation of ``k_deposit``)."""
        return [self.lookup_hmac(code, v) for v, _ in reversed(self.keys)]

    def _aead(self, version: int) -> AESGCM:
        return AESGCM(hmac.new(self._key(version), _ENC_TAG, hashlib.sha256).digest())

    def seal(self, code_id: UUID, code: str) -> Sealed:
        version = self.current_version
        nonce = secrets.token_bytes(_NONCE_BYTES)
        ciphertext = nonce + self._aead(version).encrypt(nonce, code.encode("ascii"), code_id.bytes)
        return Sealed(self.lookup_hmac(code, version), ciphertext, version)

    def unseal(self, code_id: UUID, ciphertext: bytes, key_version: int) -> str:
        """The plaintext code for its owner; :class:`InternalError` if the copy does not belong to ``code_id`` or was
        altered (the message never contains the code)."""
        nonce, body = ciphertext[:_NONCE_BYTES], ciphertext[_NONCE_BYTES:]
        try:
            return self._aead(key_version).decrypt(nonce, body, code_id.bytes).decode("ascii")
        except (InvalidTag, UnicodeDecodeError) as exc:
            raise InternalError("a sealed deposit code failed authentication") from exc


def from_settings(settings: Settings) -> DepositCodeSealer | None:
    """The sealer of the process, or ``None`` outside production when no key file is configured (production refuses
    to start without one: ``require_app_secrets``)."""
    return DepositCodeSealer(settings.deposit_code_keys) if settings.deposit_code_keys else None


def seal_plaintext_codes(tx: Tx, sealer: DepositCodeSealer, *, limit: int = 1000) -> int:
    """Seal up to ``limit`` rows that still hold a plaintext code and clear the plaintext (revision 0008 migration
    path; idempotent: sealed rows are skipped). Returns the number of rows sealed."""
    rows = tx.lock(
        LockLevel.ITEM,
        """SELECT id, code FROM deposit_code WHERE code_hmac IS NULL AND code IS NOT NULL
            ORDER BY id LIMIT %s FOR UPDATE""",
        (limit,),
        key="deposit_code:seal-batch",
    ).fetchall()
    for row in rows:
        code_id, code = UUID(str(row[0])), str(row[1])
        sealed = sealer.seal(code_id, code)
        tx.execute(
            "UPDATE deposit_code SET code_hmac = %s, code_ciphertext = %s, key_version = %s WHERE id = %s",
            (sealed.code_hmac, sealed.code_ciphertext, sealed.key_version, code_id),
        )
        tx.execute("UPDATE deposit_code SET code = NULL WHERE id = %s", (code_id,))
    return len(rows)
