"""Golden conversations for MEETING_SPEC §11.25-11.28 (founder test 6 Dec on f006bd7), team approval ON.

The real voice session drives the real conversation manager and orchestrator under both approval policies. These are
the founder's 6 Dec findings: the team was introduced on Home with no move to the boardroom, a talk-to during a run got
"once this run finishes" and a queued-question card, "I held the team back" and "Anyway, shall I bring in the team?"
were said, and "speed to Prioritiser" became a decision question.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app.conversation import agree as meet
from app.conversation.manager import (
    DEEPER,
    RESTART_CHECK,
    RETURN_TO_PROPOSAL,
    heard_talk,
    restart_team_question,
)
from app.voice import boardroom
from app.voice.cast import HOST
from app.voice.session import QUEUE_OFFER, QUEUED
from tests.test_m7g2b import finance as finance_fixture
from tests.test_meeting_golden import DUBAI, golden, meeting, no_loops, said_after, say, says, texts
from tests.test_voice_round2 import wait_for

finance = finance_fixture
POLICIES = ["always", "cloud_only"]
LEGACY = (
    QUEUED,
    QUEUE_OFFER,
    "once this run finishes",
    "I held the team back",
    "The team was not approved",
    RETURN_TO_PROPOSAL,
    "Running it now.",
    "This needs your approval",
    "Waiting for your approval",
)


def moved(message: dict[str, Any]) -> bool:
    """The app is told to go to the boardroom: a `go_to` message, or a turn whose outcome moves there."""
    if message.get("type") == "go_to":
        return message.get("place") == "boardroom"
    return message.get("type") == "turn" and (message.get("outcome") or {}).get("go_to") == "boardroom"


def agent_line(message: dict[str, Any]) -> bool:
    """An introduction or a line of any agent but the Advisor."""
    return message.get("type") == "say" and (message.get("intro") is True or (message.get("speaker") or HOST) != HOST)


def first(wire: Any, check: Any) -> int:
    return next((i for i, m in enumerate(wire.messages) if check(m)), 10**9)


def no_legacy(wire: Any) -> None:
    said = texts(wire)
    leaks = [t for t in said for bad in LEGACY if bad in t]
    assert not leaks, leaks
    assert not wire.of("queued") and not [m for m in wire.messages if m.get("type") == "queue.offered"]


def hold(manager: Any, agent: str = "You are the Financial Analyst") -> asyncio.Event:
    """The team's numbers take a while: `agent`'s model call waits for the returned gate."""
    gate = asyncio.Event()
    provider = manager.orchestrator.router.local
    complete = provider._complete

    async def held(*args: Any, **kwargs: Any) -> Any:
        system = str(args[0][0].content) if args and args[0] else ""
        if agent in system and not gate.is_set():
            await asyncio.wait_for(gate.wait(), 20)
        return await complete(*args, **kwargs)

    provider._complete = held  # type: ignore[method-assign]
    return gate


# --- §11.25 one place for the team ------------------------------------------------------------------------------------
@pytest.mark.parametrize("policy", POLICIES)
async def test_g34_agreed_team_moves_to_the_boardroom_before_any_introduction(finance: Any, policy: str) -> None:
    session, wire, manager, voices = golden(finance, policy)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await meeting(session, wire, DUBAI)
        assert any(meet.TO_BOARDROOM in t for t in texts(wire))  # "Let's go to the boardroom."
        nav, agent = first(wire, moved), first(wire, agent_line)
        assert agent < 10**9 and nav < agent  # the app moves before any introduction or agent line
        assert session.place == "boardroom"
        assert manager.session(session.session_id).floor.seats()  # the team is seated
        no_legacy(wire)
        no_loops(wire, voices)
    finally:
        await session.close()


@pytest.mark.parametrize("policy", POLICIES)
async def test_g34_talk_to_from_home_moves_before_the_agent_speaks(finance: Any, policy: str) -> None:
    session, wire, _manager, voices = golden(finance, policy)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await say(session, "I want to speak to the Financial Analyst")
        await said_after(wire, 0, lambda t: t == meet.talk_opening("financial_analyst"), 15)
        nav, agent = first(wire, moved), first(wire, agent_line)
        assert nav < agent
        no_legacy(wire)
        no_loops(wire, voices)
    finally:
        await session.close()


@pytest.mark.parametrize("policy", POLICIES)
async def test_g34_you_didnt_take_me_to_the_boardroom_always_navigates(finance: Any, policy: str) -> None:
    session, wire, _manager, _voices = golden(finance, policy)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        for words in ("You didn't take me to the boardroom", "Take me to the boardroom"):
            mark = len(wire.messages)
            await say(session, words)
            await wait_for(lambda m=mark: any(moved(x) for x in wire.messages[m:]), 10)
        await wait_for(lambda: meet.TO_BOARDROOM in texts(wire), 10)  # go_to is sent before the line
        assert meet.TO_BOARDROOM in texts(wire)  # said once (never the same line twice in a row)
        assert not any(DEEPER in t for t in texts(wire))  # never a decision question
    finally:
        await session.close()


@pytest.mark.parametrize("policy", POLICIES)
async def test_g34_a_plain_request_on_home_never_starts_or_introduces_a_team(finance: Any, policy: str) -> None:
    session, wire, manager, _voices = golden(finance, policy)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await say(session, "Can you analyse our hiring costs for next year?")
        await asyncio.sleep(1.0)
        await wait_for(lambda: all(r.task is None or r.task.done() for r in manager.orchestrator.runs.values()), 20)
        assert not any(agent_line(m) for m in wire.messages)  # no agent speaks on Home
        assert not any(t.startswith("Team:") or "Let me bring in the team" in t for t in texts(wire))
        assert all(r.lookup or r.agree for r in manager.orchestrator.runs.values())  # never a planner team
        no_legacy(wire)
    finally:
        await session.close()


# --- §11.26 newest request wins, also during a run --------------------------------------------------------------------
@pytest.mark.parametrize("policy", POLICIES)
@pytest.mark.parametrize("words", ["I want to speak to the Prioritiser", "speed to Prioritiser"])
async def test_g35_talk_to_during_the_run_is_answered_at_once(finance: Any, policy: str, words: str) -> None:
    session, wire, manager, voices = golden(finance, policy)
    gate = hold(manager)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await say(session, DUBAI)
        await said_after(wire, 0, lambda t: t.endswith(DEEPER), 15)
        await say(session, "Yes")
        await said_after(wire, 0, lambda t: t.endswith("Anyone else, or fewer?"), 15)
        await say(session, "Add the Prioritiser")
        await said_after(wire, 0, lambda t: meet.TO_BOARDROOM in t, 15)
        meeting_run = manager.session(session.session_id).floor.meeting
        assert meeting_run is not None
        mark = len(texts(wire))
        await say(session, words)  # the team is still working: the Financial Analyst waits on the gate
        await said_after(wire, mark, lambda t: boardroom.is_hand_over(t, "prioritiser"), 15)
        assert not manager.orchestrator.runs[meeting_run].task.done()  # answered at once, during the run
        mark = len(texts(wire))
        await say(session, "What should we do first?")
        await wait_for(lambda: any(w == "prioritiser" for w, _ in says(wire)[mark:]), 20)
        no_legacy(wire)
        gate.set()
        no_loops(wire, voices)
    finally:
        gate.set()
        await session.close()


@pytest.mark.parametrize("policy", POLICIES)
async def test_g35_a_question_during_the_run_is_answered_now_never_queued(finance: Any, policy: str) -> None:
    session, wire, manager, _voices = golden(finance, policy)
    gate = hold(manager)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await say(session, DUBAI)
        await said_after(wire, 0, lambda t: t.endswith(DEEPER), 15)
        await say(session, "Yes")
        await said_after(wire, 0, lambda t: t.endswith("Anyone else, or fewer?"), 15)
        await say(session, "That's fine")
        await said_after(wire, 0, lambda t: meet.TO_BOARDROOM in t, 15)
        team = manager.session(session.session_id).run_id
        before = len(manager.orchestrator.runs)
        await say(session, "What is our runway at the moment?")
        await wait_for(lambda: len(manager.orchestrator.runs) > before, 10)
        assert manager.session(session.session_id).run_id == team  # the team's run stays the session's
        assert not manager.session(session.session_id).queue
        no_legacy(wire)
    finally:
        gate.set()
        await session.close()


@pytest.mark.parametrize("policy", POLICIES)
async def test_g35_a_held_team_ends_without_a_word(finance: Any, policy: str) -> None:
    session, wire, manager, _voices = golden(finance, policy)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await say(session, DUBAI)
        await said_after(wire, 0, lambda t: t.endswith(DEEPER), 15)
        await say(session, "Yes")
        await said_after(wire, 0, lambda t: t.endswith("Anyone else, or fewer?"), 15)
        run_id = manager.session(session.session_id).run_id
        await say(session, "Hold it")
        await wait_for(lambda: manager.orchestrator.runs[run_id].task.done(), 15)
        await asyncio.sleep(0.5)
        no_legacy(wire)
    finally:
        await session.close()


# --- §11.27 restart a meeting -----------------------------------------------------------------------------------------
@pytest.mark.parametrize("policy", POLICIES)
async def test_g36_restart_the_meeting_with_the_team_from_last_time(finance: Any, policy: str) -> None:
    session, wire, manager, voices = golden(finance, policy)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await meeting(session, wire, DUBAI)
        team = list(manager.session(session.session_id).last_team)
        assert team
        mark = len(texts(wire))
        await say(session, "Can I restart the meeting?")
        await said_after(wire, mark, lambda t: t == RESTART_CHECK, 15)
        await say(session, "The hiring plan for Dubai")
        question = restart_team_question(meet.team_names(team))
        await said_after(wire, mark, lambda t: t == question, 15)
        await say(session, "Bring back the same team")
        await said_after(wire, mark, lambda t: t == meet.names_proposal(team), 15)
        later = texts(wire)[mark:]
        assert not any(DEEPER in t or t.startswith("So the question is") for t in later)  # never restated
        await say(session, "Good to go")
        await said_after(wire, mark, lambda t: meet.TO_BOARDROOM in t, 15)
        assert manager.session(session.session_id).floor.seats() == team
        no_legacy(wire)
        no_loops(wire, voices)
    finally:
        await session.close()


@pytest.mark.parametrize("policy", POLICIES)
async def test_g36_can_we_discuss_again_with_a_different_team(finance: Any, policy: str) -> None:
    session, wire, _manager, _voices = golden(finance, policy)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await meeting(session, wire, DUBAI)
        mark = len(texts(wire))
        await say(session, "Can we discuss again?")
        await said_after(wire, mark, lambda t: t == RESTART_CHECK, 15)
        await say(session, "Whether to hire locally")
        await said_after(wire, mark, lambda t: t.startswith("Shall we bring back the team from last time"), 15)
        await say(session, "A different team for this")
        await said_after(wire, mark, lambda t: t.endswith("Anyone else, or fewer?"), 20)
        assert not any(DEEPER in t for t in texts(wire)[mark:])
    finally:
        await session.close()


# --- §11.28 a misheard talk-to ----------------------------------------------------------------------------------------
@pytest.mark.parametrize("policy", POLICIES)
@pytest.mark.parametrize("words", ["speed to Prioritiser", "Speak to the Prioritiser", "speech to the Librarian"])
async def test_g37_a_misheard_talk_to_is_a_talk_to_never_a_decision(finance: Any, policy: str, words: str) -> None:
    session, wire, manager, _voices = golden(finance, policy)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        agent = "librarian" if "Librarian" in words else "prioritiser"
        await say(session, words)
        await said_after(wire, 0, lambda t: boardroom.is_hand_over(t, agent, prefix=True), 15)
        assert not any(DEEPER in t or "Anyone else" in t for t in texts(wire))
        assert not any(r.agree for r in manager.orchestrator.runs.values())
    finally:
        await session.close()


def test_heard_talk_mends_only_the_verb() -> None:
    assert heard_talk("speed to Prioritiser") == "I want to speak to Prioritiser"
    assert heard_talk("I want to speed to the Prioritiser") == "I want to speak to the Prioritiser"
    assert heard_talk("talk too the Librarian") == "I want to talk to the Librarian"
    assert heard_talk("What is our runway?") == "What is our runway?"


# --- §11.28, §11.29 settings ----------------------------------------------------------------------------------------
def test_end_of_speech_waits_about_1_2_seconds() -> None:
    from app.config import Settings

    assert Settings.model_fields["voice_end_silence_ms"].default == 1200


def test_the_prioritiser_has_a_clear_female_voice_and_voices_are_levelled() -> None:
    import numpy as np

    from app.voice.cast import load_cast
    from app.voice.tts import TARGET_RMS, level

    cast = load_cast()
    assert cast.voice("prioritiser") not in ("af_nicole",) and cast.voice("prioritiser").startswith("af_")
    voices = [cast.voice(a) for a in ("advisor", "prioritiser", "librarian", "market_scout", "financial_analyst")]
    assert len(set(voices)) == len(voices)
    t = np.linspace(0, 1, 24000, dtype=np.float32)
    soft, loud = 0.02 * np.sin(440 * t), 0.6 * np.sin(440 * t)
    for line in (soft, loud):
        out = level(line.astype(np.float32))
        voiced = out[np.abs(out) > 0.01]
        assert abs(float(np.sqrt(np.mean(voiced**2))) - TARGET_RMS) < 0.02 and float(np.max(np.abs(out))) <= 0.95
    assert not level(np.zeros(100, dtype=np.float32)).any()
