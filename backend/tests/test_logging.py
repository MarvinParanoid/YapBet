"""JSON log lines: fixed fields, allow-listed extras, redaction of registered secrets, key digests."""

from __future__ import annotations

import json
import logging
import sys

from yapbet.logging import JsonFormatter, key_digest, register_secret, request_id_var


def _format(record_extra: dict[str, object], msg: str = "") -> dict[str, object]:
    record = logging.LogRecord("yapbet.test", logging.INFO, __file__, 1, msg, None, None)
    for k, v in record_extra.items():
        setattr(record, k, v)
    return dict(json.loads(JsonFormatter().format(record)))


def test_line_has_the_fixed_fields() -> None:
    token = request_id_var.set("0190f3a4-1c2b-7d3e-8f4a-5b6c7d8e9f01")
    try:
        line = _format({"event": "request", "status": 201, "route": "/x"})
    finally:
        request_id_var.reset(token)
    assert {"ts", "level", "service", "version", "request_id", "event", "logger"} <= set(line)
    assert line["request_id"] == "0190f3a4-1c2b-7d3e-8f4a-5b6c7d8e9f01"
    assert line["status"] == 201 and line["event"] == "request"
    assert str(line["ts"]).endswith("Z")


def test_unknown_extra_fields_are_dropped() -> None:
    line = _format({"event": "x", "body": "member text", "email": "a@b.c", "ip": "198.51.100.7", "headers": {}})
    assert not {"body", "email", "ip", "headers"} & set(line)


def test_registered_secrets_are_redacted_everywhere() -> None:
    register_secret("pg-password-0001")
    line = _format({"event": "x"}, msg="connection to db failed: password pg-password-0001")
    assert "pg-password-0001" not in json.dumps(line)
    assert "[REDACTED]" in str(line["message"])


def test_short_values_are_not_registered() -> None:
    register_secret("abc")
    assert _format({"event": "x"}, msg="abc")["message"] == "abc"


def _boom() -> None:
    raise ValueError("value=member-secret-text")


def test_exceptions_log_class_and_frames_not_messages() -> None:
    try:
        _boom()
    except ValueError:
        record = logging.LogRecord("t", logging.ERROR, __file__, 1, "", None, sys.exc_info())
    line = json.loads(JsonFormatter().format(record))
    assert line["error_class"] == "ValueError"
    assert "member-secret-text" not in json.dumps(line)


def test_key_digest_is_short_and_stable() -> None:
    assert key_digest("k") == key_digest("k")
    assert len(key_digest("0190f3a4-1c2b-7d3e-8f4a-5b6c7d8e9f01")) == 12
