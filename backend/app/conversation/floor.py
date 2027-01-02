"""Floor control (MEETING_SPEC §5): ONE state machine, the single source of truth for who holds the floor.

States: ADVISOR (Home or boardroom), AGENT(x) (one-to-one with agent x), ROUND (the agenda is running, the Advisor
gives turns), CLOSING (summary said, waiting for "memo or keep open"), CLOSED (the agents have left the table).

Everything that used to be a loose flag on the conversation session (talking to, handed to, the paused proposal, the
meeting open or closed, the one-to-one count) lives here, and only `Floor`'s transitions change it. The conversation
manager asks the floor who takes a turn (`route`); the voice asks it whether a line may be said (`guard`).

Command priority (highest first): Stop / Voice off > Close meeting > Join in > memo / keep open > everything else.
Commands always go to the Advisor, whoever holds the floor.

MEETING_SPEC §11 extends the same machine rather than adding side rules: raised hands (a queue the Advisor serves
when the current speaker finishes; the owner's tap always wins), the agenda waiting for the owner's answer before
the options (concurrence, or "continue the meeting"), time-aware moderation of a long one-to-one, and total silence
once "Thank you, everyone." has been said, until the owner starts something new.

§11.15 (F79): the floor also holds the meeting's ROSTER, the agreed team seated at the table. The screen seats only
the roster, never whichever run is speaking: a one-to-one, a presentation or a hand-over changes who holds the floor,
not who sits at the table. Seats change only when the owner adds or removes members, and on close.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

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
# F175 (fix round 11): "I want to deliberate bit more", "let's discuss a bit more", "not yet" keep it going too.
KEEP_GOING = re.compile(
    r"\b(keep (?:going|deliberating|talking|discussing)|carry on|go on|more time|continue|deliberat(?:e|ing)\b|"
    r"(?:discuss|talk|debate)(?:\s+(?:it|this|that))?\s+(?:a\s+)?(?:(?:little|bit)\s+)?(?:bit\s+)?more|not yet)\b",
    re.I,
)
TO_OPTIONS = re.compile(r"\b(options?|move on|let's move)\b", re.I)

# §5 close: "Shall I let <speaker> finish the point, or stop now?"
FINISH = re.compile(r"\b(finish|let (?:him|her|them|it) finish|let .{1,30} finish|go ahead and finish)\b", re.I)
# A short reply only: "What do we know now?" is a question, not "stop now".
STOP_NOW = re.compile(
    r"^\W*(?:(?:no|ok(?:ay)?|just|please)[,\s]+)*(?:stop(?: now)?|now|cut it|end it)\b[\W\s]*(?:please)?\W*$", re.I
)
COVERED = "I covered that earlier: {recap}"
NOTHING_MORE = "Nothing new from me beyond what I said earlier."  # = boardroom.NOTHING_NEW
NOTHING_EITHER = "Nothing new from me either."  # B1e: right after another agent's NOTHING_MORE
# B4-fix6 F48: the same agent asked again with still nothing new: other words, and a way on
NOTHING_AGAIN = (
    "I've still nothing to add. Ask me something specific and I'll look.",
    "That's all I have for now. What should I look into?",
)
AGREE = "I agree with the {name}: {recap}"  # B1d: another agent's answer said again by this one


def _title(agent: str) -> str:
    from app.agents.registry import REGISTRY  # here: the registry is not needed to import the floor

    spec = REGISTRY.get(agent)
    return spec.title if spec is not None else agent.replace("_", " ").title()


DRIFT_TURNS = 4  # §6: after about four one-to-one turns off the charter
ONE_TO_ONE_S = 120.0  # §11.10: a one-to-one of about two minutes while others still have findings to give
THANKS = "Thank you, everyone."  # §11.11: after this line, total silence until the owner starts something new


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


def covered(finding: str, line: str) -> str:
    """What is said in place of an answer already given. B4-fix6 F48: never a recap of a recap ("I covered that
    earlier: I covered that earlier: …"), nor "I covered that earlier: Nothing new from me …" (then `line`)."""
    finding = finding.removeprefix(COVERED.format(recap=""))
    return line if finding in (NOTHING_MORE, NOTHING_EITHER) else COVERED.format(recap=finding)


def recap(line: str) -> str:
    """The one-line recap of an answer: its first sentence. B1c item 4: a list's number is no sentence end, so a
    recap never stops mid-list ("Key person: …. First steps: 1." is "Key person: …."), and a heading left dangling
    ("First steps:") goes with it."""
    text = re.sub(r"^\(?\d{1,2}[.)]\s+", "", " ".join(line.split()))
    found = re.match(r"(.+?[.!?])(?=\s|$)", text)
    first = found.group(1) if found else text
    while True:
        cut = re.sub(r"(?:\s+[A-Z][\w '&-]{0,40}:)?\s*(?:^|\s)\(?\d{1,2}[.)]$", "", first).rstrip(" :;,-")
        if cut == first or not cut:
            break
        first = cut
    if not first.strip():
        first = text
    return first.rstrip(".!?:;, ") + "."


@dataclass
class Pending:
    """A decision whose team is proposed and not yet agreed (only a clear yes agrees it)."""

    question: str
    run_id: str | None = None
    paused: bool = False  # a talk request paused it; proposed again when the owner is back with the Advisor
    accepted: bool = False  # the owner said yes to "Want a deeper look?": what is left is agreeing the team


@dataclass
class Floor:
    # B1b (part 3): the record that holds the team proposed and waiting (`pending`); None: kept here (tests, tools)
    record: Any = field(default=None, repr=False, compare=False)
    clock: Callable[[], float] = field(default=lambda: time.monotonic())  # read when called: one clock in the tests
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
    # answer key -> (speaker, one-line recap, the question it answered)
    answers: dict[str, tuple[str, str, str]] = field(default_factory=dict)
    # §11.5: agents with a raised hand, in the order they raised it; the Advisor gives each the floor in turn
    hands: list[str] = field(default_factory=list)
    # B2 Part B: what each raised hand has to say, and the agent whose answer it responds to (the topic)
    points: dict[str, str] = field(default_factory=dict)
    point_topic: str = ""
    # B2b-fix item 3: the point of a hand that came down unsaid, until the owner asks for it ("Victor had a point")
    unsaid: dict[str, str] = field(default_factory=dict)
    # §11.6, §11.13: the agenda waits for the owner's answer before the options ("concur" | "continue"), for this run
    waiting: tuple[str, str] | None = None
    # §11.10: when the current one-to-one began (during a meeting), and the agents she will not ask about again
    agent_since: float | None = None
    moderated: set[str] = field(default_factory=set)
    one_to_one_s: float = ONE_TO_ONE_S
    time_box_s: float = 0.0  # §2: 0 is by depth (TIME_BOX_S); dev only otherwise (VOICE_TIME_BOX_S)
    # §11.11: "Thank you, everyone." is on its way (lines before it may still be said), then total silence
    hush_pending: bool = False
    hushed: bool = False
    # §11.15: the agreed team (agent types, in seat order) and who of it is seated now. Empty: no meeting at the table
    team: list[str] = field(default_factory=list)
    roster: list[str] = field(default_factory=list)
    # F169 (fix round 10): the table while the memo is written after the close: the agreed team and the Memo Writer
    memo_table: list[str] | None = None
    # F169 (fix round 11): the roster of the last meeting at the table (the agreed team and members the owner added)
    last_roster: list[str] = field(default_factory=list)
    # B1f item 1: the owner's own floor moves, (time.monotonic(), to whom), the last 20
    moves: list[tuple[float, str]] = field(default_factory=list)
    # B4-fix3 F26: the agent he chose himself (its face tapped, its name said) and has not left. His questions are for
    # that agent, also when the agenda gave the floor back to her in between (its seat still reads "Talking to Priya").
    chosen: str | None = None

    # ------------------------------------------------------------------------------------------------ B1f item 1
    def owner_moved(self, to: str | None) -> None:
        """The owner's own move of the floor (a face tapped, an agent or the Advisor named, a new question put to
        someone): an answer to her earlier question is dropped only when she moved on to someone else since."""
        # perf_counter, not monotonic: on Windows monotonic ticks every ~16 ms, so a tap right after the run
        # started read as the same instant and was not counted (CI, B1f)
        self.moves = [*self.moves[-19:], (time.perf_counter(), to or HOST)]
        self.chosen = to if to and to != HOST else None

    def moved_on(self, agent: str | None, since: float) -> bool:
        """Did the owner move on to someone other than `agent` after `since` (time.perf_counter)? The app's own resets
        (an agenda resuming, a hand-over that timed out) never count: an answer is never dropped because the floor is
        None."""
        return any(t > since and who != agent for t, who in self.moves)

    # ------------------------------------------------------------------------------------------------ transitions
    def talk_to(self, agent: str, *, handed: bool = False) -> None:
        """ "I want to speak to X" / tap X: AGENT(x). A new "speak to Y" switches to Y at once."""
        if self.state is FloorState.CLOSED:
            self.state = FloorState.ADVISOR  # a new one-to-one after the meeting closed: the table is open again
            self.memo_table = None
        if self.agent != agent:
            self.one_to_one = 0
        if self.agent != agent or self.state is not FloorState.AGENT:
            self.agent_since = self.clock() if self.in_meeting or self.meeting else None
        self.state, self.agent, self.handed = FloorState.AGENT, agent, handed
        if self.pending is not None and not handed:
            self.pending.paused = True  # newest request wins: a talk request pauses a pending proposal

    def back(self) -> None:
        """ "Back to the Advisor", her name, a command or a decision: the floor returns to her."""
        self.agent, self.handed, self.one_to_one, self.agent_since = None, False, 0, None
        if self.state is FloorState.AGENT:
            self.state = FloorState.ROUND if self.meeting else FloorState.ADVISOR

    def propose(self, question: str, run_id: str | None = None, *, accepted: bool = False) -> None:
        """A decision proposed to the owner. A new decision replaces a pending one."""
        self.pending = Pending(question, run_id, accepted=accepted)
        self.memo_table = None
        if self.state is FloorState.CLOSED:
            self.state = FloorState.ADVISOR

    def agreed(self) -> None:
        """A clear yes: the team runs, and this is the meeting's one approval (§9)."""
        self.pending = None
        self.approved = True

    def open_round(
        self, run_id: str, objective: str = "", depth: str = "quick", roster: list[str] | None = None
    ) -> None:
        """The boardroom opens on an agreed decision: ROUND, the Advisor gives the turns."""
        if roster is not None:
            self.seat_team(roster)
        self.meeting, self.objective, self.depth = run_id, objective or self.objective, depth or "quick"
        self.state, self.agent, self.handed, self.chosen = FloorState.ROUND, None, False, None
        self.round_started = self.clock()
        self.memo_table = None
        self.time_offered = self.keep_going = False
        self.closing_asked = None
        self.one_to_one = 0
        self.said, self.answers = [], {}  # "covered earlier" counts within one meeting: a new one reports afresh
        self.hands, self.waiting, self.agent_since, self.moderated = [], None, None, set()
        self.points, self.point_topic, self.unsaid = {}, "", {}
        self.hush_pending = self.hushed = False

    def closing(self) -> None:
        self.state, self.agent, self.handed, self.closing_asked = FloorState.CLOSING, None, False, None
        self.chosen = None

    def closed(self) -> None:
        """The agents leave the table; no agent speaks again until a new meeting."""
        self.state, self.agent, self.handed, self.chosen = FloorState.CLOSED, None, False, None
        self.meeting, self.pending, self.closing_asked = None, None, None
        self.approved = False
        self.hands, self.waiting, self.agent_since = [], None, None
        self.points, self.point_topic, self.unsaid = {}, "", {}
        if self.roster:
            self.last_roster = list(self.roster)  # F169: who was at the table, for a memo asked for after the close
        self.team, self.roster = [], []  # §11.15: on close the team leaves the table

    # ------------------------------------------------------------------------------------------- §11.15 roster
    def seat_team(self, team: list[str]) -> None:
        """The agreed team takes its seats (agreement, or a kept meeting continued)."""
        seated = [a for a in dict.fromkeys(team) if a and a != HOST]
        self.team, self.roster = list(seated), list(seated)
        self.memo_table = None

    def add_member(self, agent: str) -> bool:
        """The owner adds a member: it joins the table (and the team). False: already seated, or no meeting."""
        if not self.team or agent == HOST or agent in self.roster:
            return False
        self.roster.append(agent)
        if agent not in self.team:
            self.team.append(agent)
        return True

    def remove_member(self, agent: str) -> bool:
        """The owner removes a member: it leaves the table (it can be brought back). False: not seated."""
        if agent not in self.roster:
            return False
        self.roster.remove(agent)
        self.chosen = None if self.chosen == agent else self.chosen
        if self.agent == agent and self.state is FloorState.AGENT:
            self.back()
        return True

    def restore(self) -> list[str]:
        """ "Bring the others back": every agreed member missing from the table sits down again, in seat order, with no
        re-introductions. Returns the members who came back."""
        missing = [a for a in self.team if a not in self.roster]
        self.roster = [a for a in self.team if a in self.roster or a in missing]
        return missing

    def seats(self) -> list[str] | None:
        """Who sits at the table besides the Advisor: the roster while a meeting is at the table, None outside one (the
        boardroom then shows the full roster). Never derived from whoever is speaking. F169: while the memo is written
        after the close, the agreed team and the Memo Writer (never every agent in the catalogue)."""
        if self.memo_table is not None and (not self.team or self.state is FloorState.CLOSED):
            return list(self.memo_table)
        if not self.team or self.state is FloorState.CLOSED:
            return None  # (a meeting whose members were all dropped still has a table: an empty one)
        return list(self.roster)

    # ------------------------------------------------------------------------------------------- §11 extensions
    def raise_hand(self, agent: str) -> None:
        """§11.5: an agent raises a hand to respond to a finding (✋ on its face). Once per agent until served."""
        if self.in_meeting and agent != HOST and agent not in self.hands:
            self.hands.append(agent)

    def give_hand(self, agent: str) -> None:
        """The Advisor gives a raised hand the floor ("Devil's Advocate, you had a point?"): its hand comes down."""
        if agent in self.hands:
            self.hands.remove(agent)
        self.points.pop(agent, None)
        self.unsaid.pop(agent, None)

    def hand_down_unsaid(self, agent: str) -> None:
        """B2b-fix item 3: a hand that was never given in time comes down, and its point is kept for the owner's "Victor
        had a point"."""
        point = self.points.get(agent, "")
        if agent in self.hands:
            self.hands.remove(agent)
        self.points.pop(agent, None)
        if point:
            self.unsaid = {agent: point}

    def raise_point(self, agent: str, point: str, topic: str) -> bool:
        """B2 Part B (founder rule): in the discussion, an agent at the table with something to add (it disagrees,
        corrects a figure, has a related finding, or the team's work gave it something to report) raises a hand (✋ on
        its seat) and waits. It never takes the floor: the Advisor gives it, or the owner says "go ahead <name>".
        B4-fix6 D2: the hands are a queue, one per agent, in the order they went up."""
        if agent == HOST or agent in self.points or not point.strip():
            return False
        if agent not in self.hands:
            self.hands.append(agent)
        self.points[agent] = point.strip()
        self.point_topic = topic
        return True

    def hand_back(self, agent: str, point: str) -> None:
        """B4-fix6 D2: the owner spoke before this agent's point was heard: its hand is up again, first in the queue."""
        self.hands = [agent, *(a for a in self.hands if a != agent)]
        self.points[agent] = point

    def lower_hands(self) -> list[str]:
        """B2 Part B: the topic moved on: the discussion's raised hands (those with a point) come down, unsaid. A hand
        raised in the agenda's findings round (§11.5) waits for the agenda. Returns the hands that came down."""
        was = [a for a in self.hands if a in self.points]
        if was:
            self.unsaid = {a: self.points[a] for a in was}  # B2b-fix item 3: "Victor had a point" still gets it
        self.hands = [a for a in self.hands if a not in self.points]
        self.points, self.point_topic = {}, ""
        return was

    def tap(self, agent: str) -> None:
        """§11.5: the owner's choice always wins. Tapping a face, even while hands are raised, gives that agent the
        floor; the raised hands wait (the Advisor serves them when the agenda resumes)."""
        self.talk_to(agent)

    def wait_for_owner(self, run_id: str, kind: str) -> None:
        """§11.6 "Do you agree with the findings…?" / §11.13 "Shall we pick up from the options?": the agenda waits."""
        self.waiting = (run_id, kind)

    def owner_answered(self) -> tuple[str, str] | None:
        """The owner answered: what the agenda was waiting for (and it no longer waits)."""
        waiting, self.waiting = self.waiting, None
        return waiting

    def moderation_due(self, others: list[str]) -> bool:
        """§11.10: a one-to-one of about two minutes while `others` still have findings ready: the Advisor steps in
        once per agent ("Carry on" means she never asks again about that agent in this meeting)."""
        agent = self.talking_to
        if not others or agent is None or agent in self.moderated or self.agent_since is None or not self.meeting:
            return False
        if self.clock() - self.agent_since < self.one_to_one_s:
            return False
        self.moderated.add(agent)
        return True

    def thanks_coming(self) -> None:
        """§11.11: the closing ends on "Thank you, everyone."; after it is said, total silence."""
        self.hush_pending = True

    def wake(self) -> None:
        """The owner starts something new: the silence after the meeting ends."""
        self.hush_pending = self.hushed = False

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

    def holder_state(self) -> str:
        """The floor state as the transcript writes it: "AGENT(devils_advocate)", "ROUND", "CLOSING"…"""
        return f"AGENT({self.agent})" if self.state is FloorState.AGENT and self.agent else self.state.name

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
        box = self.time_box_s or TIME_BOX_S.get(self.depth, TIME_BOX_S["quick"])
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
    def may_say(self, speaker: str, line: str) -> bool:
        """Would `guard` let this line of a script through (without saying it)?"""
        repeated = bool(self.said) and _key(self.said[-1][1]) == _key(line)
        return bool(line.strip()) and self.may_speak(speaker) and not self.hushed and not repeated

    def guard(
        self, speaker: str, line: str, *, answer: bool = False, question: str = "", asked: bool = False
    ) -> str | None:
        """§5 "nothing ever loops": the line to say, or None to say nothing.

        The same line is never spoken twice in a row. An answer that would repeat an earlier answer word-for-word, to
        the same question asked again, is replaced by "I covered that earlier: <one-line recap>". B1c item 4: an
        answer to a NEW question (`question`, the owner's words it answers) is never "covered earlier": it is said as
        the answer. CLOSED: agents say nothing."""
        if not line.strip() or not self.may_speak(speaker) or self.hushed:
            return None
        if self.hush_pending and THANKS in line:
            self.hush_pending, self.hushed = False, True  # this line is the last until the owner starts again
        if asked:
            # B3-fix2 item 16 (15 Dec: "I covered that earlier." / silence to "George, please repeat."): a line he asked
            # to hear again, from the record, is said as asked
            self.said.append((speaker, line))
            del self.said[:-50]
            return line
        key = _key(line)
        earlier = self.answers.get(key) if answer and len(key) > 30 else None
        # B1c item 4: the same agent answering a new question in the same words (never another agent's line again)
        new_question = earlier is not None and earlier[0] == speaker and self._new_question(earlier, question)
        if key == _key(NOTHING_MORE) and self.said and self.said[-1][0] != speaker and _key(self.said[-1][1]) == key:
            # B1e: another agent's "Nothing new from me…" just said: this agent's own (never dropped as a repeat,
            # which was silence once no hand-over line stood between them, nor that agent's line word for word)
            self.said.append((speaker, NOTHING_EITHER))
            del self.said[:-50]
            return NOTHING_EITHER
        if self.said and _key(self.said[-1][1]) == key and not new_question:
            other = self.said[-1][0] != speaker and speaker != "advisor"
            if not other or (len(key.split()) > 8 and earlier is None):
                return None
            if earlier is None:
                # B4b hardening: a second face tapped ("Yes, I'm here. Go ahead." again, in another voice) was silence
                line = f"{_title(speaker)} here. {re.split(r'(?<=[.!?]) +', line.strip())[-1]}"
        if answer and len(key) > 30:
            if earlier is not None and earlier[0] not in (speaker, "advisor") and earlier[1] != NOTHING_MORE:
                # B1d: another agent's answer in the same words is never "I covered that earlier" (this agent never
                # said it): it agrees, naming whose answer it was
                line = AGREE.format(name=_title(earlier[0]), recap=earlier[1])
                if self.said and _key(self.said[-1][1]) == _key(line):
                    return None
            elif earlier is not None and not new_question:
                unsaid = [x for x in NOTHING_AGAIN if (speaker, x) not in self.said]
                line = covered(earlier[1], (unsaid or NOTHING_AGAIN)[0] if earlier[0] == speaker else NOTHING_EITHER)
                if self.said and _key(self.said[-1][1]) == _key(line):
                    line = NOTHING_MORE  # asked again straight after: still an answer, never the same line twice
                    if _key(self.said[-1][1]) == _key(line):
                        return None
            elif earlier is None:
                self.answers[key] = (speaker, recap(line), _key(question))
        self.said.append((speaker, line))
        del self.said[:-50]
        return line

    @staticmethod
    def _new_question(earlier: tuple[str, str, str], question: str) -> bool:
        """B1c item 4: is `question` another question than the one the earlier answer was given to?"""
        return bool(question.strip()) and bool(earlier[2]) and _key(question) != earlier[2]

    def asked_again(self, line: str, question: str = "") -> str:
        """F178: the same question asked again of the agent with the floor, answered word for word as the line just
        said: it is still answered ("I covered that earlier: …"), never silence. (A line delivered twice is not asked
        again.) B1c item 4: a NEW question (`question`) whose answer happens to be the same words is answered with
        them, never with "covered earlier"."""
        key = _key(line)
        if not (self.said and _key(self.said[-1][1]) == key) or len(key) <= 30:
            return line
        earlier = self.answers.get(key)
        if earlier is not None and earlier[0] == self.said[-1][0] and self._new_question(earlier, question):
            return line
        return covered(earlier[1], NOTHING_MORE) if earlier is not None else NOTHING_MORE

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
            "hands": list(self.hands),
            "waiting": self.waiting[1] if self.waiting else None,
            "seats": self.seats(),
        }


def _pending_get(self: Floor) -> Pending | None:
    record = self.__dict__.get("record")
    return record.pending if record is not None else self.__dict__.get("_pending")


def _pending_set(self: Floor, value: Pending | None) -> None:
    record = self.__dict__.get("record")
    if record is not None:
        record.pending = value
    else:
        self.__dict__["_pending"] = value


# B1b (part 3): the team proposed and waiting for the owner's yes lives in the situation record (`Situation.pending`)
Floor.pending = property(_pending_get, _pending_set)  # type: ignore[assignment,method-assign]
