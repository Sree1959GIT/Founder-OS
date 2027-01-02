"""B1 of Context & deliberation (docs/design/CONTEXT_DELIBERATION.md parts 1, 2 and 8 a-d). Fake providers only.

Part 1: the situation record (saved to data/<ws>/situation.json, one log line per change; the screen's seats are its
seats). Part 2: one turn step for every owner turn, rules first with no model, the record picking the next speaker.
Part 8: (a) "Thank you" ends a one-to-one; (b) the seats of a one-to-one after a closed meeting; (c) "add X" from the
boardroom outside a meeting; (d) a new seat and its announcement arrive together.

Every rule and item is tested through the voice path (the fake recogniser hears the words: `VoiceSession._utterance`)
and the typed path (`ConversationManager.turn`). Each test fails on main at fc2ed4b (no record, no turn step) and
passes now.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from app.conversation.manager import Asked
from app.voice import boardroom
from app.voice.cast import HOST
from tests.test_fix_round11 import at_the_table, hands_served, settled, spoken
from tests.test_m7g2b import finance as finance_fixture
from tests.test_meeting_golden import golden, says
from tests.test_voice_round2 import wait_for

finance = finance_fixture
PATHS = ["voice", "typed"]
DA = "devils_advocate"


# --- helpers --------------------------------------------------------------------------------------------------------
def situations(wire: Any, start: int = 0) -> list[dict[str, Any]]:
    """The record as each turn left it: the voice's `situation` messages and the outcomes' own brief."""
    out: list[dict[str, Any]] = []
    for m in wire.messages[start:]:
        if not isinstance(m, dict):
            continue
        if m.get("type") == "situation" and isinstance(m.get("situation"), dict):
            out.append(m["situation"])
    return out


async def owner(path: str, session: Any, wire: Any, manager: Any, text: str) -> dict[str, Any]:
    """The owner's turn by voice or typed; the record's brief once the turn is taken."""
    if path == "voice":
        mark = len(wire.messages)
        await spoken(session, text)
        await wait_for(lambda: bool(situations(wire, mark)), 30)
        await settled(wire, session)
        return situations(wire, mark)[0]
    outcome = await manager.turn(session.session_id, text)
    assert outcome.situation is not None, "the turn step wrote no record"
    return outcome.situation


async def home(finance: Any) -> tuple[Any, Any, Any]:
    session, wire, manager, _voices = golden(finance)
    await session.start()
    await asyncio.sleep(0.05)
    return session, wire, manager


# --- part 1: the record ---------------------------------------------------------------------------------------------
def test_situation_record_is_saved_with_one_log_line_per_change(tmp_path: Path) -> None:
    from app.conversation.situation import Situation, SituationLog  # (imported here: the test runs on main too)

    log = SituationLog(tmp_path)
    sit = Situation(session_id="ses_1")
    log.write(sit, "start")
    sit.place, sit.seats, sit.floor = "one_to_one", [DA], DA
    log.write(sit, "owner:talk_to")
    log.write(sit, "owner:held")  # nothing changed: no line
    saved = json.loads((tmp_path / "situation.json").read_text(encoding="utf-8"))
    assert saved["ses_1"]["seats"] == [DA] and saved["ses_1"]["floor"] == DA
    lines = (tmp_path / "situation.log").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2, lines
    assert "[owner:talk_to]" in lines[1] and 'floor="devils_advocate"' in lines[1] and "seats=" in lines[1]


def test_situation_keeps_the_last_20_lines() -> None:
    from app.conversation.situation import Situation

    sit = Situation(session_id="s")
    for i in range(30):
        sit.say(HOST, f"line {i}")
    assert len(sit.lines) == 20 and sit.lines[0].text == "line 10"


def test_the_open_question_lives_in_the_record(finance: Any) -> None:
    session, _wire, manager, _voices = golden(finance)
    state = manager.session(session.session_id)
    state.asked = Asked(kind="offer", ref="financial_analyst", text="What is our runway?")
    assert state.situation.waiting is state.asked and state.situation.waiting.yes_does().startswith("hands")


@pytest.mark.parametrize("path", PATHS)
async def test_an_open_offer_lapses_after_one_turn(finance: Any, path: str) -> None:
    session, wire, manager = await home(finance)
    try:
        state = manager.session(session.session_id)
        state.asked = Asked(kind="open", text="Which city?")
        await owner(path, session, wire, manager, "What's the situation in Dubai?")
        assert state.asked is None or state.asked.kind != "open"
        assert state.situation.waiting is state.asked
    finally:
        await session.close()


@pytest.mark.parametrize("path", PATHS)
async def test_the_record_is_written_to_the_workspace(finance: Any, path: str, tmp_path: Path) -> None:
    session, wire, manager = await home(finance)
    manager.turn_step.log.directory = tmp_path
    try:
        await owner(path, session, wire, manager, "I want to speak to Devil's Advocate.")
        saved = json.loads((tmp_path / "situation.json").read_text(encoding="utf-8"))[session.session_id]
        assert saved["floor"] == DA and saved["seats"] == [DA] and saved["place"] == "one_to_one"
        assert "talk_to" in (tmp_path / "situation.log").read_text(encoding="utf-8")
    finally:
        await session.close()


# --- part 2: each rule, with no model --------------------------------------------------------------------------------
def test_thanks_end_phrases() -> None:
    from app.conversation.turn_step import thanks_end

    for said in ("Thank you.", "Thanks, that's all.", "Okay, thank you Devil's Advocate.", "That's all for now.",
                 "Thank you so much.", "Great, thanks."):  # fmt: skip
        assert thanks_end(said), said
    for said in ("Thank you, close the meeting.", "Thanks, and what about rents?", "That's it for now. We can close."):
        assert not thanks_end(said), said


async def _in_one_to_one(finance: Any, path: str) -> tuple[Any, Any, Any]:
    session, wire, manager, _voices = await at_the_table(finance)
    await owner(path, session, wire, manager, "I want to speak to Devil's Advocate.")
    floor = manager.session(session.session_id).floor
    assert floor.talking_to == DA
    # B4-fix6 D2: with a hand up, "Continue." gives that hand the floor: here the hands have been served first
    if path == "voice":  # (typed straight to the manager, the voice has no turn and serves nothing)
        await hands_served(session)
    return session, wire, manager


RULE_CASES = [
    # (rule, setup, the owner's words)
    ("close", "meeting", "Close the meeting."),
    ("thanks", "one_to_one", "Thank you."),
    ("talk_to", "meeting", "I want to speak to the Financial Analyst."),
    ("add", "meeting", "Can I get the Prioritiser for this meeting?"),
    ("held", "one_to_one", "What worries you most?"),
    ("continue", "one_to_one", "Continue."),
    ("next_steps", "meeting", "Let's look at the next steps."),
    ("local", "meeting", "Switch to the local model."),
    ("repeat", "one_to_one", "Repeat what you said."),
    ("stop", "meeting", "Stop the team."),
]


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize(("rule", "setup", "said"), RULE_CASES, ids=[c[0] for c in RULE_CASES])
async def test_each_rule_takes_its_turn_with_no_model(
    finance: Any, path: str, rule: str, setup: str, said: str
) -> None:
    if setup == "one_to_one":
        session, wire, manager = await _in_one_to_one(finance, path)
    else:
        session, wire, manager, _voices = await at_the_table(finance)
    try:
        if rule == "repeat":
            await owner(path, session, wire, manager, "What worries you most?")
            await wait_for(lambda: any(w == DA for w, _ in says(wire)), 30)
            await settled(wire, session)
        brief = await owner(path, session, wire, manager, said)
        assert brief["rule"] == rule, brief
        assert brief["advisor_calls"] == 0, brief  # rules first, with no model
    finally:
        await session.close()


@pytest.mark.parametrize("path", PATHS)
async def test_yes_to_her_open_offer_is_a_rule(finance: Any, path: str) -> None:
    session, wire, manager = await home(finance)
    try:
        state = manager.session(session.session_id)
        state.asked = Asked(kind="offer", ref="financial_analyst", text="What is our runway?")
        brief = await owner(path, session, wire, manager, "Yes.")
        assert brief["rule"] == "answer" and brief["advisor_calls"] == 0, brief
        assert state.floor.talking_to == "financial_analyst"
    finally:
        await session.close()


@pytest.mark.parametrize("path", PATHS)
async def test_a_turn_no_rule_takes_makes_at_most_one_advisor_call(finance: Any, path: str) -> None:
    session, wire, manager = await home(finance)
    try:
        brief = await owner(path, session, wire, manager, "What's the situation in Dubai?")
        assert brief["rule"] == "" and brief["advisor_calls"] <= 1, brief
    finally:
        await session.close()


@pytest.mark.parametrize("path", PATHS)
async def test_the_record_picks_the_speaker_in_a_one_to_one(finance: Any, path: str) -> None:
    """Part 2.3: a one-to-one keeps its agent (the record's floor) until a rule moves it."""
    session, wire, manager = await _in_one_to_one(finance, path)
    try:
        brief = await owner(path, session, wire, manager, "What would make this fail?")
        assert brief["rule"] == "held" and brief["floor"] == DA, brief
    finally:
        await session.close()


# --- part 8 a: "Thank you" ends a one-to-one -----------------------------------------------------------------------
@pytest.mark.parametrize("path", PATHS)
async def test_a_thank_you_ends_a_one_to_one_from_home(finance: Any, path: str) -> None:
    """Founder decision 3: "Thank you" / "that's all" ends a one-to-one and hands the floor back to the Advisor. On
    main the voice dropped a short "Thank you." as Whisper's stock phrase, and typed it stayed with the agent."""
    session, wire, manager = await home(finance)
    try:
        sid = session.session_id
        await owner(path, session, wire, manager, "I want to speak to Devil's Advocate.")
        assert manager.session(sid).floor.talking_to == DA
        mark = len(says(wire))
        brief = await owner(path, session, wire, manager, "Thank you.")
        assert brief["floor"] == HOST and brief["rule"] == "thanks", brief
        assert manager.session(sid).floor.talking_to is None
        if path == "voice":
            assert not any(w == DA for w, _ in says(wire)[mark:]), says(wire)[mark:]
        follow = await owner(path, session, wire, manager, "What should we look at next?")
        assert follow["floor"] == HOST and follow["rule"] != "held", follow
    finally:
        await session.close()


@pytest.mark.parametrize("path", PATHS)
async def test_thanks_thats_all_ends_a_one_to_one_in_a_meeting(finance: Any, path: str) -> None:
    session, wire, manager = await _in_one_to_one(finance, path)
    try:
        brief = await owner(path, session, wire, manager, "Thanks, that's all.")
        floor = manager.session(session.session_id).floor
        assert brief["floor"] == HOST and floor.talking_to is None and floor.in_meeting, brief
    finally:
        await session.close()


# --- part 8 b: seats of a one-to-one after a closed meeting ---------------------------------------------------------
@pytest.mark.parametrize("path", PATHS)
async def test_a_one_to_one_after_a_close_seats_only_its_agent(finance: Any, path: str) -> None:
    """10 Dec: data-seats="11" in a one-to-one after the meeting closed: the closed floor sent no seats, so the
    screen drew every agent. Now the record seats exactly the agent."""
    session, wire, manager, _voices = await at_the_table(finance)
    try:
        manager.session(session.session_id).floor.closed()
        start = len(wire.messages)
        brief = await owner(path, session, wire, manager, "I want to speak to Devil's Advocate.")
        assert brief["seats"] == [DA] and brief["place"] == "one_to_one", brief
        if path == "voice":
            for m in wire.messages[start:]:
                if isinstance(m, dict) and m.get("type") == "turn":
                    assert m["outcome"]["seats"] == [DA], m["outcome"]["seats"]
        else:
            outcome = await manager.turn(session.session_id, "What worries you most?")
            assert outcome.seats == [DA], outcome.seats
    finally:
        await session.close()


# --- part 8 c: "add X" from the boardroom --------------------------------------------------------------------------
ADD = "Can I get People & Ops in the boardroom?"


@pytest.mark.parametrize("path", PATHS)
async def test_add_x_works_outside_a_meeting(finance: Any, path: str) -> None:
    """10 Dec: "Can I get People & Ops in the boardroom?" outside a meeting was not an add (only an open meeting
    took one). Now People & Ops joins the table, says its one line and has the floor."""
    session, wire, manager = await home(finance)
    try:
        sid = session.session_id
        mark = len(says(wire))
        brief = await owner(path, session, wire, manager, ADD)
        assert brief["rule"] == "add" and brief["floor"] == "people_ops", brief
        assert "people_ops" in brief["seats"] and manager.session(sid).floor.talking_to == "people_ops"
        if path == "voice":
            await wait_for(lambda: any(w == "people_ops" for w, _ in says(wire)[mark:]), 20)
            assert any(t == "People & Ops here." for _, t in says(wire)[mark:]), says(wire)[mark:]
    finally:
        await session.close()


@pytest.mark.parametrize("path", PATHS)
async def test_add_x_in_a_one_to_one_keeps_the_agent_seated(finance: Any, path: str) -> None:
    session, wire, manager = await home(finance)
    try:
        await owner(path, session, wire, manager, "I want to speak to Devil's Advocate.")
        brief = await owner(path, session, wire, manager, ADD)
        assert brief["seats"] == [DA, "people_ops"] and brief["floor"] == "people_ops", brief
    finally:
        await session.close()


# --- part 8 d: the seat and its announcement arrive together --------------------------------------------------------
def _seats_shown(wire: Any, start: int) -> list[tuple[int, list[str], str]]:
    """(index, seats shown, the line said with them, if any) for every message that sets the screen's seats."""
    out = []
    for i, m in enumerate(wire.messages[start:], start):
        if not isinstance(m, dict):
            continue
        if m.get("type") == "turn" and isinstance((m.get("outcome") or {}).get("seats"), list):
            out.append((i, m["outcome"]["seats"], ""))
        elif m.get("type") == "say" and isinstance(m.get("seats"), list):
            out.append((i, m["seats"], m["text"]))
    return out


JOINED = "Sarah, the Prioritiser, has joined."  # B2 A1


@pytest.mark.parametrize("path", PATHS)
async def test_a_new_seat_shows_with_its_announcement(finance: Any, path: str) -> None:
    """10 Dec: "The Prioritiser isn't at the table yet. I'll bring them in." was said after the seat had shown. Now
    the seat shows as the line announcing it is heard (voice), or in the same outcome as the line (typed). B2 A1: the
    line is "The Prioritiser is joining us."; the seat lights with "Sarah, the Prioritiser, has joined."."""
    session, wire, manager, _voices = await at_the_table(finance)
    try:
        start = len(wire.messages)
        if path == "typed":
            outcome = await manager.turn(session.session_id, "I want to speak to the Prioritiser.")
            assert "prioritiser" in outcome.seats and outcome.reply == "The Prioritiser is joining us.", outcome
            assert outcome.situation is not None and outcome.situation["seats"] == outcome.seats
            return
        await spoken(session, "I want to speak to the Prioritiser.")
        await wait_for(lambda: any(t == JOINED for _w, t in says(wire)), 30)
        await settled(wire, session)
        shown = _seats_shown(wire, start)
        first = next((s for s in shown if "prioritiser" in s[1]), None)
        assert first is not None, shown
        assert first[2] == JOINED, f"the seat showed before its line: {first}"
        line_at = next(i for i, m in enumerate(wire.messages) if isinstance(m, dict) and m.get("type") == "say"
                       and str(m.get("text", "")) == JOINED)  # fmt: skip
        assert first[0] == line_at
    finally:
        await session.close()


@pytest.mark.parametrize("path", PATHS)
async def test_an_added_member_seat_comes_with_bring_in(finance: Any, path: str) -> None:
    session, wire, manager, _voices = await at_the_table(finance)
    try:
        start = len(wire.messages)
        said = "Can I get the Prioritiser for this meeting?"
        if path == "typed":
            outcome = await manager.turn(session.session_id, said)
            assert outcome.situation is not None and "prioritiser" in outcome.situation["seats"]
            assert outcome.reply == "The Prioritiser is joining us."  # B2 A1: one hand-in, from the roster
            return
        await spoken(session, said)
        await wait_for(lambda: any(t == JOINED for _w, t in says(wire)), 30)
        await settled(wire, session)
        first = next((s for s in _seats_shown(wire, start) if "prioritiser" in s[1]), None)
        assert first is not None and first[2] == JOINED, first
    finally:
        await session.close()


def test_lane_events_carry_the_seats_the_voice_has_shown(finance: Any) -> None:
    """With the voice on, the lane's own events (the arrival line as narration) carry the seats on screen, so no event
    seats a member before its announcement."""
    session, _wire, manager, _voices = golden(finance)
    state = manager.session(session.session_id)
    state.voiced, state.shown_seats = True, ["financial_analyst"]
    manager._emit(state, "narration", text="Prioritiser here.")
    event = manager.bus.history(state.id)[-1]
    assert event.data["seats"] == ["financial_analyst"]
    assert boardroom.hand_over_to("prioritiser")  # (the hand-over line itself is unchanged)
    np.zeros(1)
