"""Router: ``getCapabilities`` (docs/spec/standalone-contract.md §6), public.

What this deployment offers: the mode, whether the currency is chain-backed and one boolean per feature that depends on
the mode. Clients branch on ``capabilities``, never on ``mode``. It never contains an issuance figure (those are staff
only, ``staffGetEconomy``). ``503`` until the deployment has a mode. Cacheable like the verification keys.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool
from starlette.responses import Response

from yapbet.api.common import reject_unknown_query
from yapbet.api.responses import envelope, format_time, json_response
from yapbet.db import deployment
from yapbet.db.errors import translate_db_errors
from yapbet.db.tx import transaction
from yapbet.platform.errors import ProblemError

router = APIRouter(prefix="/api/v1")


def capabilities_document(record: deployment.ModeRecord) -> dict[str, Any]:
    return {
        "mode": record.mode.value,
        "mode_since": format_time(record.created_at),
        "economy": {
            "id": str(record.economy_id),
            "backed": record.backed,
            "external_value": record.backed,
            "issuance_bounded": not record.backed,
            "currency": deployment.currency(record),
        },
        "capabilities": deployment.feature_flags(record),
        "verification": {"log_signing": True, "anchored": False},
    }


@router.get("/capabilities")
async def get_capabilities(request: Request) -> Response:
    """getCapabilities: public, ``Cache-Control: public, max-age=300``."""
    reject_unknown_query(request)

    def run() -> dict[str, Any]:
        with translate_db_errors(), transaction(request.app.state.pool, strict_lock_order=True) as tx:
            record = deployment.read(tx)
            if record is None:
                raise ProblemError(503, "SERVICE_UNAVAILABLE", "The deployment has no mode yet.")
            return envelope(capabilities_document(record), tx.now())

    body = await run_in_threadpool(run)
    return json_response(200, body, headers={"Cache-Control": "public, max-age=300"})
