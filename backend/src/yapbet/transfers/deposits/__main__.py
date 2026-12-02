"""``python -m yapbet.transfers.deposits [--repeat N]``: run ``chain_ingest`` passes of stream C and print a JSON
report per pass.

Connects as the application role (``YAPBET_APP_DATABASE_URL`` + password file, like the API and the worker);
funding configuration from :mod:`yapbet.config` (``YAPBET_FUNDING_ADDRESSES`` and the ``YAPBET_*_FUNDING_MEMO``
variables). ``yapbet-worker`` runs the same pass every ``YAPBET_CHAIN_POLL_SECONDS``; this entry point is an operator
and test aid (one or more passes on demand).
"""

from __future__ import annotations

import argparse
import json
import sys

from yapbet.config import load_settings, require
from yapbet.db.pool import open_pool
from yapbet.transfers.deposits.attribution import FundingConfig
from yapbet.transfers.deposits.ingest import run_once


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m yapbet.transfers.deposits")
    parser.add_argument("--repeat", type=int, default=1)
    args = parser.parse_args(argv)
    settings = load_settings()
    require(settings, "app")
    assert settings.app_db is not None
    funding = FundingConfig.from_settings(settings)
    pool = open_pool(settings.app_db, max_size=2, statement_timeout="60s", wait=True)
    try:
        for _ in range(max(1, args.repeat)):
            report = run_once(pool, funding, strict_lock_order=not settings.is_production)
            print(json.dumps({"outcomes": report.outcomes, "returns_finalised": report.returns_finalised,
                              "cancellations_completed": report.cancellations_completed}), flush=True)  # fmt: skip
    finally:
        pool.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
