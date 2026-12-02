"""Gateway-owned fee policy (R-3, F10): enforced BEFORE anything is signed.

Neither the CLI's offline signing nor ``yap network send`` limits the fee at the pin, so the gateway does: the fee of
a transaction is exactly ``min_fee`` — or ``min_fee + account_creation_fee`` for a transfer whose recipient does not
exist at signing — and never above the configured ceiling.
"""

from __future__ import annotations

from dataclasses import dataclass

from .errors import ConfigError, FeeRejected
from .model import ChainParams


@dataclass(frozen=True, slots=True)
class FeePolicy:
    min_fee: int
    account_creation_fee: int
    ceiling: int

    @classmethod
    def from_params(cls, params: ChainParams, ceiling: int | None = None) -> FeePolicy:
        top = params.min_fee + params.account_creation_fee
        c = top if ceiling is None else ceiling
        if c < params.min_fee:
            raise ConfigError(f"fee ceiling {c} is below min_fee {params.min_fee}: nothing could be signed")
        return cls(min_fee=params.min_fee, account_creation_fee=params.account_creation_fee, ceiling=c)

    def required_fee(self, creates_account: bool) -> int:
        return self.min_fee + (self.account_creation_fee if creates_account else 0)

    def check(self, fee: int, creates_account: bool) -> int:
        """Return ``fee`` if allowed for this obligation, else raise :class:`FeeRejected`."""
        if fee > self.ceiling:
            raise FeeRejected(f"fee {fee} yip is above the gateway ceiling {self.ceiling} yip")
        want = self.required_fee(creates_account)
        if fee != want:
            kind = "a creating transfer" if creates_account else "a transfer to an existing account"
            raise FeeRejected(f"fee {fee} yip is not the policy fee {want} yip for {kind}")
        return fee

    def select(self, creates_account: bool) -> int:
        return self.check(self.required_fee(creates_account), creates_account)
