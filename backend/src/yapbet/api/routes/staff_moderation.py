"""Router: staffListReviewRequests, staffDecideReviewRequest (and listMyReviewRequests in ``markets``). Owner: **stream
A** of M1.6 (M1.6 integration contracts §2.3). Empty at the foundation (registered so the route-ownership test
covers it from the start).
"""

from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(prefix="/api/v1")
