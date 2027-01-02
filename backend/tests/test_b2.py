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


# --- A1: one synchronised hand-in --------------------------------------------------------------------------------
PR = "prioritiser"
JOINING = "The Prioritiser is joining us."
JOINED = "Sarah, the Prioritiser, has joined."


def _say_msgs(wire: Any, start: int = 0) -> list[dict[str, Any]]:
    return [m for m in wire.messages[start:] if isinstance(m, dict) and m.get("type") == "say"]


@pytest.mark.asyncio
async def test_a1_speak_to_an_absent_agent_is_one_hand_in_and_it_answers_the_pending_question(finance: Any) -> None:
    """13 Dec: "Speak to Prioritiser." -> "The Prioritiser isn't at the table yet. I'll bring them in." then no
    arrival and no answer; the founder asked again. Now: she says the agent is joining, then "Sarah, the Prioritiser,
    has joined." (the seat lights with that line, never before), then the Prioritiser answers the owner's question
    without being asked again; never "not at the table"."""
    session, wire, manager, _ = await at_the_table(finance)
    try:
        await say(session, wire, "What should be our priority now?")
        mark, shown = len(says(wire)), len(wire.messages)
        await say(session, wire, "Speak to Prioritiser.")
        await wait_for(lambda: any(s == PR and len(t.split()) > 3 for s, t in says(wire)[mark:]), 20)
        await settled(wire, session)
        lines = says(wire)[mark:]
        assert (HOST, JOINING) in lines and (HOST, JOINED) in lines, lines
        assert lines.index((HOST, JOINING)) < lines.index((HOST, JOINED))
        answer = next(i for i, (s, t) in enumerate(lines) if s == PR and len(t.split()) > 3)
        assert answer > lines.index((HOST, JOINED)), lines
        assert not [t for _s, t in lines if "isn't at the table" in t or "bring them in" in t], lines
        msgs = _say_msgs(wire, shown)
        joining = next(m for m in msgs if m["text"] == JOINING)
        joined = next(m for m in msgs if m["text"] == JOINED)
        assert PR not in (joining.get("seats") or []) and PR in (joined.get("seats") or []), (joining, joined)
        assert manager.session(session.session_id).floor.talking_to == PR
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_a1_with_nothing_pending_the_agent_joins_and_the_next_question_is_its_own(finance: Any) -> None:
    """The founder's next lines: "Okay, I want to speak to Prioritiser" (already joined: never "not at the table"),
    then a question: the Prioritiser answers it."""
    session, wire, manager, _ = await at_the_table(finance)
    try:
        lines = await say(session, wire, "Speak to Prioritiser.")
        assert (HOST, JOINING) in lines and (HOST, JOINED) in lines, lines
        again = await say(session, wire, "Okay, I want to speak to Prioritiser")
        assert not [t for _s, t in again if "isn't at the table" in t or "joining" in t], again
        mark = len(says(wire))
        await say(session, wire, "What should be our priority now?")
        await wait_for(lambda: any(s == PR and len(t.split()) > 3 for s, t in says(wire)[mark:]), 20)
        assert manager.session(session.session_id).floor.talking_to == PR
    finally:
        await session.close()


# --- A2: no holding line when the question is addressed to an agent ----------------------------------------------
@pytest.mark.asyncio
async def test_a2_a_slow_agent_named_is_never_held_by_her_its_seat_shows_thinking(
    finance: Any, monkeypatch: Any
) -> None:
    """13 Dec: "One moment" from the Advisor when the founder asked the Prioritiser. Founder rule: no holding line
    for a question addressed to a named agent; the seat shows "thinking…" (then "still thinking…" past 8 s).
    F27 (founder, 31 Dec) changed one thing on purpose: the agent itself says one short line, in its own voice."""
    import app.voice.session as voice
    from app.conversation.manager import is_hold
    from app.voice import boardroom
    from tests.test_b1f import _agent

    monkeypatch.setattr(voice, "SEAT_SLOW_S", 1.0)
    session, wire, manager, _ = await at_the_table(finance)
    try:
        manager.hold_s = 0.3
        await say(session, wire, "Speak to Prioritiser.")
        _agent(manager, "Prioritiser", delay=2.5)
        mark, shown = len(says(wire)), len(wire.messages)
        await say(session, wire, "Prioritiser, what should be our priority now?")
        await wait_for(lambda: any(s == PR and len(t.split()) > 3 and not is_hold(t) for s, t in says(wire)[mark:]), 20)
        lines = says(wire)[mark:]
        holds = [s for s, t in lines if is_hold(t) or t == boardroom.LOOK_AT_THAT or "still working" in t]
        assert holds == [PR], lines
        seats = [(m["agent"], m["status"]) for m in wire.messages[shown:] if m.get("type") == "seat"]
        assert (PR, "thinking") in seats and (PR, "slow") in seats and seats[-1] == (PR, None), seats
    finally:
        await session.close()


# --- Part B: raised hands ✋ (founder rule, never built before B2) -------------------------------------------------
FA = "financial_analyst"
POINT = "I disagree: the payback assumes every office fills in its first quarter."


def _hands(wire: Any, start: int = 0) -> list[list[str]]:
    return [list(m.get("hands") or []) for m in wire.messages[start:] if m.get("type") == "hands"]


async def _da_hand_up(finance: Any, monkeypatch: Any, pause: float) -> tuple[Any, Any, Any, int]:
    """At the table, talking to the Financial Analyst; the Devil's Advocate (seated) will disagree with its next
    answer (forced with `dev_agent`, fake models only). Returns at the mark before the question."""
    import app.voice.session as voice

    monkeypatch.setattr(voice, "HAND_PAUSE_S", pause)
    session, wire, manager, _ = await at_the_table(finance)
    seated = manager.turn_step.seats(manager.session(session.session_id))
    assert DA in seated and FA in seated, seated
    await say(session, wire, "I want to speak to the Financial Analyst.")
    assert manager.dev_agent("Devil's Advocate", disagree=POINT)
    return session, wire, manager, len(wire.messages)


@pytest.mark.asyncio
async def test_b_a_hand_goes_up_and_the_advisor_gives_it_the_floor_at_the_pause(finance: Any, monkeypatch: Any) -> None:
    """The Financial Analyst answers; the Devil's Advocate disagrees: ✋ on its seat, it waits (never takes the floor),
    and when George has finished the Advisor gives it the floor and it says its point, once."""
    session, wire, manager, shown = await _da_hand_up(finance, monkeypatch, pause=0.3)
    try:
        mark = len(says(wire))
        await say(session, wire, "What is our runway?")
        await wait_for(lambda: (DA, POINT) in says(wire)[mark:], 20)
        await settled(wire, session)
        lines = says(wire)[mark:]
        give = (HOST, manager.give_line(DA))  # B4-fix6 D2: she asks for the point or the concern, briefly
        assert give[1].startswith("Victor, your hand is up.") and "riefly" in give[1]
        answer = next(i for i, (s, t) in enumerate(lines) if s == FA)
        assert answer < lines.index(give) < lines.index((DA, POINT)), lines
        assert [t for s, t in lines if s == DA] == [POINT], lines  # it spoke once, when given the floor
        assert [h for h in _hands(wire, shown) if h] == [[DA]] and _hands(wire, shown)[-1] == [], _hands(wire, shown)
        # B4-fix6 D2 (founder decision, 1 Jan): the floor goes back to him, and the seat he selected stays selected
        assert manager.session(session.session_id).floor.talking_to == FA
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_b_the_owner_says_go_ahead_and_the_agent_makes_its_point(finance: Any, monkeypatch: Any) -> None:
    """ "Go ahead, Victor." gives the raised hand the floor at once: its point, in its own voice, no "has a point"."""
    session, wire, manager, shown = await _da_hand_up(finance, monkeypatch, pause=30.0)
    try:
        await say(session, wire, "What is our runway?")
        await wait_for(lambda: [DA] in _hands(wire, shown), 20)
        await settled(wire, session)
        lines = await say(session, wire, "Go ahead, Victor.")
        assert (DA, POINT) in lines and not [t for _s, t in lines if "has a point" in t], lines
        assert manager.session(session.session_id).floor.hands == [] and _hands(wire, shown)[-1] == []
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_b_hands_wait_their_turn_and_come_down_at_the_close(finance: Any, monkeypatch: Any) -> None:
    """B4-fix6 D2 (founder decision, 1 Jan; before, a hand came down unsaid when he asked another agent): whatever he
    asks next, a hand stays up until it has had the floor. The close takes it down."""
    session, wire, manager, shown = await _da_hand_up(finance, monkeypatch, pause=30.0)
    try:
        await say(session, wire, "What is our runway?")
        await wait_for(lambda: [DA] in _hands(wire, shown), 20)
        await settled(wire, session)
        await say(session, wire, "And how does that change next year?")
        assert manager.session(session.session_id).floor.hands == [DA]  # a follow-up: same topic
        await say(session, wire, "I want to speak to the Prioritiser.")
        assert manager.session(session.session_id).floor.hands == [DA] and _hands(wire, shown)[-1] == [DA]
        await say(session, wire, "Close the meeting.")
        await wait_for(lambda: _hands(wire, shown)[-1] == [], 10)
        assert manager.session(session.session_id).floor.hands == []
        assert POINT not in [t for _s, t in says(wire)]
    finally:
        await session.close()


@pytest.mark.parametrize(
    ("words", "hands", "agent"),
    [
        ("Go ahead, Victor.", ["devils_advocate"], "devils_advocate"),
        ("Victor, go ahead.", ["devils_advocate"], "devils_advocate"),
        ("Go ahead, Devil's Advocate.", ["devils_advocate"], "devils_advocate"),
        ("Yes, go ahead.", ["devils_advocate"], "devils_advocate"),
        ("Go ahead, George.", ["devils_advocate"], None),  # George has no hand up
        ("Go ahead.", [], None),
        ("What is our runway?", ["devils_advocate"], None),
    ],
)
def test_b_go_ahead_names_the_raised_hand(words: str, hands: list[str], agent: str | None) -> None:
    from app.conversation.manager import ConversationManager

    manager = ConversationManager.__new__(ConversationManager)
    from app.conversation.turn_step import TurnStep

    step = TurnStep(manager)
    session = type("S", (), {})()
    session.floor = type("F", (), {"hands": hands})()
    assert step.go_ahead(session, words) == agent


# --- Part C: agent names (rebuild of the stale names PR on main) ----------------------------------------------------
NAMES = {
    "advisor": "Meera",
    "financial_analyst": "George",
    "market_scout": "Leo",
    "librarian": "Emma",
    "people_ops": "Priya",
    "revenue_customer": "Ravi",
    "regulatory_tax": "Arjun",
    "prioritiser": "Sarah",
    "perspective_lens": "Isabel",
    "devils_advocate": "Victor",
    "memo_writer": "Alice",
}


def test_c_every_agent_has_the_founders_name() -> None:
    from app.voice.cast import first_names

    assert first_names() == NAMES


@pytest.mark.parametrize(
    ("words", "rule", "agent", "question"),
    [
        ("Sarah, what should we do first?", "talk_to", "prioritiser", "what should we do first?"),
        ("I want to speak to Sarah.", "talk_to", "prioritiser", ""),
        ("Okay, I want to speak to Prioritiser", "talk_to", "prioritiser", ""),
        ("George, what's our runway?", "talk_to", "financial_analyst", "what's our runway?"),
        ("Can I get Victor?", "add", "devils_advocate", None),
        ("Talk to Leo", "talk_to", "market_scout", ""),
        ("Victory is near", None, None, None),  # never a fuzzy first name
    ],
)
def test_c_an_agent_is_addressed_by_name_or_role(
    finance: Any, words: str, rule: str | None, agent: str, question: Any
) -> None:
    from tests.test_meeting_golden import golden

    session, _wire, manager, _ = golden(finance)
    found = manager.turn_step.rule(manager.session(session.session_id), words)
    assert (found.name, found.agent) == (rule, agent) if rule else found is None, found
    if question is not None:
        assert manager.talk_request(words) == (agent, question)


def test_c_the_recogniser_expects_the_seated_agents_names() -> None:
    from app.voice.domain import meeting_terms

    assert {"Sarah", "Victor"} <= set(meeting_terms("Dubai office", ["prioritiser", "devils_advocate"]))
