"""Your own sentences since B4a, typed to FounderOS on your own model. Run it before any voice test.

    python scripts/replay_meetings.py                    on Strata (start it first); about half an hour
    python scripts/replay_meetings.py --part priya       one part: home, pickup, priya, arjun, popup, team, close or
                                                         basic-mode (this one needs no Strata)
    python scripts/replay_meetings.py --fake             with fake models, for the tests (says nothing about yours)

It starts a FounderOS of its own beside yours, with its own folder: your discussions, memos and vault are not touched.
It reads .env as FounderOS does (the Strata model and address), uses no cloud model, and prints no key. It loads no
voice models, so it takes no graphics memory from yours. If your FounderOS is open (run.bat), the graphics memory it
holds is written down at the start and at the end.

For every sentence: who answered, how long until the first word of the answer (a holding line such as "One moment" is
not the answer: its time is shown apart), PASS or FAIL and why. Then data/replay/<time>/report.md
(short: paste it). Exit code: 0 all passed, 1 something failed, 2 it could not run (Strata is not there).
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import itertools
import json
import re
import sys
import time
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
from meeting_sim import ROOT, WORKSPACE, Backend, local_env, wait_for_strata

HOST = "advisor"
FIRST = {
    "advisor": "Meera", "financial_analyst": "George", "market_scout": "Leo", "librarian": "Emma",
    "people_ops": "Priya", "revenue_customer": "Ravi", "regulatory_tax": "Arjun", "prioritiser": "Sarah",
    "perspective_lens": "Isabel", "devils_advocate": "Victor", "memo_writer": "Alice",
}  # fmt: skip
CENTS = re.compile(r"\d\.\d{2}\b")
MUSIC = re.compile(r"\b(?:music|piano)\b", re.I)
GO_ON = re.compile(r"(?i)\b(?:should|shall) (?:we|i) (?:continue|go on|keep going)\b")
CONCUR = r"Do you agree with the findings|Would you like to decide|Shall we start there|Shall we pick up"
# her offer of the team, in her words or as the model puts them
OPENS = (
    r"(?i)anyone else|or fewer|(?:add|bring in|leave out|drop) (?:anyone|someone|anybody|or)|"
    r"does that (?:team|work|sound)"
)
ASKS_NEW = r"(?i)is this (?:something )?new|new question|finish the current one"
NOT_HEARD = r"(?i)didn't quite catch|say (?:it|that) again|didn't get that"
OUT_RATE = 24_000  # samples a second of the sound the app sends
RAW = re.compile(
    r"(?i)sorry, i didn't follow|let's go to the boardroom\?|hire 1 as asked|"
    r"(?:contractor|agency|outside)[^.;]*no new cost|found that i(?:'d| don't| ha)\w*|runway 0\.00"
)
HUM = re.compile(r"(?i)\b(?:hm+|hmm+|uh+m*|erm*)\b")
NOBODY = "http://127.0.0.1:9/v1"  # basic mode: an address where no model answers
MIN_LINE_S = 30.0  # the least time every sentence gets for its real answer
QUIET_S = 20.0  # answered, and then this long with no sound and no piano: nothing more is coming
SELECTED = "selected"  # the one he is talking to (founder answer 3): the seat selected as he speaks, else Meera
OPTIONS = r"(?i)part-time CFO|options"
NOT_PRICED = r"(?i)not priced|days (?:a|per) week|monthly fee"  # the part-time CFO has no price until he gives one
AFFORDED = r"(?i)\byes,|\bwe can afford|\byou can afford|3 thousand|three thousand"  # (that is the Dubai pilot's)
# her question when a discussion with the same subject is open: "Yes" to it picks that discussion up
PICK_UP = re.compile(r"(?i)\bpick (?:it|that|this|.{3,40}) (?:back )?up\b.*\?|\bsomething new\?|\bis this new\?")
DUBAI = r"Dubai office(?! \()"  # one discussion, so no number after it (B4-fix7 F52)
PICKED_UP = r"Back to |Welcome back"


@dataclass
class Line:
    at: float
    who: str
    text: str
    turn: str | None = None  # the sentence of his it answers, as the app numbers them
    kind: str = ""  # "hand_give", "hand_point", "hand_report", "hand_reply": the round of raised hands (B4-fix6 D2)


@dataclass
class Step:
    say: str
    who: str = ""  # who must answer first, and nobody but her or him; "" = not looked at
    must: str = ""  # a pattern that must be heard
    never: str = ""  # a pattern that must not be heard
    until: str = ""  # wait for this line (a meeting takes a while); else for the answer and a quiet moment
    stays: bool = False  # the meeting at the table is still the same one
    new_threads: int = 0  # how many discussions this may add
    others: bool = False  # others may speak after the answer (a meeting goes on)
    all_seats: bool = False  # everyone at the table speaks, then Meera
    selected: str = ""  # whom the bar shows as selected afterwards ("advisor": no seat)
    card: bool = False  # not said: he goes Home and presses this discussion's card
    question: bool = True  # False: the answer has no question in it (basic mode)
    limit: float = 90.0


CFO = [
    Step("Should we hire a part-time CFO?", HOST, must="(?i)part-time CFO|pick (?:it|that) up"),
    Step("Yes", HOST, until=OPENS),
    Step("That's fine", HOST, until=CONCUR, new_threads=1, others=True, limit=420.0),
]
PARK = [
    Step("Close the meeting", HOST, until=r"(?i)memo|keep (?:it|this) open", never="leave it there", others=True),
    Step("Keep it open for later", HOST, others=True),
]
PARTS: dict[str, list[Step]] = {
    "home": [
        Step("Mira, do you have a recruitment manager?", HOST, must=r"(?i)recruitment manager", never=r"\bMira\b"),
        Step("Is Arjun around?", HOST, must="Arjun", never=r"(?i)don't have (?:anyone|an? \w+ named)|already here"),
        Step("No", HOST),
        Step("What's our burn?", HOST, must=r"\d"),
        Step("This is something which came up to my mind now", HOST, never=r"(?i)runs locally|" + NOT_HEARD[4:]),
        Step("Can the team look at a CFO option?", HOST, never=r"(?i)whether to can"),
    ],
    "pickup": [
        Step("Should we open an office in Dubai?", HOST, must=DUBAI),
        Step("Yeah, three backup", HOST, must="Back to " + DUBAI, never=NOT_HEARD, others=True, limit=240.0),
        *PARK,
        Step("Should we open an office in Dubai?", HOST, must=DUBAI),
        Step("Pick that.", HOST, must="Back to " + DUBAI, never=NOT_HEARD, others=True, limit=240.0),
        *PARK,
    ],
    "priya": [
        *CFO,
        Step("I want to talk to Priya", others=True),
        Step("Do we have a recruitment manager?", "people_ops", never=ASKS_NEW, stays=True),
        Step("Park it and start this one. I'm asking Priya", "people_ops", never=ASKS_NEW, stays=True),
        Step("Do you have a recruitment manager?", "people_ops", never=ASKS_NEW, stays=True),
        Step("Meera, what do you think?", HOST, never=ASKS_NEW + "|(?i:pick (?:it|that) up)", stays=True),
        Step("Who is Priya?", HOST, must="Priya", never=r"(?i)not sure who|not one of", stays=True),
        Step("I want to talk to Priya", others=True, selected="people_ops"),
        Step("Hire a part-time CFO", SELECTED, never=ASKS_NEW, stays=True, selected="people_ops"),
        Step("What are the options?", SELECTED, must=OPTIONS, stays=True, selected="people_ops"),
        Step("Hire a part-time CFO", HOST, card=True, selected=HOST, stays=True),
        Step("What are the options?", SELECTED, must=OPTIONS, stays=True, others=True, selected=HOST),
        *PARK,
    ],
    "arjun": [
        Step("Continue the part-time CFO discussion", HOST, until=CONCUR + "|Back to", others=True, limit=240.0),
        Step("Victor, what's your take?", "devils_advocate", stays=True),
        Step("Can we get Arjun in?", stays=True, must="Arjun|Regulatory", others=True),
        Step("Arjun, any tax issue with a part-time CFO?", "regulatory_tax", stays=True),
        Step("Meera, what are the options?", HOST, never=r"Hire 1 as asked|\ba full-time CFO", stays=True, others=True),
        *PARK,
    ],
    "popup": [
        Step("Continue the part-time CFO discussion", HOST, until=CONCUR + "|Back to", others=True, limit=240.0),
        Step("Can we do a pop-up store at a trade fair in Dubai?", HOST, must="new question"),
        Step("This is something which came up to my mind now", HOST, must="pop-up", never=NOT_HEARD + "|park Dubai"),
        Step("Take that up", HOST, never=NOT_HEARD, until=OPENS),
        Step("That's fine", HOST, until=CONCUR, new_threads=1, others=True, limit=420.0),
        *PARK,
    ],
    "team": [
        Step("Continue the part-time CFO discussion", HOST, until=CONCUR + "|Back to", others=True, limit=240.0),
        Step("I want to talk to Priya", others=True),
        Step("I would like to hear more from the team", stays=True, all_seats=True, selected=HOST),
        Step("I need to hear from the people", stays=True, all_seats=True),
        Step("I want to speak to Market Scout with others present", stays=True, must="Market Scout|Leo", others=True),
        Step("What do we know about the market?", "market_scout", stays=True),
        Step("Get me Devil's Advocate into this meeting", stays=True, must="Devil's Advocate|Victor", others=True),
        Step("Can we get more people in this boardroom", HOST, never=NOT_HEARD, stays=True),
        *PARK,
    ],
    "close": [
        Step("Continue the part-time CFO discussion", HOST, until=CONCUR + "|Back to", others=True, limit=240.0),
        Step("George, can we afford it?", "financial_analyst", must=NOT_PRICED, never=AFFORDED, stays=True),
        Step("Close the meeting", HOST, until=r"(?i)write the memo", must=r"(?i)CFO|option", never="leave it there"),
        Step("Keep it open", HOST),
        Step("Can you restart the discussion on hiring a part-time CFO?", HOST, never="meeting again", until=OPENS),
        Step("No", HOST),
    ],
    "basic-mode": [
        Step("Meera, are you there?", HOST, question=False),
        Step("What's our burn?", HOST, must=r"\d", question=False),
        Step("What's our current runway?", HOST, must="month", question=False),
        Step("What do we decide last week?", HOST, question=False),
        Step("Should we raise prices by 10%?", HOST, must=r"10%", new_threads=1, question=False),
    ],
}  # fmt: skip


@dataclass
class Row:
    part: str
    say: str
    who: str = ""
    first_ms: float | None = None  # the first word of any line, a holding line too
    answer_ms: float | None = None  # the first word of the real answer
    said: str = ""
    faults: list[str] = field(default_factory=list)


class Player:
    """One conversation over the voice socket, typed, as the text box in the boardroom does it."""

    def __init__(self, base: str, settle: float) -> None:
        self.base, self.settle = base, settle
        self.lines: list[Line] = []
        self.meeting: str | None = None
        self.opened = False  # a discussion opened since his last sentence: its own "turn" comes after it (F28)
        self.outcomes = 0
        self.last = 0.0
        self.music_on_home = False
        self.selected, self.seats = HOST, list[str]()
        self.piano_on = False
        self.awaits, self.mine, self.mark = False, "", 0  # his sentence on its way; its number; the lines before it
        self.asked_to_pick = self.picked = False  # "pick that up, or something new?" stands; he said yes to it
        self.no_card = False

    def take(self, raw: str | bytes) -> None:
        now = time.perf_counter()
        if isinstance(raw, bytes):  # sound: the line is over when it has been played, as in the room
            self.last = max(self.last, now) + len(raw) / 2 / OUT_RATE
            return
        msg = json.loads(raw)
        kind = msg.get("type")
        if kind == "say" and str(msg.get("text") or "").strip():
            starts = now + float(msg.get("starts_in_ms") or 0) / 1000
            who, kind_said = str(msg.get("speaker") or HOST), str(msg.get("kind") or "")
            self.lines.append(Line(starts, who, str(msg["text"]), msg.get("turn"), kind_said))
            self.last = max(self.last, starts)
        elif kind == "heard" and self.awaits:
            # what was said before the app had his sentence, or is numbered as an earlier one's, answers that one
            self.awaits, self.mine, self.mark = False, str(msg.get("id") or ""), len(self.lines)
            self.opened = False
        elif kind == "turn" and isinstance(msg.get("outcome"), dict):
            self.outcomes += 1
            table = msg["outcome"].get("open_meeting")
            over = msg["outcome"].get("meeting") in ("closed", "kept")
            if isinstance(table, dict):
                self.meeting = table.get("run_id")
            elif over or not self.opened:
                self.meeting = None
            self.selected = str(msg["outcome"].get("selected") or self.selected)
            self.seats = [str(x) for x in msg["outcome"].get("seats") or []]
        elif kind == "meeting":  # the discussion opens (or is picked up): it is at the table from here on
            self.meeting, self.opened = str(msg.get("run_id") or "") or self.meeting, True
        elif kind == "music":
            self.piano_on = msg.get("on") is True
            self.music_on_home = self.music_on_home or (self.piano_on and self.meeting is None)

    def replies(self) -> list[Line]:
        """What has been said since his last sentence, without the late lines that answer an earlier one."""
        return [x for x in self.lines[self.mark :] if not self.mine or x.turn in (None, self.mine)]

    def threads(self) -> list[dict[str, Any]]:
        return list(httpx.get(f"{self.base}/api/threads", timeout=20).json()["threads"])

    def titles(self) -> list[str]:
        return [str(t["title"]) for t in self.threads()]

    async def send(self, ws: Any, step: Step) -> None:
        if not step.card:
            await ws.send(json.dumps({"type": "text", "text": step.say}))
            return
        await ws.send(json.dumps({"type": "left_boardroom"}))
        await asyncio.sleep(0.5)
        found = [t for t in await asyncio.to_thread(self.threads) if str(t["title"]).lower() == step.say.lower()]
        self.no_card = not found
        if found:
            await ws.send(json.dumps({"type": "open_thread", "id": found[0]["id"]}))

    async def play(self, ws: Any, part: str, step: Step, limit: float) -> Row:
        row = Row(part, step.say)
        titles, table, turns = await asyncio.to_thread(self.titles), self.meeting, self.outcomes
        step = self.expected(step)
        self.awaits, self.mine, self.mark = True, "", len(self.lines)
        self.music_on_home = self.no_card = False
        sent = time.perf_counter()
        self.last = sent
        await self.send(ws, step)
        found = timed_out = False
        while not self.no_card:
            if timed_out := time.perf_counter() - sent >= limit:
                break
            await asyncio.sleep(0.1)
            heard = self.replies()
            found = any(re.search(step.until, x.text) for x in heard) if step.until else self.answered(step, heard)
            quiet = time.perf_counter() - self.last
            if found and self.outcomes > turns and quiet > self.settle:
                break
            real = [x for x in heard if not holding(x.text)]
            if real and self.outcomes > turns and not self.piano_on and quiet > max(QUIET_S, self.settle):
                break  # answered in other words: nothing more is coming
        heard = self.replies()
        after = await asyncio.to_thread(self.titles)
        self.judge(row, step, heard, found, sent, timed_out)
        self.asked_to_pick = any(x.who == HOST and PICK_UP.search(x.text) for x in heard)
        if self.no_card:
            row.faults = [f"no card {step.say!r} on Home ({', '.join(after) or 'none'})"]
        if step.selected and self.selected != step.selected:
            row.faults.append(f"{FIRST.get(self.selected, self.selected)} is selected")
        if step.stays and self.meeting != table:
            row.faults.append("the meeting was left")
        if len(after) > len(titles) + step.new_threads:
            row.faults.append(f"a new discussion was made: {', '.join(t for t in after if t not in titles)}")
        keys = [re.sub(r"\W+", " ", re.sub(r"\s*\(\d+\)$", "", t)).strip().lower() for t in after]
        if len(keys) != len(set(keys)):
            row.faults.append(f"two discussions with one title: {', '.join(after)}")
        return row

    def expected(self, step: Step) -> Step:
        """What is right here and now: the seat he has selected answers, and "Yes" to "pick that up, or something new?"
        picks it up, so the line after it is a follow-up on that discussion and opens nothing."""
        if step.who == SELECTED:
            step = replace(step, who=HOST if step.card else self.selected)
        picks = self.asked_to_pick and re.match(r"(?i)yes\b", step.say) is not None
        if picks:
            self.picked = True
            return replace(step, until=PICKED_UP, others=True, limit=max(step.limit, 240.0))
        if self.picked:
            self.picked = False
            return replace(step, until="", must="", new_threads=0, others=True)
        return step

    def answered(self, step: Step, heard: list[Line]) -> bool:
        real = [x for x in heard if not holding(x.text)]
        if step.all_seats:
            return bool(real) and real[-1].who == HOST and set(self.seats) <= {x.who for x in real}
        return any(x.who == step.who for x in real) if step.who else bool(real)

    def judge(self, row: Row, step: Step, heard: list[Line], found: bool, sent: float, timed_out: bool = False) -> None:
        if heard:
            row.first_ms = (heard[0].at - sent) * 1000
        real = [x for x in heard if not holding(x.text) and not is_floor_line(x.text)]
        # a line the app numbers as the answer to this sentence, before one that only came after it
        reply = next((x for x in real if self.mine and x.turn == self.mine), real[0] if real else None)
        if reply is not None:
            row.answer_ms = (reply.at - sent) * 1000
        if len([x for x in heard if holding(x.text) and not JOINS.search(x.text) and not goes_on(x.text)]) > 1:
            row.faults.append("more than one waiting line")
        row.who = FIRST.get(real[0].who, real[0].who) if real else "nobody"
        row.said = real[0].text if real else ""
        said = "\n".join(x.text for x in heard)
        silent = [FIRST.get(x, x) for x in self.seats if x not in {r.who for r in real}]
        if not real:
            row.faults.append("no answer in time")
        elif not found:
            row.faults.append(
                "she did not get there in time"
                if step.until and timed_out
                else "wrong words"
                if step.until
                else f"not everyone spoke ({', '.join(silent)})"
                if step.all_seats
                else "the one asked did not answer"
            )
        if step.who and real and real[0].who != step.who:
            row.faults.append(f"expected {FIRST.get(step.who, step.who)}")
        elif step.who and not step.others and any(x.who != step.who for x in real if not in_the_round(x)):
            others = {FIRST.get(x.who, x.who) for x in real if x.who != step.who and not in_the_round(x)}
            row.faults.append(f"{', '.join(sorted(others))} spoke too")
        for before, x in itertools.pairwise([Line(0, "", ""), *real]):
            if x.kind in ("hand_point", "hand_report") and before.kind != "hand_give":
                row.faults.append(f"{FIRST.get(x.who, x.who)} spoke out of turn")
        if step.who and real and in_the_round(real[0]):
            row.faults.append("a raised hand came before the answer")
        if step.must and not re.search(step.must, said) and "wrong words" not in row.faults:
            row.faults.append("wrong words")
        if step.never and (bad := re.search(step.never, said)):
            row.faults.append(f'said "{bad[0]}"')
        if cents := CENTS.search(said):
            row.faults.append(f"cents were said ({cents[0]})")
        if raw := RAW.search(said):
            row.faults.append(f'said "{raw[0]}"')
        if any(scored(x.text) for x in heard):
            row.faults.append("an internal score was said")
        if any(HUM.search(x.text) for x in heard):
            row.faults.append("hummed")
        if not step.question and any("?" in x.text for x in real):
            row.faults.append("asked a question in basic mode")
        words = [
            re.sub(r"\W+", " ", x.text.lower()).strip() for x in real if len(x.text) > 30 and not MUSIC.search(x.text)
        ]
        if len(words) != len(set(words)):
            row.faults.append("a line was said twice")
        if GO_ON.search(said):
            row.faults.append("asked whether to continue")
        if len([x for x in heard if MUSIC.search(x.text)]) > 1 or self.music_on_home:
            row.faults.append("music at the wrong moment")


JOINS = re.compile(r"is joining us\.$|has joined\.$|^Everything runs locally")


def holding(line: str) -> bool:
    """No answer yet: "One moment.", somebody joins, her one line per visit about where the model runs."""
    from app.conversation.floor_back import is_waiting_line
    from app.conversation.manager import is_hold

    return is_hold(line) or is_waiting_line(line) or bool(JOINS.search(line))


def goes_on(line: str) -> bool:
    """B4-fix7 D1: where no piano plays, a long wait goes on with "I'm still with you.": right, never over 3 s quiet."""
    from app.conversation.floor_back import is_still_line

    return is_still_line(line)


def scored(line: str) -> bool:
    """B4-fix6 F47: a score, a confidence or an id of the app's own in a line he hears."""
    from app.conversation.gate import no_scores

    return any(no_scores(part) != part for part in re.split(r"(?<=[.!?])\s+", line))


def in_the_round(line: Line) -> bool:
    """B4-fix6 D2: after the answer she gives the floor to each raised hand in turn, and answers it: right, and no
    answer to him."""
    return line.kind.startswith("hand_")


def is_floor_line(line: str) -> bool:
    """Meera takes the empty floor back after an agent's answer: right, and no answer to him."""
    from app.conversation.floor_back import is_floor_line as hers

    return hers(line)


FAKE_PLAN_S = 4.0  # B4-fix7 F51: planning a team takes his model longer than he waits before he says "Yes"


def fake_strata() -> Any:
    """For --fake: a small Strata on this computer whose understanding is as poor as on 31 December: every question is a
    new decision, "park" keeps the meeting, all the rest is unclear; and which plans as slowly as his (2 January)."""
    from tests.fake_strata import FakeStrata

    class SlowToPlan(FakeStrata):
        def _wait(self, body: dict[str, Any]) -> float:
            return FAKE_PLAN_S if "agent_type" in json.dumps(body["messages"]) else super()._wait(body)

    def reply(body: dict[str, Any]) -> str:
        words = str(body["messages"][-1]["content"])
        if "## The owner just said\n" not in words:
            return "It depends on two things: what it costs each month, and who will look after it."
        said = words.split("## The owner just said\n", 1)[1].split("\n\nReturn the JSON", 1)[0].strip()
        out: dict[str, Any] = {"action": "clarify", "reply": "Sorry, I didn't quite catch that. Say it again?"}
        if said.endswith("?"):
            out = {"action": "new_decision", "decision": said, "reply": ""}
        elif said.lower().startswith("that's fine"):
            out = {"action": "agree_team", "reply": ""}
        elif "park" in said.lower():
            out = {"action": "memo_or_keep_open", "memo": "keep", "reply": ""}
        return json.dumps({**out, "confidence": 0.95})

    return SlowToPlan(reply=reply, schema=False).__enter__()


def seed_dubai(data_dir: Path) -> None:
    """The discussion that was open on 31 December: "Dubai office (3)" (there is no other, so Home says "Dubai office",
    B4-fix7 F52)."""
    from app.conversation.threads import MeetingRef, ThreadStore

    store = ThreadStore(data_dir / WORKSPACE / "threads")
    thread = store.create("Should we open an office in Dubai?", ["financial_analyst", "librarian", "market_scout"])
    thread.title, thread.status = "Dubai office (3)", "kept"
    thread.meetings = [MeetingRef(run_id="run_before", ended="kept")]
    thread.stands = "the team leaned towards a travel-led pilot"
    thread.open_items = ["the costs are assumptions to confirm"]
    store.save(thread, retitle=True)


def graphics(app_url: str) -> dict[str, Any] | None:
    """What the open FounderOS holds on the card, or None when it is not open."""
    with contextlib.suppress(httpx.HTTPError, ValueError):
        found = httpx.get(f"{app_url.rstrip('/')}/api/voice/gpu", timeout=10, trust_env=False)
        if found.status_code == 200:
            return dict(found.json())
    return None


def graphics_line(when: str, view: dict[str, Any] | None) -> str:
    if view is None:
        return f"Graphics memory at the {when}: your FounderOS is not open, so not measured."

    def gb(key: str) -> str:
        value = view.get(key)
        return "?" if value is None else f"{float(value):.2f} GB"

    return f"Graphics memory at the {when}: FounderOS {gb('process_gb')}, card {gb('used_gb')} of {gb('total_gb')}."


async def play_all(base: str, parts: list[str], settle: float, limit: float, show: Any) -> list[Row]:
    import websockets  # uvicorn[standard] installs it

    rows: list[Row] = []
    for part in parts:
        player = Player(base, settle)
        async with websockets.connect(f"ws{base[4:]}/ws/voice?mode=ptt", max_size=None) as ws:

            async def listen(ws: Any = ws, player: Player = player) -> None:
                async for raw in ws:
                    player.take(raw)

            reader = asyncio.create_task(listen())
            await asyncio.sleep(0.5)
            for step in PARTS[part]:
                if reader.done():
                    break
                row = await player.play(ws, part, step, max(MIN_LINE_S, min(step.limit, limit)))
                rows.append(row)
                show(table_line(row))
            reader.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await reader
    return rows


def table_line(row: Row) -> str:
    result = "PASS" if not row.faults else "FAIL: " + "; ".join(row.faults)
    return f"{row.say[:50]:<50}  {row.who:<8}  {_ms(row.first_ms):>7}  {_ms(row.answer_ms):>7}  {result}"


def _ms(value: float | None) -> str:
    return "-" if value is None else f"{value:.0f}"


def write_report(out: Path, model: str, rows: list[Row], memory: list[str]) -> Path:
    failed = [r for r in rows if r.faults]
    times = sorted(r.answer_ms for r in rows if r.answer_ms is not None)
    lines = [
        f"# Meeting replay, {datetime.now().astimezone():%d %b %Y %H:%M}",
        "",
        f"Model: {model}. {len(rows) - len(failed)} of {len(rows)} sentences passed.",
        *(
            [f"First word of the answer: {times[len(times) // 2]:.0f} ms in the middle, {times[-1]:.0f} ms at most."]
            if times
            else []
        ),
        *memory,
        "",
        "| Part | Sentence | Who answered | First sound (ms) | First word of the answer (ms) | Result |",
        "|---|---|---|---:|---:|---|",
    ]
    for r in rows:
        result = "PASS" if not r.faults else "**FAIL**: " + "; ".join(r.faults).replace("|", "/")
        lines.append(f"| {r.part} | {r.say} | {r.who} | {_ms(r.first_ms)} | {_ms(r.answer_ms)} | {result} |")
    if failed:
        lines += ["", "## What was said in the ones that failed", ""]
        lines += [f'- "{r.say}" -> {r.who}: {r.said or "nothing"}' for r in failed]
    path = out / "report.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    one = "one part (arjun, popup, team and close first hold the CFO meeting)"
    parser.add_argument("--part", "--only", dest="only", choices=[*PARTS, "all"], default="all", help=one)
    parser.add_argument("--app", default="http://127.0.0.1:8000", help="your open FounderOS, for its graphics memory")
    parser.add_argument("--fake", action="store_true", help="fake models (for the tests)")
    parser.add_argument("--out", type=Path, help="output folder (default: data/replay/<time>)")
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        with contextlib.suppress(AttributeError, ValueError):
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    sys.path.insert(0, str(ROOT / "backend"))
    from loguru import logger

    from app.config import Settings

    logger.remove()  # the app's own log goes to backend.log
    out: Path = args.out or ROOT / "data" / "replay" / f"{datetime.now():%Y%m%d-%H%M%S}"
    if (out / "data").exists():
        parser.error(f"{out} holds an earlier replay: give another folder")
    out.mkdir(parents=True, exist_ok=True)
    parts = [args.only] if args.only != "all" else [p for p in PARTS if p != "cfo"]
    if args.only in ("arjun", "popup", "team", "close"):
        PARTS["cfo"] = [*CFO, *PARK]  # the discussion they continue
        parts.insert(0, "cfo")
    seed_dubai(out / "data")
    strata = fake_strata() if args.fake else None
    model = "fake models" if args.fake else f"Strata, {Settings().local_llm_model}"

    def show(line: str) -> None:
        print(line, flush=True)

    print(f"Starting a FounderOS of its own ({model}). Your discussions are not touched.", flush=True)
    settle, limit = (0.8, 30.0) if args.fake else (2.5, 420.0)
    rows: list[Row] = []
    memory: list[str] = []

    def held(parts: list[str], basic: bool) -> None:
        """These parts, on a FounderOS of their own. `basic`: with no chat model there (basic mode)."""
        local = local_env("strata", url=NOBODY if basic else strata.url if strata else "")
        folder = out / ("data-basic" if basic else "data")
        backend = Backend(folder, out / f"backend{'-basic' if basic else ''}.log", fake=False, approval="always",
                          local=local)  # fmt: skip
        try:
            backend.start()
            if not basic:
                print(f"Strata: {wait_for_strata(backend.base)}", flush=True)
            httpx.put(f"{backend.base}/api/profile", json={"first_name": "Sreedhar"}, timeout=10).raise_for_status()
            if not memory:
                memory.append(graphics_line("start", graphics(args.app)))
                print(memory[0], flush=True)
                print(f"\n{'Sentence':<50}  {'Answered':<8}  {'1st ms':>7}  {'answer':>7}  Result", flush=True)
            rows.extend(asyncio.run(play_all(backend.base, parts, settle, limit, show)))
        finally:
            backend.stop()

    try:
        if with_model := [p for p in parts if p != "basic-mode"]:
            held(with_model, basic=False)
        if "basic-mode" in parts:
            held(["basic-mode"], basic=True)
        memory.append(graphics_line("end", graphics(args.app)))
    except (SystemExit, RuntimeError, OSError, httpx.HTTPError) as exc:
        print(f"Could not run: {exc}", flush=True)
        return 2
    finally:
        if strata is not None:
            strata.__exit__(None, None, None)
    path = write_report(out, model, rows, memory)
    failed = sum(bool(r.faults) for r in rows)
    print(f"\n{memory[1]}\n{len(rows) - failed} of {len(rows)} passed. Report: {path}", flush=True)
    return 1 if failed or len(rows) < sum(len(PARTS[p]) for p in parts) else 0


if __name__ == "__main__":
    raise SystemExit(main())
