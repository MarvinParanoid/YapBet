"""API routers, one module per area (M1.3 integration contracts §2.3; M1.5 integration contracts §2.3). ``create_app``
mounts every router listed in :data:`ROUTERS` in every environment (the test-only router is separate). Adding an area
is a change to this file by the foundation/integration owner; streams only edit their own router modules.

M1.5 owners: A — ``auth``, ``users``, ``staff_accounts``; B — ``communities``, ``staff_communities`` and
``listSignedHeads`` in ``verification``; C — ``wallet`` (module ``yap``), ``staff`` (staff wallet). ``markets``,
``challenges`` and the M1.3 operations of ``verification`` are frozen M1.3 code (stream F of M1.3).
"""

from __future__ import annotations

from fastapi import APIRouter

from yapbet.api.routes import (
    auth,
    challenges,
    communities,
    markets,
    staff,
    staff_accounts,
    staff_communities,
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
    ("markets", markets.router),  # F (M1.3; frozen in M1.5)
    ("challenges", challenges.router),  # F (M1.3; frozen in M1.5)
    ("verification", verification.router),  # F (M1.3) + B (listSignedHeads, M1.5)
    ("staff_accounts", staff_accounts.router),  # A (M1.5)
    ("staff_communities", staff_communities.router),  # B (M1.5)
)
