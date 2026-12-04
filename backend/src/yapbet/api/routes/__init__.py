"""API routers, one module per area (M1.3 integration contracts §2.3; M1.5 and M1.6 integration contracts §2.3).
``create_app`` mounts every router listed in :data:`ROUTERS` in every environment (the test-only router is separate).
Adding an area is a change to this file by the foundation/integration owner; streams only edit their own router modules.

M1.5 owners: A — ``auth``, ``users``, ``staff_accounts``; B — ``communities``, ``staff_communities`` and
``listSignedHeads`` in ``verification``; C — ``wallet`` (module ``yap``), ``staff`` (staff wallet).
M1.6 owners (the M1.3 market router split by the M1.6 foundation): A — ``markets`` (lifecycle), ``staff_moderation``;
B — ``predictions``, ``market_resolution`` and the receipt/proof reads in ``verification``; C — ``market_reads``,
``comments``, ``activity``.
M1.7 owners: A — ``challenges``, ``challenge_preferences``; B — ``challenge_exits`` and the settlement read; C —
``challenge_outcome``. The M1.3 operations of ``verification`` stay frozen M1.3 code. Shared
request helpers: ``item_common`` (frozen).
M1.8 owners: A — ``market_votes``, ``market_evidence``; B — ``challenge_decider`` (with arbiter refusal, D118),
``staff_removals`` and, in ``staff_communities``, ``staffCloseCommunity`` / ``getCommunityClosure`` (D117);
C — ``reports``,
``tasks``, ``notifications``, ``staff_reveal``. The deprecated ``claimDispute`` is not mounted.
"""

from __future__ import annotations

from fastapi import APIRouter

from yapbet.api.routes import (
    activity,
    auth,
    capabilities,
    boards,
    challenge_decider,
    challenge_exits,
    challenge_outcome,
    challenge_preferences,
    challenges,
    comments,
    communities,
    market_evidence,
    market_reads,
    market_resolution,
    market_votes,
    markets,
    notifications,
    predictions,
    reports,
    staff,
    staff_accounts,
    staff_communities,
    staff_moderation,
    staff_removals,
    staff_reveal,
    tasks,
    users,
    verification,
    yap,
)

ROUTERS: tuple[tuple[str, APIRouter], ...] = (
    ("auth", auth.router),  # A (M1.3: E)
    ("users", users.router),  # A (M1.3: E)
    ("communities", communities.router),  # B (M1.3: E)
    (
        "wallet",
        yap.router,
    ),  # C (M1.3: E; OpenAPI tag "wallet"; module named yap: no backend module is named wallet, D16)
    ("staff", staff.router),  # C (M1.3: E; staff wallet)
    ("markets", markets.router),  # M1.6 A (M1.3: F)
    ("challenges", challenges.router),  # M1.7 A (M1.3: F; creation, reads, acceptance) + B (settlement read)
    ("challenge_preferences", challenge_preferences.router),  # M1.7 A
    ("challenge_exits", challenge_exits.router),  # M1.7 B
    ("challenge_outcome", challenge_outcome.router),  # M1.7 C
    ("verification", verification.router),  # F (M1.3) + B (listSignedHeads, M1.5) + M1.6 B (receipts, proofs)
    ("staff_accounts", staff_accounts.router),  # A (M1.5)
    ("staff_communities", staff_communities.router),  # B (M1.5)
    ("predictions", predictions.router),  # M1.6 B (M1.3: F)
    ("market_resolution", market_resolution.router),  # M1.6 B (M1.3: F)
    ("market_reads", market_reads.router),  # M1.6 C (M1.3: F)
    ("comments", comments.router),  # M1.6 C
    ("activity", activity.router),  # M1.6 C
    ("staff_moderation", staff_moderation.router),  # M1.6 A
    # M1.8 (integration; the stream modules are edited only by their owners)
    ("market_votes", market_votes.router),  # M1.8 A (castVote)
    ("market_evidence", market_evidence.router),  # M1.8 A (getEvidence)
    ("reports", reports.router),  # M1.8 C (reportContent, staff report queue, comment/evidence removals)
    ("tasks", tasks.router),  # M1.8 C (listMyTasks)
    ("notifications", notifications.router),  # M1.8 C (inbox)
    ("staff_reveal", staff_reveal.router),  # M1.8 C (staffRevealIdentity)
    ("challenge_decider", challenge_decider.router),  # M1.8 B (nominateChallengeDecider, H13)
    ("staff_removals", staff_removals.router),  # M1.8 B (staffRemoveMarket, staffRemoveChallenge)
    ("capabilities", capabilities.router),  # Stream B (Standalone alpha): getCapabilities
    ("boards", boards.router),  # M1.9 A5 (listSeasons, getResultsBoard, getForecastingBoard)
)
