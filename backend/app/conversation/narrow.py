"""The narrow read of a pending question (B4b, design sections 6.1 and 6.2).

Every question here declares its possible answers. "Shall we pick it up?" has *accept, decline, a new subject*; "Shall
we start there?" has *accept, decline*. The owner's words are read against that list only: a line is an answer when
every word of it belongs to one ("Yeah, let's move ahead": all words of an accept), so "let's start with the market"
is never taken for a plain yes. No pattern per phrase, and no model. A line that fits no answer reads as "" and she
asks which of the two it is (`manager.unclear_turn`).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.conversation.classifier import plain

# How sure an action must be before it is taken (6.2): talking is harmless; the floor, seats, topic or thread changes
# the meeting; starting the team, recording a decision, closing or dropping is costly and also needs a clear yes.
HARMLESS, CHANGES, COSTLY = 0.50, 0.75, 0.90


@dataclass(frozen=True)
class Reading:
    choice: str = ""  # accept | decline | new | "" (not an answer)
    confidence: float = 0.0


_YES = {
    "yes", "yeah", "yep", "yup", "sure", "ok", "okay", "right", "alright", "absolutely", "definitely",
    "certainly", "fine", "good", "great", "perfect", "exactly", "correct", "indeed", "course"
}  # fmt: skip
_NO = {
    "no", "nope", "nah", "not", "never", "don't", "leave", "skip", "drop", "later"
}  # fmt: skip
# words that carry no answer of their own
_SOFT = {
    "let's", "lets", "let", "us", "we", "we'll", "i", "i'd", "i'll", "you", "can", "could", "should", "would",
    "shall", "like", "love", "want", "to", "please", "then", "so", "and", "well", "now", "just", "it", "that",
    "that's", "this", "the", "a", "an", "one", "with", "from", "of", "on", "at", "in", "into", "for", "up",
    "back", "again", "thanks", "thank", "is", "me", "do"
}  # fmt: skip
_GO = {
    "go", "going", "move", "moving", "carry", "proceed", "continue", "resume", "pick", "start", "begin",
    "get", "do", "dive", "jump", "take"
}  # fmt: skip
_GO_WITH = {
    "pick_thread": set(
        [
            "ahead",
            "forward",
            "along",
            "working",
            "keep",
            "discussion",
            "thread",
            "meeting",
            "topic",
            "where",
            "left",
            "off",
            "were",
        ]
    ),
    "open_item": set(["there", "first", "over", "ahead", "keep", "place", "point", "item", "those", "them"]),
}
_ELSE = {
    "else", "elsewhere", "somewhere", "something", "different", "other", "another", "new"
}  # fmt: skip
_DECLINE_MORE = {
    "thanks", "day", "today", "tomorrow", "moment", "being", "time", "need", "closed", "open", "be", "it's",
    "rather"
}  # fmt: skip
KINDS = frozenset(_GO_WITH)


def read(kind: str, text: str, topic: str = "") -> Reading:
    """Which declared answer to the question `kind` these words are. `topic`: the thread's title or the item asked
    about ("Dubai office"), whose words may be part of the answer."""
    from app.conversation.agree import agrees
    from app.conversation.decision_text import clean
    from app.conversation.topic import is_decision_question

    if kind not in KINDS:
        return Reading()
    said = text.strip().replace("\u2019", "'")
    words = re.findall(r"[a-z][a-z']*", plain(said).replace("\u2019", "'"))
    if not words:
        return Reading()
    own = kind == "pick_thread" and is_decision_question(said) and bool(clean(said))
    if own and not re.match(r"(?i)\W*let'?s\b", said):
        return Reading("new", 1.0)  # a decision of its own: a new subject
    if said.endswith("?") and len(words) > 1:
        return Reading()
    about = set(re.findall(r"[a-z][a-z']*", topic.lower()))
    have = set(words)
    if have & _ELSE and have <= _SOFT | _YES | _NO | _GO | _ELSE | {"discuss", "talk", "about", "look"}:
        return Reading("new" if kind == "pick_thread" else "decline", 0.9)
    if have & _NO and have <= _SOFT | _NO | _GO | _DECLINE_MORE | about:
        return Reading("decline", 1.0 if words[0] in ("no", "nope", "nah", "not") else 0.8)
    if have & _NO:
        return Reading()
    more = _GO_WITH[kind]
    if "over" in have and "there" not in have:
        return Reading()  # "Let's start over": begin again, or pick it up? Not a guess
    if have & (_YES | _GO) and have <= _SOFT | _YES | _GO | more | about:
        if have <= {"do", "you", "i", "we", "it", "that"} | _SOFT:
            return Reading()
        return Reading("accept", 1.0 if have & _YES else 0.85)
    if agrees(said):
        return Reading("accept", 1.0)
    return Reading("new", 1.0) if own else Reading()
