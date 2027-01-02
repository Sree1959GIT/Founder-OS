"""How sure she must be before she acts (B4b, design section 6.2).

A small model says "0.95" to everything, so its number is not used alone: it is lowered or raised by what code can
check: is the agent it chose named in the words, did the owner say a clear yes, do the words speak of closing at all.
Then by what the action costs: talk needs 0.50, a change of the meeting 0.75, and what costs time or is hard to undo
0.90 **and** a clear yes. Below that she names her best reading and asks once ("Do you want to speak to Leo?").

These are the design's starting values. `scripts/intent_eval.py` prints how many actions taken would be wrong with
them (goal: at most 2%), so that they can be fitted to the founder's model.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from app.conversation.agree import agrees
from app.conversation.classifier import plain
from app.conversation.narrow import CHANGES, COSTLY, HARMLESS, read

COSTLY_ACTIONS = frozenset({"agree_team", "close_meeting"})
CHANGING = frozenset({"talk_to", "change_team", "go_to_boardroom", "restart_meeting", "memo_or_keep_open"})

_WORDS = {
    "close_meeting": r"\b(?:clos\w*|end\w*|finish\w*|wrap\w*|done|stop|over|enough|that's (?:all|it)|leave|bye"
    r"|conclude\w*|adjourn\w*|call it)\b",
    "go_to_boardroom": r"\b(?:board\s?room|board|room|table|meeting|there|in)\b",
    "restart_meeting": r"\b(?:restart\w*|again|over|re-?run|redo|fresh|new|beginning|back|start)\b",
    "memo_or_keep_open": r"\b(?:memo|write|open|keep|park|later|pause|minutes|note)\b",
}
_ALL = re.compile(r"\b(?:every(?:one|body)|all|team|others|rest|them|him|her|you)\b", re.I)


def needed(action: str) -> float:
    return COSTLY if action in COSTLY_ACTIONS else CHANGES if action in CHANGING else HARMLESS


_YES = re.compile(
    r"\b(?:yes|yeah|yep|sure|okay|ok|go ahead|do it|let's|start|begin|bring (?:in|them)|happy|agree\w*)\b", re.I
)
_NOT_YET = re.compile(r"\b(?:no|not|don't|wait|later|but)\b", re.I)


def clear_yes(text: str) -> bool:
    said = plain(text)
    if agrees(text) or read("pick_thread", text).choice == "accept":
        return True
    return bool(_YES.search(said)) and not _NOT_YET.search(said)


def score(u: Any, text: str, find: Callable[[str], str | None]) -> float:
    """The model's own number, corrected by what can be checked in the words."""
    sure = float(u.confidence)
    if u.action in ("talk_to", "repeat", "change_team"):
        named = [a for a in (u.agent, *u.add, *u.remove, *u.keep_only) if a]
        if find(text) is not None or (u.action == "change_team" and _ALL.search(text)):
            return max(sure, 0.9) if named else sure
        return sure * 0.85  # an agent he did not name: only a sure model may choose one for him
    if u.action == "agree_team":
        return max(sure, 0.95) if clear_yes(text) else min(sure, 0.85)
    words = _WORDS.get(u.action)
    if words is not None:
        found = re.search(words, text.replace("\u2019", "'"), re.I)
        return max(sure, 0.95) if found and sure >= HARMLESS else min(sure, 0.7) if not found else sure
    return sure


def reading(u: Any, name: str) -> tuple[str, str]:
    """(her question naming the best reading, the plain words a yes stands for); ("", "") when there is none to name."""
    match u.action:
        case "talk_to" if name:
            return f"Do you want to speak to {name}?", f"I want to speak to {name}."
        case "agree_team":
            return "Shall I start the team on it?", "Yes."
        case "close_meeting":
            return "Do you want to close the meeting?", "Close the meeting."
        case "go_to_boardroom":
            return "Shall we go to the boardroom?", "Take me to the boardroom."
        case "restart_meeting":
            return "Do you want to run the meeting again?", "Can I restart the meeting?"
        case "memo_or_keep_open" if u.memo == "keep":
            return "Shall I keep the meeting open?", "Keep it open."
        case "memo_or_keep_open":
            return "Shall I write the memo?", "Write the memo."
    return "", ""
