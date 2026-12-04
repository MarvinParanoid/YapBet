"""``yapbet-worker``: background jobs, outbox dispatch, heartbeat and retention."""

from __future__ import annotations

import sys

from yapbet.cli.common import ConfigError, assert_deployment_mode, refuse, start
from yapbet.worker.main import run_worker


def main() -> int:
    try:
        settings = start("worker", "app", production_databases=("maintenance",), app_secrets=True)
        assert_deployment_mode(settings, databases=("app",))
    except ConfigError as exc:
        return refuse("worker", str(exc))
    run_worker(settings)
    return 0


if __name__ == "__main__":
    sys.exit(main())
