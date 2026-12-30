"""B3 Part 0: the founder's retests of PR #27 (14 Dec 21:25-21:50 IST, cloud Groq). Fake providers only, never a real
key. Each test fails on main 629a9e0 unless it is marked as a guard. Causes in HANDOVER ("B3 Part 0: causes").
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app.conversation import room
from app.conversation.manager import ASK_WHO, NO_MEETING_OPEN, RESTART_OFFER, ConversationManager
from tests.test_b1e import say
from tests.test_fix_round11 import at_the_table, settled
from tests.test_m7g2b import finance as finance_fixture

finance = finance_fixture
HAND_OVER = "Sure, I'll hand over to"
NEVER = (ASK_WHO, RESTART_OFFER, "didn't follow", "Add .", "That's a new question", "Got it", "Is that right?")


def _clean(lines: list[str]) -> None:
    bad = [t for t in lines for n in NEVER if n in t]
    assert not bad, bad


def _texts(said: list[tuple[str, str]]) -> list[str]:
    return [t for _s, t in said]


# --- 0.1 a role that does not exist ---------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("words", "role"),
    [
        ("Is there a political analyst in Dubai who can also participate?", "political analyst"),
        ("Can you get the political analyst in the boardroom?", "political analyst"),
        ("Can I talk to a tax lawyer?", "tax lawyer"),
        ("Can we get the Financial Analyst in the boardroom?", None),  # guard: an agent we have
        ("Do we have money to appoint a remote rep in Dubai?", None),  # guard: a business question
        ("Can I get the Prioritiser?", None),  # guard
    ],
)
def test_0_1_a_role_the_team_does_not_have_is_known(words: str, role: str | None) -> None:
    assert room.missing_role(words, ConversationManager.agent_named) == role


def test_0_1_the_line_offers_the_closest_agents_by_role_card() -> None:
    line = room.no_such_line("political analyst")
    assert line == "We don't have a political analyst. Arjun covers rules and tax, Leo the market. Want one of them?"


@pytest.mark.asyncio
async def test_0_1_the_founders_lines_in_the_boardroom(finance: Any) -> None:
    """21:3x: "Who would you like to hear from?", "Restart with your change?", "Add .", then "didn't follow". Now one
    line with the closest agents; "Leo" then gives Leo the floor; the second phrasing gets the same line."""
    session, wire, manager, _ = await at_the_table(finance)
    try:
        said = _texts(await say(session, wire, "Is there a political analyst in Dubai who can also participate?"))
        assert any(t.startswith("We don't have a political analyst.") for t in said), said
        _clean(said)
        said = _texts(await say(session, wire, "Leo"))
        _clean(said)
        assert manager.session(session.session_id).floor.talking_to == "market_scout", said
        assert not any(HAND_OVER in t for t in said), said
        said = _texts(await say(session, wire, "Can you get the political analyst in the boardroom?"))
        assert any(t.startswith("We don't have a political analyst.") for t in said), said
        _clean(said)
        said = _texts(await say(session, wire, "Is there a political analyst who can join?"))
        assert any(t.startswith("There's still no political analyst") for t in said), said  # asked right again
        _clean(said)
    finally:
        await session.close()


# --- 0.2 the boardroom never opens with no agreed team -------------------------------------------------------------
@pytest.mark.asyncio
async def test_0_2_take_me_to_the_boardroom_agrees_the_team_proposed(finance: Any) -> None:
    """21:3x: "Take me to the boardroom." while the team proposal waited opened the room with no team run; "Close the
    meeting, Meera." then got "There's no meeting open." while the boardroom showed the topic and seats."""
    from tests.test_meeting_golden import DEEPER, DUBAI, golden, said_after, texts
    from tests.test_meeting_golden import say as typed
    from tests.test_voice_round2 import wait_for

    session, wire, manager, _ = golden(finance)
    await session.start()
    try:
        await typed(session, DUBAI)
        await said_after(wire, 0, lambda t: t.endswith(DEEPER), 15)
        await typed(session, "Yes")
        await said_after(wire, 0, lambda t: t.endswith("Anyone else, or fewer?"), 15)
        state = manager.session(session.session_id)
        run = manager.orchestrator.runs[state.run_id]
        await typed(session, "Take me to the boardroom.")
        await wait_for(lambda: run.approval.is_set(), 5)
        assert run.approved, "the team proposed was not agreed"
        await wait_for(lambda: state.floor.seats() is not None, 10)
        assert set(state.floor.seats() or []) >= {"financial_analyst", "market_scout"}
        mark = len(texts(wire))
        await typed(session, "Close the meeting, Meera.")
        await wait_for(lambda: len(texts(wire)) > mark, 10)
        assert NO_MEETING_OPEN not in texts(wire)[mark:], texts(wire)[mark:]
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_0_2_close_in_the_boardroom_with_no_meeting_never_says_no_meeting_open(finance: Any) -> None:
    """The record never says "There's no meeting open" while the boardroom is open (a one-to-one there)."""
    from tests.test_meeting_golden import golden
    from tests.test_meeting_golden import say as typed
    from tests.test_meeting_golden_g33 import turn

    session, wire, manager, _ = golden(finance)
    await session.start()
    try:
        await turn(session, wire, "I want to speak to Leo.")
        await settled(wire, session)
        manager.session(session.session_id).in_boardroom = True
        said = await turn(session, wire, "Close the meeting, Meera.")
        assert NO_MEETING_OPEN not in said, said
        assert manager.session(session.session_id).floor.talking_to is None
        await typed(session, "Thanks")
    finally:
        await session.close()


# --- 0.3 the old hand-over line --------------------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_0_3_in_the_boardroom_an_agent_not_seated_joins_and_a_seated_one_just_answers(finance: Any) -> None:
    from tests.test_meeting_golden import golden
    from tests.test_meeting_golden_g33 import turn

    session, wire, manager, _ = golden(finance)
    await session.start()
    try:
        await turn(session, wire, "I want to speak to Leo.")
        await settled(wire, session)
        state = manager.session(session.session_id)
        state.in_boardroom = True
        said = await turn(session, wire, "George, do we have enough money for the travel-led pilot?")
        assert not any(HAND_OVER in t for t in said), said
        assert any("is joining us" in t for t in said), said
        assert "financial_analyst" in state.situation.seats
        await settled(wire, session)
        said = await turn(session, wire, "Leo, what is the situation in Dubai?")
        assert not any(HAND_OVER in t for t in said), said
        assert not any("is joining us" in t for t in said), said
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_0_3_are_you_still_thinking_is_a_status_question(finance: Any) -> None:
    """ "Leo, are you still thinking?" got "It depends." and a new answer. Now: his status, or his answer; never a new
    question for him, never "It depends"."""
    session, wire, manager, _ = await at_the_table(finance)
    try:
        await say(session, wire, "Leo, what is the situation in Dubai?")
        said = await say(session, wire, "Leo, are you still thinking?")
        assert said, "nothing was said"
        assert not any(t.startswith("It depends") for _s, t in said), said
        assert not any(HAND_OVER in t for _s, t in said), said
        runs = [r for r in manager.orchestrator.runs.values() if "still thinking" in str(r.message or "")]
        assert not runs, "asked as a new question"
    finally:
        await session.close()


# --- 0.4 no re-confirm on any path -----------------------------------------------------------------------------------
REFIRM = "So you want to open an office in Dubai. Is that right?"


@pytest.mark.parametrize("path", ["cloud", "local"])
@pytest.mark.asyncio
async def test_0_4_no_re_confirm_on_the_cloud_or_the_local_path(finance: Any, path: str) -> None:
    """21:26:06 "the local model takes the turn": "So you want to open an office in Dubai. Is that right?". Whatever the
    understanding model writes (cloud or local), she sums up and offers; never "Is that right?"."""
    from tests.test_meeting_golden import golden, texts
    from tests.test_meeting_golden_g33 import turn
    from tests.test_spec12_golden import with_router

    words = "Should we open an office in Dubai?"
    session, wire, manager, _ = golden(finance, "always")
    manager.converse = True
    if path == "local":
        manager.orchestrator.router.stay_local = True
    with_router(manager, {words: {"action": "confirm_intent", "decision": "open an office in Dubai", "reply": REFIRM}})
    await session.start()
    try:
        said = await turn(session, wire, words, lambda t: "question is" in t or "Is that right" in t or "So you" in t)
        await asyncio.sleep(1.0)
        said = texts(wire)
        assert not any("Is that right?" in t or t.startswith("So you want") for t in said), said
        assert any("Sounds like the real question is whether to open an office in Dubai" in t for t in said), said
    finally:
        await session.close()


@pytest.mark.parametrize(
    ("line", "out"),
    [
        (REFIRM, "Sounds like the real question is whether to open an office in Dubai."),
        (
            "So the question is whether to open an office in Dubai with 10 to 15 customers needing on-site support. "
            "Is that right?",
            "Sounds like the real question is whether to open an office in Dubai with 10 to 15 customers needing "
            "on-site support.",
        ),
        ("Our runway is 11.23 months.", "Our runway is 11.23 months."),  # guard
    ],
)
def test_0_4_the_gate_never_lets_a_re_confirm_through(line: str, out: str) -> None:
    from app.conversation import gate

    assert gate.line(line) == out


# --- 0.5 a near-miss switch -----------------------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_0_5_a_misheard_switch_is_asked_never_echoed(finance: Any) -> None:
    from tests.test_meeting_golden import golden
    from tests.test_meeting_golden_g33 import turn

    session, wire, _manager, _ = golden(finance)
    await session.start()
    try:
        said = await turn(session, wire, "SHO is the cloud model.")
        assert said and said[0] == "Switch to the cloud model?", said
        assert not any("SHO" in t or "Got it" in t for t in said), said
    finally:
        await session.close()


def test_0_5_got_it_is_never_said_mid_line() -> None:
    from app.conversation import gate

    assert gate.line("We're on the cloud model now. Got it. Anything else?") == (
        "We're on the cloud model now. Anything else?"
    )


# --- 0.6 the yes/no gate only for decision questions ----------------------------------------------------------------
@pytest.mark.parametrize(
    ("question", "yes_no"),
    [("Leo, are you still thinking?", False), ("Are you done, Leo?", False), ("Can you hear me?", False),
     ("George, do we have enough money?", True), ("Victor, is it worth the risk?", True)],
)  # fmt: skip
def test_0_6_the_verdict_gate_is_for_decision_questions_only(question: str, yes_no: bool) -> None:
    from app.conversation.gate import yes_no_question

    assert yes_no_question(question) is yes_no


# --- 0.7 "Thank you." ends a one-to-one ------------------------------------------------------------------------------
def test_0_7_a_soft_thank_you_in_a_one_to_one_is_a_turn() -> None:
    from app.voice.session import stock_phrase

    # the owner's learnt level 0.2; a soft closing "Thank you." at 0.06 (under half of it, well above silence)
    assert not stock_phrase("Thank you.", 700.0, 0.06, 0.2, one_to_one=True)
    assert stock_phrase("Thank you.", 700.0, 0.005, 0.2, one_to_one=True)  # guard: near silence is Whisper's habit
    assert stock_phrase("Thank you.", 700.0, 0.06, 0.2, one_to_one=False)  # guard: outside a one-to-one


# --- 0.8 a complaint about silence -----------------------------------------------------------------------------------
@pytest.mark.parametrize("words", ["Nobody is speaking.", "Yeah, team is not responding at all."])
@pytest.mark.asyncio
async def test_0_8_a_complaint_about_silence_is_answered_with_the_state(finance: Any, words: str) -> None:
    session, wire, manager, _ = await at_the_table(finance)
    try:
        said = _texts(await say(session, wire, words))
        assert said, "nothing was said"
        _clean(said)
        state = manager.session(session.session_id)
        assert state.asked is None or state.asked.kind != "new_question"
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_0_8_while_the_team_works_she_says_who_is_nearly_done(finance: Any) -> None:
    from tests.test_meeting_golden import DEEPER, DUBAI, golden, said_after
    from tests.test_meeting_golden import say as typed
    from tests.test_meeting_golden_g33 import turn

    session, wire, manager, _ = golden(finance)
    await session.start()
    try:
        assert manager.dev_team(6.0)
        await typed(session, DUBAI)
        await said_after(wire, 0, lambda t: t.endswith(DEEPER), 15)
        await typed(session, "Yes")
        await said_after(wire, 0, lambda t: t.endswith("Anyone else, or fewer?"), 15)
        await typed(session, "That's okay.")
        said = await turn(session, wire, "Nobody is speaking.", lambda t: t.startswith("The team is still working"))
        _clean(said)
    finally:
        manager.dev_team(0)
        await session.close()


@pytest.mark.asyncio
async def test_0_8_asked_twice_she_says_the_state_again_never_the_same_line(finance: Any) -> None:
    """Simulator b3_evening (19:0x UTC): the second complaint got the same "Let's carry on.", which the voice drops as
    said twice: 20 s of silence. Each complaint is answered, and differently."""
    session, wire, _manager, _ = await at_the_table(finance)
    try:
        first = _texts(await say(session, wire, "Nobody is speaking."))
        second = _texts(await say(session, wire, "Yeah, team is not responding at all."))
        assert first and second, (first, second)
        assert first[0] != second[0], (first, second)
        _clean(first + second)
    finally:
        await session.close()


def test_0_1_asked_again_the_line_is_said_differently() -> None:
    again = room.no_such_line("political analyst", again=True)
    assert again != room.no_such_line("political analyst")
    assert again.startswith("There's still no political analyst on the team") and again.endswith("?")


# --- 0.9 done but never said ----------------------------------------------------------------------------------------
def test_0_9_every_done_agent_is_heard_or_said_to_be_missing() -> None:
    from types import SimpleNamespace

    from app.voice import boardroom
    from app.voice.boardroom import ANYTHING_TO_ADD, HOST, Line

    leo = SimpleNamespace(type="market_scout", status="done", text="", findings=[])
    george = SimpleNamespace(type="financial_analyst", status="done", text="", findings=[])
    result = SimpleNamespace(agents=[george, leo])
    lines = [
        Line(HOST, "George, what do we know?", "call"),
        Line("financial_analyst", "Runway is 11 months.", "report"),
        Line(HOST, ANYTHING_TO_ADD, "phase"),
    ]
    out = boardroom.with_missing(lines, result)
    assert [x.text for x in out] == [
        "George, what do we know?",
        "Runway is 11 months.",
        "Nothing solid from me yet; I'd need local market data for this.",  # B4-fix2 F22: he says why himself
        ANYTHING_TO_ADD,
    ]
