"""Team by voice (B4b, design section 6.5): who, what, who speaks and who stays, read from one request.

"Bring the entire team" seats the thread's agreed team; "Talk to Market Scout with others present" gives Leo the floor
while the others stay seated. One agent named to add, drop or talk to stays with the rules that already take it.
Seating is free and immediate; starting work still needs the owner's yes.
"""

from __future__ import annotations

import re

_ALL = (
    r"(?:everyone|everybody|all\s+(?:of\s+)?(?:them|(?:the\s+)?(?:agents|members|advisors|advisers|team))|"
    r"(?:the\s+|my\s+|our\s+)?(?:entire|whole|full|complete)\s+(?:team|group|table|lot))"
)
_TAIL = (
    r"(?:\s+|,\s*|\b)(?:(?:back|in|into|to|at|on|around|here|there|the|this|our|table|room|meeting|boardroom|board|"
    r"discussion|join|us|me|please|now|together|again|too|as\s+well|for|with|seated|sitting|present)\b[\s,]*)*"
)
_ENTIRE = re.compile(
    r"^\W*(?:(?:ok(?:ay)?|so|and|now|yes|yeah|please|right|well|then|meera|advisor)[,\s]+)*"
    r"(?:(?:can|could|may|shall|will|would)\s+(?:we|i|you)\s+(?:please\s+)?|let'?s\s+|let\s+us\s+|i\s+(?:want|need|'d\s+like)"
    r"\s+(?:to\s+)?|i'?d\s+like\s+(?:to\s+)?|we\s+(?:want|need)\s+(?:to\s+)?|please\s+)?"
    r"(?:(?:bring|get|call|have|want|need|put|seat|invite|add|gather|assemble|see|include)\s+(?:in\s+|together\s+)?)?"
    rf"{_ALL}(?:{_TAIL})[\s.!?]*$",
    re.I,
)
# B4-fix2 F23, F19 (29 Dec): "I need to hear from the people", "I would like to hear from the team", "What does everyone
# think?": the whole team at the table, never People & Ops alone, never whoever has the floor
_EVERYBODY = (
    r"(?:everyone|everybody|(?:all\s+(?:of\s+)?)?(?:the|my|our|your)\s+(?:(?:whole|entire|full)\s+)?(?:people|team|others|"
    r"agents|advisors|advisers|experts|members|group)|all\s+of\s+(?:them|you)|each\s+(?:of\s+(?:them|you)|one))"
)
_HEAR_ALL = re.compile(
    r"^\W*(?:(?:ok(?:ay)?|so|and|now|yes|yeah|no|please|right|well|then|meera|advisor)[,\s]+)*"
    r"(?:(?:(?:can|could|may|shall)\s+(?:we|i)\s+|let'?s\s+|let\s+(?:me|us)\s+|i\s+(?:want|need|would\s+like)\s+to\s+|"
    r"i'?d\s+like\s+to\s+|we\s+(?:want|need)\s+to\s+)?(?:please\s+)?(?:hear\s+(?:back\s+)?(?:from|what)|listen\s+to|"
    rf"(?:talk|speak)\s+(?:to|with)|ask)\s+{_EVERYBODY}(?:\s+(?:think|thinks|say|says|found|has\s+to\s+say|have\s+to\s+say))?"
    rf"|what\s+(?:do|does|did|is|are|about)\s+{_EVERYBODY}\s*(?:think|say|find|found|saying|thinking)?"
    rf"|{_EVERYBODY},?\s+what\s+do\s+you\s+(?:all\s+)?(?:think|say))"
    r"(?:\s+(?:about|on|of)\s+(?:it|this|that))?(?:[,\s]+(?:too|first|now|please|as\s+well|again|here))*[\s.!?]*$",
    re.I,
)
_WITH_OTHERS = re.compile(
    r"[\s,]+(?:(?:and|but)\s+)?(?:with|while|whilst|in\s+front\s+of|keep(?:ing)?|let(?:ting)?|leave|as)\s+"
    r"(?:all\s+(?:of\s+)?)?(?:the\s+)?(?:others?|rest(?:\s+of\s+(?:the\s+team|them))?|everyone(?:\s+else)?|"
    r"everybody(?:\s+else)?|(?:whole\s+|entire\s+)?team|other\s+(?:agents|members|advisors))"
    r"(?:\s+(?:are|is|can|to|still|all|also|just|here|there|present|stay(?:s|ing)?|remain(?:s|ing)?|listen(?:s|ing)?|"
    r"in|the|room|around|at|table|seated|sitting|watch(?:es|ing)?|hear(?:ing)?|please|too|as\s+well))*[\s.!?]*$",
    re.I,
)


def entire_team(text: str) -> bool:
    """ "Bring the entire team", "I want the whole team in here", "Get everyone to the table"."""
    said = text.strip().replace("\u2019", "'")
    if not _ENTIRE.match(said):
        return False
    # "Everyone." or "The whole team" alone names no request
    return bool(re.search(r"\b(?:bring|get|call|have|want|need|put|seat|invite|add|gather|assemble|see|like|include)\b",
                          said, re.I))  # fmt: skip


def hear_everyone(text: str) -> bool:
    """F23: the owner wants to hear the whole team ("I need to hear from the people")."""
    return bool(_HEAR_ALL.match(text.strip().replace("\u2019", "'")))


def without_others(text: str) -> str:
    """ "Talk to Market Scout with others present" -> "Talk to Market Scout" (the same text when nothing says that the
    others stay)."""
    said = text.strip().replace("\u2019", "'")
    bare = _WITH_OTHERS.sub("", said).strip()
    return bare if bare and bare != said else text
