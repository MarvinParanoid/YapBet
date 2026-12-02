"""Router: staff account operations (``staffSuspendUser``, ``staffReinstateUser``, ``staffGetUser``,
``staffListAuditEvents``). Owner: stream A (M1.5 integration contracts §2, §3).

Registered once in ``yapbet.api.routes.ROUTERS`` (M1.5 foundation); only stream A edits this module. Staff routes use
``api.auth.staff_reader`` / ``staff_writer`` (anyone else gets the byte-identical ``404``) and the staff step-up of
``api.auth.require_staff_step_up``.
"""

from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(prefix="/api/v1")
