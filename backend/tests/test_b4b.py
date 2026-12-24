"""B4b "Understanding and memory" (docs/design/B4_MEETING_ENGINE.md, sections 6, 7.6-7.8 and 9). Fake providers only,
never a real key. The B3 carry-overs A1-A10 were written first and run on the B4a code, where each failed (guards are
marked as such).
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from tests.test_m7g2b import finance as finance_fixture

finance = finance_fixture
ROOT = Path(__file__).resolve().parents[2]


# --- messy_6dec on Windows CI (main, 23 Dec): "Repeated question" ---------------------------------------------------
OPENING = (
    "Our objective: Should we open an office in Dubai before March? It's a one-way door, and we're done when we have "
    "the options with their cost and runway effect, and a recommendation. You have this question. Let's hear from "
    "each of you."
)


@pytest.mark.asyncio
@pytest.mark.parametrize("begun", [True, False])
async def test_messy_the_objective_is_asked_once_when_the_owner_speaks_over_the_opening(
    finance: Any, begun: bool
) -> None:
    """ "You didn't take me to the boardroom" landed 0.2 s into her opening: the opening was set aside and then said
    again from its start, so the owner heard "Our objective: Should we open …?" twice. Cut before it was heard at all,
    it is still said whole (guard)."""
    from app.voice.session import _Say
    from tests.test_fix_round11 import at_the_table

    session, _wire, _manager, _voices = await at_the_table(finance)
    try:
        await session._interrupt("test")
        now = session.clock()
        line = _Say("conversation", OPENING, "run_x", None, session.epoch, keep=True, script=True, kind="open")
        session.speaking_until = now if begun else now + 60  # the line before it is still being heard
        await session._first_audio(line, now)
        session._playing.append((now + 90, line))
        await asyncio.sleep(0.02)
        [again] = await session._interrupt("owner")
        assert ("Our objective" in again.text) is not begun, again.text
        assert again.text.endswith("It's a one-way door, and we're done when" + OPENING.split("we're done when")[1])
    finally:
        await session.close()
