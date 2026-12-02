"""``[service] ttl_ms`` floor: an attempt's window must outlast the block-time lag of an idle heartbeat (F3)."""

from __future__ import annotations

from pathlib import Path

import pytest

from yapbet_gateway.errors import ConfigError
from yapbet_gateway.service.config import IDLE_BLOCK_TIME_LAG_MS, MIN_TTL_MS, TEST_ENV_GATE, load_service_config


def _load(tmp_path: Path, ttl_ms: int | None) -> int:
    toml = tmp_path / "gateway.toml"
    toml.write_text("[service]\n" + (f"ttl_ms = {ttl_ms}\n" if ttl_ms is not None else ""), encoding="utf-8")
    return load_service_config(toml, tmp_path / "journal.jsonl", "alice").ttl_ms


def test_default_ttl_outlasts_an_idle_heartbeat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(TEST_ENV_GATE, raising=False)
    assert _load(tmp_path, None) == 600_000 > MIN_TTL_MS > IDLE_BLOCK_TIME_LAG_MS
    assert _load(tmp_path, MIN_TTL_MS) == MIN_TTL_MS


@pytest.mark.parametrize("ttl_ms", [5_000, 300_000, MIN_TTL_MS - 1])
def test_ttl_below_the_idle_lag_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ttl_ms: int) -> None:
    """``last_block_time + 300 s`` after an idle heartbeat is already past at the next block (the M1.5 localnet
    conformance failure): such a configuration would sign attempts that expire before inclusion."""
    monkeypatch.delenv(TEST_ENV_GATE, raising=False)
    with pytest.raises(ConfigError, match="ttl_ms"):
        _load(tmp_path, ttl_ms)


def test_short_ttl_only_for_fault_tests(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(TEST_ENV_GATE, "test")  # the failpoint gate: deliberate expiry in fault tests
    assert _load(tmp_path, 5_000) == 5_000
    monkeypatch.setenv(TEST_ENV_GATE, "production")
    with pytest.raises(ConfigError):
        _load(tmp_path, 5_000)
