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
    "pick_thread": {"ahead", "forward", "along", "working", "keep", "discussion", "thread", "meeting", "topic",
                    "where", "left", "off", "were"},
    "open_item": {"there", "first", "over", "ahead", "keep", "place", "point", "item", "those", "them"},
}  # fmt: skip
_ELSE = {
    "else", "elsewhere", "somewhere", "something", "different", "other", "another", "new"
}  # fmt: skip
_DECLINE_MORE = {
    "thanks", "day", "today", "tomorrow", "moment", "being", "time", "need", "closed", "open", "be", "it's",
    "rather"
}  # fmt: skip
KINDS = frozenset(_GO_WITH)
# B4-fix3 F18: in an open meeting only words that say plainly "this is another subject"
NEW_SUBJECT = re.compile(
    r"\b(?:came|come|comes|coming|popped|sprang|crossed|got)\s+(?:up\s+)?(?:(?:to|in|into|on)\s+)?(?:my\s+)?mind\b|"
    r"\bon\s+my\s+mind\s+(?:just\s+)?now\b|\b(?:just\s+)?occurred\s+to\s+me\b|\bjust\s+thought\s+of\b|"
    r"\b(?:this|that|it)(?:'s|\s+is)\s+(?:something\s+|a\s+)?(?:completely\s+|totally\s+|brand\s+)?(?:new|different|separate)"
    r"(?:\s+(?:topic|idea|question|discussion|subject|matter|thing|one))?\s*[.!]*$",
    re.I,
)
# B4-fix4 F18 (founder rule, 31 Dec evening): these words are always another subject, wherever he is and whatever she
# has asked: never read by the model. The rest of the line may carry no subject of its own ("I have a new idea for the
# pop-up" is about the pop-up).
_FIXED_NEW = re.compile(
    r"\bnew\s+idea\b|\bsomething\s+(?:completely\s+|totally\s+)?(?:else|different|new)\b|"
    r"\b(?:different|another|separate|new)\s+(?:question|topic|subject|matter|discussion)\b|\bjust\s+thought\s+of\b",
    re.I,
)
_AROUND_NEW = {
    "have", "had", "got", "is", "was", "it's", "there's", "here's", "there", "here", "i've", "i'm", "but", "actually",
    "which", "my", "mind", "came", "come", "just", "thought", "think", "ask", "asking", "discuss", "talk", "about",
    "no", "yes", "yeah", "hey", "okay", "sorry", "wait", "meera", "advisor", "now", "though", "completely", "totally",
    "quite", "really", "different", "new", "idea", "question", "topic", "today", "all", "entirely", "bring", "raise",
    "are", "these", "those", "not", "same", "meeting", "separate", "subject", "matter", "of", "suddenly", "by", "way"
}  # fmt: skip
TAKE_UP = re.compile(r"^\W*(?:(?:yes|yeah|ok|okay|sure|so|please)[,\s]+)*(?:let's\s+|we\s+can\s+|you\s+can\s+)?"
                     r"(?:take|pick)\s+(?:that|this|it)(?:\s+one)?\s+(?:back\s+)?up(?:\s+(?:now|then|please|first))?\W*$",
                     re.I)  # fmt: skip

# B4-fix2 F18: "pick up <the thread>, or is this new?" is asked in two places (Home's offer, and his new question on a
# topic kept open). Both answers are read here, the same way: what he says about picking up, and about newness.
_NEW = re.compile(
    r"\b(?:something|someone|anything)\s+(?:\w+\s+)?(?:new|else|different)\b|\b(?:brand\s+)?new\s+(?:direction|idea|topic|"
    r"question|one|discussion|thing|thread|decision|subject|matter|meeting|conversation)\b|"
    r"\b(?:this|that|it|it's|this's|that's)\s+(?:is\s+)?(?:\w+\s+)?(?:new|different|separate|unrelated)\b|"
    r"\b(?:came|come|comes|coming|popped|sprang|crossed)\s+(?:up\s+)?(?:(?:to|in|into|on)\s+)?(?:my\s+)?mind\b|"
    r"\b(?:just\s+)?occurred\s+to\s+me\b|\bjust\s+thought\s+of\b|\b(?:another|different|separate|other)\s+(?:topic|idea|"
    r"question|discussion|thing|thread|decision|subject|matter|direction)\b|\bstart\s+(?:a\s+)?(?:new|fresh)\b",
    re.I,
)
_NOT_NEW = re.compile(r"\b(?:not|nothing|isn't|no)\s+(?:\w+\s+){0,2}(?:new|different|separate)\b", re.I)
_PICK = re.compile(
    r"\bpick(?:ed|ing)?\b|\bback[\s-]?up\b|\btake\s+(?:up\b|(?:\w+\s+){1,3}?(?:back\s+)?up\b)|\b(?:continue|resume|reopen)\b|\b(?:carry|go)\s+on\s+with\b|\bcarry\s+on\b|"
    r"\b(?:go|get)\s+back\s+to\b|\bback\s+(?:up|to\s+(?:it|that))\b|\b(?:that|this|same|old|existing|earlier|previous|"
    r"first)\s+(?:one|thread|discussion|topic|thing)\b",
    re.I,
)
_NOT_PICK = re.compile(
    r"\b(?:don't|do\s+not|not|never|didn't|won't|no\s+need\s+to)\b(?:\s+\w+){0,3}?\s+(?:pick|continue|resume|reopen|carry|"
    r"go|get|that|this|the)\w*\b",
    re.I,
)
_ORDINALS = ("first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth", "ninth")
_CARDINALS = ("one", "two", "three", "four", "five", "six", "seven", "eight", "nine")
_COUNT = {word: n for words in (_CARDINALS, _ORDINALS) for n, word in enumerate(words, start=1)}
_NUMBERED = re.compile(r"\((\d+)\)\s*$")


def new_subject(text: str) -> bool:
    """F18: a line that only says "this is another subject" ("This is something which came up to my mind now", "It's a
    new idea", "That's something else", "I have a different question"). A question of its own is not such a line."""
    said = " ".join(text.strip().replace("\u2019", "'").split())
    if said.endswith("?") or len(said.split()) > 14 or _NOT_NEW.search(said):
        return False
    if NEW_SUBJECT.search(said):
        return True
    found = _FIXED_NEW.search(said)
    if found is None:
        return False
    rest = f"{said[: found.start()]} {said[found.end() :]}".lower()
    return not set(re.findall(r"[a-z][a-z']*", rest)) - _SOFT - _YES - _AROUND_NEW


def numbered(title: str) -> tuple[str, int]:
    """ "Dubai office (3)" -> ("dubai office", 3); "Dubai office" -> ("dubai office", 1)."""
    found = _NUMBERED.search(title.strip())
    return _NUMBERED.sub("", title).strip().lower(), int(found[1]) if found is not None else 1


def number_named(text: str, title: str) -> int | None:
    """The numbered thread he names: "Dubai office (3)", "number three", "the fourth one", "Dubai office 3". None: none
    ("that one", "Pick Dubai office")."""
    said = text.lower().replace("\u2019", "'")
    base = re.escape(numbered(title)[0])
    many = "|".join(_COUNT)
    found = (
        re.search(rf"\(\s*(\d{{1,2}}|{many})\s*\)", said)
        or re.search(rf"\b(?:number|no\.?|thread|discussion)\s+#?(\d{{1,2}}|{many})\b", said)
        or re.search(rf"\b{base}\s+#?(\d{{1,2}}|{many})\b", said)
        or re.search(r"\bthe\s+(second|third|fourth|fifth|sixth|seventh|eighth|ninth)\b", said)
        # B4-fix3 F18: "Yeah, three backup" (Whisper for "pick 3 back up"), "pick three", "take up 3", "three, please"
        or re.search(
            rf"\b(?:pick|take|open|continue)\s+(?:up\s+)?#?(\d{{1,2}}|{many[4:]})\b(?!\s+(?!back|up|please)[a-z])", said
        )
        or re.search(rf"\b(\d{{1,2}}|{many[4:]})\s+(?:back[\s-]?up|up|again)\b", said)
        or re.search(
            rf"^\W*(?:(?:yes|yeah|yep|ok|okay|sure|the)\W+)*(\d{{1,2}}|{many[4:]})(?:\W+(?:please|then))?\W*$", said
        )
    )  # fmt: skip
    if found is None:
        return None
    return int(found[1]) if found[1].isdigit() else _COUNT[found[1]]


def pick_or_new(text: str, title: str) -> str:
    """F18: his answer to "Shall I pick <title> back up, or is this something new?": "accept" (pick / pick it up / pick
    that / that one / you picked it back up / its name), "new" (something new / came to my mind / a new direction), or
    "" (neither). A question of his own, or a decision with neither word, is no answer."""
    from app.conversation.decision_text import clean

    said = " ".join(text.strip().replace("\u2019", "'").split())
    if _NEW.search(said) and not _NOT_NEW.search(said):
        return "new"
    if (said.endswith("?") and len(said.split()) > 4) or clean(said):
        return ""
    if _NOT_PICK.search(said):
        return ""
    words = set(re.findall(r"[a-z0-9][a-z0-9'-]*", said.lower()))
    base = set(re.findall(r"[a-z0-9][a-z0-9'-]*", numbered(title)[0]))
    if len(said.split()) > 14:
        return ""
    if _PICK.search(said) or _NOT_NEW.search(said):
        return "accept"
    # its name alone, or its number: "Dubai office, please", "Number three"
    left = words - base - _SOFT - _YES - set(_COUNT) - {"number", "thread", "discussion", "meeting"}
    named = (bool(base) and base <= words) or number_named(said, title) is not None
    return "accept" if named and not {x for x in left if not x.isdigit()} else ""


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
    if (
        kind == "open_item"
        and number_named(said, "-") is not None
        and re.search(r"(?i)\bback[\s-]?up\b|\bpick\b", said)
    ):
        return Reading("accept", 1.0)  # B4-fix3 F18: "Yeah, three backup", the thread just opened: go on with it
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
