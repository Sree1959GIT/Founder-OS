"""B2: the founder's cloud test of 13 Dec (Groq) after B1f, then raised hands. Fake providers only, never a real key.
Each item through the voice path (the fake recogniser hears the founder's exact words); each test fails on main
173d68e unless it is marked as a guard. The browser checks are in `frontend/e2e/b2.spec.ts`.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app.voice.cast import HOST
from tests.test_b1e import gated, say
from tests.test_b1f import DA, DA_POINT, _da_calls, _da_on_groq, _from
from tests.test_fix_round11 import at_the_table, settled
from tests.test_m7g2b import finance as finance_fixture
from tests.test_meeting_golden import says
from tests.test_voice_round2 import wait_for

finance = finance_fixture


# --- A3: "OK. Let's do Local." never switches to the cloud ----------------------------------------------------------
@pytest.mark.parametrize("words", ["OK. Let's do Local.", "Advisor, let's do the local", "Let's do local."])
def test_a3_the_spend_check_in_reads_local_as_the_turn_step_does(words: str) -> None:
    from app.conversation.manager import wants_local
    from app.conversation.turn_step import cloud_request, local_request

    assert wants_local(words) and local_request(words) and not cloud_request(words)


@pytest.mark.asyncio
@pytest.mark.parametrize("words", ["OK. Let's do Local.", "Advisor, let's do the local"])
async def test_a3_lets_do_local_during_the_spend_check_in_goes_local(finance: Any, words: str) -> None:
    """13 Dec: "OK. Let's do Local." -> the cloud. While the check-in waited on a Groq call, the "OK" was its yes and
    the local words were missed: the call carried on, on the cloud. Now it carries on, on the local model."""
    session, wire, manager, _state = await gated(finance)
    try:
        lines = await say(session, wire, words)
        router = manager.orchestrator.router
        assert router.stay_local is True, lines
        hers = " ".join(t for s, t in lines if s == HOST)
        assert "cloud model now" not in hers, lines
    finally:
        await session.close()


# --- A4: after a switch, "on that" is the agent's own last point -----------------------------------------------------
@pytest.mark.asyncio
async def test_a4_after_a_switch_the_follow_up_is_about_the_agents_point_not_the_switch(finance: Any) -> None:
    """13 Dec: "What would change your mind on that?" right after "We're on the cloud model now." was answered "The
    Advisor switched the cloud model.": the agent's prompt ended with the switch line as the last talk. Now app lines
    are not talk, and the prompt names the agent's own last point as what "that" refers to."""
    session, wire, manager, _ = await at_the_table(finance)
    try:
        router = _da_on_groq(manager)
        await say(session, wire, "I want to speak to the Devil's Advocate.")
        mark = len(says(wire))
        await say(session, wire, "What worries you most about the Dubai office?")
        await wait_for(lambda: DA_POINT in _from(wire, mark, DA), 20)
        await settled(wire, session)
        switched = await say(session, wire, "Switch to the cloud model.")
        assert any("cloud model" in t for _s, t in switched), switched
        state = manager.session(session.session_id)
        assert state.floor.talking_to == DA
        before = len(_da_calls(router.cloud))
        mark = len(says(wire))
        await say(session, wire, "What would change your mind on that?")
        await wait_for(lambda: bool(_from(wire, mark, DA)), 20)
        calls = _da_calls(router.cloud)
        assert len(calls) > before, "the follow-up was not the Devil's Advocate's own call"
        prompt = calls[-1]
        talk = prompt.split("Last turns of talk:", 1)[-1]
        assert "cloud model now" not in talk and "switching to" not in talk.lower(), talk[:800]
        assert "Your last point" in prompt and DA_POINT in prompt.split("Your last point", 1)[1], prompt[-800:]
    finally:
        await session.close()


def test_a4_app_lines_are_not_talk() -> None:
    from app.conversation.record import app_talk

    app = ["We're on the cloud model now.", "I'm switching to local mode for now.", "Okay, carrying on.", "One moment."]
    app += ["The cloud model is busy; answers may be slower.", "We're on the local model, qwen3:8b."]
    for line in app:
        assert app_talk(line), line
    for line in ["The plan assumes demand we have not seen yet.", "One remote rep would cost $11,923.62 a month."]:
        assert not app_talk(line), line


_ = asyncio
