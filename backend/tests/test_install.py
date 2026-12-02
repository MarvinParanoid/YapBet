"""Clean install from the lock file (``uv sync --locked``) into a fresh environment."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]


@pytest.mark.slow
def test_uv_sync_locked_into_a_fresh_environment(tmp_path: Path) -> None:
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv is not on PATH")
    env = {**os.environ, "UV_PROJECT_ENVIRONMENT": str(tmp_path / "venv")}
    env.pop("VIRTUAL_ENV", None)
    check = subprocess.run([uv, "lock", "--check"], cwd=BACKEND, env=env, capture_output=True, text=True, check=False)
    assert check.returncode == 0, check.stderr
    sync = subprocess.run(
        [uv, "sync", "--locked", "--no-dev"], cwd=BACKEND, env=env, capture_output=True, text=True, check=False
    )
    assert sync.returncode == 0, sync.stderr
    venv = tmp_path / "venv" / "bin"
    for script in ("yapbet-api", "yapbet-worker", "yapbet-migrate"):
        assert (venv / script).exists(), script
    probe = subprocess.run(
        [
            str(venv / "python"),
            "-c",
            "import yapbet.api.app, yapbet.worker.main, yapbet.cli.migrate; "
            "import importlib.util as u; assert u.find_spec('yapbet_gateway') is None; "
            "assert u.find_spec('pytest') is None",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert probe.returncode == 0, probe.stderr
