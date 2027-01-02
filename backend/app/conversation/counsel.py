"""MEETING_SPEC §11.31 (F106, founder 6 Dec): the Advisor converses on Home like a counsellor before any team.

She explores with open questions (what prompted this, the outcome wanted, what would rule it out, timing), one per turn,
in 1-3 short spoken sentences, never echoing the owner's words. Once she can state the real decision in one line she
confirms it briefly in her own words ("Sounds like the real question is whether to open an office in Dubai before
March. Is that it?"). Only after he agrees does she offer "Want a deeper look?" and propose a team.

The model words the exploring turns (prompt `prompts/advisor_home.md`); code checks every line (no echo, no list, at
most 3 sentences, exactly one question, no figure the workspace does not hold) and falls back to its own words, so the
conversation never depends on the model and tests need none.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.agents.registry import PROMPTS_DIR
from app.agents.verifier import split_sentences
from app.conversation.agree import restate
from app.voice.spoken import speakable

ASPECTS = ("why", "outcome", "timing", "limits")
QUESTIONS = {
    "why": "What's prompting this now?",
    "outcome": "What would a good result look like for you?",
    "timing": "When would you need to decide by?",
    "limits": "Is there anything that would rule it out, like money or people?",
}
# A short reaction, then the question: never his words back.
REACTIONS = {
    "why": ("That's a big step.", "Okay, that's worth thinking through.", "Interesting."),
    "outcome": ("That makes sense.", "Okay, that helps.", "Right, that's a good reason."),
    "timing": ("Good, that's clear.", "Okay.", "That's useful to know."),
    "limits": ("Okay, that's fair.", "Makes sense.", "Good to know."),  # B3-fix2 item 20: never "Fair enough."
}
OPEN_QUESTION = "What's on your mind?"
WHAT_DECISION = "What's the decision you're weighing, then?"
MAX_QUESTIONS = 3  # she confirms once two answers are in, and at the latest after three questions
# "So you want to…", "You said…", "It sounds like you're…", "What I'm hearing is…": never his words back (§11.31 a).
ECHO = re.compile(
    r"^\s*(?:so,?\s+)?(?:you(?:'re| are)?\s+(?:said|saying|want|wanting|mentioned|telling me|thinking|looking|"
    r"considering|asking|hearing|seeing|getting|feeling|finding|noticing|getting|worried|keen|planning)|"
    r"it\s+sounds\s+like\s+you|sounds\s+like\s+you|what\s+i(?:'m| am)\s+hearing|"
    r"if\s+i\s+understand|"
    r"so\s+the\s+question\s+is|let\s+me\s+(?:make\s+sure|recap|summari[sz]e)|in\s+other\s+words)\b",
    re.I,
)
# §11.31 a (F113 "still seen"): "So you're hearing that from the clients themselves.": a statement that opens on "So"
# and restates what he said (a question that opens on "So, …?" is fine).
SO_RESTATE = re.compile(r"^\s*so,?\s+(?:you|your|you're|they|they're|the|it's|that's|this|we|we're|clients?)\b", re.I)
LISTY = re.compile(
    r"^\s*(?:[-*•]|\d+[.)]|#+)\s|\b(?:firstly|secondly|thirdly|key considerations|in summary)\b", re.I | re.M
)
TEAM_TALK = re.compile(
    r"\b(?:deeper look|bring in (?:the )?team|the team|financial analyst|market scout|librarian|devil's advocate|"
    r"prioritiser|boardroom|i'll look into|let me look into|i'll have)\b",
    re.I,
)
_TIME = re.compile(
    r"\b(?:before|by|in|within|after|this|next|end of)\s+(?:the\s+)?(?:january|february|march|april|may|june|july|"
    r"august|september|october|november|december|q[1-4]|spring|summer|autumn|fall|winter|year|quarter|month|"
    r"\d+\s+(?:weeks?|months?|years?))\b",
    re.I,
)

# B3 C1: a limit he gave, in his own words ("under 40 lakh", "no more than two people", "within budget")
_LIMIT = re.compile(
    r"\b(?:under|below|less than|no more than|not more than|at most|max(?:imum)?(?: of)?|within|up to)\s+"
    r"(?:(?:₹|rs\.?|inr|\$|usd|€|£)\s?)?(?:\d[\d,.]*|one|two|three|four|five|six|ten|twelve)\s*(?:lakhs?|crores?|k|thousand|million|m|people|engineers|"
    r"hires?|months?|weeks?|dollars|rupees|percent|%)?(?:\s+(?:a|per)\s+(?:year|month|quarter)|\s+annually)?",
    re.I,
)


def gives_timing_or_limit(text: str) -> bool:
    """B3-fix4 A1: "We'd want it running before March", "under 40 lakh": a time or a limit for the decision."""
    return bool(_TIME.search(text) or _LIMIT.search(text))


@dataclass
class Counsel:
    """One exploring conversation on Home: what she has asked, what he said, and the decision as far as it is known."""

    first: str
    question: str = ""  # "Should we open an office in Dubai?" once a decision has been named
    asked: list[str] = field(default_factory=list)  # the aspects asked so far, in order
    said: list[str] = field(default_factory=list)  # the owner's turns in this conversation
    when: str = ""  # a time phrase he gave ("before March")
    confirming: bool = False
    limit: str = ""  # B3 C1: a limit he gave ("under 40 lakh")
    fact: str = ""  # B3 C1: one useful fact from the workspace, said once in her first reply ("" when none)
    fact_said: bool = False
    thing: str = ""  # B4b (6.4): "office" after "New office": she asked "Which office?"
    round: int = 0  # B3-fix item 15: how many exploring conversations came before this one in the session

    def hear(self, text: str, decision: bool, place: str = "") -> None:
        self.said.append(text)
        if decision and not self.question:
            self.question = restate(text, place).question
        timing = _TIME.search(text)
        if timing and not self.when:
            self.when = timing.group(0)[:1].lower() + timing.group(0)[1:]  # "before March", never "Before March"
        limit = _LIMIT.search(text)
        if limit and not self.limit:
            self.limit = limit.group(0).strip()[:1].lower() + limit.group(0).strip()[1:]

    def next_aspect(self) -> str | None:
        for aspect in ASPECTS:
            if (
                aspect not in self.asked
                and not (aspect == "timing" and self.when)
                and not (aspect == "limits" and self.limit)
            ):
                return aspect
        return None

    def ready(self) -> bool:
        """She can state the real decision: one is named and two of her questions are answered (or three asked)."""
        answered = len(self.said) - 1
        return bool(self.question) and (answered >= 2 or len(self.asked) >= MAX_QUESTIONS)

    def whether(self) -> str:
        """ "whether to open an office in Dubai before March" """
        q = self.question.strip().rstrip("?")
        match = re.match(r"^should (?:we|i)\s+(.+)$", q, re.I)
        action = match.group(1) if match else q[:1].lower() + q[1:]
        if self.when and self.when.lower() not in action.lower():
            action = f"{action} {self.when}"
        if self.limit and self.limit.lower() not in action.lower():
            action = f"{action}, {self.limit}"  # B3 C1: his own limit, in his own words (no figure of hers)
        return f"whether to {action}" if match else action

    def decision(self) -> str:
        """The decision with his time and limit in it, as a question ("" when none is stated yet)."""
        if not self.question:
            return ""
        said = self.whether()
        if said.startswith("whether to "):
            return f"Should we {said.removeprefix('whether to ')}?"
        return f"{said[:1].upper()}{said[1:]}?"

    def confirm_line(self) -> str:
        """B2b-fix item 2 (founder rule, 14 Dec: no re-confirm): she sums it up; the deeper look is offered next."""
        return f"Sounds like the real question is {self.whether()}."


def home_prompt() -> str:
    path = PROMPTS_DIR / "advisor_home.md"
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return "You are the Advisor. Talk briefly and naturally; one question at a time."


def fallback_turn(counsel: Counsel, aspect: str | None) -> str:
    if aspect is None:
        return WHAT_DECISION if not counsel.question else counsel.confirm_line()
    lead = REACTIONS[aspect][(len(counsel.said) + counsel.round) % len(REACTIONS[aspect])]
    if counsel.fact and not counsel.fact_said:
        # B3 C1 (MEETING_SPEC §13): she reacts, adds one useful fact from the workspace, and asks one question
        counsel.fact_said = True
        lead = f"{lead} {counsel.fact}"
    if not counsel.question and not counsel.asked:
        return OPEN_QUESTION if len(counsel.first.split()) < 4 else f"{lead} {QUESTIONS[aspect]}"
    return f"{lead} {QUESTIONS[aspect]}"


def natural(text: str, owner: str = "") -> str:
    """A model's line made fit to say on Home, or "" when it cannot be: spoken text only, no echo of the owner's words,
    at most 3 sentences, exactly one question and it comes last, no team talk."""
    line = speakable((text or "").strip().strip('"'))
    if not line or LISTY.search(text or "") or TEAM_TALK.search(line):
        return ""
    sentences = [s.strip() for s in split_sentences(line) if s.strip()]
    sentences = [s for s in sentences if not ECHO.match(s) and not (SO_RESTATE.match(s) and not s.endswith("?"))]
    asks = [i for i, s in enumerate(sentences) if s.endswith("?")]
    if not asks:
        return ""
    sentences = sentences[: asks[0] + 1][-3:]  # up to and with the first question
    if owner and _copies(" ".join(sentences), owner):
        return ""
    return " ".join(sentences)


def _copies(line: str, owner: str) -> bool:
    """Does the line repeat a run of five or more of the owner's words (an echo, however it starts)?"""
    words = re.findall(r"[a-z']+", owner.lower())
    said = " ".join(re.findall(r"[a-z']+", line.lower()))
    return any(" ".join(words[i : i + 5]) in said for i in range(max(0, len(words) - 4)))


def sentence_count(text: str) -> int:
    return len([s for s in split_sentences(text) if s.strip()])


def with_fact(line: str, counsel: Counsel) -> str:
    """B3 C1: her line with the one workspace fact before its question, once (at most 3 sentences)."""
    if not counsel.fact or counsel.fact_said or not line:
        return line
    sentences = [s.strip() for s in split_sentences(line) if s.strip()]
    if not sentences or counsel.fact.lower() in line.lower():
        counsel.fact_said = bool(sentences)
        return line
    counsel.fact_said = True
    *before, question = sentences
    return " ".join([*before[:1], counsel.fact, question])
