"""B4-fix1: the founder's Windows findings of 25-27 Dec 2026 (HANDOVER, F1-F16) and the live-turn-first rule.

Every test here failed on the code he tested (e4fe5a2). Fakes only: no model, GPU, network, sound card or Windows."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from app.llm.base import Message
from app.llm.local_health import LocalModelHealth, LocalState
from app.llm.local_openai import LocalOpenAIProvider
from app.llm.model_list import OWNER_TURN
from tests.fake_strata import MODEL, FakeStrata
from tests.test_b4a_strata import until


# --- F6: the watch never disturbs Strata ----------------------------------------------------------------------------
async def _brief(_seconds: float) -> None:
    await asyncio.sleep(0.01)


async def test_f6_one_short_fixed_prompt_and_then_nothing_reaches_the_server() -> None:
    """Every answer takes 0.6 s (a PC slower than the old 'ready' line of 0.4 s): on the old code the watch went on
    sending 2,000-token prompts for ever, and the badge said slow."""
    with FakeStrata(cold_s=0.6, cached_s=0.6) as fake:
        provider = LocalOpenAIProvider(fake.url, MODEL, label="Qwen4", health=LocalModelHealth(sleep=_brief))
        watch = asyncio.create_task(provider.watch())
        try:
            await until(lambda: provider.health.state is LocalState.READY, 5)
            looks = fake.model_lists
            await asyncio.sleep(2.0)  # about 200 looks of the watch
            assert provider.badge == "Local · Qwen4"
            assert len(fake.requests) == 1 and fake.model_lists == looks  # not even the list of models is asked for
            sent = json.dumps(fake.requests[0]["messages"])
            assert len(sent.split()) < 20 and fake.requests[0]["max_tokens"] == 1
            fake.models = []  # loaded again: the same few words, never new random text
            provider.health.no_answer()
            await until(lambda: provider.health.state is LocalState.LOADING)
            fake.models = [MODEL]
            await until(lambda: provider.health.state is LocalState.READY, 5)
            assert [json.dumps(r["messages"]) for r in fake.requests] == [sent, sent]
        finally:
            watch.cancel()


async def test_f6_the_meetings_prompt_stays_in_the_cache_while_the_watch_runs() -> None:
    """e6_strata.ps1 with FounderOS connected: the same long prompt twice. The server remembers one prompt (one
    slot), so any prompt of the watch in between makes the second one cold again (3,537 then 2,768 ms on his PC)."""
    with FakeStrata(cold_s=1.2, cached_s=0.45, remembers=1) as fake:
        provider = LocalOpenAIProvider(fake.url, MODEL, health=LocalModelHealth(sleep=_brief))
        watch = asyncio.create_task(provider.watch())
        try:
            await until(lambda: provider.health.state is not LocalState.OFF)
            await asyncio.sleep(1.0)
            ask = [Message.user("The meeting so far. " * 300)]
            firsts = []
            for _ in range(3):
                await provider.complete(ask)
                firsts.append(provider.last_first_word_s or 9.9)
                await asyncio.sleep(0.3)
        finally:
            watch.cancel()
    assert firsts[0] >= 1.2 and max(firsts[1:]) < 1.0


async def test_f6_speed_is_judged_from_real_turns_and_never_called_warming_up() -> None:
    health = LocalModelHealth()
    health.listed(MODEL, [MODEL])
    health.answered(1.0)  # 1.0 s to the first word is well inside the 2.5 s of a live turn: ready, not slow
    assert health.state is LocalState.READY
    health.live_turn(3.4)
    assert health.state is LocalState.READY  # one slow turn says nothing
    health.live_turn(3.1)
    assert health.state is LocalState.SLOW and "3.1 s" in health.detail
    health.live_turn(1.0)
    assert health.state is LocalState.READY


async def test_f6_a_closed_port_is_noticed_without_a_request() -> None:
    with FakeStrata() as fake:
        provider = LocalOpenAIProvider(fake.url, MODEL, health=LocalModelHealth(sleep=_brief))
        provider.health.listed(MODEL, [MODEL])
        provider.health.answered(0.1)
        assert await provider.listening()
        watch = asyncio.create_task(provider.watch())
    try:
        await until(lambda: provider.health.state is LocalState.OFF)
        assert not await provider.listening()
    finally:
        watch.cancel()


async def _owner_asks(provider: LocalOpenAIProvider) -> None:
    token = OWNER_TURN.set(True)
    try:
        await provider.complete([Message.user("Yes, please")])
    finally:
        OWNER_TURN.reset(token)


# --- F4: a model busy with the team is not warming up ----------------------------------------------------------------
async def test_f4_a_turn_slow_because_the_team_was_working_says_nothing_about_the_model() -> None:
    with FakeStrata(cold_s=0.1, cached_s=0.1) as fake:
        health = LocalModelHealth(slow_turn_s=0.01)
        provider = LocalOpenAIProvider(fake.url, MODEL, health=health)
        health.listed(MODEL, [MODEL])
        health.answered(0.1)
        for _ in range(3):  # his turn comes just after an agent's call, and another one starts during it
            await provider.complete([Message.user("an agent's step")])
            await _owner_asks(provider)
        assert health.state is LocalState.READY
        provider.quiet_since = -1e9  # nothing else for a long time: now it counts
        await _owner_asks(provider)
        await _owner_asks(provider)
        assert health.state is LocalState.SLOW
        assert "warming" not in provider.badge


@pytest.fixture(autouse=True)
def _no_owner_turn_left() -> Any:
    yield
    assert OWNER_TURN.get() is False
