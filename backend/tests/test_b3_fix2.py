"""B3-fix2: the founder's Windows re-test of PR #28 (15 Dec evening, cloud Groq and local qwen3:8b). Fake providers
only, never a real key. Each test fails on 06487b6 unless it is marked as a guard. Items in HANDOVER ("B3-fix2:
Founder feedback").
"""

from __future__ import annotations

import asyncio
import re
import time
from pathlib import Path
from typing import Any

import pytest

from tests.test_m7g2b import finance as finance_fixture

finance = finance_fixture


def _words(n: int) -> str:
    return "word " * n


# --- item 1: a team run never takes Meera's minute ---------------------------------------------------------------
def test_item1_team_calls_never_take_her_reserve_and_go_local_near_the_limit() -> None:
    """15 Dec 22:39: six agents filled Groq's 8,000-token minute and her own turn waited behind them. Team calls now
    fit under the limit less her reserve (sized to her own calls), and a team call that would wait goes local at once;
    her call is admitted with no wait."""
    from app.llm.budget import NearLimit, TokenBudget
    from app.llm.fake import FakeProvider

    groq = FakeProvider(name="groq", model="m", is_cloud=True)
    budget = TokenBudget({"groq": 8000})
    admitted, local = 0, 0

    async def team() -> None:
        nonlocal admitted, local
        try:
            await budget.admit(groq, 2000, local_ok=True)
            admitted += 1
        except NearLimit:
            local += 1

    async def run() -> float:
        started = time.monotonic()
        await asyncio.wait_for(asyncio.gather(*(team() for _ in range(6))), 1.0)  # never queued for a minute
        assert time.monotonic() - started < 0.5
        return await asyncio.wait_for(budget.admit(groq, 2600, priority=True), 1.0)

    waited = asyncio.run(run())
    assert waited == 0.0
    assert admitted == 2 and local == 4  # 8,000 less her 2,800 reserve: two team calls on the cloud, four go local


def test_item1_her_reserve_grows_to_fit_her_own_calls() -> None:
    from app.llm.budget import TokenBudget
    from app.llm.fake import FakeProvider

    groq = FakeProvider(name="groq", model="m", is_cloud=True)
    budget = TokenBudget({"groq": 8000})
    asyncio.run(budget.admit(groq, 3400, priority=True))
    assert budget.reserve(budget.key(groq), 8000) == 4250  # 1.25 x her largest call
    assert budget.wait_for(groq, 3800, priority=False) > 0  # 3,400 used + 3,800 > 8,000 - 4,250


def test_item1_on_a_tpm_limited_cloud_she_answers_from_the_cloud_while_six_agents_work() -> None:
    """The founder's case end to end at the router: six agents' calls and then hers, against a fake Groq that refuses
    anything over 8,000 tokens a minute. Hers is answered by Groq within a second; the agents the minute cannot hold
    answer from the local model (named in the header), and no switch is made for her."""
    from app.llm.base import Message
    from app.llm.budget import TokenBudget
    from app.llm.fake import FakeProvider, TpmFakeCloud
    from app.llm.router import LLMRouter

    groq = TpmFakeCloud(8000, latency_s=0.05, text="From Groq.")
    router = LLMRouter(FakeProvider(name="ollama", model="qwen3:8b", text="From Local."), groq, cloud_allowed=True)
    router.budget = TokenBudget({"groq": 8000})
    agents = ["financial_analyst", "market_scout", "librarian", "people_ops", "devils_advocate", "regulatory_tax"]

    async def run() -> tuple[list[Any], Any, float]:
        team = [
            asyncio.ensure_future(
                router.complete("cloud", [Message.user(_words(1200))], agent_type=a)  # ~1,900 tokens each
            )
            for a in agents
        ]
        await asyncio.sleep(0.01)
        started = time.monotonic()
        hers = await asyncio.wait_for(router.complete("cloud", [Message.user(_words(1700))], agent_type="advisor"), 2.0)
        took = time.monotonic() - started
        return await asyncio.gather(*team), hers, took

    team, hers, took = asyncio.run(run())
    assert hers.provider == "groq" and took < 1.0, (hers.provider, took)
    providers = [c.provider for c in team]
    assert "ollama" in providers and "groq" in providers, providers
    assert groq.refused == 0  # paced under the limit: never refused
    assert not router.stay_local
    assert {a for a, c in zip(agents, team, strict=True) if c.provider == "ollama"} <= set(router.local_agents)


def test_item1_a_team_429_for_the_minute_goes_local_and_her_next_call_stays_on_groq() -> None:
    """A 429 Groq still sends (its count differs from ours) does not move her: the agent goes local, quietly."""
    from app.llm.base import LLMError, Message
    from app.llm.budget import TokenBudget
    from app.llm.fake import FakeProvider
    from app.llm.router import LLMRouter

    detail = "on tokens per minute (TPM): Limit 8000, Used 7900, Requested 900. Please try again in 6.1s."
    groq = FakeProvider(name="groq", model="m", is_cloud=True,
                        script=[LLMError("HTTP 429", status=429, detail=detail), "From Groq."])  # fmt: skip
    router = LLMRouter(FakeProvider(name="ollama", model="qwen3:8b", text="From Local."), groq, cloud_allowed=True)
    router.budget = TokenBudget({"groq": 8000})
    said: list[Any] = []
    router.on_limit = lambda *a, **k: said.append(a)
    router.on_busy = said.append

    async def run() -> tuple[Any, Any]:
        team = await router.complete("cloud", [Message.user("q")], agent_type="market_scout")
        router.budget.used.clear()  # her minute has room again
        hers = await router.complete("cloud", [Message.user("q")], agent_type="advisor")
        return team, hers

    team, hers = asyncio.run(run())
    assert team.text == "From Local." and hers.text == "From Groq."
    assert not said and not router.stay_local and "market_scout" in router.local_agents


def test_item1_when_her_own_minute_is_full_that_turn_is_local_at_once() -> None:
    """Simulator (b3fix2_tpm, 8,000-token minute): her own understanding calls (2-3.5 thousand tokens each) filled
    the minute by themselves; the fourth waited 4 s for room and then fell to the local model ("no cloud model answered
    ()"), as on 15 Dec at 22:39:48. A call of hers with a local model to go to now goes there within `ADVISOR_WAIT_S`,
    quietly; with no local model in its chain (the understanding step asks the local model itself) it says so at
    once."""
    from app.llm.base import LLMUnavailable, Message
    from app.llm.budget import TokenBudget
    from app.llm.fake import FakeProvider
    from app.llm.router import LLMRouter

    groq = FakeProvider(name="groq", model="m", is_cloud=True, text="From Groq.")
    router = LLMRouter(FakeProvider(name="ollama", model="qwen3:8b", text="From Local."), groq, cloud_allowed=True)
    router.budget = TokenBudget({"groq": 8000})
    said: list[Any] = []
    router.on_limit = lambda *a, **k: said.append(a)
    router.on_busy = said.append
    router.budget.used["groq:m"] = __import__("collections").deque([(time.monotonic(), 7900)])

    async def run() -> tuple[Any, float, float]:
        started = time.monotonic()
        lane = await asyncio.wait_for(router.complete("cloud", [Message.user("q")], agent_type="advisor"), 3.0)
        lane_s = time.monotonic() - started
        started = time.monotonic()
        with pytest.raises(LLMUnavailable):
            await asyncio.wait_for(
                router.complete("cloud", [Message.user("q")], agent_type="advisor", include_local=False), 3.0
            )
        return lane, lane_s, time.monotonic() - started

    lane, lane_s, understanding_s = asyncio.run(run())
    assert lane.text == "From Local." and lane_s < 1.0 and understanding_s < 1.0
    assert not said and not router.stay_local and "advisor" not in router.local_agents


# --- item 2: "One moment." is always followed by a real line within 8 s ----------------------------------------------
@pytest.mark.asyncio
async def test_item2_a_holding_line_is_followed_by_what_is_happening(finance: Any, monkeypatch: Any) -> None:
    """15 Dec 22:39:48: "One moment." and then nothing (her understanding call fell to a cold local model). Her holding
    line is now followed, `HOLD_FOLLOW_S` (7 s) later, by what is happening, before the turn's hard limit."""
    import json

    from app.conversation import turn_step
    from app.conversation.intent import IntentRouter
    from app.conversation.manager import HOLD_LINES, named_in
    from app.llm.fake import FakeProvider
    from tests.test_meeting_golden import golden

    monkeypatch.setattr(turn_step, "HOLD_FOLLOW_S", 0.6)
    _s, _w, manager, _ = golden(finance)

    class Slow(FakeProvider):
        async def _complete(self, messages: Any, tools: Any, json_schema: Any) -> Any:
            await asyncio.sleep(3.0)
            return await super()._complete(messages, tools, json_schema)

    model = Slow(intent_json=json.dumps({"action": "chat", "reply": "", "confidence": 0}))
    manager.router = IntentRouter(lambda: model, 10.0, find=named_in)
    manager.converse = True
    manager.hold_s = 0.4
    manager.turn_limit_local_s = manager.turn_limit_cloud_s = 2.5
    lines: list[tuple[float, str, str]] = []
    emit = manager._emit
    started = time.monotonic()

    def heard(session: Any, type_: Any, **data: Any) -> None:
        if type_ == "narration":
            lines.append((time.monotonic() - started, str(data.get("kind")), str(data.get("text"))))
        emit(session, type_, **data)

    manager._emit = heard  # type: ignore[method-assign]
    sid = manager.session(None).id
    await manager.turn(sid, "What do you make of our hiring plan?")
    holds = [(t, x) for t, k, x in lines if x in HOLD_LINES]
    assert holds, lines
    after = [(t, x) for t, k, x in lines if k == "hold_follow"]
    assert after and after[0][0] - holds[0][0] < 1.0, lines
    assert after[0][1] not in HOLD_LINES and after[0][1].endswith("."), after


# --- item 3: a run started by voice is seen and said, or it does not start ---------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["propose_team", "offer_deeper_look", "new_decision"])
async def test_item3_a_bare_yes_with_nothing_asked_starts_no_hidden_run(finance: Any, action: str) -> None:
    """15 Dec evening: "Yes." to the old Home banner was read by the model as "start the team": run_d77605f854 began,
    showed nothing and said nothing. Now a bare yes with nothing asked starts no run; with a kept discussion she asks
    once to pick it up, and "Yes." then continues it visibly ("Back to …")."""
    import json

    from app.conversation.intent import IntentRouter
    from app.conversation.manager import named_in
    from app.llm.fake import FakeProvider
    from tests.test_meeting_golden import golden

    _s, _w, manager, _ = golden(finance)
    meant = {"action": action, "decision": "open an office in Dubai", "confidence": 0.9}
    model = FakeProvider(intent_json=json.dumps({"by_turn": {"Yes.": meant}}))
    manager.router = IntentRouter(lambda: model, 4.0, find=named_in)
    manager.converse = True
    thread = manager.threads.create("Should we open an office in Dubai?", ["financial_analyst"])
    thread.status = "kept"
    manager.threads.save(thread)
    first = await manager.turn(None, "Yes.")
    assert not first.started_run and first.run_id is None, first
    assert first.reply == f"Shall we pick up {thread.title} where we left it?", first.reply
    then = await manager.turn(first.session_id, "Yes.")
    assert then.reply.startswith("Back to "), then.reply


@pytest.mark.asyncio
async def test_item3_with_no_discussion_a_bare_yes_is_asked_about(finance: Any) -> None:
    import json

    from app.conversation.intent import IntentRouter
    from app.conversation.manager import YES_TO_WHAT, named_in
    from app.llm.fake import FakeProvider
    from tests.test_meeting_golden import golden

    _s, _w, manager, _ = golden(finance)
    meant = {"action": "propose_team", "decision": "open an office in Dubai", "confidence": 0.9}
    model = FakeProvider(intent_json=json.dumps({"by_turn": {"Yes.": meant}}))
    manager.router = IntentRouter(lambda: model, 4.0, find=named_in)
    manager.converse = True
    out = await manager.turn(None, "Yes.")
    assert not out.started_run and out.reply == YES_TO_WHAT, out


# --- item 4: the local model stays loaded while the app is open -----------------------------------------------------
def test_item4_the_local_model_is_kept_loaded_and_released_on_exit() -> None:
    """15 Dec 22:39:22 "Ollama has not loaded qwen3:8b; loading it first" mid-meeting (it had idled out). Now the
    default keep-alive keeps it until the app closes (sent as a number, which Ollama reads), the app touches it every
    few minutes whatever .env says (an old "30m" included), and releases it when it closes."""
    import json

    import httpx

    from app.config import Settings
    from app.llm.ollama import OllamaProvider

    assert Settings(_env_file=None).ollama_keep_alive == "-1"
    posted: list[dict[str, Any]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/ps":
            return httpx.Response(200, json={"models": []})
        posted.append(json.loads(request.content))
        return httpx.Response(200, json={"done": True})

    for keep in ("-1", "30m"):
        posted.clear()
        provider = OllamaProvider("http://ollama", "qwen3:8b", keep_alive=keep, transport=httpx.MockTransport(handle))
        ticks = {"n": 0}

        async def tick(_s: float, ticks: dict[str, int] = ticks) -> None:
            ticks["n"] += 1
            if ticks["n"] > 2:
                raise asyncio.CancelledError

        async def run(p: OllamaProvider = provider) -> None:
            with pytest.raises(asyncio.CancelledError):
                await p.keep_warm(240.0, sleep=tick)
            await p.release()

        asyncio.run(run())
        touches = [b for b in posted if b.get("keep_alive") != 0]
        assert len(touches) == 2 and all(b["model"] == "qwen3:8b" for b in touches), posted
        assert touches[0]["keep_alive"] == (-1 if keep == "-1" else "30m")
        assert posted[-1] == {"model": "qwen3:8b", "keep_alive": 0}


# --- item 5: a question already asked is not asked again; a notice once per meeting ---------------------------------
MEET_FIRST = [
    "Do you want to meet the team first, or jump straight into the analysis?",
    "Would you like to meet the team, or go straight into the analysis?",
    "Should I introduce the team first, or shall we jump straight to the analysis?",
    "Before we start, do you want to meet the team or jump right into the analysis?",
]


@pytest.mark.parametrize("later", MEET_FIRST[1:])
def test_item5_the_same_question_in_other_words_is_known(later: str) -> None:
    from app.conversation.manager import same_question

    assert same_question(later, MEET_FIRST[0])
    assert not same_question("What's prompting this now?", MEET_FIRST[0])  # guard
    assert not same_question("Which market do you want to look at first?", "What outcome do you want first?")


@pytest.mark.asyncio
async def test_item5_her_model_question_is_never_asked_again_in_other_words(finance: Any) -> None:
    """15 Dec evening on Groq: the understanding step's chat line asked "meet the team first, or jump straight into
    the analysis?" four times in different words. A question she already asked goes to the rules instead."""
    import json

    from app.conversation.intent import IntentRouter
    from app.conversation.manager import named_in
    from app.llm.fake import FakeProvider
    from tests.test_meeting_golden import golden

    _s, _w, manager, _ = golden(finance)
    replies = iter(MEET_FIRST)
    model = FakeProvider(
        default=lambda m, t, s: json.dumps({"action": "chat", "reply": next(replies, MEET_FIRST[0]), "confidence": 0.9})
    )
    manager.router = IntentRouter(lambda: model, 4.0, find=named_in)
    manager.converse = True
    said = []
    sid = None
    for line in ("Hello Meera.", "Hmm, let me think.", "I'm not sure yet.", "Tell me more about how this works."):
        out = await manager.turn(sid, line)
        sid = out.session_id
        said.append(out.reply)
    asked = [r for r in said if "analysis" in r]
    assert len(asked) == 1, said


@pytest.mark.asyncio
async def test_item5_a_notice_is_said_once_per_meeting(finance: Any) -> None:
    from app.conversation.floor import TIME_OFFER
    from app.conversation.manager import CLOUD_BUSY
    from tests.test_voice import make

    session, wire, *_ = make(finance, [])
    await session.start()
    try:
        for line in (CLOUD_BUSY, TIME_OFFER, CLOUD_BUSY, TIME_OFFER):
            await session._say("conversation", line, None, None, keep=True)
        await asyncio.sleep(0.3)
        said = [m["text"] for m in wire.of("say")]
        assert said.count(CLOUD_BUSY) == 1 and said.count(TIME_OFFER) == 1, said
    finally:
        await session.close()


# --- item 6: writing the memo does not decide -----------------------------------------------------------------------
@pytest.mark.asyncio
async def test_item6_a_memo_proposes_and_only_his_yes_decides(finance: Any) -> None:
    """15 Dec evening: "Write the memo." marked Dubai "Decided on 15 Dec: Go with Travel-led pilot" while the memo
    said "proposed … You have not decided yet". The thread is now Proposed, she asks "Shall I mark Travel-led pilot as
    decided?", and only his yes decides it."""
    from types import SimpleNamespace

    from tests.test_meeting_golden import golden

    _s, _w, manager, _ = golden(finance)
    session = manager.session(None)
    thread = manager.threads.create("Should we open an office in Dubai?", ["financial_analyst"])
    session.thread_id = thread.id
    said: list[str] = []
    manager._say = lambda _session, text, *a, **k: said.append(text)  # type: ignore[method-assign]
    memo = SimpleNamespace(path="memos/dubai.md", chosen="Travel-led pilot", title="Dubai office")
    manager._thread_memo(session, SimpleNamespace(result=SimpleNamespace(memo=memo)))
    kept = manager.threads.get(thread.id)
    assert kept is not None and kept.status == "proposed" and not kept.decision, kept
    assert "not decided" in kept.status_line() and "Decided" not in kept.status_line()
    assert said == ["Shall I mark Travel-led pilot as decided?"]
    out = await manager.turn(session.id, "Yes.")
    assert out.reply == "Done: Travel-led pilot is marked as decided.", out.reply
    done = manager.threads.get(thread.id)
    assert done is not None and done.status == "decided" and done.decision == "Go with Travel-led pilot."


@pytest.mark.asyncio
async def test_item6_no_keeps_it_proposed(finance: Any) -> None:
    from types import SimpleNamespace

    from tests.test_meeting_golden import golden

    _s, _w, manager, _ = golden(finance)
    session = manager.session(None)
    thread = manager.threads.create("Should we open an office in Dubai?", ["financial_analyst"])
    session.thread_id = thread.id
    manager._say = lambda *a, **k: None  # type: ignore[method-assign]
    memo = SimpleNamespace(path="memos/dubai.md", chosen="Travel-led pilot", title="Dubai office")
    manager._thread_memo(session, SimpleNamespace(result=SimpleNamespace(memo=memo)))
    out = await manager.turn(session.id, "No.")
    assert "stays proposed" in out.reply
    assert manager.threads.get(thread.id).status == "proposed"  # type: ignore[union-attr]


# --- item 7: Home shows threads only (frontend: m7bgate.test.tsx F22, e2e m7b-gate) --------------------------------


# --- item 8: the memo's Context and the Librarian describe the proposed option -----------------------------------
def test_item8_the_librarian_never_says_it_involves_a_full_office() -> None:
    from app.voice import boardroom

    said = boardroom.about_the_decision("It involves a full Dubai office, with a lease and two hires.")
    assert "full" not in said and "Dubai office" in said
    kept = "The full office is the costliest, at 30 thousand dollars up front."
    assert boardroom.about_the_decision(kept) == kept  # the full model, named as the full model, stays


def test_item8_the_memo_context_leads_with_the_proposed_option() -> None:
    """15 Dec: "Write the memo." proposed the travel-led pilot, and its Context said "reduces runway by 2.07 months"
    (the full office's figure). The Context now leads with the proposed option's engine figures; the full office is
    named only as the full model."""
    from types import SimpleNamespace

    from app.agents.specialists import context_text

    def option(name: str, full: bool, one_off: float, monthly: float, change: float) -> Any:
        return SimpleNamespace(name=name, is_full=full, one_off=one_off, monthly=monthly, runway_change_months=change,
                               modelled=True)  # fmt: skip

    frame = SimpleNamespace(
        options=[
            option("Full office", True, 30000.0, 32347.24, -2.07),
            option("Travel-led pilot", False, 0, 3000, -0.21),
        ],
        currency="USD",
    )
    draft = SimpleNamespace(
        context="A full Dubai office reduces runway by 2.07 months. Customers there ask for local support.",
        chosen="Travel-led pilot",
    )
    text = context_text(draft, frame)  # type: ignore[arg-type]
    assert text.startswith("The proposed option, Travel-led pilot, costs"), text
    assert "-0.21 months" in text and "reduces runway by 2.07" not in text
    assert "Customers there ask for local support." in text
    assert "The full model (Full office) is the costliest" in text


# --- item 9: one door value for the opening and the charter --------------------------------------------------------
def test_item9_the_opening_and_the_charter_say_the_same_door() -> None:
    """15 Dec: the opening said "It's a one-way door" (the frame's type: an office) while the charter on screen, made
    before the frame (no type), said "two-way door". With no frame the type is read from the question, as the frame
    reads it."""
    from types import SimpleNamespace

    from app.agents.decision_frame import classify_decision
    from app.voice import boardroom

    objective = "Should we open an office in Dubai before March?"
    before = boardroom.charter(objective, None, None, "standard")
    after = boardroom.charter(objective, None, SimpleNamespace(type=classify_decision(objective), goals=[]), "standard")
    assert before.decision_type == after.decision_type == "one-way door"
    assert "one-way door" in before.opening("Sreedhar")


# --- item 10: after "Okay, I'll keep it open… Thank you, everyone." nothing more ---------------------------------
@pytest.mark.asyncio
async def test_item10_nothing_from_the_close_turn_is_said_after_the_thanks(finance: Any) -> None:
    """Guard (passes on 06487b6: not reproduced with fakes; see HANDOVER). 15 Dec: "Keep the meeting open." → "Okay,
    I'll keep it open… Thank you, everyone." and then the whole close summary again. The summary is the close turn's
    line; when the owner's answer cuts it, the voice puts it back to be said again from its start (the held agenda,
    "Join in", finish-or-stop). Once the meeting is closed or kept, a line of an earlier turn is never said."""
    from app.voice import boardroom
    from app.voice.session import _Say
    from tests.test_meeting_golden import golden, meeting, said_after, say, texts

    session, wire, _manager, _voices = golden(finance)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await meeting(session, wire)
        mark = len(texts(wire))
        await say(session, "Thanks, let's close the meeting")
        await said_after(wire, mark, lambda t: t.endswith(boardroom.CLOSE_ASK), 15)
        summary = next(t for t in texts(wire)[mark:] if t.endswith(boardroom.CLOSE_ASK))
        close_turn = session.current_turn
        await say(session, "Keep the meeting open.")
        await said_after(wire, mark, lambda t: t.startswith(boardroom.KEPT_OPEN), 15)
        end = len(texts(wire))
        line = _Say("answer", summary, None, close_turn, session.epoch, keep=True)
        session._says.put_nowait(line)  # the close turn's summary, put back as a cut line is
        await asyncio.sleep(1.0)
        assert texts(wire)[end:] == []
    finally:
        await session.close()


# --- item 17 (and the simulator): a question to her about the team is answered from the record --------------------
@pytest.mark.asyncio
async def test_item17_how_long_will_the_team_take_is_answered_from_the_run(finance: Any) -> None:
    """Simulator b3fix2_tpm, as on 15 Dec ("Let me check the numbers." / "Is there a decision behind this…?" to a
    question about the room): "Meera, how long will the team take?" while the team works, and "What are they looking at
    first?", are answered from the run and the agreed team's order; no lookup is started."""
    from app.conversation.manager import DEEPER
    from tests.test_meeting_golden import golden, said_after, say, texts
    from tests.test_meeting_golden11 import slow

    session, wire, manager, _voices = golden(finance)
    slow(manager, "Market Scout", 3.0)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await say(session, "Should we open an office in Dubai?")
        await said_after(wire, 0, lambda t: t.endswith(DEEPER), 15)
        await say(session, "Yes")
        await said_after(wire, 0, lambda t: t.endswith("Anyone else, or fewer?"), 15)
        await say(session, "That's fine")
        await said_after(wire, 0, lambda t: t.startswith("Our objective:"), 15)
        runs = len(manager.orchestrator.runs)
        mark = len(texts(wire))
        await say(session, "Meera, how long will the team take?")
        await said_after(wire, mark, lambda t: t.startswith("The team is still working"), 10)
        line = next(t for t in texts(wire)[mark:] if t.startswith("The team is still working"))
        assert "They start with George for the numbers" in line, line
        mark2 = len(texts(wire))
        await say(session, "Meera, what are they looking at first?")
        await said_after(wire, mark2, lambda t: t.startswith("They start with George"), 10)  # asked again: answered
        assert len(manager.orchestrator.runs) == runs  # no lookup run
        assert not [t for t in texts(wire)[mark:] if t in ("Let me check the numbers.",) or "decision behind" in t]
    finally:
        await session.close()


# --- item 11: introductions use the B2 names, or are skipped when he asked to jump straight in ----------------------
@pytest.mark.asyncio
async def test_item11_a_known_agent_is_introduced_by_its_b2_name(finance: Any) -> None:
    """15 Dec: "Financial Analyst here." / "Librarian here." (the short form for agents met before). Now "George, the
    Financial Analyst."."""
    from tests.test_meeting_golden import golden, said_after, texts
    from tests.test_meeting_golden11 import agreed

    session, wire, _manager, _ = golden(finance)
    session.meeting.profiles.update(introduced=sorted(["financial_analyst", "librarian", "market_scout",
                                                       "regulatory_tax", "devils_advocate"]))  # fmt: skip
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await agreed(session, wire)
        await said_after(wire, 0, lambda t: t.startswith("Our objective:"), 15)
        lines = texts(wire)
        assert "George, the Financial Analyst." in lines, lines
        assert not [t for t in lines if t.endswith(" here.")]
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_item11_jump_straight_into_the_analysis_skips_the_introductions(finance: Any) -> None:
    from tests.test_meeting_golden import golden, said_after, texts
    from tests.test_meeting_golden11 import agreed

    session, wire, manager, _ = golden(finance)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        manager.session(session.session_id).local.add("founder", "Jump straight into the analysis.")
        await agreed(session, wire)
        await said_after(wire, 0, lambda t: t.startswith("Our objective:"), 15)
        lines = texts(wire)
        assert not [t for t in lines if t.startswith("Let me bring in the team") or "keep the numbers honest" in t]
        assert manager.session(session.session_id).floor.in_meeting
    finally:
        await session.close()


# --- item 12: no "anything else?" before the findings round is done ---------------------------------------------------
@pytest.mark.asyncio
async def test_item12_no_anything_else_while_the_team_works(finance: Any) -> None:
    """15 Dec: "Still working on it." then "Alright, anything else you want to go over on this?" before any finding
    (§11.8's silence question, said in her words). It waits for the findings round."""
    from app.voice.session import SILENCE_ASK
    from tests.test_meeting_golden import golden, said_after, texts
    from tests.test_meeting_golden11 import agreed, slow

    session, wire, _manager, _ = golden(finance, silence_ask_s=0.3)
    slow(_manager, "Market Scout", 4.0)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await agreed(session, wire)
        await said_after(wire, 0, lambda t: t.startswith("Our objective:"), 15)
        mark = len(texts(wire))
        await asyncio.sleep(2.5)  # the founder says nothing while the team works
        assert SILENCE_ASK not in texts(wire)[mark:], texts(wire)[mark:]
        assert session._findings_done(_manager.session(session.session_id)) is False
    finally:
        await session.close()


# --- item 13: spoken figures are rounded, the proposed option first; the card keeps the exact figures -----------------
@pytest.mark.asyncio
async def test_item13_george_says_the_proposed_option_first_in_round_figures(finance: Any) -> None:
    """15 Dec: George read his card out ("$30,000.00 … $32,347.24 a month (assumption, confirm) … -1.06 months in the
    low case"). What he says now leads with the proposed option in rounded figures; the screen keeps the exact ones."""
    from tests.test_meeting_golden import golden, meeting

    session, wire, _manager, _ = golden(finance)
    spoken: list[tuple[str, str]] = []
    synthesize = session.tts.synthesize

    def heard(text: str, voice: str | None = None) -> Any:
        if session._current is not None:
            spoken.append((session._current.speaker, text))
        return synthesize(text, voice)

    session.tts.synthesize = heard  # type: ignore[method-assign]
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await meeting(session, wire)
        report = next(m["text"] for m in wire.of("say") if m.get("kind") == "report" and m.get("speaker") ==
                      "financial_analyst")  # fmt: skip
        assert "$32,347.24" in report  # the screen keeps the exact figures
        george = " ".join(t for who, t in spoken if who == "financial_analyst")
        assert george.startswith("Hello.") or "pilot" in george
        said = george.split("honest.", 1)[-1]
        assert re.search(r"\bpilot is (?:about )?3 thousand dollars a month", said), said
        assert said.index("pilot") < said.index("full office")
        assert not re.search(r"\d+\.\d\d|\(assumption", said), said
    finally:
        await session.close()


# --- items 20, 21: never "Fair enough."; "Judge" is George as heard ---------------------------------------------------
@pytest.mark.parametrize(
    ("said", "heard"),
    [
        ("Fair enough. Anything else you'd like to discuss on this?", "Anything else you'd like to discuss on this?"),
        ("Okay. Fair enough, we can do that.", "Okay. We can do that."),
        ("Fair enough.", "Okay."),
    ],
)
def test_item20_fair_enough_is_never_said(said: str, heard: str) -> None:
    from app.conversation import gate
    from app.conversation.counsel import REACTIONS
    from app.conversation.speech import ACKS

    assert gate.line(said) == heard
    assert "Fair enough." not in ACKS and not any("Fair enough" in r for rs in REACTIONS.values() for r in rs)


def test_item21_judge_is_george_and_the_ways_meera_is_heard() -> None:
    from app.conversation.manager import first_named

    assert first_named("Judge") == "financial_analyst"
    assert {first_named(w) for w in ("Mira", "Neera", "Vira", "Miro", "Meera")} == {"advisor"}


# --- item 17: "Where is Priya?" for someone seated ------------------------------------------------------------------
@pytest.mark.asyncio
async def test_item17_where_is_priya_when_she_is_seated(finance: Any) -> None:
    """15 Dec: "Where is Priya? I want to speak to her." got "Let me check the numbers." / "On it. …" / "Is there a
    decision behind this…?", and much later "the team hasn't tracked her location". Seated: "Priya is here; you spoke
    with her a few minutes ago. Go ahead.", and the floor is hers, with no opening line of her own."""
    from tests.test_meeting_golden import golden, said_after, say, says
    from tests.test_meeting_golden11 import agreed

    session, wire, manager, _ = golden(finance)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await agreed(session, wire)
        await said_after(
            wire, 0, lambda t: t == "Do you agree with the findings, or should we look into something?", 30
        )
        await say(session, "Can we get People & Ops in the meeting?")
        await said_after(wire, 0, lambda t: "has joined" in t, 15)
        await say(session, "Priya, what do the people costs look like?")
        await asyncio.sleep(1.0)
        await say(session, "Where is Priya? I want to speak to her.")
        line = "Priya is here; you spoke with her a few minutes ago. Go ahead."
        await said_after(wire, 0, lambda t: t == line, 10)
        await asyncio.sleep(0.5)
        after = [t for _w, t in says(wire)][[t for _w, t in says(wire)].index(line) + 1 :]
        assert not [t for t in after if t.endswith("here. What's on your mind about the team?")], after
        assert manager.session(session.session_id).floor.talking_to == "people_ops"
        asked = [r for r in manager.orchestrator.runs.values() if "Where is Priya" in r.message]
        assert not asked, asked  # no lookup, no run for it
    finally:
        await session.close()


# --- item 19: the named agent answers --------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "said",
    [
        "Can Financial Analyst George give us an update on the remote rep?",
        "Could George walk us through the remote rep?",
        "Can the Financial Analyst George tell us what one remote rep costs?",
    ],
)
def test_item19_a_request_to_an_agent_by_name_goes_to_that_agent(finance: Any, said: str) -> None:
    from tests.test_meeting_golden import golden

    _s, _w, manager, _ = golden(finance)
    session = manager.session(None)
    rule = manager.turn_step.rule(session, said)
    assert rule is not None and rule.name == "talk_to" and rule.agent == "financial_analyst", rule


# --- item 16: asked to repeat, the agent named repeats its point in one or two sentences ----------------------------
@pytest.mark.asyncio
async def test_item16_george_please_repeat_is_answered_from_the_record(finance: Any) -> None:
    """15 Dec (local): "So what did you find?" / "Please repeat." got "I covered that earlier." and "Nothing new from
    me beyond what I said earlier.". "George, please repeat." went to the model as a talk-to turn. Now George
    repeats his last point from the record, in his own voice, in at most two sentences, and no run starts."""
    from tests.test_meeting_golden import golden, said_after, say, says
    from tests.test_meeting_golden11 import agreed

    session, wire, manager, _ = golden(finance)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await agreed(session, wire)
        await said_after(
            wire, 0, lambda t: t == "Do you agree with the findings, or should we look into something?", 30
        )
        record = manager.meeting_record(session.session_id)
        assert record is not None and record.said_by("financial_analyst")
        runs = len(manager.orchestrator.runs)
        mark = len(says(wire))
        await say(session, "George, please repeat.")
        await said_after(wire, mark, lambda t: t.startswith("I said:"), 10)
        who, line = next((w, t) for w, t in says(wire)[mark:] if t.startswith("I said:"))
        assert who == "financial_analyst", (who, line)
        assert len(re.split(r"(?<=[.!?])\s+(?=[A-Z])", line.removeprefix("I said: "))) <= 2, line
        mark = len(says(wire))
        await say(session, "So what did you find?")
        await said_after(wire, mark, lambda t: t.startswith("I said:"), 10)
        assert next(w for w, t in says(wire)[mark:] if t.startswith("I said:")) == "financial_analyst"
        assert len(manager.orchestrator.runs) == runs
    finally:
        await session.close()


# --- item 18: agents see each other's points (this meeting and the thread's earlier ones); no "It depends." -------
def test_item18_an_indirect_question_is_not_a_yes_no_question() -> None:
    """15 Dec: "Priya, do you remember what Victor mentioned?" -> "It depends. …"."""
    from app.conversation import gate

    assert not gate.yes_no_question("Priya, do you remember what Victor mentioned?")
    assert not gate.yes_no_question("Can you tell me what George found?")
    assert gate.yes_no_question("Do we have enough runway?")


def test_item18_the_record_and_the_thread_name_the_agents_as_the_founder_does() -> None:
    """The meeting record names agents by role ("the Devil's Advocate"); the founder says "Victor". The prompt now says
    who is who, and an agent's thread memory carries the other agents' last points from earlier meetings."""
    from app.conversation.record import MeetingRecord
    from app.conversation.threads import TopicThread

    record = MeetingRecord(meeting_id="run_x", objective="Should we open an office in Dubai?")
    record.note("devils_advocate", "The pilot hides the visa cost.", floor="open")
    assert "Victor (Devil's Advocate)" in record.prompt_block("people_ops")
    thread = TopicThread(title="Dubai office", question="Should we open an office in Dubai?")
    thread.of("devils_advocate").add("said", "The pilot hides the visa cost.")
    block = thread.agent_block("people_ops")
    assert "Victor (Devil's Advocate) said" in block and "visa cost" in block, block


@pytest.mark.asyncio
async def test_item18_priya_answers_what_victor_mentioned_from_the_record(finance: Any) -> None:
    """15 Dec: "Priya, do you remember what Victor mentioned?" -> "It depends. I don't know about Victor's mention".
    Priya answers, in her voice, with Victor's point from the record; no run, no "It depends"."""
    from tests.test_meeting_golden import golden, said_after, say, says
    from tests.test_meeting_golden11 import agreed

    session, wire, manager, _ = golden(finance)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await agreed(session, wire)
        await said_after(
            wire, 0, lambda t: t == "Do you agree with the findings, or should we look into something?", 30
        )
        await say(session, "Can we get People & Ops in the meeting?")
        await said_after(wire, 0, lambda t: "has joined" in t, 15)
        record = manager.meeting_record(session.session_id)
        victor = record.said_by("devils_advocate")
        assert victor
        runs = len(manager.orchestrator.runs)
        mark = len(says(wire))
        await say(session, "Priya, do you remember what Victor mentioned?")
        await said_after(wire, mark, lambda t: t.startswith("Victor said:"), 10)
        who, line = next((w, t) for w, t in says(wire)[mark:] if t.startswith("Victor said:"))
        assert who == "people_ops", (who, line)
        assert not [t for _w, t in says(wire)[mark:] if t.startswith("It depends")]
        assert len(manager.orchestrator.runs) == runs
    finally:
        await session.close()


# --- item 14: the answer to "<agent>, what would change that?" says what would change it ---------------------------
def test_item14_a_figure_row_of_the_card_is_never_the_answer_to_what_would_change_that() -> None:
    """15 Dec: Meera's follow-up "Market Scout, what would change that?" was answered "Rent or desk (assumption,
    confirm): $5,000.00.": the first sentence with "if/unless/assum…" in it, and the label matched "assum"."""
    from app.voice.boardroom import what_would_change

    assert not what_would_change("Rent or desk (assumption, confirm): $5,000.00.")
    assert not what_would_change("Visa and licence fees (assumption, confirm): $4,000.00 one-off.")
    assert what_would_change("If two named clients sign before March, the full office pays for itself sooner.")
    assert what_would_change("It depends on whether the travel pilot brings at least two signed clients.")


# --- item 15: a figure an agent says is one the engine computed -
def test_item15_spoken_figures_in_words_are_checked_against_the_engine() -> None:
    """15 Dec (local): "reduce the projected runway by about one and a half months, from about nine and a half months to
    about eight" and "one remote rep … about two weeks"; the card said -0.79 months (about 3½ weeks)."""
    from app.conversation.spoken_figures import backed, unbacked

    known = [-0.79, -1.06, 30000.0, 32347.24, 11923.62, 3050.0, 9.6]
    assert unbacked("It would cut runway by about one and a half months.", known) == ["one and a half months"]
    assert unbacked("One remote rep costs about two weeks of runway.", known) == ["two weeks"]
    assert unbacked("One remote rep is about 3½ weeks of runway.", known) == []
    assert unbacked("That is about 12 thousand dollars a month.", known) == []
    assert unbacked("We have two options and one remote rep.", known) == []
    said = "The pilot is cheaper. One remote rep costs about two weeks of runway."
    assert backed(said, known) == "The pilot is cheaper."


@pytest.mark.asyncio
async def test_item15_every_agent_line_of_the_meeting_passes_and_a_made_up_figure_is_not_said(finance: Any) -> None:
    """The check against the meeting's engine figures: every agent line said in the golden meeting passes it (no figure
    held back that the engine did compute), and a model's line with a figure the engine never computed is not said."""
    from app.conversation.spoken_figures import unbacked
    from tests.test_meeting_golden import golden, meeting, says

    session, wire, manager, _ = golden(finance)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await meeting(session, wire)
        known = manager.engine_values(session.session_id)
        assert known
        agents = [(w, t) for w, t in says(wire) if w != "advisor"]
        assert agents
        assert not [(w, t, unbacked(t, known)) for w, t in agents if unbacked(t, known)]
        assert unbacked("It would cut runway by about seventeen months.", known)
    finally:
        await session.close()


# --- item 22: when the monthly cap stops the cloud, the badge says Local and she says so once -----------------------
def test_item22_the_cap_turns_the_badge_local_and_her_notice_names_the_limit(tmp_path: Path) -> None:
    """15 Dec: "Cloud: Groq" in the top bar and "I'm using your Groq key, which is paid" while every cloud call was
    skipped ("this month's cloud spend $25.06 reached the $25.00 cap")."""
    from app.api.settings import with_local_agents
    from app.llm.costs import CostLedger
    from app.llm.fake import FakeProvider
    from app.llm.router import LLMRouter

    cloud = FakeProvider(name="groq", model="llama-3.3-70b-versatile", is_cloud=True)
    ledger = CostLedger(tmp_path / "costs.jsonl", monthly_cap_usd=0.0, prices={cloud.model: (0.59, 0.79)})
    router = LLMRouter(FakeProvider(), cloud, cloud_allowed=True, ledger=ledger)
    assert router.cloud_capped() and "cap" in router.cloud_capped()
    in_use = {"preset": "groq", "label": "Groq", "model": cloud.model, "text": f"Groq · {cloud.model}"}
    shown = with_local_agents(in_use, router)
    assert shown is not None and shown["text"].startswith("Local") and "cloud limit" in shown["text"], shown
    ledger.monthly_cap_usd = 25.0
    assert router.cloud_capped() is None
    assert with_local_agents(in_use, router) == in_use


@pytest.mark.asyncio
async def test_item22_she_says_the_cloud_limit_once_never_the_paid_key(finance: Any, tmp_path: Path) -> None:
    from app.llm.costs import CostLedger
    from app.llm.fake import FakeProvider
    from app.voice.session import CAP_LOCAL
    from tests.test_meeting_golden import golden, said_after, texts
    from tests.test_meeting_golden11 import agreed

    session, wire, manager, _ = golden(finance)
    router = manager.orchestrator.router
    cloud = FakeProvider(name="groq", model="llama-3.3-70b-versatile", is_cloud=True)
    router.cloud, router.cloud_allowed = cloud, True
    router.ledger = CostLedger(tmp_path / "costs.jsonl", monthly_cap_usd=0.0, prices={cloud.model: (0.59, 0.79)})
    assert session.model_notice() == CAP_LOCAL
    session._cap_noticed = False
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await agreed(session, wire)
        await said_after(
            wire, 0, lambda t: t == "Do you agree with the findings, or should we look into something?", 30
        )
        assert texts(wire).count(CAP_LOCAL) == 1, texts(wire)
        assert not [t for t in texts(wire) if "Groq key" in t]
    finally:
        await session.close()


# --- item 23: a value saved in Settings that overrides .env says so -------------------------------------------------
def test_item23_settings_names_the_values_that_override_env(settings: Any) -> None:
    """15 Dec: CLOUD_MONTHLY_CAP_USD=30 in .env and nothing changed: the cap saved in Settings (25) won, silently."""
    from fastapi.testclient import TestClient

    from app.main import create_app

    env = settings.model_copy(update={"cloud_monthly_cap_usd": 30.0})
    with TestClient(create_app(env)) as client:
        assert client.get("/api/settings").json()["overrides"] == {}
        client.put("/api/settings", json={"cloud_monthly_cap_usd": 25.0, "max_local_agents": env.max_local_agents})
        view = client.get("/api/settings").json()
        assert view["cloud_monthly_cap_usd"] == 25.0
        assert view["overrides"] == {"cloud_monthly_cap_usd": 30.0}  # the same value as .env is no override


# --- item 24: after a restart the boardroom is empty until she brings a team in --------------------------------------
@pytest.mark.asyncio
async def test_item24_the_room_at_rest_is_the_advisor_alone(finance: Any) -> None:
    """15 Dec: after a restart, localhost:3000/#/boardroom showed the whole team seated. The record's seats at rest
    are now empty (Meera alone); a proposed team or a meeting still seats its team."""
    from tests.test_meeting_golden import golden, said_after, say

    session, wire, manager, _ = golden(finance)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        live = manager.session(session.session_id)
        assert manager.turn_step.seats(live) == []
        await say(session, "Should we open an office in Dubai?")
        await said_after(wire, 0, lambda t: "deeper look" in t, 15)
        await say(session, "Yes")
        await said_after(wire, 0, lambda t: t.endswith("Anyone else, or fewer?"), 15)
        assert len(manager.turn_step.seats(live)) >= 2  # the team proposed sits at the table
    finally:
        await session.close()
