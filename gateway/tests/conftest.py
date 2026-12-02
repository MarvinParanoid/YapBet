from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from yapbet_gateway.pin import YapChainPin, load_pin

VECTORS = Path(__file__).parent / "vectors" / "yapchain-093927a"


def load_vectors(name: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((VECTORS / name).read_text(encoding="utf-8"))
    return data


@pytest.fixture(scope="session")
def pin() -> YapChainPin:
    return load_pin()
