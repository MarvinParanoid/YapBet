"""Deposit attribution rules (accounting §4.4) and deposit codes, as pure functions."""

from __future__ import annotations

from uuid import uuid4

import pytest

from yapbet.config import ConfigError, load_settings
from yapbet.errors import ValidationFailed
from yapbet.transfers.deposits import codes
from yapbet.transfers.deposits.attribution import Arrival, Candidate, FundingConfig, SuspenseReason, decide

FAUCET = "tyap1faucet"
FUNDING = FundingConfig(frozenset({FAUCET}), b"grant", b"fees", b"equity")
ALICE = Candidate(uuid4(), "ACTIVE", uuid4())
BOB = Candidate(uuid4(), "ACTIVE")


def _d(sender: str = "tyap1x", role: str = "HOT", memo: bytes = b"", **kw: object) -> object:
    return decide(sender=sender, recipient_role=role, memo=memo, funding=FUNDING,
                  by_code=kw.get("code"), by_address=kw.get("address"))  # type: ignore[arg-type]  # fmt: skip


@pytest.mark.parametrize(
    ("kwargs", "arrival", "purpose"),
    [
        ({"sender": FAUCET, "memo": b"grant"}, Arrival.GRANT_BUDGET, "GRANT_BUDGET"),
        ({"sender": FAUCET, "memo": b"fees"}, Arrival.OPERATOR_FEES, "OPERATOR_FEES"),
        ({"sender": FAUCET, "memo": b"equity"}, Arrival.OPERATOR_EQUITY, "OPERATOR_EQUITY"),
        ({"sender": FAUCET, "memo": b"x", "code": ALICE}, Arrival.SUSPENSE, "MEMBER"),  # rule 3 beats a code
        ({"code": ALICE, "address": BOB}, Arrival.MEMBER_BY_CODE, "MEMBER"),  # rule 4 beats rule 5
        ({"address": BOB}, Arrival.MEMBER_BY_ADDRESS, "MEMBER"),
        ({}, Arrival.SUSPENSE, "MEMBER"),
        ({"role": "COLD", "code": ALICE}, Arrival.SUSPENSE, "MEMBER"),
        ({"role": "ANCHOR", "address": BOB}, Arrival.SUSPENSE, "MEMBER"),
        ({"code": Candidate(uuid4(), "DELETED", uuid4()), "address": BOB}, Arrival.SUSPENSE, "MEMBER"),
        ({"code": Candidate(uuid4(), "DELETION_PENDING", uuid4())}, Arrival.MEMBER_BY_CODE, "MEMBER"),
    ],
)
def test_rules_first_match(kwargs: dict[str, object], arrival: Arrival, purpose: str) -> None:
    d = _d(**kwargs)  # type: ignore[arg-type]
    assert d.arrival is arrival and d.purpose == purpose  # type: ignore[attr-defined]


def test_decision_details() -> None:
    assert _d(code=ALICE).deposit_code_id == ALICE.deposit_code_id  # type: ignore[attr-defined]
    assert _d(address=BOB).deposit_code_id is None  # type: ignore[attr-defined]
    assert _d(role="COLD").suspense_reason is SuspenseReason.NOT_HOT_RESERVE  # type: ignore[attr-defined]
    assert _d(sender=FAUCET).suspense_reason is SuspenseReason.FUNDING_MEMO_UNKNOWN  # type: ignore[attr-defined]


def test_funding_config_from_settings_and_validation() -> None:
    env = {"YAPBET_ENVIRONMENT": "test", "YAPBET_FUNDING_ADDRESSES": " a , b ,", "YAPBET_GRANT_FUNDING_MEMO": "g"}
    cfg = FundingConfig.from_settings(load_settings(env))
    assert cfg.funding_addresses == frozenset({"a", "b"}) and cfg.grant_memo == b"g" and cfg.equity_memo is None
    assert FundingConfig.from_settings(load_settings({"YAPBET_ENVIRONMENT": "test"})) == FundingConfig()
    with pytest.raises(ConfigError):
        load_settings(
            {"YAPBET_ENVIRONMENT": "test", "YAPBET_GRANT_FUNDING_MEMO": "m", "YAPBET_EQUITY_FUNDING_MEMO": "m"}
        )
    with pytest.raises(ValidationFailed):
        FundingConfig(grant_memo=b"same", equity_memo=b"same")
    with pytest.raises(ValidationFailed):
        FundingConfig(grant_memo=b"x" * 129)


def test_codes_are_ten_random_bytes_in_base32() -> None:
    seen = {codes.generate_code() for _ in range(200)}
    assert len(seen) == 200 and all(codes.CODE_RE.fullmatch(c) for c in seen)
    c = next(iter(seen))
    assert codes.memo_code(c.encode()) == c
    assert codes.memo_code(f" {c.lower()}\r\n".encode()) == c
    assert codes.memo_code((c + "A").encode()) is None
    assert codes.memo_code(c[:-1].encode() + b"1") is None
    assert codes.memo_code(b"\xff" * 16) is None
