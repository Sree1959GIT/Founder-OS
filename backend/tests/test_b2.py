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


# --- A5: Cloud mode never waits on a cold local model; the Advisor's short reply goes first ------------------------
class _ColdLocal:
    """A local model Ollama has unloaded: every call would wait for the reload (94 s on 13 Dec)."""

    def __new__(cls, *args: Any, **kw: Any) -> Any:
        from app.llm.fake import FakeProvider

        class Cold(FakeProvider):
            loads: int = 0

            async def loaded(self) -> bool:
                return False

            async def ensure_loaded(self) -> None:
                type(self).loads += 1

        return Cold(name="ollama", model="qwen3:8b", text="From Local.")


def test_a5_a_quick_step_in_cloud_mode_never_waits_for_a_cold_local_model() -> None:
    """19:29-19:31 on 13 Dec: qwen3:8b unloaded, and the planner (privacy local) waited 94.3 s for the reload after
    "Yes". In Cloud mode a quick step skips the cold model (its own fallback takes it) and the model is loaded again in
    the background; in Local mode it still waits for it."""
    from app.agents.runtime import _plan_decision
    from app.llm.base import LLMUnavailable, Message
    from app.llm.router import LLMRouter
    from tests.test_b1f import _groq

    local = _ColdLocal()
    router = LLMRouter(local, _groq(text="From Groq."), cloud_allowed=True)

    async def run() -> Any:
        with pytest.raises(LLMUnavailable):
            await router.complete("local", [Message.user("Pick one.")], quick=True)
        planned = await _plan_decision("Should we open an office in Dubai?", router, "test", None)
        await asyncio.sleep(0)
        return planned

    planned = asyncio.run(run())
    assert not local.calls, "a quick step waited on the cold local model"
    assert "default team" in planned.planner and planned.team
    assert type(local).loads >= 1  # loaded again in the background for the calls that must stay local
    router.stay_local = True  # Local mode: the owner chose it, the call waits for the model
    asyncio.run(router.complete("local", [Message.user("Pick one.")], quick=True))
    assert len(local.calls) == 1


def test_a5_the_advisors_short_reply_goes_ahead_of_the_teams_calls(monkeypatch: Any) -> None:
    """13 Dec 19:29: "groq is at its per-minute limit: answers wait for it" while the team's calls filled Groq's
    window; her short reply queued behind them (first come, first served) and timed out. Now her call has its own
    queue ahead of the team's and a share of the limit kept for it."""
    import time

    import app.llm.budget as budget_module
    from app.llm.base import Message
    from app.llm.budget import TokenBudget
    from app.llm.router import LLMRouter
    from tests.test_b1f import _groq

    monkeypatch.setattr(budget_module, "WINDOW_S", 1.5)  # a minute's window, scaled down
    groq = _groq(text="From Groq.")
    router = LLMRouter(_ColdLocal(), groq, cloud_allowed=True)
    router.budget = TokenBudget({"groq": 8000})
    monkeypatch.setattr(router, "_spent", lambda *_a, **_k: None)  # the fake's usage is tiny: keep the estimates
    big = [Message.user("x" * 4 * 5600)]  # about 6,000 tokens with the answer's room

    async def run() -> float:
        await router.complete("cloud", big, agent_type="financial_analyst")  # the team's first call
        second = asyncio.ensure_future(router.complete("cloud", big, agent_type="devils_advocate"))  # must wait
        await asyncio.sleep(0.1)
        started = time.perf_counter()
        await router.complete("cloud", [Message.user("Yes, let's start the Dubai office.")], agent_type="advisor")
        took = time.perf_counter() - started
        await second
        return took

    assert asyncio.run(run()) < 0.5
