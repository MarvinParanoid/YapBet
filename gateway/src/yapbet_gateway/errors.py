"""Exceptions of the chain gateway. Each one names a decision, never a guess about the chain."""

from __future__ import annotations


class GatewayError(Exception):
    """Base class."""


class ConfigError(GatewayError):
    """Configuration is missing, malformed or not allowed (for example a non-test key path in M1.1)."""


class PinMismatch(GatewayError):
    """The node, image or CLI does not match ``ops/yapchain.lock``: refuse to sign."""


class NetworkMismatch(GatewayError):
    """The node reports another chain id or genesis hash than configured: refuse to sign, alert (SEC-GW5)."""


class ParamsMismatch(GatewayError):
    """Protocol parameters on the node differ from the pin: fee previews would be wrong; refuse to sign."""


class ChainUnavailable(GatewayError):
    """The own node did not answer. Never a statement about any transaction."""


class StartupTimeout(GatewayError):
    """``yapbet-gateway serve`` gave up waiting for its own node or database (``[service] startup_timeout_seconds``);
    nothing was signed, broadcast or recorded."""


class FeeRejected(GatewayError):
    """The requested fee violates the gateway-owned fee policy (R-3); raised before anything is signed."""


class ObligationRejected(GatewayError):
    """The obligation cannot be signed as given (memo too long, amount 0, recipient = sender, expiry window)."""


class SenderHalted(GatewayError):
    """Signing for this sender is halted (foreign transaction on a gateway nonce, or a verification mismatch)."""


class SignedTxMismatch(GatewayError):
    """The signed bytes do not match the intended obligation (R-3); the bytes were destroyed before broadcast."""

    def __init__(self, fields: list[str]) -> None:
        super().__init__("signed transaction differs from the obligation in: " + ", ".join(fields))
        self.fields = fields


class SigningFailed(GatewayError):
    """The signer did not produce a file. Nothing exists that could be broadcast."""


class BroadcastRefused(GatewayError):
    """Broadcasting this attempt is not allowed in its current state (not journaled, terminal, halted)."""


class JournalError(GatewayError):
    """The append-only journal is unreadable, corrupted or inconsistent with its bytes."""


class DatabaseConfigError(ConfigError):
    """The gateway's database settings are missing or unsafe (password in the URL, readable password file)."""


class DatabaseRoleMismatch(GatewayError):
    """The database session is not the chain gateway role (``yapbet_gateway``): refuse to run (database-design §5)."""
