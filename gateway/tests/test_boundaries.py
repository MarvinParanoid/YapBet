"""Gateway isolation (REQ-B8, SEC-GW1): import boundaries and the single place that invokes signing."""

from __future__ import annotations

import ast
from pathlib import Path

GATEWAY = Path(__file__).resolve().parents[1]
SRC = GATEWAY / "src" / "yapbet_gateway"
REPO = GATEWAY.parent


def _imports(path: Path) -> set[str]:
    out: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            out.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            out.add(node.module)
    return out


def test_gateway_never_imports_the_application() -> None:
    for f in [*SRC.rglob("*.py"), *(GATEWAY / "tests").rglob("*.py"), *(GATEWAY / "localnet").rglob("*.py")]:
        for mod in _imports(f):
            assert mod.split(".")[0] != "yapbet", f"{f} imports {mod}"


def test_application_never_imports_the_gateway() -> None:
    backend = REPO / "backend"
    skip = {".venv", "venv", "site-packages", "node_modules", "__pycache__"}
    files = [f for f in backend.rglob("*.py") if not skip & set(f.parts)] if backend.exists() else []
    for f in files:
        for mod in _imports(f):
            assert mod.split(".")[0] != "yapbet_gateway", f"{f} imports {mod}"


def test_only_the_cli_bridge_invokes_signing() -> None:
    """`tx transfer` (the signing command) and subprocess appear only in the bridge; the fake signer is test-only."""
    for f in SRC.rglob("*.py"):
        text = f.read_text(encoding="utf-8")
        rel = f.relative_to(SRC).as_posix()
        if '"transfer",' in text and '"tx",' in text:
            assert rel == "cli_bridge.py", rel
        if "import subprocess" in text:
            assert rel == "cli_bridge.py", rel
        if rel != "testing/fake_signer.py" and not rel.startswith("testing/"):
            assert "fake_signature(" not in text or rel == "fake_chain.py", rel


def test_runtime_dependencies_are_minimal_and_pinned() -> None:
    """M1.2: exactly one runtime dependency, psycopg (the gateway's own database connection), pinned exactly; the
    application package is never a dependency (the schema comes from yapbet-migrate as a subprocess in tests)."""
    import tomllib

    pp = tomllib.loads((GATEWAY / "pyproject.toml").read_text(encoding="utf-8"))
    assert pp["project"]["dependencies"] == ["psycopg[binary]==3.3.9"]
    assert pp["project"]["requires-python"] == ">=3.14"
    lock = tomllib.loads((GATEWAY / "uv.lock").read_text(encoding="utf-8"))
    names = {p["name"] for p in lock["package"]}
    assert not {n for n in names if n.startswith("yapbet") and n != "yapbet-gateway"}
