"""B4-fix3: the founder's Windows re-test of 31 Dec 2026, replayed: his own sentences, in order, through the whole turn
pipeline (the voice session, the turn step, the understanding call, the meeting, what is said), with fake models only.

Who answers, what happens to the threads and when music plays are asserted; the model's words are not. The fake
understanding call is the unkind one: it takes every question for a new decision, "park" for keeping the meeting, and
anything else for unclear, as Strata did on 31 Dec. What must hold may not hang on it.

Every test here fails on e2ec105, the build he tested. `scripts/replay_meetings.py` plays the same sentences on his PC,
against his own model.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
import re
from pathlib import Path
from typing import Any

import pytest

from tests.test_m7g2b import finance as finance_fixture

finance = finance_fixture
pytestmark = pytest.mark.asyncio

GEORGE = "financial_analyst"
HOST, PRIYA, ARJUN, VICTOR = "advisor", "people_ops", "regulatory_tax", "devils_advocate"
CENTS = re.compile(r"\d\.\d{2}\b")
HUM = re.compile(r"(?i)\b(?:hm+|uh+m*|erm*)\b")
RAW = re.compile(
    r"(?i)sorry, i didn't follow|(?:ahead|whether) (?:with|to) (?:let's|can the|sorry)|hire 1 as asked|"
    r"(?:contractor|agency|outside)[^.;]*no new cost"
)
CFO = ("Should we hire a part-time CFO?", "Yes", "That's fine")
POP_UP = "Can we do a pop-up store at a trade fair in Dubai?"
LONG_WAIT = "I'll play some light music."


def _unkind_router() -> Any:
    from app.conversation.intent import IntentRouter
    from app.llm.fake import FakeProvider
    from tests.test_fix_round11 import _owner_turn

    def answer(messages: Any, _tools: Any, _schema: Any) -> str:
        said = _owner_turn(messages)
        out: dict[str, Any] = {"action": "clarify", "reply": "Sorry, I didn't quite catch that. Say it again?"}
        if "what do you think" in said:  # 31 Dec: this is how the second "Hire a part time CFO" was made
            out = {"action": "new_decision", "decision": "Should we hire a part time CFO?", "reply": ""}
        elif said.endswith("?"):
            out = {"action": "new_decision", "decision": said, "reply": ""}
        elif said.lower().startswith("that's fine"):
            out = {"action": "agree_team", "reply": ""}
        elif "park" in said.lower():
            out = {"action": "memo_or_keep_open", "memo": "keep", "reply": ""}
        return json.dumps({**out, "confidence": 0.95})

    return IntentRouter(lambda: FakeProvider(default=answer), timeout_s=2.0)


class Replay:
    """One afternoon: "Dubai office (3)" was kept open before."""

    def __init__(self, session: Any, wire: Any, manager: Any) -> None:
        self.session, self.wire, self.manager = session, wire, manager
        self.heard: list[tuple[str, str]] = []

    @property
    def state(self) -> Any:
        return self.manager.session(self.session.session_id)

    @property
    def meeting(self) -> str | None:
        return self.state.floor.meeting if self.state.floor.in_meeting else None

    def titles(self) -> list[str]:
        return [t.title for t in self.manager.threads.all()]

    def status(self, title: str) -> str:
        return next(t.status for t in self.manager.threads.all() if t.title == title)

    async def say(self, *sentences: str, waits_s: float = 0.0) -> list[tuple[str, str]]:
        """The lines said after the last of `sentences`: (speaker, words). What must always hold is checked here."""
        from tests.test_b4b import _say
        from tests.test_fix_round11 import settled
        from tests.test_meeting_golden import says
        from tests.test_voice_round2 import wait_for

        lines: list[tuple[str, str]] = []
        for words in sentences:
            lines = await _say(self.session, self.wire, words)
            if not lines and waits_s:  # a slow model: its first word comes later
                mark = len(says(self.wire))
                await wait_for(lambda at=mark: len(says(self.wire)) > at, waits_s)
                await settled(self.wire, self.session)
                lines = says(self.wire)[mark:]
            self.heard += lines
            assert lines, f"nothing was said after {words!r}"
            self.check(words, lines)
        return lines

    async def press(self, message: dict[str, Any]) -> list[tuple[str, str]]:
        """A button or a card on the screen: the lines said after it."""
        from tests.test_fix_round11 import settled
        from tests.test_meeting_golden import says

        mark = len(says(self.wire))
        await self.session.control(message)
        await asyncio.sleep(0.4)
        await settled(self.wire, self.session)
        return says(self.wire)[mark:]

    def selected(self) -> str | None:
        """The seat the bar shows as selected ("Talking to …"), from the last outcome that says it."""
        said = [m["outcome"].get("selected") for m in self.wire.messages if isinstance(m.get("outcome"), dict)]
        return next((x for x in reversed(said) if x), None)

    async def she_says(self, line: str) -> list[str]:
        """A line her model wrote, on its way to the voice: what is really said."""
        from tests.test_fix_round11 import settled
        from tests.test_meeting_golden import says
        from tests.test_voice_round2 import wait_for

        mark = len(says(self.wire))
        await self.session._say("conversation", line, None, None, keep=True)
        await wait_for(lambda: len(says(self.wire)) > mark, 12)  # after her own question she waits for him first
        await settled(self.wire, self.session)
        return [words for _who, words in says(self.wire)[mark:]]

    async def opened(self, *, before: str | None = None) -> str:
        """The meeting is open (a slow computer can take a moment longer): its run."""
        from tests.test_voice_round2 import wait_for

        await wait_for(lambda: self.meeting not in (None, before), 15)
        return str(self.meeting)

    def check(self, words: str, lines: list[tuple[str, str]]) -> None:
        for who, line in lines:
            assert not CENTS.search(line), f"cents said by {who} after {words!r}: {line}"
            assert not HUM.search(line), f"{who} hummed after {words!r}: {line}"  # F15
            assert not RAW.search(line), f"raw text or a wrong price said by {who} after {words!r}: {line}"  # F20, F24
        spoken = [re.sub(r"\W+", " ", line.lower()).strip() for _who, line in lines]
        assert len(spoken) == len(set(spoken)), f"one line twice after {words!r}: {lines}"  # F12
        subjects = [re.sub(r"\W+", " ", re.sub(r"\s*\(\d+\)$", "", t)).strip().lower() for t in self.titles()]
        assert len(subjects) == len(set(subjects)), f"two threads with one title after {words!r}: {self.titles()}"


@pytest.fixture
async def replay(finance: Any, tmp_path: Path) -> Any:
    from tests.test_b4b import _kept

    session, wire, manager, thread = await _kept(finance, tmp_path)
    manager.converse = True
    manager.orchestrator.approval_timeout_s = 60.0  # (the fixture's 5 s is for other tests: he may think a while)
    thread.title = "Dubai office (3)"
    manager.threads.save(thread, touch=False, retitle=True)
    manager.router = _unkind_router()
    try:
        yield Replay(session, wire, manager)
    finally:
        await session.close()


def answered_by(lines: list[tuple[str, str]]) -> str:
    """Who answered: the first to say anything but her announcement that someone joins."""
    said = [(who, t) for who, t in lines if not re.search(r"is joining us\.|has joined\.$", t)]
    return said[0][0] if said else ""


# --- 2 January: his yes started no team (B4-fix7 F51) ---------------------------------------------------------------
def _priya_part() -> list[Any]:
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
    import replay_meetings

    return replay_meetings.PARTS["priya"]


async def test_2_january_the_whole_priya_part_with_a_planner_slower_than_he_is(replay: Replay) -> None:
    """His sentences in his order; the plan takes longer than he waits before "Yes" (his model that day). On 968a47b
    "Yes" answered nothing, every yes after it was one question behind, and no team ever started."""
    replay.manager.orchestrator.dev_plan_s = 5.0
    steps = _priya_part()
    lines = await replay.say("Should we hire a part-time CFO?")
    assert "deeper look?" in " ".join(t for _w, t in lines), lines  # her offer does not wait for the plan
    lines = await replay.say("Yes", waits_s=12)
    assert not any("deeper look?" in t or "dig into that?" in t for _w, t in lines), lines
    for words in ("That's fine", "Yes", "Okay"):  # said before or after she names the team: never lost
        if replay.meeting:
            break
        await replay.say(words, waits_s=12)
        with contextlib.suppress(AssertionError, TimeoutError):
            await replay.opened()
    cfo = await replay.opened()
    run = replay.manager.orchestrator.runs[cfo]
    assert run.approved and "part-time CFO" in run.message
    for _ in range(300):
        if run.result is not None:
            break
        await asyncio.sleep(0.1)
    thread = next(t for t in replay.manager.threads.all() if t.title == "Hire a part-time CFO")
    assert any(m.found for m in thread.memory.values()), thread
    for step in steps[3:]:
        if step.card:
            lines = await replay.press({"type": "left_boardroom"})
            lines = await replay.press({"type": "open_thread", "id": thread.id})
            assert "Back to" in " ".join(t for _w, t in lines) or replay.meeting == cfo, lines
            continue
        lines = await replay.say(step.say, waits_s=12)
        said = " ".join(t for _w, t in lines)
        if step.who and step.who != "selected":
            assert answered_by(lines) == step.who, (step.say, lines)
        assert not step.never or not re.search(step.never, said), (step.say, lines)
        if step.stays:
            assert replay.meeting == cfo, step.say
    assert replay.meeting is None and thread.status == "kept"
    assert sorted(replay.titles()) == ["Dubai office (3)", "Hire a part-time CFO"]


@pytest.mark.parametrize("yes", ["Yes", "Yes please.", "That's fine", "Ok", "Sure", "Go ahead", "Yes, go ahead."])
async def test_f51_every_yes_to_both_questions_starts_the_team(replay: Replay, yes: str) -> None:
    """Her first question answered before the plan is made, her second one ("Anyone else, or fewer?") after it."""
    replay.manager.orchestrator.dev_plan_s = 2.0
    await replay.manager.turn(replay.session.session_id, "Should we hire a part-time CFO?")
    replay.manager.router.understand = _never_asked  # his yes never hangs on the model
    first = await replay.manager.turn(replay.session.session_id, yes)
    assert first.reply and "?" not in first.reply, first.reply  # "Good. I'll put the right people together for that."
    run = replay.manager.orchestrator.runs[first.run_id]
    for _ in range(100):
        if replay.state.asked is not None and replay.state.asked.kind == "team":
            break
        await asyncio.sleep(0.05)
    assert replay.state.asked.kind == "team"
    second = await replay.manager.turn(replay.session.session_id, yes)
    assert second.go_to == "boardroom" and run.approved, second


async def _never_asked(*_args: Any, **_kw: Any) -> Any:
    raise AssertionError("the model was asked to read his yes")


# --- 1 January: the founder's re-test of B4-fix4, his sentences in his order ------------------------------------------
async def test_1_january_his_re_test_in_order(replay: Replay) -> None:
    """Each answer he got then is named beside it; B4-fix5 (F40 to F44; the parts are in test_b4_fix5.py)."""
    dubai = replay.manager.threads.all()[0].id
    await replay.say(*CFO)
    cfo = await replay.opened()
    lines = await replay.say("George, can we afford it?")  # "Yes, you can afford it. … 3 thousand dollars a month"
    said = " ".join(t for _w, t in lines)
    assert {w for w, _t in lines} == {GEORGE} and "priced" in said and "Yes" not in said, lines
    await replay.say("I want to talk to Priya")
    assert answered_by(await replay.say("Hire a part-time CFO")) == PRIYA  # nobody
    lines = await replay.say("What are the options?")  # "Your question is open-ended - what decision …?"
    assert answered_by(lines) == PRIYA and "three options" in lines[0][1], lines
    lines = await replay.say("Close the meeting")  # "Okay, we'll leave it there."
    assert "leading option" in lines[0][1] and re.search(CLOSE_ASK, lines[0][1]), lines
    await replay.say("Keep it open for later", "Continue the part-time CFO discussion")
    assert replay.meeting == cfo
    lines = await replay.say(POP_UP)  # George: "It depends…"
    assert lines[0][0] == HOST and "new question" in lines[0][1] and "part-time CFO" in lines[0][1], lines
    lines = await replay.say("This is something which came up to my mind now")  # "Okay, I'll park Dubai"
    said = " ".join(t for _w, t in lines)
    assert "pop-up" in said and "Dubai;" not in said and replay.meeting != cfo, lines
    assert replay.status("Hire a part-time CFO") == "kept"
    assert replay.manager.threads.get(dubai).title == "Dubai office (3)"
    assert replay.manager.threads.get(dubai).status == "kept"


# --- F26: Priya, her seat selected -----------------------------------------------------------------------------------
async def test_f26_questions_go_to_priya_while_she_is_selected(replay: Replay) -> None:
    await replay.say(*CFO)
    cfo = await replay.opened()
    await replay.say("I want to talk to Priya")
    for words in (
        "Do we have a recruitment manager?",
        "Park it and start this one. I'm asking Priya",
        "Do you have a recruitment manager?",
    ):
        lines = await replay.say(words)
        assert answered_by(lines) == PRIYA, (words, lines)
        assert replay.meeting == cfo, f"{words!r} left the CFO meeting"
        assert not any("new question" in t or "park" in t.lower() for _w, t in lines), lines
    assert replay.status("Hire a part-time CFO") == "open"
    assert len(replay.titles()) == 2, replay.titles()


async def test_f26_meera_gives_her_own_view_and_knows_who_is_seated(replay: Replay) -> None:
    await replay.say(*CFO)
    cfo = await replay.opened()
    await replay.say("I want to talk to Priya")
    lines = await replay.say("Meera, what do you think?")
    assert answered_by(lines) == HOST and "part-time CFO" in lines[0][1], lines
    assert not any(re.search(r"(?i)pick (?:that|it) up|is this new|new question", t) for _w, t in lines), lines
    assert replay.meeting == cfo and len(replay.titles()) == 2
    lines = await replay.say("Who is Priya?")
    assert answered_by(lines) == HOST, lines
    assert "Priya" in lines[0][1] and "at the table" in lines[0][1] and "hiring" in lines[0][1], lines
    lines = await replay.say("Mira, who is in the meeting?")
    assert answered_by(lines) == HOST and all(n in lines[0][1] for n in ("George", "Emma", "Priya")), lines


async def test_f26_a_line_that_denies_a_seated_agent_is_never_said(replay: Replay) -> None:
    """The model wrote it: "I'm not sure who Priya is, she's not one of the agents in this meeting."."""
    await replay.say(*CFO, "I want to talk to Priya")
    line = "I'm not sure who Priya is, she's not one of the agents in this meeting."
    said = await replay.she_says(line)
    assert said and not any("not sure" in t for t in said) and "at the table" in said[0], said


# --- F22: Victor and Arjun -------------------------------------------------------------------------------------------
async def test_f22_arjun_is_known_joins_and_answers_himself(replay: Replay) -> None:
    await replay.say(*CFO)
    assert answered_by(await replay.say("Victor, what's your take?")) == VICTOR
    lines = await replay.say("Is Arjun around?")
    assert answered_by(lines) == HOST, lines
    assert "Arjun" in lines[0][1] and "tax" in lines[0][1].lower() and "bring Arjun in" in lines[0][1], lines
    assert not re.search(r"(?i)don't have|already here|has the floor", lines[0][1]), lines
    assert ARJUN not in replay.state.floor.seats()
    await replay.say("Can we get Arjun in?")
    assert ARJUN in replay.state.floor.seats()
    lines = await replay.say("Arjun, any tax issue with a part-time CFO?")
    assert {who for who, _t in lines} == {ARJUN}, lines  # that agent and nobody else


async def test_f22_no_raised_hand_is_given_between_his_question_and_the_answer(replay: Replay) -> None:
    """31 Dec: "Arjun, any tax issue …?" got "Okay, Priya's got something to add", while his words were still being
    written down."""
    await replay.say(*CFO, "Can we get Arjun in?")
    session = replay.session
    assert not session._busy()
    session._hearing += 1
    try:
        assert session._busy(), "a raised hand could be given while his question is still being heard"
    finally:
        session._hearing -= 1


async def test_f22_a_point_is_credited_to_the_one_who_made_it(replay: Replay) -> None:
    await replay.say(*CFO, "Victor, what's your take?")
    said = next(t for who, t in replay.heard if who == VICTOR)
    out = await replay.she_says(f"Emma said that {said[0].lower()}{said[1:]}")
    assert out and out[0].startswith("Victor said"), out


# --- F18: the pop-up store, "Take that up", "Yeah, three backup", "Pick that." ---------------------------------------
async def test_f18_the_pop_up_question_becomes_its_own_thread(replay: Replay) -> None:
    await replay.say(*CFO)
    cfo = await replay.opened()
    lines = await replay.say(POP_UP)
    assert answered_by(lines) == HOST and "new question" in lines[0][1], lines
    assert len(lines) == 1, f"the options were read over her own question: {lines}"
    lines = await replay.say("This is something which came up to my mind now")
    said = " ".join(t for _w, t in lines)
    assert "didn't quite catch" not in said and "is this new" not in said, lines
    assert "pop-up store" in said and replay.meeting != cfo, lines
    assert replay.status("Hire a part-time CFO") == "kept"
    lines = await replay.say("Take that up")
    assert "Sorry" not in lines[0][1], lines
    await replay.say("That's fine")
    await replay.opened(before=cfo)
    assert "pop-up" in replay.manager.meeting_record(replay.session.session_id).objective
    assert len(replay.titles()) == 3, replay.titles()


async def test_f18_his_words_pick_the_dubai_thread_up(replay: Replay) -> None:
    for words in ("Take that up", "Yeah, three backup", "Pick that."):
        lines = await replay.say("Should we open an office in Dubai?")
        assert "Dubai office (3)" in lines[0][1] and "is this new" in lines[0][1], (words, lines)
        lines = await replay.say(words)
        assert lines[0][1].startswith("Back to Dubai office (3)"), (words, lines)
        assert replay.titles() == ["Dubai office (3)"] and replay.meeting
        await replay.say("Close the meeting", "Keep it open for later")
        assert replay.meeting is None


async def test_f18_asked_once_at_most(replay: Replay) -> None:
    await replay.say("Should we open an office in Dubai?")
    lines = await replay.say("Our clients there keep asking for it")  # neither word: never asked a second time
    assert not any(re.search(r"is this (?:something )?new", t) for _w, t in lines), lines
    assert replay.titles() == ["Dubai office (3)"]


async def test_f18_meeras_view_makes_no_second_cfo_thread(replay: Replay) -> None:
    await replay.say(*CFO, "I want to talk to Priya", "Meera, what do you think?")
    await replay.say("Close the meeting", "Keep it open for later", "Meera, what do you think?")
    await replay.say("Should we hire a part time CFO?", "It's new.")
    await replay.say("Yes", "That's fine")
    await replay.opened()
    assert sorted(replay.titles()) == ["Dubai office (3)", "Hire a part-time CFO"]


# --- F33: her name as Whisper writes it ------------------------------------------------------------------------------
async def test_f33_mira_on_home(replay: Replay) -> None:
    lines = await replay.say("Mira, do you have a recruitment manager?")
    assert answered_by(lines) == HOST, lines
    assert "recruitment manager" in lines[0][1] and "Priya covers hiring" in lines[0][1], lines
    assert not any("Mira" in t for _w, t in lines) and replay.meeting is None


@pytest.mark.parametrize(
    ("heard", "agent"),
    [("Mira", HOST), ("Meara", HOST), ("Mera", HOST), ("Neera", HOST), ("Nira", HOST), ("Arjan", ARJUN),
     ("Pria", PRIYA), ("Viktor", VICTOR), ("Ema", "librarian"), ("Jorge", "financial_analyst"),
     ("Lio", "market_scout")],
)  # fmt: skip
async def test_f33_every_name_with_its_close_variants(replay: Replay, heard: str, agent: str) -> None:
    from app.voice.cast import first_name

    lines = await replay.say(f"Is {heard} around?")
    known = "I'm here" if agent == HOST else first_name(agent)
    assert known in lines[0][1] and heard not in re.findall(r"\w+", lines[0][1]), lines


# --- F24: money as it is said, and the part-time price ---------------------------------------------------------------
async def test_f24_a_part_time_question_saved_with_the_full_time_price(replay: Replay) -> None:
    """The CFO thread of before 30 Dec held "Hire 1 as asked: $11,423.62 a month"; continued, it was read out."""
    from app.agents.decision_frame import build_frame

    await replay.say(*CFO)
    manager, state = replay.manager, replay.state
    thread = manager.thread_of(state)
    run = manager.orchestrator.runs[replay.meeting]
    await replay.say("Close the meeting", "Keep it open for later")
    full = build_frame("Should we hire a CFO?", manager.orchestrator.ctx_factory(""))
    assert any(o.name == "Hire 1 as asked" for o in full.options)
    saved = manager.threads.get(thread.id)
    saved.result["decision_frame"] = full.model_dump(mode="json")
    saved.stands = "the team leaned towards Hire 1 as asked"
    manager.threads.save(saved, touch=False)
    manager.orchestrator.runs.pop(run.run_id)  # the app was started again
    await replay.say("Continue the part-time CFO discussion")
    lines = await replay.say("Meera, what are the options?")
    said = " ".join(t for _w, t in replay.heard[-6:])
    assert "part-time CFO" in said and "not priced yet" in said, lines
    assert "Hire 1" not in said and "11 thousand" not in said and "11,423" not in said, said


async def test_f24_an_amount_with_cents_is_said_rounded(replay: Replay) -> None:
    await replay.say(*CFO)
    line = "The options. Hire 1 as asked: $11,423.62 a month. That is for a full-time CFO."
    out = await replay.she_says(line)
    said = " ".join(out)
    assert "11 thousand dollars a month" in said and not CENTS.search(said) and "full-time CFO" not in said, out


# --- F32: the meeting that is open is the one on screen and in the agents' heads -------------------------------------
async def test_f32_table_and_context_are_the_open_meetings(replay: Replay) -> None:
    await replay.say("Should we open an office in Dubai?", "Pick that.")
    dubai = await replay.opened()
    await replay.say("Close the meeting", "Keep it open for later")
    await replay.say(*CFO)
    cfo = await replay.opened(before=dubai)
    await replay.say("Victor, what's your take?")
    outcome = [m["outcome"] for m in replay.wire.messages if isinstance(m, dict) and m.get("outcome")][-1]
    table = outcome["open_meeting"]
    assert table["run_id"] == cfo and table["question"] == CFO[0] and "CFO" in table["topic"], table
    victor = [r for r in replay.manager.orchestrator.runs.values() if r.solo == VICTOR][-1]
    told = victor.context.meeting
    assert "part-time CFO" in told and "Dubai office" not in told, told


# --- F27, F28: waits and music ---------------------------------------------------------------------------------------
def _music(wire: Any, start: int = 0) -> list[bool]:
    return [bool(m["on"]) for m in wire.messages[start:] if isinstance(m, dict) and m.get("type") == "music"]


def _slow_agent(replay: Replay, title: str, seconds: float) -> None:
    from tests.test_meeting_golden11 import slow

    slow(replay.manager, title, seconds)


async def test_f28_no_music_line_while_an_agent_answers(replay: Replay, monkeypatch: Any) -> None:
    """Victor thinks for long: his seat says so and the piano may play, but she announces nothing over his turn."""
    import app.voice.session as voice

    monkeypatch.setattr(voice, "WAIT_S", 0.5)
    monkeypatch.setattr(voice, "LONG_S", 0.5, raising=False)
    monkeypatch.setattr(voice, "MUSIC_AFTER_S", 0.2)
    await replay.say(*CFO, "Can we get Victor in?")
    replay.manager.team_seconds.append(60.0)
    _slow_agent(replay, "Devil's Advocate", 4.0)
    at = len(replay.wire.messages)
    lines = await replay.say("Victor, what could go wrong?", waits_s=8.0)
    assert {who for who, _t in lines} == {VICTOR}, lines
    said = [m for m in replay.wire.messages[at:] if isinstance(m, dict) and m.get("type") in ("say", "music")]
    playing = False
    for m in said:
        assert not (m["type"] == "say" and playing), "someone spoke over the piano"
        playing = bool(m.get("on")) if m["type"] == "music" else playing
    assert not playing


async def test_f28_no_music_on_home_without_the_team(replay: Replay, monkeypatch: Any) -> None:
    """A slow answer on Home: a holding line, never the piano and never a line about it."""
    import app.voice.session as voice
    from tests.test_meeting_golden import says
    from tests.test_voice_round2 import wait_for

    monkeypatch.setattr(voice, "WAIT_S", 0.3)
    monkeypatch.setattr(voice, "LONG_S", 0.3, raising=False)
    monkeypatch.setattr(voice, "QUIET_S", 0.3, raising=False)
    monkeypatch.setattr(voice, "MUSIC_AFTER_S", 0.1)
    replay.manager.team_seconds.append(60.0)
    replay.manager.hold_s = 0.3
    understand = replay.manager.router.understand

    async def slowly(*args: Any, **kwargs: Any) -> Any:
        await asyncio.sleep(3.0)
        return await understand(*args, **kwargs)

    replay.manager.router.understand = slowly
    lines = await replay.say("Give me your honest opinion on how last month went")
    assert not any("music" in t or "piano" in t for _w, t in lines), lines
    assert True not in _music(replay.wire), "music on Home with no team at work"

    def hers() -> list[Any]:
        seats = [m for m in replay.wire.messages if isinstance(m, dict) and m.get("type") == "seat"]
        return [m["status"] for m in seats if m["agent"] == HOST]

    await wait_for(lambda: hers() and hers()[-1] is None, 8)
    assert "thinking" in hers()
    assert True not in _music(replay.wire) and not any("music" in t for _w, t in says(replay.wire))


async def test_f27_a_holding_line_is_never_the_same_twice_running(replay: Replay) -> None:
    held = [replay.manager.hold_text(replay.state) for _ in range(8)]
    assert all(a != b for a, b in itertools.pairwise(held)) and len(set(held)) >= 4, held
    assert all(len(x.split()) <= 9 for x in held)


async def test_f27_a_long_wait_is_explained_once_then_music(finance: Any, monkeypatch: Any) -> None:
    """The team is at work for long: why first, then the piano; once; it stops at his first word; never "continue?"."""
    import app.voice.session as voice
    from tests.test_b4_fix1 import _long_work, _order
    from tests.test_voice_round2 import wait_for

    monkeypatch.setattr(voice, "MUSIC_AFTER_S", 0.3)
    session, wire, manager = await _long_work(finance, 9.0)
    manager.team_seconds.extend([60.0] * 5)
    try:
        await wait_for(lambda: session.music_on, 9)
        order = _order(wire)
        told = [x for x in order if x.endswith(LONG_WAIT)]
        assert len(told) == 1 and "my colleagues are working on it" in told[0], order
        assert order[-1] == "on" and order[-2] == told[0], order  # the reason first, nobody speaking
        await session.control({"type": "ptt_start"})
        assert not session.music_on
        await session.control({"type": "ptt_end"})
        await wait_for(lambda: session.music_on, 9)
        await wait_for(lambda: manager._running(manager.sessions[session.session_id]) is None, 15)
        await wait_for(lambda: not session.music_on, 3)
        order = _order(wire)
        assert len([x for x in order if x.endswith(LONG_WAIT)]) == 1, order
        assert not any(re.search(r"(?i)(?:should|shall) (?:we|i) continue", x) for x in order), order
    finally:
        await session.close()


async def test_f28_never_a_continue_question_while_the_team_works(finance: Any) -> None:
    from tests.test_b4_fix1 import _long_work, _order
    from tests.test_voice_round2 import wait_for

    session, wire, _manager = await _long_work(finance, 5.0)
    try:
        at = len(_order(wire))
        line = "This is going to take a while, should we continue?"
        await session._say("conversation", line, None, None, keep=True)
        await wait_for(lambda: any(x not in ("on", "off") for x in _order(wire)[at:]), 5)
        assert not any("should we continue" in x for x in _order(wire)[at:]), _order(wire)[at:]
    finally:
        await session.close()


# === B4-fix4: the evening of 31 December (these fail on 397f619) =====================================================
QWEN_LOCAL = "The whole thing runs locally on our own server, so nothing leaves this computer."


def _qwen_router() -> Any:
    """His own model on the evening of 31 December: it chats. Every line gets a friendly answer of its own, a new
    subject too, and "came up to my mind" got where the model runs."""
    from app.conversation.intent import IntentRouter
    from app.llm.fake import FakeProvider
    from tests.test_fix_round11 import _owner_turn

    def answer(messages: Any, _tools: Any, _schema: Any) -> str:
        said = _owner_turn(messages).lower()
        reply = QWEN_LOCAL if "mind" in said or "idea" in said else "That could work, with the right stand."
        out: dict[str, Any] = {"action": "chat", "reply": reply}
        if said.startswith("that's fine"):
            out = {"action": "agree_team", "reply": ""}
        return json.dumps({**out, "confidence": 0.95})

    return IntentRouter(lambda: FakeProvider(default=answer), timeout_s=2.0)


NEW_SUBJECTS = (
    "This is something which came up to my mind now",
    "I just thought of this",
    "It's a new idea",
    "That's something else",
    "This is a different question",
)


@pytest.mark.parametrize("words", NEW_SUBJECTS)
async def test_f18_a_new_subject_is_a_fixed_rule_whatever_the_model_says(replay: Replay, words: str) -> None:
    await replay.say(*CFO)
    cfo = await replay.opened()
    replay.manager.router = _qwen_router()
    await replay.say(POP_UP)
    from app.conversation.manager import Asked

    # the meeting had been continued from Home: "Shall we start there?" was still open, so the rule stood aside
    replay.state.asked = Asked(kind="open_item", ref="", text="the costs")
    lines = await replay.say(words)
    said = " ".join(t for _w, t in lines)
    assert "runs locally" not in said and "pop-up store" in said, lines
    assert replay.status("Hire a part-time CFO") == "kept" and replay.meeting != cfo
    lines = await replay.say("Take that up")
    assert not any("part-time CFO" in t or "Wait" in t for _w, t in lines), lines
    await replay.say("That's fine")
    await replay.opened(before=cfo)
    assert "pop-up" in replay.manager.meeting_record(replay.session.session_id).objective


@pytest.mark.parametrize("words", NEW_SUBJECTS)
async def test_f18_a_new_subject_on_home_is_a_fixed_rule(replay: Replay, words: str) -> None:
    replay.manager.router = _qwen_router()
    lines = await replay.say(words)
    assert [t for _w, t in lines] == ["Sure. What's on your mind?"], lines


@pytest.mark.parametrize(
    ("words", "new"),
    [
        ("Should we look into something else?", False),
        ("I have a new idea for the pop-up store", False),
        ("It's nothing new", False),
        ("Something else came up to my mind", True),
        ("I just thought of something", True),
        ("Actually, I have a new idea", True),
    ],
)
def test_f18_only_a_line_that_says_it_is_new(words: str, new: bool) -> None:
    from app.conversation.narrow import new_subject

    assert new_subject(words) is new


async def test_f18_take_that_up_is_the_new_subject_not_the_options(replay: Replay) -> None:
    """31 Dec evening: "Take that up" went to the CFO options."""
    await replay.say(*CFO)
    cfo = await replay.opened()
    replay.manager.router = _qwen_router()
    await replay.say(POP_UP)
    replay.state.asked = None
    lines = await replay.say("Take that up")
    assert "pop-up store" in " ".join(t for _w, t in lines) and replay.meeting != cfo, lines
    assert replay.status("Hire a part-time CFO") == "kept"


async def test_f18_a_new_subject_said_with_its_question(replay: Replay) -> None:
    await replay.say(*CFO)
    await replay.opened()
    replay.manager.router = _qwen_router()
    lines = await replay.say("I have a different question. Should we raise our prices by 10%?")
    assert "prices" in " ".join(t for _w, t in lines), lines
    assert replay.status("Hire a part-time CFO") == "kept"


async def test_f36_a_meeting_continued_from_home_has_no_seat_selected(replay: Replay) -> None:
    """The afternoon ended with Priya selected; he went Home and pressed Continue on the CFO card."""
    await replay.say(*CFO)
    await replay.opened()
    await replay.say("I want to talk to Priya", "Do we have a recruitment manager?")
    thread = replay.manager.thread_of(replay.state)
    await replay.session.control({"type": "left_boardroom"})
    lines = await replay.press({"type": "open_thread", "id": thread.id})
    assert lines and {who for who, _t in lines} == {HOST}, lines
    assert replay.selected() == HOST and replay.state.floor.chosen is None and replay.state.floor.talking_to is None
    lines = await replay.say("Hire a part-time CFO")
    assert answered_by(lines) == HOST, lines


async def test_f36_a_new_meeting_has_no_seat_selected(replay: Replay) -> None:
    """Kept open, then Priya alone; then the CFO card on Home."""
    await replay.say(*CFO)
    cfo = await replay.opened()
    await replay.say("Close the meeting", "Keep it open for later")
    await replay.say("I want to talk to Priya", "Do we have a recruitment manager?")
    assert replay.selected() == PRIYA
    await replay.session.control({"type": "left_boardroom"})
    thread = replay.manager.threads.all()[0]
    await replay.press({"type": "open_thread", "id": thread.id})
    assert replay.meeting == cfo
    assert replay.selected() == HOST and replay.state.floor.chosen is None
    assert answered_by(await replay.say("Hire a part-time CFO")) == HOST


HEAR_ALL = (
    "I would like to hear more from the team",
    "I want to hear more from everyone",
    "Can the people tell me more?",
    "What do all of you think?",
    "Let the team speak",
    "Priya, I want to hear from everyone",
)


@pytest.mark.parametrize("words", HEAR_ALL)
async def test_f37_the_team_overrides_the_selected_seat(replay: Replay, words: str) -> None:
    await replay.say(*CFO)
    await replay.opened()
    await replay.say("I want to talk to Priya")
    lines = await replay.say(words)
    speakers = [who for who, _t in lines]
    seated = set(replay.state.floor.seats() or [])
    assert seated and seated <= set(speakers), (seated, lines)
    agents = [who for who in speakers if who != HOST]
    assert len(agents) == len(set(agents)), f"one line each: {lines}"
    assert speakers[-1] == HOST and "part-time CFO" in lines[-1][1], f"she sums up: {lines}"
    assert replay.selected() == HOST


@pytest.mark.parametrize(
    ("words", "everyone"),
    [
        ("I would like to hear from the people", True),
        ("Let's hear the team's views", True),
        ("What are everyone's thoughts?", True),
        ("Can everybody say something?", True),
        ("Let's hear from all of you", True),
        ("Should we hire more people?", False),
        ("What would the team cost us?", False),
        ("Can the team handle more customers?", False),
        ("I want to hear more from Priya", False),
        ("What is the team's take?", True),
        ("Meera, how long will the team take?", False),
        ("When can the team tell me more?", False),
    ],
)
def test_f37_the_words_that_mean_the_whole_team(words: str, everyone: bool) -> None:
    from app.conversation.team_voice import hear_everyone

    assert hear_everyone(words) is everyone


async def test_f38_she_takes_the_floor_back_when_an_agent_has_finished(replay: Replay) -> None:
    from app.conversation.floor_back import is_floor_line
    from tests.test_meeting_golden import says
    from tests.test_voice_round2 import wait_for

    replay.session.config.floor_back_s = 1.0
    await replay.say(*CFO)
    await replay.opened()
    at = len(says(replay.wire))
    await replay.session.control({"type": "text", "text": "George, can we afford it?"})
    await wait_for(lambda: any(is_floor_line(t) for _w, t in says(replay.wire)[at:]), 15)
    lines = says(replay.wire)[at:]
    george = [i for i, (who, _t) in enumerate(lines) if who == "financial_analyst"]
    back = [i for i, (_w, t) in enumerate(lines) if is_floor_line(t)]
    assert george and back == [len(lines) - 1] and lines[back[0]][0] == HOST and back[0] > george[-1], lines
    await asyncio.sleep(2.5)
    assert len(says(replay.wire)) == at + len(lines), "she took it back more than once"


async def test_f39_the_line_names_its_speaker_and_one_tag(replay: Replay) -> None:
    """The server's side: every line says who speaks (the seat's tag is drawn from it: b4fix4.test.tsx)."""
    await replay.say(*CFO)
    await replay.opened()
    at = len(replay.wire.messages)
    await replay.say("Priya, who would they report to?", "George, can we afford it?")
    tagged = [m["speaker"] for m in replay.wire.messages[at:] if m.get("type") == "say"]
    assert PRIYA in tagged and "financial_analyst" in tagged


CLOSE_ASK = r"(?i)shall i write the memo, or keep (?:it|this) open"


async def test_f40_close_sums_up_and_asks_for_the_memo(replay: Replay) -> None:
    """31 Dec evening: the meeting had been left and picked up again, then he talked to agents: "Close the meeting" got
    only "Okay, we'll leave it there."."""
    await replay.say(*CFO)
    await replay.opened()
    await replay.say("Close the meeting", "Keep it open for later")
    await replay.session.control({"type": "greet", "place": "boardroom"})
    await replay.say("I want to talk to Priya", "Do we have a recruitment manager?")
    lines = await replay.say("Close the meeting")
    said = " ".join(t for _w, t in lines)
    assert "we'll leave it there" not in said and re.search(CLOSE_ASK, said), lines
    assert "part-time CFO" in said or "option" in said.lower(), lines
    lines = await replay.say("Keep it open")
    assert replay.meeting is None and replay.status("Hire a part-time CFO") == "kept", lines


async def test_one_waiting_line_per_wait(replay: Replay, monkeypatch: pytest.MonkeyPatch) -> None:
    """Answer 2: his turn is slow to be understood, and then to be answered: one holding line in all, then the piano."""
    from app.conversation import turn_step
    from app.conversation.manager import is_hold
    from tests.test_meeting_golden import says
    from tests.test_voice_round2 import wait_for

    monkeypatch.setattr(turn_step, "HOLD_FOLLOW_S", 0.6)
    await replay.say(*CFO)
    await replay.opened()
    replay.session.config.floor_back_s, replay.session.config.wait_music_s = 1.8, 0.6
    replay.manager.hold_s = 0.3
    route = replay.manager._route

    async def slowly(*args: Any, **kwargs: Any) -> Any:
        await asyncio.sleep(4.0)
        return await route(*args, **kwargs)

    replay.manager._route = slowly
    at, music = len(says(replay.wire)), len(replay.wire.messages)
    await replay.session.control({"type": "text", "text": "Give me your honest take on all this"})
    await wait_for(lambda: any(not is_hold(t) for _w, t in says(replay.wire)[at:]), 15)
    lines = says(replay.wire)[at:]
    waiting = [t for _w, t in lines if is_hold(t) or "few more seconds" in t or "still working" in t.lower()]
    assert len(waiting) == 1, lines
    assert any(m.get("type") == "music" and m["on"] for m in replay.wire.messages[music:]), "the piano covers the rest"


async def test_f37_everyone_speaks_every_time_he_asks(replay: Replay) -> None:
    """Asked twice, and with two agents who found the same: nobody is left out."""
    await replay.say(*CFO)
    await replay.opened()
    for words in ("I would like to hear more from the team", "I need to hear from the people"):
        lines = await replay.say(words)
        assert set(replay.state.floor.seats() or []) <= {who for who, _t in lines}, lines
        assert lines[-1][0] == HOST


# --- B4b hardening B1: every fault he found since B4a, by part --------------------------------------------------------
# Part -> fault -> where it is played again: a test in this file, or (what no sentence can show) in the file named. The
# parts and most of the sentences are also in scripts/replay_meetings.py, for his own model: `--part <name>`.
CORPUS: dict[str, dict[str, str]] = {
    "home": {
        "F1": "test_b4_fix1.py::test_f1_the_launcher_asks_the_address_that_needs_no_service",
        "F2": "test_b4_fix1.py::test_f2_f3_the_app_says_when_to_start_strata_and_when_to_start_it_again",
        "F3": "test_b4_fix1.py::test_f2_f3_the_app_says_when_to_start_strata_and_when_to_start_it_again",
        "F7": "test_b4_fix1.py::test_f7_findings_stay_only_under_a_clean_decision_and_all_agents_alike",
        "F11": "frontend/src/components/memo/threads.b3.test.tsx::shows the three newest",
        "F15": "test_b4_fix1.py::test_f15_a_humming_model_is_never_heard_humming",
        "F17": "frontend/src/lib/b4fix2.test.ts::Automatic follows the model",
        "F21": "frontend/src/lib/b4fix2Mic.test.tsx::unmuted means listening",
        "F25": "test_home_a_request_is_never_the_question",
        "F28": "test_f28_no_music_on_home_without_the_team",
        "F31": "frontend/src/lib/b4fix3.test.tsx::muted stays muted after a reload",
        "F33": "test_f33_mira_on_home",
        "F34": "frontend/src/components/b4fix3NoMeeting.test.tsx::No meeting open",
    },
    "pickup": {
        "F18": "test_f18_his_words_pick_the_dubai_thread_up",
        "F19": "test_pickup_the_team_is_heard_after_a_pick_up",
        "F20": "test_b4_fix2.py::test_f20_raw_text_is_never_said_or_summed_up",
        "F32": "test_f32_table_and_context_are_the_open_meetings",
        "F36": "test_f36_a_meeting_continued_from_home_has_no_seat_selected",
    },
    "priya": {
        "F26": "test_f26_questions_go_to_priya_while_she_is_selected",
        "F35": "frontend/src/lib/b4fix3.test.tsx::never turns hands-free off",
        "F39": "frontend/src/components/boardroom/boardroom.gate.test.tsx::speaking",
        "F44": "test_b4_fix5.py::test_f44_a_line_to_the_selected_seat_is_answered",
        "F46": "test_b4_fix6.py::test_f46_the_teams_reports_never_answer_his_sentence",
    },
    "arjun": {
        "F5": "test_arjun_get_him_here",
        "F22": "test_f22_arjun_is_known_joins_and_answers_himself",
        "F24": "test_f24_a_part_time_question_saved_with_the_full_time_price",
        "F46": "test_evening_the_one_he_asks_answers_first",
    },
    "popup": {
        "F14": "frontend/src/components/b4fix1OldCard.test.tsx::no card from another thread",
        "F18": "test_f18_the_pop_up_question_becomes_its_own_thread",
        "F28": "test_b4_fix6.py::test_f28_no_piano_at_lets_go_to_the_boardroom",
        "F43": "test_b4_fix5.py::test_f43_a_new_question_in_a_meeting",
        "F48": "test_b4_fix6.py::test_f48_a_fallback_is_never_a_finding_and_names_keep_their_capitals",
    },
    "team": {
        "F4": "test_b4_fix1.py::test_f4_she_keeps_understanding_while_the_model_is_busy",
        "F6": "test_b4_fix2.py::test_f6_half_a_second_of_his_voice_frees_the_model",
        "F13": "test_team_the_one_he_asks_for_speaks_next",
        "F16": "test_b4_fix2.py::test_f16_agents_one_after_another_are_one_long_wait",
        "F23": "test_team_the_people_are_the_whole_team",
        "F27": "test_f27_a_long_wait_is_explained_once_then_music",
        "F28": "test_f28_never_a_continue_question_while_the_team_works",
        "F29": "test_b4_fix3_gpu.py::test_the_soak_check_fails_when_the_memory_creeps_and_passes_when_it_is_flat",
        "F37": "test_f37_the_team_overrides_the_selected_seat",
        "F38": "test_f38_she_takes_the_floor_back_when_an_agent_has_finished",
        "F42": "test_b4_fix5.py::test_f42_the_named_agent_then_one_line_of_hers",
        "F45": "test_b4_fix5.py::test_f45_one_waiting_line_at_once_while_everything_is_busy",
        "F47": "test_b4_fix6.py::test_f47_the_team_round_says_no_score",
    },
    "close": {
        "F12": "test_close_the_summary_is_said_once",
        "F25": "test_close_then_restart_the_discussion",
        "F40": "test_f40_close_sums_up_and_asks_for_the_memo",
        "F41": "test_b4_fix5.py::test_f41_an_unpriced_option_is_never_afforded",
        "F42": "test_b4_fix6.py::test_f42_george_then_the_floor_is_his",
        "F49": "test_b4_fix6.py::test_f49_the_review_is_hers_to_put",
    },
    "basic-mode": {
        "F8": "frontend/src/lib/b4fix1.test.ts::says there is no chat model",
        "F9": "test_basic_mode_his_ten_lines",
        "F10": "test_b4_fix1.py::test_f10_the_badge_changes_when_the_model_answers_slow_or_not",
    },
}
NO_FAULT = {30}  # F30 was never given out


def test_every_fault_since_b4a_is_played_again() -> None:
    """The table names every fault once at least, and every test in it is there."""
    root = Path(__file__).resolve().parents[2]
    assert {int(f[1:]) for part in CORPUS.values() for f in part} | NO_FAULT == set(range(1, 50))
    for part, faults in CORPUS.items():
        for fault, where in faults.items():
            name, _, test = where.rpartition("::")
            path = (
                root / name if name.startswith("frontend/") else root / "backend/tests" / (name or Path(__file__).name)
            )
            looked_for = test if name.startswith("frontend/") else f"def {test}("
            assert looked_for in path.read_text(encoding="utf-8"), f"{part} {fault}: {where}"


def test_the_script_has_the_same_parts() -> None:
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
    import replay_meetings

    assert set(replay_meetings.PARTS) - {"cfo"} == set(CORPUS)


async def test_home_a_request_is_never_the_question(replay: Replay) -> None:
    """F25: "So the question is whether to can the team look at a CFO option." """
    lines = await replay.say("Yeah", "Can the team look at a CFO option?")
    assert not any("whether to can" in t for _w, t in lines) and not any(
        "can the team" in t.lower() for t in replay.titles()
    )


async def test_pickup_the_team_is_heard_after_a_pick_up(replay: Replay) -> None:
    """F19: "I would like to hear from the team" after a pick-up got Meera reading figures."""
    await replay.say("Should we open an office in Dubai?", "Pick that.")
    await replay.opened()
    lines = await replay.say("I would like to hear from the team")
    seats = set(replay.state.floor.seats() or [])
    assert len(seats) > 1 and seats <= {who for who, _t in lines} and lines[-1][0] == HOST, lines


async def test_arjun_get_him_here(replay: Replay) -> None:
    """F5: he was brought in and never answered three questions."""
    await replay.say(*CFO)
    await replay.opened()
    await replay.say("Is Arjun around?", "Get him here")
    assert ARJUN in (replay.state.floor.seats() or [])
    for words in ("What tax do we pay on a contractor?", "Do we need a licence for that?", "Arjun, anything else?"):
        lines = await replay.say(words)
        assert ARJUN in {who for who, _t in lines}, (words, lines)


async def test_team_the_one_he_asks_for_speaks_next(replay: Replay) -> None:
    """F13: Leo was asked for and Emma spoke; Victor was asked for and Leo's line came again."""
    await replay.say(*CFO)
    await replay.opened()
    lines = await replay.say("I want to speak to Market Scout with others present")
    assert answered_by(lines) == "market_scout", lines
    lines = await replay.say("Get me Devil's Advocate into this meeting")
    assert answered_by(lines) == VICTOR, lines


async def test_team_the_people_are_the_whole_team(replay: Replay) -> None:
    """F23: "the people" was taken as People & Ops only."""
    await replay.say(*CFO)
    await replay.opened()
    lines = await replay.say("I need to hear from the people")
    assert set(replay.state.floor.seats() or []) <= {who for who, _t in lines}, lines


async def test_close_the_summary_is_said_once(replay: Replay) -> None:
    """F12: the close summary was said twice, in two wordings."""
    await replay.say(*CFO)
    await replay.opened()
    lines = await replay.say("Close the meeting")
    assert sum("leading option" in t or "sum up" in t for _w, t in lines) <= 2, lines
    assert sum("write the memo" in t for _w, t in lines) == 1, lines


async def test_close_then_restart_the_discussion(replay: Replay) -> None:
    """F25: "Do you want to run the meeting again?", then nothing."""
    await replay.say(*CFO)
    await replay.opened()
    await replay.say("Close the meeting", "Keep it open for later")
    lines = await replay.say("Can you restart the discussion on hiring a part-time CFO?")
    assert any("Anyone else, or fewer?" in t for _w, t in lines), lines


async def test_basic_mode_his_ten_lines(replay: Replay) -> None:
    """F9: with no chat model she answers from the books and the threads, asks nothing and opens no meeting."""
    from tests.test_b4_fix1 import _never, _no_model

    _no_model(replay.manager)
    replay.manager.router.reachable = _never
    heard: list[tuple[str, str]] = []
    for words in ("Meera, are you there?", "What's our burn?", "What's our current runway?",
                  "What do we decide last week?", "Should we raise prices by 10%?",
                  "Let's go to the boardroom"):  # fmt: skip
        heard += await replay.say(words)
    assert not [t for _w, t in heard if "?" in t], heard
    assert any("burn is around" in t for _w, t in heard) and any("months" in t for _w, t in heard), heard
    assert replay.titles().count("Raise prices by 10%") == 1 and not any(
        "decide last week" in t.lower() for t in replay.titles()
    )


async def test_evening_the_one_he_asks_answers_first(replay: Replay) -> None:
    """B4-fix6 (1 Jan evening, build ed21237): his sentences in his order, with the floor lines and the raised hands
    on. The one he asks (by name, or by his selected seat) speaks first; nobody else unless she gives the floor."""
    from tests.test_b4_fix6 import ask, quiet, real, spoken, who

    replay.session.config.floor_back_s = 1.8
    await replay.say(*CFO)
    await replay.opened()
    for words, agent in (
        ("Victor, what's your take?", VICTOR),
        ("Can we get Arjun in?", None),
        ("Arjun, any tax issue with a part-time CFO?", ARJUN),
        ("I want to talk to Priya", None),
        ("Park it and start this one. I'm asking Priya", PRIYA),
        ("What are the options?", PRIYA),
        ("George, can we afford it?", "financial_analyst"),
        ("Meera, what do you think?", HOST),
    ):
        at = await ask(replay, words)
        await quiet(replay, 2.4)
        lines = real(spoken(replay, at))
        said = [(m["speaker"], m["kind"], m["text"]) for m in lines]
        if agent is None:
            continue
        assert lines and who(lines)[0] == agent, (words, said)
        for before, m in itertools.pairwise(lines):
            if m["speaker"] not in (HOST, agent):
                given = before["speaker"] == HOST and before["kind"] in ("hand_give", "hand_reply")
                assert given, (words, said)
        assert not [t for _w, _k, t in said if t.startswith("Hello")], (words, said)


# --- B4b hardening B2: what the meeting-flow checker found (tests/meeting_flow.py), each in its shortest form ---------
@pytest.mark.parametrize("words", ["Let me think", "What about a contractor for three months?"])
async def test_flow_other_words_after_shall_i_bring_arjun_in(replay: Replay, words: str) -> None:
    """She said "Sorry, I lost my thread for a moment" (the turn failed inside)."""
    await replay.say(*CFO)
    await replay.opened()
    await replay.say("Is Arjun around?")
    lines = await replay.say(words)
    assert not any("lost my thread" in t for _w, t in lines), lines


async def test_flow_a_reply_that_repeats_her_last_line_is_never_silence(replay: Replay) -> None:
    """The same words, not understood twice: the second time he heard nothing at all."""
    await replay.say(*CFO)
    await replay.opened()
    first = await replay.say("The thing with the blue one")
    again = await replay.say("The thing with the blue one")
    assert again and again[0][1] != first[-1][1], (first, again)


async def test_flow_a_second_face_tapped_answers_too(replay: Replay) -> None:
    """ "Yes, I'm here. Go ahead." from the second agent was dropped as a repeat."""
    await replay.say(*CFO)
    await replay.opened()
    one, two = (replay.state.floor.seats() or [])[:2]
    assert (await replay.press({"type": "talk_to", "agent": one}))[0][0] == one
    lines = await replay.press({"type": "talk_to", "agent": two})
    assert lines and lines[0][0] == two, lines


async def test_flow_no_to_her_question_is_followed_by_a_line(replay: Replay) -> None:
    """ "Would you like to decide, ask more, or park it?" "No." Then two minutes of nothing."""
    from tests.test_fix_round11 import settled
    from tests.test_meeting_golden import says
    from tests.test_voice_round2 import wait_for

    await replay.say(*CFO)
    await replay.opened()
    replay.session.config.floor_back_s = 0.4
    state, session = replay.state, replay.session
    await settled(replay.wire, session, quiet_s=1.5)
    session._turns_taken += 1  # he has answered, and nothing followed
    state.asked = None
    mark = len(says(replay.wire))
    await wait_for(lambda: len(says(replay.wire)) > mark, 6)
    assert says(replay.wire)[mark][0] == HOST


async def test_flow_a_team_only_proposed_is_no_wait(replay: Replay) -> None:
    """He went on without agreeing to the team: the piano came back after every line."""
    await replay.say("Should we raise our prices?", "Yes")  # "Anyone else, or fewer?"
    assert replay.session._answering > 0 and not replay.session._answers_due()


async def test_flow_no_piano_on_home(replay: Replay) -> None:
    """He went Home while George made his answer: the piano started there."""
    replay.session.config.floor_back_s = 1.8
    replay.session.place = "home"
    await replay.session._music(True, "waiting for the team")
    assert not replay.session.music_on
    replay.session.place = "boardroom"
    await replay.session._music(True, "waiting for the team")
    assert replay.session.music_on


async def test_flow_a_team_finishes_on_the_discussion_he_left(replay: Replay) -> None:
    """The CFO team, still at work when he opened Dubai, held its whole findings round in the Dubai meeting."""
    _slow_agent(replay, "Financial Analyst", 6.0)
    await replay.say(*CFO[:2])
    await replay.session.control({"type": "text", "text": CFO[2]})
    cfo = await replay.opened()
    thread = replay.manager.thread_of(replay.state)
    dubai = next(t for t in replay.manager.threads.all() if t.title == "Dubai office (3)")
    before = len(replay.wire.messages)
    from tests.test_voice_round2 import wait_for

    assert not replay.manager.orchestrator.runs[cfo].task.done()
    await replay.session.control({"type": "open_thread", "id": dubai.id})
    assert not replay.manager.orchestrator.runs[cfo].task.done()
    await wait_for(lambda: replay.manager.orchestrator.runs[cfo].task.done(), 30)
    await asyncio.sleep(1.0)
    said = [m["text"] for m in replay.wire.messages[before:] if m.get("type") == "say"]
    assert any("the team has finished on" in t for t in said), said
    said = said[next(i for i, t in enumerate(said) if t.startswith("Back to Dubai")) :]
    old = ("Our objective", "Do you agree with the findings", "First, our Financial Analyst", "The Librarian finds")
    assert not any(t.startswith(old) for t in said), said  # nor its introductions, which went on in there
    assert replay.manager.threads.get(thread.id).result is not None  # kept there


async def test_flow_a_yes_to_the_team_opens_its_own_discussion(replay: Replay) -> None:
    """The pop-up team was agreed after he had opened Dubai again: its meeting was kept under "Dubai office"."""
    manager, state = replay.manager, replay.state
    await replay.say("Should we hire a part-time CFO?", "Yes")
    run = manager._running(state)
    dubai = next(t for t in manager.threads.all() if t.title == "Dubai office (3)")
    state.thread_id = dubai.id
    thread = manager._thread_open(state, run)
    assert thread.id != dubai.id and thread.title == "Hire a part-time CFO"


async def test_flow_his_yes_shows_the_new_meeting_not_the_old_one(replay: Replay) -> None:
    """With Dubai at the table he agreed the CFO team: the table said Dubai until his next sentence."""
    dubai = next(t for t in replay.manager.threads.all() if t.title == "Dubai office (3)")
    await replay.say("Should we hire a part-time CFO?", "Yes")
    run = replay.manager._running(replay.state)
    state = replay.state
    state.thread_id = dubai.id
    state.floor.open_round("run_before", dubai.question, state.depth, roster=["librarian"])
    assert replay.manager.open_meeting(state)["run_id"] == "run_before"
    table = replay.manager.open_meeting(state, run.run_id)
    assert table["run_id"] == run.run_id and "CFO" in table["question"] and "CFO" in table["topic"]


async def test_flow_an_answer_in_the_same_words_is_still_an_answer(replay: Replay) -> None:
    """George and then Priya answered in the same words (a small model does): Priya's answer was dropped as a repeat,
    and Meera's next line waited 30 s for it (found by measure_strata.py --meeting)."""
    words = "It depends on two things: what it costs each month, and who will look after it."
    await replay.say(*CFO)
    await replay.opened()
    replay.manager.orchestrator.router.local._text_for = lambda _messages: words
    await replay.say("George, can we afford it?", "I want to talk to Priya")
    lines = await replay.say("Do we have a recruitment manager?")
    assert lines and lines[0][0] == PRIYA, lines
    again = await replay.say("What does it take to find one?")
    assert again and again[0][0] == PRIYA, again


def test_flow_the_floor_drops_no_answer_of_another_agent() -> None:
    from app.conversation.floor import Floor

    floor = Floor()
    words = "It depends on two things: what it costs each month, and who will look after it."
    assert floor.guard("financial_analyst", words, answer=True, question="Can we afford it?") == words
    said = floor.guard("people_ops", words, answer=True, question="Do we have a recruitment manager?")
    assert said and said != words


async def test_flow_the_next_meeting_does_not_wait_for_a_memo(replay: Replay) -> None:
    """ "Write the memo", then another card: the piano played on for a minute, for the memo being written."""
    from types import SimpleNamespace

    session, runs = replay.session, replay.manager.orchestrator.runs
    due = session._answering
    plan = SimpleNamespace(team=[SimpleNamespace(type="memo_writer")])
    runs["run_memo"] = SimpleNamespace(run_id="run_memo", plan=plan, agree=False, solo=None)  # type: ignore[assignment]
    session._answer_runs.append("run_memo")
    session._answering += 1
    assert due == 0 and not session._answers_due()
    plan.team[0].type = "financial_analyst"
    assert session._answers_due()
    del runs["run_memo"]
