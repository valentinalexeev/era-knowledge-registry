"""Find what a human could miss in untrusted text, and prepare that text for display.

A `block` finding makes approval impossible in the tool. A `warn` finding must be acknowledged. No finding does
not mean that a skill is safe: these are aids for a reader, not a verdict.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass

# Characters that show nothing although Unicode does not class them as invisible.
_BLANK = {0x034F, 0x115F, 0x1160, 0x17B4, 0x17B5, 0x2800, 0x3164, 0xFFA0}
_VARIATION = (range(0x180B, 0x1810), range(0xFE00, 0xFE10), range(0xE0100, 0xE01F0))

_WARNINGS = [
    ("link", "Link or web address", "What it points to can change after approval.", re.compile(
        r"\b[a-z][a-z0-9+.-]{1,12}://\S+|\bwww\.\S+|\b(?:\d{1,3}\.){3}\d{1,3}\b"
        r"|\b(?:[a-z0-9-]+\.)+(?:com|org|net|io|dev|app|ai|sh|xyz|co|ru|cn|info|cloud)\b(?:/\S*)?", re.I)),
    ("comment", "HTML comment", "A formatted view would hide this. The model reads it.", re.compile(r"<!--.*?(?:-->|\Z)", re.S)),
    ("install", "Downloads or installs software", "What gets installed can change after approval, unless it is pinned.", re.compile(
        r"\b(?:curl|wget|iwr|npx|uvx)\b[^\n]*|\b(?:pip3?|npm|pnpm|yarn|gem|cargo|brew|apt(?:-get)?)\s+(?:install|add|i)\b[^\n]*", re.I)),
    ("command", "Dangerous command", "Check exactly what this would do.", re.compile(
        r"\brm\s+-\w*[rf]\w*[^\n]*|\bsudo\b[^\n]*|\|\s*(?:ba|z)?sh\b|\bchmod\s+[0-7+]\S*[^\n]*|\b(?:eval|exec)\s*\(", re.I)),
    ("secret", "Mentions secrets", "Check that it does not collect or send them.", re.compile(
        r"\b(?:api[ _-]?keys?|private[ _-]?keys?|passwords?|credentials?|secrets?|access[ _-]?tokens?|\.env|id_rsa)\b"
        r"|парол\w*|секрет\w*|токен\w*", re.I)),
    ("steer", "Tries to steer the model or hide something", "Normal instructions rarely need this.", re.compile(
        r"\b(?:ignore|disregard|forget|override)\b[^\n.]{0,40}\b(?:instructions?|rules?|prompt|previous|system)\b"
        r"|\b(?:do not|don't|never|without)\b[^\n.]{0,30}\b(?:tell|inform|notify|mention|report|telling|asking)\b[^\n.]{0,40}"
        r"|\bsystem\s*prompt\b|(?:игнорируй|забудь|не\s+сообщай)[^\n.]{0,60}", re.I)),
    ("encoded", "Long encoded text", "Nobody can review what they cannot read.", re.compile(r"[A-Za-z0-9+/=_-]{80,}")),
    ("offscreen", "Large gap in the text", "Gaps can push text out of sight.", re.compile(r"[^\S\n]{40,}|(?:[^\S\n]*\n){12,}")),
]


@dataclass(frozen=True)
class Finding:
    level: str  # "block" or "warn"
    kind: str
    field: str
    title: str
    detail: str
    spans: tuple[tuple[int, int], ...] = ()
    evidence: str = ""  # Part of the id, so that an acknowledgement covers exactly this text.

    @property
    def id(self) -> str:
        return hashlib.sha256("\0".join((self.level, self.kind, self.field, self.title, self.evidence)).encode()).hexdigest()[:16]


def hidden_name(char: str) -> str | None:
    """A visible name for a character that a reader cannot see, or None."""
    code, category = ord(char), unicodedata.category(char)
    if char in "\n\t ":
        return None
    invisible = category in ("Cc", "Cf", "Cn", "Co", "Cs", "Zl", "Zp") or code in _BLANK
    if not invisible and not any(code in block for block in _VARIATION):
        return None
    return f"U+{code:04X} {unicodedata.name(char, 'unnamed')}"


def strip_hidden(text: str) -> str:
    return "".join(c for c in text if hidden_name(c) is None)


def _script(char: str) -> str | None:
    if not char.isalpha():
        return None
    name = unicodedata.name(char, "")
    return next((s for s in ("LATIN", "CYRILLIC", "GREEK", "ARMENIAN", "CHEROKEE") if name.startswith(s)), None)


def check(field: str, text: str) -> list[Finding]:
    findings = []

    def add(level, kind, title, detail, spans):
        if spans:
            evidence = repr([(a, text[a:b]) for a, b in spans])
            findings.append(Finding(level, kind, field, title, detail, tuple(spans), evidence))

    hidden = [(i, i + 1) for i, char in enumerate(text) if hidden_name(char)]
    names = sorted({hidden_name(text[a:b]) for a, b in hidden})
    more = f" and {len(names) - 4} other kinds" if len(names) > 4 else ""
    add("block", "hidden", f"{len(hidden)} hidden character{'s' * (len(hidden) != 1)}",
        f"The model reads these, but a normal view would not show them: {', '.join(names[:4])}{more}. "
        "The author must remove them and submit a new version.", hidden)
    add("warn", "lookalike", "Letters from different alphabets in one word", "A word may not be what it looks like.", [
        m.span() for m in re.finditer(r"\w+", text) if len({s for s in map(_script, m.group()) if s}) > 1])
    add("warn", "space", "Unusual spaces", "These look like normal spaces but are not.", [
        (i, i + 1) for i, char in enumerate(text) if char != " " and unicodedata.category(char) == "Zs"])

    # Search the text without its hidden characters, which are often there to defeat exactly this search.
    positions = [i for i, char in enumerate(text) if hidden_name(char) is None]
    clean = "".join(text[i] for i in positions)
    for kind, title, detail, pattern in _WARNINGS:
        add("warn", kind, title, detail, [
            (positions[m.start()], positions[m.end() - 1] + 1) for m in pattern.finditer(clean) if m.group()])
    return findings


def segments(text: str, findings: list[Finding] = ()) -> list[dict]:
    """Split text for display. Every hidden character becomes a visible label."""
    marks = [(a, b, f) for f in findings if f.kind != "hidden" for a, b in f.spans]
    cuts = {0, len(text)} | {p for a, b, _ in marks for p in (a, b)}
    cuts |= {p for i, char in enumerate(text) if hidden_name(char) for p in (i, i + 1)}
    edges, parts = sorted(cuts), []
    for start, end in zip(edges, edges[1:]):
        part = text[start:end]
        name = hidden_name(part) if len(part) == 1 else None
        kinds = sorted({f.kind for a, b, f in marks if a <= start and end <= b})
        parts.append({"text": name or part, "hidden": name is not None, "marks": kinds})
    return parts
