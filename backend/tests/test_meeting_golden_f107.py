"""Golden conversations for MEETING_SPEC §11.32, §11.36 and §11.40 (founder test 6 Dec on 0a37aea), team approval ON.

The founder's findings: "Can I get response from Financial Analyst?" became "That's a new question…"; "Can I have
Devil's Advocate comment on that?" let the Financial Analyst carry on; "I want Financial Analyst to answer my question"
brought him in but he did not answer the hiring question; asking for the Prioritiser (not on the team) never seated her
and the Advisor's face and voice spoke as "Prioritiser"; the team kept talking over "Can I get the Prioritiser for this
meeting?".
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app.conversation.manager import (
    add_words,
    arrival,
    bring_in,
    joined_line,
    new_question,
    not_at_table,
    respond_words,
)
from app.voice import boardroom
from app.voice.cast import HOST
from tests.test_m7g2b import finance as finance_fixture
from tests.test_meeting_golden import golden, meeting, no_loops, said_after, say, says, texts
from tests.test_meeting_golden_f98 import no_legacy
from tests.test_voice_round2 import wait_for

finance = finance_fixture
POLICIES = ["always", "cloud_only"]
HIRING = "I'm thinking of hiring three people for my support team in Dubai"


def asked_of(manager: Any, agent: str) -> list[str]:
    """The questions one agent's one-to-one runs were started with, oldest first."""
    return [r.message for r in manager.orchestrator.runs.values() if getattr(r, "solo", None) == agent]


def lines_of(wire: Any, speaker: str, start: int = 0) -> list[str]:
    return [t for who, t in says(wire)[start:] if who == speaker]


# --- parsing: the founder's exact phrases ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("words", "who"),
    [
        ("Can I get response from Financial Analyst?", "Financial Analyst"),
        ("Can I have Devil's Advocate comment on that?", "Devil's Advocate"),
        ("I want Financial Analyst to answer my question", "Financial Analyst"),
        ("Can I have the Market Scout respond to this", "the Market Scout"),
        ("Devil's Advocate, respond to that", "Devil's Advocate"),
        ("Let the Financial Analyst answer", "the Financial Analyst"),
        ("I want the Librarian to respond to my previous question", "the Librarian"),
    ],
)
def test_respond_requests_are_recognised(words: str, who: str) -> None:
    found = respond_words(words)
    assert found is not None and found[0] == who


@pytest.mark.parametrize(
    "words", ["Let me ask Market Scout about rents", "I want to hire three people", "Can I get a coffee?", HIRING]
)
def test_other_turns_are_not_respond_requests(words: str) -> None:
    assert respond_words(words) is None


@pytest.mark.parametrize(
    "words",
    [
        "Can I get the Prioritiser for this meeting?",
        "Add the Prioritiser",
        "Bring in the Prioritiser",
        "Bring the Prioritiser in",
        "I want the Prioritiser in this meeting",
    ],
)
def test_add_requests_name_the_member(words: str) -> None:
    assert add_words(words) == "Prioritiser"


# --- §11.32 hand-over to answer an earlier question ------------------------------------------------------------------
@pytest.mark.parametrize("policy", POLICIES)
@pytest.mark.parametrize(
    "words",
    [
        "Can I get response from Financial Analyst?",
        "I want Financial Analyst to answer my question",
        "Can I have the Financial Analyst respond to my previous question",
        "Let the Financial Analyst answer",
    ],
)
async def test_g38_the_named_agent_answers_the_earlier_question(finance: Any, policy: str, words: str) -> None:
    session, wire, manager, voices = golden(finance, policy)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await meeting(session, wire)
        await say(session, "I want to speak to the Market Scout")
        await said_after(wire, 0, lambda t: t == boardroom.hand_over_to("market_scout"), 15)
        mark = len(texts(wire))
        await say(session, "What would three support hires cost us?")
        await wait_for(lambda: lines_of(wire, "market_scout", mark), 20)
        mark = len(texts(wire))
        await say(session, words)
        # B1e item 1: a seated agent named with a question answers it AT THE TABLE: no hand-over line
        await wait_for(lambda: lines_of(wire, "financial_analyst", mark), 20)
        assert boardroom.hand_over_to("financial_analyst") not in texts(wire)[mark:]
        # The Financial Analyst answers the question referred to, from the meeting record; never a new decision.
        assert asked_of(manager, "financial_analyst")[-1] == "What would three support hires cost us?"
        said = texts(wire)[mark:]
        assert not any(new_question("Dubai") in t or "That's a new question" in t for t in said)
        first = next(i for i, (who, _) in enumerate(says(wire)) if i >= mark and who == "financial_analyst")
        assert all(who != "market_scout" for who, _ in says(wire)[first:])  # never the previous agent continuing
        assert manager.session(session.session_id).floor.talking_to == "financial_analyst"
        no_legacy(wire)
        no_loops(wire, voices)
    finally:
        await session.close()


@pytest.mark.parametrize("policy", POLICIES)
async def test_g38_comment_on_that_goes_to_the_devils_advocate_mid_answer(finance: Any, policy: str) -> None:
    session, wire, manager, voices = golden(finance, policy)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await meeting(session, wire)
        await say(session, "I want to speak to the Financial Analyst")
        await said_after(wire, 0, lambda t: t == boardroom.hand_over_to("financial_analyst"), 15)
        mark = len(texts(wire))
        await say(session, "Can we afford it?")
        turn = len(texts(wire))
        await say(session, "Can I have Devil's Advocate comment on that?")  # while his answer is still coming
        await wait_for(lambda: lines_of(wire, "devils_advocate", mark), 20)
        assert boardroom.hand_over_to("devils_advocate") not in texts(wire)[mark:]  # B1e item 1: at the table
        first = next(i for i, (who, _) in enumerate(says(wire)) if i >= turn and who == "devils_advocate")
        assert all(who != "financial_analyst" for who, _ in says(wire)[first:])
        assert "Can we afford it?" in asked_of(manager, "devils_advocate")[-1]
        no_loops(wire, voices)
    finally:
        await session.close()


@pytest.mark.parametrize("policy", POLICIES)
async def test_g38_respond_to_a_named_question(finance: Any, policy: str) -> None:
    session, wire, manager, _voices = golden(finance, policy)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await meeting(session, wire)
        mark = len(texts(wire))
        await say(session, "Can I have the Market Scout respond to hiring 3 people")
        await wait_for(lambda: asked_of(manager, "market_scout"), 15)
        assert boardroom.hand_over_to("market_scout") not in texts(wire)[mark:]  # B1e item 1: at the table
        assert asked_of(manager, "market_scout")[-1] == "Hiring 3 people?"
    finally:
        await session.close()


# --- §11.36 an agent who is not at the table -----------------------------------------------------------------------
@pytest.mark.parametrize("policy", POLICIES)
@pytest.mark.parametrize("words", ["I want to speak to the Prioritiser", "Can I get response from the Prioritiser?"])
async def test_g39_an_absent_agent_is_seated_and_speaks_in_her_own_voice(finance: Any, policy: str, words: str) -> None:
    session, wire, manager, voices = golden(finance, policy)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await meeting(session, wire)
        floor = manager.session(session.session_id).floor
        assert "prioritiser" not in (floor.seats() or [])
        mark = len(texts(wire))
        await say(session, words)
        # B2 A1 (founder, 13 Dec): one hand-in: "The Prioritiser is joining us.", then "Sarah, the Prioritiser, has
        # joined." when she is ready (her seat lights with it); her own "Prioritiser here." is gone
        await said_after(wire, mark, lambda t: t == not_at_table("prioritiser"), 15)
        await said_after(wire, mark, lambda t: t == joined_line("prioritiser"), 15)
        assert "prioritiser" in (floor.seats() or [])  # the seat appears at the table
        assert floor.talking_to == "prioritiser"
        turn = [m for m in wire.of("turn") if (m.get("outcome") or {}).get("talking_to") == "prioritiser"][-1]
        # B1 (design part 8 d): the seat shows with the line announcing it, not with the turn's outcome before it is
        # heard: the outcome keeps the seats on screen, the "has joined" line carries the new seats (B2 A1)
        assert "prioritiser" not in (turn["outcome"].get("seats") or [])
        announced = [m for m in wire.of("say") if m.get("text") == joined_line("prioritiser")][-1]
        assert "prioritiser" in (announced.get("seats") or [])
        # Her lines are hers: never the Advisor saying "Prioritiser here." or answering as her.
        assert not [t for who, t in says(wire)[mark:] if who == HOST and t.startswith("Prioritiser")]
        if "response" in words:
            await wait_for(lambda: len(lines_of(wire, "prioritiser", mark)) >= 1, 20)  # her answer
        no_loops(wire, voices)  # every line in its speaker's voice
    finally:
        await session.close()


def test_not_at_table_and_arrival_lines() -> None:
    # B2 A1 (founder, 13 Dec): never "isn't at the table"; the agent is joining, then has joined (by first name)
    assert not_at_table("prioritiser") == "The Prioritiser is joining us."
    assert joined_line("prioritiser") == "Sarah, the Prioritiser, has joined."
    assert arrival("prioritiser") == "Prioritiser here."  # (still the line of a member who joins with no question)
    assert not_at_table("devils_advocate").startswith("Devil's Advocate is joining")


# --- §11.40 add a member mid-discussion ----------------------------------------------------------------------------
@pytest.mark.parametrize("policy", POLICIES)
@pytest.mark.parametrize("words", ["Can I get the Prioritiser for this meeting?", "Bring in the Prioritiser"])
async def test_g40_add_a_member_stops_the_speaker_and_gives_her_the_floor(
    finance: Any, policy: str, words: str
) -> None:
    session, wire, manager, voices = golden(finance, policy)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await meeting(session, wire)
        await say(session, "I want to speak to the Financial Analyst")
        await said_after(wire, 0, lambda t: t == boardroom.hand_over_to("financial_analyst"), 15)
        mark = len(texts(wire))
        await say(session, "Can we afford it?")
        await say(session, words)  # during the Financial Analyst's answer
        # B2 A1: an added member joins by the same one hand-in as a talk request
        await said_after(wire, mark, lambda t: t == not_at_table("prioritiser"), 15)
        await said_after(wire, mark, lambda t: t == joined_line("prioritiser"), 15)
        floor = manager.session(session.session_id).floor
        assert "prioritiser" in (floor.seats() or []) and floor.talking_to == "prioritiser"
        after = says(wire)[mark:]
        added = next(i for i, (_, t) in enumerate(after) if t == not_at_table("prioritiser"))
        await asyncio.sleep(0.5)
        assert all(who in (HOST, "prioritiser") for who, _ in says(wire)[mark:][added:])  # nobody talks over it
        no_loops(wire, voices)
    finally:
        await session.close()


@pytest.mark.parametrize("policy", POLICIES)
async def test_g40_add_during_the_team_proposal_still_answers_anyone_else(finance: Any, policy: str) -> None:
    session, wire, manager, _voices = golden(finance, policy)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await say(session, "Should we open an office in Dubai?")
        await said_after(wire, 0, lambda t: t.endswith("Want a deeper look? I can have the team work on it."), 15)
        await say(session, "Yes")
        await said_after(wire, 0, lambda t: t.endswith("Anyone else, or fewer?"), 15)
        await say(session, "Add the Prioritiser")
        await wait_for(lambda: manager.session(session.session_id).floor.meeting is not None, 15)
        assert not any(t == bring_in("prioritiser") for t in texts(wire))
    finally:
        await session.close()


# --- §11.40 one press of stop silences that speaker ------------------------------------------------------------------
@pytest.mark.parametrize("policy", POLICIES)
async def test_g40_one_stop_press_silences_the_speaker_and_drops_its_queued_lines(finance: Any, policy: str) -> None:
    from app.voice.session import _Say

    session, wire, _manager, _voices = golden(finance, policy)  # not started: the queue is ours to inspect
    epoch = session.epoch
    current = _Say("answer", "We can afford a small office.", None, None, epoch, speaker="financial_analyst")
    rest = [
        _Say("answer", "Hiring locally is the biggest cost.", None, None, epoch, speaker="financial_analyst"),
        _Say("answer", "Rents keep rising.", None, None, epoch, speaker="financial_analyst"),
        _Say("conversation", "Market Scout?", None, None, epoch, speaker=HOST, script=True),
        _Say("answer", "Dubai has three rivals.", None, None, epoch, speaker="market_scout"),
    ]
    session._current = current
    for item in rest:
        session._says.put_nowait(item)
    await session.control({"type": "skip"})  # one press
    left = [(s.speaker, s.text) for s in list(session._says._queue)]  # type: ignore[attr-defined]
    assert left == [(HOST, "Market Scout?"), ("market_scout", "Dubai has three rivals.")]
    assert any(m.get("type") == "interrupt" for m in wire.messages)  # the client flushes what is playing at once
