"""Golden conversations for MEETING_SPEC §11.35 (F110), the owner raises a hand, team approval ON.

"I have a question" (or the ✋ Raise hand button) during someone's line raises the owner's hand: the speaker finishes
the line being heard, then the Advisor gives the owner the floor ahead of any agent's raised hand ("Sreedhar, you have
your hand up. Go ahead."). Different from Join in / "Excuse me" (G32), which interrupts at once.
"""

from __future__ import annotations

import asyncio
from typing import Any

import numpy as np
import pytest

from app.voice.cast import HOST
from app.voice.meeting import HAND_UP, JOIN_IN
from tests.test_m7g2b import finance as finance_fixture
from tests.test_meeting_golden import DEEPER, DUBAI, golden, meeting, no_loops, said_after, say, says, texts
from tests.test_voice_round2 import wait_for

finance = finance_fixture
POLICIES = ["always", "cloud_only"]
HAND_LINE = "Sreedhar, you have your hand up. Go ahead."


def hearing(session: Any) -> tuple[float, Any] | None:
    """The line being heard now: the first one whose audio has not ended."""
    now = session.clock()
    live = [(end, s) for end, s in session._playing if end > now and s.epoch == session.epoch]
    return min(live, key=lambda x: x[0]) if live else None


@pytest.mark.parametrize(
    "words", ["I want to speak", "I have a question.", "Can I say something?", "I've got a question"]
)
def test_hand_phrases(words: str) -> None:
    assert HAND_UP.match(words.lower().strip())


def test_excuse_me_is_still_join_in() -> None:
    assert JOIN_IN.match("excuse me") and not HAND_UP.match("excuse me")


@pytest.mark.parametrize("policy", POLICIES)
async def test_g44_i_have_a_question_waits_for_the_end_of_the_line(finance: Any, policy: str) -> None:
    session, wire, _manager, voices = golden(finance, policy)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await meeting(session, wire, "Should we open an office in Dubai?")
        mark = len(texts(wire))
        await say(session, "I want to speak to Devil's Advocate")
        await said_after(wire, mark, lambda t: t.startswith("Devil's Advocate here"), 15)
        await asyncio.sleep(0.3)
        session.tts.ms_per_word = 300.0  # a line long enough to speak over
        session.stt.script = ["I have a question.", "What did the Financial Analyst say?"]
        session.stt.heard = []
        mark = len(texts(wire))
        await say(session, "What worries you most?")
        await wait_for(lambda: any(w == "devils_advocate" for w, _ in says(wire)[mark:]), 20)
        await wait_for(lambda: hearing(session) is not None and hearing(session)[1].text.startswith("The office"), 15)
        assert session.speaking()  # his answer is being heard
        line_end = hearing(session)[0]
        interrupts = len(wire.of("interrupt"))
        audio = np.full(8000, 0.1, dtype=np.float32)
        await session._utterance(audio, session.clock(), 500.0, paused=False)  # the founder speaks over his line
        await wait_for(lambda: any(m.get("up") is True for m in wire.of("hand")), 5)  # ✋ shown at once
        assert len(wire.of("interrupt")) == interrupts  # not cut off: the line goes on
        await said_after(wire, mark, lambda t: t == HAND_LINE, 20)
        assert session.clock() >= line_end - 0.05  # given only once the line being heard had ended
        assert any(m.get("up") is False for m in wire.of("hand"))  # the hand comes down
        session.tts.ms_per_word = 5.0
        await session._utterance(audio, session.clock(), 500.0, paused=False)
        await said_after(wire, mark, lambda t: t.startswith("The Financial Analyst said:"), 20)
        no_loops(wire, voices)
    finally:
        await session.close()


@pytest.mark.parametrize("policy", POLICIES)
async def test_g44_raise_hand_button_goes_ahead_of_the_agents_hands(finance: Any, policy: str) -> None:
    session, wire, _manager, voices = golden(finance, policy)
    await session.start()
    session.tts.ms_per_word = 250.0  # spoken at a pace, so the hand goes up in the findings round
    try:
        await asyncio.sleep(0.05)
        await say(session, DUBAI)
        await said_after(wire, 0, lambda t: t.endswith(DEEPER), 15)
        await say(session, "Yes")
        await said_after(wire, 0, lambda t: t.endswith("Anyone else, or fewer?"), 15)
        await say(session, "That's fine")
        await said_after(wire, 0, lambda t: t.endswith("what do we know?"), 30)  # the findings round has begun
        heard: list[tuple[float, Any]] = []  # the lines that give an agent's hand the floor, when they are heard
        given = session._hands_heard

        def spy(item: Any) -> None:
            if item.gives:
                heard.append((session.clock(), item.gives))
            given(item)

        session._hands_heard = spy
        mark = len(texts(wire))
        raised = session.clock()
        await session.control({"type": "raise_hand"})
        await said_after(wire, mark, lambda t: t == HAND_LINE, 20)
        assert not [g for at, g in heard if at >= raised]  # no agent's hand is given the floor before the owner's
        hosts = [t for w, t in says(wire)[mark:] if w == HOST]
        assert HAND_LINE in hosts
        no_loops(wire, voices)
    finally:
        await session.close()


@pytest.mark.parametrize("policy", POLICIES)
async def test_g44_on_home_i_have_a_question_is_an_ordinary_turn(finance: Any, policy: str) -> None:
    session, wire, _manager, voices = golden(finance, policy)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        mark = len(texts(wire))
        await session.control({"type": "text", "text": "I have a question"})
        await wait_for(lambda: len(texts(wire)) > mark, 15)
        await asyncio.sleep(0.3)
        assert not wire.of("hand") and HAND_LINE not in texts(wire)
        session.stt.script = ["I have a question."]
        session.stt.heard = []
        await session._utterance(np.full(8000, 0.1, dtype=np.float32), session.clock(), 500.0, paused=False)
        await asyncio.sleep(0.5)
        assert not wire.of("hand") and HAND_LINE not in texts(wire)
        no_loops(wire, voices)
    finally:
        await session.close()
