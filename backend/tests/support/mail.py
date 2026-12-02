"""The development mail sink as tests read it (M1.3 contracts §6.2; stream E).

In-process tests read the committed ``outbox_message`` payload (the same row the worker hands to the sink); tests
that run the worker as a separate process (the G scenario) read ``<YAPBET_OUTBOX_SINK_DIR>/outbox.jsonl``, which the
``file`` sink appends to. The sink — and therefore this helper — exists only outside production.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

CODE_TEMPLATES = ("login_code", "signup_code", "step_up_code")


def messages(db: Any, *, to: str, template: str | None = None) -> list[dict[str, Any]]:
    """Outbox emails to ``to`` (newest last) from a connection or pool connection of any role that can read them."""
    rows = db.execute(
        """SELECT template, payload FROM yapbet.outbox_message
            WHERE channel = 'EMAIL' AND lower(payload ->> 'to') = lower(%s) AND (%s::text IS NULL OR template = %s)
            ORDER BY created_at, id""",
        (to, template, template),
    ).fetchall()
    return [{"template": r[0], **r[1]} for r in rows]


def latest_code(db: Any, *, to: str, template: str | None = None) -> str:
    """The code of the newest login, sign-up or step-up email to ``to``."""
    found = [m for m in messages(db, to=to, template=template) if m["template"] in CODE_TEMPLATES]
    if not found:
        raise AssertionError(f"no code email to {to}")
    return str(found[-1]["code"])


def file_messages(sink_dir: Path, *, to: str) -> list[dict[str, Any]]:
    """Deliveries recorded by the ``file`` sink (``outbox.jsonl``), oldest first; duplicates are possible
    (at-least-once delivery)."""
    path = sink_dir / "outbox.jsonl"
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        item = json.loads(line)
        if item.get("channel") == "EMAIL" and str(item["payload"].get("to", "")).lower() == to.lower():
            out.append({"template": item["template"], **item["payload"]})
    return out


def latest_file_code(sink_dir: Path, *, to: str) -> str:
    found = [m for m in file_messages(sink_dir, to=to) if m["template"] in CODE_TEMPLATES and "code" in m]
    if not found:
        raise AssertionError(f"no code email to {to} in {sink_dir}")
    return str(found[-1]["code"])
