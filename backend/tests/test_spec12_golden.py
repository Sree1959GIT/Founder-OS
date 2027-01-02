"""Golden conversations for MEETING_SPEC §12 (founder test 6 Dec on 36ba792), team approval ON, both policies.

The understanding step is a fake model that answers like a good one would (an "oracle": the founder's phrase in, the
action it means out), so these tests check the pipeline: the model decides what the owner meant, the floor decides
what is allowed, and the §1-11 handlers carry it out. The founder's misreads of 6 Dec are replayed word for word.
"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any

import pytest

from app.conversation.floor import FloorState
from app.conversation.intent import LIMITED, IntentRouter
from app.conversation.manager import LEFT_THERE
from app.conversation.speech import Speech, is_fixed
from app.knowledge.layers import AdvisorBrain
from app.knowledge.memory import MeetingMemory
from app.knowledge.retrieval import FakeRetriever, Snippet
from app.llm.base import LLMUnavailable
from app.llm.fake import FakeProvider
from app.voice import boardroom
from tests.test_m7g2b import finance as finance_fixture
from tests.test_meeting_golden import DUBAI, golden, no_loops, said_after, say, texts
from tests.test_voice_round2 import wait_for

finance = finance_fixture
POLICIES = ["always", "cloud_only"]
CONFIRM = (
    "So the question is whether to open an office in Dubai. Is that right?"  # the model's line (B3 0.4: no re-confirm)
)
SUMMED = "Sounds like the real question is whether to open an office in Dubai."  # B3 0.4: what she says instead


def owner_turn(messages: list[Any]) -> str:
    user = str(messages[-1].content)
    return user.split("## The owner just said\n", 1)[-1].split("\n\nReturn the JSON", 1)[0].strip()


def with_router(manager: Any, table: dict[str, dict[str, Any]]) -> FakeProvider:
    """The understanding step answers from `table` (owner phrase -> what it means); anything else is not JSON, so the
    turn falls back to the rules."""

    def answer(messages: list[Any], tools: Any, schema: Any) -> str:
        meant = table.get(owner_turn(messages))
        return json.dumps({"reply": "", "confidence": 0.9, **meant}) if meant is not None else "I'm not sure."

    provider = FakeProvider(default=answer)
    manager.router = IntentRouter(lambda: provider, timeout_s=2.0)
    return provider


JOURNEY = {
    DUBAI: {"action": "confirm_intent", "decision": "whether to open an office in Dubai", "reply": CONFIRM},
    "Yes, that's it": {"action": "offer_deeper_look"},
    "Sure, go on": {"action": "agree_team"},
    "That's okay": {"action": "agree_team"},  # founder 6 Dec: became "Okay, leaving it as it is"
}


def asked(manager: Any, session: Any) -> str:
    open_question = manager.session(session.session_id).asked
    return open_question.kind if open_question is not None else ""


async def to_the_boardroom(session: Any, wire: Any, manager: Any) -> None:
    await say(session, DUBAI)  # B3 0.4: summed up and offered at once, never "Is that right?"
    await wait_for(lambda: asked(manager, session) == "deeper", 15)
    # B4-fix7: her question is open before it is said (F51); he answers what he has heard
    await wait_for(lambda: any("deeper look" in t or "dig into that" in t for t in texts(wire)), 15)
    await say(session, "Sure, go on")
    await wait_for(lambda: asked(manager, session) == "team", 15)
    await say(session, "That's okay")
    await wait_for(lambda: any(m["outcome"].get("go_to") == "boardroom" for m in wire.of("turn")), 15)


@pytest.mark.parametrize("policy", POLICIES)
async def test_g45_confirm_then_that_s_okay_agrees_the_team(finance: Any, policy: str) -> None:
    session, wire, manager, voices = golden(finance, policy)
    with_router(manager, JOURNEY)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await to_the_boardroom(session, wire, manager)
        lines = texts(wire)
        assert any(t.startswith(SUMMED) for t in lines), lines  # B3 0.4: summed up, never "Is that right?"
        assert not any("Is that right?" in t for t in lines), lines
        assert not any(t.startswith(LEFT_THERE) or "leaving it" in t.lower() for t in lines)
        await wait_for(lambda: manager.session(session.session_id).floor.in_meeting, 15)
        no_loops(wire, voices)
    finally:
        await session.close()


@pytest.mark.parametrize("policy", POLICIES)
async def test_g46_pardon_on_home_never_starts_a_run(finance: Any, policy: str) -> None:
    session, wire, manager, _voices = golden(finance, policy)
    reply = "Sorry, which part should I go over again?"
    with_router(manager, {"Pardon, can you come again?": {"action": "clarify", "reply": reply}})
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await say(session, "Pardon, can you come again?")
        await said_after(wire, 0, lambda t: t == reply, 10)
        assert not manager.orchestrator.runs  # founder 6 Dec: it started a team run on Home
    finally:
        await session.close()


@pytest.mark.parametrize("policy", POLICIES)
async def test_g47_a_discussion_with_the_team_is_proposed_not_pasted_into_the_charter(
    finance: Any, policy: str
) -> None:
    session, _wire, manager, _voices = golden(finance, policy)
    said = "I'm not too sure, but I'd like a discussion with the team"
    table = {
        DUBAI: JOURNEY[DUBAI],
        said: {"action": "propose_team"},  # the decision is the one she confirmed (from the state)
        "That's okay": {"action": "agree_team"},
    }
    with_router(manager, table)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await say(session, DUBAI)
        await wait_for(lambda: asked(manager, session) == "deeper", 15)  # B3 0.4: no re-confirm first
        await say(session, said)
        await wait_for(lambda: asked(manager, session) == "team", 15)
        runs = list(manager.orchestrator.runs.values())
        assert runs and all("not too sure" not in run.message for run in runs)
        assert "office in Dubai" in runs[-1].message
        await say(session, "That's okay")
        await wait_for(lambda: manager.session(session.session_id).floor.in_meeting, 15)
        record = manager.meeting_record(session.session_id)
        assert record is not None and "not too sure" not in record.objective
    finally:
        await session.close()


@pytest.mark.parametrize("policy", POLICIES)
async def test_g48_a_say_and_somebody_else_are_never_decisions(finance: Any, policy: str) -> None:
    session, wire, manager, _voices = golden(finance, policy)
    table = {
        **JOURNEY,
        "Can I have a say here?": {"action": "owner_wants_floor"},  # became "whether to go ahead with have a say…"
        "Can I have somebody else talk to me?": {"action": "talk_to", "agent": ""},  # §12.11's example
    }
    with_router(manager, table)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await to_the_boardroom(session, wire, manager)
        await wait_for(lambda: manager.session(session.session_id).floor.in_meeting, 15)
        runs = len(manager.orchestrator.runs)
        mark = len(texts(wire))
        await say(session, "Can I have a say here?")
        await said_after(wire, mark, lambda t: "Go ahead" in t, 10)
        mark = len(texts(wire))
        await say(session, "Can I have somebody else talk to me?")
        await said_after(wire, mark, lambda t: t == "Sure. Who would you like to hear from?", 10)
        assert len(manager.orchestrator.runs) == runs  # no new decision, no new run
        assert not any("have a say" in t.lower() or "somebody else" in t.lower() for t in texts(wire))
    finally:
        await session.close()


@pytest.mark.parametrize("policy", POLICIES)
@pytest.mark.parametrize("words", ["I would like to close the meeting right now", "Stop the meeting"])
async def test_g49_closing_words_close_at_once_without_the_model(finance: Any, policy: str, words: str) -> None:
    session, wire, manager, _voices = golden(finance, policy)
    provider = with_router(manager, JOURNEY)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await to_the_boardroom(session, wire, manager)
        floor = manager.session(session.session_id).floor
        await wait_for(lambda: floor.in_meeting, 15)
        calls = len(provider.calls)
        await say(session, words)
        await wait_for(lambda: floor.state in (FloorState.CLOSING, FloorState.CLOSED), 15)
        assert len(provider.calls) == calls  # §12.3: never waits for the model
    finally:
        await session.close()


async def test_g50_with_no_model_at_all_she_says_so_once_and_no_team_runs(finance: Any) -> None:
    """B4b (design 7.6): with no chat model she keeps the decision for later; no interview, no team."""
    from app.conversation.basic_mode import UNAVAILABLE

    session, wire, manager, _voices = golden(finance, "always")
    manager.fast = FakeProvider(default=lambda *_: LLMUnavailable("down"))
    manager.router = IntentRouter(lambda: manager.fast, timeout_s=1.0)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await say(session, DUBAI)
        await said_after(wire, 0, lambda t: "saved Dubai" in t, 15)
        assert not manager.orchestrator.runs and not any("deeper look" in t for t in texts(wire))
        await say(session, "What's our runway?")
        await asyncio.sleep(0.5)
        assert sum(UNAVAILABLE in t for t in texts(wire)) == 1  # said once
        assert len(manager.orchestrator.runs) == 1  # the figure still comes from the books
    finally:
        await session.close()


async def test_g50_with_a_limited_model_the_rules_carry_on_and_she_says_so_once(finance: Any) -> None:
    session, wire, manager, _voices = golden(finance, "always")
    manager.router = IntentRouter(lambda: FakeProvider(default=lambda *_: "not json at all"), timeout_s=1.0)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await say(session, DUBAI)
        await said_after(wire, 0, lambda t: "Want a deeper look?" in t, 15)  # the §1-11 journey still works
        await say(session, "What's our runway?")
        await said_after(wire, 0, lambda t: LIMITED in t, 15)  # (B4-fix7: her offer no longer waits for the plan)
        await asyncio.sleep(1.0)
        assert sum(LIMITED in t for t in texts(wire)) == 1  # said once
    finally:
        await session.close()


async def test_g51_the_step_sees_the_vault_past_meetings_and_agents_brains(finance: Any, tmp_path: Path) -> None:
    folder = tmp_path / "meetings"
    folder.mkdir()
    past = {"objective": "Should we open an office in Dubai?", "leading": "a travel-led pilot"}
    (folder / "2026-12-06-open-office-dubai.json").write_text(json.dumps(past), encoding="utf-8")
    memo = Snippet(text="Decided to test Dubai with a travel-led pilot.", source="decisions/2026-12-06-dubai.md",
                   title="Dubai memo", date="2026-12-06")  # fmt: skip
    session, wire, manager, _voices = golden(finance, "always")
    manager.brain = AdvisorBrain(FakeRetriever([memo]), MeetingMemory(folder), tmp_path)
    reply = "You looked at Dubai earlier today and leaned towards a travel-led pilot. Is this the same question?"
    provider = with_router(manager, {"What about the Dubai thing?": {"action": "clarify", "reply": reply}})
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await say(session, "What about the Dubai thing?")
        await said_after(wire, 0, lambda t: t == reply, 10)
        prompt = str(provider.calls[0]["messages"][-1].content)
        assert "[Dubai memo, 2026-12-06]" in prompt  # knowledge
        assert "travel-led pilot" in prompt and "meeting, 2026-12-06" in prompt  # memory
        assert "Place: Home" in prompt  # context: the floor state
    finally:
        await session.close()


async def test_g52_an_action_the_floor_does_not_allow_becomes_one_question(finance: Any) -> None:
    session, wire, manager, _voices = golden(finance, "always")
    with_router(manager, {"Go for it": {"action": "agree_team"}})  # nothing is proposed on Home
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await say(session, "Go for it")
        await said_after(wire, 0, lambda t: t.endswith("?"), 10)
        assert not manager.orchestrator.runs
    finally:
        await session.close()


# --- §12.12: a scripted meeting, said in the moment -------------------------------------------------------------------
SPEC = Path(__file__).resolve().parents[2] / "docs" / "design" / "MEETING_SPEC.md"


# B4-fix6 F28, F42 (founder, 1 Jan): these two are said at once, as written: the piano began in the wait for a model's
# other words for the first, and the second came late, after George's answer
AS_WRITTEN = {"Let's go to the boardroom.", "Everything runs locally on our server."}


def spec_examples() -> set[str]:
    """Every quoted line of MEETING_SPEC §1-11."""
    text = SPEC.read_text(encoding="utf-8").split("## 12.", 1)[0]
    return {q.strip() for q in re.findall(r"\"([^\"]{8,})\"", text) + re.findall(r"“([^”]{8,})”", text)}


async def test_g53_a_scripted_meeting_never_repeats_a_line_or_reads_the_spec_word_for_word(finance: Any) -> None:
    session, wire, manager, voices = golden(finance, "always")
    manager.speech = Speech()  # no model: the varied gists (the model path is tested in the units)
    with_router(manager, {**JOURNEY, "I agree": {"action": "agree_team"}})
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await to_the_boardroom(session, wire, manager)
        await wait_for(lambda: manager.session(session.session_id).floor.waiting is not None, 30)
        await say(session, "I agree")
        await said_after(wire, 0, lambda t: t.endswith(boardroom.DECIDE_ASK), 30)
        spoken = [m for m in wire.of("say") if m.get("lane") != "answer"]  # agents' findings are their own words
        lines = [m["text"] for m in spoken if not is_fixed(m["text"])]
        assert len(lines) >= 8
        assert len(lines) == len(set(lines)), [t for t in lines if lines.count(t) > 1]
        examples = spec_examples() - AS_WRITTEN
        assert not [t for t in lines if t in examples]
        no_loops(wire, voices)
    finally:
        await session.close()


# --- §12.8: cloud transcription, offered once -------------------------------------------------------------------------
def test_cloud_whisper_sends_the_turn_to_the_members_provider() -> None:
    import httpx
    import numpy as np

    from app.llm.cloud import OpenAICompatibleProvider
    from app.voice.stt import cloud_stt_from

    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"text": "opening an office in Dubai"})

    groq = OpenAICompatibleProvider("gsk-test", "llama", name="groq", base_url="https://api.groq.com/openai/v1")
    stt = cloud_stt_from(groq, prompt="Indian English")
    assert stt is not None and stt.model == "whisper-large-v3" and stt.provider == "Groq"
    stt._transport = httpx.MockTransport(handler)
    heard = stt.transcribe(np.zeros(16000, dtype=np.float32))
    assert heard.text == "opening an office in Dubai"
    assert seen[0].url.path.endswith("/audio/transcriptions") and seen[0].headers["authorization"] == "Bearer gsk-test"
    other = OpenAICompatibleProvider("k", "m", name="openrouter", base_url="https://openrouter.ai/api/v1")
    assert cloud_stt_from(other) is None  # cannot transcribe: never offered


async def test_g54_a_misheard_turn_brings_one_offer_and_yes_switches(finance: Any) -> None:
    from types import SimpleNamespace

    from app.voice.session import STT_SWITCHED

    session, wire, manager, _voices = golden(finance, "always")
    session.config.cloud_stt_below = 0.4
    cloud = SimpleNamespace(provider="Groq", transcribe=lambda samples: None)
    session.cloud_stt = lambda: cloud
    await session.start()
    try:
        await asyncio.sleep(0.05)
        assert await session._sure_of("opening an all-patient delay", 0.2) == ""  # not acted on
        await said_after(wire, 0, lambda t: "cloud transcription" in t and "Groq" in t, 10)
        assert await session._sure_of("Yes, please", 0.9) == ""
        await said_after(wire, 0, lambda t: t == STT_SWITCHED, 10)
        assert session.stt is cloud
        assert await session._sure_of("another unsure turn", 0.1) == "another unsure turn"  # offered once only
        assert not manager.orchestrator.runs
    finally:
        await session.close()


def cast_lines() -> list[tuple[str, str]]:
    """How she introduces each agent, and its hello."""
    from app.voice.cast import HOST, load_cast

    return [(v.intro, v.hello) for v in load_cast().everyone() if v.speaker != HOST and v.intro and v.hello]


async def test_g55_a_scripted_meeting_on_the_generation_path_never_repeats(finance: Any) -> None:
    """§12.12 on the live path: a model words every line; one that tries to repeat itself is caught by code."""
    openers = iter(["Right,", "Okay,", "So,", "Alright,", "Now,", "Good,"] * 40)

    def model(messages: list[Any], tools: Any, schema: Any) -> str:
        gist = str(messages[-1].content).split("The gist of what to say now: ", 1)[-1].rsplit("\nSay it.", 1)[0]
        if "Already said" in str(messages[-1].content) and next(openers) == "Now,":
            return "Right, as I said."  # a repeat-prone model: must never reach the room twice
        return f"{next(openers)} {gist[:1].lower()}{gist[1:]}"

    session, wire, manager, voices = golden(finance, "always")
    words = FakeProvider(default=model)
    manager.speech = Speech(lambda: words, timeout_s=2.0)
    with_router(manager, {**JOURNEY, "I agree": {"action": "agree_team"}})
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await to_the_boardroom(session, wire, manager)
        await wait_for(lambda: manager.session(session.session_id).floor.waiting is not None, 30)
        await say(session, "I agree")
        await said_after(wire, 0, lambda t: boardroom.DECIDE_ASK[1:] in t, 30)
        lines = [m["text"] for m in wire.of("say") if m.get("lane") != "answer" and not is_fixed(m["text"])]
        # B4-fix7: a turn understood by rule and the introductions are said as written (F51, F28), so few lines of a
        # meeting go to the model: the others are put to the same model here, and none may come twice either
        said = [line for pair in cast_lines() if pair[0] not in lines for line in pair]
        lines += [out for out in [await manager.speech.render(x) for x in said] if not is_fixed(out)]
        assert manager.speech.generated >= 5  # the model path was used
        assert len(lines) == len(set(lines)), [t for t in lines if lines.count(t) > 1]
        assert not [t for t in lines if t in spec_examples() - AS_WRITTEN]
        no_loops(wire, voices)
    finally:
        await session.close()
