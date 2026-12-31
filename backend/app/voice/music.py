"""B4-fix1 F16 (founder decision, 27 Dec): quiet piano while the team works.

B4-fix3 F27/F28 (founder rule, 31 Dec): a wait of about 10 s or more in the room has a soft piano, without a word
about it. Only a long one (about 30 s: the team at work) is explained first, once in a meeting ("This will take a little
while, Sreedhar; …"). Never on Home without the team, never a line over an agent's turn. The voice session decides when
(`VoiceSession._team_waits`); the browser plays it and also stops it by itself. Here: the lines, the words that turn it
off or on, and how long the wait is expected to be. No model.

The loop is made in code by `scripts/make_piano_loop.py` (source and licence: `frontend/public/audio/README.md`).
"""

from __future__ import annotations

import re
import statistics
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass

from loguru import logger

MUSIC_LINE = "I'll play some light music."
MUSIC_OFF = "Okay, no music."
MUSIC_ON = "Okay. I'll play it while the team works."

WAIT_S = 10.0  # a wait expected to be longer than this has music
QUIET_S = 7.0  # and so has one that was expected to be short, after this much silence
LONG_S = 30.0  # a wait expected to be, or already, longer than this is explained first
TYPICAL_S = 12.0  # an agent's work, before any has been seen
AT_ONCE_S = 1.0  # an answer read from the books or a file says nothing about how long the model takes
MUSIC_LINES_S = 60.0  # while the piano plays, "The team is still working" comes only after this long
WRITING = "writing"  # no agent at work: the answer is being put together

_WHAT = r"(?:(?:the|any|this|that|more|your|some|background|quiet|soft|piano|please)\s+)*(?:music|piano)"
_ASK = r"(?:(?:no|okay|ok|hey|please|meera|and|just)\s+)*(?:(?:can|could|would|will)\s+you\s+)?(?:please\s+)?"
_END = r"(?:\s+(?:please|now|thanks|thank you|meera|again|for me|from now on|any more|anymore))*"
_NO = re.compile(
    rf"{_ASK}(?:(?:no|without|no more)\s+{_WHAT}"
    rf"|(?:turn|switch|shut)\s+off\s+{_WHAT}|(?:turn|switch|shut)\s+{_WHAT}\s+off"
    rf"|(?:stop|end|mute|cut|kill|drop)\s+(?:playing\s+)?{_WHAT}"
    rf"|(?:i\s+)?(?:do\s*n'?t|do\s+not)\s+(?:want|need|like|play)\s+{_WHAT}){_END}",
    re.I,
)
_YES = re.compile(
    rf"{_ASK}(?:(?:turn|switch)\s+(?:back\s+)?on\s+{_WHAT}|(?:turn|switch)\s+{_WHAT}\s+(?:back\s+)?on"
    rf"|(?:play|bring back|start)\s+{_WHAT}|music\s+on){_END}",
    re.I,
)


def long_wait_line(name: str, music: bool) -> str:
    """B4-fix3 F27: why the wait is long, before the music (the reason alone when he wants no music)."""
    why = f"This will take a little while{f', {name}' if name else ''}; my colleagues are working on it."
    return f"{why} {MUSIC_LINE}" if music else why


def music_request(text: str) -> str:
    """ "off" ("No music", "Turn off the music"), "on" ("Play the music again"), or "". The whole turn must say it:
    "Should we stop the music lessons?" is a question about the business."""
    words = re.sub(r"[^\w\s']", " ", text.replace("\u2019", "'"))
    words = re.sub(r"\s+", " ", words).strip()
    if _NO.fullmatch(words):
        return "off"
    return "on" if _YES.fullmatch(words) else ""


def music_log(what: str, reason: str) -> None:
    """B4-fix2 F16: one line in the local log (run.bat's window and logs/) for every start and stop."""
    logger.info("Piano | {} | reason={}", what, reason)


@dataclass
class WaitLog:
    """One wait for the team, for the log: a long one that had no music says why."""

    run_id: str
    started: float
    played: bool = False
    why_not: str = "a short wait was expected"

    def close(self, now: float) -> None:
        if not self.played and now - self.started > WAIT_S:
            music_log("never on", f"{self.why_not}; the wait took {now - self.started:.0f} s (run {self.run_id})")


class TeamWait:
    """How much longer the team is expected to need: what an agent's work usually takes here (seen, not guessed), less
    the time this one has had. Work already longer than usual is expected to last about as long again."""

    def __init__(self, seen: deque[float]) -> None:
        self.seen = seen  # seconds an agent's work took, shared by the meetings of this app run
        self._since: dict[str, float] = {}

    def left(self, at_work: Iterable[str], now: float) -> float:
        busy = set(at_work) or {WRITING}
        for one in [x for x in self._since if x not in busy]:
            took = now - self._since.pop(one)
            if one != WRITING and took >= AT_ONCE_S:
                self.seen.append(took)
        for one in busy:
            self._since.setdefault(one, now)
        usual = statistics.median(self.seen) if self.seen else TYPICAL_S
        if busy == {WRITING}:
            usual = 0.0  # short, unless it proves long
        return max(max(usual - (now - self._since[x]), now - self._since[x]) for x in busy)
