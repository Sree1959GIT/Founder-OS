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


@pytest.mark.filterwarnings("ignore")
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
        # no lookup: the code's own line. Leo is selected, so he says it (B4-fix5 F44, founder answer 3)
        new = list(manager.orchestrator.runs.values())[runs:]
        assert all(r.context.by_code.startswith("So far we have") for r in new), new
        assert {w for w, t in said if t.startswith("So far we have")} == {"market_scout"}, said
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


# --- item 4: the local simulator's derailments (meeting_sim --local --strict b3fix2_tpm, 16 Dec) ----------------------
QWEN_CHAT = "So you want to talk about this. Can you tell me more about what you mean?"


async def test_item4abc_team_edit_progress_close_and_keep_open_on_a_qwen_style_model(finance: Any) -> None:
    """16 Dec, local: (a) "Add People & Ops and Regulatory & Tax." with the team proposed got "I'm not sure I follow"
    (the add rule handed a team edit to the model, which qwen3:8b answered with a chat line); (b) "Meera, how long will
    the team take?" got an invented "about two weeks"; (c) with no team started, "Close the meeting" / "Keep it open"
    got "There's no meeting open". With an understanding step that answers every line as qwen3:8b did, the edit is
    made by rule, her answer comes from the run's state, and the meeting closes and is kept open."""
    import asyncio
    import json

    from app.conversation.intent import IntentRouter
    from app.conversation.manager import DEEPER, named_in
    from app.llm.fake import FakeProvider
    from tests.test_meeting_golden import golden, said_after, say, texts

    session, wire, manager, _ = golden(finance)
    qwen = FakeProvider(intent_json=json.dumps({"action": "chat", "reply": QWEN_CHAT, "confidence": 0.9}))
    manager.router = IntentRouter(lambda: qwen, 4.0, find=named_in)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await say(session, "Should we open an office in Dubai?")
        await said_after(wire, 0, lambda t: t.endswith(DEEPER), 15)
        await say(session, "Yes")
        await said_after(wire, 0, lambda t: t.endswith("Anyone else, or fewer?"), 15)
        mark = len(texts(wire))
        await say(session, "Meera, how long will the team take?")
        await said_after(wire, mark, lambda t: t.startswith("The team hasn't started yet"), 10)  # (b)
        mark = len(texts(wire))
        await say(session, "Add People & Ops and Regulatory & Tax.")
        await said_after(wire, mark, lambda t: t.startswith("Our objective:"), 30)  # (a)
        joined = " ".join(texts(wire)[mark:])
        assert "People & Ops" in joined or "People and Ops" in joined, texts(wire)[mark:]
        assert not [t for t in texts(wire)[mark:] if QWEN_CHAT in t or "not sure I follow" in t]
        await said_after(
            wire, mark, lambda t: t == "Do you agree with the findings, or should we look into something?", 30
        )
        mark = len(texts(wire))
        await say(session, "Close the meeting")
        await said_after(wire, mark, lambda t: t.endswith("Shall I write the memo, or keep this open for later?"), 15)
        await say(session, "Keep it open")
        await said_after(wire, mark, lambda t: t.endswith("Thank you, everyone."), 15)  # (c)
        assert not [t for t in texts(wire)[mark:] if "no meeting open" in t.lower() or "no discussion open" in t]
    finally:
        await session.close()


@pytest.mark.filterwarnings("ignore")
def test_item4b_how_long_with_no_team_never_goes_to_a_model() -> None:
    """Guard of the rule's words: "Meera, how long will the team take?" is a question about the team's own work."""
    from app.conversation import room

    assert room.team_progress("Meera, how long will the team take?")


@pytest.mark.filterwarnings("ignore")
def test_item4d_the_close_summary_is_spoken_never_a_card_line(monkeypatch: pytest.MonkeyPatch) -> None:
    """16 Dec, local (b3_dubai_kept, b3_next_day): "card read out". When fewer than two options are costed the close
    summary took the team's own sentence as written (on qwen3:8b: several sentences, cents, asides in brackets), and
    a memory answer took George's words with a figure the spoken form did not cover. Said now: one sentence, figures
    rounded, no cents, no asides."""
    from types import SimpleNamespace

    from app.conversation.manager import _memory_words
    from app.voice import boardroom

    raw = (
        "A remote rep costs 11,923.62 a month (assumption, confirm) and moves runway from 11.23 to 10.44 months. "
        "Hiring takes 8 weeks. The low case is -0.41 months."
    )
    monkeypatch.setattr(boardroom, "summarise", lambda _r: SimpleNamespace(lead=[raw]))
    result = SimpleNamespace(decision_frame=None, verification=None, assumptions_to_confirm=1)
    lines = boardroom.closing_summary(result)
    found = next(line for line in lines if line.startswith("The team found that"))
    assert "11,923.62" not in found and "(assumption" not in found and "Hiring takes" not in found, found
    assert len([s for s in found.split(". ") if s]) == 1, found
    said = _memory_words(raw)
    assert "11,923.62" not in said and "(assumption" not in said, said
