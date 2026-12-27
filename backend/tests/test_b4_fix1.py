"""B4-fix1: the founder's Windows findings of 25-27 Dec 2026 (HANDOVER, F1-F16) and the live-turn-first rule.

Every test here failed on the code he tested (e4fe5a2). Fakes only: no model, GPU, network, sound card or Windows."""

from __future__ import annotations

import asyncio
import json
from itertools import count
from typing import Any

import pytest

from app.agents.verifier import split_sentences
from app.conversation.classifier import Classified
from app.conversation.manager import TurnOutcome
from app.conversation.speech import Speech
from app.llm.base import Message
from app.llm.fake import FakeProvider
from app.llm.local_health import LocalModelHealth, LocalState
from app.llm.local_openai import LocalOpenAIProvider
from app.llm.model_list import OWNER_TURN
from tests.fake_strata import MODEL, FakeStrata
from tests.test_b4a_scripts import script
from tests.test_b4a_strata import until
from tests.test_m7g2b import finance as finance_fixture
from tests.test_meeting_golden import golden, say
from tests.test_voice_round2 import wait_for

finance = finance_fixture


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


# --- F12: she says each line once -----------------------------------------------------------------------------------
def rewording() -> FakeProvider:
    """A model that words every gist it is given, as Qwen4 does (never the same words twice)."""
    n = count(1)

    def answer(messages: list[Any], tools: Any, schema: Any) -> str:
        gist = str(messages[-1].content).split("The gist of what to say now: ", 1)[-1].rsplit("\nSay it.", 1)[0]
        return f"Well, for turn number{'e' * next(n)}: {gist[:1].lower()}{gist[1:]}"

    return FakeProvider(default=answer)


async def test_f12_a_reply_is_worded_once_and_the_screen_and_the_voice_say_the_same(finance: Any) -> None:
    """25 Dec: "Go ahead, I'm listening." on screen, then "Alright, you've got the floor. What's on your mind?" said and
    shown under it: the voice worded the finished reply again when the output gate had changed a word of it."""
    session, wire, manager, _voices = golden(finance)
    manager.speech = Speech(rewording, timeout_s=2.0)
    replies = iter(["Of course. Go ahead, I'm listening.", "Sure. The floor is yours, take your time."])

    async def turn(_session_id: str, text: str, **_: Any) -> TurnOutcome:
        state = manager.session(session.session_id)
        rules = Classified(kind="answerable_now", by="rules")
        outcome = manager._reply(state, rules, manager._generated(next(replies)), None)
        return await manager._spoken_naturally(state, outcome, text)

    manager.turn = turn
    await session.start()
    try:
        await asyncio.sleep(0.05)
        session._model_noticed = True  # her greeting and the model notice are another test
        for words in ("Can I say something?", "One more thing from me"):
            mark = len(wire.messages)
            await say(session, words)
            await wait_for(lambda mark=mark: any(m.get("type") == "say" for m in wire.messages[mark:]), 10)
            await asyncio.sleep(0.3)
            new = [m for m in wire.messages[mark:] if isinstance(m, dict)]
            shown = [m["outcome"]["reply"] for m in new if m.get("type") == "turn"]
            said = [m for m in new if m.get("type") == "say"]
            assert len(said) == 1 and len(shown) == 1
            assert shown[0] in (said[0]["text"], said[0].get("shown")), (shown, said)
    finally:
        await session.close()


async def test_f12_a_line_of_the_meeting_said_in_other_words_names_the_line_it_replaces(finance: Any) -> None:
    session, wire, manager, _voices = golden(finance)
    manager.speech = Speech(rewording, timeout_s=2.0)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        session._model_noticed = True
        mark = len(wire.messages)
        line = "Want a deeper look? I can have the team work on it."
        manager._say(manager.session(session.session_id), line, kind="deeper")
        await wait_for(lambda: any(m.get("type") == "say" for m in wire.messages[mark:]), 10)
        said = next(m for m in wire.messages[mark:] if m.get("type") == "say")
        assert said["text"] != line and said["shown"] == line  # the screen puts the words said in its place
    finally:
        await session.close()


@pytest.mark.parametrize(
    ("line", "twice"),
    [
        ("Go ahead, I'm listening.", "Go ahead, I'm listening. Alright, you've got the floor. What's on your mind?"),
        (
            "Want a deeper look? I can have the team work on it.",
            "Want a deeper look? I can have the team work on it. If you want to dig deeper, just say so.",
        ),
        (
            "Sounds like the real question is whether to open an office in Dubai.",
            "Sounds like the real question is whether to open a Dubai office. So the real question is whether to open "
            "an office in Dubai.",
        ),
    ],
)
async def test_f12_a_model_that_says_the_line_and_then_words_it_again_is_not_used(line: str, twice: str) -> None:
    out = await Speech(lambda: FakeProvider(default=lambda *_: twice)).render(line)
    assert len(split_sentences(out)) <= len(split_sentences(line)), out


def test_f12_the_simulator_counts_a_line_in_two_wordings() -> None:
    sim = script("meeting_sim")
    m = sim.Meeting("x", 1)
    m.turns = [(0.0, "Can I say something?")]
    deeper = "Want a deeper look? I can have the team work on it."
    m.replies = [(0.1, "Of course. Go ahead, I'm listening."), (0.1, deeper)]
    m.heard = [
        sim.Heard(0.2, "advisor", "Alright, go ahead now, I'm listening.", got=0.2),
        sim.Heard(1.0, "advisor", "If you want a deeper look, the team can work on it.", got=1.0),
    ]
    assert len(m.in_two_wordings()) == 2
    m.heard = [
        sim.Heard(0.2, "advisor", "Alright, go ahead now.", got=0.2, shown="Of course. Go ahead, I'm listening."),
        sim.Heard(1.0, "advisor", deeper, got=1.0),
    ]
    assert m.in_two_wordings() == []
