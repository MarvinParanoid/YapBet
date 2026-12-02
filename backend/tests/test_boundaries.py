"""Module boundaries (REQ-B8, D16): the backend never imports or installs the chain gateway or chain/wallet key or
transaction-signing code. M1.3 (integration contracts §5) narrows the name rule: exactly one module may hold the
**application** log-signing key (``evidence/log_signing.py``; Ed25519 over YapBet records, never a YapChain key);
chain/wallet key and transaction-signing names stay forbidden everywhere."""

from __future__ import annotations

import ast
import importlib.util
import re
import subprocess
import sys
import tomllib
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
SRC = BACKEND / "src" / "yapbet"
LINT_IMPORTS = Path(sys.executable).parent / "lint-imports"
# Names suggesting chain or wallet key material or transaction signing: forbidden for every backend module.
CHAIN_KEY_NAME = re.compile(
    r"(^|_)(keystore|keyring|mnemonic|wallet\w*|seed|passphrase|reserve_key\w*|tx_sign\w*|chain_sign\w*|signer)($|_)"
)
# Generic signing or key names: forbidden too, except the allow-listed application log-signing module.
FORBIDDEN_NAME = re.compile(r"(^|_)(sign\w*|signer|signatures?|keys?|keystore|keyring|mnemonic|wallet\w*|seed)($|_)")
APPLICATION_SIGNING_MODULES = frozenset({"evidence/log_signing.py"})
# Words that would tie the application signing module to chain keys or transactions.
CHAIN_WORDS = re.compile(r"keystore|passphrase|mnemonic|yapbet_gateway|cli_bridge|sign_tx|broadcast|nonce", re.I)


def test_import_linter_contracts_are_kept() -> None:
    result = subprocess.run([str(LINT_IMPORTS)], cwd=BACKEND, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "4 kept, 0 broken" in result.stdout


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


def _modules() -> list[tuple[str, str]]:
    return [
        (path.relative_to(SRC).as_posix(), path.stem)
        for path in SRC.rglob("*")
        if (path.suffix == ".py" or path.is_dir()) and "__pycache__" not in path.parts
    ]


def test_no_chain_key_or_transaction_signing_modules_in_the_backend() -> None:
    assert [rel for rel, stem in _modules() if CHAIN_KEY_NAME.search(stem)] == []


def test_signing_or_key_names_only_for_the_application_log_signing_module() -> None:
    offenders = [rel for rel, stem in _modules() if FORBIDDEN_NAME.search(stem)]
    assert sorted(offenders) == sorted(APPLICATION_SIGNING_MODULES)


def _code_words(path: Path) -> str:
    """Identifiers and string constants of a module, without docstrings and comments (they may explain the rule)."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docstrings = {
        id(node.body[0].value)
        for node in ast.walk(tree)
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
        and node.body
        and isinstance(node.body[0], ast.Expr)
        and isinstance(node.body[0].value, ast.Constant)
    }
    words: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings:
            words.append(node.value)
        elif isinstance(node, ast.Name):
            words.append(node.id)
        elif isinstance(node, ast.Attribute):
            words.append(node.attr)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            words.extend(a.name for a in node.names)
            words.append(getattr(node, "module", None) or "")
    return "\n".join(words)


def test_application_signing_module_has_no_chain_vocabulary() -> None:
    for rel in APPLICATION_SIGNING_MODULES:
        assert not CHAIN_WORDS.search(_code_words(SRC / rel)), rel


def test_no_test_signer_in_backend_code() -> None:
    """``yapbet_canonical.TestSigner`` is for tests and tools only; the backend signs with ``LogSigner``."""
    assert [p for p in SRC.rglob("*.py") if "TestSigner" in p.read_text(encoding="utf-8")] == []


def test_gateway_never_references_the_application_signing_key() -> None:
    """Separate keys, separate processes: the gateway holds only chain keys and never the application key."""
    gateway = BACKEND.parent / "gateway" / "src"
    for path in gateway.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "LOG_SIGNING_KEY" not in text and "yapbet-log-signing" not in text, path


def test_backend_never_references_chain_key_material() -> None:
    """The backend has no setting, file or code path for a YapChain keystore or its passphrase."""
    offenders = [
        str(path.relative_to(SRC))
        for path in SRC.rglob("*.py")
        if re.search(r"keystore|passphrase|mnemonic", _code_words(path), re.I)
    ]
    assert offenders == []


def test_chain_key_name_pattern() -> None:
    for bad in (
        "keystore",
        "wallet_keys",
        "tx_signer",
        "tx_signing",
        "chain_signing",
        "reserve_keys",
        "seed",
        "signer",
    ):
        assert CHAIN_KEY_NAME.search(bad), bad
    for good in ("log_signing", "sessions", "log", "ids", "design"):
        assert not CHAIN_KEY_NAME.search(good), good


def test_forbidden_name_pattern() -> None:
    for bad in ("signing", "tx_signer", "keys", "keystore", "wallet_keys", "signature", "hot_key"):
        assert FORBIDDEN_NAME.search(bad), bad
    for good in ("idempotency", "jobs", "outbox", "events", "monkey_patch", "design"):
        assert not FORBIDDEN_NAME.search(good), good
