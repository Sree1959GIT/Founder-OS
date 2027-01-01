"""B4b hardening B2: long simulated meetings, listened to the way the founder listens.

`play(seed)` holds one randomised meeting (12 to 18 of the founder's own moves: questions, the whole team, somebody
cutting in, mute and unmute, Home and back, a new subject, closing) against fake models that take their time. A
listener follows every event the page would get and writes down each rule that is broken, with the time and the moves
before it.

The clock is made up (`VirtualLoop`): waiting costs no time and the speed of the computer changes nothing, so a meeting
of five minutes is played in seconds and a seed always gives the same meeting.
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import re
import selectors
import time
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.conversation.floor_back import hands_over
from app.voice.cast import first_name

HOST = "advisor"
SILENCE_S = 3.0  # the founder's rule of 31 December
TICK_S = 0.1
CENTS = re.compile(r"\d\.\d{2}\b")
HUM = re.compile(r"(?i)\b(?:hm+|uh+m*|erm*)\b")
MUSIC = re.compile(r"(?i)\b(?:music|piano)\b")
CFO = "Should we hire a part-time CFO?"
DUBAI = "Should we open an office in Dubai?"
POP_UP = "Can we do a pop-up store at a trade fair in Dubai?"


# --- a clock of its own ----------------------------------------------------------------------------------------------
class _Skipping(selectors.DefaultSelector):  # type: ignore[misc, valid-type]
    """Instead of waiting, moves the loop's clock on; it really waits only for work on another thread."""

    loop: VirtualLoop

    def select(self, timeout: float | None = None) -> Any:
        events = super().select(0)
        if events or (timeout is not None and timeout <= 0):
            return events
        if self.loop.threads or timeout is None:
            return super().select(0.02)
        self.loop.now += timeout
        return events


class VirtualLoop(asyncio.SelectorEventLoop):
    def __init__(self) -> None:
        self.now, self.threads = 1_000.0, 0
        selector = _Skipping()
        selector.loop = self
        super().__init__(selector)

    def time(self) -> float:
        return self.now

    def run_in_executor(self, executor: Any, func: Any, *args: Any) -> Any:
        self.threads += 1
        future = super().run_in_executor(executor, func, *args)
        future.add_done_callback(self._thread_done)
        return future

    def _thread_done(self, _future: Any) -> None:
        self.threads -= 1


def run_virtual(make: Callable[[], Coroutine[Any, Any, Any]], monkeypatch: Any) -> Any:
    loop = VirtualLoop()
    monkeypatch.setattr(time, "monotonic", loop.time)
    monkeypatch.setattr(time, "perf_counter", loop.time)
    try:
        return loop.run_until_complete(make())
    finally:
        left = asyncio.all_tasks(loop)  # a team still at work when the meeting is over
        for task in left:
            task.cancel()
        if left:
            loop.run_until_complete(asyncio.gather(*left, return_exceptions=True))
        monkeypatch.undo()
        loop.run_until_complete(loop.shutdown_default_executor())
        loop.close()


# --- what the founder hears and sees ---------------------------------------------------------------------------------
@dataclass
class Heard:
    start: float
    end: float
    who: str
    text: str


@dataclass
class Listener:
    """Takes every event the page gets and keeps what is heard and shown, and what was wrong."""

    clock: Callable[[], float]
    faults: list[str] = field(default_factory=list)
    lines: list[Heard] = field(default_factory=list)
    trace: list[str] = field(default_factory=list)
    messages: list[dict[str, Any]] = field(default_factory=list)
    music: bool = False
    music_from: float = 0.0
    place: str = "home"
    selected: str = HOST
    meeting: str | None = None
    quiet_since: float = 0.0
    told: float = -1.0
    session: Any = None

    def note(self, words: str) -> None:
        self.trace.append(f"{self.clock() - 1000:7.1f}  {words}")

    def fault(self, what: str) -> None:
        self.faults.append(f"{what}\n    " + "\n    ".join(self.trace[-14:]))

    async def send(self, message: dict[str, Any] | bytes) -> None:
        now = self.clock()
        if isinstance(message, bytes):
            line = self.lines[-1]
            line.end = max(line.end, now) + len(message) / 2 / 24_000
            return
        self.messages.append(message)
        kind = message.get("type")
        if kind == "say":
            self._say(message, now)
        elif kind == "interrupt":
            for line in self.lines:
                line.end = min(line.end, now)
        elif kind == "go_to":
            self.place = "boardroom"
        elif kind == "music":
            self._music(bool(message["on"]), now, str(message.get("reason")))
        elif isinstance(message.get("outcome"), dict):
            if message["outcome"].get("go_to") == "boardroom":  # the page moves there with her
                self.place = "boardroom"
            if "text" in message and (message["text"] or message["outcome"].get("open_meeting")):
                self._outcome(message["outcome"])
            else:  # a face tapped, the room left: the answer of a button names no table
                self.selected = str(message["outcome"].get("selected") or self.selected)
        elif kind == "meeting":
            self.selected = str(message.get("selected") or self.selected)
            self._opened(message.get("run_id"), message.get("charter") or {})

    def _say(self, message: dict[str, Any], now: float) -> None:
        who, text = str(message.get("speaker") or HOST), str(message["text"])
        start = now + float(message.get("starts_in_ms") or 0) / 1000
        self.note(f"{who}: {text}" + (f" [{message['kind']}]" if message.get("kind") else ""))
        if self.lines and self.lines[-1].end > start + 0.05:
            self.fault(f"two speakers at once: {self.lines[-1].who} and {who}")
        self._in_turn(who, text, str(message.get("kind") or ""))
        self.lines.append(Heard(start, start, who, text))
        spoken = self.session.tts.spoken[-1] if self.session.tts.spoken else ""  # a report's words on screen are exact
        if CENTS.search(spoken):
            self.fault(f"cents were said: {spoken}")
        if self.table and text.startswith("Our objective: ") and self.question.rstrip("?") not in text:
            self.fault(f"another discussion's objective in the meeting on {self.question!r}: {text}")
        if HUM.search(text):
            self.fault(f"{who} hummed: {text}")
        if MUSIC.search(text) and self.place == "home":
            self.fault(f"music announced on Home: {text}")
        if self.question == CFO and re.search(r"11[ ,]?(?:423|thousand|k\b)|(?i:hire 1 as asked)", text):
            self.fault(f"the full-time price for a part-time hire: {text}")

    asked_one: str = ""  # the agent he has just asked by name; "": nobody in particular, or it has answered
    gave_to: str = ""  # the agent she has just given the floor

    def _in_turn(self, who: str, text: str, kind: str) -> None:
        """B4-fix6 D2 and F46: the one he asks by name answers first; a raised hand speaks only when given the floor."""
        if kind in ("hand_point", "hand_report") and self.gave_to != who:
            self.fault(f"{who} spoke out of turn: {text}")
        if kind == "hand_give":
            named = [a for a in self.session.manager.session(self.session.session_id).floor.seats() or [] if a != HOST]
            first = {a: first_name(a) for a in named}
            self.gave_to = next((a for a, n in first.items() if n and n in text), "")
        elif who != HOST:
            self.gave_to = ""
        if self.asked_one and who == self.asked_one:
            self.asked_one = ""
        elif self.asked_one and who != HOST:
            self.fault(f"{who} answered a question to {self.asked_one}: {text}")
            self.asked_one = ""

    def _music(self, on: bool, now: float, reason: str) -> None:
        self.note(f"piano {'on' if on else 'off'} ({reason})")
        self.music, self.music_from = on, now
        if on and self.lines and self.lines[-1].end > now + 0.05:
            self.fault(f"the piano started over {self.lines[-1].who}")
        if on and self.place == "home":
            self.fault("the piano plays on Home")

    @property
    def question(self) -> str:
        return self.table.get("question", "") if self.meeting else ""

    table: dict[str, str] = field(default_factory=dict)

    def _outcome(self, outcome: dict[str, Any]) -> None:
        self.selected = str(outcome.get("selected") or self.selected)
        table = outcome.get("open_meeting")
        self.table = table if isinstance(table, dict) else {}
        self._opened(self.table.get("run_id"), self.table)
        self.check_table()

    def _opened(self, run_id: str | None, table: dict[str, Any]) -> None:
        before, self.meeting = self.meeting, run_id
        if run_id and run_id != before:
            self.note(f"-- the meeting opens: {table.get('topic') or table.get('question') or table.get('objective')}")
            if self.selected != HOST:
                self.fault(f"{self.selected} is still selected in a new meeting")

    # --- the rules that hold at every moment ---
    def check_table(self) -> None:
        manager, state = self.session.manager, self.session.manager.session(self.session.session_id)
        threads = manager.threads.all()
        titles = [t.title.lower() for t in threads]
        live = [re.sub(r"\s*\(\d+\)$", "", t.title).lower() for t in threads if t.status not in ("decided", "dropped")]
        if len(titles) != len(set(titles)) or len(live) != len(set(live)):
            self.fault(f"two threads with one title: {[(t.title, t.status) for t in threads]}")
        if not self.meeting or not self.table:
            return
        if state.agreeing.get(str(self.table["run_id"])):
            return  # he has just agreed this team: its discussion opens with the team's start, a moment later
        thread, run = manager.thread_of(state), manager.orchestrator.runs.get(self.meeting)
        if thread is not None and thread.question and self.table["question"] != thread.question:
            self.fault(f"the table shows {self.table['question']!r}, the discussion is {thread.question!r}")
        frame = getattr(getattr(run, "result", None), "decision_frame", None)
        if frame is not None and self.table["question"] == CFO:
            names = " ".join(o.name for o in frame.options)
            if "Dubai" in names or "part-time" not in names.lower():
                self.fault(f"options of another meeting: {names}")

    def tick(self) -> None:
        """Every tenth of a second: who is heard now, how long it has been quiet, what the piano does."""
        now = self.clock()
        speaking = [x for x in self.lines[-6:] if x.start <= now < x.end - 0.01]
        if len(speaking) > 1:
            self.fault(f"two speaking tags: {', '.join(x.who for x in speaking)}")
        if speaking and self.music:
            self.fault(f"the piano plays while {speaking[0].who} speaks")
        if self.music and now - self.music_from > 20 and self.told != self.music_from:
            self.told = self.music_from
            self.fault("the piano plays for 20 s and nothing is coming")
        his_turn = bool(self.lines) and hands_over(self.lines[-1].text) and not self.owner_waits()
        state = self.session.manager.session(self.session.session_id)
        floor = state.floor
        his_turn = his_turn or state.paused  # "Of course. I'll be here when you're ready."
        live = (
            self.meeting
            and self.place == "boardroom"
            and floor.in_meeting
            and floor.state.value not in ("closing", "closed")
        )
        coming = bool(self.lines) and self.lines[-1].start > now
        if speaking or self.music or not live or his_turn or floor.hushed or self.stopped:
            self.quiet_since = now
        elif now - self.quiet_since > SILENCE_S + 2 * TICK_S and self.told != self.quiet_since and not coming:
            self.told = self.quiet_since
            self.note(f"... silence (state {floor.state.value})")
            self.fault(f"more than {SILENCE_S:.0f} s of silence in a live meeting")

    asked_at: float = -1.0
    stopped: bool = False

    def owner_waits(self) -> bool:
        """He has spoken since the last line that was heard, so the quiet is not his."""
        return self.asked_at > self.lines[-1].start


# --- models that take their time -------------------------------------------------------------------------------------
def _slow_provider(rng: random.Random) -> Any:
    from app.llm.fake import FakeProvider
    from tests.test_meeting_golden import responder

    class Slow(FakeProvider):
        async def _complete(self, messages: Any, tools: Any, json_schema: Any) -> Any:
            agent = "You are the " in str(messages[0].content) if messages else False
            await asyncio.sleep(rng.choice((0.3, 0.8, 1.5, 4.0, 9.0)) if agent else rng.choice((0.2, 0.6, 1.2, 2.8)))
            return await super()._complete(messages, tools, json_schema)

    return Slow(default=responder)


def _router(rng: random.Random) -> Any:
    from app.conversation.intent import IntentRouter
    from app.llm.fake import FakeProvider
    from tests.test_fix_round11 import _owner_turn

    def answer(messages: Any, _tools: Any, _schema: Any) -> str:
        said = _owner_turn(messages)
        out: dict[str, Any] = {"action": "chat", "reply": "It depends on what it costs, and on who looks after it."}
        if said.lower().startswith(("should we", "can we")):
            out = {"action": "new_decision", "decision": said, "reply": ""}
        elif rng.random() < 0.15:
            out = {"action": "clarify", "reply": "Sorry, I didn't quite catch that. Say it again?"}
        return json.dumps({**out, "confidence": 0.95})

    class Slow(FakeProvider):
        async def _complete(self, messages: Any, tools: Any, json_schema: Any) -> Any:
            await asyncio.sleep(rng.choice((0.3, 0.7, 1.1, 2.4, 3.6)))
            return await super()._complete(messages, tools, json_schema)

    return IntentRouter(lambda: Slow(default=answer), timeout_s=5.0)


# --- one meeting -----------------------------------------------------------------------------------------------------
IN_MEETING = (
    "George, can we afford it?", "Victor, what's your take?", "Meera, what do you think?", "What are the options?",
    "I would like to hear more from the team", "I need to hear from the people", "Do we have a recruitment manager?",
    "I want to talk to Priya", "Is Arjun around?", "Arjun, any tax issue with that?", "What's our burn?", "Yes", "No",
    "I agree", "Go on", "What about a contractor for three months?", "Who is Priya?", "Okay", "Hello Meera",
    "I want to speak to Market Scout with others present", "Let me think", "George, please repeat.",
)  # fmt: skip
ON_HOME = ("What's our current runway?", "Mira, do you have a recruitment manager?", "What did we decide last week?",
           "Is Arjun around?", "I have been thinking about our prices")  # fmt: skip


class Meeting:
    def __init__(self, session: Any, ear: Listener, rng: random.Random) -> None:
        self.session, self.ear, self.rng = session, ear, rng
        self.moves = 0

    async def wait(self, seconds: float) -> None:
        await asyncio.sleep(seconds)

    async def quiet(self, limit_s: float = 90.0) -> None:
        """Until she has asked him something or nothing has been said for a while: he lets them finish."""
        for _ in range(int(limit_s / 0.2)):
            await asyncio.sleep(0.2)
            last = self.ear.lines[-1] if self.ear.lines else None
            if last and not self.ear.owner_waits() and self.ear.clock() - last.end > 1.2 and not self.session.music_on:
                return

    async def do(self, message: dict[str, Any], words: str = "") -> None:
        self.ear.note(f"HE: {words or message}")
        same_face = message.get("type") == "talk_to" and message.get("agent") == self.ear.selected
        if message.get("type") not in ("mute", "left_boardroom") and not same_face:  # these ask for nothing
            self.ear.asked_at, self.ear.stopped = self.ear.clock(), message.get("type") == "hush"
            self.ear.quiet_since = self.ear.clock()
        if message.get("type") == "left_boardroom":
            self.ear.place = "home"
        await self.session.control(message)

    async def say(self, words: str, *, lets_finish: bool = True) -> None:
        self.moves += 1
        seats = self.session.manager.session(self.session.session_id).floor.seats() or []
        named = next((a for a in seats if a != HOST and words.startswith(f"{first_name(a)},")), "")
        self.ear.asked_one, self.ear.gave_to = named if self.ear.meeting else "", ""
        await self.do({"type": "text", "text": words}, words)
        if lets_finish:
            mark = self.ear.clock()
            await self.wait(0.6)
            await self.quiet()
            if words.endswith("?") and not any(x.start >= mark - 0.1 for x in self.ear.lines):
                self.ear.fault(f"no answer to {words!r}")

    async def enter(self) -> None:
        """The page follows her into the boardroom, as the browser does."""
        if self.ear.place == "home" and self.ear.meeting:
            self.ear.place = "boardroom"
            await self.session.control({"type": "greet", "place": "boardroom", "hour": 15, "sound": False})

    async def open(self) -> None:
        """A decision of his, or one kept open, all the way to the boardroom."""
        manager = self.session.manager
        threads = [t for t in manager.threads.all() if t.status not in ("decided", "dropped")]
        threads.sort(key=lambda t: t.title)  # (the store sorts by the real time of day)
        if threads and self.rng.random() < 0.3:
            thread = self.rng.choice(threads)
            self.moves += 1
            await self.do({"type": "open_thread", "id": thread.id}, f"[card: {thread.title}]")
            await self.wait(0.6)
            await self.quiet()
            return
        await self.say(self.rng.choice((CFO, CFO, CFO, DUBAI, POP_UP)))
        for _ in range(4):  # he answers what she asks, as he does
            asks = self.ear.lines[-1].text.lower() if self.ear.lines else ""
            if self.ear.meeting or "?" not in asks:
                return
            if "or fewer" in asks:
                await self.say("That's fine")
            elif "is this new" in asks:
                await self.say(self.rng.choice(("Pick that.", "Yes", "It's something new")))
            else:
                await self.say("Yes")

    async def step(self) -> None:
        rng, ear = self.rng, self.ear
        await self.enter()
        if not ear.meeting:
            if rng.random() < 0.3:
                await self.say(rng.choice(ON_HOME))
            else:
                await self.open()
            return
        what = rng.random()
        if what < 0.50:
            await self.say(rng.choice(IN_MEETING))
        elif what < 0.62:  # he cuts in
            await self.say(rng.choice(IN_MEETING), lets_finish=False)
            await self.wait(rng.choice((0.4, 1.0, 2.5, 5.0)))
            await self.say(rng.choice(IN_MEETING))
        elif what < 0.70:
            seat = rng.choice(self.session.manager.session(self.session.session_id).floor.seats() or [HOST])
            self.moves += 1
            await self.do({"type": "talk_to", "agent": seat}, f"[taps {seat}]")
            await self.quiet()
        elif what < 0.78:
            self.moves += 1
            await self.do({"type": "mute", "muted": True}, "[mutes]")
            await self.wait(rng.choice((2.0, 8.0)))
            await self.do({"type": "mute", "muted": False}, "[unmutes]")
        elif what < 0.84:
            await self.wait(rng.choice((6.0, 25.0)))  # he only listens
        elif what < 0.90:
            self.moves += 1
            await self.do({"type": "left_boardroom"}, "[goes Home]")
            await self.session.control({"type": "greet", "place": "home", "hour": 15, "sound": False})
            await self.wait(rng.choice((1.0, 5.0)))
        elif what < 0.94:
            await self.say(POP_UP)
            await self.say("This is something which came up to my mind now")
            await self.say(rng.choice(("Take that up", "No", "Later")))
        else:
            await self.say("Close the meeting")
            await self.say(rng.choice(("Keep it open for later", "Write the memo")))


async def meeting(seed: int, finance: Any, folder: Path) -> Listener:
    from app.conversation.floor_back import FLOOR_BACK_S
    from app.conversation.threads import MeetingRef, ThreadStore
    from app.voice.boardroom import DECIDE_ASK  # noqa: F401  (the meeting's own words are loaded)
    from tests.test_meeting_golden import golden

    rng = random.Random(seed)
    clock = asyncio.get_running_loop().time
    session, _wire, manager, _voices = golden(finance, provider=_slow_provider(rng), floor_back_s=FLOOR_BACK_S)
    ear = Listener(clock, session=session, quiet_since=clock())
    session.send = ear.send
    session.clock = manager.clock = clock
    manager.converse, manager.router = True, _router(rng)
    manager.orchestrator.approval_timeout_s = 600.0
    session.tts.ms_per_word = 330.0  # a voice, not a tone
    manager.threads = ThreadStore(folder)
    old = manager.threads.create(DUBAI, ["financial_analyst", "librarian", "market_scout"])
    old.title, old.status, old.meetings = "Dubai office (3)", "kept", [MeetingRef(run_id="run_before", ended="kept")]
    manager.threads.save(old, retitle=True)
    await session.start()

    async def ticking() -> None:
        while True:
            await asyncio.sleep(TICK_S)
            ear.tick()

    ticker = asyncio.create_task(ticking())
    try:
        him = Meeting(session, ear, rng)
        await him.open()
        wanted = rng.randint(12, 18)
        while him.moves < wanted:
            await him.step()
        await asyncio.sleep(5)
        if ticker.done():
            ticker.result()
    finally:
        ticker.cancel()
        await session.close()
    if keep := os.environ.get("MEETING_TRACE"):  # a folder: the whole meeting, to look into a fault
        Path(keep, f"{seed}.txt").write_text("\n".join(ear.trace), encoding="utf-8")
    return ear


def play(seed: int, finance: Any, folder: Path, monkeypatch: Any) -> Listener:
    return run_virtual(lambda: meeting(seed, finance, folder), monkeypatch)
