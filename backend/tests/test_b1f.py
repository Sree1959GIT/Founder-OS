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
from tests.test_b1e import FA, say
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
        assert "One remote rep" in line and "January 2027" in line, line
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
