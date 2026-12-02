"""Mapping of pydantic validation errors to ``VALIDATION_FAILED`` field errors (api.md §3.1 ``errors[]``)."""

from __future__ import annotations

from typing import Any

_FIELD_CODES = {
    "missing": "REQUIRED",
    "extra_forbidden": "UNKNOWN_FIELD",
    "string_too_short": "TOO_SHORT",
    "string_too_long": "TOO_LONG",
    "too_short": "TOO_SHORT",
    "too_long": "TOO_LONG",
    "greater_than": "OUT_OF_RANGE",
    "greater_than_equal": "OUT_OF_RANGE",
    "less_than": "OUT_OF_RANGE",
    "less_than_equal": "OUT_OF_RANGE",
    "literal_error": "NOT_ALLOWED",
    "enum": "NOT_ALLOWED",
}


def field_error(err: dict[str, Any]) -> dict[str, str]:
    loc = [str(part) for part in err.get("loc", ())]
    kind = str(err.get("type", ""))
    if loc and loc[0] == "body":
        rest = loc[1:] if kind != "json_invalid" else []
        pointer = "/" + "/".join(p.replace("~", "~0").replace("/", "~1") for p in rest) if rest else ""
    elif len(loc) >= 2 and loc[0] in {"query", "header", "path"}:
        pointer = f"#{loc[0]}/{loc[1]}"
    else:
        pointer = ""
    if kind in _FIELD_CODES:
        code = _FIELD_CODES[kind]
    elif kind.endswith("_type") or kind.endswith("_parsing") or kind == "model_attributes_type":
        code = "INVALID_TYPE"
    else:
        code = "INVALID_FORMAT"
    # The pydantic message names the rule, never the rejected value.
    return {"pointer": pointer, "code": code, "message": str(err.get("msg", ""))[:300]}
