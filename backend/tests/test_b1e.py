"""B1e of Context & deliberation: the founder's voice test on 65ddfa6 (12 Dec, local qwen3:8b and cloud Groq; the same
failures on both). Fake providers only. Each item is tested through the voice path (the fake recogniser hears the
words) and, where it applies, the typed path; each test fails on 65ddfa6 (guards are marked as such). The browser
checks for items 1-3 are in `frontend/e2e/b1e.spec.ts`.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app.voice import boardroom
from app.voice.cast import HOST
from tests.test_b1d import heard_all, turn
from tests.test_fix_round11 import at_the_table, settled, spoken
from tests.test_m7g2b import finance as finance_fixture
from tests.test_meeting_golden import says
from tests.test_meeting_golden_f107 import asked_of
from tests.test_voice_round2 import wait_for

finance = finance_fixture
DA = "devils_advocate"
FA = "financial_analyst"


async def say(session: Any, wire: Any, text: str) -> list[tuple[str, str]]:
    mark = len(says(wire))
    heard_all(session)
    await spoken(session, text)
    await asyncio.sleep(0.3)
    await settled(wire, session)
    return says(wire)[mark:]


async def gated(finance: Any) -> tuple[Any, Any, Any, Any]:
    """The meeting heard, Devil's Advocate given the floor, then the spend check-in ("We've used about … Shall I
    continue?") with a call waiting at the gate, as on Groq on 12 Dec (the fake model's calls wait there too)."""
    session, wire, manager, _ = await at_the_table(finance)
    await say(session, wire, "Devil's Advocate, what worries you most?")
    state = manager.session(session.session_id)
    assert state.floor.talking_to == DA
    await session.control({"type": "dev_cost_check"})
    await settled(wire, session)
    assert any("Shall I continue?" in t for _s, t in says(wire)[-3:])
    return session, wire, manager, state


# --- item 2: the approval resumes --------------------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize("answer", ["Continue, please.", "Continue.", "Yes, carry on."])
async def test_item2_continue_resumes_the_waiting_agent(finance: Any, answer: str) -> None:
    session, wire, manager, state = await gated(finance)
    # the founder asks while the check-in waits: never silence, her question again (no call that waits for good)
    lines = await say(session, wire, "Devil's Advocate, are you okay with our priorities?")
    assert lines and any("Shall I continue?" in t for s, t in lines if s == HOST), lines
    assert manager.cost_waiting(state)
    lines = await say(session, wire, answer)
    assert (HOST, "Okay, carrying on.") in lines, lines
    assert not manager.cost_waiting(state)
    # the meeting goes on: Devil's Advocate answers the next question at once
    lines = await say(session, wire, "Is the answer ready?")
    assert any(s == DA for s, _t in lines), lines


@pytest.mark.asyncio
async def test_item2_typed_continue_and_the_button(finance: Any) -> None:
    session, _wire, manager, state = await gated(finance)
    outcome = await asyncio.wait_for(manager.turn(session.session_id, "Continue, please."), 20)
    assert outcome.reply == "Okay, carrying on."
    assert not manager.cost_waiting(state)


@pytest.mark.asyncio
async def test_item2_the_rest_endpoint_continues_even_after_another_rule_wiped_her_question(finance: Any) -> None:
    session, _wire, manager, state = await gated(finance)
    state.asked = None  # another rule took the turn (an add, a respond …) and her question went with it
    outcome = manager.continue_spend(session.session_id)
    assert outcome is not None and outcome.reply == "Okay, carrying on."
    assert not manager.cost_waiting(state)


# --- item 1: a named agent answers at the table, never a hand-over and never silence ----------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["voice", "typed"])
async def test_item1_a_named_agent_answers_at_the_table_in_an_open_meeting(finance: Any, path: str) -> None:
    """12 Dec: "Financial Analyst, do you think we can spend that kind of money?" gave "Sure, I'll hand over to the
    Financial Analyst." and then nothing. Now no hand-over line: he answers at the table, the meeting stays open."""
    session, wire, manager, _ = await at_the_table(finance)
    try:
        state = manager.session(session.session_id)
        seats = list(state.floor.seats() or [])
        words = "Financial Analyst, do you think we can spend that kind of money?"
        lines, outcome = await turn(path, session, wire, manager, words)
        await wait_for(lambda: any(s == FA for s, _t in says(wire)), 20)
        assert boardroom.hand_over_to(FA) not in [t for _s, t in lines], lines
        await wait_for(lambda: asked_of(manager, FA), 10)
        assert "spend that kind of money" in asked_of(manager, FA)[-1]
        assert state.floor.in_meeting and state.floor.talking_to == FA and state.floor.seats() == seats
        assert outcome is None or outcome.reply == ""
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_item1_the_prioritiser_just_seated_answers_the_next_question(finance: Any) -> None:
    """Guard: "Can I get Prioritiser?" then "What should be our priority now?": she answers (never nothing)."""
    session, wire, _manager, _ = await at_the_table(finance)
    try:
        await say(session, wire, "Can I get Prioritiser?")
        mark = len(says(wire))
        await say(session, wire, "What should be our priority now?")
        await wait_for(lambda: any(s == "prioritiser" for s, _t in says(wire)[mark:]), 20)
        assert not [t for s, t in says(wire)[mark:] if t.startswith("Prioritiser here")]
    finally:
        await session.close()


# --- item 3: Mute only turns off the founder's mic ------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["mute", "mode"])
async def test_item3_mute_mid_utterance_never_leaves_the_voice_paused(finance: Any, how: str) -> None:
    """12 Dec: muting during the findings silenced the team; unmuting brought her back. A sound had paused her (the
    start of an utterance while she spoke); Mute stops the frames, so nothing ever ended that utterance and the pause
    stayed. Now Mute (and a change of mode) drops the half-heard utterance and she plays on."""
    import numpy as np

    from app.voice.audio import IN_RATE, float_to_pcm16
    from tests.test_voice import make, stream
    from tests.test_voice_round2 import AnyVoice

    session, wire, *_ = make(finance, ["What is our churn?"], mode="duplex")
    session.vad = AnyVoice()
    await session.start()
    try:
        session.speaking_until = session.clock() + 30  # the findings are being said
        tone = (0.2 * np.sin(np.arange(int(0.3 * IN_RATE)) / 5)).astype(np.float32)  # 300 ms: under a barge-in
        await stream(session, float_to_pcm16(tone))
        assert wire.of("pause") and session.paused_at is not None
        if how == "mute":
            await session.control({"type": "mute", "muted": True})
        else:
            await session.control({"type": "mode", "mode": "ptt"})
        assert session.paused_at is None and wire.of("resume")  # she plays on
        assert not wire.of("interrupt")  # nothing she was saying is cut
        if how == "mute":
            await stream(session, float_to_pcm16(tone))  # a muted mic is heard by nothing
            await asyncio.sleep(0.2)
            assert len(wire.of("pause")) == 1 and not wire.of("transcript")
            await session.control({"type": "mute", "muted": False})
            assert not session.muted
    finally:
        await session.close()
