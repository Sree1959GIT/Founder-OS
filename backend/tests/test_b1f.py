"""B1f of Context & deliberation: the founder's cloud test on 23ab193 (13 Dec, 08:55-09:10 IST, Groq). Fake providers
only, never a real key. Each item through the voice path (the fake recogniser hears the founder's exact words) and,
where it applies, the typed path; each test fails on 23ab193 unless it is marked as a guard. The browser checks for
items 1-2 are in `frontend/e2e/b1f.spec.ts`.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any

import pytest

from app.voice.cast import HOST
from tests.test_b1d import heard_all
from tests.test_b1e import FA, _cloud_on, say
from tests.test_fix_round11 import at_the_table, settled, spoken
from tests.test_m7g2b import finance as finance_fixture
from tests.test_meeting_golden import responder, says
from tests.test_meeting_golden_f107 import asked_of
from tests.test_voice_round2 import wait_for

finance = finance_fixture
DA = "devils_advocate"
PR = "prioritiser"
ADVISOR_ANSWER = "My view: start small and check demand first."  # the golden fake's Advisor (advise) text


def _agent(manager: Any, name: str, *, fail: bool = False, delay: float = 0.0) -> None:
    """The named agent's own call fails (an error the agent cannot fall back from: its run gives no answer of its own,
    as on Groq's 429 that morning) and/or its run is slow (throttled Groq, then Gemini)."""
    router = manager.orchestrator.router
    previous = router.local.default or responder

    def reply(messages: list[Any], tools: Any, schema: Any) -> Any:
        system = str(messages[0].content) if messages else ""
        if fail and f"You are the {name}" in system and schema is None:
            raise RuntimeError("HTTP 429: Limit 8000 tokens per minute")
        return previous(messages, tools, schema)

    router.local.default = reply
    if delay:
        orch = manager.orchestrator
        original = orch._execute
        kind = name.lower().replace("'", "").replace(" ", "_")

        async def execute(run: Any) -> Any:
            if getattr(run, "solo", None) == kind:
                await asyncio.sleep(delay)
            return await original(run)

        orch._execute = execute


def _from(wire: Any, mark: int, who: str) -> list[str]:
    return [t for s, t in says(wire)[mark:] if s == who and not t.startswith(("One moment", "Just a moment", "Bear"))]


# --- item 1: an answer to the owner's question is always said -------------------------------------------------------
@pytest.mark.asyncio
async def test_item1a_an_agent_whose_own_call_failed_still_answers_in_its_own_voice(finance: Any) -> None:
    """13 Dec log "None's late answer is not said: the floor is financial_analyst": the agent's run gave no answer of
    its own, the Advisor wrote one and the run's speaker became None; the guard dropped it. Now the agent answers in
    its own voice (from its findings and the record), and never the Advisor in its place."""
    session, wire, manager, _ = await at_the_table(finance)
    try:
        _agent(manager, "Financial Analyst", fail=True)
        mark = len(says(wire))
        await say(session, wire, "Financial Analyst, do you think we have that kind of money to spend?")
        await wait_for(lambda: bool(_from(wire, mark, FA)), 20)
        assert len(_from(wire, mark, FA)[-1].split()) > 4, says(wire)[mark:]
        assert ADVISOR_ANSWER not in [t for _s, t in says(wire)[mark:]]
    finally:
        await session.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("add", ["I want to get Prioritiser.", "Can I get Prioritiser?"])
async def test_item1b_a_slow_prioritiser_keeps_the_floor_and_answers(finance: Any, monkeypatch: Any, add: str) -> None:
    """13 Dec 09:08:51 "prioritiser's late answer is not said: the floor is None": "I want to get Prioritiser." then
    "What should be our priority now?"; her answer took longer than the held agenda waits, so the floor went back to
    the Advisor ("a hand-over that gave no answer") and the answer that came was dropped."""
    import app.voice.session as voice

    monkeypatch.setattr(voice, "HELD_WAIT_S", 1.0)
    session, wire, manager, _ = await at_the_table(finance)
    try:
        await say(session, wire, add)
        state = manager.session(session.session_id)
        assert state.floor.talking_to == PR
        _agent(manager, "Prioritiser", delay=2.5)
        mark = len(says(wire))
        heard_all(session)
        await spoken(session, "What should be our priority now?")
        await wait_for(lambda: bool(_from(wire, mark, PR)), 20)
        assert state.floor.talking_to == PR  # never taken back while her answer was coming
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_item1c_never_dropped_because_the_floor_went_to_none(finance: Any) -> None:
    """The founder's rule: never drop on None. The floor reset by the app (not by the owner) while the answer is made:
    the answer is said."""
    session, wire, manager, _ = await at_the_table(finance)
    try:
        _agent(manager, "Financial Analyst", delay=1.5)
        state = manager.session(session.session_id)
        mark = len(says(wire))
        heard_all(session)
        await spoken(session, "Financial Analyst, do you think we have that kind of money to spend?")
        await wait_for(lambda: bool(asked_of(manager, FA)), 10)
        state.floor.back()  # the app's own reset (an agenda resuming), not the owner
        await wait_for(lambda: bool(_from(wire, mark, FA)), 20)
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_item1d_guard_an_owner_who_moved_on_explicitly_is_not_talked_over(finance: Any) -> None:
    """Guard (B1e item 7 kept): the owner taps the Advisor's face before the answer is ready: it is not said."""
    session, wire, manager, _ = await at_the_table(finance)
    try:
        _agent(manager, "Financial Analyst", delay=1.5)
        mark = len(says(wire))
        heard_all(session)
        await spoken(session, "Financial Analyst, what would three support hires cost us?")
        await wait_for(lambda: bool(asked_of(manager, FA)), 10)
        manager.talk_to(session.session_id, "advisor")  # the tap on her face
        await asyncio.sleep(3.0)
        await settled(wire, session)
        assert not _from(wire, mark, FA), says(wire)[mark:]
    finally:
        await session.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("first", "then", "other"),
    [
        ("Prioritiser, what should be our priority now?", "Financial Analyst, what's your take on that?", PR),
        (
            "Financial Analyst, do you think we have that kind of money to spend?",
            "Prioritiser, what's your take on that?",
            FA,
        ),
    ],
)
async def test_item1e_your_take_on_that_answers_what_the_other_agent_just_said(
    finance: Any, first: str, then: str, other: str
) -> None:
    """Agent to agent: "<Agent>, what's your take on that?" right after another agent spoke: the agent named responds
    to what that agent just said (its words are in the question), and answers aloud."""
    session, wire, manager, _ = await at_the_table(finance)
    try:
        mark = len(says(wire))
        await say(session, wire, first)
        await wait_for(lambda: bool(_from(wire, mark, other)), 20)
        await settled(wire, session)
        point = _from(wire, mark, other)[-1]
        named = FA if other == PR else PR
        mark = len(says(wire))
        await say(session, wire, then)
        await wait_for(lambda: bool(_from(wire, mark, named)), 20)
        question = asked_of(manager, named)[-1]
        assert point[:40] in question, question
    finally:
        await session.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "words",
    [
        "I want Devil's Advocate's input on Financial Analyst points.",
        "Yeah. What did it? Devil's Advocate to speak about this whatever financial analyst spoke now.",
    ],
)
async def test_item1f_long_sentences_addressed_to_an_agent_get_its_answer(finance: Any, words: str) -> None:
    """13 Dec: these went silent. Devil's Advocate answers, on the Financial Analyst's points (his words are in the
    question)."""
    session, wire, manager, _ = await at_the_table(finance)
    try:
        mark = len(says(wire))
        await say(session, wire, "Financial Analyst, do you think we have that kind of money to spend?")
        await wait_for(lambda: bool(_from(wire, mark, FA)), 20)
        await settled(wire, session)
        point = _from(wire, mark, FA)[-1]
        mark = len(says(wire))
        await say(session, wire, words)
        await wait_for(lambda: bool(_from(wire, mark, DA)), 20)
        question = asked_of(manager, DA)[-1]
        assert "Financial Analyst" in question and point[:30] in question, question
        assert ADVISOR_ANSWER not in [t for _s, t in says(wire)[mark:]]
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_item1e_a_greeting_is_never_quoted_as_the_other_agents_point(finance: Any) -> None:
    """Windows CI (G29): the other agent's answer was still on its way, so the last thing it had said was its
    greeting; "what's your take on that?" then asked about "Financial Analyst here. Which numbers shall we look at?".
    A greeting is no point: the agent's last real line is quoted."""
    from app.conversation.manager import _point

    for line in (
        "Financial Analyst here. Which numbers shall we look at?",
        "Prioritiser here.",
        "People & Ops is still here. Go ahead.",
        "The Devil's Advocate is here. Go ahead.",
        "Yes, I'm here. Go ahead.",
    ):
        assert not _point(line), line
    assert _point("Prioritiser here. I'd start with the remote rep: it tests demand for less.")
    assert _point("The cash may hold, but the demand behind the office is unproven.")
    session, _wire, manager, _ = await at_the_table(finance)
    try:
        state = manager.session(session.session_id)
        state.floor.said = [
            *state.floor.said,
            (FA, "A small office fits our cash if local rents stay flat."),
            (FA, "Financial Analyst here. Which numbers shall we look at?"),
        ]
        question = manager._referred(state, "", True, DA)
        assert "A small office fits our cash" in question and "Which numbers" not in question, question
        points = manager._points_of(state, "the Financial Analyst's points")
        assert "Which numbers" not in points, points
    finally:
        await session.close()


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


HOST_ = HOST  # (kept for the items below)


# --- item 2: the named agent answers the question as asked -----------------------------------------------------------
FRAGMENTS = [
    "Financial Analyst, do you think we have that kind of money to spend",
    "to appoint a remote rep in Dubai?",
    "in January, 2027?",
]


def _remote_rep(manager: Any, session_id: str) -> str:
    """The record's option line for "One remote rep" (engine figures), as the record and the screen show it."""
    from app.voice import boardroom

    state = manager.session(session_id)
    run = manager.orchestrator.runs.get(state.floor.meeting or "") or manager._open_decision(state)
    frame = run.result.decision_frame
    option = next(o for o in frame.options if o.name == "One remote rep")
    return boardroom.option_line(option, boardroom._currency(run.result))


def _said_raw(wire: Any, mark: int, who: str) -> list[str]:
    """The lines as sent (text and its written form, before the voice's spoken wording)."""
    out = []
    for m in wire.of("say")[mark:]:
        if (m.get("speaker") or HOST) == who:
            out.append(" ".join(str(m.get(k) or "") for k in ("text", "display", "written", "caption")))
    return out


@pytest.mark.asyncio
async def test_item2a_a_question_cut_into_three_utterances_is_asked_once_whole(finance: Any) -> None:
    """13 Dec: "Financial Analyst, do you think we have that kind of money to spend" / "to appoint a remote rep in
    Dubai?" / "in January, 2027?" came as three turns; each cancelled the answer before, the last was asked alone and
    the Advisor's "Let's stay focused on the full Dubai office…" was all that was heard. Now he is asked the whole
    question once and answers it; the Advisor never speaks in his place."""
    session, wire, manager, _ = await at_the_table(finance)
    try:
        _agent(manager, "Financial Analyst", delay=1.0)
        mark = len(says(wire))
        heard_all(session)
        for words in FRAGMENTS:
            await spoken(session, words)
            await asyncio.sleep(0.2)
        await wait_for(lambda: bool(_from(wire, mark, FA)), 25)
        await settled(wire, session)
        asked = asked_of(manager, FA)[-1]
        assert "money to spend to appoint a remote rep in Dubai in January, 2027" in asked, asked
        hers = [t for s, t in says(wire)[mark:] if s == HOST and not t.startswith(("One moment", "Just a", "Bear"))]
        assert not [t for t in hers if t.startswith("Let's stay focused")], hers
        # the agent's call had the option's engine figures to answer from
        calls = [
            c
            for c in manager.orchestrator.router.local.calls
            if "remote rep in Dubai in January" in str(c["messages"][-1].content)
        ]
        assert calls and _remote_rep(manager, session.session_id) in str(calls[-1]["messages"][-1].content)
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_item2b_his_answer_uses_the_options_when_his_own_call_fails(finance: Any) -> None:
    """The Financial Analyst's own call failed (Groq 429, 13 Dec): his answer is still about a remote rep in January
    2027, from the record's options (One remote rep: its monthly cost and runway effect), in his own voice."""
    session, wire, manager, _ = await at_the_table(finance)
    try:
        _agent(manager, "Financial Analyst", fail=True)
        mark = len(says(wire))
        heard_all(session)
        await spoken(session, "Financial Analyst, do you think we have that kind of money to spend to appoint a "
                              "remote rep in Dubai in January, 2027?")  # fmt: skip
        await wait_for(lambda: bool(_from(wire, mark, FA)), 20)
        line = " ".join(_said_raw(wire, mark, FA))
        assert "one remote rep" in line.lower() and "January 2027" in line, line  # B2b: "the money for one remote rep"
        cost = _remote_rep(manager, session.session_id).split(": ", 1)[1].split(",")[0]  # "$11,924.00 a month"
        figure = re.search(r"[\d,]+(?:\.\d+)?", cost).group(0).split(".")[0]
        spoken_line = " ".join(_from(wire, mark, FA))
        assert figure in line or "thousand" in spoken_line, (line, cost)
        assert ADVISOR_ANSWER not in [t for _s, t in says(wire)[mark:]]
    finally:
        await session.close()


def test_item2c_the_option_is_found_in_the_question_as_asked() -> None:
    """Unit: "a remote rep" names "One remote rep"; a date is kept as said; no option named, no option answer."""
    from app.conversation.turn_step import continuation, joined

    assert continuation("to appoint a remote rep in Dubai?") and continuation("in January, 2027?")
    assert not continuation("And what about the rents?") and not continuation("Financial Analyst, to whom?")
    whole = joined(joined(FRAGMENTS[0].split(", ", 1)[1], FRAGMENTS[1]), FRAGMENTS[2])
    assert (
        whole == "do you think we have that kind of money to spend to appoint a remote rep in Dubai in January, 2027?"
    )


# --- item 3: a cloud provider's tokens-per-minute budget ------------------------------------------------------------
GROQ_429 = (
    "Rate limit reached for model `openai/gpt-oss-120b` in organization `org_test` service tier `on_demand` on tokens "
    "per minute (TPM): Limit 8000, Used 7210, Requested 1300. Please try again in 3.825s. Need more tokens?"
)


class _Clock:
    """A fake clock whose sleep moves it on (the budget's waits take no real time)."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def _groq(**kw: Any) -> Any:
    from app.llm.fake import FakeProvider

    return FakeProvider(name="groq", model="openai/gpt-oss-120b", is_cloud=True, **kw)


def test_item3a_calls_wait_in_order_under_the_providers_limit() -> None:
    """Groq's free tier: 8000 tokens a minute. A call that would go over waits until the window has room (in order,
    one queue per provider); the first wait over 2 s is reported once as the cloud model being busy."""
    from app.llm.budget import TokenBudget

    clock = _Clock()
    budget = TokenBudget({"groq": 8000}, clock=clock, sleep=clock.sleep)
    busy: list[tuple[str, float]] = []
    budget.on_busy = lambda name, seconds: busy.append((name, seconds))
    groq, gemini = _groq(), type("P", (), {"name": "gemini", "model": "flash"})()

    async def run() -> list[float]:
        first = await budget.admit(groq, 5000)
        clock.now += 30
        second = await budget.admit(groq, 5000)  # 10000 > 8000: waits until the first leaves the window
        other = await budget.admit(gemini, 50000)  # no limit known for gemini: never waits
        return [first, second, other]

    waited = asyncio.run(run())
    assert waited[0] == 0 and waited[2] == 0
    assert waited[1] == pytest.approx(30.0)  # the first call (at 1000) leaves the 60 s window at 1060; now is 1030
    assert busy == [("groq", pytest.approx(30.0))]


def test_item3b_the_limit_is_learned_from_the_429_and_the_window_is_full_until_its_reset() -> None:
    from app.llm.budget import TokenBudget, stated_limit, stated_wait

    assert stated_limit(GROQ_429) == 8000 and stated_wait(GROQ_429) == pytest.approx(3.825)
    assert stated_wait("Please try again in 1m2.5s") == pytest.approx(62.5) and stated_limit("Bad request") is None
    clock = _Clock()
    budget = TokenBudget(clock=clock, sleep=clock.sleep)  # no limit in the settings: learned from the refusal
    groq = _groq()
    assert budget.refused(groq, GROQ_429) == pytest.approx(3.825)
    assert budget.limit(groq) == 8000
    assert budget.wait_for(groq, 1300) == pytest.approx(3.825)  # the provider's own reset, not a whole minute


def test_item3c_a_429_at_the_per_minute_limit_is_retried_on_the_same_model_never_another() -> None:
    """13 Dec: each Groq 429 fell over to Gemini mid-meeting. Now the call waits for Groq's stated reset and goes to
    Groq again: the meeting stays on one model, and the busy notice is given (said once per meeting). B3-fix2 item 1:
    this is the Advisor's own call; a team call goes to the local model instead (test_b3_fix2)."""
    from app.llm.base import LLMError, Message
    from app.llm.budget import TokenBudget
    from app.llm.fake import FakeProvider
    from app.llm.router import LLMRouter

    groq = _groq(script=[LLMError("HTTP 429", status=429, detail=GROQ_429), "From Groq."])
    router = LLMRouter(FakeProvider(name="ollama", model="qwen3:8b", text="From Local."), groq, cloud_allowed=True)
    clock = _Clock()
    router.budget = TokenBudget(clock=clock, sleep=clock.sleep)
    router.sleep = clock.sleep
    busy: list[str] = []
    switched: list[Any] = []
    router.on_busy = busy.append
    router.on_switch = lambda name, **kw: switched.append((name, kw))
    completion = asyncio.run(
        router.complete("cloud", [Message.user("What does a remote rep cost?")], agent_type="advisor")
    )
    assert completion.text == "From Groq." and completion.provider == "groq"
    assert len(groq.calls) == 2 and not switched
    assert busy == ["groq"] and clock.slept == [pytest.approx(3.825)]
    assert router.budget.limit(groq) == 8000


def test_item3d_any_switch_of_model_mid_answer_shows_the_badge() -> None:
    """Never a switch of provider unseen: a fallback the usage-limit line does not announce (a busy server, a refused
    key, a quota) still calls the switch notice (the badge by the Advisor's face)."""
    from app.llm.base import LLMError, Message
    from app.llm.fake import FakeProvider
    from app.llm.router import LLMRouter

    groq = _groq(script=[LLMError("HTTP 503", status=503, detail="Service unavailable")])
    router = LLMRouter(FakeProvider(name="ollama", model="qwen3:8b", text="From Local."), groq, cloud_allowed=True)
    switched: list[tuple[str, str]] = []
    router.on_switch = lambda name, to=None, **_: switched.append((name, getattr(to, "name", "")))
    completion = asyncio.run(router.complete("cloud", [Message.user("q")]))
    assert completion.text == "From Local."
    assert switched == [("groq", "ollama")]


@pytest.mark.asyncio
async def test_item3e_the_busy_line_is_said_once_and_the_agent_still_answers_on_the_same_model(finance: Any) -> None:
    """In a meeting on Groq: the Devil's Advocate's calls hit the per-minute limit twice. It still answers, and no
    switch of the meeting is made. B3-fix2 item 1 (15 Dec evening) replaces the wait on Groq for a team call: near the
    limit the agent answers from the local model (named in the header, nothing said), and the Advisor stays on Groq."""
    from app.conversation.manager import CLOUD_BUSY, SWITCHING_TO
    from app.llm.base import LLMError
    from app.llm.budget import TokenBudget

    session, wire, manager, _ = await at_the_table(finance)
    try:
        router = manager.orchestrator.router
        refusals = {"left": 2}

        def reply(messages: list[Any], tools: Any, schema: Any) -> Any:
            system = str(messages[0].content) if messages else ""
            if "You are the Devil's Advocate" in system and schema is None and refusals["left"]:
                refusals["left"] -= 1
                raise LLMError("HTTP 429", status=429, detail=GROQ_429.replace("3.825s", "0.3s"))
            return responder(messages, tools, schema)

        router.cloud_allowed = True
        router.cloud = _groq(default=reply)
        router.budget = TokenBudget()
        mark, shown = len(says(wire)), len(wire.messages)
        await say(session, wire, "I want Devil's Advocate's input on Financial Analyst points.")
        await wait_for(lambda: bool(_from(wire, mark, DA)), 25)
        await say(session, wire, "Devil's Advocate, what worries you most about a remote rep?")
        await settled(wire, session)
        assert len(_from(wire, mark, DA)) >= 2, says(wire)[mark:]
        lines = [t for _s, t in says(wire)[mark:]]
        assert lines.count(CLOUD_BUSY) == 0, lines  # B3-fix2 item 1: a team call never waits on Groq
        assert not refusals["left"]
        badges = [m.get("text", "") for m in wire.messages[shown:] if m.get("type") == "narration"]
        assert not [b for b in badges if b.startswith(SWITCHING_TO.split("{")[0])], badges
        assert router.chain("cloud_allowed", agent_type=DA)[0].name == "groq"
        assert router.chain("cloud", agent_type="advisor")[0].name == "groq" and not router.stay_local
        assert DA in router.local_agents  # the header names it on local for a while
    finally:
        await session.close()


def _long_record() -> Any:
    """A record the size of the 13 Dec meeting: five agents' findings with figures and sources, a challenge and its
    replies, the options, scenarios and a long talk."""
    from app.conversation.record import MeetingRecord

    record = MeetingRecord(meeting_id="run_x", objective="Should we open an office in Dubai?")
    sentence = "Local rents in Dubai are rising and a small office would take most of the runway we have left. "
    for agent in ("financial_analyst", "market_scout", "regulatory_tax", "librarian", "devils_advocate"):
        for n in range(3):
            record.add_finding(agent, f"{n}: " + sentence * 4, ["$11,924/month"], ["vault/dubai.md"])
    record.note("devils_advocate", "The plan assumes demand we have not seen. " * 5, kind="challenge")
    record.note("financial_analyst", "The figures show the cost is real. " * 5, kind="reply")
    record.options = [
        "Full Dubai office: $48,000 one-off, $31,500 a month, runway down 2.6 months",
        "One remote rep: $11,924 a month, runway down 0.8 months",
        "Wait six months: no cost now, runway unchanged",
    ]
    record.leading = "One remote rep"
    record.scenarios = [("financial_analyst", "What if rents rise 10%?", sentence * 3)] * 4
    for n in range(14):
        record.note("founder" if n % 2 else "financial_analyst", f"line {n}: " + sentence * 2)
    return record


def test_item3f_an_agents_follow_up_carries_a_smaller_record_with_the_options_and_the_last_lines() -> None:
    """Smaller prompts for agent follow-ups: the compact record keeps the objective, every option's engine figures
    and the last lines of talk, and is well under half the whole record."""
    record = _long_record()
    whole, small = record.prompt_block(FA), record.prompt_block(FA, compact=True)
    assert len(small) < 0.5 * len(whole), (len(small), len(whole))
    assert record.objective in small and "Leading option: One remote rep" in small
    for option in record.options:
        assert option in small, option  # engine figures are never cut
    assert "line 13:" in small and "line 8:" in small and "line 2:" not in small  # the last lines of talk


@pytest.mark.asyncio
async def test_item3g_an_agents_follow_up_in_the_meeting_is_asked_with_the_compact_record(finance: Any) -> None:
    session, wire, manager, _ = await at_the_table(finance)
    try:
        mark = len(says(wire))
        await say(session, wire, "Financial Analyst, what would a remote rep cost us?")
        await wait_for(lambda: bool(_from(wire, mark, FA)), 20)
        calls = manager.orchestrator.router.local.calls
        sent = [c for c in calls if "You are the Financial Analyst" in str(c["messages"])]
        assert sent and "Options (engine figures):" in str(sent[-1]["messages"])
    finally:
        await session.close()


# --- item 5: "Let's do local." switches to the local model, by rule --------------------------------------------------
def test_item5a_lets_do_local_is_a_request_for_the_local_model() -> None:
    from app.conversation.turn_step import cloud_request, local_request

    for said in ["Let's do local.", "Let's do local now.", "Let's go local.", "Let's do local, please.",
                 "Can we do local?", "OK, let's do the local one.", "Let's use local."]:  # fmt: skip
        assert local_request(said) and not cloud_request(said), said
    for said in ["What do local rents cost?", "Let's do local hiring first.", "Do local customers pay on time?",
                 "Let's not do local.", "Are we on local now?"]:  # fmt: skip
        assert not local_request(said), said


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["voice", "typed"])
async def test_item5b_lets_do_local_switches_at_once_with_no_model_call(finance: Any, path: str) -> None:
    from app.conversation.manager import ON_LOCAL
    from tests.test_b1_turn_step import home
    from tests.test_b1b import turn_text

    session, wire, manager = await home(finance)
    try:
        _cloud_on(manager)
        brief, reply = await turn_text(path, session, wire, manager, "Let's do local.")
        assert brief["rule"] == "local" and brief["advisor_calls"] == 0, brief
        assert reply in (ON_LOCAL, "I'm switching to local mode for now."), reply
        assert manager.orchestrator.router.stay_local is True and manager.model_mode == "local"
    finally:
        await session.close()


# --- item 4: the meeting's context survives a change of model -------------------------------------------------------
DA_POINT = "The plan assumes demand we have not seen yet."


def _da_on_groq(manager: Any, *, fail_after: int | None = None) -> Any:
    """The meeting on Groq; the Devil's Advocate says `DA_POINT` first. `fail_after`: its later calls on Groq fail
    (503, a busy server) so they fall back to the local model."""
    from app.llm.base import LLMError

    router = manager.orchestrator.router
    count = {"da": 0}

    def reply(messages: list[Any], tools: Any, schema: Any) -> Any:
        system = str(messages[0].content) if messages else ""
        if "You are the Devil's Advocate" in system and schema is None:
            count["da"] += 1
            if fail_after is not None and count["da"] > fail_after:
                raise LLMError("HTTP 503", status=503, detail="Service unavailable")
            if count["da"] == 1:
                return DA_POINT
        return responder(messages, tools, schema)

    router.cloud_allowed = True
    router.cloud = _groq(default=reply)
    return router


def _da_calls(provider: Any) -> list[str]:
    return [
        "\n".join(str(m.content) for m in c["messages"])
        for c in provider.calls
        if c["messages"] and "You are the Devil's Advocate" in str(c["messages"][0].content) and not c["json_schema"]
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["voice", "settings", "fallback"])
async def test_item4_after_a_change_of_model_the_same_agent_answers_a_follow_up_in_context(
    finance: Any, how: str
) -> None:
    """Switch model mid-meeting (by voice, from Settings, or a fallback), then ask the same agent a follow-up: it still
    has the floor, and its call on the new model carries the meeting so far (the record, the last lines, its own
    point) and the owner's pending question; it answers in its own voice. Guard: this passes on 23ab193 too (the
    switch itself kept the context, also mid-answer and on a 429 fallback); `item4b` is the founder's failure."""
    session, wire, manager, _ = await at_the_table(finance)
    try:
        router = _da_on_groq(manager, fail_after=1 if how == "fallback" else None)
        await say(session, wire, "I want to speak to the Devil's Advocate.")
        mark = len(says(wire))
        await say(session, wire, "What worries you most about the Dubai office?")
        await wait_for(lambda: DA_POINT in _from(wire, mark, DA), 20)
        await settled(wire, session)
        if how == "voice":
            await say(session, wire, "Switch to local.")
        elif how == "settings":
            manager.set_model_mode("local")
        state = manager.session(session.session_id)
        assert state.floor.talking_to == DA, state.floor.talking_to  # the switch never takes the floor from it
        mark = len(says(wire))
        await say(session, wire, "And what would change your mind on that?")
        await wait_for(lambda: bool(_from(wire, mark, DA)), 20)
        assert not [t for s, t in says(wire)[mark:] if s == HOST and t == ADVISOR_ANSWER]
        calls = _da_calls(router.local)
        assert calls, "the follow-up was not asked on the local model"
        prompt = calls[-1]
        assert "MEETING RECORD" in prompt and DA_POINT in prompt, prompt[-1500:]
        assert "And what would change your mind on that?" in prompt
        assert "Should we open an office in Dubai?" in prompt  # the record's objective
    finally:
        await session.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["voice", "settings"])
async def test_item4b_after_a_switch_a_follow_up_whose_call_fails_is_still_answered_in_context(
    finance: Any, how: str
) -> None:
    """13 Dec: after the change of model the Financial Analyst's follow-up came to nothing, then the Advisor's "Let's
    stay focused on the full Dubai office". After a switch, his follow-up is answered in his own voice and in context
    (the owner's pending question about a remote rep in January 2027, from the record's options), even when his own
    call on the new model gives no answer."""
    session, wire, manager, _ = await at_the_table(finance)
    try:
        _cloud_on(manager)
        await say(session, wire, "I want to speak to the Financial Analyst.")
        mark = len(says(wire))
        await say(session, wire, "What would the full Dubai office cost us?")
        await wait_for(lambda: bool(_from(wire, mark, FA)), 20)
        await settled(wire, session)
        if how == "voice":
            await say(session, wire, "Switch to local.")
        else:
            manager.set_model_mode("local")
        assert manager.session(session.session_id).floor.talking_to == FA
        _agent(manager, "Financial Analyst", fail=True)
        mark = len(says(wire))
        await say(session, wire, "And what about a remote rep in January, 2027?")
        await wait_for(lambda: bool(_from(wire, mark, FA)), 20)
        line = " ".join(_said_raw(wire, mark, FA))
        assert "One remote rep" in line and "January 2027" in line, says(wire)[mark:]
        hers = [t for s, t in says(wire)[mark:] if s == HOST]
        assert not [t for t in hers if t.startswith("Let's stay focused") or t == ADVISOR_ANSWER], hers
    finally:
        await session.close()
