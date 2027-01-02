"""B4-fix1: the founder's Windows findings of 25-27 Dec 2026 (HANDOVER, F1-F16) and the live-turn-first rule.

Every test here failed on the code he tested (e4fe5a2). Fakes only: no model, GPU, network, sound card or Windows."""

from __future__ import annotations

import asyncio
import json
import re
import time
import wave
from collections import deque
from dataclasses import replace
from datetime import date
from itertools import count
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.agents.runtime import PROMPTS_DIR, single_metric
from app.agents.verifier import split_sentences
from app.config import Settings
from app.conversation import basic_mode, gate
from app.conversation.classifier import Classified
from app.conversation.decision_text import clean
from app.conversation.intent import IntentRouter
from app.conversation.manager import DEEPER, Asked, TurnOutcome, named_in
from app.conversation.speech import ACKS, Speech
from app.conversation.threads import ThreadStore, TopicThread, short_title
from app.deps import get_probes
from app.knowledge import brain_cleanup
from app.llm.base import Message
from app.llm.fake import FakeProvider
from app.llm.local_gate import OWNER_TURN
from app.llm.local_health import LocalModelHealth, LocalState
from app.llm.local_openai import LocalOpenAIProvider
from app.llm.router import LLMRouter
from app.main import create_app
from app.probes import DependencyState, DependencyStatus
from app.profile import ProfileStore
from app.voice.audio import float_to_pcm16
from app.voice.music import MUSIC_LINE, MUSIC_OFF, TYPICAL_S, TeamWait, music_request
from app.voice.session import _drain, _Say
from app.voice.vad import EnergyVAD
from tests.fake_strata import MODEL, FakeStrata
from tests.test_b4a_scripts import SMALL, measure, script
from tests.test_b4a_strata import until
from tests.test_b4b import _no_model, _say
from tests.test_fix_round11 import at_the_table, settled
from tests.test_m7g2b import finance as finance_fixture
from tests.test_meeting_golden import golden, said_after, say, says
from tests.test_meeting_golden11 import slow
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


@pytest.mark.parametrize("pause", [0.0, 0.05, 0.3])
async def test_f12_the_spend_question_is_asked_once_when_he_speaks_at_that_moment(finance: Any, pause: float) -> None:
    """Simulator b1e_room: "We've used about $0.75 so far. Shall I continue?", then the same in other words."""
    voice, wire, manager, _voices = await at_the_table(finance)
    try:
        await say(voice, "Devil's Advocate, what worries you most?")
        await asyncio.sleep(0.3)
        await settled(wire, voice)
        at = len(says(wire))
        await voice.control({"type": "dev_cost_check"})
        await asyncio.sleep(pause)
        await say(voice, "Devil's Advocate, are you okay with our priorities?")
        await asyncio.sleep(0.5)
        await settled(wire, voice)
        asked = [t for _s, t in says(wire)[at:] if t.endswith("Shall I continue?")]
        assert len(asked) == 1, asked
        assert manager.cost_waiting(manager.session(voice.session_id))
    finally:
        await voice.close()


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
    one = "Emma couldn't finish; I'll come back to her."  # two agents: two facts, not one line twice
    m.replies = []
    m.heard = [sim.Heard(0.2, "advisor", one, got=0.2)]
    m.heard.append(sim.Heard(1.0, "advisor", "George couldn't finish; I'll come back to him.", got=1.0))
    assert m.in_two_wordings() == []
    dear = "Hire 2 as asked is the costliest, at around 23 thousand dollars a month."
    cheap = "The leading option is Hire one first: around 11 thousand dollars a month."
    m.heard = [sim.Heard(0.2, "advisor", f"{cheap} {dear}", got=0.2)]  # two options, each with its own cost
    m.heard.append(sim.Heard(1.0, "advisor", "The Perspective lens is joining us.", got=1.0))
    m.heard.append(sim.Heard(2.0, "advisor", "Isabel, the Perspective lens, has joined.", got=2.0))
    assert m.in_two_wordings() == []
    m.heard = [sim.Heard(0.2, "advisor", one, got=0.2)]
    m.heard.append(sim.Heard(1.0, "advisor", "Emma couldn't finish, so I'll come back to her later.", got=1.0))
    assert len(m.in_two_wordings()) == 1


# --- the live-turn-first rule (small form) --------------------------------------------------------------------------
LONG = " ".join(f"This is sentence number {n} of the plan." for n in range(1, 21))


def _strata(reply: Any, **how: Any) -> FakeStrata:
    """Strata on the founder's PC: one request at a time, and about 0.5 s until it is free after a cut."""
    return FakeStrata(reply=reply, one_at_a_time=True, free_s=0.5, **{"cold_s": 0.2, "token_s": 0.03, **how})


def _long_or_short(body: dict[str, Any]) -> str:
    return "Yes, of course." if "Yes, please" in json.dumps(body) else LONG


async def _live_first_word(provider: LocalOpenAIProvider, router: LLMRouter) -> float:
    token = OWNER_TURN.set(True)
    started = time.perf_counter()
    try:
        await router.local_call(provider, [Message.user("Yes, please")])
        return time.perf_counter() - started
    finally:
        OWNER_TURN.reset(token)


async def test_live_first_the_teams_call_is_cut_and_made_again_after_the_owners() -> None:
    """The long job takes about 5 s; on the old code his line waited for the whole of it."""
    with _strata(_long_or_short) as fake:
        provider = LocalOpenAIProvider(fake.url, MODEL)
        router = LLMRouter(provider)
        agent = asyncio.create_task(router.complete("local", [Message.user("Write the plan")], agent_type="librarian"))
        await until(lambda: fake.running == 1)
        await asyncio.sleep(0.5)
        assert await _live_first_word(provider, router) < 2.5
        assert not agent.done()
        assert (await asyncio.wait_for(agent, 20)).text == LONG  # resumed: the caller only waited
        assert fake.dropped == 1 and router.gate.cuts == 1


async def test_live_first_a_streamed_answer_goes_on_with_its_next_sentence() -> None:
    """The team's answer is spoken as it is written: after a cut nothing is said twice and no sentence is broken."""
    first = "The rent is the risk. A pilot costs less. We should wait for the licence before anything is signed."
    rest = "Then we look again in March."

    def reply(body: dict[str, Any]) -> str:
        said = json.dumps(body)
        return "Yes, of course." if "Yes, please" in said else rest if "You were cut off" in said else first

    with _strata(reply, token_s=0.12) as fake:
        provider = LocalOpenAIProvider(fake.url, MODEL)
        router = LLMRouter(provider)
        got: list[str] = []
        final: list[str] = []

        async def advise() -> None:
            async for chunk in router.stream("local", [Message.user("Sum up")], agent_type="advisor"):
                got.append(chunk.delta)
                if chunk.completion is not None:
                    final.append(chunk.completion.text)

        answer = asyncio.create_task(advise())
        await until(lambda: "pilot costs less." in "".join(got))
        await _live_first_word(provider, router)
        await asyncio.wait_for(answer, 20)
    assert "".join(got) == f"The rent is the risk. A pilot costs less. {rest}"
    assert final == ["".join(got)]


async def test_live_first_what_he_asked_goes_before_the_team_and_waits_for_no_seat() -> None:
    """F5, F13: a one-to-one answer, a look-up and the plan he waits for go before the team's background work."""
    from app.llm.local_gate import ASKED

    with _strata(_long_or_short) as fake:
        router = LLMRouter(LocalOpenAIProvider(fake.url, MODEL))
        team = [
            asyncio.create_task(router.complete("local", [Message.user(f"Part {n} of the plan")], agent_type="cfo"))
            for n in range(2)
        ]
        await until(lambda: len(fake.requests) == 2)
        token = ASKED.set(True)
        started = time.perf_counter()
        await router.complete("local", [Message.user("Yes, please")], agent_type="regulatory_tax")
        took = time.perf_counter() - started
        ASKED.reset(token)
        assert took < 2.5 and not any(t.done() for t in team)
        for t in team:
            t.cancel()
        await asyncio.gather(*team, return_exceptions=True)
    assert not router.gate.working


async def test_live_first_the_measurement_passes_beside_a_long_job(tmp_path: Path) -> None:
    """scripts/measure_strata.py, test "two": the first live word within 2.5 s beside a long agent job."""
    plan = replace(SMALL, deep_tokens=200, live_tokens=3, live_lines=4, live_gap_s=(0.3, 0.8))
    with _strata(lambda body: LONG) as fake:
        m = measure(fake, tmp_path, plan=plan)
        await m.run(("two",))
    assert m.verdicts[0].passed, m.verdicts[0].lines
    assert plan.beside_limit_s == 2.5 and "cut" in " ".join(m.verdicts[0].lines)


async def test_live_first_a_line_of_hers_never_stops_the_team_for_other_words() -> None:
    model = FakeProvider(default=lambda *_: "Right, here we go then.")
    speech = Speech(lambda: model)
    speech.busy = lambda: True
    assert await speech.render("Let me bring in the team.") == "Let me bring in the team."
    assert not model.calls


# --- F1: the backend is up as soon as it listens --------------------------------------------------------------------
class _SlowProbe:
    """A closed port on Windows: about 2 s until it refuses."""

    name, required = "ollama", False

    def __init__(self) -> None:
        self.asked = 0

    async def check(self) -> DependencyStatus:
        self.asked += 1
        await asyncio.sleep(2.0)
        return DependencyStatus(name="ollama", state=DependencyState.UNAVAILABLE, detail="refused", required=False)


def test_f1_health_answers_at_once_while_a_closed_port_takes_its_time(settings: Settings) -> None:
    probe = _SlowProbe()
    app = create_app(settings)
    app.dependency_overrides[get_probes] = lambda: [probe]
    with TestClient(app) as client:
        started = time.perf_counter()
        first = client.get("/api/health").json()["dependencies"][0]
        assert time.perf_counter() - started < 1.0 and first["state"] == "checking"
        assert client.get("/api/live").json() == {"ok": True}
        client.get("/api/health")
        assert probe.asked == 1  # the look under way goes on, a second one is not started beside it
        time.sleep(2.2)
        started = time.perf_counter()
        after = client.get("/api/health").json()["dependencies"][0]
        assert time.perf_counter() - started < 1.0 and (after["state"], after["detail"]) == ("unavailable", "refused")


def test_f1_the_launcher_asks_the_address_that_needs_no_service() -> None:
    text = (script("start_strata").ROOT / "run.bat").read_bytes().decode("ascii")
    wait = next(line for line in text.splitlines() if "Invoke-RestMethod" in line)
    assert "/api/live'" in wait and "/api/health" not in wait


# --- F2, F3: what to do about Strata is said in the app --------------------------------------------------------------
def test_f2_f3_the_app_says_when_to_start_strata_and_when_to_start_it_again(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def looked_once(self: LocalModelHealth, _server: Any) -> None:
        self.no_answer()  # the watch itself: on Windows a closed port takes 2 s, and a late look would undo `listed`

    monkeypatch.setattr(LocalModelHealth, "run", looked_once)
    app = create_app(settings.model_copy(update={"llm_provider": "strata", "local_llm_url": "http://127.0.0.1:9/v1"}))
    with TestClient(app) as client:
        voice, health = app.state.voice, app.state.orchestrator.router.local.health

        def notice() -> tuple[str, str]:
            got = client.get("/api/health").json()["notice"] or {"kind": "", "text": ""}
            return got["kind"], got["text"]

        voice.settled = lambda: False
        by = time.monotonic() + 5.0
        while not health.gone() and time.monotonic() < by:
            time.sleep(0.01)
        assert notice()[0] == "wait_for_voice"
        voice.settled = lambda: True
        kind, text = notice()
        assert kind == "start_strata" and "Now start Strata" in text
        health.listed(MODEL, [MODEL])  # started after the voice models: nothing to say
        health.answered(0.4)
        assert notice() == ("", "")
        health.no_answer()
        health.voice_loaded = lambda: False
        health.listed(MODEL, [MODEL])  # F3: it was there first, and took the GPU memory
        health.voice_loaded = lambda: True
        health.answered(0.4)
        kind, text = notice()
        assert kind == "restart_strata" and "slow" in text and "start it again" in text
        health.no_answer()  # he closes it
        assert notice()[0] == "start_strata"
        health.listed(MODEL, [MODEL])
        assert notice() == ("", "")


# --- F10: basic mode ends as soon as any model answers --------------------------------------------------------------
async def test_f10_the_badge_changes_when_the_model_answers_slow_or_not(finance: Any) -> None:
    _session, _wire, manager, _voices = golden(finance)
    health = LocalModelHealth()
    health.on_answering = manager.model_back
    manager._basic_on()
    assert manager.basic_badge
    health.listed(MODEL, [MODEL])
    health.answered(9.0)  # slow, as on 25 Dec
    assert not manager.basic_badge and not manager.basic


async def test_f10_with_ollama_basic_mode_ends_without_a_spoken_line_too(finance: Any) -> None:
    _session, _wire, manager, _voices = golden(finance)
    there = [False]

    async def reachable() -> bool:
        return there[0]

    manager.router = SimpleNamespace(reachable=reachable)
    manager._basic_on()
    watch = asyncio.create_task(manager.watch_model(every_s=0.02))
    try:
        await asyncio.sleep(0.1)
        assert manager.basic_badge
        there[0] = True
        await until(lambda: not manager.basic_badge, 2)
    finally:
        watch.cancel()


# --- F4, F5, F13: who comes to the table, and who speaks ------------------------------------------------------------
LEO, VICTOR, EMMA, ARJUN = "market_scout", "devils_advocate", "librarian", "regulatory_tax"


async def _table(finance: Any, *away: str) -> tuple[Any, Any, Any, Any]:
    """An open meeting, its agenda heard, with `away` not at the table."""
    voice, wire, manager, _voices = await at_the_table(finance)
    session = manager.session(voice.session_id)
    for agent in away:
        session.floor.remove_member(agent)
    voice._playing.clear()  # the whole agenda has been heard: nothing of it comes back after a turn
    voice._agenda_held.clear()
    _drain(voice._says)
    voice._owner_asked = None
    return voice, wire, manager, session


async def test_f13_the_newcomer_speaks_first(finance: Any) -> None:
    voice, wire, _manager, session = await _table(finance, LEO, VICTOR)
    try:
        said = await _say(voice, wire, "I want to speak to Market Scout with others present")
        assert [who for who, _t in said] == ["advisor", "advisor", LEO], said
        assert session.floor.talking_to == LEO and EMMA in (session.floor.seats() or [])
        said = await _say(voice, wire, "Get me Devil's Advocate into this meeting")  # Leo's line again on 26 Dec
        assert said[-1][0] == VICTOR and LEO not in [who for who, _t in said], said
        assert VICTOR in (session.floor.seats() or [])
        said = await _say(voice, wire, "Librarian, what do we know?")
        assert said and said[0][0] == EMMA, said
    finally:
        await voice.close()


async def test_f13_she_calls_on_nobody_who_will_not_answer(finance: Any) -> None:
    """ "Librarian, what do we know?" and silence: the call is said only when the answer to it follows."""
    voice, wire, _manager, _session = await _table(finance)
    voice._waits_for_owner = lambda _line: False  # her "decide, ask more, or park it?" is answered
    try:
        mark = len(says(wire))
        call = _Say("answer", "Librarian, what do we know?", "run_x", None, voice.epoch, script=True, kind="call")
        after = replace(call, text="Financial Analyst?")
        report = replace(call, text="Rent has gone up twice this year.", speaker="financial_analyst", kind="report")
        for line in (call, after, report):
            voice._says.put_nowait(line)
        await settled(wire, voice)
        assert says(wire)[mark:] == [("advisor", "Financial Analyst?"), ("financial_analyst", report.text)]
    finally:
        await voice.close()


async def test_f5_get_him_here_brings_the_one_spoken_of_and_he_answers(finance: Any) -> None:
    """Arjun came in and never answered: the whole team was at work in the local model's only two places, and his
    answer waited behind it."""
    voice, wire, manager, session = await _table(finance, LEO, ARJUN)
    slots = manager.orchestrator.local_slots
    try:
        while not slots.locked():
            await slots.acquire()  # the team at work
        session.local.add("lane", "That one is for Regulatory & Tax.")
        said = await _say(voice, wire, "Get him here")
        assert session.floor.talking_to == ARJUN and said[-1][0] == ARJUN, said
        said = await _say(voice, wire, "Which licence do we need for that?")
        assert said and said[0][0] == ARJUN and "licence" in said[0][1], said
    finally:
        await voice.close()


class _Busy(FakeProvider):
    """Strata while the team works: no answer in time."""

    async def _complete(self, *_args: Any, **_kwargs: Any) -> Any:
        await asyncio.sleep(30)


async def test_f4_she_keeps_understanding_while_the_model_is_busy(finance: Any) -> None:
    voice, wire, manager, session = await _table(finance, LEO, ARJUN)
    busy = _Busy()
    manager.router = IntentRouter(lambda: busy, 0.2, find=named_in)
    try:
        session.asked = Asked(kind="open", text="Do you want the costs of a smaller office?")
        said = await _say(voice, wire, "Yes, please")
        assert said and said[0][0] == "financial_analyst", said  # his topic; on the old code it decided the option
        said = await _say(voice, wire, "Can we get more people in this boardroom")
        assert len(said) == 1 and "Market Scout" in said[0][1] and "Regulatory & Tax" in said[0][1], said
        said = await _say(voice, wire, "Regulatory & Tax")
        assert said[-1][0] == ARJUN and ARJUN in (session.floor.seats() or []), said
        assert not any("follow that" in text or "warming up" in text for _who, text in says(wire))
    finally:
        await voice.close()


# --- F7: raw words are never a decision, in the agents' memory or as a thread's title -------------------------------
RAW = "Should we go ahead with let's go to the boardroom?"


def _found(vault: Path, agent: str, *entries: str) -> Path:
    path = vault / "agents" / agent / "found.md"
    path.parent.mkdir(parents=True)
    path.write_text(f"# {agent}: what I have found before\n\n## " + "\n## ".join(entries) + "\n", encoding="utf-8")
    return path


def test_f7_findings_stay_only_under_a_clean_decision_and_all_agents_alike(tmp_path: Path) -> None:
    vault, data = tmp_path / "vault", tmp_path / "data"
    raw = TopicThread(title="Go ahead with let's go to", question=RAW)
    dubai = TopicThread(title="Dubai office", question="Should we open an office in Dubai?")
    under_raw = f"2026-12-25 · {RAW}\nThe cost of this is not modelled yet.\n<!-- {raw.id} · run_1 -->\n"
    one_round = "2026-12-24 · Should we go ahead with it running before March?\nRent is the largest cost.\n"
    _found(vault, "financial_analyst", under_raw, f"{one_round}<!-- {dubai.id} · run_2 -->\n")
    _found(vault, EMMA, under_raw, one_round)  # the same round; this copy does not name the thread
    found = brain_cleanup.bad_entries(vault, [raw, dubai])
    kept = {(e.agent, e.date): e.decision for e in found}
    assert kept == {
        ("financial_analyst", "2026-12-25"): "",
        (EMMA, "2026-12-25"): "",
        ("financial_analyst", "2026-12-24"): dubai.question,
        (EMMA, "2026-12-24"): dubai.question,
    }
    done = brain_cleanup.apply(vault, data / "quarantine", found)
    assert (done.moved, done.renamed) == (2, 2)
    assert brain_cleanup.bad_entries(vault, [raw, dubai]) == []  # the second run has nothing left


def test_f7_a_finding_filed_under_raw_words_by_an_earlier_run_is_flagged(tmp_path: Path) -> None:
    _found(tmp_path, "financial_analyst", f"2026-12-25 · {RAW}\nRent is the largest cost.\n")
    [entry] = brain_cleanup.bad_entries(tmp_path, [])
    assert entry.why and not entry.decision


def test_f7_a_thread_named_by_raw_words_is_repaired_at_the_start(tmp_path: Path) -> None:
    store = ThreadStore(tmp_path)
    store.save(TopicThread(title="Go ahead with let's go to", question=RAW, created="2026-12-25T10:00:00+00:00"))
    store.save(TopicThread(title="Go ahead with plan B", question="Should we go ahead with plan B?"))
    ThreadStore(tmp_path).repair_titles()
    titles = {t.title: t.question for t in ThreadStore(tmp_path).all()}
    assert set(titles) == {"Discussion on 25 December", "Go ahead with plan B"}, titles
    assert "let's go" not in titles["Discussion on 25 December"]
    assert ThreadStore(tmp_path).repair_titles() == []


@pytest.mark.parametrize(
    "words", ["Let's go to the boardroom", "Can we get more people in this boardroom?", "Should we join the meeting?"]
)
def test_f7_a_request_about_the_meeting_is_no_decision(words: str) -> None:
    assert clean(words) == "" and clean(f"Should we go ahead with {words}") == ""


# --- F9: basic mode ---------------------------------------------------------------------------------------------------
async def _never() -> bool:
    return False


def _asks(said: list[tuple[str, str]]) -> list[str]:
    return [text for _who, text in said if "?" in text]


async def test_f9_ten_lines_at_home_with_no_chat_model(finance: Any) -> None:
    voice, wire, manager, _voices = golden(finance)
    manager.converse = True
    _no_model(manager)
    manager.router.reachable = _never  # nothing listens where the model should be
    manager.threads.save(
        TopicThread(title="Hire a CFO", question="Should we hire a CFO?", status="decided", decision="Hire one in May")
    )
    await voice.start()
    await voice._greet(9)
    await settled(wire, voice)
    heard: dict[str, str] = {"": " ".join(t for _w, t in says(wire))}
    try:
        for words in ("What's our current runway?", "What's our burn?", "How much cash do we have?",
                      "How many customers do we have?", "What was our revenue last month?",
                      "What are our biggest costs?", "What do we decide last week?",
                      "Should we raise prices by 10%?", "Yes, please",
                      "Let's go to the boardroom"):  # fmt: skip
            heard[words] = " ".join(t for _w, t in await _say(voice, wire, words))
        assert _asks(says(wire)) == [], heard
        assert "ten and a half months" in heard["What's our current runway?"]
        assert "net burn is around" in heard["What's our burn?"]
        assert "cash in the bank is about" in heard["How much cash do we have?"]
        assert "active customers is" in heard["How many customers do we have?"]
        assert "revenue is around" in heard["What was our revenue last month?"]
        assert "gross burn is around" in heard["What are our biggest costs?"]
        assert "Hire a CFO: Hire one in May" in heard["What do we decide last week?"]
        assert "Raise prices by 10%" in heard["Should we raise prices by 10%?"]
        assert {t.title for t in manager.threads.all()} == {"Hire a CFO", "Raise prices by 10%"}
        assert all(run.solo or not run.agree for run in manager.orchestrator.runs.values())  # no team
    finally:
        await voice.close()


async def test_f9_in_the_boardroom_a_figure_is_said_once_and_no_meeting_flow_runs(finance: Any) -> None:
    from app.voice.boardroom import CONCUR_ASK

    voice, wire, manager, session = await _table(finance)
    _no_model(manager)
    session.floor.round_started = -1e9  # near the end of the time box
    try:
        said = await _say(voice, wire, "What's our current runway?")
        await asyncio.sleep(0.3)
        figures = [t for who, t in says(wire) if who == "financial_analyst" and "ten and a half months" in t]
        assert len(figures) == 1 and not _asks(said), says(wire)[-4:]
        mark = len(says(wire))
        await voice._say("answer", CONCUR_ASK, session.run_id, None, script=True, kind="concur")  # the agenda goes on
        await voice._say("answer", "The options. One: wait.", session.run_id, None, script=True, kind="options")
        await settled(wire, voice)
        assert says(wire)[mark:] == []
        said = await _say(voice, wire, "What's our MRR?")
        assert said[-1][0] == "financial_analyst" and "MRR is around" in said[-1][1], said
        said = await _say(voice, wire, "I agree")
        assert not _asks(said) and "recommendation" not in str(said), said
        assert not _asks(says(wire)[mark:])
    finally:
        await voice.close()


@pytest.mark.parametrize(
    ("words", "metric"),
    [
        ("How much cash do we have?", "cash"),
        ("what's our bank balance", "cash"),
        ("How many customers do we have right now?", "customers"),
        ("What was our revenue last month?", "revenue"),
        ("How much do we spend a month?", "gross_burn"),
        ("What's our burn?", "net_burn"),
        ("How much cash would Dubai cost?", None),
        ("How many customers would we lose?", None),
    ],
)
def test_f9_everyday_words_for_a_figure(words: str, metric: str | None) -> None:
    assert single_metric(words) == metric


def test_f9_the_new_figures_come_from_the_books_with_their_lineage(finance: Any) -> None:
    runway, mrr = finance.metrics.compute("runway"), finance.metrics.compute("mrr")
    cash, customers = finance.metrics.compute("cash"), finance.metrics.compute("customers")
    assert cash.value == runway.detail["closing_cash"] and customers.value == mrr.detail["active_customers"]
    assert cash.lineage.source_rows and finance.metrics.compute("revenue").lineage.sql


@pytest.mark.parametrize("words", ["What do we decide last week?", "What did we decide?", "How much cash do we have?"])
def test_f9_a_question_about_the_past_or_the_books_is_no_decision(words: str) -> None:
    assert clean(words) == ""


def test_f9_a_title_keeps_the_amount(tmp_path: Path) -> None:
    assert short_title("Should we raise prices by 10%?") == "Raise prices by 10%"
    assert short_title("Should we spend $200k on ads?") == "Spend $200k on ads"
    store = ThreadStore(tmp_path)
    store.save(TopicThread(title="Raise prices by", question="Should we raise prices by 10%?"))
    ThreadStore(tmp_path).repair_titles()
    assert [t.title for t in ThreadStore(tmp_path).all()] == ["Raise prices by 10%"]


def test_f9_what_was_decided_names_its_time_and_topic(finance: Any) -> None:
    _voice, _wire, manager, _ = golden(finance)
    for title, on, what in (("Hire a CFO", "2026-12-22", "Hire one in May"), ("Dubai office", "2026-09-01", "Wait")):
        manager.threads.save(
            TopicThread(title=title, status="decided", decision=what, updated=f"{on}T10:00:00+00:00"), touch=False
        )
    today = date(2026, 12, 27)
    line = basic_mode.decided_line(manager, "What do we decide last week?", today)
    assert line == "On record: on 22 Dec, Hire a CFO: Hire one in May."
    assert "Dubai office: Wait" in basic_mode.decided_line(manager, "What did we decide about Dubai?", today)
    line = basic_mode.decided_line(manager, "What did we decide yesterday?", today)
    assert line.startswith("I have no decision on record from yesterday. The latest is: on 22 Dec, Hire a CFO")


# --- F15: no humming --------------------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("line", "said"),
    [
        ("Hmm, I'm not quite tracking there.", "I'm not quite tracking there."),
        ("Hm. What do you mean?", "What do you mean?"),
        ("Hmm… let me think.", "Let me think."),
        ("Right. Hmm, so the rent is the key.", "Right. So the rent is the key."),
        ("Well, hmm, that's a big step.", "Well, that's a big step."),
        ("Mm, good. The costs are clear.", "Good. The costs are clear."),
        ("HM Revenue wants a form 3 mm wide.", "HM Revenue wants a form 3 mm wide."),
    ],
)
def test_f15_no_line_hums(line: str, said: str) -> None:
    assert gate.line(line) == said and gate.findings(line) == said


async def test_f15_a_humming_model_is_never_heard_humming(finance: Any) -> None:
    voice, wire, manager, _voices = golden(finance)
    manager.converse = True
    model = FakeProvider(default="Hmm, I'm not quite tracking there. Hm, what is it about?")
    manager.fast, manager.speech = model, Speech(lambda: model)
    await voice.start()
    try:
        await _say(voice, wire, "Something has been on my mind lately")
        await voice._say("answer", "Hmm, the rent is the largest cost.", None, None, speaker=EMMA)
        await settled(wire, voice)
        assert says(wire) and not re.search(r"\bh+m+\b", str(says(wire)), re.I), says(wire)
    finally:
        await voice.close()


def test_f15_no_acknowledgement_or_prompt_hums() -> None:
    assert not [a for a in ACKS if re.match(r"(?i)h+m+|m+\b", a)]
    for prompt in ("advisor", "advisor_home", "advisor_style"):
        assert '"Hm"' in (PROMPTS_DIR / f"{prompt}.md").read_text(encoding="utf-8"), prompt


# --- F16: quiet piano while the team works ----------------------------------------------------------------------------
ROOT = Path(__file__).resolve().parents[2]
PIANO = ROOT / "frontend" / "public" / "audio" / "piano-loop.wav"


def _piano_frames(volume: float) -> Any:
    """The loop as the microphone hears it with no echo cancelling at all, at the volume the app plays it."""
    with wave.open(str(PIANO), "rb") as f:
        assert (f.getnchannels(), f.getframerate(), f.getsampwidth()) == (1, 16000, 2)
        return np.frombuffer(f.readframes(f.getnframes()), dtype="<i2").astype(np.float32) / 32768 * volume


def _piano_volume() -> float:
    source = (ROOT / "frontend" / "src" / "lib" / "piano.ts").read_text(encoding="utf-8")
    found = re.search(r"PIANO_VOLUME = ([\d.]+)", source)
    assert found is not None
    return float(found.group(1))


@pytest.mark.parametrize(
    ("said", "wanted"),
    [
        ("No music", "off"),
        ("No music, please.", "off"),
        ("Turn off the music.", "off"),
        ("Meera, can you turn the music off?", "off"),
        ("Stop the music", "off"),
        ("Stop playing the piano please", "off"),
        ("I don't want any music", "off"),
        ("Play the music again", "on"),
        ("Turn the music back on.", "on"),
        ("Should we stop the music lessons?", ""),
        ("There is no music shop in Dubai", ""),
        ("Stop", ""),
        ("No", ""),
    ],
)
def test_f16_the_words_that_turn_it_off_and_on(said: str, wanted: str) -> None:
    assert music_request(said) == wanted


def test_f16_how_long_the_team_is_expected_to_need() -> None:
    seen: deque[float] = deque()
    wait = TeamWait(seen)
    assert wait.left(["a", "b"], 0.0) == TYPICAL_S  # nothing seen yet
    assert wait.left(["b"], 3.0) == 3.0 and list(seen) == [3.0]  # "a" took 3 s, so "b" is about done
    assert TeamWait(seen).left(["c"], 10.0) == 3.0  # agents are quick here: no music
    long = TeamWait(seen)
    long.left(["d"], 0.0)
    assert long.left(["d"], 9.0) == 9.0  # already longer than usual: expected to last about as long again
    assert long.left([], 10.0) == 0.0  # the answer is being written


async def _long_work(finance: Any, seconds: float, expected: float = 20.0) -> tuple[Any, Any, Any]:
    """An agreed team at work for `seconds`, in the room."""
    voice, wire, manager, _voices = golden(finance)
    slow(manager, "Market Scout", seconds)
    await voice.start()
    await asyncio.sleep(0.05)
    await say(voice, "Should we open an office in Dubai?")
    await said_after(wire, 0, lambda t: t.endswith(DEEPER), 15)
    await say(voice, "Yes")
    await said_after(wire, 0, lambda t: t.endswith("Anyone else, or fewer?"), 15)
    manager.team_seconds.append(expected)  # what an agent's work took last time
    await say(voice, "That's fine")
    await said_after(wire, 0, lambda t: t.startswith("Our objective:"), 15)
    await voice.control({"type": "hush"})  # the long opening is not what is tested
    return voice, wire, manager


def _order(wire: Any) -> list[str]:
    """What was heard and played, in order: her lines, "on" and "off"."""
    out = []
    for m in wire.messages:
        if isinstance(m, dict) and m.get("type") in ("say", "music"):
            out.append(m["text"] if m["type"] == "say" else ("on" if m["on"] else "off"))
    return out


async def test_f16_the_piano_by_itself_until_someone_speaks_or_the_answer_is_ready(finance: Any) -> None:
    voice, wire, manager = await _long_work(finance, 9.0)
    try:
        await wait_for(lambda: voice.music_on, 8)
        order = _order(wire)
        # B4-fix3 F27 (changed on purpose): the wait of about 10 s has the piano by itself, without a line about it
        assert order[-1] == "on" and not [x for x in order if x.endswith(MUSIC_LINE)], order
        assert not voice.speaking()
        # the owner starts to speak: it stops before anything is understood
        await voice.control({"type": "ptt_start"})
        assert not voice.music_on and _order(wire)[-1] == "off"
        await asyncio.sleep(1.5)
        assert not voice.music_on, "music while the microphone listens to the owner"
        await voice.control({"type": "ptt_end"})
        # still a long wait: it plays on, with no second line; it ends with the team's work, before the first word
        await wait_for(lambda: voice.music_on, 8)
        await wait_for(lambda: manager._running(manager.sessions[voice.session_id]) is None, 12)
        await wait_for(lambda: not voice.music_on, 2)
        await settled(wire, voice)
        order = _order(wire)
        assert not [x for x in order if x.endswith(MUSIC_LINE)] and not voice.music_on, order
        playing = False
        for one in order:
            assert not (playing and one not in ("on", "off")), order  # nobody speaks over it
            playing = one == "on" or (playing and one != "off")
    finally:
        await voice.close()


async def test_f16_no_music_stops_it_and_is_remembered(finance: Any) -> None:
    voice, wire, manager = await _long_work(finance, 9.0)
    try:
        await wait_for(lambda: voice.music_on, 8)
        await say(voice, "No music")
        await wait_for(lambda: MUSIC_OFF in _order(wire), 5)
        assert manager.profiles.load().music is False
        at = len(_order(wire))
        await settled(wire, voice)
        assert "on" not in _order(wire)[at:]
        assert manager.sessions[voice.session_id].floor.in_meeting  # neither "stop" nor a "no" to a question
        await say(voice, "Play the music again")
        await wait_for(lambda: manager.profiles.load().music is True, 5)
    finally:
        await voice.close()


async def test_f16_a_short_wait_has_no_music(finance: Any) -> None:
    voice, wire, _manager, _voices = await at_the_table(finance)
    try:
        assert not [x for x in _order(wire) if x == "on" or x.endswith(MUSIC_LINE)], _order(wire)
    finally:
        await voice.close()


async def test_f16_the_piano_alone_never_starts_a_turn(finance: Any) -> None:
    """All of the loop into an open microphone, at the app's volume and with no echo cancelling: nothing is heard, and
    the owner's own voice still is."""
    voice, wire, _manager, _voices = golden(finance, mode="duplex")
    voice.vad = EnergyVAD()
    await voice.start()
    try:
        voice.music_on = True
        piano = _piano_frames(_piano_volume())
        for at in range(0, piano.size - 512, 512):
            await voice.audio(float_to_pcm16(piano[at : at + 512]))
        assert voice.music_on and not wire.of("vad") and not wire.of("transcript") and not wire.of("turn")
        loud = 0.1 * np.sin(2 * np.pi * 220 * np.arange(16000) / 16000).astype(np.float32)
        for at in range(0, 8192, 512):
            await voice.audio(float_to_pcm16(loud[at : at + 512]))
        assert not voice.music_on and wire.of("vad")
    finally:
        await voice.close()


def test_f16_the_loop_is_made_by_the_script_in_this_repo_and_its_source_is_recorded() -> None:
    made = script("make_piano_loop").loop()
    kept = _piano_frames(1.0)
    assert made.size == kept.size and float(np.max(np.abs(made - kept))) < 0.001
    assert abs(float(kept[0] - kept[-1])) < 0.01  # no seam
    record = (PIANO.parent / "README.md").read_text(encoding="utf-8")
    assert "piano-loop.wav" in record and "make_piano_loop.py" in record and "icence" in record


def test_f16_the_switch_in_settings(tmp_path: Path) -> None:
    store = ProfileStore(tmp_path)
    app = create_app(Settings(_env_file=None, data_dir=str(tmp_path / "data"), vault_dir=str(tmp_path / "vault")))
    app.state.voice = SimpleNamespace(meeting=SimpleNamespace(profiles=store))
    client = TestClient(app)
    assert client.get("/api/profile").json()["music"] is True
    assert client.put("/api/profile", json={"music": False}).json()["music"] is False
    assert store.load().music is False and client.put("/api/profile", json={"say_as": ""}).json()["music"] is False
