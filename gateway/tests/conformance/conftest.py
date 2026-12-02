from __future__ import annotations

from collections.abc import Iterator

import pytest

from tests.conformance.envs import ChainEnv, FakeEnv, LocalnetEnv, localnet_config
from yapbet_gateway.pin import YapChainPin

_LOCALNET: dict[str, LocalnetEnv] = {}


@pytest.fixture(
    params=[
        pytest.param("fake", id="fake"),
        pytest.param("localnet", id="localnet", marks=[pytest.mark.localnet, pytest.mark.internal_interface]),
    ]
)
def env(request: pytest.FixtureRequest, pin: YapChainPin) -> Iterator[ChainEnv]:
    if request.param == "fake":
        yield FakeEnv(pin)
        return
    cfg = localnet_config()
    if cfg is None:
        pytest.skip(
            "localnet conformance needs YAPBET_LOCALNET=1 and YAPBET_LOCALNET_CONFIG=<dir>/yapbet-localnet.json"
        )
    if "env" not in _LOCALNET:
        _LOCALNET["env"] = LocalnetEnv(pin, cfg)
    yield _LOCALNET["env"]
