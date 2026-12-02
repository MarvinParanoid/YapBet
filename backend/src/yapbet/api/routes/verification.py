"""Router: community log entries, signed heads, verification keys, receipts. Owner: stream F (M1.3 integration contracts
§2, §3).

Registered once in ``yapbet.api.routes.ROUTERS``; only stream F edits this module. Endpoints use the shared
dependencies of ``yapbet.api.auth`` and the helpers of ``yapbet.api.common``.
"""

from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(prefix="/api/v1")
