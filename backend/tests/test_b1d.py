"""B1d of Context & deliberation: finishing B1 (docs/design/CONTEXT_DELIBERATION.md parts 1, 2, 9). Fake providers.

Founder voice test on local qwen3:8b (11 Dec, on 383734f). Each item goes through the turn step (rules first, at most
one model call) and is tested through the voice path (the fake recogniser hears the words) and the typed path
(`ConversationManager.turn`); each test fails on 383734f and passes now (guards are marked as such).

1. Naming an agent in a meeting gives it the floor AT THE TABLE; a separate one-to-one only when asked for.
2. Complaints, corrections and instructions are never a new decision; nothing is parked unless the owner asks.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from app.conversation import turn_step
from app.conversation.manager import PARK_IT
from app.voice import boardroom
from app.voice.cast import HOST
from app.voice.session import MODEL_LOCAL
from tests.test_b1_turn_step import PATHS
from tests.test_b1c import SlowModel, with_model
from tests.test_fix_round11 import at_the_table, settled, spoken
from tests.test_m7g2b import finance as finance_fixture
from tests.test_meeting_golden import says
from tests.test_voice_round2 import wait_for

finance = finance_fixture
FA = "financial_analyst"
NEW_QUESTION = "That's a new question."


def _said(prompt: str) -> str:
    return prompt.split("## The owner just said\n", 1)[-1].split("\n\nReturn the JSON", 1)[0].strip()


def decides_everything(prompt: str) -> str:
    """An understanding model like qwen3:8b on 11 Dec: every owner turn is a new decision."""
    said = _said(prompt)
    return json.dumps({"action": "new_decision", "reply": "", "decision": said, "confidence": 0.9})


def decides_singapore(prompt: str) -> str:
    said = _said(prompt)
    if "Singapore" in said:
        return json.dumps({"action": "new_decision", "reply": "", "decision": said, "confidence": 0.9})
    return json.dumps({"action": "chat", "reply": "Okay.", "confidence": 0.9})


async def turn(path: str, session: Any, wire: Any, manager: Any, text: str) -> tuple[list[tuple[str, str]], Any]:
    """The owner's turn; (every line said for it, the typed outcome or None)."""
    mark = len(says(wire))
    if path == "typed":
        outcome = await asyncio.wait_for(manager.turn(session.session_id, text), 20)
        await asyncio.sleep(0.5)
        lines = [*says(wire)[mark:]]
        if outcome.reply:
            lines.insert(0, (HOST, outcome.reply))
        return lines, outcome
    heard_all(session)
    await spoken(session, text)
    await asyncio.sleep(0.3)
    await settled(wire, session)
    return says(wire)[mark:], None


def heard_all(session: Any) -> None:
    """The owner speaks after hearing everything said (as on the PC): the fake voice's audio clock runs ahead of the
    test, so lines long said would count as unheard and be said again after the turn."""
    session._playing.clear()
    session.speaking_until = 0.0
    said = {m.get("text") for m in session_wire(session).of("say")}
    waiting = []
    while not session._says.empty():
        waiting.append(session._says.get_nowait())
    for item in waiting:
        if item.text not in said:  # lines said already and queued again by the fast clock: not said twice
            session._says.put_nowait(item)


def session_wire(session: Any) -> Any:
    return session.send.__self__


def texts(lines: list[tuple[str, str]]) -> str:
    return " | ".join(t for _w, t in lines)


# --- 2. complaints are never a new decision; never parked unless asked ------------------------------------------------
@pytest.mark.parametrize(
    "said",
    [
        "Don't ask me that question again… tell me whether we have money or not.",
        "Don't ask me that question again. Just tell me whether we have money or not.",
        "I already told you. Who would run the office?",
        "That's not what I asked.",
        "Stop asking me that.",
        "Just tell me whether we can afford it.",
    ],
)
def test_complaints_are_the_complaint_rule(said: str) -> None:
    assert turn_step.complaint(said)


@pytest.mark.parametrize(
    "said",
    ["Should we stop asking customers for deposits?", "Tell me about Dubai rents.", "I want to open a Dubai office."],
)
def test_business_questions_are_not_complaints(said: str) -> None:
    """Guard: a decision of the owner's business is never taken as a complaint."""
    assert not turn_step.complaint(said)


def test_what_a_complaint_still_asks_for() -> None:
    rest = turn_step.complaint_rest("Don't ask me that question again. Just tell me whether we have money or not.")
    assert rest == "Tell me whether we have money or not."
    assert turn_step.complaint_rest("Don't ask me that question again.") == ""


@pytest.mark.parametrize("said", ["No, this one first.", "Switch topics later.", "I want this new one answered."])
def test_park_only_when_the_owner_asks_to_park(said: str) -> None:
    """11 Dec: "switch", "this one", "new one" alone parked Dubai. Only "park" (or "start this one") parks."""
    assert not PARK_IT.search(said)
    assert PARK_IT.search("Park it and start this one.")


@pytest.mark.parametrize("path", PATHS)
async def test_a_complaint_in_the_meeting_is_answered_never_a_new_question(finance: Any, path: str) -> None:
    """11 Dec: "Don't ask me that question again… tell me whether we have money or not." got "That's a new question…
    park it?", Dubai was parked, and "So the question is: Don't ask me that question again…". Now: the money question
    is answered at the table (the Financial Analyst), the meeting stays open, nothing is parked or proposed."""
    session, wire, manager, _voices = await at_the_table(finance)
    try:
        with_model(manager, SlowModel(0.0, decides_everything), hold=3, limit=8)
        state = manager.session(session.session_id)
        said = "Don't ask me that question again. Just tell me whether we have money or not."
        lines, outcome = await turn(path, session, wire, manager, said)
        assert NEW_QUESTION not in texts(lines), lines
        assert "So the question is" not in texts(lines), lines
        assert state.situation.last_rule == "complaint"
        assert state.asked is None or state.asked.kind != "new_question"
        assert state.floor.in_meeting and state.floor.pending is None and manager.kept_meeting is None
        if path == "voice":
            await wait_for(lambda: any(w == FA for w, _t in says(wire)[-6:]), 15)
        else:
            assert outcome.talking_to == FA and outcome.started_run, outcome
        assert state.situation.advisor_calls == 0  # a rule's turn: no model call
    finally:
        await session.close()


@pytest.mark.parametrize("path", PATHS)
async def test_a_complaint_on_home_is_never_restated_as_the_decision(finance: Any, path: str) -> None:
    from tests.test_b1_turn_step import home

    session, wire, manager = await home(finance)
    try:
        with_model(manager, SlowModel(0.0, decides_everything), hold=3, limit=8)
        lines, _outcome = await turn(path, session, wire, manager, "Don't ask me that question again.")
        assert "So the question is" not in texts(lines) and "Is that right?" not in texts(lines), lines
        assert any("won't ask again" in t for _w, t in lines), lines
        state = manager.session(session.session_id)
        assert state.asked is None
    finally:
        await session.close()


@pytest.mark.parametrize("path", PATHS)
async def test_not_parked_unless_asked(finance: Any, path: str) -> None:
    """At "Shall we finish Dubai first, or park it and start this one?", "No, I meant this one, the money question."
    is not a park (11 Dec: "this one" parked Dubai)."""
    session, wire, manager, _voices = await at_the_table(finance)
    try:
        with_model(manager, SlowModel(0.0, decides_singapore), hold=3, limit=8)
        state = manager.session(session.session_id)
        lines, _o = await turn(path, session, wire, manager, "Should we hire a head of sales in Singapore?")
        assert NEW_QUESTION in texts(lines), lines
        await turn(path, session, wire, manager, "No, I meant this one, the money question.")
        assert state.floor.in_meeting and manager.kept_meeting is None
    finally:
        await session.close()


# --- 1. naming an agent gives it the floor at the table ---------------------------------------------------------------
async def _parked_with_a_proposal(finance: Any, path: str) -> tuple[Any, Any, Any, Any]:
    """The founder's state on 11 Dec: the meeting parked for a new question whose team waits for a yes, in the
    boardroom (here by an explicit park)."""
    session, wire, manager, _voices = await at_the_table(finance)
    with_model(manager, SlowModel(0.0, decides_singapore), hold=3, limit=8)
    await turn(path, session, wire, manager, "Should we hire a head of sales in Singapore?")
    await turn(path, session, wire, manager, "Park it and start this one.")
    state = manager.session(session.session_id)
    assert state.floor.pending is not None and manager._pending_agreement(manager._running(state))
    return session, wire, manager, state


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize(
    "said",
    [
        "Financial Analyst, do you think we can spend that kind of money?",
        "I want to speak to the Financial Analyst.",
    ],
)
async def test_naming_an_agent_gives_the_floor_at_the_table(finance: Any, path: str, said: str) -> None:
    """11 Dec: "Financial Analyst, do you think we can spend that kind of money?" opened a separate one-to-one ("I'll
    hold the decision until you're back with me"). Now the agent answers at the table; the proposal still waits."""
    session, wire, manager, state = await _parked_with_a_proposal(finance, path)
    try:
        lines, outcome = await turn(path, session, wire, manager, said)
        assert boardroom.PAUSED not in texts(lines), lines
        assert not state.floor.pending.paused
        assert state.floor.talking_to == FA
        if path == "typed":
            assert outcome.talking_to == FA
        else:
            await wait_for(lambda: any(w == FA for w, _t in says(wire)[-4:]), 15)
    finally:
        await session.close()


@pytest.mark.parametrize("path", PATHS)
async def test_a_separate_one_to_one_only_when_asked(finance: Any, path: str) -> None:
    """Guard of the founder's rule: "separately", "one-to-one", "in another room", "privately" still give one."""
    session, wire, manager, state = await _parked_with_a_proposal(finance, path)
    try:
        lines, _o = await turn(path, session, wire, manager, "I want to speak to the Financial Analyst privately.")
        assert state.floor.talking_to == FA
        assert state.floor.pending is not None and state.floor.pending.paused, lines
    finally:
        await session.close()


@pytest.mark.parametrize("path", PATHS)
async def test_in_an_open_meeting_the_agent_answers_at_the_table(finance: Any, path: str) -> None:
    """Guard: in an open meeting the named agent answers there; the seats stay the meeting's."""
    session, wire, manager, _voices = await at_the_table(finance)
    try:
        state = manager.session(session.session_id)
        seats = list(state.floor.seats() or [])
        lines, _o = await turn(path, session, wire, manager, "Financial Analyst, can we spend that kind of money?")
        assert boardroom.PAUSED not in texts(lines)
        assert state.floor.in_meeting and state.floor.seats() == seats and state.floor.talking_to == FA
    finally:
        await session.close()


# --- 6. close phrasings go to the close flow by rule ------------------------------------------------------------------
def chat(line: str) -> Any:
    return lambda _prompt: json.dumps({"action": "chat", "reply": line, "confidence": 0.9})


@pytest.mark.parametrize(
    "said",
    [
        "Let's close this meeting.",
        "I think we can close this meeting now.",
        "Let's close this meeting then.",
        "Advisor, let's close this meeting.",
        "Okay, let's close this meeting, Advisor.",
    ],
)
def test_close_phrasings_are_the_close_rule(said: str) -> None:
    assert boardroom.meeting_command(said) == "close"


@pytest.mark.parametrize("path", PATHS)
async def test_lets_close_this_meeting_closes_with_her_question_open(finance: Any, path: str) -> None:
    """11 Dec: "Let's close this meeting." got "Fair enough. What's making you decide now?" (her open question took
    it). Now the close flow, by rule, whatever she had asked."""
    session, wire, manager, _voices = await at_the_table(finance)
    try:
        with_model(manager, SlowModel(0.0, chat("Fair enough. What's making you decide now?")), hold=3, limit=8)
        state = manager.session(session.session_id)
        await turn(path, session, wire, manager, "I'm thinking about the timing.")
        assert state.asked is not None and state.asked.kind == "open"
        lines, _o = await turn(path, session, wire, manager, "Okay, let's close this meeting, Advisor.")
        assert "What's making you decide now?" not in texts(lines), lines
        assert state.situation.last_rule == "close"
        assert any(boardroom.CLOSE_OPEN in t or "Shall I write the memo" in t for _w, t in lines), lines
    finally:
        await session.close()


# --- 7. "talk to you later" -------------------------------------------------------------------------------------------
@pytest.mark.parametrize("path", PATHS)
async def test_talk_to_you_later_pauses(finance: Any, path: str) -> None:
    """11 Dec: "I want to talk to you later. Not now." got "Sorry, I lost that.". Now: "Of course. I'll be here when
    you're ready." and a pause (no prompt, no agenda) until the owner speaks again."""
    session, wire, manager, _voices = await at_the_table(finance)
    try:
        with_model(manager, SlowModel(60), hold=3, limit=8)  # a model that never answers: the rule needs none
        state = manager.session(session.session_id)
        lines, _o = await turn(path, session, wire, manager, "I want to talk to you later. Not now.")
        assert [t for _w, t in lines] == ["Of course. I'll be here when you're ready."], lines
        assert state.paused and state.situation.last_rule == "later" and state.situation.advisor_calls == 0
        assert state.floor.in_meeting  # the meeting is kept as it is
    finally:
        await session.close()


# --- 8. a correction about how the app behaves ------------------------------------------------------------------------
@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize(
    "said", ["Next time, make sure I get an answer directly.", "From now on, answer me directly. Don't confirm."]
)
async def test_a_correction_is_acknowledged_never_reconfirmed(finance: Any, path: str, said: str) -> None:
    """11 Dec: "Next time, make sure I get an answer directly…" got "Is that right?", then "Sorry, I'm not quite with
    you" twice. Now "Understood." and carry on."""
    from tests.test_b1_turn_step import home

    session, wire, manager = await home(finance)
    try:
        confirm = json.dumps({"action": "confirm_intent", "reply": "So the question is that. Is that right?",
                              "decision": said, "confidence": 0.9})  # fmt: skip
        with_model(manager, SlowModel(0.0, confirm), hold=3, limit=8)
        lines, _o = await turn(path, session, wire, manager, said)
        assert [t for _w, t in lines if t != MODEL_LOCAL] == ["Understood."], lines
        state = manager.session(session.session_id)
        assert state.asked is None and state.situation.advisor_calls == 0
    finally:
        await session.close()


# --- 9. yes + a status question ---------------------------------------------------------------------------------------
@pytest.mark.parametrize("path", PATHS)
async def test_yes_and_a_status_question(finance: Any, path: str) -> None:
    """11 Dec: "Yeah. Are we on the local model now?" got her confirmation question again. Now the yes is taken and
    the status is answered from the record."""
    from tests.test_b1_turn_step import home

    session, wire, manager = await home(finance)
    try:
        with_model(manager, SlowModel(0.0, chat("Do you want the team to look at Dubai?")), hold=3, limit=8)
        state = manager.session(session.session_id)
        await turn(path, session, wire, manager, "I'm thinking about Dubai.")
        assert state.asked is not None
        lines, _o = await turn(path, session, wire, manager, "Yeah. Are we on the local model now?")
        said = texts(lines)
        assert "We're on" in said or "We're still on" in said or "Yes, it's" in said, lines
        assert "Do you want the team to look at Dubai?" not in said, lines
        assert state.situation.last_rule == "status"
    finally:
        await session.close()
