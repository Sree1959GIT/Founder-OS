"""Sounds like a person, not a script (MEETING_SPEC §12.12).

The quoted lines in §1-11 are examples of what she means, not fixed wording. `Speech.render(line)` takes the line the
code chose (the gist) and says it in the moment, the way a skilled human advisor would: from one short style guide
(`prompts/advisor_style.md`), never the same phrasing twice in a meeting, the owner's name used sparingly.

Only a few lines stay word for word (`is_fixed`): the safety lines, "Thank you, everyone." and the cost check-in.

What the generation may not change is checked by code, and a line that fails falls back to a varied form of the
gist (`vary`), never to a repeat:
- every figure stays exactly as given and none is added (PRD §3: no LLM arithmetic on financial data);
- every agent name stays;
- the line is spoken style (no lists or markdown) and at most a few sentences.
Speech is already streamed sentence by sentence by the voice (`speech_chunks`), so the first words come quickly.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Any

from loguru import logger

from app.agents.verifier import split_sentences
from app.conversation import gate
from app.llm.base import Message
from app.voice.spoken import speakable

STYLE = Path(__file__).resolve().parent.parent / "agents" / "prompts" / "advisor_style.md"
MEMORY = 200  # lines remembered for "never the same phrasing twice"
NAME_GAP = 8  # F137: the owner's name at most once in this many lines
GREETING = re.compile(r"(?:hey|hi|hello|good (?:morning|afternoon|evening|day)|welcome(?: back)?)\b", re.I)

# The few fixed lines (§12.12): safety, closing and the cost check-in. Said word for word, always.
FIXED_EXACT = {
    "thank you, everyone.",
    "stopping the team.",
    "just to check: shall i stop the team?",
    "okay, the team carries on.",
    "the team has already finished, so there's nothing to stop.",
    # B4-fix6 F28, F42: said as written (a model's other wording of them was the wait the piano began in)
    "let's go to the boardroom.",
    "everything runs locally on our server.",
    # B1c item 1: the turn step's holding and fallback lines are said as written (never a model call while it waits)
    "one moment.",
    "just a moment.",
    "bear with me a second.",
    "sorry, i lost that. could you say it once more?",
    "sorry, that got lost on my side. once more?",
    "okay. what would you like to look at next?",
    "sure. what shall we look at?",
    "memo, or keep it open for later?",  # B1c item 5: the close reminder is never a slow reworded question
}
FIXED_START = re.compile(
    r"^(?:This should cost about|We've used about|We're hitting the .* usage limit|Sure, I'll hand over to)\b"
    r"|.{2,60}\b(?:is joining us|has joined)\.$",  # B2 A1: the hand-in's two lines are said exactly as written
    re.I,
)
_NUMBER = re.compile(r"(?:[₹$€£]\s?)?\d[\d,]*(?:\.\d+)?\s?(?:%|k|K|m|M|lakh|crore)?")
_LISTY = re.compile(r"(?m)^\s*(?:[-*•]|\d+[.)])\s+|\*\*|^#+\s")
ACKS = ("Right.", "Okay.", "Sure.", "Ah, okay.", "Good.", "Alright.", "Understood.",
        "Good.", "I see.", "Makes sense.")  # fmt: skip
_LEAD_ACK = re.compile(
    r"^(?:okay|ok|sure|right|got it|fair enough|alright|good|great|understood|i see|ah,? okay|mm,? good|"
    r"makes sense)[,.!]?\s+",
    re.I,
)
# Common gists with ready alternatives (used when no model is free); the first one not said recently wins.
VARIANTS: dict[str, tuple[str, ...]] = {
    "let's go to the boardroom.": ("Let's head to the boardroom.", "Come on through to the boardroom.",
                                   "Let's move to the boardroom."),
    "anything else you'd like to discuss on this?": ("Anything else on this you'd like to go into?",
                                                     "Is there more you want to cover here?",
                                                     "Anything else on your mind about this?"),
    "anyone else, or fewer?": ("Want anyone else, or fewer?", "Shall I add anyone, or keep it smaller?",
                               "Anyone to add or drop?"),
    "want a deeper look?": ("Shall we take a deeper look?", "Want me to dig into it properly?",
                            "Worth a deeper look?"),
    "sorry, i missed that. could you say it again?": ("Sorry, I didn't catch that. Say it again?",
                                                      "Sorry, that got lost. Could you repeat it?",
                                                      "I missed that, I'm afraid. Once more?"),
    "everything runs locally on our server.": ("It all runs locally, on our own server.",
                                               "Everything stays local, on our own server."),
    "want a deeper look? i can have the team work on it.": ("Want me to have the team take a deeper look?",
                                                            "Shall I get the team to look into it properly?"),
    "what should we focus on this time?": ("What do you want to focus on this time?",
                                           "Where should we put our attention this time?"),
    # B2b item 4 (14 Dec): "Fair enough. Sorry, I'm not quite with you." was an acknowledgement glued to an apology
    "sorry, i'm not quite with you. could you put that another way?": (
        "Sorry, I didn't follow that. Could you say it another way?",
        "I'm not sure I follow. Could you put it differently?",
        "Sorry, I lost you there. Could you say that another way?"),
}  # fmt: skip
# B2b item 4: a line that apologises or asks again never gets an acknowledgement in front ("Fair enough. Sorry, …")
# B3-fix item 9: nor does her sum-up ("Fair enough. So the real question is …")
_NO_ACK = re.compile(
    r"^(?:sorry|i'm not sure|i missed|i didn't|(?:so|sounds\s+like|it\s+sounds\s+like)\b[^.?!]{0,40}?\bquestion\b)",
    re.I,
)


def _key(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9']+", text.lower()))


def is_fixed(line: str) -> bool:
    said = line.strip()
    return said.lower() in FIXED_EXACT or bool(FIXED_START.match(said))


def numbers(text: str) -> list[str]:
    return [n.replace(" ", "").replace(",", "") for n in _NUMBER.findall(text) if any(c.isdigit() for c in n)]


def keeps_facts(original: str, new: str, names: list[str]) -> bool:
    """Every figure stays (none added), every agent name stays."""
    if sorted(numbers(original)) != sorted(numbers(new)):
        return False
    low = new.lower()
    return all(n.lower() not in original.lower() or n.lower() in low for n in names)


_LEAD_IN = re.compile(r"^(?:\w+[\s,]+){0,3}(?:good|fair|great)\s+(?:question|point)[.!]$", re.I)


def _parts(text: str) -> list[str]:
    """The sentences, without a short acknowledgement ("Right.", "Ah, okay.")."""
    parts = [s.strip() for s in split_sentences(text) if s.strip()]
    return [s for s in parts if s.endswith("?") or (len(s.split()) > 2 and not _LEAD_IN.search(s))] or parts


def says_more(line: str, new: str) -> bool:
    """B4-fix1 F12 (founder, 25 Dec: most lines came twice, in two wordings): a small model says the line and then says
    it again in other words. New words for a line have no more sentences than it has, and no more questions."""
    before, after = _parts(line), _parts(new)
    return len(after) > len(before) or new.count("?") > line.count("?")


class Speech:
    """One per conversation manager. `pick()` gives the model to speak with (or None: varied gists only)."""

    # F119 (founder test 7 Dec): a model too slow to speak in time is rested this long; meanwhile lines are said as
    # written, without waiting for the model on every line.
    REST_S = 120.0

    def __init__(
        self,
        pick: Any = None,
        *,
        timeout_s: float = 3.0,
        names: list[str] | None = None,
        clock: Any = time.monotonic,
    ) -> None:
        self.pick = pick or (lambda: None)
        self.timeout_s = timeout_s
        self.clock = clock
        self.rest_until = 0.0
        self.names = names or []  # agent display names that must survive generation
        self.said: deque[str] = deque(maxlen=MEMORY)  # keys of lines said (newest last)
        self.rendered: deque[str] = deque(maxlen=MEMORY)  # lines already in her words: not worded again
        # B4-fix1: the local model is at work for the team. Wording a line would stop that work: said as written.
        self.busy: Callable[[], bool] = lambda: False
        self.owner_name = ""
        self.name_of: Any = None  # the member's first name, read when a line is said (the voice sets it later)
        # F137 (8 Dec): one greeting per conversation, and the owner's name rarely (at most once every NAME_GAP lines)
        self.greeted = False
        self.since_name = NAME_GAP
        self._ack = 0
        self.generated = 0
        self.fallbacks = 0

    def style(self) -> str:
        try:
            return STYLE.read_text(encoding="utf-8")
        except OSError:
            return "Speak briefly and naturally, in your own words. Keep every number exactly."

    def _name(self) -> str:
        if callable(self.name_of):
            with contextlib.suppress(Exception):  # the profile is a nicety here
                self.owner_name = str(self.name_of() or "") or self.owner_name
        return self.owner_name.strip()

    def note(self, line: str) -> None:
        """A line that was said (by anyone): it counts for "never the same phrasing twice", for the one greeting and
        for how recently the owner's name was used (F137)."""
        if not line.strip():
            return
        self.said.append(_key(line))
        if GREETING.match(line):
            self.greeted = True
        name = self._name()
        if name and re.search(rf"\b{re.escape(name)}\b", line, re.I):
            self.since_name = 0
        else:
            self.since_name += 1

    def no_second_greeting(self, line: str) -> str:
        """F137: once she has greeted the owner, a line never opens with another greeting ("Hey Shreedhar, …")."""
        if not self.greeted:
            return line
        name = self._name()
        who = rf"(?:[\s,]+{re.escape(name)})?" if name else ""
        out = re.sub(rf"^\s*{GREETING.pattern}(?:\s+there)?{who}\s*[,.!:-]*\s*", "", line, count=1, flags=re.I)
        if out == line or not out.strip():
            return line
        return out[:1].upper() + out[1:]

    def new_meeting(self) -> None:
        self.said.clear()

    def already(self, line: str) -> bool:
        return line in self.rendered

    def _fresh(self, line: str) -> bool:
        return _key(line) not in self.said

    async def render(self, line: str, *, situation: str = "", speaker: str = "the Advisor") -> str:
        """The line said in the moment. Fixed lines come back as they are, and so, once, does a line the
        understanding step wrote in her words (`rendered`)."""
        if self.already(line):
            self.rendered.remove(line)
            return line
        if not line.strip() or is_fixed(line):
            if line.strip():
                self.note(line)
            return line
        out = await self._generate(line, situation, speaker)
        if out is None:
            out = self.vary(line)
            self.fallbacks += 1
        else:
            self.generated += 1
        out = self._sparing_name(self.no_second_greeting(gate.no_ack_before_sum_up(out)))  # B3-fix item 9
        self.note(out)
        return out

    async def _generate(self, line: str, situation: str, speaker: str) -> str | None:
        if self.clock() < self.rest_until:
            return None  # the model was too slow a moment ago: say it now, as written
        if self.busy():
            return None
        if not gate.generation_ok(line):
            return None  # fix round 8 (F146, F120): a line about the model, a switch or the caveat: as written
        from app.conversation.turn_step import CURRENT

        sit = CURRENT.get()
        if sit is not None and sit.advisor_calls >= 1:
            return None  # B3-fix item 18: the owner turn's one Advisor call is made; this line is said as written
        provider = self.pick()
        if provider is None:
            return None
        recent = [s for s in list(self.said)[-12:]]
        user = (
            f"You are speaking as {speaker}.\n"
            + (f"Situation: {situation}\n" if situation else "")
            + (f"Already said in this meeting (do not reuse these phrasings): {' | '.join(recent)}\n" if recent else "")
            + f"The gist of what to say now: {line}\nSay it."
        )
        try:
            completion = await asyncio.wait_for(
                provider.complete([Message.system(self.style()), Message.user(user)]), self.timeout_s
            )
        except TimeoutError:
            # F119: on the local model a line that waits for generation is a silence. Rest it for a while.
            self.rest_until = self.clock() + self.REST_S
            logger.info("Generated speech took over {:.1f}s: lines are said as written for {:.0f}s", self.timeout_s,
                        self.REST_S)  # fmt: skip
            return None
        except Exception as exc:  # speech never depends on the model
            logger.info("Generated speech unavailable ({}): the line is said as written", type(exc).__name__)
            return None
        text = speakable((completion.text or "").strip().strip('"'))
        if gate.line(text) != text:
            return None  # fix round 8: the model added what the output gate removes (a switch, a caveat, a citation)
        if (
            not text
            or _LISTY.search(completion.text or "")
            or says_more(line, text)  # B4-fix1 F12
            or not keeps_facts(line, text, self.names)
            or _key(text) == _key(line)
            or not self._fresh(text)
            or (line.rstrip().endswith("?") and "?" not in text)
        ):
            return None
        return text

    def vary(self, line: str) -> str:
        """No model (or too slow): a natural line, never the same phrasing as one said recently. F119: a hand-written
        alternative first, then the line as written; a short acknowledgement in front only when both were just said
        (a stock "Fair enough." glued to every line sounded like a gist being read)."""
        for alt in VARIANTS.get(line.strip().lower(), ()):
            if self._fresh(alt):
                return alt
        if self._fresh(line) or _NO_ACK.match(line.strip()):
            return line
        body = _LEAD_ACK.sub("", line.strip(), count=1)
        body = body[:1].upper() + body[1:] if body else body
        for _ in range(len(ACKS)):
            ack = ACKS[self._ack % len(ACKS)]
            self._ack += 1
            candidate = f"{ack} {body}" if body else ack
            if candidate != line and self._fresh(candidate):
                return candidate
        return f"{ACKS[self._ack % len(ACKS)]} {body} (again)".strip()  # pragma: no cover - 12 forms all said

    def _sparing_name(self, line: str) -> str:
        """The owner's name at most once in a while (F137: once every NAME_GAP lines, the greeting included)."""
        name = self._name()
        if not name or name.lower() not in line.lower():
            return line
        if self.since_name >= NAME_GAP:
            return line
        out = re.sub(rf",\s*{re.escape(name)}\b|\b{re.escape(name)},\s*", "", line, flags=re.I)
        out = re.sub(r"\s{2,}", " ", out).strip()
        return out[:1].upper() + out[1:] if out else line
