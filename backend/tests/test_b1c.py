"""B1c of Context & deliberation: finishing B1 (docs/design/CONTEXT_DELIBERATION.md parts 1, 2, 7, 9). Fake providers.

Founder test 11 Dec (~15:30-16:30 IST on 7d2d230, voice, "Local · qwen3:8b" after the switch) and the founder's
`meeting_sim --local --script b1` run (report 11 Dec 11:07 UTC). Every item is tested through the voice path (the fake
recogniser hears the words) and the typed path (`ConversationManager.turn`); each fails on 7d2d230 and passes now.

1. Every owner turn gets an answer, on any model: a holding line after 3 s, a plain fallback at the hard limit, a line
   for a turn the model took with nothing to say. "Please speak up." is answered by rule.
2. The one model call sees the situation record; "I asked you, are you on local model now?", "Did you switch?",
   "Which model now?" and "Yeah, you could answer that." (to her own question about the model) are status turns.
3. "I want to speak to Prioritiser." right after "Prioritiser here." gets one short line, never silence.
4. "I covered that earlier: ..." only when the owner asks the same thing again; a recap never ends mid-list.
5. The close reminder never jumps ahead of the owner's answer to "Shall I write the memo, or keep this open for later?".
"""

from __future__ import annotations

import asyncio
import itertools
import json
from typing import Any

import pytest

from app.conversation import floor as floor_mod
from app.conversation.intent import IntentRouter
from app.conversation.manager import HOLD_LINES, LOST_IT, NOTHING_OPEN, SAY_AGAIN, Asked
from app.conversation.situation import Situation
from app.conversation.turn_step import app_request, status_follow_up, status_question
from app.llm.base import Completion
from app.voice.cast import HOST
from tests.test_b1_turn_step import PATHS, home, owner
from tests.test_b1b import turn_text
from tests.test_fix_round11 import at_the_table, settled, spoken
from tests.test_m7g2b import finance as finance_fixture
from tests.test_meeting_golden import says
from tests.test_voice_round2 import wait_for

finance = finance_fixture
ADD_PRIORITISER = "Can I get the Prioritiser for this meeting?"


class SlowModel:
    """An understanding model that answers after `delay` seconds (60: never, in a test's time), with `answer` (a JSON
    string, or a callable of the prompt). Records each prompt it was given."""

    def __init__(self, delay: float, answer: Any = "") -> None:
        self.delay = delay
        self.answer = answer
        self.prompts: list[str] = []

    async def complete(self, messages: list[Any], **_kw: Any) -> Completion:
        self.prompts.append("\n".join(str(getattr(m, "content", "")) for m in messages))
        await asyncio.sleep(self.delay)
        text = self.answer(self.prompts[-1]) if callable(self.answer) else self.answer
        return Completion(text=text, provider="fake", model="fake-model")


def understood(action: str, reply: str = "", **more: Any) -> str:
    return json.dumps({"action": action, "reply": reply, "confidence": 0.9, **more})


def with_model(manager: Any, model: SlowModel, *, hold: float = 0.3, limit: float = 1.5) -> None:
    """The manager's understanding step is `model`; the watchdog's times are short for the test."""
    manager.router = IntentRouter(lambda: model, timeout_s=60)
    manager.hold_s = hold
    manager.turn_limit_local_s = limit
    manager.turn_limit_cloud_s = limit


def her_lines(wire: Any, start: int = 0) -> list[str]:
    return [t for w, t in says(wire)[start:] if w == HOST]


async def answered(path: str, session: Any, wire: Any, manager: Any, text: str, timeout: float = 10) -> list[str]:
    """Her lines for the turn: typed, the outcome's reply after any line said meanwhile (the holding line); voice,
    every line she says until the turn is over."""
    mark = len(says(wire))
    if path == "typed":
        # typed: the holding line is a lane event (the screen shows it); the record has it as her line
        lines = manager.session(session.session_id).situation.lines
        before = list(lines)
        outcome = await asyncio.wait_for(manager.turn(session.session_id, text), timeout)
        held = [x.text for x in lines if x.speaker == "advisor" and all(x is not b for b in before)]
        return [*[x for x in held if x in HOLD_LINES], outcome.reply]
    await asyncio.wait_for(owner(path, session, wire, manager, text), timeout)
    await wait_for(lambda: bool(her_lines(wire, mark)), timeout)
    await settled(wire, session)
    return her_lines(wire, mark)


# --- 1. every owner turn gets an answer -----------------------------------------------------------------------------
@pytest.mark.parametrize("path", PATHS)
async def test_a_model_that_never_answers_gets_a_holding_line_then_the_fallback(finance: Any, path: str) -> None:
    """11 Dec: "I want to start the Dubai office." got nothing on Local qwen3:8b, then "Please speak up." got nothing.
    Now: no line out after `hold_s` (3 s; 0.3 here) -> "One moment."; no answer at the hard limit (25 s local; 1.5
    here) -> "Sorry, I lost that. Could you say it once more?". Never silence."""
    session, wire, manager = await home(finance)
    try:
        with_model(manager, SlowModel(60))
        lines = await answered(path, session, wire, manager, "I want to start the Dubai office.")
        assert lines[0] in HOLD_LINES, lines
        assert lines[-1] == LOST_IT, lines
        state = manager.session(session.session_id)
        assert state.situation.last_rule == "timeout"
        again = await answered(path, session, wire, manager, "I want to start the Dubai office.")
        assert again[0] in HOLD_LINES and again[0] != lines[0], (lines, again)  # never the same holding line twice
        assert again[-1] and again[-1] != LOST_IT, again  # nor the same fallback
    finally:
        await session.close()


@pytest.mark.parametrize("path", PATHS)
async def test_a_slow_model_gets_one_holding_line_and_its_answer(finance: Any, path: str) -> None:
    session, wire, manager = await home(finance)
    try:
        reply = "Opening in Dubai starts with the licence. Which free zone are you looking at?"
        with_model(manager, SlowModel(0.6, understood("chat", reply)))
        lines = await answered(path, session, wire, manager, "I want to start the Dubai office.")
        assert lines[0] in HOLD_LINES and sum(x in HOLD_LINES for x in lines) == 1, lines
        assert any("free zone" in x for x in lines[1:]), lines
        assert LOST_IT not in lines
    finally:
        await session.close()


@pytest.mark.parametrize("path", PATHS)
async def test_a_quick_model_gets_no_holding_line(finance: Any, path: str) -> None:
    session, wire, manager = await home(finance)
    try:
        with_model(manager, SlowModel(0.0, understood("chat", "Dubai rents are high. Which area?")), hold=1.0)
        lines = await answered(path, session, wire, manager, "Tell me about Dubai rents.")
        assert not any(x in HOLD_LINES for x in lines), lines
    finally:
        await session.close()


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize(
    ("said", "model_says", "line"),
    [
        ("Yes.", understood("backchannel"), NOTHING_OPEN),
        ("Yes.", understood("none"), NOTHING_OPEN),
        ("Yes, that's it.", understood("chat", ""), NOTHING_OPEN),
        ("We'd want it running before March.", understood("chat", ""), LOST_IT),
    ],
    ids=["yes_backchannel", "yes_none", "yes_thats_it_empty", "before_march_empty"],
)
async def test_a_turn_the_model_takes_with_nothing_to_say_still_gets_a_line(
    finance: Any, path: str, said: str, model_says: str, line: str
) -> None:
    """--local, 11 Dec: "Yes." got nothing in 60 s (b1_local_natural); "We'd want it running before March" and "Yes,
    that's it" got no answer in 240 s. The model's reply was empty (a backchannel, "none", or a reply the gate or the
    loop guard emptied), so nothing was said. Now she keeps the thread."""
    session, wire, manager = await home(finance)
    try:
        with_model(manager, SlowModel(0.0, model_says), hold=5.0)
        lines = await answered(path, session, wire, manager, said)
        assert lines and lines[-1].strip(), lines  # never silence
        assert lines[-1] in (line, SAY_AGAIN) or line == NOTHING_OPEN, lines
    finally:
        await session.close()


@pytest.mark.parametrize("path", PATHS)
async def test_please_speak_up_is_answered_by_rule(finance: Any, path: str) -> None:
    session, wire, manager = await home(finance)
    try:
        with_model(manager, SlowModel(60))
        assert app_request("Please speak up.") and app_request("I can't hear you.")
        brief, reply = await asyncio.wait_for(turn_text(path, session, wire, manager, "Please speak up."), 5)
        assert brief["rule"] == "app" and brief["advisor_calls"] == 0, brief
        assert reply.startswith("Sorry, I'm here."), reply
    finally:
        await session.close()


@pytest.mark.parametrize("path", PATHS)
async def test_two_turns_while_the_model_is_slow_are_both_answered(finance: Any, path: str) -> None:
    """A turn said while another is being worked out is not lost: each gets its own answer."""
    session, wire, manager = await home(finance)
    try:
        reply = "Let's start with the licence. Which free zone?"
        with_model(manager, SlowModel(0.5, understood("chat", reply)), hold=5.0)
        mark = len(says(wire))
        if path == "typed":
            first, second = await asyncio.wait_for(
                asyncio.gather(
                    manager.turn(session.session_id, "I want to start the Dubai office."),
                    manager.turn(session.session_id, "Please speak up."),
                ),
                10,
            )
            assert first.reply and second.reply, (first, second)
        else:
            await spoken(session, "I want to start the Dubai office.")
            await spoken(session, "Please speak up.")
            await wait_for(lambda: len(her_lines(wire, mark)) >= 2, 10)
            await settled(wire, session)
            lines = her_lines(wire, mark)
            assert any(x.startswith("Sorry, I'm here.") for x in lines), lines
            assert any("free zone" in x or x in (LOST_IT, NOTHING_OPEN) for x in lines), lines
    finally:
        await session.close()


def test_the_hard_limit_is_local_or_cloud(finance: Any) -> None:
    from app.config import Settings

    s = Settings(_env_file=None)
    assert (s.turn_hold_s, s.turn_limit_local_s, s.turn_limit_cloud_s) == (6.0, 25.0, 10.0)  # B1e item 4: 6 s


# --- 2. the model turn sees the record ------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "said",
    [
        "I asked you, are you on local model now?",
        "I'm asking you: are you on the local model?",
        "Did you switch?",
        "Did you switch to local?",
        "Have you changed over to the local model?",
        "Which model now?",
        "What model are you on now?",
    ],
)
def test_status_questions_in_more_words(said: str) -> None:
    assert status_question(said), said
    assert app_request(said), said


@pytest.mark.parametrize("said", ["Did you switch the team?", "Which business model now?", "I asked you about rents."])
def test_not_status_questions(said: str) -> None:
    assert not status_question(said), said


def test_a_yes_to_her_own_question_about_the_model_is_a_status_turn() -> None:
    asked = Asked(kind="open", text="Are you asking if we're on the local model now?")
    for said in ["Yeah, you could answer that.", "Yes.", "Yes, tell me.", "Answer that."]:
        assert status_follow_up(asked, said), said
    assert not status_follow_up(asked, "No, forget it.")
    assert not status_follow_up(asked, "Why would I?")
    other = Asked(kind="open", text="Are you doing this to cut costs?")
    assert not status_follow_up(other, "Yeah, you could answer that.")
    assert not status_follow_up(None, "Yes.")


@pytest.mark.parametrize("path", PATHS)
async def test_i_asked_you_is_answered_from_the_record(finance: Any, path: str) -> None:
    """11 Dec: "Are you on local model now?" was answered right, but "I asked you, are you on local model now?" got
    "I'm sorry for the confusion. Are you asking if…". Now both are status turns, by rule."""
    session, wire, manager = await home(finance)
    try:
        with_model(manager, SlowModel(60))
        brief, reply = await asyncio.wait_for(
            turn_text(path, session, wire, manager, "I asked you, are you on local model now?"), 5
        )
        assert brief["rule"] == "status" and brief["advisor_calls"] == 0, brief
        assert reply.startswith("We're on the local model"), reply
    finally:
        await session.close()


@pytest.mark.parametrize("path", PATHS)
async def test_the_status_asked_again_is_never_the_same_line(finance: Any, path: str) -> None:
    """The founder asks again ("I asked you, ...", "Did you switch?", "Which model now?"): the same status in other
    words, never a line said again (the simulator counts that a loop)."""
    session, wire, manager = await home(finance)
    try:
        replies = []
        for said in ["Are you on local model now?", "I asked you, are you on local model now?", "Did you switch?",
                     "Which model now?", "Which model now?"]:  # fmt: skip
            brief, reply = await asyncio.wait_for(turn_text(path, session, wire, manager, said), 5)
            assert brief["rule"] == "status", brief
            assert "local model" in reply, reply
            replies.append(reply)
        assert len(set(replies[:4])) == 4, replies
        assert all(a != b for a, b in itertools.pairwise(replies)), replies
    finally:
        await session.close()


@pytest.mark.parametrize("path", PATHS)
async def test_yeah_you_could_answer_that_answers_her_own_question(finance: Any, path: str) -> None:
    """11 Dec: after her "Are you asking if we're on the local model now?", "Yeah, you could answer that." got "That's
    a big step. Are you doing this because you want more control…". The owner's yes to her own question about the
    model is answered: the status line."""
    session, wire, manager = await home(finance)
    try:
        with_model(manager, SlowModel(60))
        state = manager.session(session.session_id)
        state.asked = Asked(kind="open", text="Are you asking if we're on the local model now?")
        brief, reply = await asyncio.wait_for(
            turn_text(path, session, wire, manager, "Yeah, you could answer that."), 5
        )
        assert brief["rule"] == "status" and brief["advisor_calls"] == 0, brief
        assert reply.startswith("We're on the local model"), reply
        assert "big step" not in reply
    finally:
        await session.close()


def test_the_record_summary_has_what_the_model_needs() -> None:
    sit = Situation(session_id="s")
    sit.place = "home"
    sit.model.mode, sit.model.model = "local", "qwen3:8b"
    sit.say("owner", "I want to start the Dubai office.")
    sit.say("advisor", "Which free zone are you looking at?")
    sit.waiting = Asked(kind="open", text="Which free zone are you looking at?")
    summary = sit.summary()
    assert "Model in use: local, qwen3:8b" in summary, summary
    assert 'Her open question: open: "Which free zone are you looking at?"' in summary, summary
    assert "Last lines (newest last):" in summary and "Dubai office" in summary, summary
    assert "Place: home" in summary or "home" in summary.lower(), summary


@pytest.mark.parametrize("path", PATHS)
async def test_the_one_model_call_gets_the_record_and_stays_on_the_thread(finance: Any, path: str) -> None:
    """A rewording fake model that answers only from the record in its prompt: a follow-up to her own question is
    answered in context."""
    session, wire, manager = await home(finance)
    try:

        def reads_the_record(prompt: str) -> str:
            parts = prompt.split("## Situation record", 1)
            record = parts[1].split("## ", 1)[0] if len(parts) == 2 else ""
            if "free zone" in record and "Her open question" in record:
                return understood("chat", "Then DMCC is a good fit for a trading office. Shall we look at the costs?")
            return understood("chat", "That's a big step. Why now?")

        model = SlowModel(0.0, reads_the_record)
        with_model(manager, model, hold=5.0)
        state = manager.session(session.session_id)
        state.situation.say("owner", "I want to start the Dubai office.")
        state.situation.say("advisor", "Which free zone are you looking at?")
        state.asked = Asked(kind="open", text="Which free zone are you looking at?")
        lines = await answered(path, session, wire, manager, "Probably DMCC, it's for trading.")
        assert any("DMCC is a good fit" in x for x in lines), lines
        assert model.prompts and "## Situation record" in model.prompts[-1]
        assert "Model in use: local" in model.prompts[-1]
    finally:
        await session.close()


# --- 3. talk to an agent already seated -----------------------------------------------------------------------------
@pytest.mark.parametrize("path", PATHS)
async def test_speak_to_the_agent_who_just_sat_down(finance: Any, path: str) -> None:
    """11 Dec: "I want to speak to Prioritiser." right after "Prioritiser here." got no answer. Now: one short line,
    the floor with the Prioritiser."""
    session, wire, manager, _voices = await at_the_table(finance)
    try:
        await owner(path, session, wire, manager, ADD_PRIORITISER)
        state = manager.session(session.session_id)
        assert state.floor.talking_to == "prioritiser"
        _brief, reply = await turn_text(path, session, wire, manager, "I want to speak to Prioritiser.")
        assert reply == "Go ahead, Prioritiser's listening.", reply
        assert state.floor.talking_to == "prioritiser"
        _brief, again = await turn_text(path, session, wire, manager, "I want to speak to the Prioritiser.")
        assert again and again != reply, again  # never the same line twice in a row
    finally:
        await session.close()


# --- 4. "I covered that earlier" only for the same question ---------------------------------------------------------
def test_covered_earlier_only_when_the_same_question_is_asked_again() -> None:
    """11 Dec: People & Ops answered a new turn with "I covered that earlier: Key person: The future Dubai Office Lead
    (needs to be identified) First steps: 1." Now: a new question is answered with the answer; only the same question
    asked again gets the recap, and the recap never ends mid-list."""
    guard = floor_mod.Floor()
    line = "Key person: The future Dubai Office Lead (needs to be identified) First steps: 1. Find a lead. 2. Lease."
    assert guard.guard("people_ops", line, answer=True, question="Who leads Dubai?") == line
    assert guard.guard("advisor", "People & Ops?") == "People & Ops?"
    new = guard.guard("people_ops", line, answer=True, question="What does the visa process look like?")
    assert new == line, new
    assert guard.guard("advisor", "People & Ops?") == "People & Ops?"
    same = guard.guard("people_ops", line, answer=True, question="Who leads Dubai?")
    assert same is not None and same.startswith("I covered that earlier"), same
    assert "First steps: 1" not in same and not same.rstrip().endswith("1."), same
    # a new question straight after: the answer is said again, never dropped as a repeat
    assert guard.guard("people_ops", line, answer=True, question="And the office lease?") == line
    assert guard.asked_again(line, "And the hiring plan?") == line
    assert guard.asked_again(line, "Who leads Dubai?").startswith("I covered that earlier")


def test_another_agent_never_repeats_a_line_for_a_new_question() -> None:
    """The new-question exemption is the same agent's: another agent saying the same words again is still caught
    (floor_6dec_pm: the Financial Analyst repeated Devil's Advocate's "Nothing new from me ..." word for word)."""
    guard = floor_mod.Floor()
    line = floor_mod.NOTHING_MORE
    assert guard.guard("devils_advocate", line, answer=True, question="Comment on that?") == line
    assert guard.guard("advisor", "Sure, I'll hand over to the Financial Analyst.") is not None
    again = guard.guard("financial_analyst", line, answer=True, question="Answer my question.")
    assert again != line, again


def test_a_recap_never_ends_mid_list() -> None:
    line = "Key person: The future Dubai Office Lead (needs to be identified) First steps: 1. Find a lead. 2. Lease."
    assert floor_mod.recap(line) == "Key person: The future Dubai Office Lead (needs to be identified)."
    assert floor_mod.recap("1. Hire first. 2. Then lease.") == "Hire first."


# --- 5. the owner's answer to her open question comes first ---------------------------------------------------------
@pytest.mark.parametrize("path", PATHS)
async def test_the_close_reminder_never_jumps_ahead_of_the_owner(finance: Any, path: str) -> None:
    """--local, 11 Dec (2): at "Shall I write the memo, or keep this open for later?" the next line was her reminder
    ("Memo, or keep it open for later?") instead of acting on the owner's answer. The silence is counted from the
    question heard, and an owner turn (said, or still being worked out) means no reminder; the answer is acted on."""
    from app.voice import boardroom
    from tests.test_meeting_golden import say, texts

    session, wire, manager, _voices = await at_the_table(finance, close_remind_s=0.4)
    try:
        session.tts.ms_per_word = 100.0  # the summary and its question take a while to play out
        await say(session, "Close the meeting.")
        await wait_for(lambda: any(t.endswith(boardroom.CLOSE_ASK) for t in texts(wire)), 20)
        mark = len(texts(wire))
        await wait_for(lambda: not session.speaking() and session._current is None, 30)  # the question heard
        await asyncio.sleep(0.15)  # the owner answers well inside the reminder's silence
        with_model(manager, SlowModel(1.0, understood("chat", "Fine. Let's think it over.")), hold=5.0, limit=5.0)
        if path == "voice":
            await spoken(session, "Hmm, what would you do here?")
        else:
            await say(session, "Hmm, what would you do here?")
        await asyncio.sleep(1.6)
        assert boardroom.CLOSE_REMIND not in texts(wire)[mark:], texts(wire)[mark:]
        await (spoken(session, "Keep it open.") if path == "voice" else say(session, "Keep it open."))
        await asyncio.sleep(1.0)
        after = texts(wire)[mark:]
        assert boardroom.CLOSE_REMIND not in after, after
        assert manager.session(session.session_id).asked is None or (
            manager.session(session.session_id).asked.kind != "close_next"
        ), after
    finally:
        await session.close()
