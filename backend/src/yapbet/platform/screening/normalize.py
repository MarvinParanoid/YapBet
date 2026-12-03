"""Text normalisation and tokenisation for topic screening (SEC-MO1, D68). Pure functions.

The same normalisation is applied to the configured terms and to the screened text, so matching compares like with
like:

1. invisible characters removed (zero-width characters, soft hyphen, bidi controls, other format/control characters);
2. Unicode NFKC (compatibility forms: full-width letters, ligatures, superscripts);
3. **mixed-script homoglyph folding per token**: a token whose unambiguous letters are all Cyrillic gets its Latin
   look-alikes mapped to Cyrillic (``Увoлят`` with a Latin ``o``), and vice versa (``prеgnant`` with a
   Cyrillic ``е``); tokens that mix unambiguous letters of both scripts are left alone;
4. case folding, then removal of combining marks (``ё`` → ``е``, ``й`` → ``и``, ``é`` → ``e``).

Tokens are runs of letters and digits. Three token streams are produced, and a term matches if it matches any of
them: (A) words split at every punctuation mark; (B) words with internal punctuation removed (``p-r-e-g-n-a-n-t``,
``a.r.r.e.s.t``, ``кто-то`` → ``ктото``); (C) stream A with runs of three or more single letters joined
(``s u i c i d e``). Each token also carries alternatives: digits and symbols inside words read as letters
(``k1ll``, ``с3кс``), letters repeated three or more times collapsed (``уволяяят``) and, for all-Latin tokens, a
Russian transliteration (``umret`` → ``умрет``).
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

_INVISIBLE = frozenset("\u200b\u200c\u200d\u2060\ufeff\u00ad\u180e") | frozenset(
    chr(c) for c in [*range(0x202A, 0x202F), *range(0x2066, 0x206A)]
)

# From ``screening-2026.12-4`` (``fold_selectors`` in ``config.toml``): variation selectors and the combining grapheme
# joiner are removed from the internal screening representation (stored and displayed text is untouched), so that
# ``sui\ufe0fcide`` is one word. Earlier versions keep their recorded behaviour and do not use this set.
_SELECTORS = frozenset(chr(c) for c in [*range(0xFE00, 0xFE10), *range(0xE0100, 0xE01F0), 0x034F])

# look-alike letters (both cases) between Latin and Cyrillic
_LAT_TO_CYR = dict(
    zip(
        "AaBCcEeHKkMOoPpTXxYy",
        "АаВСсЕеНКкМОоРрТХхУу",
        strict=True,
    )
)
_CYR_TO_LAT = {v: k for k, v in _LAT_TO_CYR.items()}

_WORD = re.compile(r"[^\W_]+(?:[-.'’·*_/][^\W_]+)*")
_PART = re.compile(r"[^\W_]+")
_REPEAT = re.compile(r"(.)\1{2,}")

_LEET_LAT = {"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "8": "b", "@": "a", "$": "s"}
_LEET_CYR = {"0": "о", "1": "и", "3": "е", "4": "ч", "6": "б", "8": "в", "@": "а"}
_LEET_CYR_ALT = {"3": "з"}

_TRANSLIT = (
    ("shch", "щ"),
    ("sch", "щ"),
    ("zh", "ж"),
    ("kh", "х"),
    ("ch", "ч"),
    ("sh", "ш"),
    ("ts", "ц"),
    ("yu", "ю"),
    ("ya", "я"),
    ("yo", "е"),
    ("ye", "е"),
    ("a", "а"),
    ("b", "б"),
    ("v", "в"),
    ("w", "в"),
    ("g", "г"),
    ("d", "д"),
    ("e", "е"),
    ("z", "з"),
    ("i", "и"),
    ("j", "и"),
    ("y", "ы"),
    ("k", "к"),
    ("q", "к"),
    ("l", "л"),
    ("m", "м"),
    ("n", "н"),
    ("o", "о"),
    ("p", "п"),
    ("r", "р"),
    ("s", "с"),
    ("t", "т"),
    ("u", "у"),
    ("f", "ф"),
    ("h", "х"),
    ("c", "ц"),
    ("x", "кс"),
)


def _script(ch: str) -> str:
    if "a" <= ch.lower() <= "z":
        return "L"
    if "Ѐ" <= ch <= "ӿ":
        return "C"
    return ""


def fold_homoglyphs(token: str) -> str:
    """Map look-alike letters of the minority script to the token's majority script (see the module doc)."""
    cyr = sum(1 for ch in token if _script(ch) == "C" and ch not in _CYR_TO_LAT)
    lat = sum(1 for ch in token if _script(ch) == "L" and ch not in _LAT_TO_CYR)
    if cyr and not lat:
        return "".join(_LAT_TO_CYR.get(ch, ch) for ch in token)
    if lat and not cyr:
        return "".join(_CYR_TO_LAT.get(ch, ch) for ch in token)
    return token


def _strip_marks(text: str) -> str:
    return unicodedata.normalize(
        "NFC", "".join(ch for ch in unicodedata.normalize("NFD", text) if unicodedata.category(ch) != "Mn")
    )


def clean(text: str, *, fold_selectors: bool = False) -> str:
    """Steps 1–2: invisible and control characters removed (with ``fold_selectors``, also variation selectors and
    U+034F), NFKC."""
    kept = "".join(
        " " if unicodedata.category(ch) in ("Cc", "Zl", "Zp") else ch
        for ch in text
        if ch not in _INVISIBLE and unicodedata.category(ch) != "Cf" and not (fold_selectors and ch in _SELECTORS)
    )
    return unicodedata.normalize("NFKC", kept)


def norm_word(word: str) -> str:
    """Steps 3–4 for one word (no spaces): homoglyph folding, case folding, combining marks removed."""
    return _strip_marks(fold_homoglyphs(unicodedata.normalize("NFKC", word)).casefold())


def _deleet(token: str) -> list[str]:
    if not any(ch.isdigit() or ch in "@$" for ch in token) or not any(ch.isalpha() for ch in token):
        return []
    cyr = sum(1 for ch in token if _script(ch) == "C")
    lat = sum(1 for ch in token if _script(ch) == "L")
    table = _LEET_CYR if cyr > lat else _LEET_LAT
    out = ["".join(table.get(ch, ch) for ch in token)]
    if cyr > lat:
        out.append("".join({**_LEET_CYR, **_LEET_CYR_ALT}.get(ch, ch) for ch in token))
    if cyr <= lat and "1" in token:
        out.append("".join({**_LEET_LAT, "1": "l"}.get(ch, ch) for ch in token))
    return out


def translit(token: str) -> str | None:
    """A Russian reading of an all-Latin token (``None`` otherwise)."""
    if not token.isascii() or not token.isalpha():
        return None
    out, i = [], 0
    while i < len(token):
        for lat, cyr in _TRANSLIT:
            if token.startswith(lat, i):
                out.append(cyr)
                i += len(lat)
                break
        else:
            out.append(token[i])
            i += 1
    return "".join(out)


@dataclass(frozen=True, slots=True)
class Token:
    text: str  # the normalised token
    alternatives: frozenset[str]  # every reading, including ``text``
    translit: str | None  # the Russian reading of an all-Latin token (terms decide whether to use it)


def _token(word: str) -> Token:
    base = norm_word(word)
    alts = {base, *(norm_word(x) for x in _deleet(fold_homoglyphs(word)))}
    alts |= {_REPEAT.sub(r"\1", a) for a in list(alts)}
    return Token(base, frozenset(alts), translit(base))


def surface(text: str, *, fold_selectors: bool = False) -> list[str]:
    """The words of stream A as written (cleaned, not case-folded): ``surface(t)[i]`` is the source of
    ``streams(t)[0][i]`` (used to see whether a member's name is written with a capital letter)."""
    return [p for w in _WORD.findall(clean(text, fold_selectors=fold_selectors)) for p in _PART.findall(w)]


def streams(text: str, *, fold_selectors: bool = False) -> list[list[Token]]:
    """The three token streams (A, B, C) of the module doc for one cleaned text."""
    words = _WORD.findall(clean(text, fold_selectors=fold_selectors))
    a = [_token(p) for w in words for p in _PART.findall(w)]
    b = [_token("".join(_PART.findall(w))) for w in words]
    c: list[Token] = []
    run: list[Token] = []
    for t in [*a, None]:
        if t is not None and len(t.text) == 1 and t.text.isalpha():
            run.append(t)
            continue
        if len(run) >= 3:
            c.append(_token("".join(x.text for x in run)))
        else:
            c.extend(run)
        run = []
        if t is not None:
            c.append(t)
    return [a, b, c]
