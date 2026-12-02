"""Failpoints for crash-recovery tests (test-strategy.md §3.9).

Failpoints are compiled into every build but are active only when the process runs with
``YAPBET_ENVIRONMENT=test`` and ``YAPBET_FAILPOINTS`` names them (the configuration refuses failpoints in any other
environment). Syntax: ``name=action[,name=action…]`` with action ``kill`` (SIGKILL the own process, the closest
thing to a power cut), ``raise`` (raise ``FailpointError``) or ``sleep:<seconds>``.
"""

from __future__ import annotations

import logging
import os
import signal
import time

from yapbet.logging import log_event

logger = logging.getLogger(__name__)

_active: dict[str, str] = {}


class FailpointError(RuntimeError):
    """Raised by a failpoint with action ``raise``."""


def configure(spec: str, *, enabled: bool) -> None:
    _active.clear()
    if not enabled or not spec:
        return
    for item in spec.split(","):
        name, _, action = item.strip().partition("=")
        if name:
            _active[name] = action or "raise"


def hit(name: str) -> None:
    action = _active.get(name)
    if action is None:
        return
    log_event(logger, logging.WARNING, "failpoint.hit", failpoint=name)
    if action == "kill":
        for handler in logging.getLogger().handlers:
            handler.flush()
        os.kill(os.getpid(), signal.SIGKILL)
    if action.startswith("sleep:"):
        time.sleep(float(action.removeprefix("sleep:")))
        return
    raise FailpointError(name)
