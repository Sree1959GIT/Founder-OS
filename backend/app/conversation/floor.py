"""Floor control (MEETING_SPEC §5): ONE state machine, the single source of truth for who holds the floor.

States: ADVISOR (Home or boardroom), AGENT(x) (one-to-one with agent x), ROUND (the agenda is running, the Advisor
gives turns), CLOSING (summary said, waiting for "memo or keep open"), CLOSED (the agents have left the table).

Everything that used to be a loose flag on the conversation session (talking to, handed to, the paused proposal, the
meeting open or closed, the one-to-one count) lives here, and only `Floor`'s transitions change it. The conversation
manager asks the floor who takes a turn (`route`); the voice asks it whether a line may be said (`guard`).

Command priority (highest first): Stop / Voice off > Close meeting > Join in > memo / keep open > everything else.
Commands always go to the Advisor, whoever holds the floor.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum

HOST = "advisor"


class FloorState(StrEnum):
    ADVISOR = "advisor"
    AGENT = "agent"
    ROUND = "round"
    CLOSING = "closing"
    CLOSED = "closed"


class Command(StrEnum):
    """Meeting commands, in priority order (lower value first)."""

    STOP = "stop"
    CLOSE = "close"
    JOIN = "join"
    MEMO = "memo"
    KEEP = "keep"


PRIORITY = [Command.STOP, Command.CLOSE, Command.JOIN, Command.MEMO, Command.KEEP]

# §2: the time box is a guide, never a limit.
TIME_BOX_S = {"quick": 5 * 60.0, "thorough": 15 * 60.0}
NEAR_END = 0.8  # "near the end": 80% of the box
TIME_OFFER = "We're near our time. Shall we move to options, or keep deliberating?"
KEEP_GOING = re.compile(r"\b(keep (?:going|deliberating|talking|discussing)|carry on|go on|more time|continue)\b", re.I)
TO_OPTIONS = re.compile(r"\b(options?|move on|let's move)\b", re.I)

# §5 close: "Shall I let <speaker> finish the point, or stop now?"
FINISH = re.compile(r"\b(finish|let (?:him|her|them|it) finish|let .{1,30} finish|go ahead and finish)\b", re.I)
# A short reply only: "What do we know now?" is a question, not "stop now".
STOP_NOW = re.compile(
    r"^\W*(?:(?:no|ok(?:ay)?|just|please)[,\s]+)*(?:stop(?: now)?|now|cut it|end it)\b[\W\s]*(?:please)?\W*$", re.I
)
COVERED = "I covered that earlier: {recap}"
DRIFT_TURNS = 4  # §6: after about four one-to-one turns off the charter


def finish_or_stop(speaker_name: str) -> str:
    return f"Shall I let {speaker_name} finish the point, or stop now?"


def finish_answer(text: str) -> str | None:
    """ "finish" | "stop" | None for the answer to "finish the point, or stop now?"."""
    if FINISH.search(text):
        return "finish"
    if STOP_NOW.search(text):
        return "stop"
    return None


def _key(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", text.lower()))


@dataclass
class Pending:
    """A decision whose team is proposed and not yet agreed (only a clear yes agrees it)."""

    question: str
    run_id: str | None = None
    paused: bool = False  # a talk request paused it; proposed again when the owner is back with the Advisor
    accepted: bool = False  # the owner said yes to "Want a deeper look?": what is left is agreeing the team


@dataclass
class Floor:
    clock: Callable[[], float] = time.monotonic
    state: FloorState = FloorState.ADVISOR
    agent: str | None = None  # AGENT(x): x
    handed: bool = False  # the Advisor handed the owner's question to x (not the owner's own talk request)
    meeting: str | None = None  # the decision run at the table (ROUND .. CLOSING)
    objective: str = ""  # the charter's one-line objective
    depth: str = "quick"
    pending: Pending | None = None
    one_to_one: int = 0  # one-to-one turns off the charter in a row, for the drift rule
    round_started: float | None = None
    time_offered: bool = False
    keep_going: bool = False  # the owner chose to keep deliberating: no limit, never asked again this meeting
    approved: bool = False  # §9: the one approval of this meeting has been given
    closing_asked: str | None = None  # "finish or stop now?" asked about this speaker
    said: list[tuple[str, str]] = field(default_factory=list)  # (speaker, line) said aloud, newest last
    answers: dict[str, tuple[str, str]] = field(default_factory=dict)  # answer key -> (speaker, one-line recap)

    # ------------------------------------------------------------------------------------------------ transitions
    def talk_to(self, agent: str, *, handed: bool = False) -> None:
        """ "I want to speak to X" / tap X: AGENT(x). A new "speak to Y" switches to Y at once."""
        if self.state is FloorState.CLOSED:
            self.state = FloorState.ADVISOR  # a new one-to-one after the meeting closed: the table is open again
        if self.agent != agent:
            self.one_to_one = 0
        self.state, self.agent, self.handed = FloorState.AGENT, agent, handed
        if self.pending is not None and not handed:
            self.pending.paused = True  # newest request wins: a talk request pauses a pending proposal

    def back(self) -> None:
        """ "Back to the Advisor", her name, a command or a decision: the floor returns to her."""
        self.agent, self.handed, self.one_to_one = None, False, 0
        if self.state is FloorState.AGENT:
            self.state = FloorState.ROUND if self.meeting else FloorState.ADVISOR

    def propose(self, question: str, run_id: str | None = None, *, accepted: bool = False) -> None:
        """A decision proposed to the owner. A new decision replaces a pending one."""
        self.pending = Pending(question, run_id, accepted=accepted)
        if self.state is FloorState.CLOSED:
            self.state = FloorState.ADVISOR

    def agreed(self) -> None:
        """A clear yes: the team runs, and this is the meeting's one approval (§9)."""
        self.pending = None
        self.approved = True

    def open_round(self, run_id: str, objective: str = "", depth: str = "quick") -> None:
        """The boardroom opens on an agreed decision: ROUND, the Advisor gives the turns."""
        self.meeting, self.objective, self.depth = run_id, objective or self.objective, depth or "quick"
        self.state, self.agent, self.handed = FloorState.ROUND, None, False
        self.round_started = self.clock()
        self.time_offered = self.keep_going = False
        self.closing_asked = None
        self.one_to_one = 0
        self.said, self.answers = [], {}  # "covered earlier" counts within one meeting: a new one reports afresh

    def closing(self) -> None:
        self.state, self.agent, self.handed, self.closing_asked = FloorState.CLOSING, None, False, None

    def closed(self) -> None:
        """The agents leave the table; no agent speaks again until a new meeting."""
        self.state, self.agent, self.handed = FloorState.CLOSED, None, False
        self.meeting, self.pending, self.closing_asked = None, None, None
        self.approved = False

    # ---------------------------------------------------------------------------------------------------- queries
    @property
    def in_meeting(self) -> bool:
        return self.meeting is not None and self.state in (FloorState.ROUND, FloorState.AGENT, FloorState.CLOSING)

    @property
    def talking_to(self) -> str | None:
        return self.agent if self.state is FloorState.AGENT else None

    def holder(self) -> str:
        """Who holds the floor: the name the LIVE bar shows."""
        return self.agent if self.state is FloorState.AGENT and self.agent else HOST

    def may_speak(self, speaker: str) -> bool:
        """CLOSED: no agent speaks again until a new meeting (the Advisor still may)."""
        return not (self.state is FloorState.CLOSED and speaker != HOST)

    @staticmethod
    def first(commands: list[Command]) -> Command | None:
        """The highest-priority command among several heard at once."""
        return min(commands, key=PRIORITY.index) if commands else None

    def count_one_to_one(self, on_topic: bool) -> bool:
        """§6 drift: True when the Advisor should bring the talk back: after about four one-to-one turns off the
        charter (G7: four off-topic questions bring one focus line). Turns on the objective do not count. Only during
        a meeting."""
        if not self.in_meeting or on_topic:
            return False
        self.one_to_one += 1
        if self.one_to_one >= DRIFT_TURNS:
            self.one_to_one = 0
            return True
        return False

    def time_offer_due(self) -> bool:
        """§2: near the end of the time box the Advisor offers once; never again once the owner keeps going."""
        if not self.in_meeting or self.round_started is None or self.time_offered or self.keep_going:
            return False
        box = TIME_BOX_S.get(self.depth, TIME_BOX_S["quick"])
        if self.clock() - self.round_started < NEAR_END * box:
            return False
        self.time_offered = True
        return True

    def time_answer(self, text: str) -> str | None:
        """ "keep" (no limit from now on) | "options" | None."""
        if KEEP_GOING.search(text):
            self.keep_going = True
            return "keep"
        if TO_OPTIONS.search(text):
            return "options"
        return None

    # ------------------------------------------------------------------------------------------------ no loops
    def guard(self, speaker: str, line: str, *, answer: bool = False) -> str | None:
        """§5 "nothing ever loops": the line to say, or None to say nothing.

        The same line is never spoken twice in a row. An answer that would repeat an earlier answer word-for-word is
        replaced by "I covered that earlier: <one-line recap>". CLOSED: agents say nothing."""
        if not line.strip() or not self.may_speak(speaker):
            return None
        key = _key(line)
        if self.said and _key(self.said[-1][1]) == key:
            return None
        if answer and len(key) > 30:
            earlier = self.answers.get(key)
            if earlier is not None:
                line = COVERED.format(recap=earlier[1])
                if self.said and _key(self.said[-1][1]) == _key(line):
                    return None
            else:
                recap = re.split(r"(?<=[.!?])\s", line.strip(), maxsplit=1)[0]
                self.answers[key] = (speaker, recap.rstrip(".!?") + ".")
        self.said.append((speaker, line))
        del self.said[:-50]
        return line

    def snapshot(self) -> dict[str, object]:
        """For the screen and for the decision record seam (§8, next session)."""
        return {
            "state": self.state.value,
            "holder": self.holder(),
            "agent": self.talking_to,
            "meeting": self.meeting,
            "objective": self.objective,
            "depth": self.depth,
            "pending": self.pending.question if self.pending else None,
            "keep_going": self.keep_going,
        }
