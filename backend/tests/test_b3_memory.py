"""B3 Part B: each agent's memory across meetings, kept with the thread (never in a model). Fake providers only.

B1 the agent's prompt carries its own thread memory; B2 it survives a model switch and a server restart; B3 "What did
we decide last time…" and "George, what did you say … last time?" are answered from the thread, with the date.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from app.conversation import room
from app.conversation.threads import PROMPT_CHARS, ThreadStore, spoken_day, today
from tests.test_b3_threads import _kept_dubai, _restarted, _turn
from tests.test_m7g2b import finance as finance_fixture
from tests.test_meeting_golden import says

finance = finance_fixture
TODAY = spoken_day(today())
ENGINE = "$32,347.24 a month"  # the engine's figure for a full Dubai office, as the Financial Analyst found it


@pytest.mark.parametrize(
    ("words", "meant"),
    [
        ("What did we decide last time about Dubai?", ("decided", "", "Dubai")),
        ("What did we decide about the Dubai office last time?", ("decided", "", "the Dubai office")),
        ("George, what did you say about the money last time?", ("said", "George", "the money")),
        ("What did Leo find last time?", ("said", "Leo", "")),
        ("What did we decide?", None),  # guard: not about an earlier meeting
        ("What's our runway?", None),  # guard
    ],
)
def test_b3_last_time_questions_are_known(words: str, meant: tuple[str, str, str] | None) -> None:
    assert room.last_time(words) == meant


@pytest.mark.asyncio
async def test_b1_the_agents_prompt_carries_its_own_thread_memory(finance: Any, tmp_path: Path) -> None:
    await _kept_dubai(finance, tmp_path)
    session, wire, manager = await _restarted(finance, tmp_path)
    try:
        await _turn(session, wire, "Continue a discussion")
        state = manager.session(session.session_id)
        block = manager._record_block(state, "financial_analyst")
        assert 'Your memory of the thread "Dubai office"' in block
        assert ENGINE in block and f"({today()})" in block  # the engine's figure, with its date
        assert "use these figures exactly" in block
        memory = manager.thread_of(state).agent_block("financial_analyst")
        assert len(memory) <= PROMPT_CHARS  # compact: inside the record budget
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_b2_memory_survives_a_model_switch_and_a_second_restart(finance: Any, tmp_path: Path) -> None:
    await _kept_dubai(finance, tmp_path)
    session, wire, manager = await _restarted(finance, tmp_path)
    try:
        await _turn(session, wire, "Continue a discussion")
        state = manager.session(session.session_id)
        before = manager._memory_block(state, "financial_analyst")
        await _turn(session, wire, "Switch to the local model.")
        assert manager._memory_block(state, "financial_analyst") == before and ENGINE in before
    finally:
        await session.close()
    [thread] = ThreadStore(tmp_path).all()  # a second restart reads the same file
    assert ENGINE in thread.agent_block("financial_analyst")


@pytest.mark.asyncio
async def test_b3_what_did_we_decide_last_time_is_answered_from_the_thread(finance: Any, tmp_path: Path) -> None:
    await _kept_dubai(finance, tmp_path)
    session, wire, _manager = await _restarted(finance, tmp_path)
    try:
        said = await _turn(session, wire, "What did we decide last time about Dubai?")
        line = f"We haven't decided yet. On {TODAY} we kept Dubai office open. The team leaned towards Travel-led pilot"
        assert any(t.startswith(line) for t in said), said
        assert not any("Is that right?" in t or "Want a deeper look?" in t for t in said), said
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_b3_george_says_what_he_said_about_the_money_with_the_date(finance: Any, tmp_path: Path) -> None:
    await _kept_dubai(finance, tmp_path)
    session, wire, _manager = await _restarted(finance, tmp_path)
    try:
        mark = len(says(wire))
        await _turn(session, wire, "George, what did you say about the money last time?")
        lines = says(wire)[mark:]
        george = [t for who, t in lines if who == "financial_analyst"]
        assert george and george[0].startswith(f"On {TODAY} I said "), lines
        assert "thousand dollars" in george[0] and "$" not in george[0]  # B3-fix item 12: the figure said, rounded
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_b3_a_decided_thread_says_the_decision_with_its_date(finance: Any, tmp_path: Path) -> None:
    await _kept_dubai(finance, tmp_path)
    store = ThreadStore(tmp_path)
    [thread] = store.all()
    thread.status, thread.decision = "decided", "Go with Travel-led pilot."
    store.save(thread)
    session, wire, _manager = await _restarted(finance, tmp_path)
    try:
        said = await _turn(session, wire, "What did we decide last time about Dubai?")
        assert f"On {TODAY} we decided to go with Travel-led pilot." in said, said
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_b1_what_the_owner_asks_an_agent_is_remembered(finance: Any, tmp_path: Path) -> None:
    await _kept_dubai(finance, tmp_path)
    session, wire, _manager = await _restarted(finance, tmp_path)
    try:
        await _turn(session, wire, "Continue a discussion")
        await _turn(session, wire, "George, what would the remote rep cost us in a year?")
        await asyncio.sleep(0.5)
        [thread] = ThreadStore(tmp_path).all()
        asked = [e.text for e in thread.memory["financial_analyst"].asked]
        assert any("remote rep" in a for a in asked), asked
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_b2_asked_again_after_a_switch_the_same_figure_never_the_same_line(finance: Any, tmp_path: Path) -> None:
    """Simulator b3_next_day: George asked again after "Switch to the local model." gives the same figure and date
    (his memory survives the switch) in different words ("Still the same: …"), never the line said twice (a loop)."""
    await _kept_dubai(finance, tmp_path)
    session, wire, _manager = await _restarted(finance, tmp_path)
    try:
        mark = len(says(wire))
        await _turn(session, wire, "George, what did you say about the money last time?")
        await _turn(session, wire, "Switch to the local model.")
        await _turn(session, wire, "George, what did you say about the money last time?")
        george = [t for who, t in says(wire)[mark:] if who == "financial_analyst"]
        assert len(george) == 2 and george[1] == f"Still the same: o{george[0][1:]}", george
    finally:
        await session.close()
