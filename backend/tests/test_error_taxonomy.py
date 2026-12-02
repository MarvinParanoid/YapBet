"""Error taxonomy (yapbet.errors, contract §10): database errors map to service errors, service errors to problems."""

from __future__ import annotations

import pytest

from tests.support.testdb import TestDatabase
from yapbet.db.errors import translate_db_errors
from yapbet.errors import (
    DomainError,
    ExposureFrozen,
    GuardRejected,
    InsufficientBalance,
    InternalError,
    LedgerRejected,
    PostingKeyConflict,
    PrivilegeViolation,
    TransientError,
    YapbetError,
)
from yapbet.platform.errors import problem_from


def test_every_class_has_a_catalogue_code() -> None:
    def walk(cls: type[YapbetError]) -> list[type[YapbetError]]:
        return [cls, *(c for sub in cls.__subclasses__() for c in walk(sub))]

    classes = walk(YapbetError)
    assert len(classes) >= 25
    for cls in classes:
        assert cls.code.isupper() and 400 <= cls.http_status <= 599, cls
        if issubclass(cls, InternalError):
            assert (cls.code, cls.http_status, cls.retryable) == ("INTERNAL_ERROR", 500, True), cls
        if issubclass(cls, TransientError):
            assert (cls.code, cls.http_status) == ("SERVICE_UNAVAILABLE", 503), cls


def test_problem_rendering_hides_internal_details() -> None:
    p = problem_from(InsufficientBalance("not enough", params={"limits": {"available": "5"}}))
    assert (p.status, p.code, p.detail, p.params) == (
        422,
        "INSUFFICIENT_BALANCE",
        "not enough",
        {"limits": {"available": "5"}},
    )
    p = problem_from(PostingKeyConflict("posting key 'x' exists", params={"key": "x"}))
    assert (p.status, p.code, p.params) == (500, "INTERNAL_ERROR", {})
    assert "posting key" not in p.detail
    p = problem_from(ExposureFrozen("frozen"))
    assert (p.status, p.code) == (503, "RESERVE_FROZEN")
    p = problem_from(TransientError("busy"))
    assert (p.status, p.code) == (503, "SERVICE_UNAVAILABLE")
    assert issubclass(ExposureFrozen, DomainError) and ExposureFrozen.retryable


@pytest.mark.db
def test_database_errors_are_classified(db: TestDatabase) -> None:
    with db.app() as conn:
        with pytest.raises(PrivilegeViolation), translate_db_errors():
            conn.execute("INSERT INTO yapbet.chain_tx (yap_tx_id) VALUES ('\\x00')")
        with pytest.raises(LedgerRejected), translate_db_errors():  # a MEMBER account needs its user (CHECK)
            conn.execute("INSERT INTO yapbet.ledger_account (id, kind) VALUES (gen_random_uuid(), 'MEMBER')")
        with pytest.raises(GuardRejected), translate_db_errors():
            conn.execute(
                "INSERT INTO yapbet.system_flag (name, active, reason, set_by) VALUES ('nope', true, 'r', 's')"
            )
    with db.owner() as holder, db.app() as waiter:
        holder.execute("BEGIN")
        holder.execute("LOCK TABLE yapbet.job_item_failure IN ACCESS EXCLUSIVE MODE")
        waiter.execute("SET lock_timeout = '50ms'")
        with pytest.raises(TransientError) as info, translate_db_errors():
            waiter.execute("SELECT count(*) FROM yapbet.job_item_failure")
        assert info.value.params["sqlstate"] == "55P03"
        holder.execute("ROLLBACK")
    assert issubclass(InsufficientBalance, DomainError)
