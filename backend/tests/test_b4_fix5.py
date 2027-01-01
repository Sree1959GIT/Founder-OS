"""B4-fix5: the founder's real-model re-test of 1 Jan 2027 (build 58c4ff2), his sentences through the whole turn
pipeline with fake models that answer as his did. Every test here fails on 58c4ff2."""

from __future__ import annotations

import asyncio
import itertools
import json
import re
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.test_m7g2b import finance as finance_fixture
from tests.test_meeting_replay import CFO, HOST, POP_UP, PRIYA, Replay, answered_by
from tests.test_meeting_replay import replay as replay_fixture

finance = finance_fixture
replay = replay_fixture
pytestmark = pytest.mark.asyncio
GEORGE, EMMA = "financial_analyst", "librarian"
PILOT = "Travel-led pilot: $3,000.00 a month moves projected runway from 11.23 to 10.99 months."


def understands(table: dict[str, dict[str, Any]], default: dict[str, Any] | None = None) -> Any:
    """An understanding model that reads his sentences as Qwen did on 1 Jan: {words in the sentence: its JSON}."""
    from app.conversation.intent import IntentRouter
    from app.llm.fake import FakeProvider
    from tests.test_fix_round11 import _owner_turn

    def answer(messages: Any, _tools: Any, _schema: Any) -> str:
        said = _owner_turn(messages).lower()
        found = next((v for k, v in table.items() if k.lower() in said), None)
        out = found or default or {"action": "clarify", "reply": "Sorry, I didn't quite catch that. Say it again?"}
        return json.dumps({"confidence": 0.95, "reply": "", **out})

    return IntentRouter(lambda: FakeProvider(default=answer), timeout_s=2.0)


def george_remembers_dubai(replay: Replay, root: Path) -> list[str]:
    """George's own notes hold the Dubai pilot of last week, and his model prices whatever it is asked with it. The
    prompts he was given."""
    from app.knowledge.brains import AgentBrain
    from app.llm.base import ToolCall
    from tests.test_m7g2b import responder

    AgentBrain(root, GEORGE).add_found("Should we open an office in Dubai?", PILOT, [])
    orchestrator = replay.manager.orchestrator
    contexts = orchestrator.ctx_factory

    def with_notes(agent: str) -> Any:
        ctx = contexts(agent)
        ctx.vault = SimpleNamespace(vault=SimpleNamespace(root=root), brains_enabled=True)
        return ctx

    orchestrator.ctx_factory = with_notes
    prompts: list[str] = []

    def answer(messages: Any, tools: Any, schema: Any) -> Any:
        if "You are the Financial Analyst" not in str(messages[0].content):
            return responder(messages, tools, schema)
        prompts.append("\n".join(str(m.content) for m in messages))
        last = messages[-1]
        if last.role == "tool":
            found = re.search(r'"monthly_cost_delta": ?([\d.]+)', str(last.content))
            priced = f"This changes costs by ${float(found[1]):,.2f} a month." if found else "It fits our cash."
            return f"Yes, you can afford it. {priced}"
        return [ToolCall(name="run_scenario", arguments={"spend_change_monthly": 3000})]

    orchestrator.router.local.default = answer
    return prompts


# --- F41: every figure is the open meeting's -------------------------------------------------------------------------
@pytest.mark.parametrize(
    "asked", ["George, can we afford it?", "George, can we afford a part-time CFO?", "George, what would it cost?",
              "George, do we have enough money for that?"]
)  # fmt: skip
async def test_f41_an_unpriced_option_is_never_afforded(replay: Replay, tmp_path: Path, asked: str) -> None:
    await replay.say(*CFO)
    await replay.opened()
    prompts = george_remembers_dubai(replay, tmp_path / "vault")
    lines = await replay.say(asked)
    said = " ".join(t for _w, t in lines)
    assert answered_by(lines) == GEORGE, lines
    assert "not priced yet" in said and "days a week" in said and "monthly fee" in said, lines
    assert not re.search(r"(?i)\byes\b|\bno\b[:,]|thousand|3,000", said), lines
    run = [r for r in replay.manager.orchestrator.runs.values() if r.solo == GEORGE][-1]
    assert "3,000" not in run.result.answer and "afford it" not in run.result.answer, run.result.answer
    assert not any("3,000" in p for p in prompts), "another meeting's figure is in his prompt"


async def test_f41_his_tools_take_no_cost_of_another_meeting(replay: Replay, tmp_path: Path) -> None:
    """A question no rule answers: his model still tries the pilot's $3,000; nothing of it is said or shown."""
    await replay.say(*CFO)
    await replay.opened()
    prompts = george_remembers_dubai(replay, tmp_path / "vault")
    lines = await replay.say("George, walk me through the numbers")
    said = " ".join(t for _w, t in lines)
    assert "thousand" not in said and "3,000" not in said, lines
    run = [r for r in replay.manager.orchestrator.runs.values() if r.solo == GEORGE][-1]
    assert not any(c["tool"] == "run_scenario" and not c["error"] for a in run.result.agents for c in a.tool_calls)
    assert prompts and not any("$3,000" in p for p in prompts)


async def test_f41_priced_from_his_words(replay: Replay, tmp_path: Path) -> None:
    """What he is asked for prices it: the days a week, then the answer is a verdict on that cost."""
    await replay.say(*CFO)
    await replay.opened()
    george_remembers_dubai(replay, tmp_path / "vault")
    await replay.say("George, can we afford it?")
    lines = await replay.say("Two days a week")
    said = " ".join(t for who, t in lines if who == GEORGE)
    assert "thousand dollars a month" in said and "not priced" not in said, lines
    assert answered_by(lines) == GEORGE and "3 thousand" not in said, lines


async def test_f41_the_months_that_do_not_move_are_said_once() -> None:
    from app.voice.spoken import spoken_text

    said = spoken_text(
        "This changes costs by $3,000.00 a month, moving projected runway from 11.23 to 10.99 months (-0.24 months)."
    )
    assert said.count("eleven months") == 1 and "from about eleven" not in said, said
    said = spoken_text("Yes, we have the money for it: runway goes from 11.23 to 11.20 months (-0.03).")
    assert said == "Yes, we have the money for it: runway stays at about eleven months.", said
    said = spoken_text("It takes runway from about eleven months to eleven months.")
    assert said.count("eleven months") == 1, said
    assert "from about eleven months to about ten months" in spoken_text("runway goes from 11.2 to 9.9 months.")


# --- F42: a question to a named agent is that agent's ----------------------------------------------------------------
async def heard_after(replay: Replay, words: str, until_s: float = 5.0) -> list[tuple[str, str]]:
    """Everything said after `words`, until `until_s` seconds after the agent's answer: as he hears it at home."""
    import asyncio

    from tests.test_meeting_golden import says
    from tests.test_voice_round2 import wait_for

    at = len(says(replay.wire))
    await replay.session.control({"type": "text", "text": words})
    await wait_for(lambda: len(says(replay.wire)) > at, 15)
    await asyncio.sleep(until_s)
    return says(replay.wire)[at:]


@pytest.mark.parametrize("when", ["the findings are being read", "the meeting is quiet"])
@pytest.mark.parametrize("asked", ["George, can we afford it?", "George, how sure are you of the numbers?"])
async def test_f42_the_named_agent_then_one_line_of_hers(replay: Replay, when: str, asked: str) -> None:
    from app.conversation.floor_back import is_floor_line

    replay.session.config.floor_back_s = 1.8
    await replay.say(*CFO)
    await replay.opened()
    if when == "the meeting is quiet":
        await replay.say("Meera, what are the options?")
    replay.manager.dev_points[EMMA] = "Our notes say we tried this before."  # a raised hand waits for him
    lines = await heard_after(replay, asked)
    # B4-fix6 D2 (founder decision, 1 Jan evening; fix5 let the hand wait for "Go ahead, Emma"): George, then she gives
    # the raised hand the floor, answers it, and the floor is his
    speakers = [who for who, _k in itertools.groupby(lines, key=lambda x: x[0])]
    assert speakers == [GEORGE, HOST, EMMA, HOST], lines
    assert (EMMA, "Our notes say we tried this before.") in lines and "Back to you" in lines[-1][1], lines
    assert EMMA not in replay.state.floor.hands
    lines = await heard_after(replay, asked)  # nobody has a hand up now: George, then one line of hers
    assert {who for who, _t in lines[:-1]} == {GEORGE} and lines[-1][0] == HOST, lines
    assert is_floor_line(lines[-1][1]) and len(lines[-1][1].split()) <= 14, lines


async def test_f42_after_a_question_to_nobody_by_name_she_gives_a_raised_hand_the_floor(replay: Replay) -> None:
    """The founder's B2 rule stands there: the Advisor gives it at the pause."""
    replay.session.config.floor_back_s = 1.8
    await replay.say(*CFO)
    await replay.opened()
    await replay.say("I want to talk to George")
    replay.manager.dev_points[EMMA] = "Our notes say we tried this before."
    lines = await heard_after(replay, "How sure are you of the numbers?")
    assert (EMMA, "Our notes say we tried this before.") in lines, lines


# --- F43: a new idea inside a meeting --------------------------------------------------------------------------------
UP_TO_HIM = {
    "a question for George": {"action": "talk_to", "agent": "Financial Analyst"},
    "a what-if": {"action": "scenario"},
    "small talk": {"action": "chat", "reply": "That could work, it depends on the stand."},
    "a new decision": {"action": "new_decision", "decision": POP_UP},
}


@pytest.mark.parametrize("read_as", UP_TO_HIM)
@pytest.mark.parametrize("answer", ["This is something which came up to my mind now", "Park it and start this one"])
async def test_f43_a_new_question_in_a_meeting(replay: Replay, read_as: str, answer: str) -> None:
    await replay.say("Should we open an office in Dubai?", "Pick that.")
    dubai = await replay.opened()
    await replay.say("Close the meeting", "Keep it open for later")
    await replay.say(*CFO)
    cfo = await replay.opened(before=dubai)
    replay.manager.router = understands({"pop-up": UP_TO_HIM[read_as]}, {"action": "chat", "reply": "Good point."})
    lines = await replay.say(POP_UP)
    assert [who for who, _t in lines] == [HOST] and "new question" in lines[0][1], lines
    assert "part-time CFO" in lines[0][1] and "park it" in lines[0][1] and replay.meeting == cfo, lines
    lines = await replay.say(answer)
    said = " ".join(t for _w, t in lines)
    assert "pop-up" in said and "park" in said and "park Dubai" not in said and "part-time CFO" in said, lines
    assert replay.status("Hire a part-time CFO") == "kept" and replay.meeting != cfo
    assert replay.status("Dubai office (3)") == "kept"


async def test_f43_finish_this_one_first(replay: Replay) -> None:
    await replay.say(*CFO)
    cfo = await replay.opened()
    await replay.say(POP_UP)
    lines = await replay.say("Let's finish this one first")
    assert "finish hiring a part-time CFO first" in lines[0][1] and replay.meeting == cfo, lines
    assert replay.status("Hire a part-time CFO") == "open"


async def test_f43_answered_by_somebody_the_f18_words_still_park_this_meeting(replay: Replay) -> None:
    """Priya is selected, so the question is hers (F26); his next words still make it a discussion of its own."""
    await replay.say(*CFO)
    cfo = await replay.opened()
    await replay.say("I want to talk to Priya")
    assert answered_by(await replay.say(POP_UP)) == "people_ops"
    lines = await replay.say("This is something which came up to my mind now")
    said = " ".join(t for _w, t in lines)
    assert "pop-up" in said and "park hiring a part-time CFO" in said and replay.meeting != cfo, lines
    assert replay.status("Hire a part-time CFO") == "kept"


async def test_f43_after_a_question_to_george_by_name(replay: Replay) -> None:
    """One question by name selects no seat for good: the next idea is a new question, and hers."""
    await replay.say(*CFO)
    cfo = await replay.opened()
    await replay.say("George, can we afford it?")
    lines = await replay.say(POP_UP)
    assert [w for w, _t in lines] == [HOST] and "new question" in lines[0][1] and replay.meeting == cfo, lines
    await replay.say("Finish this one first", "George, can we afford it?", "I want to talk to George")
    assert answered_by(await replay.say(POP_UP)) == GEORGE  # selected now: founder answer 3


ABOUT_THIS_ONE = (
    "Can we start next month?",
    "Can we start with a three-month trial?",
    "Should we hire a bookkeeper instead?",
    "Do we have a recruitment manager?",
    "Can we afford it?",
    "I would like to close the meeting right now",
    "I want to leave the meeting",
    "We have to drop the second option",
    "I want to run through the numbers once more",
    "Can we have a break?",
)


async def test_f43_a_question_about_this_meeting_is_no_new_one(replay: Replay) -> None:
    await replay.say(*CFO)
    cfo = await replay.opened()
    assert replay.manager.raises_new(replay.state, POP_UP)  # the rule is in force here
    assert [w for w in ABOUT_THIS_ONE if replay.manager.raises_new(replay.state, w)] == []
    replay.manager.router = understands({}, {"action": "scenario"})
    for words in ABOUT_THIS_ONE[:3]:
        lines = await replay.say(words)
        assert not any("new question" in t for _w, t in lines) and replay.meeting == cfo, lines


# --- F44: a selected seat always answers, with the meeting's own topic and options; else Meera does ------------------
async def with_priya(replay: Replay, *before: str) -> None:
    """His CFO discussion, then Priya; with the floor taken back after an answer, as in the running app."""
    replay.session.config.floor_back_s = 0.3
    await replay.say(*(before or CFO))
    if not before:
        await replay.opened()
    await replay.say("I want to talk to Priya")


SAYS_NOTHING = (
    {"action": "chat", "reply": ""},
    {"action": "talk_to", "agent": "People & Ops"},
    {"action": "clarify", "reply": ""},
)


@pytest.mark.parametrize("read_as", SAYS_NOTHING, ids=lambda x: x["action"])
async def test_f44_a_line_to_the_selected_seat_is_answered(replay: Replay, read_as: dict[str, str]) -> None:
    await with_priya(replay)
    replay.manager.router = understands({}, read_as)
    assert answered_by(await replay.say("Do we have a recruitment manager?")) == PRIYA
    replay.state.floor.back()  # as after 8 s of silence: the agenda took the floor back, the seat stays selected
    assert replay.state.floor.chosen == PRIYA
    assert answered_by(await replay.say("Hire a part-time CFO")) == PRIYA
    replay.state.floor.back()
    lines = await replay.say("The one we spoke about, the finance person")  # no question: whoever, but never silence
    assert lines, "nobody answered"


@pytest.mark.parametrize("before", [(), CFO[:2], CFO[:1]], ids=["in the meeting", "team proposed", "before the team"])
async def test_f44_the_selected_agent_knows_the_topic_and_the_options(replay: Replay, before: tuple[str, ...]) -> None:
    await with_priya(replay, *before)
    lines = await replay.say("What are the options?")
    assert answered_by(lines) == PRIYA, lines
    if not before:
        said = " ".join(t for who, t in lines if who == PRIYA)
        assert "three options" in said and "part-time CFO" in said and "outside firm" in said, lines
        return
    calls = replay.manager.orchestrator.router.local.calls
    asked = [p for p in ("\n".join(str(m.content) for m in c["messages"]) for c in calls) if "People & Ops" in p[:600]]
    assert asked and "about this decision: Should we hire a part-time CFO?" in asked[-1], asked[-1:]


async def test_f44_a_seat_asked_after_her_memo_question_answers(replay: Replay) -> None:
    await with_priya(replay)
    await replay.say("Close the meeting", "I want to talk to Priya")
    replay.manager.router = understands({}, {"action": "chat", "reply": ""})
    assert answered_by(await replay.say("Hire a part-time CFO")) == PRIYA


# --- F40: closing always sums up and asks for the memo ---------------------------------------------------------------
@pytest.mark.parametrize("before", [(), CFO[:2], CFO[:1]], ids=["in the meeting", "team proposed", "before the team"])
@pytest.mark.parametrize("asked", [(), ("Hire a part-time CFO", "What are the options?")], ids=["at once", "later"])
async def test_f40_close_after_priya_sums_up_and_asks(
    replay: Replay, before: tuple[str, ...], asked: tuple[str, ...]
) -> None:
    await with_priya(replay, *before)
    await replay.say(*asked) if asked else None
    lines = await replay.say("Close the meeting")
    said = " ".join(t for _w, t in lines)
    assert {w for w, _t in lines} == {HOST} and "leave it there" not in said, lines
    assert "Shall I write the memo, or keep this open" in said, lines
    assert ("part-time CFO" if before else "leading option") in said, lines
    await replay.say("Keep it open for later")
    assert replay.status("Hire a part-time CFO") == "kept"


async def test_f40_close_again_after_talking_to_somebody(replay: Replay) -> None:
    await with_priya(replay)
    await replay.say("Close the meeting", "I want to talk to Priya")
    said = " ".join(t for _w, t in await replay.say("Close the meeting"))
    assert "leading option" in said and "Shall I write the memo, or keep this open" in said, said


# --- F45: her waiting line comes at once, however busy the models are, and once ---------------------------------------
BUSY_S = 2.0
HOLD_S = 0.6


async def everything_is_busy(replay: Replay, model_s: float = BUSY_S) -> None:
    """The voice engine and the chat model both take `BUSY_S` for everything, as with a full graphics card."""
    from app.voice.tts import CachedTTS, FakeTTS

    slow = CachedTTS(FakeTTS())
    replay.session.tts = slow
    keep = getattr(replay.session, "_keep_holding_lines", None)
    if keep is not None:
        await keep()
    slow.inner.delay_s = BUSY_S
    replay.manager.hold_s = HOLD_S

    def slowly(call: Any) -> Any:
        async def later(*args: Any, **kwargs: Any) -> Any:
            await asyncio.sleep(model_s)
            return await call(*args, **kwargs)

        return later

    router, local = replay.manager.router, replay.manager.orchestrator.router.local
    router.understand, local.complete = slowly(router.understand), slowly(local.complete)


async def first_sound(replay: Replay, words: str) -> tuple[float, list[tuple[str, str]]]:
    """Seconds to the first voice after his sentence, and every line until the answer is out."""
    from app.conversation.floor_back import is_waiting_line
    from tests.test_meeting_golden import says
    from tests.test_voice_round2 import wait_for

    at, began = len(replay.wire.audio), time.perf_counter()
    lines = len(says(replay.wire))
    await replay.session.control({"type": "text", "text": words})
    await wait_for(lambda: len(replay.wire.audio) > at, 15)
    took = time.perf_counter() - began
    await wait_for(lambda: any(not is_waiting_line(t) for _w, t in says(replay.wire)[lines:]), 20)
    return took, says(replay.wire)[lines:]


@pytest.mark.parametrize("words", ["What's our burn?", "What should I worry about this month?"])
async def test_f45_one_waiting_line_at_once_while_everything_is_busy(replay: Replay, words: str) -> None:
    from app.conversation.floor_back import is_waiting_line

    await everything_is_busy(replay)
    took, lines = await first_sound(replay, words)
    assert took < HOLD_S + 0.6, f"{took:.1f} s of silence, then {lines}"
    assert len([t for _w, t in lines if is_waiting_line(t)]) == 1, lines


async def test_f45_an_agent_waits_in_its_own_voice(replay: Replay) -> None:
    from app.conversation.floor_back import is_waiting_line

    await replay.say(*CFO)
    await replay.opened()
    await everything_is_busy(replay)
    took, lines = await first_sound(replay, "George, what would change your mind?")
    assert took < HOLD_S + 0.6, f"{took:.1f} s of silence, then {lines}"
    assert [w for w, t in lines if is_waiting_line(t)] == ["financial_analyst"], lines


async def test_f45_the_lines_are_ready_in_every_voice_and_never_made_twice(replay: Replay) -> None:
    from app.conversation.manager import hold_lines
    from app.voice.cast import HOST
    from app.voice.tts import CachedTTS, FakeTTS

    tts = replay.session.tts = CachedTTS(FakeTTS())
    await replay.session._keep_holding_lines()
    cast, name = replay.session.meeting.cast, replay.session.meeting.profiles.load().first_name
    for voice in {v.voice for v in cast.everyone()}:
        hers = voice == cast.voice(HOST)  # B4-fix6 D1: one of the longer lines is hers alone
        assert all(tts.ready(line, voice) is not None for line in hold_lines(name, hers=hers)), voice
    made = len(tts.inner.warmed)
    await replay.session._keep_holding_lines()
    assert len(tts.inner.warmed) == made and not tts.inner.spoken


@pytest.mark.parametrize("before", ["One moment.", "Still working on it."])
async def test_f45_the_teams_long_wait_is_still_explained_before_the_piano(replay: Replay, before: str) -> None:
    """One waiting line is for his sentence; the team's line before the piano (F27) is another wait's (CI, 1 Jan: it
    was dropped, and the piano came without a word)."""
    import asyncio

    from app.voice.music import long_wait_line
    from tests.test_meeting_golden import says

    await replay.say("What's our burn?")
    session, turn = replay.session, replay.session.current_turn
    assert turn is not None and not session._turns_running
    at = len(says(replay.wire))
    team = before.startswith("Still")
    await session._say("conversation", before, "run_1" if team else None, None if team else turn, keep=True)
    await session._say("conversation", long_wait_line("Sreedhar", True), "run_1", None, keep=True)
    await asyncio.sleep(0.5)
    assert any("light music" in t for _w, t in says(replay.wire)[at:]), says(replay.wire)[at:]


async def test_f45_nobody_waits_for_an_answer_never_said(replay: Replay, monkeypatch: pytest.MonkeyPatch) -> None:
    """Meeting-flow checker, seed 390: George's answer was left unsaid (he had moved on); with George's floor later,
    Meera's line waited up to 30 s for it."""
    import asyncio

    await replay.say(*CFO)
    await replay.opened()
    monkeypatch.setattr(replay.session, "_why_not_said", lambda _run: "moved_on")
    await replay.session.control({"type": "text", "text": "George, what would change your mind?"})
    for _ in range(100):
        await asyncio.sleep(0.05)
        runs = [r for r in replay.manager.orchestrator.runs.values() if r.solo == GEORGE]
        if runs and runs[-1].task is not None and runs[-1].task.done():
            break
    await asyncio.sleep(0.3)
    assert runs and not replay.session._agent_answer_unsaid(GEORGE)
