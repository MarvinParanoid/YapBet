"""``yapbet-api``: the HTTP API under uvicorn (binds YAPBET_API_HOST:YAPBET_API_PORT)."""

from __future__ import annotations

import logging
import signal
import sys

import uvicorn

from yapbet.api.app import create_app
from yapbet.cli.common import ConfigError, assert_deployment_mode, refuse, start
from yapbet.logging import log_event


def main() -> int:
    try:
        settings = start("api", "app", app_secrets=True)
        assert_deployment_mode(settings, databases=("app",))  # configuration asserts the stored mode, never selects it
        app = create_app(settings)  # M1.5: refuses unknown rate-limit overrides (ConfigError)
    except ConfigError as exc:
        return refuse("api", str(exc))
    log_event(
        logging.getLogger("yapbet.api"),
        logging.INFO,
        "api.starting",
        port=settings.api_port,
        environment=settings.environment.value,
    )
    config = uvicorn.Config(
        app,
        host=settings.api_host,
        port=settings.api_port,
        log_config=None,
        access_log=False,
        server_header=False,
        date_header=False,
        proxy_headers=False,
        lifespan="on",
        timeout_graceful_shutdown=10,
    )
    # uvicorn handles SIGTERM/SIGINT (graceful shutdown) and afterwards re-raises the signal with the handler that was
    # installed before it started; a no-op handler there lets the process exit 0 after a graceful shutdown.
    signal.signal(signal.SIGTERM, lambda *_: None)
    signal.signal(signal.SIGINT, lambda *_: None)
    uvicorn.Server(config).run()
    log_event(logging.getLogger("yapbet.api"), logging.INFO, "api.stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
