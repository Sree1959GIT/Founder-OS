"""B1b of Context & deliberation: finishing B1 (docs/design/CONTEXT_DELIBERATION.md parts 1, 2, 8, 9). Fake providers.

Founder test 11 Dec (~10:00-10:40 IST on cc98561, voice, Groq) and the founder's `meeting_sim --local --script b1` run
(report 11 Dec 05:10 UTC). Every item is tested through the voice path (the fake recogniser hears the words) and the
typed path (`ConversationManager.turn`); each fails on cc98561 and passes now.

1. The turn step dispatches every rule itself (`ConversationManager.rule_turn`), with no model call.
2. Asking for the local model in any words, anywhere, switches by rule: no re-confirm, no team offer, no table topic.
3. "Are you on local model now?" is answered from the record's model status; she never claims a switch it lacks.
4. Requests about the app itself never become a decision, a team proposal or the table's topic.
5. Seats never flash: every message carries the record's seats (never every agent mid-hand-over).
6. Every owner turn gets an answer: a second "add" of a seated member, "Close the meeting." with no meeting open.
7. Rule turns answer within a second with no model, on any provider (a model that never answers included).
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest

from app.conversation.manager import LIMIT_SWITCH, NO_MEETING_OPEN, Asked
from app.conversation.turn_step import RULES, app_request, local_request, status_question
from app.voice.cast import HOST
from tests.test_b1_turn_step import DA, PATHS, _in_one_to_one, home, owner, situations
from tests.test_fix_round11 import at_the_table, spoken
from tests.test_m7g2b import finance as finance_fixture
from tests.test_meeting_golden import says
from tests.test_voice_round2 import wait_for

finance = finance_fixture
ADD = "Can I get People & Ops in the boardroom?"
LOCAL_WORDS = [
    "Advisor, can we switch over to the local model?",
    "Now I want you to change over to the local LLM, that is AI model.",
    "Can we use Ollama for now?",
    "Let's save on API costs.",
]
EVERY_AGENT = 9  # more seats than any table in these tests: "every agent appeared on the table"


def replies(wire: Any, start: int = 0) -> list[str]:
    return [t for w, t in says(wire)[start:] if w == HOST]


async def turn_text(path: str, session: Any, wire: Any, manager: Any, text: str) -> tuple[dict[str, Any], str]:
    """The record's brief and her reply to the turn (typed: the outcome's reply; voice: her first line after it)."""
    if path == "typed":
        outcome = await manager.turn(session.session_id, text)
        assert outcome.situation is not None
        return outcome.situation, outcome.reply
    mark = len(says(wire))
    brief = await owner(path, session, wire, manager, text)
    await wait_for(lambda: bool(says(wire)[mark:]), 10)
    return brief, says(wire)[mark][1]


async def timed_turn(path: str, session: Any, wire: Any, manager: Any, text: str) -> tuple[dict[str, Any], str, float]:
    """The turn, timed from the owner's words to her reply being on its way (typed: the outcome; voice: her line
    queued and the record written)."""
    start = time.monotonic()
    if path == "typed":
        outcome = await manager.turn(session.session_id, text)
        assert outcome.situation is not None
        return outcome.situation, outcome.reply, time.monotonic() - start
    mark, said = len(wire.messages), len(says(wire))
    await spoken(session, text)
    await wait_for(lambda: bool(situations(wire, mark)) and bool(says(wire)[said:]), 10)
    took = time.monotonic() - start
    return situations(wire, mark)[0], says(wire)[said][1], took


# --- 1. the step dispatches every rule ------------------------------------------------------------------------------
def test_every_rule_has_a_handler_in_the_step(finance: Any) -> None:
    """Part 2.1: each rule the step names has its own handler (`rule_turn`); none is left to the manager's chain."""
    import inspect

    from app.conversation.manager import ConversationManager

    source = inspect.getsource(ConversationManager.rule_turn)
    for name in RULES:
        assert f'"{name}"' in source, f"rule {name} has no handler in the step's dispatch"
    chain = inspect.getsource(ConversationManager._turn)
    for gone in ("_continue_agent(", "_add_member(", "_talk_to(session", "_held_answer(", "CONTINUE_MEETING"):
        assert gone not in chain, f"{gone} is still in the manager's chain"
    owner_turn = inspect.getsource(ConversationManager.owner_turn) + inspect.getsource(ConversationManager._model_turn)
    for gone in ("_next_steps(", "_local_turn("):
        assert gone not in owner_turn, f"{gone} is still in the manager's chain"


async def _hang(*_a: Any, **_k: Any) -> Any:
    await asyncio.sleep(60)


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize(
    ("setup", "said", "rule"),
    [
        ("one_to_one", "Thank you.", "thanks"),
        ("home", ADD, "add"),
        ("meeting", "Close the meeting.", "close"),
        ("home", "Are you on local model now?", "status"),
        ("home", LOCAL_WORDS[0], "local"),
        ("home", "Can you check my API keys?", "app"),
        ("home", "Close the meeting.", "close"),
    ],
    ids=["thanks", "add", "close", "status", "local", "app", "close_no_meeting"],
)
async def test_rule_turns_answer_within_a_second_with_a_model_that_never_answers(
    finance: Any, path: str, setup: str, said: str, rule: str
) -> None:
    """Item 7: on the founder's PC "Thank you." got no answer in 240 s (b1_thank_you, b1_add_from_boardroom), and the
    close made two Advisor calls. A rule turn never waits for a model: here the understanding step and her speech
    never answer at all, and every rule turn is still answered within a second, with no Advisor call."""
    if setup == "one_to_one":
        session, wire, manager = await _in_one_to_one(finance, path)
    elif setup == "meeting":
        session, wire, manager, _voices = await at_the_table(finance)
    else:
        session, wire, manager = await home(finance)
    try:
        if manager.router is not None:
            manager.router.understand = _hang  # type: ignore[method-assign]
        if manager.speech is not None:
            manager.speech.render = _hang  # type: ignore[method-assign]
        brief, reply, took = await asyncio.wait_for(timed_turn(path, session, wire, manager, said), 10)
        assert took < 1.0, f"a rule turn waited {took:.2f} s"
        assert brief["rule"] == rule and brief["advisor_calls"] == 0, brief
        assert reply.strip(), "every owner turn gets an answer"
    finally:
        await session.close()


# --- 2. switch to local by rule -------------------------------------------------------------------------------------
def test_local_requests_in_natural_words() -> None:
    for said in [*LOCAL_WORDS, "Switch to local.", "You can change over to the local model.", "Go local."]:
        assert local_request(said), said
    for said in ["Should we use local suppliers?", "The local model is slow.", "Don't switch to local.",
                 "Are you on local model now?", "I want to talk about the local market."]:  # fmt: skip
        assert not local_request(said), said


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize("words", LOCAL_WORDS[:2], ids=["switch_over", "change_over"])
async def test_local_by_natural_words_on_home_switches_by_rule(finance: Any, path: str, words: str) -> None:
    """11 Dec: "Advisor, can we switch over to the local model?" got "You want to move to a local hiring model for
    Dubai. Is that right?"; then "Yes." got "Want a deeper look?" and the table's topic became "Switch to the local
    LLM AI…". Now: switched by rule, the one switch line, no question back, no offer, no topic."""
    session, wire, manager = await home(finance)
    try:
        router = manager.orchestrator.router
        brief, reply = await turn_text(path, session, wire, manager, words)
        assert brief["rule"] == "local" and brief["advisor_calls"] == 0, brief
        assert router.stay_local is True and brief["model"].startswith("local"), brief
        assert reply == LIMIT_SWITCH, reply
        state = manager.session(session.session_id)
        assert state.asked is None and not brief["topic"] and not brief["decision"], brief
        _brief, again = await turn_text(path, session, wire, manager, "Yes.")
        assert "deeper look" not in again.lower() and "Is that right" not in again, again
        assert router.stay_local is True, "the owner's choice holds on Home"
        assert not manager.decision_topic(session.session_id)
    finally:
        await session.close()


@pytest.mark.parametrize("path", PATHS)
async def test_local_in_a_one_to_one_switches_by_rule(finance: Any, path: str) -> None:
    session, wire, manager = await _in_one_to_one(finance, path)
    try:
        brief, reply = await turn_text(path, session, wire, manager, LOCAL_WORDS[1])
        assert brief["rule"] == "local" and brief["advisor_calls"] == 0, brief
        assert manager.orchestrator.router.stay_local is True and reply, reply
    finally:
        await session.close()


@pytest.mark.parametrize("path", PATHS)
async def test_local_in_a_meeting_says_the_switch_line_once(finance: Any, path: str) -> None:
    session, wire, manager, _voices = await at_the_table(finance)
    try:
        brief, reply = await turn_text(path, session, wire, manager, LOCAL_WORDS[0])
        assert brief["rule"] == "local" and reply == LIMIT_SWITCH, (brief, reply)
        _b, again = await turn_text(path, session, wire, manager, LOCAL_WORDS[1])
        assert again != LIMIT_SWITCH and "local" in again.lower(), again  # once per meeting
    finally:
        await session.close()


# --- 3. her words match the real state ------------------------------------------------------------------------------
def _on_groq(manager: Any) -> None:
    from app.llm.fake import FakeProvider

    router = manager.orchestrator.router
    router.cloud_allowed = True
    router.cloud = FakeProvider(name="groq", model="openai/gpt-oss-120b", is_cloud=True)


@pytest.mark.parametrize("path", PATHS)
async def test_status_questions_are_answered_from_the_record(finance: Any, path: str) -> None:
    """11 Dec: she said "Yes, we've switched over and are now running on the local LLM model." while the header read
    "Cloud: Groq · openai/gpt-oss-120b". The answer is the record's model status, by rule."""
    session, wire, manager = await home(finance)
    try:
        _on_groq(manager)
        brief, reply = await turn_text(path, session, wire, manager, "Are you on local model now?")
        assert brief["rule"] == "status" and brief["advisor_calls"] == 0, brief
        assert brief["model"].startswith("cloud:groq"), brief
        assert "cloud" in reply.lower() and "Groq" in reply and "local" not in reply.lower(), reply
        await turn_text(path, session, wire, manager, LOCAL_WORDS[0])
        brief, reply = await turn_text(path, session, wire, manager, "Is it on local or Groq?")
        assert brief["rule"] == "status" and brief["model"].startswith("local"), brief
        assert reply.startswith("We're on the local model"), reply
    finally:
        await session.close()


def test_status_questions() -> None:
    for said in ["Are you on local model now?", "Is it on local or Groq?", "Which model are you using?"]:
        assert status_question(said), said
    for said in ["What's our business model?", "Is the Dubai market local?", "Are you sure about the rents?"]:
        assert not status_question(said), said


def test_she_never_claims_a_switch_of_her_own() -> None:
    from app.conversation.handoff import without_switch_talk

    said = "Yes, we've switched over and are now running on the local LLM model."
    assert without_switch_talk(said) == ""
    assert without_switch_talk("Rents in Dubai are rising. We are on track.") == (
        "Rents in Dubai are rising. We are on track."
    )


# --- 4. app requests are never a decision ---------------------------------------------------------------------------
@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize(
    "words", ["Can you check my API keys?", "Turn the voice off for a bit.", "Where are the settings?"]
)
async def test_app_requests_are_never_a_decision(finance: Any, path: str, words: str) -> None:
    session, wire, manager = await home(finance)
    try:
        assert app_request(words)
        brief, reply = await turn_text(path, session, wire, manager, words)
        assert brief["rule"] == "app" and brief["advisor_calls"] == 0, brief
        assert not brief["topic"] and not brief["decision"] and not brief["waiting"], brief
        assert "deeper look" not in reply.lower() and "Is that right" not in reply, reply
        assert manager.orchestrator.runs == {} or not any(r.agree for r in manager.orchestrator.runs.values()), (
            "no team proposal"
        )
    finally:
        await session.close()


# --- 5. seats never flash -------------------------------------------------------------------------------------------
def _every_seat_list(wire: Any, start: int) -> list[tuple[str, Any]]:
    """Every message that tells the screen who is seated: turn outcomes, lines said, lane events."""
    out: list[tuple[str, Any]] = []
    for m in wire.messages[start:]:
        if not isinstance(m, dict):
            continue
        if m.get("type") == "turn" and "seats" in (m.get("outcome") or {}):
            out.append(("turn", m["outcome"]["seats"]))
        elif "seats" in m and m.get("type") not in ("situation",):
            out.append((str(m.get("type")), m["seats"]))
        data = m.get("data") if isinstance(m.get("data"), dict) else None
        if data is not None and "seats" in data:
            out.append((f"event:{m.get('type')}", data["seats"]))
    return out


@pytest.mark.parametrize("path", PATHS)
async def test_seats_never_flash_every_agent_mid_hand_over(finance: Any, path: str) -> None:
    """11 Dec: at "I'm sorry. Can I get Prioritiser? I want to speak to Prioritiser." every agent appeared on the
    table, then it went back to two. Every message carries the record's seats, mid-hand-over included."""
    session, wire, manager = await home(finance)
    try:
        await owner(path, session, wire, manager, "I want to speak to Devil's Advocate.")
        start = len(wire.messages)
        if path == "typed":
            outcome = await manager.turn(session.session_id, "I'm sorry. Can I get Prioritiser? I want to speak to "
                                         "Prioritiser.")  # fmt: skip
            assert outcome.seats is not None and len(outcome.seats) < EVERY_AGENT, outcome.seats
            assert "prioritiser" in outcome.seats
            return
        await spoken(session, "I'm sorry. Can I get Prioritiser? I want to speak to Prioritiser.")
        await wait_for(lambda: any(w == "prioritiser" for w, _ in says(wire)), 30)
        await asyncio.sleep(0.3)
        shown = _every_seat_list(wire, start)
        assert shown, "no message said who is seated"
        for kind, seats in shown:
            assert isinstance(seats, list), f"{kind} carried no seat list: {seats}"
            assert len(seats) < EVERY_AGENT, f"{kind} drew every agent: {seats}"
        assert "prioritiser" in shown[-1][1], shown
    finally:
        await session.close()


async def test_an_outcome_with_no_seats_gets_the_records(finance: Any) -> None:
    """The voice fills an outcome that says nothing about the seats with the record's (it never means every agent)."""
    session, wire, manager = await home(finance)
    try:
        await owner("voice", session, wire, manager, "I want to speak to Devil's Advocate.")
        await session._emit({"type": "turn", "text": "", "outcome": {"session_id": session.session_id, "seats": None}})
        last = [m for m in wire.messages if isinstance(m, dict) and m.get("type") == "turn"][-1]
        assert last["outcome"]["seats"] == [DA], last
    finally:
        await session.close()


# --- 6. every owner turn gets an answer -----------------------------------------------------------------------------
@pytest.mark.parametrize("path", PATHS)
async def test_a_second_add_of_a_seated_member_is_answered(finance: Any, path: str) -> None:
    """11 Dec: a second "Can I get People & Ops in the boardroom?" with People & Ops already seated got nothing."""
    session, wire, manager = await home(finance)
    try:
        await owner(path, session, wire, manager, "I want to speak to Devil's Advocate.")
        await turn_text(path, session, wire, manager, ADD)
        await turn_text(path, session, wire, manager, "I want to speak to Devil's Advocate.")
        brief, reply = await turn_text(path, session, wire, manager, ADD)
        assert reply.startswith("People & Ops is here."), reply
        assert brief["floor"] == "people_ops" and brief["rule"] == "add", brief
        brief, reply = await turn_text(path, session, wire, manager, ADD)  # asked again with the floor: answered
        assert reply.startswith("People & Ops is still here.") and brief["floor"] == "people_ops", (brief, reply)
    finally:
        await session.close()


@pytest.mark.parametrize("path", PATHS)
async def test_close_with_no_meeting_open_gets_one_plain_line(finance: Any, path: str) -> None:
    """11 Dec: "Close the meeting." with no meeting open got "We haven't actually wrapped up the last point yet"."""
    session, wire, manager = await home(finance)
    try:
        brief, reply = await turn_text(path, session, wire, manager, "Close the meeting.")
        assert reply == NO_MEETING_OPEN and brief["rule"] == "close", (brief, reply)
    finally:
        await session.close()


# --- 7. the real-model run's findings -------------------------------------------------------------------------------
@pytest.mark.parametrize("path", PATHS)
async def test_memo_or_keep_open_is_answered_first_by_rule(finance: Any, path: str) -> None:
    """--local, 11 Dec: at "Shall I write the memo, or keep this open for later?" she said a new line instead of
    answering. Her question takes its answer by rule, with no model."""
    session, wire, manager, _voices = await at_the_table(finance)
    try:
        if manager.router is not None:
            manager.router.understand = _hang  # type: ignore[method-assign]
        _rewording(manager)  # her speech step rewords every line, as the local model did
        await turn_text(path, session, wire, manager, "Close the meeting.")
        state = manager.session(session.session_id)
        await wait_for(lambda: state.asked is not None and state.asked.kind == "close_next", 20)
        brief, reply = await asyncio.wait_for(turn_text(path, session, wire, manager, "Yes, write the memo."), 5)
        assert brief["rule"] in ("close", "answer") and brief["advisor_calls"] == 0, brief
        assert reply.strip() and "Right then" not in reply, reply  # the answer itself, as written
    finally:
        await session.close()


@pytest.mark.parametrize("path", PATHS)
async def test_the_close_makes_no_advisor_call(finance: Any, path: str) -> None:
    """--local, 11 Dec: "more than one Advisor call in a turn": 2 calls at the close (her lines reworded)."""
    session, wire, manager, _voices = await at_the_table(finance)
    try:
        _rewording(manager)
        brief, _reply = await turn_text(path, session, wire, manager, "Close the meeting.")
        await asyncio.sleep(0.3)  # the close's lines are said
        sit = manager.turn_step.record(manager.session(session.session_id))
        assert brief["rule"] == "close" and sit.advisor_calls == 0, (brief, sit.advisor_calls)
    finally:
        await session.close()


def test_an_old_asked_kind_still_lives_in_the_record(finance: Any) -> None:
    from tests.test_meeting_golden import golden

    session, _wire, manager, _voices = golden(finance)
    state = manager.session(session.session_id)
    state.asked = Asked(kind="close_next", ref="r1")
    assert state.situation.waiting is state.asked
    assert situations is not None


# --- 7. a rule turn's lines are said as written (no model call) ------------------------------------------------------
def _rewording(manager: Any) -> list[str]:
    """Her speech step with a model that rewords every line at once, as Qwen did on the founder's PC (the simulator
    then never heard "I'm back": a 240 s timeout), each one counted as an Advisor call."""
    from app.conversation.speech import Speech
    from app.conversation.turn_step import count_advisor_call

    asked: list[str] = []

    async def reword(line: str, situation: str, speaker: str) -> str:
        count_advisor_call()
        asked.append(line)
        return "Right then, onwards."

    if manager.speech is None:
        manager.speech = Speech(lambda: None)
    manager.speech._generate = reword  # type: ignore[method-assign]
    return asked


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize(
    ("setup", "said", "rule", "words"),
    [
        ("one_to_one", "Thank you.", "thanks", "I'm back"),
        ("home", ADD, "add", "People & Ops"),
        ("home", "Are you on local model now?", "status", "We're on"),
        ("home", "Close the meeting.", "close", "no meeting open"),
    ],
    ids=["thanks", "add", "status", "close_no_meeting"],
)
async def test_a_rule_turns_lines_are_said_as_written(
    finance: Any, path: str, setup: str, said: str, rule: str, words: str
) -> None:
    """Item 7: on the local model "Thank you." was answered in other words (no "I'm back" in 240 s), and the close made
    two Advisor calls: her speech step reworded the rule's lines. A rule turn makes no model call at all."""
    session, wire, manager = await home(finance)
    try:
        if setup == "one_to_one":  # b1_thank_you: a one-to-one from Home
            await owner(path, session, wire, manager, "I want to speak to Devil's Advocate.")
        _rewording(manager)
        brief, reply = await turn_text(path, session, wire, manager, said)
        assert brief["rule"] == rule, brief
        assert words in reply and "Right then" not in reply, reply
        sit = manager.turn_step.record(manager.session(session.session_id))
        assert sit.advisor_calls == 0, sit.advisor_calls
    finally:
        await session.close()
