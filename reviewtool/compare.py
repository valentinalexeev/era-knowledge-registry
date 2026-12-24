"""Find earlier skills with similar text, so that a rejected skill cannot return unnoticed after a small edit."""

from __future__ import annotations

import difflib
import re
import unicodedata

from .checks import strip_hidden

SIMILAR = 0.6
_GRAM = 5
_MAX_TOKENS = 6000


def _grams(text: str) -> set[str]:
    plain = " ".join(unicodedata.normalize("NFKC", strip_hidden(text)).casefold().split())
    return {plain[i:i + _GRAM] for i in range(max(1, len(plain) - _GRAM + 1))}


def similarity(a: str, b: str) -> float:
    """0 to 1. Also high when one text is contained in the other, so padding does not hide a copy."""
    x, y = _grams(a), _grams(b)
    shared, smaller = len(x & y), min(len(x), len(y))
    return shared / (smaller if smaller >= 40 else len(x | y))


def diff(old: str, new: str) -> list[dict] | None:
    """Word-level changes from old to new, or None if the texts are too long to compare here."""
    x, y = (re.findall(r"\s+|\w+|[^\w\s]", text) for text in (old, new))
    if len(x) + len(y) > _MAX_TOKENS:
        return None
    parts = []
    for op, a, b, c, d in difflib.SequenceMatcher(None, x, y, autojunk=False).get_opcodes():
        if op == "equal":
            parts.append({"op": "same", "text": "".join(x[a:b])})
            continue
        if a < b:
            parts.append({"op": "removed", "text": "".join(x[a:b])})
        if c < d:
            parts.append({"op": "added", "text": "".join(y[c:d])})
    return parts
