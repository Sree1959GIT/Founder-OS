"""M7g-1, "the meeting comes alive" (founder brief `docs/design/M7G_BRIEF.md`). Fake STT and TTS only.

Name and pronunciation (item 1), the opening (2), one-by-one intros (3), a voice per agent (4), Join in, skipping a
line and the two kinds of stop (5).
"""

from __future__ import annotations

import io
import json
import wave
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.agents.registry import REGISTRY
from app.config import Settings
from app.engine.calibration import CalibrationStore
from app.engine.duckdb_engine import FinanceDB
from app.engine.metrics import MetricsEngine
from app.engine.scenario import ScenarioEngine
from app.main import create_app
from app.profile import Profile, ProfileStore
from app.voice import meeting as meeting_lines
from app.voice.cast import FILE, HOST_VOICE, load_cast
from app.voice.meeting import (
    ASK_NAME,
    ASK_SAY_AS,
    HUSH,
    JOIN_IN,
    MEET_TEAM,
    STOP_WORK,
    Meeting,
    opening,
    parse_name,
    part_of_day,
)
from app.voice.session import ROSTER
from app.voice.tts import CachedTTS, FakeTTS
from tests.test_specialists import slow_provider
from tests.test_voice import make
from tests.test_voice_round2 import wait_for

SREEDHAR = Profile(first_name="Sreedhar", say_as="Shreedhar")


@pytest.fixture
def finance(loaded_db: FinanceDB, tmp_path: Path) -> Any:
    return SimpleNamespace(
        db=loaded_db,
        metrics=MetricsEngine(loaded_db),
        scenario=ScenarioEngine(loaded_db),
        calibration=CalibrationStore(tmp_path / "cal"),
    )


def meeting(profile: Profile | None = None) -> Meeting:
    store = ProfileStore()
    if profile is not None:
        store.save(profile)
    return Meeting(store)


def with_meeting(finance: Any, m: Meeting, script: list[str] | None = None, **options: Any) -> tuple[Any, ...]:
    options.setdefault("intros", True)
    session, wire, stt, tts, manager = make(finance, script or [], **options)
    session.meeting = m
    return session, wire, stt, tts, manager


def said(wire: Any) -> list[str]:
    return [m["text"] for m in wire.of("say")]


# --- lines and patterns ------------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("hour", "part"),
    [(6, "morning"), (11, "morning"), (12, "afternoon"), (16, "afternoon"), (17, "evening"), (2, "evening")],
)
def test_part_of_day(hour: int, part: str) -> None:
    assert part_of_day(hour) == part


def test_the_opening_uses_the_spelling_on_screen_and_say_it_as_in_speech() -> None:
    line = opening(SREEDHAR, 14)
    assert line.text == (
        "Good afternoon, Sreedhar. Would you like to meet the team, or shall we get started on a decision?"
    )
    assert line.said.startswith("Good afternoon, Shreedhar.")
    assert line.text.count("Sreedhar") == 1  # the name at most once per turn
    assert opening(Profile(), 9).text.startswith("Good morning. Would you like")


@pytest.mark.parametrize(
    ("text", "name"),
    [
        ("Sreedhar.", "Sreedhar"),
        ("Call me sreedhar", "Sreedhar"),
        ("My name is Anna Maria.", "Anna Maria"),
        ("It's Jo", "Jo"),
    ],
)
def test_a_name_is_read_from_the_answer(text: str, name: str) -> None:
    assert parse_name(text) == name


@pytest.mark.parametrize("text", ["What is our runway and burn this month?", "123", ""])
def test_a_question_is_not_a_name(text: str) -> None:
    assert parse_name(text) == ""


@pytest.mark.parametrize("text", ["stop", "quiet", "be quiet", "stop talking", "ok stop", "shh"])
def test_a_bare_stop_is_speech_only(text: str) -> None:
    assert HUSH.match(text) and not STOP_WORK.match(text)


@pytest.mark.parametrize("text", ["stop the team", "cancel", "cancel it", "please stop the work"])
def test_stop_the_team_and_cancel_stop_the_work(text: str) -> None:
    assert STOP_WORK.match(text) and not HUSH.match(text)


@pytest.mark.parametrize("text", ["i have a point", "can i add something", "excuse me", "one moment"])
def test_the_join_in_phrases(text: str) -> None:
    assert JOIN_IN.match(text)


def test_meet_the_team_phrases() -> None:
    assert MEET_TEAM.match("meet the team") and MEET_TEAM.match("yes meet the team again")
    assert MEET_TEAM.match("i'd like to meet the team")
    assert not MEET_TEAM.match("should we expand the team")


# --- a voice per agent (item 4) ----------------------------------------------------------------------------------
def test_every_agent_has_its_own_voice_from_the_data_file() -> None:
    data = json.loads(FILE.read_text(encoding="utf-8"))
    cast = load_cast()
    assert cast.voice("advisor") == HOST_VOICE == "af_heart"
    for agent in REGISTRY:
        assert agent in data, f"{agent} has no voice in voices.json"
    seat_voices = [cast.voice(a) for a in REGISTRY if a not in ("planner", "verifier")]
    assert len(set(seat_voices)) == len(seat_voices)  # clearly different: no two seats share a voice
    prefixes = {v[:2] for v in seat_voices}
    assert {"af", "am", "bf", "bm"} <= prefixes  # female and male, US and UK
    assert cast.voice("someone_new") == "af_heart"  # unknown: the Advisor's voice


def test_the_voice_cache_keeps_each_voice_apart() -> None:
    inner = FakeTTS()
    cached = CachedTTS(inner)
    cached.synthesize("Hello.", "bm_george")
    cached.synthesize("Hello.", "af_bella")
    cached.synthesize("Hello.", "bm_george")
    assert inner.voices == ["bm_george", "af_bella"]


# --- name and opening (items 1, 2) -------------------------------------------------------------------------------
async def test_no_name_stored_the_advisor_asks_once_and_remembers(finance: Any) -> None:
    m = meeting()
    session, wire, _stt, tts, _manager = with_meeting(finance, m)
    await session.start()
    await session.control({"type": "greet", "hour": 14})
    await wait_for(lambda: ASK_NAME in said(wire))
    assert m.profiles.load().asked
    await session.control({"type": "text", "text": "Call me Sreedhar."})
    await wait_for(lambda: "Did I say it right, Sreedhar?" in said(wire))
    assert m.profiles.load().first_name == "Sreedhar"
    await session.control({"type": "text", "text": "No."})
    await wait_for(lambda: ASK_SAY_AS in said(wire))
    await session.control({"type": "text", "text": "Shreedhar"})
    # Text keeps the spelling; the voice says it as said.
    await wait_for(lambda: said(wire).count("Did I say it right, Sreedhar?") == 2)
    await wait_for(lambda: "Did I say it right, Shreedhar?" in tts.spoken)
    assert m.profiles.load().say_as == "Shreedhar"
    await session.control({"type": "text", "text": "Yes."})
    await wait_for(lambda: any(t.startswith("Thank you, Sreedhar.") for t in said(wire)))
    assert wire.of("turn") == []  # none of the naming reached the lane: no team started
    await session.close()
    # A new connection, and the opening has the name; the question is never asked again.
    session2, wire2, _stt2, tts2, _m2 = with_meeting(finance, m)
    await session2.start()
    await session2.control({"type": "greet", "hour": 9})
    await wait_for(lambda: bool(said(wire2)))
    assert said(wire2)[0].startswith("Good morning, Sreedhar. Would you like to meet the team")
    await wait_for(lambda: any("Shreedhar" in s for s in tts2.spoken))
    await session2.close()


async def test_the_opening_is_said_once_per_conversation(finance: Any) -> None:
    m = meeting(SREEDHAR)
    session, wire, *_ = with_meeting(finance, m)
    await session.start()
    await session.control({"type": "greet", "hour": 15})
    await session.control({"type": "greet", "hour": 15})
    await wait_for(lambda: bool(said(wire)))
    await session.close()
    assert [s for s in said(wire) if s.startswith("Good afternoon")] == [opening(SREEDHAR, 15).text]


async def test_a_question_instead_of_a_name_is_answered_as_a_question(finance: Any) -> None:
    m = meeting()
    session, wire, *_ = with_meeting(finance, m)
    await session.start()
    await session.control({"type": "greet", "hour": 10})
    await wait_for(lambda: ASK_NAME in said(wire))
    await session.control({"type": "text", "text": "What is our runway right now?"})
    await wait_for(lambda: bool(wire.of("turn")))
    assert m.profiles.load().first_name == ""
    await session.close()


# --- intros and voices (items 3, 4) ------------------------------------------------------------------------------
async def _team_run(finance: Any, m: Meeting, tts_delay_s: float = 0.0) -> tuple[Any, ...]:
    provider = slow_provider()
    session, wire, _stt, tts, manager = with_meeting(finance, m, provider=provider, approval_policy="never")
    tts.delay_s = tts_delay_s  # like Kokoro: each line takes a moment to make, so later lines are still waiting
    await session.start()
    await session.control({"type": "text", "text": "Should we expand the team this year?"})
    await wait_for(lambda: bool(wire.of("turn")))
    return provider, session, wire, tts, manager


async def test_the_team_joins_one_by_one_each_in_its_own_voice(finance: Any) -> None:
    m = meeting(SREEDHAR)
    provider, session, wire, tts, manager = await _team_run(finance, m)
    await wait_for(lambda: len(wire.of("meet")) == 1)
    team = wire.of("meet")[0]["team"]
    assert len(team) >= 2
    last = team[-1]
    await wait_for(lambda: any(s.get("speaker") == last for s in wire.of("say")))
    says = [s for s in wire.of("say") if s["intro"]]
    cast = m.cast
    for agent in team:
        intro = next(s for s in says if s["about"] == agent and s["speaker"] == "advisor")
        hello = next(s for s in says if s["speaker"] == agent)
        assert intro["text"] == cast.get(agent).intro and hello["text"] == cast.get(agent).hello
        assert hello["name"] == REGISTRY[agent].title  # the caption names the speaker
        assert says.index(intro) < says.index(hello)
        # Every spoken line in its speaker's voice.
        assert tts.voices[tts.spoken.index(cast.get(agent).hello)] == cast.voice(agent)
    assert set(m.profiles.load().introduced) >= set(team)
    run = manager.orchestrator.runs[wire.of("turn")[0]["outcome"]["run_id"]]
    assert not run.task.done()  # the intros never waited for the work, nor the work for them
    provider.release.set()
    await run.task
    await session.close()


async def test_after_the_first_time_an_agent_says_only_its_name(finance: Any) -> None:
    m = meeting(SREEDHAR)
    m.profiles.update(introduced=sorted(a for a in REGISTRY))
    provider, session, wire, _tts, _manager = await _team_run(finance, m)
    await wait_for(lambda: len(wire.of("meet")) == 1)
    team = wire.of("meet")[0]["team"]
    await wait_for(lambda: any(s.get("speaker") == team[-1] for s in wire.of("say")))
    intro = [s for s in wire.of("say") if s["intro"]]
    from app.conversation.agree import the
    from app.voice.cast import first_name

    # B3-fix2 item 11: the short form is the B2 name ("George, the Financial Analyst."), never "<Role> here."
    agents = [s for s in intro if s["speaker"] != "advisor"]
    assert agents and all(
        s["text"] == f"{first_name(s['speaker']) or REGISTRY[s['speaker']].title}, {the(REGISTRY[s['speaker']].title)}."
        for s in agents
    ), [s["text"] for s in agents]
    assert not any(s.get("about") and s["speaker"] == "advisor" for s in intro)
    provider.release.set()
    await session.close()


async def test_skip_intro_drops_the_intro_and_nothing_else(finance: Any) -> None:
    m = meeting(SREEDHAR)
    provider, session, wire, _tts, manager = await _team_run(finance, m, tts_delay_s=0.2)
    await wait_for(lambda: len(wire.of("meet")) == 1)
    await session.control({"type": "skip_intro"})
    await wait_for(lambda: bool(wire.of("intro_skipped")))
    count = len([s for s in wire.of("say") if s["intro"]])
    total = 1 + 2 * len(wire.of("meet")[0]["team"])
    assert count < total
    run = manager.orchestrator.runs[wire.of("turn")[0]["outcome"]["run_id"]]
    assert not run.cancel_requested
    provider.release.set()
    await run.task
    await session.close()


async def test_meet_the_team_with_nothing_open_introduces_the_first_advisors(finance: Any) -> None:
    m = meeting(SREEDHAR)
    m.profiles.update(introduced=list(ROSTER))  # heard before: "again" still gives the full introduction
    session, wire, *_ = with_meeting(finance, m)
    await session.start()
    await session.control({"type": "text", "text": "Meet the team again."})
    await wait_for(lambda: len(wire.of("meet")) == 1)
    assert wire.of("meet")[0]["team"] == ROSTER
    await wait_for(lambda: any(s.get("speaker") == ROSTER[-1] for s in wire.of("say")))
    assert any(s["about"] == "market_scout" and s["speaker"] == "advisor" for s in wire.of("say"))
    assert wire.of("turn") == []  # no team was started
    await session.close()


# --- Join in, skip, the two stops (item 5) -----------------------------------------------------------------------
async def test_join_in_pauses_politely_and_resumes_after_the_answer(finance: Any, monkeypatch: Any) -> None:
    m = meeting(SREEDHAR)
    session, wire, _stt, tts, _manager = with_meeting(finance, m)
    tts.ms_per_word = 400.0  # long lines: there is time to join in mid-sentence
    await session.start()
    await session._say("answer", "The runway is about eighteen months on current burn.", None, None)
    await session._say("answer", "Hiring two people shortens it a lot.", None, None)
    await wait_for(lambda: bool(said(wire)))
    await session.control({"type": "join_in"})
    await wait_for(lambda: "Yes, Sreedhar, go ahead." in said(wire))
    assert any(i["reason"] == "join_in" for i in wire.of("interrupt"))
    assert "Yes, Shreedhar, go ahead." in tts.spoken  # said as said
    await session.control({"type": "text", "text": "What is our runway?"})
    await wait_for(lambda: any(s.startswith("As I was saying") for s in said(wire)), seconds=40)
    resumed = [s for s in said(wire) if s.startswith("As I was saying")]
    assert resumed == ["As I was saying, The runway is about eighteen months on current burn."]
    await wait_for(lambda: "Hiring two people shortens it a lot." in said(wire), seconds=40)
    await session.close()


async def test_join_in_with_nothing_said_resumes_by_itself(finance: Any, monkeypatch: Any) -> None:
    monkeypatch.setattr("app.voice.session.JOIN_WAIT_S", 0.2)
    m = meeting(SREEDHAR)
    session, wire, _stt, tts, _manager = with_meeting(finance, m)
    tts.ms_per_word = 400.0
    await session.start()
    await session._say("answer", "The runway is about eighteen months on current burn.", None, None)
    await wait_for(lambda: bool(said(wire)))
    await session.control({"type": "join_in"})
    await wait_for(lambda: any(s.startswith("As I was saying") for s in said(wire)), seconds=40)
    await session.close()


async def test_a_join_in_phrase_does_the_same_as_the_button(finance: Any) -> None:
    m = meeting(SREEDHAR)
    session, wire, *_ = with_meeting(finance, m, script=["Excuse me."])
    await session.start()
    await session._utterance(np.full(8000, 0.1, dtype=np.float32), session.clock(), 500.0, paused=False)
    await wait_for(lambda: "Yes, Sreedhar, go ahead." in said(wire))
    assert wire.of("join_in")[0]["by"] == "phrase"
    assert wire.of("turn") == []
    await session.close()


async def test_skip_drops_only_the_current_line(finance: Any) -> None:
    session, wire, _stt, tts, _manager = with_meeting(finance, meeting(SREEDHAR))
    tts.ms_per_word = 400.0
    await session.start()
    await session._say("answer", "First line, which is long enough to be cut.", None, None)
    await session._say("answer", "Second line.", None, None)
    await wait_for(lambda: bool(said(wire)))
    await session.control({"type": "skip"})
    await wait_for(lambda: "Second line." in said(wire))
    assert any(i["reason"] == "skip" for i in wire.of("interrupt"))
    await session.close()


async def test_a_bare_spoken_stop_stops_the_speech_never_the_team(finance: Any) -> None:
    m = meeting(SREEDHAR)
    provider, session, wire, _tts, manager = await _team_run(finance, m)
    run = manager.orchestrator.runs[wire.of("turn")[0]["outcome"]["run_id"]]
    session.stt.script = ["Stop."]
    session.speaking_until = session.clock() + 5.0
    session._audio_end = session.speaking_until
    await session._utterance(np.full(8000, 0.1, dtype=np.float32), session.clock(), 500.0, paused=False)
    await wait_for(lambda: bool(wire.of("hushed")))
    assert any(i["reason"] == "hush" for i in wire.of("interrupt"))
    assert not run.cancel_requested
    assert "Just to check: shall I stop the team?" not in said(wire)
    assert len(wire.of("turn")) == 1  # the stop never reached the lane
    provider.release.set()
    result = await run.task
    assert result.status == "done"
    await session.close()


async def test_spoken_stop_the_team_stops_the_work_at_once(finance: Any) -> None:
    m = meeting(SREEDHAR)
    provider, session, wire, _tts, manager = await _team_run(finance, m)
    run = manager.orchestrator.runs[wire.of("turn")[0]["outcome"]["run_id"]]
    session.stt.script = ["Stop the team."]
    await session._utterance(np.full(8000, 0.1, dtype=np.float32), session.clock(), 500.0, paused=False)
    await wait_for(lambda: run.cancel_requested)
    provider.release.set()
    await session.close()


# --- the API ------------------------------------------------------------------------------------------------------
@pytest.fixture
def client(settings: Settings) -> Any:
    with TestClient(create_app(settings)) as c:
        yield c


def test_profile_api_stores_the_name_per_workspace(client: Any, settings: Settings) -> None:
    assert client.get("/api/profile").json()["first_name"] == ""
    assert client.get("/api/profile/opening", params={"hour": 14}).json() == {"text": ASK_NAME, "ask_name": True}
    body = client.put("/api/profile", json={"first_name": "Sreedhar", "say_as": "Shreedhar"}).json()
    assert body["first_name"] == "Sreedhar" and body["spoken"] == "Shreedhar"
    saved = json.loads((settings.workspace_data_dir() / "profile.json").read_text(encoding="utf-8"))
    assert saved["say_as"] == "Shreedhar"
    opening_view = client.get("/api/profile/opening", params={"hour": 14}).json()
    assert opening_view["text"].startswith("Good afternoon, Sreedhar.")
    assert client.put("/api/profile", json={"first_name": "<script>"}).status_code == 422
    assert client.put("/api/profile", json={"first_name": "x" * 41}).status_code == 422
    cleared = client.put("/api/profile", json={"first_name": ""}).json()
    assert cleared["first_name"] == "" and cleared["say_as"] == ""


def test_voices_api_lists_each_agent(client: Any) -> None:
    voices = client.get("/api/voices").json()["voices"]
    advisor = next(v for v in voices if v["speaker"] == "advisor")
    assert advisor["voice"] == "af_heart" and advisor["name"] == "Advisor"
    assert {v["speaker"] for v in voices} >= {"market_scout", "devils_advocate", "financial_analyst"}


def test_voice_sample_plays_in_the_agents_voice(client: Any) -> None:
    response = client.post("/api/voice/sample", json={"speaker": "market_scout"})
    assert response.status_code == 200 and response.headers["content-type"] == "audio/wav"
    with wave.open(io.BytesIO(response.content)) as w:
        assert w.getframerate() == 24000 and w.getnframes() > 0
    tts = client.app.state.voice.engines.tts.inner  # (the voice itself, behind its cache)
    assert tts.voices[-1] == load_cast().voice("market_scout")
    named = client.post("/api/voice/sample", json={"speaker": "advisor", "text": "Hello, Shreedhar."})
    assert named.status_code == 200 and tts.spoken[-1] == "Hello, Shreedhar."
    assert client.post("/api/voice/sample", json={"speaker": "../x"}).status_code == 422


def test_join_wait_is_short_enough_never_to_hold_the_meeting() -> None:
    assert 3 <= meeting_lines.JOIN_WAIT_S <= 15
