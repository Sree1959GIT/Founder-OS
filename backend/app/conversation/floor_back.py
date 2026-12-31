"""B4-fix4 F38 (31 Dec evening: George finished and nobody spoke until "Hello Meera"): nobody has the floor, so Meera
takes it back within about 2 s with one short line that hands it to the owner. A line of code's own, never a model's:
varied, never the same twice running, and always a question, so that the silence after it is his to think in.
"""

from __future__ import annotations

FLOOR_BACK_S = 1.8  # the quiet after an agent's last word before she takes the floor back
WAIT_MUSIC_S = 2.5  # the quiet in a wait (after the one holding line) before the piano plays

_AFTER_AGENT = (
    "Thanks, {who}. What would you like to look at next?",
    "Thank you, {who}. Would you like to hear from anyone else?",
    "Thanks, {who}. Where shall we go from here?",
)
_AFTER_HER = (
    "What would you like to look at next?",
    "Who would you like to hear from next?",
    "Where shall we go from here?",
)
_CONCUR = (
    "Thanks{who}. So, back to the findings: do you agree with them so far?",
    "Thank you{who}. Are you comfortable with the findings so far?",
)
_HELD = (
    "Thanks{who}. Shall we go on with the findings?",
    "Thank you{who}. Shall we carry on with the findings?",
)
_ENDS = tuple(line.rsplit(". ", 1)[-1].lower().rstrip("?") for line in (*_AFTER_AGENT, *_AFTER_HER, *_CONCUR, *_HELD))


def floor_line(at: int, who: str = "", waiting: str = "") -> str:
    """Her line: after the agent `who` ("": after a line of her own). `waiting`: "concur" (her question on the findings
    still stands), "held" (the findings round was paused for his question), or "". `at` turns the wording."""
    if waiting in ("concur", "held"):
        lines = _CONCUR if waiting == "concur" else _HELD
        return lines[at % len(lines)].format(who=f", {who}" if who else "")
    lines = _AFTER_AGENT if who else _AFTER_HER
    return lines[at % len(lines)].format(who=who)


def is_floor_line(text: str) -> bool:
    """One of these lines, as said (the replay and the checks: it is not an answer to him)."""
    said = text.strip().lower().rstrip("?")
    return len(said.split()) <= 16 and said.endswith(_ENDS)


def hands_over(text: str) -> bool:
    """The line ends by asking him something: the floor is his, and the quiet after it is his own time to think."""
    return "?" in text.strip()[-90:]
