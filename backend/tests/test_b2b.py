"""B2b: the founder's B2 test of 14 Dec (cloud Groq). Fake providers only, never a real key. Each test fails on main
de62cdd unless it is marked as a guard. The browser checks are in `frontend/e2e/b2b.spec.ts`.
"""

from __future__ import annotations

from typing import Any

import pytest

from app.voice.cast import HOST
from tests.test_b1e import say
from tests.test_fix_round11 import at_the_table
from tests.test_m7g2b import finance as finance_fixture

finance = finance_fixture
PO = "people_ops"


# --- item 4: bringing an agent in, more phrasings and names as heard ------------------------------------------------
@pytest.mark.parametrize(
    "words",
    [
        "Can we get People & Ops in the meeting, Neera?",
        "I want to get People & Ops into the boardroom.",
        "Get People & Ops into the room.",
        "Bring People & Ops into the meeting.",
        "Call People & Ops into the boardroom.",
        "Mira, can we bring People & Ops in?",
        "Meera, can I get Priya in the room?",
    ],
)
def test_item4_get_bring_call_into_the_meeting_names_the_member(words: str) -> None:
    from app.conversation.manager import add_words

    who = add_words(words)
    assert who in ("People & Ops", "Priya"), (words, who)


@pytest.mark.parametrize(
    ("word", "agent"),
    [("Mira", "advisor"), ("Neera", "advisor"), ("Meara", "advisor"), ("Mera", "advisor"), ("Meera", "advisor"),
     ("Josh", "financial_analyst"), ("Georg", "financial_analyst"), ("Jorge", "financial_analyst"),
     ("George", "financial_analyst")],
)  # fmt: skip
def test_item4_names_as_the_recogniser_hears_them(word: str, agent: str) -> None:
    from app.conversation.manager import ConversationManager, first_named

    assert first_named(word) == agent
    assert ConversationManager.agent_named(word) == agent


def test_item4_guard_never_a_fuzzy_name() -> None:
    """Guard: exact words only, as for the names themselves ("Mirage", "Joshua's plan" name nobody)."""
    from app.conversation.manager import first_named

    assert first_named("Mirage") is None and first_named("Joshua") is None


def test_item4_no_acknowledgement_in_front_of_an_apology() -> None:
    """14 Dec: "Fair enough. Sorry, I'm not quite with you." A line said recently gets a ready alternative or is said
    as it is; an apology never gets "Fair enough." in front."""
    from app.conversation.speech import ACKS, Speech

    speech = Speech(None)  # type: ignore[arg-type]
    line = "Sorry, I'm not quite with you. Could you put that another way?"
    heard = []
    for _ in range(6):
        said = speech.vary(line)
        speech.note(said)
        heard.append(said)
    assert not [h for h in heard if h.startswith(tuple(a.rstrip(".") for a in ACKS))], heard


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "words", ["Can we get People & Ops in the meeting, Neera?", "I want to get People & Ops into the boardroom."]
)
async def test_item4_the_founders_lines_bring_people_and_ops_in(finance: Any, words: str) -> None:
    """14 Dec: both lines got "Sorry, I'm not quite with you" (once with "Fair enough." in front). Now People & Ops
    joins the table: "People & Ops is joining us." then "Priya, People & Ops, has joined."."""
    session, wire, manager, _ = await at_the_table(finance)
    try:
        state = manager.session(session.session_id)
        assert PO not in (state.floor.seats() or [])
        lines = await say(session, wire, words)
        hers = [t for s, t in lines if s == HOST]
        assert not [t for t in hers if "not quite with you" in t or t.startswith("Fair enough")], lines
        assert PO in (state.floor.seats() or []), lines
        assert any("has joined" in t or "joining" in t or "People & Ops" in t for t in hers), lines
    finally:
        await session.close()
