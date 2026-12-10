"""F119 (founder test 7 Dec): "Speaking the varied gist (TimeoutError)" several times on the local model.

Every line waited the full timeout for a model that was too slow (a silence each time), then was said with a stock
acknowledgement glued to it ("Fair enough. Let's go to the boardroom."). Now a timeout rests generation for a while,
so lines are said at once, and the fallback is a hand-written alternative or the line as written.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

from app.conversation.speech import ACKS, Speech
from app.llm.base import LLMProvider


class Slow(LLMProvider):
    name = "slow-local"
    supports_tools = False

    def __init__(self) -> None:
        self.calls = 0

    async def _complete(self, messages: Any, tools: Any, json_schema: Any) -> Any:
        self.calls += 1
        await asyncio.sleep(5)
        raise AssertionError("never reached")


async def test_a_timeout_rests_generation_so_later_lines_never_wait() -> None:
    slow = Slow()
    now = [100.0]
    speech = Speech(lambda: slow, timeout_s=0.05, clock=lambda: now[0])
    await speech.render("The team is ready to report.")
    started = time.monotonic()
    out = await speech.render("Shall we start with the findings?")
    assert time.monotonic() - started < 0.04  # said at once, not after another timeout
    assert slow.calls == 1 and out == "Shall we start with the findings?"
    now[0] += Speech.REST_S + 1
    await speech.render("What would you like to look at next?")
    assert slow.calls == 2  # tried again after the rest


async def test_the_fallback_is_natural_never_a_stock_acknowledgement_glued_on() -> None:
    speech = Speech()
    lines = ["Let's go to the boardroom.", "The Financial Analyst found rent is the biggest cost.",
             "Shall we start with the findings?"]  # fmt: skip
    said = [await speech.render(line) for line in lines]
    assert said[0] in ("Let's head to the boardroom.", "Come on through to the boardroom.",
                       "Let's move to the boardroom.")  # fmt: skip
    assert said[1:] == lines[1:]  # as written: nothing glued on
    assert not any(s.startswith(ACKS) for s in said)
