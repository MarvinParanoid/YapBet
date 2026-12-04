"""Configuration: fail-safe defaults, secrets only from files, refusal of unsafe production settings."""

from __future__ import annotations

from pathlib import Path

import pytest

from yapbet.config import ConfigError, Environment, check_secret_file, load_settings, require
from yapbet.logging import redact


def _secret(tmp_path: Path, value: str, mode: int = 0o600) -> Path:
    path = tmp_path / "pw"
    path.write_text(value + "\n")
    path.chmod(mode)
    return path


def test_default_environment_is_production() -> None:
    assert load_settings({}).environment is Environment.PRODUCTION


def test_production_requires_password_files(tmp_path: Path) -> None:
    env = {"YAPBET_APP_DATABASE_URL": "postgresql://app@db/yapbet"}
    with pytest.raises(ConfigError, match="PASSWORD_FILE is required"):
        load_settings(env)
    pw = _secret(tmp_path, "s3cret-value-1")
    settings = load_settings({**env, "YAPBET_APP_DATABASE_PASSWORD_FILE": str(pw)})
    assert settings.app_db is not None and settings.app_db.password == "s3cret-value-1"
    assert "s3cret-value-1" not in repr(settings)
    assert "password=s3cret-value-1" in settings.app_db.conninfo()


def test_secret_values_are_registered_for_redaction(tmp_path: Path) -> None:
    pw = _secret(tmp_path, "registered-secret-42")
    load_settings(
        {
            "YAPBET_ENVIRONMENT": "test",
            "YAPBET_APP_DATABASE_URL": "postgresql://a@h/d",
            "YAPBET_APP_DATABASE_PASSWORD_FILE": str(pw),
        }
    )
    assert redact("error: password registered-secret-42 rejected") == "error: password [REDACTED] rejected"


def test_url_passwords_are_refused_in_production_only() -> None:
    url = "postgresql://app:inline-pw-123@db/yapbet"
    with pytest.raises(ConfigError, match="must not contain a password"):
        load_settings({"YAPBET_APP_DATABASE_URL": url})
    settings = load_settings({"YAPBET_ENVIRONMENT": "development", "YAPBET_APP_DATABASE_URL": url})
    assert settings.app_db is not None
    assert redact(url) == "postgresql://app:[REDACTED]@db/yapbet"


@pytest.mark.parametrize("mode", [0o644, 0o640, 0o604])
def test_secret_files_must_be_private(tmp_path: Path, mode: int) -> None:
    pw = _secret(tmp_path, "x" * 10, mode)
    with pytest.raises(ConfigError, match="group or others"):
        check_secret_file(pw)
    with pytest.raises(ConfigError):
        load_settings({"YAPBET_APP_DATABASE_URL": "postgresql://a@h/d", "YAPBET_APP_DATABASE_PASSWORD_FILE": str(pw)})


def test_empty_secret_file_is_refused(tmp_path: Path) -> None:
    pw = tmp_path / "pw"
    pw.write_text("")
    pw.chmod(0o600)
    with pytest.raises(ConfigError, match="empty"):
        check_secret_file(pw)


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"YAPBET_ENVIRONMENT": "staging"}, "YAPBET_ENVIRONMENT"),
        ({"YAPBET_LOG_LEVEL": "LOUD"}, "YAPBET_LOG_LEVEL"),
        ({"YAPBET_API_PORT": "70000"}, "YAPBET_API_PORT"),
        ({"YAPBET_API_PORT": "abc"}, "YAPBET_API_PORT"),
        ({"YAPBET_FAILPOINTS": "a=kill", "YAPBET_ENVIRONMENT": "development"}, "only allowed"),
        ({"YAPBET_OUTBOX_SINK": "mailgun"}, "YAPBET_OUTBOX_SINK"),
        ({"YAPBET_OUTBOX_SINK": "file", "YAPBET_ENVIRONMENT": "test"}, "YAPBET_OUTBOX_SINK_DIR"),
        ({"YAPBET_APP_DATABASE_URL": "mysql://x/y", "YAPBET_ENVIRONMENT": "test"}, "postgresql://"),
    ],
)
def test_invalid_values(env: dict[str, str], message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        load_settings(env)


def test_require_names_missing_databases() -> None:
    settings = load_settings({"YAPBET_ENVIRONMENT": "test"})
    with pytest.raises(ConfigError, match="YAPBET_APP_DATABASE_URL, YAPBET_MAINTENANCE_DATABASE_URL"):
        require(settings, "app", "maintenance")
