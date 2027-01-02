"""Raw or error text inside the app's own notes (B4-fix2 F20).

29 Dec, a closing summary: "The team found that the 17th of December 2026 · Should we go ahead with sorry, I didn't
follow that." The Librarian had quoted an old bad entry of an agent's `found.md` as its finding, and the finding was
filed again under a clean question, where the clean-up (which read the question, or a finding that was nothing but an
echo) did not see it. One check for every place that files, reads or says a finding.
"""

from __future__ import annotations

import re

_NOT_FOLLOWED = re.compile(
    r"\b(?:sorry|pardon)\b[\s,.]*(?:but\s+)?i\s+(?:didn'?t|did\s+not|couldn'?t|could\s+not)\b|"
    r"\bi\s+(?:didn'?t|did\s+not)\s+(?:quite\s+)?(?:follow|catch|get)\s+(?:that|you)\b",
    re.I,
)
_ERROR = re.compile(
    r"\bTraceback \(most recent call|\b(?:HTTP|status)\s*(?:code\s*)?[45]\d\d\b|\b\w+(?:Error|Exception):\s|"
    r"\b(?:rate limit|tokens per minute)\b",
)
_AHEAD = re.compile(r"\bgo(?:ing)?\s+ahead\s+with\s+(?P<what>[^.?!\n]{1,120})", re.I)


def raw_inside(text: str) -> bool:
    """Does the text hold her "Sorry, I didn't follow that.", an error message, or a decision made of raw words
    ("go ahead with it's a local…")?"""
    from app.conversation.agree import apology, broken_decision

    said = (text or "").replace("\u2019", "'")
    if _NOT_FOLLOWED.search(said) or _ERROR.search(said):
        return True
    return any(broken_decision(f"go ahead with {m['what']}") or apology(m["what"]) for m in _AHEAD.finditer(said))


def without_raw(text: str) -> str:
    """The text without the sentences that hold raw or error text; the text as it was when none does."""
    if not raw_inside(text):
        return text
    lines = []
    for line in text.split("\n"):
        kept = [s for s in re.split(r"(?<=[.!?])\s+", line) if not raw_inside(s)]
        if kept or not line.strip():
            lines.append(" ".join(kept))
    return "\n".join(lines).strip()
