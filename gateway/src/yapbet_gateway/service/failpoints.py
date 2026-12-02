"""Failpoints of the gateway service (crash and race tests; test-strategy.md §3.9).

Active only when ``YAPBET_GATEWAY_ENVIRONMENT=test`` and ``YAPBET_GATEWAY_FAILPOINTS`` names them
(``name=action[,name=action…]``): ``kill`` (``SIGKILL`` of the own process: the closest thing to a power cut),
``raise`` (:class:`FailpointError`), ``sleep:<seconds>``, ``wait:<path>`` (block until the file exists). In-process
tests register a hook with :func:`set_hook` instead. Production never configures them.
"""

from __future__ import annotations

import logging
import os
import signal
import time
from collections.abc import Callable
from pathlib import Path

logger = logging.getLogger("yapbet_gateway.service")

ENV = "YAPBET_GATEWAY_FAILPOINTS"
ENV_GATE = "YAPBET_GATEWAY_ENVIRONMENT"

_actions: dict[str, str] = {}
_hooks: dict[str, Callable[[], None]] = {}


class FailpointError(RuntimeError):
    """Raised by a failpoint with action ``raise``."""


def configure_from_env() -> None:
    _actions.clear()
    spec = os.environ.get(ENV, "").strip()
    if not spec:
        return
    if os.environ.get(ENV_GATE) != "test":
        raise RuntimeError(f"{ENV} is only allowed with {ENV_GATE}=test")
    for item in spec.split(","):
        name, _, action = item.strip().partition("=")
        if name:
            _actions[name] = action or "raise"


def set_hook(name: str, fn: Callable[[], None] | None) -> None:
    if fn is None:
        _hooks.pop(name, None)
    else:
        _hooks[name] = fn


def clear() -> None:
    _actions.clear()
    _hooks.clear()


def hit(name: str) -> None:
    hook = _hooks.get(name)
    if hook is not None:
        hook()
    action = _actions.get(name)
    if action is None:
        return
    logger.warning("failpoint %s: %s", name, action)
    if action == "kill":
        for h in logging.getLogger().handlers:
            h.flush()
        os.kill(os.getpid(), signal.SIGKILL)
    if action.startswith("sleep:"):
        time.sleep(float(action.removeprefix("sleep:")))
        return
    if action.startswith("wait:"):
        path = Path(action.removeprefix("wait:"))
        while not path.exists():
            time.sleep(0.02)
        return
    raise FailpointError(name)
