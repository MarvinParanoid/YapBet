"""Module boundaries (REQ-B8, D16): the backend never imports or installs the chain gateway or key/signing code."""

from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
import tomllib
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
SRC = BACKEND / "src" / "yapbet"
LINT_IMPORTS = Path(sys.executable).parent / "lint-imports"
# A module or package whose name suggests key material or transaction signing does not belong in the backend.
FORBIDDEN_NAME = re.compile(r"(^|_)(sign\w*|signer|signatures?|keys?|keystore|keyring|mnemonic|wallet\w*|seed)($|_)")


def test_import_linter_contracts_are_kept() -> None:
    result = subprocess.run([str(LINT_IMPORTS)], cwd=BACKEND, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "3 kept, 0 broken" in result.stdout


def test_gateway_contract_catches_a_violation(tmp_path: Path) -> None:
    """The forbidden contract is effective: a module importing yapbet_gateway breaks it."""
    pkg = tmp_path / "yapbet"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("")
    (pkg / "bad.py").write_text("import yapbet_gateway.signing\n")
    config = tomllib.loads((BACKEND / "pyproject.toml").read_text())["tool"]["importlinter"]
    gateway = next(c for c in config["contracts"] if "gateway" in c["name"])
    (tmp_path / ".importlinter").write_text(
        "[importlinter]\nroot_package = yapbet\ninclude_external_packages = True\n\n"
        "[importlinter:contract:gateway]\n"
        f"name = {gateway['name']}\ntype = forbidden\n"
        f"source_modules =\n    {gateway['source_modules'][0]}\n"
        f"forbidden_modules =\n    {gateway['forbidden_modules'][0]}\n"
    )
    result = subprocess.run(
        [str(LINT_IMPORTS), "--config", str(tmp_path / ".importlinter")],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        env={"PYTHONPATH": str(tmp_path), "PATH": "/usr/bin:/bin"},
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert "BROKEN" in result.stdout and "yapbet.bad -> yapbet_gateway" in result.stdout


def test_gateway_is_not_installed_or_locked() -> None:
    assert importlib.util.find_spec("yapbet_gateway") is None
    lock = tomllib.loads((BACKEND / "uv.lock").read_text())
    names = {p["name"] for p in lock["package"]}
    assert not {n for n in names if "gateway" in n}
    project = tomllib.loads((BACKEND / "pyproject.toml").read_text())["project"]
    assert not [d for d in project["dependencies"] if "gateway" in d]


def test_no_signing_or_key_modules_in_the_backend() -> None:
    offenders = [
        str(path.relative_to(SRC))
        for path in SRC.rglob("*")
        if (path.suffix == ".py" or path.is_dir()) and FORBIDDEN_NAME.search(path.stem)
    ]
    assert offenders == []


def test_forbidden_name_pattern() -> None:
    for bad in ("signing", "tx_signer", "keys", "keystore", "wallet_keys", "signature", "hot_key"):
        assert FORBIDDEN_NAME.search(bad), bad
    for good in ("idempotency", "jobs", "outbox", "events", "monkey_patch", "design"):
        assert not FORBIDDEN_NAME.search(good), good
