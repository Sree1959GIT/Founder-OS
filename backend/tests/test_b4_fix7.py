"""B4-fix7: the founder's re-test of 2 January on his own model (F50, F52, F53, F28, D1). F51 is in
`test_meeting_replay.py` (his sentences in his order) and `test_replay_script.py` (the replay tool, a slow planner)."""

from __future__ import annotations

import asyncio
import re
import time
from pathlib import Path
from typing import Any

import pytest

from tests.test_meeting_replay import CFO
from tests.test_meeting_replay import finance as finance_fixture
from tests.test_meeting_replay import replay as replay_fixture

finance, replay = finance_fixture, replay_fixture


# --- F52: one discussion, one place on Home ---------------------------------------------------------------------------
def _store(folder: Path | None, *threads: tuple[str, str, str]) -> Any:
    """`threads`: (title, status, the day it was last changed)."""
    from app.conversation.threads import MeetingRef, ThreadStore

    store = ThreadStore(folder)
    for i, (title, status, day) in enumerate(threads):
        thread = store.create(f"{title}?", ["financial_analyst"])
        thread.title, thread.status = title, status
        thread.updated = thread.created = f"{day}T09:00:00+00:00"
        thread.meetings = [MeetingRef(run_id=f"run_{i}", ended="kept")]
        thread.of("financial_analyst").add("found", f"Finding {i}", day)
        store.save(thread, touch=False, retitle=True)
    return store


def test_f52_his_home_of_2_january_shows_each_discussion_once(tmp_path: Path) -> None:
    from app.conversation.threads import ThreadStore

    _store(
        tmp_path,
        ("Hire a part-time CFO", "kept", "2026-12-31"),
        ("Hire a part time CFO", "kept", "2027-01-01"),
        ("Hire a CFO (2)", "kept", "2026-12-30"),
        ("Dubai office (3)", "open", "2026-12-29"),
        ("Raise prices by 10%", "decided", "2026-12-28"),
    )
    store = ThreadStore(tmp_path)  # the app starts again
    store.merge_twins()
    titles = ["Hire a part time CFO", "Hire a CFO", "Dubai office", "Raise prices by 10%"]
    assert [t.title for t in store.all()] == titles
    cfo = store.all()[0]
    assert [m.run_id for m in cfo.meetings] == ["run_0", "run_1"]  # nothing of the older one is lost
    assert [e.text for e in cfo.of("financial_analyst").found] == ["Finding 0", "Finding 1"]
    assert cfo.updated.startswith("2027-01-01") and cfo.created.startswith("2026-12-31")
    assert len(list((tmp_path / "merged").glob("thr_*.json"))) == 1  # set aside, never deleted
    again = ThreadStore(tmp_path)
    assert again.merge_twins() == [] and [t.title for t in again.all()] == titles


def test_f52_two_decisions_stay_two() -> None:
    store = _store(
        None,
        ("Hire a CFO", "kept", "2026-12-31"),
        ("Hire a part-time CFO", "kept", "2026-12-30"),
        ("Dubai office", "kept", "2026-12-29"),
        ("Dubai office (before March)", "kept", "2026-12-28"),
        ("Move from London to Dubai", "kept", "2026-12-27"),
        ("Move from Dubai to London", "kept", "2026-12-26"),
    )
    assert store.merge_twins() == [] and len(store.all()) == 6


@pytest.mark.parametrize(
    "question",
    [
        "Should we hire a part time CFO?",
        "Should we hire a part-time CFO?",
        "Hiring a part-time CFO?",
        "Should we hire a parttime CFO?",
        "Should we hire part-time CFOs?",
    ],
)
@pytest.mark.parametrize("status", ["open", "kept", "proposed", "dropped"])
def test_f52_a_near_identical_title_is_the_same_discussion(question: str, status: str) -> None:
    store = _store(None, ("Hire a part-time CFO", status, "2026-12-31"))
    twin = store.open_twin(question)
    assert twin is not None and twin.title == "Hire a part-time CFO"


@pytest.mark.asyncio
async def test_f52_keep_open_and_continue_come_back_to_the_same_discussion(replay: Any) -> None:
    """Kept with the team's findings, continued in other words, kept again, asked again: one discussion all along."""
    await replay.say(*CFO)
    cfo = await replay.opened()
    await replay.say("Close the meeting", "Keep it open for later")
    for words in ("Continue the part time CFO discussion", "Let's continue hiring a part-time CFO"):
        lines = await replay.say(words)
        assert lines[0][1].startswith(("Back to Hire a part-time CFO", "Welcome back.")), (words, lines)
        assert replay.meeting == cfo, (words, lines)
        await replay.say("Close the meeting", "Keep it open for later")
        assert sorted(replay.titles()) == ["Dubai office (3)", "Hire a part-time CFO"], words


@pytest.mark.asyncio
async def test_f52_one_kept_before_any_team_is_picked_up_by_name(replay: Any) -> None:
    from app.conversation.threads import MeetingRef

    thread = replay.manager.threads.create("Should we hire a part-time CFO?")
    thread.status, thread.later = "kept", True
    replay.manager.threads.save(thread)
    lines = await replay.say("Continue the part-time CFO discussion")
    said = " ".join(t for _w, t in lines)
    assert "Back to Hire a part-time CFO: nothing is decided yet." in said and "So the question" not in said, lines
    await replay.say("Yes", "That's fine")
    run = await replay.opened()
    assert replay.state.thread_id == thread.id and thread.meetings == [MeetingRef(run_id=run, on=thread.meetings[0].on)]
    assert sorted(replay.titles()) == ["Dubai office (3)", "Hire a part-time CFO"]


# --- F50: the start-order banner --------------------------------------------------------------------------------------
class _Server:
    """Strata as the watch sees it: what it lists, and what the short test prompt gets."""

    model, base_url = "qwen4-8b", "http://127.0.0.1:9/v1"

    def __init__(self) -> None:
        self.lists: list[str] = []
        self.loaded = True

    async def models(self) -> list[str]:
        return self.lists

    async def probe(self, _prompt: str) -> float | None:
        from app.llm.base import LLMError

        if not self.loaded:
            raise LLMError("the server answered 400: no model is loaded")
        return 0.4

    async def listening(self) -> bool:
        return True


@pytest.mark.asyncio
@pytest.mark.parametrize("lists_what_it_has", [False, True])
async def test_f50_no_warning_when_the_model_was_loaded_after_founderos(lists_what_it_has: bool) -> None:
    """2 Jan: Strata's window was open, no model loaded; Qwen4 was loaded once the voice models were there."""
    from app.llm.local_health import LocalModelHealth, LocalState

    health, server, voice = LocalModelHealth(), _Server(), {"loaded": False}
    health.voice_loaded = lambda: voice["loaded"]
    server.loaded, server.lists = False, [server.model] if lists_what_it_has else []
    for _ in range(3):
        await health.step(server)
    voice["loaded"] = True
    await health.step(server)
    server.loaded, server.lists = True, [server.model]
    await health.step(server)
    assert health.state is LocalState.READY and not health.before_voice


@pytest.mark.asyncio
async def test_f50_the_warning_when_the_model_was_there_first() -> None:
    from app.llm.local_health import LocalModelHealth, LocalState

    health, server = LocalModelHealth(), _Server()
    health.voice_loaded, server.lists = (lambda: False), [server.model]
    await health.step(server)
    health.voice_loaded = lambda: True
    assert health.state is LocalState.READY and health.before_voice


def test_f50_the_launcher_says_the_same(monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.test_b4a_strata import load, on_strata

    start, preflight = load("start_strata"), load("preflight")
    status = {"enabled": True, "load_ms": 1200}

    def strata(models: list[str]) -> Any:
        listed = {"data": [{"id": m} for m in models]}
        return lambda url: listed if url.endswith("/models") else status

    settings = on_strata()
    lines = start.run(settings, get=strata([]), sleep=lambda _s: None, launch=lambda _c: None)
    assert not any("[WARN]" in x for x in lines) and f"Now load {settings.local_llm_model} in Strata." in lines
    assert "already running" in start.run(settings, get=strata([settings.local_llm_model]))[0]
    monkeypatch.setattr(preflight, "_script", lambda _name: start)
    monkeypatch.setattr(start, "running_models", lambda _s: [])
    assert "no model loaded" in preflight.check_strata(settings)[0] and len(preflight.check_strata(settings)) == 1


# --- D1: never more than 3 s of silence after the first question ------------------------------------------------------
class Ear:
    """When there was a voice or the piano, by the session's own clock."""

    def __init__(self, replay: Any) -> None:
        from app.voice.audio import OUT_RATE

        self.sounds: list[list[float]] = []
        self.began, self.until = time.perf_counter(), 0.0
        send = replay.session.send

        async def heard(message: Any) -> None:
            now = time.perf_counter()
            if isinstance(message, bytes):
                start = max(now, self.until)
                self.until = start + len(message) / 2 / OUT_RATE
                self.sounds.append([start, self.until])
            elif message.get("type") == "music":
                if message["on"]:
                    self.sounds.append([now, float("inf")])
                else:
                    self.sounds[-1][1] = min(self.sounds[-1][1], now)
            await send(message)

        replay.session.send = heard

    def longest_gap(self, until: float) -> float:
        quiet_from, longest = self.began, 0.0
        for start, end in sorted([*self.sounds, [until, until]]):
            longest, quiet_from = max(longest, min(start, until) - quiet_from), max(quiet_from, end)
        return longest


async def _answered(replay: Any, words: str) -> list[tuple[str, str]]:
    """Every line up to the first that is an answer, however long it takes."""
    from app.conversation.floor_back import is_waiting_line
    from tests.test_meeting_golden import says
    from tests.test_voice_round2 import wait_for

    at = len(says(replay.wire))
    await replay.session.control({"type": "text", "text": words})
    await wait_for(lambda: any(not is_waiting_line(t) for _w, t in says(replay.wire)[at:]), 30)
    return says(replay.wire)[at:]


async def _everything_is_slow(replay: Any, model_s: float) -> None:
    from tests.test_b4_fix5 import everything_is_busy

    replay.session.config.floor_back_s = 1.8
    await everything_is_busy(replay, model_s)
    replay.session.tts.inner.ms_per_word = 300.0  # as fast as a voice speaks
    replay.session.tts._kept.clear()
    replay.session.tts.inner.delay_s = 0.0
    await replay.session._keep_holding_lines()
    replay.session.tts.inner.delay_s = 0.8


@pytest.mark.asyncio
async def test_d1_a_long_wait_on_home_never_falls_silent(replay: Any) -> None:
    """No piano plays on Home (F28): after the long waiting line she says that she is still at it, and how."""
    from app.conversation.floor_back import is_long_hold, is_still_line, is_waiting_line

    await _everything_is_slow(replay, 9.0)
    ear = Ear(replay)
    lines = await _answered(replay, "Should we hire a part-time CFO?")
    answer = next(t for _w, t in lines if not is_waiting_line(t))
    assert is_long_hold(lines[0][1]) and "part-time CFO" in answer, lines
    still = [t for _w, t in lines if is_still_line(t)]
    assert still and len([t for _w, t in lines if is_waiting_line(t)]) == 1 + len(still), lines
    assert ear.longest_gap(ear.sounds[-1][0]) <= 3.0, (ear.longest_gap(ear.sounds[-1][0]), lines)


@pytest.mark.asyncio
async def test_d1_her_offer_and_the_wait_for_the_plan(replay: Any) -> None:
    """2 Jan: 4.6 s between "So the question is …" and "Want a deeper look?"; and his yes before the plan is made."""
    from tests.test_meeting_golden import says
    from tests.test_voice_round2 import wait_for

    await _everything_is_slow(replay, 0.1)
    replay.manager.orchestrator.dev_plan_s = 14.0
    ear = Ear(replay)
    lines = await replay.say("Should we hire a part-time CFO?")
    assert "deeper look?" in lines[-1][1], lines
    assert ear.longest_gap(ear.sounds[-1][0]) <= 3.0
    ear.began, ear.sounds = time.perf_counter(), []
    at = len(says(replay.wire))
    await replay.session.control({"type": "text", "text": "Yes"})
    await wait_for(lambda: any("Anyone else" in t for _w, t in says(replay.wire)[at:]), 25)
    assert ear.longest_gap(ear.sounds[-1][0]) <= 3.0, (ear.longest_gap(ear.sounds[-1][0]), says(replay.wire)[at:])


@pytest.mark.asyncio
async def test_d1_the_first_question_right_after_the_start_gets_the_long_line(replay: Any) -> None:
    """Her lines are being made when he asks, and the voice is slow: a long one plays, and the log says which."""
    from loguru import logger

    from app.conversation.floor_back import is_long_hold
    from app.voice.tts import CachedTTS, FakeTTS
    from tests.test_b4_fix5 import first_sound

    log: list[str] = []
    sink = logger.add(lambda m: log.append(str(m)), format="{message}")
    try:
        replay.session.config.floor_back_s, replay.manager.hold_s = 1.8, 1.0
        replay.session.tts = CachedTTS(FakeTTS(delay_s=0.5))
        router = replay.manager.router
        understand = router.understand

        async def slowly(*args: Any, **kwargs: Any) -> Any:
            await asyncio.sleep(4)
            return await understand(*args, **kwargs)

        router.understand = slowly
        making = asyncio.create_task(replay.session._keep_holding_lines())
        took, lines = await first_sound(replay, "Should we hire a part-time CFO?")
        making.cancel()
    finally:
        logger.remove(sink)
    assert is_long_hold(lines[0][1]) and took < 2.0, (took, lines)
    assert any("Waiting line" in x and "s long" in x and lines[0][1] in x for x in log), log[-10:]


# --- F28: every path that could play the piano on the way to the boardroom --------------------------------------------
PIANO = ("waiting for her answer", "waiting in the meeting", "waiting for the team")


def _events(replay: Any, mark: int) -> list[tuple[str, str]]:
    """("say", her words) and ("piano", why), in the order the screen got them."""
    return [
        ("say", str(m["text"])) if m["type"] == "say" else ("piano", str(m["reason"]))
        for m in replay.wire.messages[mark:]
        if isinstance(m, dict) and (m.get("type") == "say" or (m.get("type") == "music" and m["on"]))
    ]


def test_f28_these_are_all_the_places_that_start_the_piano() -> None:
    """A new one must be added to the tests below."""
    source = (Path(__file__).resolve().parents[1] / "app" / "voice" / "session.py").read_text(encoding="utf-8")
    found = re.findall(r'_music\(\s*True,\s*f?"([^"{,]+)', source)
    assert sorted(found) == sorted(PIANO), found


@pytest.mark.asyncio
@pytest.mark.parametrize("way", ["the team is agreed", "the card on Home", "take me there", "already in the room"])
async def test_f28_no_piano_on_any_way_into_the_boardroom(
    replay: Any, way: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2 Jan, for the third time. Every starter of the piano asks at every moment of the way in, with a model that
    takes long to put each line in her words: none gets through before the introductions are over."""
    from tests.test_b4_fix6 import SlowWords
    from tests.test_voice_round2 import wait_for

    session = replay.session
    session.config.floor_back_s, session.config.wait_music_s = 1.8, 0.3
    if way in ("the team is agreed", "already in the room"):
        await replay.say(*CFO[:2])
        words: dict[str, Any] = {"type": "text", "text": "That's fine"}
        if way == "already in the room":  # he looks at the boardroom already
            session.place = "boardroom"
    elif way == "the card on Home":
        words = {"type": "open_thread", "id": replay.manager.threads.all()[0].id}
    else:
        await replay.say(*CFO)
        await replay.opened()
        await replay.press({"type": "left_boardroom"})
        words = {"type": "text", "text": "Take me to the boardroom"}
    monkeypatch.setattr(replay.manager, "speech", SlowWords())
    mark = len(replay.wire.messages)

    async def every_starter() -> None:
        while True:
            for why in PIANO:
                await session._music(True, why)
            await asyncio.sleep(0.02)

    asking = asyncio.create_task(every_starter())
    try:
        await session.control(words)
        await wait_for(lambda: any(kind == "say" for kind, _ in _events(replay, mark)), 20)
        await asyncio.sleep(1.0)  # the line is being heard, and what follows it is being made
        team = way in ("the team is agreed", "already in the room")
        if team:
            await wait_for(lambda: any("Our objective" in t for _k, t in _events(replay, mark)), 40)
    finally:
        asking.cancel()
    events = _events(replay, mark)
    first = next(i for i, (kind, _t) in enumerate(events) if kind == "say")
    if team:
        if way == "already in the room":  # (while his "That's fine" is worked out, he waits in the room)
            events, first = events[first:], 0
        first = next(i for i, (_k, t) in enumerate(events) if "Our objective" in t)
        assert any("bring in the team" in t for _k, t in events[:first]), events
    assert not [e for e in events[: first + 1] if e[0] == "piano"], events


@pytest.mark.asyncio
async def test_f28_the_piano_still_plays_while_the_team_works(replay: Any) -> None:
    await replay.say(*CFO)
    await replay.opened()
    replay.session._arriving_in_room = ""
    replay.session.config.floor_back_s = 1.8
    assert replay.session.place == "boardroom" and not replay.session._intro_playing()
    await replay.session._music(True, PIANO[2])
    assert replay.session.music_on


@pytest.mark.parametrize("seed", [61, 71, 81, 87, 95, 121, 135])
def test_f28_a_discussion_picked_up_has_its_piano_at_his_next_question(
    seed: int, finance: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Found by the meeting-flow checker: after "Back to …" nobody is introduced, and the piano held back for the way
    in stayed away while he waited for his next answer: more than 3 s of silence."""
    from tests.meeting_flow import play

    ear = play(seed, finance, tmp_path / "threads", monkeypatch)
    assert not ear.faults, "\n".join(ear.faults[:3])


def test_f28_the_replay_keeps_the_meeting_that_has_just_opened() -> None:
    """Its "music at the wrong moment" of 2 Jan: the turn that opened the meeting reports after it ("open_meeting" still
    empty), and the replay took him to be on Home while the team worked to the piano."""
    import json

    from tests.test_replay_script import replay as tool

    player = tool.Player("http://none", 0.1)

    def take(**message: Any) -> None:
        player.take(json.dumps(message))

    player.awaits = True
    take(type="heard", id="vt_1")
    take(type="music", on=True)
    assert player.music_on_home  # no meeting at all: on Home it is wrong
    player.music_on_home = False
    take(type="music", on=False)
    take(type="meeting", run_id="run_1")
    take(type="turn", outcome={"go_to": "boardroom"})
    take(type="music", on=True)
    assert player.meeting == "run_1" and not player.music_on_home
    take(type="turn", outcome={"meeting": "kept"})
    assert player.meeting is None


@pytest.mark.asyncio
async def test_f51_the_team_comes_next_is_never_said_after_the_team_was_named(replay: Any) -> None:
    """He talks over "I'll put the right people together …": cut lines come again later, this one never once the team
    is there (found by the older test "What is your name?": she spoke after Leo's answer)."""
    from app.conversation.manager import TEAM_COMING
    from app.voice.session import _Say

    await replay.say(*CFO)
    await replay.opened()
    session = replay.session
    earlier = session.current_turn
    await replay.say("George, can we afford it?")
    for line in TEAM_COMING:
        late = _Say("conversation", line, None, earlier, session.epoch, True)
        assert session.current_turn is not earlier and session._stale(late), line


@pytest.mark.asyncio
@pytest.mark.parametrize("who", ["Market Scout", "George"])
async def test_f51_her_offer_never_lands_on_the_agent_he_went_to(finance: Any, who: str) -> None:
    """CI, 2 Jan: he asks his question and at once for Leo; her offer, now made without waiting for the plan, was said
    after Leo's "Market Scout here." It comes back when he is back with her."""
    from app.conversation.manager import DEEPER, DEEPER_AGAIN, RETURN_TO_PROPOSAL
    from tests.test_meeting_golden import golden, said_after, say, says, texts

    session, wire, _manager, _voices = golden(finance, "always")
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await say(session, "Can we open dubai office?")
        await say(session, f"Can I speak to {who}?")
        await said_after(wire, 0, lambda t: " here. " in t, 15)
        await asyncio.sleep(1.0)
        lines = says(wire)
        opened = next(i for i, (_w, t) in enumerate(lines) if " here. " in t)
        assert not [t for w, t in lines[opened:] if w == "advisor"], lines
        mark = len(lines)
        await say(session, "Back to the Advisor")
        await said_after(wire, mark, lambda t: t.endswith((RETURN_TO_PROPOSAL, DEEPER, DEEPER_AGAIN)), 15)
        assert not [t for t in texts(wire)[:mark] if t.endswith((DEEPER, DEEPER_AGAIN))]
    finally:
        await session.close()


# --- F53: one waiting line; Leo joins this meeting --------------------------------------------------------------------
@pytest.mark.asyncio
async def test_f53_one_waiting_line_for_a_question_to_the_market(replay: Any) -> None:
    from app.conversation.floor_back import is_waiting_line

    await replay.say(*CFO)
    run = await replay.opened()
    lines = await replay.say("I want to speak to Market Scout with others present")
    assert replay.meeting == run and any("Market Scout" in t or "Leo" in t for _w, t in lines), lines
    assert "market_scout" in replay.state.floor.seats() and len(replay.state.floor.seats()) >= 3
    await _everything_is_slow(replay, 5.0)
    lines = await _answered(replay, "What do we know about the market?")
    waiting = [t for _w, t in lines if is_waiting_line(t)]
    assert len(waiting) <= 1 and replay.meeting == run, lines
    assert any(w == "market_scout" and not is_waiting_line(t) for w, t in lines), lines


@pytest.mark.asyncio
async def test_f53_market_scout_with_others_joins_the_team_that_is_only_proposed(replay: Any) -> None:
    """No meeting is open yet: the team comes, and Leo with it; never Leo alone with the decision on hold."""
    await replay.say(*CFO[:2])
    await replay.say("I want to speak to Market Scout with others present")
    await replay.opened()
    assert "market_scout" in replay.state.floor.seats() and len(replay.state.floor.seats()) >= 3


def test_f53_an_agents_own_wait_is_not_a_second_one(finance: Any) -> None:
    """The model's answer may begin with one of its own ("Give me a moment."): he has had his."""
    from tests.test_b4b import _home

    manager, session = _home(finance)
    said = ["Let me check that. We have no market data yet."]
    assert manager.new_answer(session.id, "market_scout", "What do we know about the market?", said) == [
        "We have no market data yet."
    ]


# --- her line when the floor is empty ---------------------------------------------------------------------------------
def test_she_hands_the_floor_back_clearly() -> None:
    from app.conversation.floor_back import floor_line, hands_over, is_floor_line

    assert floor_line(0, "George", name="Sreedhar") == "Thanks, George. Over to you, Sreedhar."
    assert floor_line(0, "", name="Sreedhar") == "Over to you, Sreedhar."
    for at in range(3):
        for who in ("George", ""):
            for name in ("Sreedhar", ""):
                line = floor_line(at, who, name=name)
                assert is_floor_line(line) and hands_over(line), line  # the quiet after it is his
        assert floor_line(at, "George") != floor_line(at + 1, "George")
    assert not is_floor_line("We can afford it from March. Back to you, Sreedhar.")
