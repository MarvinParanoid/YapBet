"""The client IP address behind the reverse proxy (M1.5 foundation; fixes the per-IP limit defect of the M1.5 gap
analysis A21/R1: behind Caddy ``request.client.host`` is always the proxy, so every per-IP limit collapsed into one
global key).

Rule (``YAPBET_TRUSTED_PROXIES``, ``yapbet.config``):

* no trusted proxy configured, or the TCP peer is not a trusted proxy → the peer address; forwarding headers are
  **ignored** (a client cannot choose its own rate-limit key by sending ``X-Forwarded-For``);
* the peer is a trusted proxy → walk ``X-Forwarded-For`` from the right (the entries the trusted proxies appended)
  and return the first hop that is not itself a trusted proxy. Entries left of it were written by the client and are
  never read. A malformed hop where the client address should be gives the nearest trusted proxy's address (fail
  closed to a shared key rather than to a client-chosen one).
* ``Forwarded`` (RFC 7239) is not honoured: the deployment's proxy (Caddy) writes ``X-Forwarded-For``; a client-sent
  ``Forwarded`` header therefore never changes the result.

The value is used only to derive keyed digests (``platform.limits.ip_digest``, SEC-RL4; ``ip_hash`` with the monthly
key, SEC-AL3); raw addresses are never stored or logged by the application.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Iterable, Sequence

from fastapi import Request

Network = ipaddress.IPv4Network | ipaddress.IPv6Network
Address = ipaddress.IPv4Address | ipaddress.IPv6Address


def _parse(text: str) -> Address | None:
    value = text.strip().strip('"')
    if value.startswith("["):  # "[2001:db8::1]:443"
        value = value[1 : value.find("]")] if "]" in value else ""
    elif value.count(":") == 1:  # "192.0.2.1:443"
        value = value.split(":", 1)[0]
    try:
        addr = ipaddress.ip_address(value)
    except ValueError:
        return None
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        return addr.ipv4_mapped
    return addr


def _trusted(addr: Address, proxies: Sequence[Network]) -> bool:
    return any(addr.version == net.version and addr in net for net in proxies)


def resolve(peer: str | None, forwarded_for: Iterable[str], proxies: Sequence[Network]) -> str | None:
    """The client address for a TCP ``peer`` and the ``X-Forwarded-For`` header values (in arrival order)."""
    peer_addr = _parse(peer) if peer else None
    if peer_addr is None:
        return peer
    if not proxies or not _trusted(peer_addr, proxies):
        return str(peer_addr)
    hops = [hop for value in forwarded_for for hop in value.split(",") if hop.strip()]
    nearest = peer_addr
    for hop in reversed(hops):
        addr = _parse(hop)
        if addr is None:
            return str(nearest)
        if not _trusted(addr, proxies):
            return str(addr)
        nearest = addr
    return str(nearest)


def client_ip(request: Request) -> str | None:
    """The resolved client address of ``request`` under the process settings."""
    proxies: Sequence[Network] = request.app.state.settings.trusted_proxies
    peer = request.client.host if request.client else None
    return resolve(peer, request.headers.getlist("x-forwarded-for"), proxies)
