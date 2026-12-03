"""Prohibited-topic screening (SEC-MO1…MO5, D6, D68) — the M1.6 foundation of stream A's screening at creation.

Versioned configuration under ``data/<version>/`` (RU/EN term lists, context words, allow-list, personal-data
patterns), normalisation in :mod:`.normalize`, matching in :mod:`.engine`. Stream A calls :func:`screen` in
``createMarket``, clarifications and challenge creation and records :data:`CURRENT_VERSION` with the market or the
review request (``screening_version``, SEC-MO2); stream C calls it with ``Context.COMMENT`` for comments (SEC-MO4).
"""

from __future__ import annotations

from yapbet.platform.screening.engine import CURRENT_VERSION, Config, Context, Match, Outcome, Result, load, screen

__all__ = ["CURRENT_VERSION", "Config", "Context", "Match", "Outcome", "Result", "load", "screen"]
