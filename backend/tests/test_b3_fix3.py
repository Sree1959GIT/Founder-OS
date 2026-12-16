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
