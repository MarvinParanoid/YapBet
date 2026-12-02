"""API routers, one module per area (M1.3 integration contracts §2.3). ``create_app`` mounts every router listed in
:data:`ROUTERS` in every environment (the test-only router is separate). Adding an area is a change to this file by
the integration stream (G); E and F only edit their own router modules."""

from __future__ import annotations

from fastapi import APIRouter

from yapbet.api.routes import auth, challenges, communities, markets, staff, users, verification, yap

ROUTERS: tuple[tuple[str, APIRouter], ...] = (
    ("auth", auth.router),  # E
    ("users", users.router),  # E
    ("communities", communities.router),  # E
    ("wallet", yap.router),  # E (OpenAPI tag "wallet"; module named yap: no backend module is named wallet, D16)
    ("staff", staff.router),  # E
    ("markets", markets.router),  # F
    ("challenges", challenges.router),  # F
    ("verification", verification.router),  # F
)
