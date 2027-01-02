"""Fix round 4 for M7g-2b (founder test on fca2db2, 8 Dec): F135-F138. Each test failed on fca2db2."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app.conversation.manager import RESUMING, YES_TO_WHAT
from app.voice import boardroom
from app.voice.cast import HOST
from tests.test_fix_round3 import to_findings
from tests.test_meeting_golden import finance as finance_fixture
from tests.test_meeting_golden import golden, say, says, texts
from tests.test_voice_round2 import wait_for

finance = finance_fixture
POLICIES = ["always", "cloud_only"]


async def _mid_findings(policy: str, finance: Any) -> tuple[Any, ...]:
    session, wire, manager, voices = golden(finance, policy)
    session.tts.ms_per_word = 150.0  # the agenda is still being heard when the owner speaks
    await session.start()
    await asyncio.sleep(0.05)
    await to_findings(session, wire)
    await asyncio.sleep(0.2)
    return session, wire, manager, voices


# --- F135: the held agenda always resumes --------------------------------------------------------------------------
@pytest.mark.parametrize("policy", POLICIES)
async def test_f135_her_answer_while_devils_advocate_holds_the_floor_resumes_the_agenda(
    finance: Any, policy: str
) -> None:
    """8 Dec on fca2db2: Devil's Advocate was presenting (the agenda gave him the floor) when the owner asked "Hang on.
    What does runway mean?". The agenda never went on. She answers the definition herself, and her answer always
    resumes the agenda."""
    session, wire, manager, _voices = await _mid_findings(policy, finance)
    try:
        manager.session(session.session_id).floor.talk_to("devils_advocate", handed=True)
        mark = len(texts(wire))
        await say(session, "Hang on. What does runway mean?")
        await wait_for(lambda: boardroom.CONCUR_ASK in texts(wire)[mark:], 30)
        after = says(wire)[mark:]
        assert after[0] == (HOST, after[0][1]) and after[0][1].startswith("Runway is"), after[:3]
    finally:
        await session.close()


@pytest.mark.parametrize("policy", POLICIES)
async def test_f135_go_on_resumes_the_held_agenda(finance: Any, policy: str) -> None:
    """The owner talked to one agent mid-findings (the agenda waits for him); "Go on" resumes it, with a short line
    from her, never only a notice."""
    session, wire, _manager, _voices = await _mid_findings(policy, finance)
    try:
        await say(session, "I want to speak to the Devil's Advocate")
        await wait_for(lambda: session._agenda_held, 20)
        # The hold is set before the hand-over line goes out; on a slow runner (Windows CI) it lands later.
        # B3 0.3: no hand-over line in the boardroom: the agent's own first line
        await wait_for(
            lambda: any(w == "devils_advocate" and not t.startswith(("I'll argue", "Hello")) for w, t in says(wire)), 20
        )
        mark = len(texts(wire))
        await say(session, "Go on with the meeting")  # F163 (fix round 9): a plain "Go on" is for that agent
        await wait_for(lambda: boardroom.CONCUR_ASK in texts(wire)[mark:], 30)
        after = texts(wire)[mark:]  # lines the agent had already queued may still land first on a slow runner
        assert RESUMING in after and after.index(RESUMING) < after.index(boardroom.CONCUR_ASK), after
    finally:
        await session.close()


@pytest.mark.parametrize("policy", POLICIES)
async def test_f135_eight_seconds_of_silence_resume_the_held_agenda(finance: Any, policy: str) -> None:
    session, wire, manager, _voices = await _mid_findings(policy, finance)
    try:
        await say(session, "I want to speak to the Devil's Advocate")
        await wait_for(lambda: session._agenda_held, 20)
        mark = len(texts(wire))
        # B4-fix6 D2: nobody says anything: what the team found comes as raised hands, one at a time, then her question
        await wait_for(lambda: boardroom.CONCUR_ASK in texts(wire)[mark:], 60)
        assert manager.session(session.session_id).floor.talking_to is None  # the Advisor took the floor back
        kinds = [m.get("kind") for m in wire.of("say")][mark:]
        assert "hand_report" in kinds and "report" not in kinds, kinds
    finally:
        await session.close()


# --- F136: keyword mode understands resume phrases and "what were we discussing" ------------------------------------
CONTINUE = [
    "Continue our discussion with the team",
    "Let's continue our discussion with the team",
    "Can we continue the discussion with the team?",
    "Please carry on with the team",
    "Go on",
    "Carry on",
]


@pytest.mark.parametrize("words", CONTINUE)
async def test_f136_keyword_mode_takes_resume_phrases_in_a_meeting(finance: Any, words: str) -> None:
    session, _wire, manager, _voices = await _mid_findings("always", finance)
    try:
        assert manager.router is None  # keyword mode
        manager.session(session.session_id).floor.waiting = None  # mid-findings: nothing asked of the owner yet
        outcome = await manager.turn(session.session_id, words)
        assert outcome.reply == RESUMING and outcome.talking_to == "advisor" and outcome.resume, outcome.reply
    finally:
        await session.close()


async def test_f136_a_plain_yep_in_a_meeting_goes_on_never_yes_to_what(finance: Any) -> None:
    session, _wire, manager, _voices = await _mid_findings("always", finance)
    try:
        manager.session(session.session_id).floor.waiting = None
        outcome = await manager.turn(session.session_id, "Yep")
        assert outcome.reply != YES_TO_WHAT and outcome.resume, outcome.reply
    finally:
        await session.close()


@pytest.mark.parametrize("words", ["What were we discussing?", "Sorry, where were we?", "What were we talking about?"])
async def test_f136_what_were_we_discussing_is_answered_with_the_topic(finance: Any, words: str) -> None:
    session, _wire, manager, _voices = await _mid_findings("always", finance)
    try:
        outcome = await manager.turn(session.session_id, words)
        assert outcome.reply.startswith("We were discussing") and "Dubai" in outcome.reply, outcome.reply
    finally:
        await session.close()


# --- F137: one greeting; the owner's name rarely --------------------------------------------------------------------
async def test_f137_no_second_greeting_and_the_name_rarely() -> None:
    from app.conversation.speech import NAME_GAP, Speech
    from app.llm.fake import FakeProvider

    lines = iter(
        ["Hey Shreedhar, good question. Rent is the big one."]
        + [f"Sure, Shreedhar, point {i} is on the card." for i in range(NAME_GAP + 2)]
    )
    model = FakeProvider(default=lambda *_: next(lines))
    speech = Speech(lambda: model, timeout_s=2.0)
    speech.name_of = lambda: "Shreedhar"
    speech.note("Good evening, Shreedhar.")  # her one greeting, at the start
    first = await speech.render("Rent is the biggest cost.")
    assert first == "Good question. Rent is the big one.", first  # no "Hey Shreedhar" after the greeting
    named = 0
    for i in range(NAME_GAP + 2):
        out = await speech.render(f"Point {i} is on the card.")
        named += "Shreedhar" in out
    assert named == 1  # once in the next NAME_GAP + 2 lines, not on every line


# --- F138 (= M7h-lite items 5, 6, 9): limited cloud → Local understands, with the same context --------------------
class _SlowLocal:
    """qwen3:8b on the founder's PC: answers the understanding step correctly, but slower than the cloud budget."""

    def __init__(self, table: dict[str, dict[str, Any]], delay: float) -> None:
        from app.llm.fake import FakeProvider

        def answer(messages: list[Any], tools: Any, schema: Any) -> str:
            import json

            from tests.test_spec12_golden import owner_turn

            meant = table.get(owner_turn(messages))
            return json.dumps({"reply": "", "confidence": 0.9, **(meant or {"action": "chat"})})

        self.fake = FakeProvider(default=answer, name="ollama", model="qwen3:8b")
        self.delay = delay
        self.name, self.model, self.is_cloud = "ollama", "qwen3:8b", False

    async def complete(self, messages: Any, tools: Any = None, json_schema: Any = None, stream: bool = False) -> Any:
        await asyncio.sleep(self.delay)
        return await self.fake.complete(messages, json_schema=json_schema)


async def test_f138_when_the_cloud_is_limited_understanding_uses_local_with_the_same_context(finance: Any) -> None:
    from app.conversation.intent import LIMITED
    from app.conversation.manager import ConversationManager
    from app.llm.base import LLMUnavailable
    from app.llm.fake import FakeProvider
    from app.llm.model_list import ModelListData, ModelPool, ModelRow
    from tests.test_spec12_golden import DUBAI, JOURNEY

    _session, _wire, golden_manager, _voices = golden(finance, "always")
    orchestrator = golden_manager.orchestrator
    limit = LLMUnavailable("429", status=429, detail="rate limit", retry_after=30)
    groq = FakeProvider(default=lambda *_: limit, name="groq", model="llama", is_cloud=True)
    groq.row_id = "r0"  # type: ignore[attr-defined]
    router = orchestrator.router
    router.cloud_allowed, router.cloud = True, groq
    router.pool = ModelPool(ModelListData(rows=[ModelRow(id="r0", preset="groq", model="llama", key_token="x")]),
                            {"r0": groq})  # fmt: skip
    local = _SlowLocal(JOURNEY, delay=0.4)
    manager = ConversationManager(orchestrator, intent=True, fast=local, fast_timeout_s=0.2, spec11=True,  # type: ignore[arg-type]
                                  agree_team=True, converse=True)  # fmt: skip
    session = manager.session()
    outcome = await manager.turn(session.id, DUBAI)
    # understood by Local, never the keywords; B3 0.4: summed up, never "Is that right?"
    assert outcome.reply == "Sounds like the real question is whether to open an office in Dubai."
    assert LIMITED not in outcome.reply
    assert len(groq.calls) == 1 and len(local.fake.calls) == 1
    assert local.fake.calls[0]["messages"] == groq.calls[0]["messages"]  # the very same context
    assert router.pool.status(router.pool.rows[0]) == "cooling"
    # the row cools: Local at once, no cloud call (B4-fix7 F51: a plain yes is read by rule, so he says more than that)
    again = await manager.turn(session.id, "Our clients there keep asking for local support")
    assert len(groq.calls) == 1 and len(local.fake.calls) == 2 and LIMITED not in again.reply


async def test_f138_keywords_only_when_no_model_answers_at_all(finance: Any) -> None:
    from app.conversation.basic_mode import UNAVAILABLE
    from app.conversation.manager import ConversationManager

    _session, _wire, golden_manager, _voices = golden(finance, "always")

    class Down:
        name, model, is_cloud = "ollama", "qwen3:8b", False

        async def complete(self, *args: Any, **kwargs: Any) -> Any:
            from app.llm.base import LLMUnavailable

            raise LLMUnavailable("ollama is not running", network=True)

    manager = ConversationManager(golden_manager.orchestrator, intent=True, fast=Down(), fast_timeout_s=0.2,  # type: ignore[arg-type]
                                  spec11=True, agree_team=True, converse=True)  # fmt: skip
    session = manager.session()
    outcome = await manager.turn(session.id, "Should we open an office in Dubai?")
    # B4b (design 7.6) replaces "simpler understanding" here: no model at all is basic mode, said once, no team
    assert session.basic.said and outcome.reply.startswith(UNAVAILABLE), outcome.reply
    assert not outcome.run_id and [t.title for t in manager.threads.all()] == ["Dubai office"]


# --- M7h-lite item 7 (replaced by F146 on 9 Dec): a row-to-row switch is shown, never said --------------------------
async def test_item7_a_switch_to_the_next_row_is_not_said(finance: Any) -> None:
    from app.llm.fake import FakeProvider
    from app.llm.model_list import ModelListData, ModelPool

    session, _wire, manager, _voices = await _mid_findings("always", finance)
    try:
        router = manager.orchestrator.router
        router.pool = ModelPool(ModelListData(), {})
        gemini = FakeProvider(name="gemini", model="gemini-3.8-flash", is_cloud=True)
        said: list[str] = []
        manager._say = lambda _session, text, **_kw: said.append(text)
        manager._usage_limit("groq", to=gemini)
        manager._usage_limit("gemini", to=gemini)
        assert said == []  # F146: the badge shows it (test_fix_round6.py)
        assert router.stay_local is False  # the list's next row answers: nothing is forced local
    finally:
        await session.close()


def test_item7_the_cost_line_names_the_model_used() -> None:
    from types import SimpleNamespace

    from app.agents.runtime import AgentResult, AgentRunner
    from app.llm.base import Completion
    from app.llm.spend import spend_of

    runner = SimpleNamespace(router=SimpleNamespace(local=SimpleNamespace(name="ollama")))
    result = AgentResult(agent_id="a", type="market_scout", name="Market Scout", brief="")
    for _ in range(2):
        done = Completion(text="x", provider="groq", model="llama-3.3-70b", est_cost_usd=0.001)
        AgentRunner._account(runner, result, done)  # type: ignore[arg-type]
    assert result.cloud_calls == {"Groq · llama-3.3-70b": 2}
    assert "Groq · llama-3.3-70b 2 calls" in spend_of([result]).sentence("USD", 1.0)
