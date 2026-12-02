"""Held review requests (SEC-MO6/MO7, D67): createMarket's 202 path (≤ 3 pending per member), staffListReviewRequests,
staffDecideReviewRequest (approval re-runs creation and never bypasses consent, closing-time or eligibility rules),
listMyReviewRequests, 72 h expiry; audit and MODERATION_ACTION per decision.

Stream A of M1.6 (M1.6 integration contracts §2.1). Empty at the foundation; the stream fills it.
"""

from __future__ import annotations
