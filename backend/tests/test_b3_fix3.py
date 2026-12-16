"""B3-fix3: the founder's local test of PR #28 on 16 Dec (Ollama, qwen3:8b, Local only, head 08df990). Fake providers
only, never a real key. Each test fails on 08df990 unless it is marked as a guard. Items in HANDOVER ("B3-fix3: Founder
feedback").
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests.test_m7g2b import finance as finance_fixture

finance = finance_fixture
pytestmark = pytest.mark.asyncio


# --- item 1: "Yes, let's start there." after Continue reaches the open item's owner, by rule ------------------------
@pytest.mark.parametrize("newer", ["open", "queue", "intent", "more"])
async def test_item1_start_there_reaches_the_owner_whatever_she_asked_since(
    finance: Any, tmp_path: Path, newer: str
) -> None:
    """16 Dec (live page and meeting_sim --local b3_next_day): "Yes, let's start there." got the Advisor's "Sorry, I
    didn't catch that. Say it again?". On qwen3:8b her "Shall we start there?" was no longer her open question (a model
    line of hers with a "?" becomes the open question; a queued point is offered), and the rule took the yes only with
    her question open or with nothing asked: the yes went to the model, which did not understand it. Now the rule takes
    it whatever was asked since, with no model call, and George answers about the open item."""
    from app.conversation.manager import Asked
    from tests.test_b3_fix import _next_day
    from tests.test_b3_threads import _turn
    from tests.test_meeting_golden import says

    session, wire, manager = await _next_day(finance, tmp_path)
    try:
        back = await _turn(session, wire, "Continue a discussion")
        assert any(t.endswith("Shall we start there?") for t in back), back
        state = manager.session(session.session_id)
        state.asked = Asked(kind=newer, ref="x", text="Is that what you had in mind?")  # as qwen3:8b's turn left it
        rule = manager.turn_step.rule(state, "Yes, let's start there.")
        assert rule is not None and rule.name == "start_there", rule  # the rule path: no model call
        mark = len(says(wire))
        await _turn(session, wire, "Yes, let's start there.")
        said = says(wire)[mark:]
        assert said and said[0][0] == "financial_analyst" and " I said " in said[0][1], said
        assert not any("say it again" in t.lower() or "didn't catch" in t.lower() for _w, t in said), said
    finally:
        await session.close()


# --- item 2: a line addressed to Meera is answered by her, never by the agent holding the floor ----------------------
async def _meeting_with_leo(finance: Any) -> tuple[Any, Any, Any]:
    """An open meeting, findings round done, Leo (Market Scout) answering the owner: the floor is his."""
    import asyncio

    from tests.test_meeting_golden import golden, said_after, say
    from tests.test_meeting_golden11 import agreed

    session, wire, manager, _ = golden(finance)
    await session.start()
    await asyncio.sleep(0.05)
    await agreed(session, wire)
    await said_after(wire, 0, lambda t: t == "Do you agree with the findings, or should we look into something?", 30)
    await say(session, "Leo, what do our competitors charge?")
    await asyncio.sleep(1.0)
    assert manager.session(session.session_id).floor.talking_to == "market_scout"
    return session, wire, manager


@pytest.mark.parametrize(
    ("said", "expect"),
    [
        (
            "Hey Meera, are the people still in this meeting?",
            "Yes, everyone's still here: George, the Financial Analyst",
        ),
        ("Hey Meera, are you there?", "Yes, I'm here. What would you like to go over?"),
        ("Hey Mira, are you there?", "Yes, I'm here. What would you like to go over?"),
        ("Leo, I want Meera to speak to me.", "I'm here. What would you like to go over?"),
        ("Are you there, Neera?", "Yes, I'm here. What would you like to go over?"),
    ],
)
async def test_item2_a_line_to_meera_is_hers(finance: Any, said: str, expect: str) -> None:
    """16 Dec, an open meeting: "Hey Meera, are the people still in this meeting?" and "Hey Meera, are you there?" were
    answered by Leo with "It depends…", and "Leo, I want Meera to speak to me." got no reply. Her name was no address
    (only "Advisor" was), so the line stayed with the agent holding the floor."""
    from tests.test_meeting_golden import said_after, say, says

    session, wire, manager = await _meeting_with_leo(finance)
    try:
        mark = len(says(wire))
        await say(session, said)
        await said_after(wire, mark, lambda t: t.startswith(expect), 10)
        first = says(wire)[mark:][0]
        assert first[0] == "advisor" and first[1].startswith(expect), says(wire)[mark:]
        assert not [w for w, _t in says(wire)[mark:] if w == "market_scout"], says(wire)[mark:]
        assert manager.session(session.session_id).floor.talking_to in (None, "advisor")
        assert not any(t.startswith(("Right, I'm back", "It depends")) for _w, t in says(wire)[mark:])
    finally:
        await session.close()


def test_item2_her_name_is_an_address_but_a_mention_is_not() -> None:
    from app.voice.boardroom import to_advisor

    assert to_advisor("Hey Meera, are you there?") == "are you there?"
    assert to_advisor("Mira, can you please give me a summary of the discussions?") == (
        "can you please give me a summary of the discussions?"
    )
    assert to_advisor("Leo, I want Meera to speak to me.") == ""
    assert to_advisor("Leo, what would Meera say about the costs?") is None  # guard: a mention is not an address
    assert to_advisor("Miracle cures are not a plan.") is None  # guard: a word that starts like her name


# --- item 3: questions about the meeting are answered from its record; no Home lines in an open meeting ---------------
HOME_LINES = ("Let me check the numbers.", "On it.", "decision behind this", "I'm back", "keeping an eye on it")


async def test_item3_options_so_far_come_from_the_record_leading_first(finance: Any) -> None:
    """16 Dec: "What are our options so far?" in an open meeting got "Let me check the numbers." / "On it…" / "Is there
    a decision behind this, or are you keeping an eye on it for now?" and KPI read-outs (a Home lookup). Now the
    meeting's options, the leading one first, rounded; no lookup run."""
    import asyncio

    from tests.test_meeting_golden import said_after, say, says

    session, wire, manager = await _meeting_with_leo(finance)
    try:
        runs = len(manager.orchestrator.runs)
        mark = len(says(wire))
        await say(session, "What are our options so far?")
        await said_after(wire, mark, lambda t: t.startswith("So far we have"), 10)
        await asyncio.sleep(1.0)
        said = says(wire)[mark:]
        line = next(t for _w, t in said if t.startswith("So far we have"))
        assert line.index("Travel-led pilot".lower()) < line.index("full office"), line
        assert "thousand" in line and ".00" not in line and "$" not in line, line  # rounded, spoken figures
        assert not [t for _w, t in said if any(h in t for h in HOME_LINES)], said
        assert len(manager.orchestrator.runs) == runs  # no lookup
    finally:
        await session.close()


async def test_item3_a_summary_of_the_discussions_is_this_meeting(finance: Any) -> None:
    """16 Dec: "Mira, can you please give me a summary of the discussions?" got "Right, I'm back. What shall we look
    at?". Now she sums up this meeting from its record: the options rounded, where the team leans."""
    import asyncio

    from tests.test_meeting_golden import said_after, say, says

    session, wire, _manager = await _meeting_with_leo(finance)
    try:
        mark = len(says(wire))
        await say(session, "Mira, can you please give me a summary of the discussions?")
        await said_after(wire, mark, lambda t: t.startswith("Here's where we are on"), 10)
        await asyncio.sleep(1.0)
        said = says(wire)[mark:]
        line = next(t for w, t in said if t.startswith("Here's where we are on") and w == "advisor")
        assert "travel-led pilot" in line.lower() and ".00" not in line and "(assumption" not in line, line
        assert not [t for _w, t in said if any(h in t for h in HOME_LINES)], said
    finally:
        await session.close()


async def test_item3_a_lookup_in_a_meeting_says_no_home_lines(finance: Any) -> None:
    """Guard (passes on 08df990 too): a plain question to her in an open meeting may still be answered from the numbers,
    but never with Home's lines around it ("On it.", "Let me check the numbers.", "Is there a decision behind
    this…?")."""
    import asyncio

    from tests.test_meeting_golden import say, says

    session, wire, _manager = await _meeting_with_leo(finance)
    try:
        mark = len(says(wire))
        await say(session, "Meera, how did sales do last month?")
        await asyncio.sleep(4.0)
        said = says(wire)[mark:]
        assert said, said
        assert not [t for _w, t in said if any(h in t for h in HOME_LINES)], said
    finally:
        await session.close()


@pytest.mark.parametrize("said", ["Back to the Advisor.", "Advisor."])
async def test_item3_back_to_her_in_a_meeting_is_never_homes_im_back(finance: Any, said: str) -> None:
    """16 Dec: in an open meeting she answered "Right, I'm back. What shall we look at?" (Home's line for the floor
    coming back to her). At the table: "I'm here. What would you like to go over?"."""
    import asyncio

    from tests.test_meeting_golden import said_after, say, says

    session, wire, _manager = await _meeting_with_leo(finance)
    try:
        mark = len(says(wire))
        await say(session, said)
        await said_after(wire, mark, lambda t: t == "I'm here. What would you like to go over?", 10)
        await asyncio.sleep(0.5)
        assert not [t for _w, t in says(wire)[mark:] if any(h in t for h in HOME_LINES)], says(wire)[mark:]
    finally:
        await session.close()
