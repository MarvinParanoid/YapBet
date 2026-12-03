"""Request helpers shared by the item routers (M1.6 integration contracts §2.3) — **frozen, owned by the
integrator**: ``markets`` (A), ``predictions`` and ``market_resolution`` (B), ``market_reads``, ``comments`` and
``activity`` (C), ``challenges`` and ``verification`` (frozen M1.3/M1.5 code). Moved unchanged out of the M1.3
``markets`` router.

Every item write follows the precedence of api.md §3.2: session and CSRF (dependency) → existence and membership (a
read, ``404`` byte-identical for hidden and unknown ids, before the body) → body validation (``400``) → the item's
due time transitions in their own transaction (``advance``; M1.3 contracts §8.1, so a transition the request
triggers commits even when the request is then refused) → the ``Idempotency-Key`` transaction (replay check, account
state, locks, ``advance``, role, state, amounts, effects, log, receipt). Request fields not implemented are refused
with ``400 VALIDATION_FAILED`` (``NOT_ALLOWED``), never ignored.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from datetime import datetime
from typing import Annotated, Any
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import Request
from pydantic import BaseModel, BeforeValidator, ConfigDict
from starlette.concurrency import run_in_threadpool
from starlette.responses import Response

from yapbet.api.auth import not_found, require_active_account
from yapbet.api.common import idempotent, log_signer, read_json, validate
from yapbet.db.errors import translate_db_errors
from yapbet.db.tx import Tx, transaction
from yapbet.errors import InternalError, SettlementFrozen
from yapbet.identity.sessions import Principal
from yapbet.markets import core, visibility
from yapbet.platform.errors import ProblemError, validation_failed
from yapbet.platform.idempotency import parse_key
from yapbet.resolution.common import Ctx
from yapbet.resolution.proposals import EvidenceIn

_TIMESTAMP = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,6})?Z$")
_AMOUNT = re.compile(r"^[1-9][0-9]{0,19}$")
U64_MAX = 2**64 - 1


# SEC-X4 (owner decision 4 of the M1.6 acceptance): item texts are normalised, never refused for these characters.
# Exact classes, in order (auth-and-security.md SEC-X4):
#  1. line breaks: CR LF, a lone CR, NEL (U+0085), LINE SEPARATOR (U+2028) and PARAGRAPH SEPARATOR (U+2029) → LF;
#  2. removed: control characters (Cc) except LF and TAB;
#  3. removed: the bidi embeddings and overrides U+202A–U+202E and the isolates U+2066–U+2069;
#  4. removed: invisible characters with no legitimate use in these fields — U+00AD SOFT HYPHEN, U+180E MONGOLIAN
#     VOWEL SEPARATOR, U+200B ZERO WIDTH SPACE, U+2060 WORD JOINER, U+2061–U+2064 invisible operators, U+206A–U+206F
#     deprecated format characters, U+FEFF ZERO WIDTH NO-BREAK SPACE (BOM), U+FFF9–U+FFFB interlinear annotation
#     controls, U+E0001 LANGUAGE TAG, and the blank fillers U+3164 HANGUL FILLER and U+FFA0 HALFWIDTH HANGUL FILLER;
#  5. removed: tag characters U+E0020–U+E007F outside an emoji tag sequence (U+1F3F4, 2–7 tag digits or lower-case
#     tag letters, U+E007F CANCEL TAG: the subdivision flags) — orphan tags can carry hidden text;
#  6. removed: a variation selector (U+FE00–U+FE0F, U+E0100–U+E01EF) that directly follows another one (a base
#     character takes at most one; longer runs can carry hidden data);
#  7. NFC.
# Kept (legitimate formatting, scripts and emoji): TAB and LF, U+200C ZWNJ and U+200D ZWJ (Persian, Indic scripts,
# emoji ZWJ sequences), U+200E LRM, U+200F RLM and U+061C ALM (marks in right-to-left text; they override nothing),
# a single variation selector (text/emoji presentation, ideographic variants), emoji modifiers U+1F3FB–U+1F3FF,
# valid emoji tag sequences, every other format character (Arabic number signs U+0600–U+0605, U+06DD, U+070F,
# U+0890–U+0891, U+08E2, Kaithi U+110BD/U+110CD, Egyptian hieroglyph, shorthand and musical format controls),
# combining marks and every space character (Zs).
# Display names and community texts keep the strict M1.5 rule (``auth.clean_text``: Cc or U+202A–U+202E, U+2066–U+2069
# → refused), unchanged.
_LINE_BREAKS = re.compile("\r\n|[\r\u0085\u2028\u2029]")
_BIDI = frozenset(chr(c) for c in (*range(0x202A, 0x202F), *range(0x2066, 0x206A)))
_INVISIBLE = frozenset(
    chr(c)
    for c in (0x00AD, 0x180E, 0x200B, *range(0x2060, 0x2065), *range(0x206A, 0x2070), 0xFEFF, 0xFFF9, 0xFFFA,
              0xFFFB, 0xE0001, 0x3164, 0xFFA0)
)  # fmt: skip
_KEPT_CONTROLS = frozenset("\n\t")  # line breaks and tabs are text layout in multi-line fields, not hidden controls
_EMOJI_TAG_SEQUENCE = re.compile("\U0001f3f4[\U000e0030-\U000e0039\U000e0061-\U000e007a]{2,7}\U000e007f")
_TAGS = re.compile("[\U000e0020-\U000e007f]")
_VS_RUN = re.compile("([\ufe00-\ufe0f\U000e0100-\U000e01ef])[\ufe00-\ufe0f\U000e0100-\U000e01ef]+")


def _strip_orphan_tags(text: str) -> str:
    out, at = [], 0
    for m in _EMOJI_TAG_SEQUENCE.finditer(text):
        out.append(_TAGS.sub("", text[at : m.start()]))
        out.append(m.group())
        at = m.end()
    out.append(_TAGS.sub("", text[at:]))
    return "".join(out)


def normalize_item_text(text: str) -> str:
    """SEC-X4 for item texts (the classes above). Idempotent; the result is what is screened, hashed into consent
    drafts and rules commitments, stored and returned."""
    text = _LINE_BREAKS.sub("\n", unicodedata.normalize("NFC", text))
    text = "".join(
        ch
        for ch in text
        if ch not in _BIDI and ch not in _INVISIBLE and (ch in _KEPT_CONTROLS or unicodedata.category(ch) != "Cc")
    )
    text = _VS_RUN.sub(r"\1", _strip_orphan_tags(text))
    return unicodedata.normalize("NFC", text)


def _nfc(value: Any) -> Any:
    """SEC-X4 for every member text of the item routes (market question, criteria and source, clarifications,
    comments, reasons, evidence notes, challenge texts): :func:`normalize_item_text` — before the length limits
    apply and before anything is screened, hashed (consent draft, rules commitment), stored or returned (M1.6
    integration CR-A8, owner decision 4; nothing is refused for these characters)."""
    if not isinstance(value, str):
        return value
    return normalize_item_text(value)


def _timestamp(value: Any) -> Any:
    if not isinstance(value, str) or not _TIMESTAMP.fullmatch(value):
        raise ValueError("an RFC 3339 UTC timestamp with Z")
    return datetime.fromisoformat(value)


def parse_amount(value: Any) -> int:
    if not isinstance(value, str) or not _AMOUNT.fullmatch(value) or int(value) > U64_MAX:
        raise ValueError("a positive yip amount as a decimal string")
    return int(value)


def _uuid(value: Any) -> Any:
    if isinstance(value, str):
        return UUID(value)
    if value is None:
        return None
    raise ValueError("a UUID")


Text = Annotated[str, BeforeValidator(_nfc)]
Timestamp = Annotated[datetime, BeforeValidator(_timestamp)]
Amount = Annotated[int, BeforeValidator(parse_amount)]
MemberId = Annotated[UUID | None, BeforeValidator(_uuid)]


def _required_uuid(value: Any) -> Any:
    if not isinstance(value, str):
        raise ValueError("a UUID")  # noqa: TRY004 - pydantic reports only ValueError as a field error
    return UUID(value)


RequiredMemberId = Annotated[UUID, BeforeValidator(_required_uuid)]


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


def ctx_of(request: Request) -> Ctx:
    key = request.app.state.settings.member_id_key
    if key is None:
        raise InternalError("k_member is not configured (YAPBET_MEMBER_ID_KEY_FILE)")
    return Ctx(log_signer(request), key)


def path_id(value: str) -> UUID:
    """A path id; a malformed one names nothing, so it is ``404`` like an unknown id (api.md §8.2)."""
    try:
        return UUID(value)
    except ValueError:
        raise not_found() from None


async def run_tx(request: Request, fn: Callable[[Tx], Any]) -> Any:
    """``fn`` in one committed transaction (existence checks, a request's own ``advance``)."""

    def run() -> Any:
        strict = not request.app.state.settings.is_production
        with translate_db_errors(), transaction(request.app.state.pool, strict_lock_order=strict) as tx:
            return fn(tx)

    return await run_in_threadpool(run)


async def has_live_record(request: Request, principal: Principal) -> bool:
    """Whether this request's ``Idempotency-Key`` already has a live idempotency record of the caller (never raises on a
    missing or malformed key: the caller's own error handling then applies unchanged)."""
    try:
        key = parse_key(request.headers.get("idempotency-key"))
    except ProblemError:
        return False
    return bool(
        await run_tx(
            request,
            lambda tx: tx.execute(
                "SELECT 1 FROM idempotency_record WHERE user_id = %s AND key = %s AND expires_at > yb_now()",
                (principal.user_id, key),
            ).fetchone(),
        )
    )


def not_allowed(pointer: str, message: str = "not available in this version") -> ProblemError:
    return validation_failed([{"pointer": pointer, "code": "NOT_ALLOWED", "message": message}])


def require_absent(raw: Any, *names: str) -> None:
    """Fields the schema allows but the slice does not implement: absent or ``null`` only."""
    if isinstance(raw, dict):
        for name in names:
            if raw.get(name) is not None:
                raise not_allowed(f"/{name}")


def _valid_url(url: str) -> bool:
    if len(url) > 2000 or not url.startswith(("http://", "https://")) or any(c.isspace() for c in url):
        return False
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return bool(parts.hostname) and parts.username is None and parts.password is None


def _evidence_item(item: Any, at: str) -> EvidenceIn | dict[str, str]:  # noqa: PLR0911 - one return per refusal
    kind = item.get("kind") if isinstance(item, dict) else None
    if not isinstance(item, dict) or kind not in ("LINK", "NOTE", "IMAGE"):
        return {"pointer": f"{at}/kind", "code": "INVALID_FORMAT", "message": "LINK or NOTE"}
    if kind == "IMAGE":
        return {"pointer": f"{at}/kind", "code": "NOT_ALLOWED", "message": "images are not available in this version"}
    if "label" in item:
        return {"pointer": f"{at}/label", "code": "NOT_ALLOWED", "message": "labels are not available in this version"}
    field = "url" if kind == "LINK" else "text"
    extra = sorted(set(item) - {"kind", field})
    value = item.get(field)
    if extra:
        return {"pointer": f"{at}/{extra[0]}", "code": "UNKNOWN_FIELD", "message": "unknown field"}
    if not isinstance(value, str):
        return {"pointer": f"{at}/{field}", "code": "REQUIRED", "message": f"{field} is required"}
    if kind == "LINK":
        if not _valid_url(value):
            return {"pointer": f"{at}/url", "code": "INVALID_FORMAT", "message": "an http(s) URL without credentials"}
        return EvidenceIn("LINK", value)
    text = _nfc(value)
    if not 1 <= len(text) <= 2000:
        return {"pointer": f"{at}/text", "code": "TOO_LONG" if text else "TOO_SHORT", "message": "1–2000 characters"}
    return EvidenceIn("NOTE", text)


def parse_evidence(items: list[Any], pointer: str = "/evidence") -> list[EvidenceIn]:
    """``EvidenceInput`` items of kind ``LINK`` (http/https URL, no credentials) or ``NOTE`` (1–2000 code points);
    ``IMAGE`` and labels are not available in the slice (contracts §3.2)."""
    parsed = [_evidence_item(item, f"{pointer}/{i}") for i, item in enumerate(items)]
    errors = [p for p in parsed if isinstance(p, dict)]
    if errors:
        raise validation_failed(errors[:50])
    return [p for p in parsed if isinstance(p, EvidenceIn)]


def list_limit(request: Request) -> int:
    """PG-1: ``limit`` 1–100 (default 25); any ``cursor`` is invalid (only the first page exists in the slice)."""
    if "cursor" in request.query_params:
        raise ProblemError(400, "INVALID_CURSOR", "The cursor is not valid.")
    raw = request.query_params.get("limit")
    if raw is None:
        return 25
    if not raw.isdigit() or not 1 <= int(raw) <= 100:
        raise validation_failed([{"pointer": "#query/limit", "code": "OUT_OF_RANGE", "message": "1–100"}])
    return int(raw)


Prepare = Callable[[Any, Any], Any]
Run = Callable[[Tx, Ctx, UUID, Any, Any], tuple[int, Any]]


async def item_write(
    request: Request,
    principal: Principal,
    item_id: str,
    *,
    visible: Callable[[Tx, UUID, UUID], Any],
    advance: Callable[[Tx, Ctx, UUID], Any],
    body_model: type[Body] | None,
    run: Run,
    absent: tuple[str, ...] = (),
    prepare: Prepare | None = None,
) -> Response:
    """The write flow of the module docstring for an existing market or challenge."""
    iid = path_id(item_id)
    ctx = ctx_of(request)
    await run_tx(request, lambda tx: visible(tx, iid, principal.user_id))
    raw = await read_json(request) if body_model is not None else None
    body = validate(body_model, raw) if body_model is not None else None
    require_absent(raw, *absent)
    extra = prepare(body, raw) if prepare is not None else None
    try:
        await run_tx(request, lambda tx: advance(tx, ctx, iid))
    except SettlementFrozen:
        # A frozen settling step that is due refuses a new request (nothing committed). A *retry of a request that was
        # accepted* (same Idempotency-Key, record still live) is answered from its record instead of with a 503: the
        # request did commit (its own effects may be what made the step due) and a replay changes nothing.
        if not await has_live_record(request, principal):
            raise

    def handler(tx: Tx) -> tuple[int, Any]:
        require_active_account(principal)
        return run(tx, ctx, iid, body, extra)

    return await idempotent(request, principal, handler, body=raw)


# --- market helpers (every market router) ----------------------------------------------------------------------------


def market_visible(tx: Tx, mid: UUID, user: UUID) -> Any:
    """The read guard of every market operation (``markets.visibility.member_access``)."""
    return visibility.member_access(tx, mid, user)


def market_advance(frozen: core.Frozen) -> Callable[[Tx, Ctx, UUID], Any]:
    """A request's own ``advance`` in its own transaction (``core.advance_by_id``)."""
    return lambda tx, ctx, mid: core.advance_by_id(tx, ctx, mid, frozen=frozen)
