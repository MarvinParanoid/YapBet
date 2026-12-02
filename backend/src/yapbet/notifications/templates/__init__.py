"""RU/EN e-mail templates and their provider-independent plain-text renderer (SEC-L13, REQ-B6; M1.5 contracts §7.1).

Catalogue format (published for every stream):

* one file per template and locale: ``notifications/templates/<group>/<name>.<locale>.txt`` with ``<locale>`` in
  ``en``/``ru`` and ``<group>`` a directory per owner (``auth``, ``account`` — stream A; ``wallet`` — stream C);
  template names are unique across groups;
* the first line is ``Subject: <fixed subject>`` — **no placeholders in a subject** (so a code, token or address never
  reaches a lock-screen preview, SEC-L13); then one empty line; then the body;
* the body uses ``${name}`` placeholders (``string.Template``); ``$$`` is a literal dollar sign; every template exists
  in both locales with the same placeholder set (``tests/identity/test_a_templates.py`` checks parity);
* plain text only: no HTML, no tracking pixels, no third-party links, no community content.

:func:`render` returns ``(subject, body)`` for a template, a locale (``en`` fallback) and the outbox payload (string
values). Derived values: ``code_display`` (``1234 5678``) from an 8-digit ``code``; an empty ``until`` becomes the
locale's "until further notice". A missing placeholder raises :class:`TemplateError` (never a half-rendered mail).
"""

from __future__ import annotations

import string
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
LOCALES = ("en", "ru")
_UNTIL_OPEN = {"en": "further notice", "ru": "особого распоряжения"}


class TemplateError(LookupError):
    """Unknown template, malformed template file or a placeholder the payload does not provide."""


@dataclass(frozen=True, slots=True)
class Template:
    name: str
    group: str
    locale: str
    subject: str
    body: string.Template

    @property
    def placeholders(self) -> frozenset[str]:
        return frozenset(self.body.get_identifiers())


def _parse(path: Path) -> Template:
    name, locale = path.name.removesuffix(".txt").rsplit(".", 1)
    text = path.read_text(encoding="utf-8")
    head, sep, body = text.partition("\n\n")
    if not sep or not head.startswith("Subject: ") or "\n" in head:
        raise TemplateError(f"{path.name}: the first line is 'Subject: …' followed by an empty line")
    subject = head.removeprefix("Subject: ").strip()
    if not subject or "$" in subject:
        raise TemplateError(f"{path.name}: the subject is fixed text (no placeholders)")
    tpl = string.Template(body)
    if not tpl.is_valid():
        raise TemplateError(f"{path.name}: invalid placeholder syntax")
    return Template(name, path.parent.name, locale, subject, tpl)


@cache
def catalogue() -> dict[tuple[str, str], Template]:
    """Every template file under :data:`ROOT`, keyed by ``(name, locale)``."""
    out: dict[tuple[str, str], Template] = {}
    for path in sorted(ROOT.glob("*/*.txt")):
        tpl = _parse(path)
        if tpl.locale not in LOCALES:
            raise TemplateError(f"{path.name}: unknown locale {tpl.locale}")
        if (tpl.name, tpl.locale) in out:
            raise TemplateError(f"{tpl.name}.{tpl.locale}: defined twice")
        out[(tpl.name, tpl.locale)] = tpl
    return out


def names() -> frozenset[str]:
    return frozenset(name for name, _ in catalogue())


def render(template: str, locale: str | None, payload: dict[str, Any]) -> tuple[str, str]:
    """``(subject, body)`` of ``template`` in ``locale`` (``en`` when the locale is unknown) for ``payload``."""
    lang = locale if locale in LOCALES else "en"
    tpl = catalogue().get((template, lang))
    if tpl is None:
        raise TemplateError(f"unknown template {template!r}")
    values = {k: str(v) for k, v in payload.items() if v is not None}
    code = values.get("code", "")
    if len(code) == 8 and code.isdigit():
        values["code_display"] = f"{code[:4]} {code[4:]}"
    if "until" in tpl.placeholders and not values.get("until"):
        values["until"] = _UNTIL_OPEN[lang]
    try:
        body = tpl.body.substitute(values)
    except KeyError as exc:
        raise TemplateError(f"{template}.{lang}: the payload has no {exc.args[0]!r}") from None
    return tpl.subject, body
