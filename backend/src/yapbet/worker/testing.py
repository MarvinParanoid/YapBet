"""Test-only job kinds (registered only with YAPBET_ENVIRONMENT=test)."""

from __future__ import annotations

from yapbet.db.tx import Tx
from yapbet.platform.idempotency import ANONYMOUS_PRINCIPAL
from yapbet.platform.jobs import Job, JobHandler
from yapbet.platform.testing import record_effect


def _effect(tx: Tx, job: Job) -> None:
    record_effect(tx, source=f"job:{job.id}", label=str(job.payload.get("label", "job")), principal=ANONYMOUS_PRINCIPAL)
    seconds = job.payload.get("sleep_seconds")
    if isinstance(seconds, str) and seconds:
        tx.execute("SELECT pg_sleep(%s::float8)", (seconds,))


def _fail(tx: Tx, job: Job) -> None:
    record_effect(tx, source=f"job:{job.id}", label="never-committed", principal=ANONYMOUS_PRINCIPAL)
    raise RuntimeError("test_fail always fails")


TEST_HANDLERS: dict[str, JobHandler] = {"test_effect": _effect, "test_fail": _fail}
