"""Stream E unit tests without a database: email normalisation (SEC-L3), signed cursors (PG-2), Bech32m address
input (SEC-W11), durations (TM-3)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from tests.support import factories as f
from yapbet.api import common
from yapbet.api.routes.communities import duration_seconds
from yapbet.api.routes.yap import canonical_address
from yapbet.errors import AddressInvalid
from yapbet.identity import emails


def test_email_normalisation_keeps_the_local_part_and_folds_the_domain() -> None:
    assert emails.normalize("  John.Doe+x@Example.ORG ") == "John.Doe+x@example.org"
    assert emails.normalize("ivan@пример.рф") == "ivan@xn--e1afmkfd.xn--p1ai"
    k = bytes(32)
    assert emails.email_hash(k, "A@example.org") == emails.email_hash(k, "a@example.org")
    assert emails.mask("john@example.org") == "j***@example.org"
    for bad in ("", "no-at", "a@b", "a@@b.c", "a b@c.de", "@c.de", "a@.de"):
        with pytest.raises(emails.InvalidEmail):
            emails.normalize(bad)


def test_cursors_are_bound_to_user_operation_filters_and_age() -> None:
    k, user, now = bytes(range(32)), uuid4(), datetime(2026, 12, 2, tzinfo=UTC)
    c = common.encode_cursor(k, user_id=user, operation="op", filters={"a": 1}, position=["x", "y"], now=now)
    assert common.decode_cursor(k, c, user_id=user, operation="op", filters={"a": 1}, now=now) == ["x", "y"]
    for kwargs in ({"user_id": uuid4()}, {"operation": "other"}, {"filters": {"a": 2}},
                   {"now": now + timedelta(hours=25)}):  # fmt: skip
        args = {"user_id": user, "operation": "op", "filters": {"a": 1}, "now": now, **kwargs}
        with pytest.raises(common.InvalidCursor):
            common.decode_cursor(k, c, **args)  # type: ignore[arg-type]
    with pytest.raises(common.InvalidCursor):
        common.decode_cursor(bytes(32), c, user_id=user, operation="op", filters={"a": 1}, now=now)
    with pytest.raises(common.InvalidCursor):
        common.decode_cursor(k, "AAAA", user_id=user, operation="op", filters={"a": 1}, now=now)


def test_address_input_is_canonicalised_or_refused_with_a_reason() -> None:
    good = f.tyap_address()
    assert canonical_address(f" {good.upper()} ") == good
    # Replace the last checksum character with a different Bech32 character, so the value is never the valid address.
    bad_checksum = good[:-1] + ("q" if good[-1] != "q" else "p")
    assert bad_checksum != good
    cases = {"MALFORMED": "hello", "WRONG_NETWORK": "yap1" + good[5:], "BAD_CHECKSUM": bad_checksum}
    for reason, value in cases.items():
        with pytest.raises(AddressInvalid) as exc:
            canonical_address(value)
        assert exc.value.params["reason"] == reason, value


def test_durations_in_days_and_hours() -> None:
    assert duration_seconds("P7D") == 7 * 86400 and duration_seconds("PT48H") == 172800
    assert duration_seconds("P1DT2H") == 93600
    assert duration_seconds("P") is None and duration_seconds("PT30M") is None
