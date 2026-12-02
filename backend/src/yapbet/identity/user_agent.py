"""The coarse device label of a session (SEC-SE3 ``user_agent_summary``: browser family + OS family only; M1.5 defect
D-4: the column was never set).

:func:`summarize` maps a ``User-Agent`` header to ``"<browser> on <os>"`` from fixed vocabularies — never the raw
header, no versions, no device model — so the stored value carries no more than the session list needs ("Firefox on
Linux"). Unknown parts become ``"Other browser"`` / ``"other OS"``; an absent or empty header gives ``None``.
"""

from __future__ import annotations

# Order matters: the first matching token wins (Edge and Opera also carry "Chrome", Chrome also carries "Safari").
_BROWSERS: tuple[tuple[str, str], ...] = (
    ("edg/", "Edge"),
    ("edge/", "Edge"),
    ("opr/", "Opera"),
    ("opera", "Opera"),
    ("yabrowser", "Yandex Browser"),
    ("samsungbrowser", "Samsung Internet"),
    ("firefox/", "Firefox"),
    ("fxios/", "Firefox"),
    ("crios/", "Chrome"),
    ("chromium/", "Chromium"),
    ("chrome/", "Chrome"),
    ("safari/", "Safari"),
    ("curl/", "curl"),
    ("python-httpx", "HTTP client"),
    ("testclient", "HTTP client"),
)
_SYSTEMS: tuple[tuple[str, str], ...] = (
    ("iphone", "iOS"),
    ("ipad", "iPadOS"),
    ("android", "Android"),
    ("cros", "ChromeOS"),
    ("windows", "Windows"),
    ("mac os x", "macOS"),
    ("macintosh", "macOS"),
    ("linux", "Linux"),
)


def summarize(user_agent: str | None) -> str | None:
    """``"<browser family> on <OS family>"`` for a ``User-Agent`` header, or ``None`` without one."""
    if not user_agent or not user_agent.strip():
        return None
    ua = user_agent[:512].lower()
    browser = next((name for token, name in _BROWSERS if token in ua), "Other browser")
    system = next((name for token, name in _SYSTEMS if token in ua), None)
    return browser if system is None else f"{browser} on {system}"
