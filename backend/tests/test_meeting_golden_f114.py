"""Golden conversation for MEETING_SPEC §11.39 (founder test 6 Dec on 0a37aea), team approval ON.

The founder's finding: 4 of 6 agents silently fell back to Qwen when Groq hit its per-minute limit. Now the first limit
hit in a meeting is announced once by the Advisor, the meeting stays on the local model (no repeated tries against the
limit), and once the limit has cleared she offers once to switch back.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app.conversation.manager import LIMIT_BACK, LIMIT_SWITCH
from app.llm.base import LLMError
from app.llm.fake import FakeProvider
from app.voice import boardroom
from app.voice.cast import HOST
from tests.test_m7g2b import finance as finance_fixture
from tests.test_meeting_golden import golden, meeting, no_loops, said_after, say, says, texts
from tests.test_voice_round2 import wait_for

finance = finance_fixture
POLICIES = ["always", "cloud_only"]
SWITCH = LIMIT_SWITCH.format(provider="Groq")
BACK = LIMIT_BACK.format(provider="Groq")


def announced(manager: Any) -> int:
    """How often the conversation announced the switch (a line cut before it was heard may be said again, as any)."""
    return sum(1 for e in manager.bus.history() if e.type == "narration" and e.data.get("text") == SWITCH)


def limited_cloud(manager: Any) -> list[int]:
    """Groq answers every call with its per-minute limit (429). Returns the list that counts the calls tried."""
    tried: list[int] = []

    def limit(messages: list[Any], tools: Any, schema: Any) -> str:
        tried.append(1)
        raise LLMError("rate limited", status=429, detail="Rate limit reached for requests per minute")

    router = manager.orchestrator.router
    router.cloud = FakeProvider(default=limit, name="groq", model="openai/gpt-oss-120b", is_cloud=True)
    router.cloud_allowed = True
    return tried


@pytest.mark.parametrize("policy", POLICIES)
async def test_g43_the_first_limit_is_announced_once_and_the_meeting_stays_local(finance: Any, policy: str) -> None:
    session, wire, manager, voices = golden(finance, policy)
    tried = limited_cloud(manager)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await meeting(session, wire)
        await said_after(wire, 0, lambda t: t == SWITCH, 15)
        assert announced(manager) == 1  # said once, by the Advisor
        assert all(who == HOST for who, t in says(wire) if t == SWITCH)
        router = manager.orchestrator.router
        assert router.stay_local
        assert not any("finished on Qwen" in t or "per-minute limit" in t for t in texts(wire))  # no per-agent notes
        before = len(tried)
        mark = len(texts(wire))
        await say(session, "I want to speak to the Market Scout")
        await said_after(wire, mark, lambda t: t == boardroom.hand_over_to("market_scout"), 15)
        await say(session, "What about the rival firms?")
        await wait_for(lambda: any(who == "market_scout" for who, _ in says(wire)[mark:][1:]), 20)
        await asyncio.sleep(0.3)
        assert len(tried) == before  # no repeated tries against the limit
        assert announced(manager) == 1
        no_loops(wire, voices)
    finally:
        await session.close()


@pytest.mark.parametrize("policy", POLICIES)
async def test_g43_once_the_limit_has_cleared_the_team_goes_back_quietly(finance: Any, policy: str) -> None:
    """F132 (founder, 8 Dec): no "Groq is available again. Shall I switch back?" in a meeting (a question that takes the
    owner's turn): once the limit has cleared, the team goes back to the cloud model without a word."""
    session, wire, manager, _voices = golden(finance, policy)
    limited_cloud(manager)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await meeting(session, wire)
        await said_after(wire, 0, lambda t: t == SWITCH, 15)
        manager.limit_clear_s = 0.0  # a minute has passed
        mark = len(texts(wire))
        await say(session, "I want to speak to the Market Scout")
        await said_after(wire, mark, lambda t: t == boardroom.hand_over_to("market_scout"), 15)
        await say(session, "What about the rival firms?")
        await wait_for(lambda: not manager.orchestrator.router.stay_local, 20)
        await asyncio.sleep(0.5)
        assert BACK not in texts(wire)
        assert manager.session(session.session_id).asked is None or manager.session(session.session_id).asked.kind != (
            "switch_back"
        )
    finally:
        await session.close()


@pytest.mark.parametrize("policy", POLICIES)
async def test_g43_closing_the_meeting_ends_the_local_switch(finance: Any, policy: str) -> None:
    session, wire, manager, _voices = golden(finance, policy)
    limited_cloud(manager)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await meeting(session, wire)
        await said_after(wire, 0, lambda t: t == SWITCH, 15)
        await say(session, "Close the meeting")
        await said_after(wire, 0, lambda t: t.endswith(boardroom.CLOSE_ASK), 15)
        await say(session, "Keep it open")
        await wait_for(lambda: not manager.session(session.session_id).floor.in_meeting, 15)
        await say(session, "Thanks")
        await asyncio.sleep(0.2)
        assert not manager.orchestrator.router.stay_local
    finally:
        await session.close()
