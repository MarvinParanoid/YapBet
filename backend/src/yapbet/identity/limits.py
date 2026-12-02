"""Compatibility re-export (M1.5 foundation): the rate-limit primitive moved to :mod:`yapbet.platform.limits` so that
identity, communities and transfers share it. New code imports ``yapbet.platform.limits`` directly."""

from __future__ import annotations

from yapbet.platform.limits import DAY, HOUR, Limit, RateLimited, add, consume, exceeded, ip_digest

__all__ = ["DAY", "HOUR", "Limit", "RateLimited", "add", "consume", "exceeded", "ip_digest"]
