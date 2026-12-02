"""Shared test fixtures: locate the repository's spec artefacts relative to the repository root."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest


def _repo_root() -> Path:
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "docs" / "spec" / "vectors" / "crypto").is_dir():
            return parent
    raise RuntimeError("repository root with docs/spec/vectors/crypto not found above " + str(here))


REPO_ROOT = _repo_root()
SPEC_DIR = REPO_ROOT / "docs" / "spec"
VECTORS_DIR = SPEC_DIR / "vectors" / "crypto"
SCHEMAS_DIR = SPEC_DIR / "schemas"


def load_vector_files() -> dict[str, dict[str, Any]]:
    """Every vector file of docs/spec/vectors/crypto/, by file name."""
    files = sorted(VECTORS_DIR.glob("*.json"))
    return {f.name: json.loads(f.read_text(encoding="utf-8")) for f in files}


@pytest.fixture(scope="session")
def vector_files() -> dict[str, dict[str, Any]]:
    return load_vector_files()
