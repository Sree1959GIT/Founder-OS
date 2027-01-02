"""B4-fix4 F38 (31 Dec evening: George finished and nobody spoke until "Hello Meera"): nobody has the floor, so Meera
takes it back within about 2 s with one short line that hands it to the owner. A line of code's own, never a model's:
varied, never the same twice running, and it says that the floor is his, so that the silence after it is his to think in
(founder answer 3, 2 Jan: "Over to you, Sreedhar.").
"""

from __future__ import annotations

import re

FLOOR_BACK_S = 1.8  # the quiet after an agent's last word before she takes the floor back
WAIT_MUSIC_S = 2.5  # the quiet in a wait (after the one holding line) before the piano plays

_AFTER_HER = ("Over to you{name}.", "The floor is yours{name}.", "Back to you{name}.")
_AFTER_AGENT = (
    "Thanks, {who}. Over to you{name}.",
    "Thank you, {who}. The floor is yours{name}.",
    "Thanks, {who}. Back to you{name}.",
)
_CONCUR = (
    "Thanks{who}. So, back to the findings: do you agree with them so far?",
    "Thank you{who}. Are you comfortable with the findings so far?",
)
_HELD = (
    "Thanks{who}. Shall we go on with the findings?",
    "Thank you{who}. Shall we carry on with the findings?",
)
_ENDS = tuple(line.rsplit(". ", 1)[-1].lower().rstrip("?") for line in (*_CONCUR, *_HELD))
_HIS = re.compile(
    r"(?i)(?:thank(?:s| you), [\w' -]{1,30}\. )?(?:over to you|the floor is yours|back to you)(?:, [\w' -]{1,30})?[.!]?"
)


def floor_line(at: int, who: str = "", waiting: str = "", name: str = "") -> str:
    """Her line: after the agent `who` ("": after a line of her own), to the owner `name`. `waiting`: "concur" (her
    question on the findings still stands), "held" (the findings round was paused for his question), or "". `at` turns
    the wording."""
    if waiting in ("concur", "held"):
        lines = _CONCUR if waiting == "concur" else _HELD
        return lines[at % len(lines)].format(who=f", {who}" if who else "")
    lines = _AFTER_AGENT if who else _AFTER_HER
    return lines[at % len(lines)].format(who=who, name=f", {name}" if name else "")


def is_floor_line(text: str) -> bool:
    """One of these lines, as said (the replay and the checks: it is not an answer to him)."""
    if _HIS.fullmatch(text.strip()):
        return True
    said = text.strip().lower().rstrip("?")
    return len(said.split()) <= 16 and said.endswith(_ENDS)


# A line that only asks him to wait, in her wordings and in the ones a model makes of them ("Okay. I'm just coming in",
# "Hold on a sec"), and the lines that say who is still at work
_WAIT = re.compile(
    r"\b(?:just\s+)?(?:one|a|half\s+a)\s+(?:quick\s+)?(?:moment|sec(?:ond)?|minute|tick)\b|\bhold\s+on\b|\bhang\s+on\b|"
    r"\bbear\s+with\s+me\b|\bcoming\s+(?:right\s+)?in\b|\b(?:be\s+)?right\s+(?:with\s+you|there|back)\b|"
    r"\blet\s+me\s+(?:think|see|check|look|have\s+a\s+(?:think|look))\b|\bgive\s+me\b|\bchecking\s+(?:that|it|this)\b|\bon\s+it\b|\balmost\s+there\b",
    re.I,
)
_WAIT_WORDS = {
    "okay", "ok", "sure", "right", "so", "well", "alright", "i'm", "i'll", "just", "for", "about", "that", "this", "it",
    "and", "the", "a", "please", "here", "still", "me", "to", "on", "be", "with", "you", "now", "yes", "good",
    "question", "while", "i", "of", "get", "into", "through", "over", "at", "quickly"
}  # fmt: skip
_AT_WORK = re.compile(
    r"^(?:this will take a (?:little )?while|(?:the team|my colleagues) (?:is|are) still|"
    r"i'?m (?:still )?working (?:on )?that|the cloud model is slow|still (?:on it|working)|i'm still working)",
    re.I,
)


# B4-fix6 D1 (founder decision, 1 Jan evening): the first waiting line for a new question is a longer, natural one
# (about 3 s of speech), so that the wait after it is short. The first is hers alone; an agent says any of the others.
LONG_HOLDS = (
    "Good question{name}. Let me pull the team's view together on that.",
    "Good question{name}. Give me a moment to go through what we have on that.",
    "Let me look at that properly{name}, so that I give you a straight answer.",
    "Right{name}. Let me go over what we know about that, and I'll come straight back to you.",
)
_LONG_HOLD = re.compile("|".join(re.escape(x).replace(r"\{name\}", r"(?:, [\w' -]{1,30})?") for x in LONG_HOLDS), re.I)
_A_QUESTION = re.compile(
    r"(?i)^(?:(?:so|and|but|okay|ok|well|now|then|[a-z]{3,12},)\s+)*(?:what|who|whom|whose|when|where|why|which|how|should|shall|"
    r"can|could|would|will|do|does|did|is|are|was|were|have|has|tell me|explain|give me)\b"
)


# B4-fix7 D1: where no piano plays (Home, a one-to-one), a wait that goes on past the waiting line never falls silent
STILL_HERE = ("I'm still with you{name}. I want to get this right.", "Nearly there{name}. Thank you for waiting.")
STILL_PLANNING = (
    "I'm still working out who should look at this with us.",
    "Nearly there{name}. I'm just settling who joins us.",
)
_STILL = re.compile(
    "|".join(re.escape(x).replace(r"\{name\}", r"(?:, [\w' -]{1,30})?") for x in (*STILL_HERE, *STILL_PLANNING)), re.I
)


def is_long_hold(text: str) -> bool:
    return bool(_LONG_HOLD.fullmatch(text.strip()))


def is_still_line(text: str) -> bool:
    """One of the lines that follow the waiting line in a long wait (the replay: not a second waiting line)."""
    return bool(_STILL.fullmatch(text.strip()))


def is_question(text: str) -> bool:
    """Does he ask something that is to be worked out ("What are the options", with or without its question mark)?"""
    said = text.strip()
    return len(said.split()) >= 3 and (said.endswith("?") or bool(_A_QUESTION.match(said)))


def is_waiting_line(text: str) -> bool:
    """A line that says only "wait": no answer yet. A line with more in it ("Hold on, George says we can afford it") is
    an answer."""
    said = text.strip().replace("\u2019", "'")
    if _AT_WORK.match(said) or _LONG_HOLD.fullmatch(said) or _STILL.fullmatch(said):
        return True
    if not _WAIT.search(said):
        return False
    left = [w for w in re.findall(r"[a-z][a-z']*", _WAIT.sub(" ", said).lower()) if w not in _WAIT_WORDS]
    return len(left) <= 1  # his name


def hands_over(text: str) -> bool:
    """The line ends by asking him something, or by telling him to speak ("Yes, I'm here. Go ahead."): the floor is his,
    and the quiet after it is his own time to think."""
    end = text.strip()[-90:]
    return "?" in end or bool(_GO_AHEAD.search(end))


_GO_AHEAD = re.compile(
    r"(?i)\b(?:go (?:ahead|on)|i'm listening|you have the floor|fire away|"
    r"(?:the floor|it)(?:'s| is) yours(?:, [\w' -]{1,30})?|(?:back|over) to you(?:, [\w' -]{1,30})?)[.!]*$"
)
_NOT_CAUGHT = re.compile(r"(?i)\b(?:didn't|did not) (?:quite )?(?:catch|get|follow|hear)\b|\bsay (?:it|that) again\b")
NOT_CAUGHT_EITHER = "I'm still not with you, sorry. Can you put it another way?"


def once_more(line: str) -> str:
    """B4b hardening: he spoke again and her reply is word for word her last line. A line is never said twice running,
    but his turn is never answered with silence either: the same in other words, or only its question."""
    if _NOT_CAUGHT.search(line):
        return NOT_CAUGHT_EITHER
    parts = re.split(r"(?<=[.!?])\s+", line.strip())
    if len(parts) > 1 and parts[-1].endswith("?"):
        return parts[-1]
    plain = line if line.startswith(("I ", "I'")) else line[:1].lower() + line[1:]
    return f"As I said: {plain}"
