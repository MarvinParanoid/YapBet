"""Router: staff community operations (``staffRevokeInvitation``, ``staffRemoveMember``). Owner: stream B (M1.5
integration contracts §2, §3).

Registered once in ``yapbet.api.routes.ROUTERS`` (M1.5 foundation); only stream B edits this module. Staff routes use
``api.auth.staff_reader`` / ``staff_writer`` and ``api.auth.require_staff_step_up``.
"""

from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(prefix="/api/v1")
