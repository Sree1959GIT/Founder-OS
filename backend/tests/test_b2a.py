"""B2a: agent first names (design part 6, founder decision 10 Dec). George (Financial Analyst), Leo (Market Scout), Emma
(Librarian), Priya (People & Ops), Ravi (Revenue & Customer), Arjun (Regulatory & Tax), Sarah (Prioritiser), Isabel
(Perspective Lens), Victor (Devil's Advocate), Alice (Memo Writer); the Advisor is Meera, her seat still "Advisor".
The hand-over names the agent and its role the first time ("Sure, I'll bring in George, our Financial Analyst."),
then the first name only ("Sure, I'll hand over to George.")."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from app.conversation import manager as manager_mod
from app.conversation import turn_step
from app.voice import boardroom, cast, domain
from tests.test_b1_turn_step import PATHS
from tests.test_b1d import turn
from tests.test_fix_round11 import at_the_table
from tests.test_m7g2b import finance as finance_fixture

finance = finance_fixture

NAMES = {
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


def test_the_agreed_names_are_in_voices_json() -> None:
    entries = json.loads(cast.FILE.read_text(encoding="utf-8"))
    assert {a: entries[a]["first_name"] for a in NAMES} == NAMES
    assert entries["advisor"]["first_name"] == "Meera"
    assert cast.first_names() == {**NAMES, "advisor": "Meera"}
    assert turn_step.FIRST_NAMES == NAMES  # talk-to by first name (the B1 hook), never the Advisor's


def test_seats_and_cards_read_first_name_and_role() -> None:
    assert cast.named_as("financial_analyst") == "George · Financial Analyst"
    assert cast.named_as("devils_advocate") == "Victor · Devil's Advocate"
    assert cast.named_as("advisor") == "Advisor"  # founder decision 2: her seat still reads "Advisor"
    assert cast.named_as("planner") == "Planner"  # no first name: its title


def test_the_recogniser_hears_the_first_names() -> None:
    for name in [*NAMES.values(), "Meera"]:
        assert name in domain.HOTWORDS


def test_hand_over_line_first_time_and_after() -> None:
    assert boardroom.hand_over_to("financial_analyst") == "Sure, I'll bring in George, our Financial Analyst."
    assert boardroom.hand_over_to("financial_analyst", met=True) == "Sure, I'll hand over to George."
    assert boardroom.hand_over_to("planner") == "Sure, I'll hand over to the Planner."  # no first name: as before
    assert boardroom.is_hand_over("Sure, I'll hand over to George.", "financial_analyst")
    assert boardroom.is_hand_over("Sure, I'll bring in George, our Financial Analyst.", "financial_analyst")
    assert not boardroom.is_hand_over("Sure, I'll hand over to Victor.", "financial_analyst")


@pytest.mark.parametrize(
    ("said", "agent"),
    [
        ("George, what do you think?", "financial_analyst"),
        ("I want to speak to Victor", "devils_advocate"),
        ("Can I talk to Sarah?", "prioritiser"),
        ("What does Leo think?", "market_scout"),
    ],
)
def test_an_agent_is_called_by_its_first_name(said: str, agent: str) -> None:
    named = manager_mod.named_agents(said)
    assert agent in named, named
    if not said.startswith(("I want", "Can I")):  # a talk-to request is the talk-to rule's (tested below)
        assert manager_mod.addressed_to(said, agent)


@pytest.mark.parametrize("path", PATHS)
async def test_hand_over_names_and_role_the_first_time_then_the_first_name(finance: Any, path: str) -> None:
    session, wire, manager, _voices = await at_the_table(finance)
    try:
        lines, _ = await turn(path, session, wire, manager, "I want to speak to the Financial Analyst")
        said = [t for _w, t in lines]
        assert "Sure, I'll bring in George, our Financial Analyst." in said, said
        await turn(path, session, wire, manager, "I want to speak to Devil's Advocate")
        lines, _ = await turn(path, session, wire, manager, "I want to speak to George")
        said = [t for _w, t in lines]
        assert "Sure, I'll hand over to George." in said, said  # second time: the first name only
        assert not any("our Financial Analyst" in t for t in said)
        assert manager.session(session.session_id).floor.talking_to == "financial_analyst"
        assert manager.session(session.session_id).named[:2] == ["financial_analyst", "devils_advocate"]
    finally:
        await session.close()


def test_the_simulator_reads_both_hand_over_forms() -> None:
    root = Path(__file__).resolve().parents[2]
    spec = importlib.util.spec_from_file_location("meeting_sim", root / "scripts" / "meeting_sim.py")
    assert spec is not None and spec.loader is not None
    sim = importlib.util.module_from_spec(spec)
    sys.modules["meeting_sim"] = sim
    spec.loader.exec_module(sim)
    first = sim.HAND_OVER.match("Sure, I'll bring in George, our Financial Analyst.")
    later = sim.HAND_OVER.match("Sure, I'll hand over to Victor.")
    assert first is not None and sim._agent_of(first["who"]) == "financial_analyst"
    assert later is not None and sim._agent_of(later["who"]) == "devils_advocate"
    old = sim.HAND_OVER.match("Sure, I'll hand over to the Financial Analyst.")
    assert old is not None and sim._agent_of(old["who"]) == "financial_analyst"


def test_the_floor_given_to_the_agent_just_added_is_hers() -> None:
    """CI's fake run on B2a: "Sure, I'll bring in the Prioritiser." (the add) now reads as a hand-over in the
    simulator, so "Go ahead, Prioritiser's listening." after "I want to speak to Prioritiser." is her floor line, never
    an answer in the agent's place."""
    root = Path(__file__).resolve().parents[2]
    spec = importlib.util.spec_from_file_location("meeting_sim", root / "scripts" / "meeting_sim.py")
    assert spec is not None and spec.loader is not None
    sim = importlib.util.module_from_spec(spec)
    sys.modules["meeting_sim"] = sim
    spec.loader.exec_module(sim)
    meeting = sim.Meeting("b1_seated_agent", 1)
    meeting.turns = [(1.0, "Can I get Prioritiser?"), (5.0, "I want to speak to Prioritiser.")]
    for got, who, text in [
        (1.2, "advisor", "Sure, I'll bring in the Prioritiser."),
        (1.5, "prioritiser", "Prioritiser here."),
        (5.2, "advisor", "Go ahead, Prioritiser's listening."),
    ]:
        meeting.heard.append(sim.Heard(got, who, text, got + 1.0, got))
    assert meeting.advisor_answered() == []
